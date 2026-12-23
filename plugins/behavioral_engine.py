# pyright: reportCallIssue=false, reportArgumentType=false, reportOptionalMemberAccess=false
# pyright: reportAttributeAccessIssue=false, reportOptionalSubscript=false, reportOptionalCall=false
"""
Behavioral Engine — Aprende rotinas, preferências, contextos e age proativamente.

100% local: roda em background, aprende com cada ação do usuário.
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

# Lazy imports
from core.lazyimport import LazyModule, installed

_NUMPY = installed("numpy")
numpy = LazyModule("numpy") if _NUMPY else None

# Config - BASE_DIR aponta para a raiz do projeto (plugins/..)
BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "memory" / "behavioral"
DATA_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH = DATA_DIR / "behavioral.db"

# Thresholds
MIN_OCCURRENCES = 3          # Mínimo de ocorrências para considerar padrão
CONFIDENCE_THRESHOLD = 0.75  # Confiança mínima para sugerir ação
PATTERN_WINDOW_DAYS = 30     # Janela de análise (dias)
MAX_SUGGESTIONS = 5          # Máximo de sugestões proativas


@dataclass
class ActionRecord:
    """Registro de uma ação do usuário."""
    timestamp: float
    action_type: str          # ex: "open_app", "run_command", "web_search", "file_open"
    action_detail: str        # ex: "vscode", "git commit", "python tutorial"
    context: Dict[str, Any]   # hora, dia_semana, apps_abertos, localização, etc.
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass
class Pattern:
    """Padrão comportamental detectado."""
    id: str
    name: str
    trigger: Dict[str, Any]      # Condições que disparam o padrão
    action: Dict[str, Any]       # Ação sugerida
    occurrences: int
    confidence: float            # 0-1
    last_seen: float
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass
class ProactiveAction:
    """Ação proativa sugerida."""
    trigger: str
    action: Dict[str, Any]
    reasoning: str
    confidence: float
    pattern_id: str


class PatternMiner:
    """Minera padrões comportamentais dos logs de ações."""

    def __init__(self, db_path: Path = DB_PATH):
        self.db_path = db_path
        self._init_db()
        self._lock = threading.Lock()

    def _init_db(self):
        with sqlite3.connect(self.db_path) as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS actions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp REAL NOT NULL,
                    action_type TEXT NOT NULL,
                    action_detail TEXT NOT NULL,
                    context TEXT NOT NULL,  -- JSON
                    metadata TEXT           -- JSON
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS patterns (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    trigger TEXT NOT NULL,    -- JSON
                    action TEXT NOT NULL,     -- JSON
                    occurrences INTEGER NOT NULL,
                    confidence REAL NOT NULL,
                    last_seen REAL NOT NULL,
                    metadata TEXT             -- JSON
                )
            """)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_actions_time ON actions(timestamp)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_actions_type ON actions(action_type)")

    def record(self, action: ActionRecord):
        """Registra uma ação do usuário."""
        with self._lock:
            with sqlite3.connect(self.db_path) as conn:
                conn.execute(
                    "INSERT INTO actions (timestamp, action_type, action_detail, context, metadata) VALUES (?, ?, ?, ?, ?)",
                    (
                        action.timestamp,
                        action.action_type,
                        action.action_detail,
                        json.dumps(action.context),
                        json.dumps(action.metadata)
                    )
                )

    def get_recent_actions(self, days: int = PATTERN_WINDOW_DAYS) -> List[ActionRecord]:
        """Recupera ações recentes."""
        cutoff = time.time() - (days * 86400)
        with sqlite3.connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT * FROM actions WHERE timestamp > ? ORDER BY timestamp DESC",
                (cutoff,)
            ).fetchall()

        actions = []
        for row in rows:
            actions.append(ActionRecord(
                timestamp=row["timestamp"],
                action_type=row["action_type"],
                action_detail=row["action_detail"],
                context=json.loads(row["context"]),
                metadata=json.loads(row["metadata"]) if row["metadata"] else {}
            ))
        return actions

    def mine_patterns(self) -> List[Pattern]:
        """Minera padrões dos dados recentes."""
        actions = self.get_recent_actions()
        if len(actions) < MIN_OCCURRENCES:
            return []

        patterns = []

        # 1. Padrões temporais: ação em horário/dia específico
        patterns.extend(self._mine_temporal_patterns(actions))

        # 2. Padrões sequenciais: ação A seguida de ação B
        patterns.extend(self._mine_sequential_patterns(actions))

        # 3. Padrões contextuais: ação quando certos apps estão abertos
        patterns.extend(self._mine_contextual_patterns(actions))

        # Salva padrões no banco
        self._save_patterns(patterns)

        return patterns

    def _mine_temporal_patterns(self, actions: List[ActionRecord]) -> List[Pattern]:
        """Detecta padrões baseados em hora/dia da semana."""
        patterns = []

        # Agrupa por (ação, hora, dia_semana)
        groups = defaultdict(list)
        for a in actions:
            dt = datetime.fromtimestamp(a.timestamp)
            key = (a.action_type, a.action_detail, dt.hour, dt.weekday())
            groups[key].append(a)

        for (action_type, action_detail, hour, weekday), group in groups.items():
            if len(group) >= MIN_OCCURRENCES:
                # Calcula confiança baseada em consistência
                timestamps = [a.timestamp for a in group]
                intervals = [timestamps[i] - timestamps[i+1] for i in range(len(timestamps)-1)]
                avg_interval = sum(intervals) / len(intervals) if intervals else 86400

                # Confiança alta se intervalos são regulares (diários/semanais)
                regularity = 1.0 - min(1.0, abs(avg_interval - 86400) / 86400)  # próximo de 24h
                confidence = min(1.0, (len(group) / 10) * 0.5 + regularity * 0.5)

                if confidence >= CONFIDENCE_THRESHOLD:
                    pattern_id = f"temporal_{action_type}_{action_detail}_{hour}_{weekday}"
                    patterns.append(Pattern(
                        id=pattern_id,
                        name=f"{action_type}: {action_detail} às {hour}h (dia {weekday})",
                        trigger={"hour": hour, "weekday": weekday},
                        action={"type": action_type, "detail": action_detail},
                        occurrences=len(group),
                        confidence=confidence,
                        last_seen=max(a.timestamp for a in group),
                        metadata={"avg_interval_hours": avg_interval / 3600}
                    ))

        return patterns

    def _mine_sequential_patterns(self, actions: List[ActionRecord]) -> List[Pattern]:
        """Detecta sequências: ação A → ação B."""
        patterns = []

        # Ordena por tempo
        sorted_actions = sorted(actions, key=lambda a: a.timestamp)

        # Janela de 5 minutos para considerar sequência
        window = 300

        for i in range(len(sorted_actions) - 1):
            a1 = sorted_actions[i]
            a2 = sorted_actions[i + 1]

            if a2.timestamp - a1.timestamp <= window:
                key = (a1.action_type, a1.action_detail, a2.action_type, a2.action_detail)
                # Conta ocorrências desta sequência
                count = sum(1 for j in range(len(sorted_actions) - 1)
                           if (sorted_actions[j].action_type, sorted_actions[j].action_detail,
                               sorted_actions[j+1].action_type, sorted_actions[j+1].action_detail) == key
                           and sorted_actions[j+1].timestamp - sorted_actions[j].timestamp <= window)

                if count >= MIN_OCCURRENCES:
                    pattern_id = f"seq_{a1.action_type}_{a1.action_detail}_{a2.action_type}_{a2.action_detail}"
                    confidence = min(1.0, count / 10)

                    if confidence >= CONFIDENCE_THRESHOLD:
                        patterns.append(Pattern(
                            id=pattern_id,
                            name=f"{a1.action_type}:{a1.action_detail} → {a2.action_type}:{a2.action_detail}",
                            trigger={"previous_action": f"{a1.action_type}:{a1.action_detail}"},
                            action={"type": a2.action_type, "detail": a2.action_detail},
                            occurrences=count,
                            confidence=confidence,
                            last_seen=a2.timestamp
                        ))

        return patterns

    def _mine_contextual_patterns(self, actions: List[ActionRecord]) -> List[Pattern]:
        """Detecta padrões baseados em contexto (apps abertos, etc)."""
        patterns = []

        # Extrai apps abertos do contexto
        context_actions = []
        for a in actions:
            apps = a.context.get("open_apps", [])
            if apps:
                context_actions.append((a, tuple(sorted(apps))))

        if not context_actions:
            return patterns

        # Agrupa por (apps_abertos, ação)
        groups = defaultdict(list)
        for action, apps in context_actions:
            key = (apps, action.action_type, action.action_detail)
            groups[key].append(action)

        for (apps, action_type, action_detail), group in groups.items():
            if len(group) >= MIN_OCCURRENCES:
                # Confiança baseada em quão específica é a combinação
                specificity = min(1.0, len(apps) / 5)  # mais apps = mais específico
                frequency = min(1.0, len(group) / 10)
                confidence = (specificity * 0.4 + frequency * 0.6)

                if confidence >= CONFIDENCE_THRESHOLD:
                    pattern_id = f"ctx_{'_'.join(apps)}_{action_type}_{action_detail}"
                    patterns.append(Pattern(
                        id=pattern_id,
                        name=f"Quando {', '.join(apps)} abertos → {action_type}:{action_detail}",
                        trigger={"open_apps": list(apps)},
                        action={"type": action_type, "detail": action_detail},
                        occurrences=len(group),
                        confidence=confidence,
                        last_seen=max(a.timestamp for a in group),
                        metadata={"apps": list(apps)}
                    ))

        return patterns

    def _save_patterns(self, patterns: List[Pattern]):
        """Salva padrões no banco."""
        with self._lock:
            with sqlite3.connect(self.db_path) as conn:
                for p in patterns:
                    conn.execute("""
                        INSERT OR REPLACE INTO patterns
                        (id, name, trigger, action, occurrences, confidence, last_seen, metadata)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """, (
                        p.id, p.name,
                        json.dumps(p.trigger), json.dumps(p.action),
                        p.occurrences, p.confidence, p.last_seen,
                        json.dumps(p.metadata)
                    ))

    def get_patterns(self, min_confidence: float = CONFIDENCE_THRESHOLD) -> List[Pattern]:
        """Recupera padrões salvos."""
        with sqlite3.connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT * FROM patterns WHERE confidence >= ? ORDER BY confidence DESC",
                (min_confidence,)
            ).fetchall()

        patterns = []
        for row in rows:
            patterns.append(Pattern(
                id=row["id"],
                name=row["name"],
                trigger=json.loads(row["trigger"]),
                action=json.loads(row["action"]),
                occurrences=row["occurrences"],
                confidence=row["confidence"],
                last_seen=row["last_seen"],
                metadata=json.loads(row["metadata"]) if row["metadata"] else {}
            ))
        return patterns


