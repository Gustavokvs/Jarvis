# pyright: reportCallIssue=false, reportArgumentType=false, reportOptionalMemberAccess=false
# pyright: reportAttributeAccessIssue=false, reportOptionalSubscript=false, reportOptionalCall=false
"""
Learning & Correction System for Ramma.

Handles:
- User corrections → updates memory + improves future responses
- Feedback loops → model self-critique and improvement
- Pattern learning → detects recurring topics, preferences, errors
- Knowledge consolidation → merges duplicate/conflicting memories
"""
from __future__ import annotations

import asyncio
import json
import re
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

import sys
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from memory.memory_manager import load_memory, save_memory, update_memory, search_memory, _get_cached_memory


# ─── Correction Patterns ──────────────────────────────────────────────────────
# Order matters: more specific patterns first to avoid overlapping with general ones

CORRECTION_PATTERNS = [
    # Implicit corrections with optional "não/na verdade" prefix - MOST SPECIFIC
    (r"^(não|nao|na verdade)[,.]?\s*meu nome é\s+(.+)", "identity_correction"),
    (r"^meu nome é\s+(.+)", "identity_correction"),

    # Personal info: "minha cidade é X", "minha idade é X", "moro em X", "tenho X anos"
    (r"^(não|nao|na verdade)[,.]?\s*minha (cidade|idade|profissão|trabalho|aniversário)\s+(é|foi)\s+(.+)", "personal_correction"),
    (r"^minha (cidade|idade|profissão|trabalho|aniversário)\s+(é|foi)\s+(.+)", "personal_correction"),
    (r"^(não|nao|na verdade)[,.]?\s*(?:eu\s+)?moro em\s+(.+)", "personal_correction"),
    (r"^(?:eu\s+)?moro em\s+(.+)", "personal_correction"),
    (r"^(não|nao|na verdade)[,.]?\s*tenho\s+(\d+)\s*anos?", "personal_correction"),
    (r"^tenho\s+(\d+)\s*anos?", "personal_correction"),

    (r"^o (nome|nome dele|nome dela)\s+(é|foi)\s+(.+)", "relationship_correction"),

    # Preference corrections
    (r"^minha (comida|cor|música|filme|jogo|time|banda)\s+(favorita|preferida)\s+é\s+(.+)", "preference_set"),
    (r"^(não gosto|odeio|detesto|prefiro)\s+(de\s+)?(.+)", "preference_correction"),

    # Direct corrections - require correction keywords at start
    (r"^(não|nao|errado|incorreto|falso)[,.]?\s*(.+)", "direct_correction"),
    (r"^na verdade[,.]?\s*(.+)", "contradiction"),
    (r"^você (errou|se enganou|confundiu)[,.]?\s*(.+)", "admission"),

    # Fact corrections with "é" pattern - LEAST SPECIFIC, only if not matched above
    (r"^(.+?)\s+(é|era|foi|será)\s+(.+)", "fact_correction"),
]


@dataclass
class Correction:
    """A user correction detected from conversation."""
    original_claim: str       # What Ramma said (or implied)
    corrected_fact: str       # What user says is correct
    category: str             # identity, preferences, relationships, facts, etc.
    key: str                  # Memory key to update
    confidence: float         # How confident we are this is a correction
    timestamp: str = field(default_factory=lambda: datetime.now().isoformat())
    source: str = "user"      # user, self_critique, cross_check


@dataclass
class LearningEvent:
    """An event worth learning from."""
    event_type: str           # correction, feedback, pattern, error
    description: str
    data: dict
    importance: float         # 0.0-1.0
    timestamp: str = field(default_factory=lambda: datetime.now().isoformat())


# ─── Correction Detection ─────────────────────────────────────────────────────

