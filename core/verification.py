# pyright: reportCallIssue=false, reportArgumentType=false, reportOptionalMemberAccess=false
# pyright: reportAttributeAccessIssue=false, reportOptionalSubscript=false, reportOptionalCall=false
"""
Multi-Source Fact Verification for Ramma.

Cross-checks claims across multiple sources (Gemini grounded search, DDG, local knowledge)
to detect hallucinations and provide confidence-scored answers with citations.
"""
from __future__ import annotations

import asyncio
import json
import re
import time
from dataclasses import dataclass, field
from typing import Any, Optional

from core.confidence import RiskLevel


@dataclass
class SourceResult:
    """Result from a single source."""
    source: str           # "gemini", "ddg", "local_kg", "memory"
    content: str          # Raw content
    confidence: float     # Source reliability (0.0-1.0)
    metadata: dict = field(default_factory=dict)


@dataclass
class VerifiedClaim:
    """A claim that has been cross-checked."""
    claim: str                    # The factual claim
    sources: list[SourceResult]   # Supporting/contradicting sources
    agreement_score: float        # 0.0-1.0 how much sources agree
    final_confidence: float       # Overall confidence in claim
    verdict: str                  # "supported" | "contradicted" | "unverified" | "disputed"
    citations: list[str]          # Inline citation markers for response
    raw_evidence: str             # Full evidence for logging/debugging


@dataclass
class VerificationReport:
    """Complete verification report for a query."""
    query: str
    claims: list[VerifiedClaim]
    overall_confidence: float
    risk_level: RiskLevel
    recommended_action: str       # "answer" | "clarify" | "refuse" | "escalate"
    sources_used: list[str]
    processing_time_ms: float


# ─── Source Reliability Weights ───────────────────────────────────────────────
# How much we trust each source type by default
SOURCE_RELIABILITY = {
    "gemini_grounded": 0.85,    # Gemini with google_search tool
    "gemini_ungrounded": 0.6,   # Gemini without grounding
    "ddg": 0.7,                 # DuckDuckGo results
    "ddg_news": 0.75,           # DDG news (more current)
    "local_kg": 0.9,            # Local knowledge graph (curated)
    "memory": 0.95,             # User's personal memory (high trust)
    "wikipedia": 0.8,           # If we add wiki API
    "official_api": 0.95,       # Government/official APIs
}


# ─── Claim Extraction ─────────────────────────────────────────────────────────

def extract_claims(text: str, max_claims: int = 5) -> list[str]:
    """Extract verifiable factual claims from text."""
    # Split into sentences
    sentences = re.split(r'(?<=[.!?])\s+', text.strip())
    claims = []

    for s in sentences:
        s = s.strip()
        if not s or len(s) < 15:
            continue

        # Skip opinions, questions, commands
        if any(s.lower().startswith(w) for w in ["acho", "penso", "gostaria", "quero", "por favor", "me diga"]):
            continue
        if s.endswith("?"):
            continue

        # Keep factual-sounding statements
        if any(kw in s.lower() for kw in ["é", "são", "foi", "foram", "tem", "têm", "custa", "vale", "fica", "está", "estão"]):
            claims.append(s)
            if len(claims) >= max_claims:
                break

    return claims


def normalize_claim(claim: str) -> str:
    """Normalize claim for comparison."""
    # Lowercase, remove punctuation, normalize whitespace
    c = claim.lower()
    c = re.sub(r'[^\w\s]', ' ', c)
    c = re.sub(r'\s+', ' ', c).strip()
    return c


# ─── Cross-Check Engine ───────────────────────────────────────────────────────

async def fetch_gemini_grounded(query: str, mode: str = "research") -> SourceResult:
    """Fetch from Gemini with google_search grounding."""
    try:
        from core import gemini
        tier_map = {"search": gemini.SEARCH, "research": gemini.SEARCH, "news": gemini.SEARCH}
        response = await asyncio.to_thread(
            gemini.call,
            query,
            tier=tier_map.get(mode, gemini.SEARCH),
            config={"tools": [{"google_search": {}}]},
            timeout_ms=30_000
        )
        if response is None:
            return SourceResult("gemini_grounded", "", 0.0, {"error": "no response"})

        text = ""
        for part in response.candidates[0].content.parts:
            if hasattr(part, "text") and part.text:
                text += part.text

        return SourceResult("gemini_grounded", text.strip(), SOURCE_RELIABILITY["gemini_grounded"],
                            {"mode": mode, "grounded": True})
    except Exception as e:
        return SourceResult("gemini_grounded", "", 0.0, {"error": str(e)})