class RoutinePredictor:
    """Prevê próximas ações baseadas em padrões e contexto atual."""

    def __init__(self, pattern_miner: PatternMiner):
        self.miner = pattern_miner

    def predict(self, current_context: Dict[str, Any]) -> List[ProactiveAction]:
        """Gera sugestões proativas para o contexto atual."""
        patterns = self.miner.get_patterns()
        now = datetime.now()
        current_hour = now.hour
        current_weekday = now.weekday()
        current_apps = set(current_context.get("open_apps", []))

        suggestions = []

        for pattern in patterns:
            # Verifica se trigger corresponde ao contexto atual
            match_score = self._match_trigger(pattern.trigger, {
                "hour": current_hour,
                "weekday": current_weekday,
                "open_apps": current_apps
            })

            if match_score > 0:
                confidence = pattern.confidence * match_score
                if confidence >= CONFIDENCE_THRESHOLD:
                    suggestions.append(ProactiveAction(
                        trigger=pattern.name,
                        action=pattern.action,
                        reasoning=self._generate_reasoning(pattern, current_context),
                        confidence=confidence,
                        pattern_id=pattern.id
                    ))

        # Ordena por confiança e limita
        suggestions.sort(key=lambda s: s.confidence, reverse=True)
        return suggestions[:MAX_SUGGESTIONS]

    def _match_trigger(self, trigger: Dict, context: Dict) -> float:
        """Calcula score de correspondência (0-1) entre trigger e contexto."""
        score = 0.0
        weights = 0.0

        # Hora
        if "hour" in trigger:
            weights += 1.0
            target_hour = trigger["hour"]
            current_hour = context.get("hour", -1)
            if current_hour == target_hour:
                score += 1.0
            elif abs(current_hour - target_hour) <= 1:
                score += 0.5

        # Dia da semana
        if "weekday" in trigger:
            weights += 1.0
            if context.get("weekday") == trigger["weekday"]:
                score += 1.0

        # Apps abertos
        if "open_apps" in trigger:
            weights += 1.0
            trigger_apps = set(trigger["open_apps"])
            current_apps = context.get("open_apps", set())
            if trigger_apps:
                overlap = len(trigger_apps & current_apps) / len(trigger_apps)
                score += overlap

        # Ação anterior
        if "previous_action" in trigger:
            weights += 1.0
            if context.get("last_action") == trigger["previous_action"]:
                score += 1.0

        return score / weights if weights > 0 else 0.0

    def _generate_reasoning(self, pattern: Pattern, context: Dict) -> str:
        """Gera explicação em linguagem natural."""
        parts = []

        if "hour" in pattern.trigger:
            parts.append(f"costuma fazer isso às {pattern.trigger['hour']}h")
        if "weekday" in pattern.trigger:
            days = ["seg", "ter", "qua", "qui", "sex", "sáb", "dom"]
            parts.append(f"nas {days[pattern.trigger['weekday']]}")
        if "open_apps" in pattern.trigger:
            parts.append(f"quando {', '.join(pattern.trigger['open_apps'])} estão abertos")
        if "previous_action" in pattern.trigger:
            parts.append(f"depois de {pattern.trigger['previous_action']}")

        trigger_str = ", ".join(parts) if parts else "padrão detectado"
        action_str = f"{pattern.action.get('type', '')}: {pattern.action.get('detail', '')}"

        return f"Você {trigger_str} → {action_str} (confiança: {pattern.confidence:.0%})"


