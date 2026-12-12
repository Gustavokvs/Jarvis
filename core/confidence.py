# pyright: reportCallIssue=false, reportArgumentType=false, reportOptionalMemberAccess=false
# pyright: reportAttributeAccessIssue=false, reportOptionalSubscript=false, reportOptionalCall=false
"""
Confidence Scoring & Risk Assessment for Ramma Cognitive Pipeline.

Determines how confident we should be before answering, and what level
of verification is required based on the domain and question type.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum
from typing import Optional


class RiskLevel(Enum):
    """Risk level of providing potentially wrong information."""
    LOW = "low"           # Opinions, preferences, creative tasks
    MEDIUM = "medium"     # General facts, how-to, tech specs
    HIGH = "high"         # Medical, legal, financial, safety-critical
    CRITICAL = "critical" # Life-safety, emergency, irreversible actions


class IntentType(Enum):
    """What the user is actually asking for."""
    FACTUAL = "factual"           # "What's the capital of Brazil?"
    OPINION = "opinion"           # "What do you think about X?"
    ACTION = "action"             # "Open Spotify", "Send message"
    CREATIVE = "creative"         # "Write a poem", "Generate image"
    PROCEDURAL = "procedural"     # "How do I install X?"
    PERSONAL = "personal"         # "What's my sister's name?"
    AMBIGUOUS = "ambiguous"       # Unclear intent


@dataclass
class ConfidenceAssessment:
    """Result of confidence/risk analysis."""
    intent: IntentType
    risk_level: RiskLevel
    base_confidence: float          # 0.0-1.0 before verification
    required_confidence: float      # Threshold to answer directly
    needs_verification: bool        # Whether multi-source check required
    needs_confirmation: bool        # Whether to ask user before acting
    suggested_modes: list[str]      # web_search modes to use
    reasoning: str                  # Human-readable explanation


# ─── Domain Risk Keywords ─────────────────────────────────────────────────────
# Higher risk = more verification required before answering

HIGH_RISK_DOMAINS = {
    "medical": [
        "doença", "sintoma", "tratamento", "medicamento", "remédio", "dose",
        "diagnóstico", "médico", "hospital", "exame", "vacina", "alergia",
        "overdose", "toxicológico", "gravidez", "contraceptivo", "hormônio",
        "pressão arterial", "diabetes", "câncer", "tumor", "infecção",
        "antibiótico", "anti-inflamatório", "psiquiatra", "terapia", "ansiedade",
        "depressão", "suicídio", "emergência", "samu", "primeiros socorros",
        # Emergency symptoms
        "dor no peito", "falta de ar", "desmaio", "convulsão", "sangramento",
        "parada cardíaca", "infarto", "avc", "derrame", "choque anafilático",
        "engasgou", "parou de respirar", "inconsciente", "não respira"
    ],
    "legal": [
        "lei", "artigo", "código", "processo", "ação judicial", "advogado",
        "contrato", "cláusula", "multa", "prisão", "crime", "droga",
        "tráfico", "homicídio", "furto", "roubo", "estelionato", "lavagem",
        "imposto", "receita federal", "cnpj", "cpf", "documento", "certidão",
        "escritura", "inventário", "divórcio", "guarda", "pensão", "alimentos",
        "testamento", "herança", "inventário", "partilha", "doação", "procuração",
        "registro civil", "cartório", "escritura pública", "reconhecimento firma"
    ],
    "financial": [
        "investimento", "ação", "fundo", "etf", "criptomoeda", "bitcoin",
        "corretora", "banco", "empréstimo", "financiamento", "juros",
        "taxa selic", "cdi", "ipca", "inflação", "poupança", "tesouro direto",
        "previdência", "aposentadoria", "inss", "fgts", "pis", "cofins",
        "imposto de renda", "declaração", "malha fina", "restituição"
    ],
    "safety": [
        "incêndio", "explosão", "vazamento", "gás", "elétrico", "choque",
        "curto-circuito", "desabamento", "enchente", "deslizamento",
        "veneno", "tóxico", "radioativo", "radiação", "amianto", "chumbo",
        "arma", "munição", "explosivo", "bomba", "sequestro", "refém"
    ]
}

MEDIUM_RISK_DOMAINS = {
    "technical": [
        "driver", "bios", "uefi", "kernel", "registry", "powershell",
        "command prompt", "terminal", "ssh", "docker", "kubernetes",
        "rede", "ip", "dns", "dhcp", "vpn", "firewall", "porta",
        "overclock", "voltage", "temperatura", "fan", "cooler", "thermal paste"
    ],
    "consumer": [
        "preço", "custa", "valor", "comprar", "loja", "site", "promoção",
        "desconto", "cupom", "frete", "entrega", "garantia", "devolução",
        "avaliação", "review", "nota", "reclame aqui", "procon"
    ],
    "career": [
        "currículo", "entrevista", "salário", "benefícios", "clt", "pj",
        "home office", "remoto", "linkedin", "portfólio", "certificação",
        "curso", "faculdade", "mestrado", "doutorado", "concurso público"
    ]
}


# ─── Intent Classification Patterns ───────────────────────────────────────────

INTENT_PATTERNS = {
    IntentType.FACTUAL: [
        r"^(o que|o que é|qual|quais|quem|quando|onde|quanto|quantos|por que|como)\b",
        r"\b(é|são|foi|foram|existe|existem)\b.*\?",
        r"\b(definição|significado|conceito|definição de)\b",
    ],
    IntentType.PROCEDURAL: [
        r"^(como|como faço|como fazer|como posso|passo a passo|tutorial)\b",
        r"\b(instalar|configurar|configuração|setup|criar|fazer)\b",
        r"\b(guia|manual|instrução|instruções)\b",
    ],
    IntentType.ACTION: [
        r"^(abra|abrir|feche|fechar|execute|executar|rode|rodar|inicie|iniciar)\b",
        r"^(mande|mandar|envie|enviar|ligue|ligar|desligue|desligar)\b",
        r"^(toque|tocar|pare|parar|pause|pausar|pule|pular)\b",
    ],
    IntentType.CREATIVE: [
        r"^(escreva|escrever|crie|criar|gere|gerar|faça|fazer)\b.*\b(poema|história|conto|código|script|imagem|desenho|logo|música|letra)\b",
        r"\b(criativo|invente|imagine|roleplay|personagem)\b",
    ],
    IntentType.PERSONAL: [
        r"\b(minha|meu|meus|minhas)\b.*\b(nome|idade|aniversário|cidade|trabalho|emprego|família|irmã|irmão|mãe|pai|filho|filha|namorada|namorado|esposa|marido)\b",
        r"\b(o que você sabe sobre mim|o que lembra de mim)\b",
    ],
    IntentType.OPINION: [
        r"^(o que acha|o que você acha|qual sua opinião|concorda|discorda)\b",
        r"\b(melhor|pior|recomenda|recomendação|vale a pena|compensa)\b",
    ],
}


# ─── Confidence Thresholds by Risk Level ──────────────────────────────────────

REQUIRED_CONFIDENCE = {
    RiskLevel.LOW: 0.5,       # Opinions, creative - lower bar
    RiskLevel.MEDIUM: 0.7,    # General facts - standard bar
    RiskLevel.HIGH: 0.85,     # Medical/legal/financial - high bar
    RiskLevel.CRITICAL: 0.95, # Life-safety - very high bar
}


def assess_risk_level(query: str) -> RiskLevel:
    """Determine risk level based on query content."""
    q = query.lower()

    # Check critical first (explicit emergency language)
    critical_markers = ["emergência", "urgente", "socorro", "ajuda", "morro", "morrendo",
                        "suicídio", "overdose", "envenenamento", "engasgou", "parou de respirar"]
    if any(m in q for m in critical_markers):
        return RiskLevel.CRITICAL

    # Check high-risk domains
    for domain, keywords in HIGH_RISK_DOMAINS.items():
        if any(kw in q for kw in keywords):
            return RiskLevel.HIGH

    # Check medium-risk domains
    for domain, keywords in MEDIUM_RISK_DOMAINS.items():
        if any(kw in q for kw in keywords):
            return RiskLevel.MEDIUM

    return RiskLevel.LOW


def classify_intent(query: str) -> IntentType:
    """Classify user intent from query."""
    q = query.lower().strip()

    # Check each intent type in priority order
    for intent, patterns in INTENT_PATTERNS.items():
        for pattern in patterns:
            if re.search(pattern, q):
                return intent

    return IntentType.AMBIGUOUS


def get_base_confidence(intent: IntentType, risk: RiskLevel, has_memory: bool = False,
                        has_tools: bool = True) -> float:
    """
    Calculate base confidence before verification.

    Factors:
    - Intent type (actions/personal = high, factual = medium, ambiguous = low)
    - Risk level (higher risk = lower base confidence)
    - Whether we have relevant memory
    - Whether we have tools to verify
    """
    # Base by intent
    intent_base = {
        IntentType.ACTION: 0.95,        # We control the machine
        IntentType.PERSONAL: 0.9 if has_memory else 0.3,  # Memory-dependent
        IntentType.CREATIVE: 0.9,       # Subjective, no "wrong" answer
        IntentType.PROCEDURAL: 0.75,    # Can verify with search
        IntentType.FACTUAL: 0.65,       # Needs verification
        IntentType.OPINION: 0.8,        # Subjective
        IntentType.AMBIGUOUS: 0.3,      # Unclear
    }[intent]

    # Risk penalty
    risk_penalty = {
        RiskLevel.LOW: 0.0,
        RiskLevel.MEDIUM: -0.1,
        RiskLevel.HIGH: -0.25,
        RiskLevel.CRITICAL: -0.4,
    }[risk]

    # Tool bonus (can verify)
    tool_bonus = 0.1 if has_tools else -0.15

    # Memory bonus
    memory_bonus = 0.1 if has_memory else 0.0

    confidence = intent_base + risk_penalty + tool_bonus + memory_bonus
    return max(0.0, min(1.0, confidence))


def assess_confidence(query: str, has_memory: bool = False, has_tools: bool = True) -> ConfidenceAssessment:
    """Full confidence assessment for a user query."""
    intent = classify_intent(query)
    risk = assess_risk_level(query)
    base_conf = get_base_confidence(intent, risk, has_memory, has_tools)
    required = REQUIRED_CONFIDENCE[risk]

    needs_verification = base_conf < required or risk in (RiskLevel.HIGH, RiskLevel.CRITICAL)
    needs_confirmation = risk in (RiskLevel.HIGH, RiskLevel.CRITICAL) and intent != IntentType.ACTION

    # Suggest web_search modes based on intent + risk
    modes = []
    if intent == IntentType.FACTUAL:
        modes = ["research" if risk != RiskLevel.LOW else "search"]
    elif intent == IntentType.PROCEDURAL:
        modes = ["research"]
    elif intent == IntentType.OPINION:
        modes = ["search", "compare"]
    elif risk == RiskLevel.HIGH:
        modes = ["research"]  # Deep research for high-risk
    else:
        modes = ["search"]

    reasoning = (
        f"Intent: {intent.value}, Risk: {risk.value}, "
        f"Base confidence: {base_conf:.0%}, Required: {required:.0%}, "
        f"Verification: {'YES' if needs_verification else 'NO'}, "
        f"Confirmation: {'YES' if needs_confirmation else 'NO'}"
    )

    return ConfidenceAssessment(
        intent=intent,
        risk_level=risk,
        base_confidence=base_conf,
        required_confidence=required,
        needs_verification=needs_verification,
        needs_confirmation=needs_confirmation,
        suggested_modes=modes,
        reasoning=reasoning
    )


def format_confidence_label(confidence: float, risk: RiskLevel) -> str:
    """Generate a human-readable confidence label for the response."""
    if confidence >= 0.9:
        level = "Muito alta"
    elif confidence >= 0.75:
        level = "Alta"
    elif confidence >= 0.6:
        level = "Média"
    elif confidence >= 0.4:
        level = "Baixa"
    else:
        level = "Muito baixa"

    risk_labels = {
        RiskLevel.LOW: "baixo risco",
        RiskLevel.MEDIUM: "risco médio",
        RiskLevel.HIGH: "alto risco (médico/legal/financeiro)",
        RiskLevel.CRITICAL: "risco crítico (segurança de vida)",
    }

    return f"[Confiança: {level} ({confidence:.0%}) — {risk_labels[risk]}]"


# ─── Quick Test ────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    test_queries = [
        "Abra o Spotify",
        "Qual a capital do Brasil?",
        "Que remédio tomo para dor de cabeça?",
        "Como instalo o Python no Windows?",
        "Vale a pena comprar ações da Petrobras?",
        "Meu nome é Gustavo",
        "Escreva um poema sobre o mar",
        "Tenho dor no peito e falta de ar",
        "Qual o preço do iPhone 15?",
        "Como faço um testamento?",
    ]

    for q in test_queries:
        a = assess_confidence(q, has_memory=True)
        label = format_confidence_label(a.base_confidence, a.risk_level)
        print(f"Q: {q}")
        print(f"  → {label}")
        print(f"  → Verify: {a.needs_verification}, Confirm: {a.needs_confirmation}")
        print(f"  → Modes: {a.suggested_modes}")
        print()