async def fetch_ddg(query: str, mode: str = "search") -> SourceResult:
    """Fetch from DuckDuckGo."""
    try:
        from actions.web_search import _ddg_search, _ddg_news, _format_ddg, _format_news

        if mode == "news":
            results = await asyncio.to_thread(_ddg_news, query, 8)
            text = _format_news(query, results)
        else:
            results = await asyncio.to_thread(_ddg_search, query, 10)
            text = _format_ddg(query, results)

        return SourceResult("ddg", text, SOURCE_RELIABILITY["ddg"],
                            {"mode": mode, "result_count": len(results) if 'results' in locals() else 0})
    except Exception as e:
        return SourceResult("ddg", "", 0.0, {"error": str(e)})


async def fetch_local_knowledge(query: str) -> SourceResult:
    """Fetch from local knowledge graph / memory."""
    try:
        from memory.memory_manager import search_memory
        result = await asyncio.to_thread(search_memory, query, 5)
        if "Nothing stored" in result or "não armazenado" in result.lower():
            return SourceResult("memory", "", 0.0, {"hit": False})
        return SourceResult("memory", result, SOURCE_RELIABILITY["memory"], {"hit": True})
    except Exception as e:
        return SourceResult("memory", "", 0.0, {"error": str(e), "hit": False})


# ─── Agreement Scoring ────────────────────────────────────────────────────────

def compute_agreement(claim: str, sources: list[SourceResult]) -> tuple[float, str]:
    """
    Compute how much sources agree on a claim.
    Returns (agreement_score, verdict)
    """
    if not sources:
        return 0.0, "unverified"

    claim_norm = normalize_claim(claim)
    claim_words = set(w for w in claim_norm.split() if len(w) > 3)

    supporting = 0
    contradicting = 0
    total_weight = 0

    for src in sources:
        if not src.content:
            continue

        content_norm = normalize_claim(src.content)
        content_words = set(w for w in content_norm.split() if len(w) > 3)

        # Word overlap as proxy for agreement
        overlap = len(claim_words & content_words) / max(len(claim_words), 1)
        weight = src.confidence

        if overlap > 0.3:  # Significant overlap
            supporting += weight
        elif overlap < 0.1 and len(content_words) > 10:  # Different content about same topic
            # Check for explicit contradiction markers
            contradiction_markers = ["não", "errado", "falso", "incorreto", "mito", "desmentido",
                                     "contrário", "oposto", "diferente", "na verdade"]
            if any(m in content_norm for m in contradiction_markers):
                contradicting += weight

        total_weight += weight

    if total_weight == 0:
        return 0.0, "unverified"

    support_ratio = supporting / total_weight
    contradict_ratio = contradicting / total_weight

    if contradict_ratio > 0.3 and support_ratio < 0.5:
        verdict = "contradicted"
    elif contradict_ratio > 0.15:
        verdict = "disputed"
    elif support_ratio > 0.5:
        verdict = "supported"
    else:
        verdict = "unverified"

    # Agreement score: high when sources agree, low when disputed
    agreement = max(0.0, support_ratio - contradict_ratio)
    return agreement, verdict


def compute_final_confidence(agreement: float, sources: list[SourceResult],
                             base_confidence: float, risk: RiskLevel) -> float:
    """Compute final confidence from agreement and source quality."""
    if not sources:
        return base_confidence * 0.3  # Heavy penalty for no sources

    # Weighted average of source reliabilities
    total_weight = sum(s.confidence for s in sources if s.content)
    if total_weight == 0:
        return base_confidence * 0.3

    avg_reliability = sum(s.confidence for s in sources if s.content) / len([s for s in sources if s.content])

    # Combine: base confidence * source quality * agreement
    # But risk level sets a ceiling
    risk_ceiling = {RiskLevel.LOW: 1.0, RiskLevel.MEDIUM: 0.9, RiskLevel.HIGH: 0.8, RiskLevel.CRITICAL: 0.7}[risk]

    final = base_confidence * avg_reliability * (0.5 + 0.5 * agreement)
    return min(final, risk_ceiling)


def build_citations(sources: list[SourceResult], claim: str) -> list[str]:
    """Build inline citation markers for the response."""
    citations = []
    for i, src in enumerate(sources):
        if not src.content:
            continue
        marker = f"[{i+1}]"
        src_name = src.source.replace("_", " ").title()
        if src.metadata.get("mode"):
            src_name += f" ({src.metadata['mode']})"
        citations.append(f"{marker} {src_name}")
    return citations


# ─── Main Verification Pipeline ──────────────────────────────────────────────