class ContextBuilder:
    """Constrói contexto atual do usuário."""

    def __init__(self):
        self._cache: Dict[str, Any] = {}
        self._cache_time = 0
        self._cache_ttl = 30  # segundos

    def build(self, force_refresh: bool = False) -> Dict[str, Any]:
        """Constrói contexto atual."""
        now = time.time()
        if not force_refresh and now - self._cache_time < self._cache_ttl:
            return self._cache

        ctx = {
            "timestamp": now,
            "hour": datetime.now().hour,
            "weekday": datetime.now().weekday(),
            "open_apps": self._get_open_apps(),
            "active_window": self._get_active_window(),
            "cpu_percent": self._get_cpu_percent(),
            "memory_percent": self._get_memory_percent(),
        }

        self._cache = ctx
        self._cache_time = now
        return ctx

    def _get_open_apps(self) -> List[str]:
        """Lista apps/janelas abertas (Windows)."""
        apps = []
        try:
            import psutil
            for proc in psutil.process_iter(['name']):
                name = proc.info['name']
                if name and name.endswith('.exe'):
                    apps.append(name[:-4].lower())
        except Exception:
            pass
        return list(set(apps))  # unique

    def _get_active_window(self) -> Optional[str]:
        """Janela ativa no Windows."""
        try:
            import win32gui
            hwnd = win32gui.GetForegroundWindow()
            if hwnd:
                return win32gui.GetWindowText(hwnd)
        except Exception:
            pass
        return None

    def _get_cpu_percent(self) -> float:
        try:
            import psutil
            return psutil.cpu_percent(interval=0.1)
        except Exception:
            return 0.0

    def _get_memory_percent(self) -> float:
        try:
            import psutil
            return psutil.virtual_memory().percent
        except Exception:
            return 0.0