def detect_correction(user_message: str, last_assistant_message: str = "") -> list[Correction]:
    """Detect if user message contains a correction. Returns best match only."""
    msg = user_message.strip().lower()

    # Skip if message is too short or looks like a new question
    if len(msg) < 4 or msg.endswith("?"):
        return []

    # Pattern matching - return FIRST match (patterns ordered by specificity)
    for pattern, corr_type in CORRECTION_PATTERNS:
        match = re.search(pattern, msg, re.IGNORECASE)
        if not match:
            continue

        groups = match.groups()
        corrected = groups[-1].strip() if groups else msg
        corrected = corrected.rstrip(".!?").strip()

        if not corrected or len(corrected) < 2:
            continue

        # Categorize based on pattern type
        if corr_type in ("identity_correction",):
            category, key = "identity", "name"
        elif corr_type in ("personal_correction",):
            # Check which sub-pattern matched
            field_map = {"cidade": "city", "idade": "age", "profissão": "job",
                         "trabalho": "job", "aniversário": "birthday"}
            # Patterns with "moro em" have groups: (prefix?, "moro em", city)
            # Patterns with "tenho X anos" have groups: (prefix?, age)
            # Patterns with "minha cidade é" have groups: (prefix?, field, verb, value)
            if groups and len(groups) >= 2:
                first_group = groups[0]
                if "moro" in msg or (first_group and first_group in ("moro em", "em")):
                    category, key = "identity", "city"
                elif "anos" in msg or (first_group and first_group.isdigit()):
                    category, key = "identity", "age"
                elif first_group in field_map:
                    category, key = "identity", field_map[first_group]
                else:
                    category, key = "identity", field_map.get(first_group, "notes")
            else:
                category, key = "identity", "notes"
        elif corr_type in ("relationship_correction",):
            category, key = "relationships", "corrected_name"
        elif corr_type in ("preference_correction", "preference_set"):
            category, key = "preferences", "corrected_preference"
        elif corr_type in ("fact_correction",):
            # Try to infer category from last assistant message
            category, key = infer_category_from_context(last_assistant_message, corrected)
        else:
            category, key = "notes", "user_correction"

        # Clean up key
        key = re.sub(r'[^\w]+', '_', key.lower()).strip('_')[:50]

        return [Correction(
            original_claim=last_assistant_message[:200] if last_assistant_message else "unknown",
            corrected_fact=corrected,
            category=category,
            key=key,
            confidence=0.8 if corr_type != "fact_correction" else 0.6,
            source="user"
        )]

    return []


def infer_category_from_context(assistant_msg: str, correction: str) -> tuple[str, str]:
    """Infer memory category from assistant's previous message."""
    ctx = assistant_msg.lower()

    # Check for personal info contexts
    if any(w in ctx for w in ["nome", "chama", "chamado"]):
        return "identity", "name"
    if any(w in ctx for w in ["idade", "anos", "aniversário", "nasceu"]):
        return "identity", "age"
    if any(w in ctx for w in ["cidade", "mora", "more", "vive"]):
        return "identity", "city"
    if any(w in ctx for w in ["trabalho", "emprego", "profissão", "trabalha"]):
        return "identity", "job"
    if any(w in ctx for w in ["irmã", "irmão", "mãe", "pai", "filho", "filha", "namorada", "namorado", "esposa", "marido"]):
        return "relationships", "family_member"
    if any(w in ctx for w in ["gosta", "prefere", "favorito", "preferido", "odeia", "detesta"]):
        return "preferences", "preference"
    if any(w in ctx for w in ["projeto", "projetos", "construindo", "criando", "fazendo"]):
        return "projects", "project"
    if any(w in ctx for w in ["quer", "deseja", "planeja", "sonho", "meta", "objetivo"]):
        return "wishes", "wish"

    return "notes", "fact_correction"


# ─── Apply Corrections to Memory ──────────────────────────────────────────────

def apply_correction(correction: Correction) -> bool:
    """Apply a correction to long-term memory."""
    try:
        # Format for update_memory
        update_data = {correction.category: {correction.key: {"value": correction.corrected_fact}}}
        update_memory(update_data)

        # Log the correction
        log_correction(correction)
        return True
    except Exception as e:
        print(f"[Learning] Failed to apply correction: {e}")
        return False