async def verify_claims(query: str, risk: RiskLevel, base_confidence: float,
                        modes: list[str] = None) -> VerificationReport:
    """
    Main verification pipeline:
    1. Extract claims from query (or use query as claim for factual questions)
    2. Fetch from multiple sources in parallel
    3. Cross-check each claim
    4. Build verification report
    """
    start_time = time.monotonic()
    modes = modes or ["research", "news"]

    # For factual queries, the query itself is often the claim to verify
    claims = extract_claims(query) or [query]
    claims = claims[:5]  # Limit

    # Fetch from multiple sources in parallel
    fetch_tasks = []

    # Always try Gemini grounded for factual queries
    if risk != RiskLevel.LOW:
        for mode in modes[:2]:  # Max 2 Gemini calls (quota)
            fetch_tasks.append(fetch_gemini_grounded(query, mode))

    # Always try DDG
    for mode in modes[:2]:
        fetch_tasks.append(fetch_ddg(query, mode))

    # Try local memory
    fetch_tasks.append(fetch_local_knowledge(query))

    source_results = await asyncio.gather(*fetch_tasks, return_exceptions=True)
    valid_sources = [r for r in source_results if isinstance(r, SourceResult) and r.content]

    # Verify each claim
    verified_claims = []
    for claim in claims:
        agreement, verdict = compute_agreement(claim, valid_sources)
        final_conf = compute_final_confidence(agreement, valid_sources, base_confidence, risk)
        citations = build_citations(valid_sources, claim)

        verified_claims.append(VerifiedClaim(
            claim=claim,
            sources=valid_sources,
            agreement_score=agreement,
            final_confidence=final_conf,
            verdict=verdict,
            citations=citations,
            raw_evidence="\n---\n".join([f"{s.source}: {s.content[:300]}" for s in valid_sources])
        ))

    # Overall confidence = average of claim confidences weighted by agreement
    if verified_claims:
        overall = sum(c.final_confidence * max(c.agreement_score, 0.1) for c in verified_claims) / \
                  sum(max(c.agreement_score, 0.1) for c in verified_claims)
    else:
        overall = base_confidence * 0.3

    # Determine recommended action
    if overall < 0.4:
        action = "clarify" if risk != RiskLevel.CRITICAL else "refuse"
    elif overall < 0.6 and risk in (RiskLevel.HIGH, RiskLevel.CRITICAL):
        action = "escalate"  # Ask user to confirm or provide more context
    elif any(c.verdict == "contradicted" for c in verified_claims):
        action = "escalate"
    else:
        action = "answer"

    return VerificationReport(
        query=query,
        claims=verified_claims,
        overall_confidence=overall,
        risk_level=risk,
        recommended_action=action,
        sources_used=list(set(s.source for s in valid_sources)),
        processing_time_ms=(time.monotonic() - start_time) * 1000
    )


def format_verification_for_response(report: VerificationReport) -> str:
    """Format verification results for inclusion in model response."""
    lines = []

    # Confidence summary
    conf_pct = report.overall_confidence * 100
    if conf_pct >= 80:
        conf_label = "Alta"
    elif conf_pct >= 60:
        conf_label = "Média"
    elif conf_pct >= 40:
        conf_label = "Baixa"
    else:
        conf_label = "Muito baixa"

    lines.append(f"[VERIFICAÇÃO: Confiança geral {conf_pct:.0f}% ({conf_label})]")

    # Show claim statuses
    for i, claim in enumerate(report.claims):
        verdict_emoji = {"supported": "✅", "contradicted": "❌", "disputed": "⚠️", "unverified": "❓"}.get(claim.verdict, "❓")
        lines.append(f"  {verdict_emoji} {claim.claim[:100]}{'...' if len(claim.claim) > 100 else ''}")
        if claim.citations:
            lines.append(f"     Fontes: {', '.join(claim.citations)}")

    lines.append(f"  Fontes consultadas: {', '.join(report.sources_used)}")
    lines.append(f"  Tempo: {report.processing_time_ms:.0f}ms")

    return "\n".join(lines)


# ─── Quick Test ────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    async def test():
        queries = [
            "A capital do Brasil é Brasília",
            "Ibuprofeno cura câncer",
            "Python foi criado por Guido van Rossum",
            "O preço do Bitcoin hoje é 300 mil reais",
        ]

        from core.confidence import assess_confidence, RiskLevel

        for q in queries:
            assessment = assess_confidence(q)
            print(f"\n{'='*60}")
            print(f"Query: {q}")
            print(f"Intent: {assessment.intent.value}, Risk: {assessment.risk_level.value}")

            report = await verify_claims(q, assessment.risk_level, assessment.base_confidence, assessment.suggested_modes)
            print(format_verification_for_response(report))

    asyncio.run(test())