class BehavioralEngine:
    """
    Engine principal: aprende com ações do usuário e sugere proativamente.
    """

    def __init__(self, memory, config: Optional[Dict] = None):
        self.memory = memory
        self.config = config or {}
        self.miner = PatternMiner()
        self.predictor = RoutinePredictor(self.miner)
        self.context = ContextBuilder()

        # Callback para notificar sugestões
        self.on_suggestion: Optional[Callable[[ProactiveAction], None]] = None

        # Thread de background
        self._running = False
        self._thread: Optional[threading.Thread] = None
        self._interval = self.config.get("check_interval_seconds", 300)  # 5 min

    def start(self):
        """Inicia engine em background."""
        if self._running:
            return
        self._running = True
        self._thread = threading.Thread(target=self._loop, daemon=True, name="BehavioralEngine")
        self._thread.start()
        print("[BehavioralEngine] Iniciado")

    def stop(self):
        """Para engine."""
        self._running = False
        if self._thread:
            self._thread.join(timeout=5)
        print("[BehavioralEngine] Parado")

    def on_user_action(self, action: str, detail: str, context: Optional[Dict] = None, metadata: Optional[Dict] = None):
        """Chamado a CADA ação do usuário (hook no action_loader)."""
        # Constrói contexto se não fornecido
        if context is None:
            context = self.context.build()

        record = ActionRecord(
            timestamp=time.time(),
            action_type=action,
            action_detail=detail,
            context=context,
            metadata=metadata or {}
        )

        self.miner.record(record)

    def get_proactive_suggestions(self) -> List[ProactiveAction]:
        """Retorna sugestões proativas para o momento atual."""
        current_context = self.context.build()
        return self.predictor.predict(current_context)

    def _loop(self):
        """Loop de background: minera padrões periodicamente."""
        while self._running:
            try:
                # Minera novos padrões
                patterns = self.miner.mine_patterns()
                if patterns:
                    print(f"[BehavioralEngine] {len(patterns)} padrões atualizados")

                # Verifica sugestões proativas
                suggestions = self.get_proactive_suggestions()
                for s in suggestions:
                    if self.on_suggestion:
                        try:
                            self.on_suggestion(s)
                        except Exception as e:
                            print(f"[BehavioralEngine] Erro no callback: {e}")

            except Exception as e:
                print(f"[BehavioralEngine] Erro no loop: {e}")

            # Sleep com verificação de parada
            for _ in range(self._interval):
                if not self._running:
                    break
                time.sleep(1)