def log_correction(correction: Correction) -> None:
    """Log correction to learning log."""
    log_path = Path(__file__).resolve().parent.parent / "memory" / "learning_log.jsonl"
    log_path.parent.mkdir(parents=True, exist_ok=True)

    entry = {
        "timestamp": correction.timestamp,
        "type": "correction",
        "category": correction.category,
        "key": correction.key,
        "original": correction.original_claim,
        "corrected": correction.corrected_fact,
        "confidence": correction.confidence,
        "source": correction.source
    }

    try:
        with open(log_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except Exception:
        pass


# ─── Self-Critique & Post-Response Analysis ───────────────────────────────────

SELF_CRITIQUE_PROMPT = """Você é um crítico interno rigoroso. Analise a resposta anterior do assistente.

Resposta do assistente: "{response}"
Pergunta do usuário: "{query}"

Verifique:
1. Há alegações factuais não verificadas? (datas, números, nomes, preços, medical/legal)
2. Há contradições internas na resposta?
3. A resposta evita a pergunta ou dá volta?
4. Há alucinação plausível (soa certo mas pode ser inventado)?
5. O nível de confiança expressado condiz com a evidência?
6. Para domínios de alto risco (médico, legal, financeiro): a resposta inclui disclaimer adequado?

Responda em JSON:
{
  "issues": ["lista de problemas encontrados"],
  "risk_level": "low|medium|high|critical",
  "suggested_followup": "ação sugerida: none|verify|clarify|correct|escalate",
  "confidence_adjustment": -0.0 a -0.5 (quanto reduzir a confiança),
  "needs_correction": true/false
}"""


async def self_critique(response: str, query: str) -> dict:
    """Run self-critique on a response using the LLM."""
    try:
        from core import gemini
        prompt = SELF_CRITIQUE_PROMPT.format(response=response[:2000], query=query[:500])

        result = await asyncio.to_thread(
            gemini.call,
            prompt,
            tier=gemini.FAST,
            config={"temperature": 0.1, "max_output_tokens": 500},
            timeout_ms=15_000
        )

        if result is None:
            return {"issues": [], "risk_level": "low", "suggested_followup": "none", "confidence_adjustment": 0.0}

        text = ""
        for part in result.candidates[0].content.parts:
            if hasattr(part, "text") and part.text:
                text += part.text

        # Extract JSON
        json_match = re.search(r'\{.*\}', text, re.DOTALL)
        if json_match:
            return json.loads(json_match.group())

        return {"issues": [], "risk_level": "low", "suggested_followup": "none", "confidence_adjustment": 0.0}

    except Exception as e:
        print(f"[Learning] Self-critique failed: {e}")
        return {"issues": [f"Critique error: {e}"], "risk_level": "low", "suggested_followup": "none", "confidence_adjustment": 0.0}


# ─── Pattern Learning ─────────────────────────────────────────────────────────

def analyze_conversation_patterns(messages: list[dict]) -> list[LearningEvent]:
    """Analyze conversation for learnable patterns."""
    events = []

    if not messages:
        return events

    user_msgs = [m for m in messages if m.get("role") == "user"]
    if len(user_msgs) < 3:
        return events

    # Topic frequency
    topics = {}
    for msg in user_msgs:
        text = (msg.get("content") or "").lower()
        # Extract nouns/topics (simple heuristic)
        words = re.findall(r'\b[a-záéíóúâêôãõç]{4,}\b', text)
        for w in words:
            if w not in {"para", "com", "que", "você", "qual", "quando", "onde", "como", "porque"}:
                topics[w] = topics.get(w, 0) + 1

    # Recurring topics (>3 mentions)
    for topic, count in topics.items():
        if count >= 3:
            events.append(LearningEvent(
                event_type="pattern",
                description=f"Tópico recorrente: '{topic}' mencionado {count} vezes",
                data={"topic": topic, "count": count},
                importance=min(0.3 + count * 0.05, 0.8)
            ))

    # Time-based patterns (user asks similar things at similar times)
    # Could be expanded with timestamps

    return events


# ─── Knowledge Consolidation ──────────────────────────────────────────────────

def consolidate_memory() -> dict:
    """Find and merge duplicate/conflicting memories."""
    memory = load_memory()
    changes = {"merged": 0, "conflicts": 0, "cleaned": 0}

    # Check for duplicate keys across categories with similar values
    all_entries = []
    for cat, items in memory.items():
        if not isinstance(items, dict):
            continue
        for key, entry in items.items():
            val = entry.get("value", "") if isinstance(entry, dict) else str(entry)
            all_entries.append((cat, key, val.strip().lower()))

    # Find potential duplicates (same value, different keys)
    value_to_entries = {}
    for cat, key, val in all_entries:
        if len(val) > 5:  # Only meaningful values
            value_to_entries.setdefault(val, []).append((cat, key))

    for val, entries in value_to_entries.items():
        if len(entries) > 1:
            # Keep the most recent, merge others
            entries.sort(key=lambda e: memory[e[0]].get(e[1], {}).get("updated", ""), reverse=True)
            keep_cat, keep_key = entries[0]
            for cat, key in entries[1:]:
                # Could merge or just note conflict
                changes["conflicts"] += 1

    # Clean empty/near-empty entries
    for cat, items in memory.items():
        if not isinstance(items, dict):
            continue
        to_delete = []
        for key, entry in items.items():
            val = entry.get("value", "") if isinstance(entry, dict) else str(entry)
            if not val or len(val.strip()) < 2:
                to_delete.append(key)
        for key in to_delete:
            del items[key]
            changes["cleaned"] += 1

    if changes["cleaned"] > 0:
        save_memory(memory)

    return changes


# ─── Feedback Integration ─────────────────────────────────────────────────────

def record_feedback(query: str, response: str, feedback: str, rating: Optional[int] = None) -> None:
    """Record user feedback for learning."""
    log_path = Path(__file__).resolve().parent.parent / "memory" / "feedback_log.jsonl"
    log_path.parent.mkdir(parents=True, exist_ok=True)

    entry = {
        "timestamp": datetime.now().isoformat(),
        "query": query[:500],
        "response": response[:1000],
        "feedback": feedback[:500],
        "rating": rating  # 1-5 if provided
    }

    try:
        with open(log_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except Exception:
        pass


def get_learning_stats() -> dict:
    """Get statistics about learning system."""
    stats = {
        "corrections": 0,
        "feedback": 0,
        "patterns": 0,
        "memory_size": 0
    }

    try:
        log_path = Path(__file__).resolve().parent.parent / "memory" / "learning_log.jsonl"
        if log_path.exists():
            with open(log_path, "r", encoding="utf-8") as f:
                for line in f:
                    data = json.loads(line)
                    if data.get("type") == "correction":
                        stats["corrections"] += 1

        fb_path = Path(__file__).resolve().parent.parent / "memory" / "feedback_log.jsonl"
        if fb_path.exists():
            with open(fb_path, "r", encoding="utf-8") as f:
                stats["feedback"] = sum(1 for _ in f)

        memory = load_memory()
        stats["memory_size"] = sum(
            len(v) for k, v in memory.items() if isinstance(v, dict)
        )
    except Exception:
        pass

    return stats


# ─── Proactive Learning Hooks ─────────────────────────────────────────────────

async def process_user_message(user_msg: str, last_assistant_msg: str = "") -> list[Correction]:
    """Process incoming user message for corrections and learning."""
    corrections = detect_correction(user_msg, last_assistant_msg)

    for corr in corrections:
        if corr.confidence > 0.5:
            apply_correction(corr)
            print(f"[Learning] Applied correction: {corr.category}/{corr.key} = {corr.corrected_fact}")

    return corrections


async def post_response_hook(query: str, response: str) -> dict:
    """Run after assistant responds - self-critique and schedule follow-ups."""
    # Self-critique
    critique = await self_critique(response, query)

    # If issues found, log for review
    if critique.get("issues"):
        log_path = Path(__file__).resolve().parent.parent / "memory" / "critique_log.jsonl"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with open(log_path, "a", encoding="utf-8") as f:
                f.write(json.dumps({
                    "timestamp": datetime.now().isoformat(),
                    "query": query[:500],
                    "response": response[:1000],
                    "critique": critique
                }, ensure_ascii=False) + "\n")
        except Exception:
            pass

    return critique


# ─── Quick Test ────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    # Test correction detection
    test_pairs = [
        ("Não, meu nome é Gustavo", "Seu nome é João"),
        ("Na verdade eu moro em São Paulo", "Você mora no Rio"),
        ("Não gosto de café, prefiro chá", "Você adora café"),
        ("Minha idade é 30", "Você tem 25 anos"),
        ("O nome da minha irmã é Rafaela", "Sua irmã se chama Maria"),
    ]

    for user_msg, assistant_msg in test_pairs:
        corrs = detect_correction(user_msg, assistant_msg)
        print(f"User: {user_msg}")
        for c in corrs:
            print(f"  → {c.category}/{c.key} = {c.corrected_fact} (conf: {c.confidence})")
        print()