# Global instance
_engine: Optional[BehavioralEngine] = None
_engine_lock = threading.Lock()


def get_behavioral_engine(memory=None, config: Optional[Dict] = None) -> BehavioralEngine:
    global _engine
    with _engine_lock:
        if _engine is None:
            if memory is None:
                raise ValueError("Primeira chamada requer memory")
            _engine = BehavioralEngine(memory, config)
        return _engine


def shutdown_behavioral_engine():
    global _engine
    with _engine_lock:
        if _engine:
            _engine.stop()
            _engine = None


# Tool Handler
def behavioral_engine_tool(
    parameters: dict,
    response=None,
    player=None,
    session_memory=None
) -> str:
    """
    Controla o Behavioral Engine.

    Operações:
    - start: inicia engine
    - stop: para engine
    - status: mostra status e padrões
    - suggestions: mostra sugestões proativas atuais
    - patterns: lista padrões aprendidos
    - record: registra ação manual (action, detail, context)
    """
    params = parameters or {}
    op = params.get("operation", "status").lower()

    from main import get_jarvis_instance
    jarvis = get_jarvis_instance()

    if not jarvis or not hasattr(jarvis, '_memory'):
        return "❌ Memória do JARVIS não disponível"

    engine = get_behavioral_engine(jarvis._memory)

    if op == "start":
        engine.start()
        return "✅ Behavioral Engine iniciado"

    elif op == "stop":
        engine.stop()
        return "🛑 Behavioral Engine parado"

    elif op == "status":
        ctx = engine.context.build()
        patterns = engine.miner.get_patterns()
        return (
            f"📊 **Behavioral Engine**\n"
            f"  Status: {'🟢 Rodando' if engine._running else '🔴 Parado'}\n"
            f"  Contexto: {ctx['hour']}h, dia {ctx['weekday']}, apps: {len(ctx['open_apps'])}\n"
            f"  Padrões aprendidos: {len(patterns)}"
        )

    elif op == "suggestions":
        suggestions = engine.get_proactive_suggestions()
        if not suggestions:
            return "💡 Nenhuma sugestão proativa no momento"

        lines = ["💡 **Sugestões Proativas:**"]
        for i, s in enumerate(suggestions, 1):
            lines.append(f"  {i}. [{s.confidence:.0%}] {s.reasoning}")
            lines.append(f"     Ação: {s.action}")
        return "\n".join(lines)

    elif op == "patterns":
        patterns = engine.miner.get_patterns()
        if not patterns:
            return "📭 Nenhum padrão aprendido ainda"

        lines = [f"🧠 **Padrões Aprendidos ({len(patterns)}):**"]
        for p in patterns[:10]:
            lines.append(f"  • [{p.confidence:.0%}] {p.name} ({p.occurrences}x)")
        return "\n".join(lines)

    elif op == "record":
        action = params.get("action", "")
        detail = params.get("detail", "")
        context = params.get("context")
        if not action or not detail:
            return "Forneça 'action' e 'detail'"
        engine.on_user_action(action, detail, context)
        return f"✅ Registrado: {action}:{detail}"

    return "Operações: start, stop, status, suggestions, patterns, record(action, detail, context)"


PLUGIN = {
    "name": "behavioral_engine",
    "description": "Aprende rotinas e preferências do usuário, sugere ações proativamente. Operações: start, stop, status, suggestions, patterns, record(action, detail, context). Exemplo: aprende que você abre VS Code às 9h e sugere 'preparar bancada'.",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "operation": {"type": "STRING", "description": "start | stop | status | suggestions | patterns | record"},
            "action": {"type": "STRING", "description": "Tipo da ação (record)"},
            "detail": {"type": "STRING", "description": "Detalhe da ação (record)"},
            "context": {"type": "OBJECT", "description": "Contexto opcional (record)"},
        },
        "required": ["operation"],
    },
    "handler": behavioral_engine_tool,
}


if __name__ == "__main__":
    print("=== Teste Behavioral Engine ===")
    print("Requer instância do JARVIS com memória para teste completo.")


# Required by plugin loader
run = behavioral_engine_tool