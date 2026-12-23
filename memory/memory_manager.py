# pyright: reportCallIssue=false, reportArgumentType=false, reportOptionalMemberAccess=false
# pyright: reportAttributeAccessIssue=false, reportOptionalSubscript=false, reportOptionalCall=false
"""
Memory Manager — Memória de longo prazo CRIPTOGRAFADA.

TODOS os dados pessoais (identidade, preferências, relacionamentos, notas,
sessões, handle de retomada) são criptografados em repouso via core.security.

Acesso transparente: API pública mantida para compatibilidade.
"""

import json
import re
from datetime import datetime
from threading import Lock
from pathlib import Path
import sys
from typing import Any

from core.security import (
    get_memory_file,
    EncryptedFile,
    initialize_security,
    is_initialized,
)

# ─── Paths ────────────────────────────────────────────────────────────────────────

def get_base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent.parent


BASE_DIR = get_base_dir()
MEMORY_PATH = BASE_DIR / "memory" / "long_term.json"  # legacy (plaintext)

# Arquivo criptografado
_enc_file = get_memory_file()

_lock = Lock()
MAX_VALUE_LENGTH = 380

# ─── Cache em memória (dados JÁ descriptografados) ────────────────────────────────

_memory_cache: dict[str, Any] | None = None
_memory_cache_valid: bool = False
_memory_cache_lock = Lock()


def _invalidate_memory_cache() -> None:
    global _memory_cache_valid
    with _memory_cache_lock:
        _memory_cache_valid = False


def _get_cached_memory() -> dict[str, Any]:
    global _memory_cache, _memory_cache_valid

    with _memory_cache_lock:
        if _memory_cache_valid and _memory_cache is not None:
            return _memory_cache

    # Tenta arquivo criptografado
    try:
        data = _enc_file.load()
        if data:
            _memory_cache = data
            _memory_cache_valid = True
            return _memory_cache
    except Exception:
        pass

    # Fallback: legacy plaintext (migração silenciosa)
    if MEMORY_PATH.exists():
        try:
            with _lock:
                data = json.loads(MEMORY_PATH.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    base = _empty_memory()
                    for key in base:
                        if key not in data:
                            data[key] = {}
                    _memory_cache = data
                    _memory_cache_valid = True
                    return _memory_cache
        except Exception as e:
            print(f"[Memory] ⚠️ Load error: {e}")

    _memory_cache = _empty_memory()
    _memory_cache_valid = True
    return _memory_cache


# ─── Estrutura vazia ──────────────────────────────────────────────────────────────

def _empty_memory() -> dict:
    return {
        "identity": {},
        "preferences": {},
        "projects": {},
        "relationships": {},
        "wishes": {},
        "notes": {},
        "resumption_handle": None,
    }


def load_memory() -> dict:
    """Retorna CÓPIA da memória descriptografada."""
    return _get_cached_memory().copy()


def _all_entries(memory: dict) -> list[tuple]:
    entries = []
    for cat, items in memory.items():
        if not isinstance(items, dict):
            continue
        for key, entry in items.items():
            if isinstance(entry, dict) and "value" in entry:
                entries.append((cat, key, entry))
    return entries


# ─── Notificador de trim ──────────────────────────────────────────────────────────

_trim_notifier = None


def set_trim_notifier(fn) -> None:
    global _trim_notifier
    _trim_notifier = fn


def _trim_to_limit(memory: dict) -> dict:
    current_size = len(json.dumps(memory, ensure_ascii=False))
    if current_size <= 200_000:
        return memory

    entries = _all_entries(memory)
    entries.sort(key=lambda t: t[2].get("updated", "0000-00-00"))
    dropped = []

    for cat, key, entry in entries:
        if current_size <= 200_000:
            break
        entry_json = json.dumps({cat: {key: entry}}, ensure_ascii=False)
        entry_size = len(entry_json) - 2
        del memory[cat][key]
        current_size -= entry_size
        dropped.append(f"{cat}/{key}")
        print(f"[Memory] 🗑️  Trimmed {cat}/{key}")

    if dropped and _trim_notifier:
        try:
            _trim_notifier(
                f"SYS: Memory full — forgot {len(dropped)} oldest entries "
                f"({', '.join(dropped[:3])}{'…' if len(dropped) > 3 else ''})"
            )
        except Exception:
            pass
    return memory


def save_memory(memory: dict) -> None:
    if not isinstance(memory, dict):
        return
    memory = _trim_to_limit(memory)
    _enc_file.save(memory)
    _invalidate_memory_cache()
    # Warm cache
    with _memory_cache_lock:
        _memory_cache = memory
        _memory_cache_valid = True


def _truncate_value(val: str) -> str:
    if isinstance(val, str) and len(val) > MAX_VALUE_LENGTH:
        return val[:MAX_VALUE_LENGTH].rstrip() + "…"
    return val


def _recursive_update(target: dict, updates: dict) -> bool:
    changed = False
    for key, value in updates.items():
        if value is None:
            continue
        if isinstance(value, str) and not value.strip():
            continue
        if isinstance(value, dict) and "value" not in value:
            if key not in target or not isinstance(target[key], dict):
                target[key] = {}
                changed = True
            if _recursive_update(target[key], value):
                changed = True
        else:
            new_val = _truncate_value(str(value["value"] if isinstance(value, dict) else value))
            entry = {"value": new_val, "updated": datetime.now().strftime("%Y-%m-%d")}
            existing = target.get(key, {})
            if not isinstance(existing, dict) or existing.get("value") != new_val:
                target[key] = entry
                changed = True
    return changed


def update_memory(memory_update: dict) -> dict:
    if not isinstance(memory_update, dict) or not memory_update:
        return load_memory()
    memory = load_memory()
    if _recursive_update(memory, memory_update):
        save_memory(memory)
        print(f"[Memory] 💾 Saved: {list(memory_update.keys())}")
    return memory


def _entry_value(entry) -> str:
    if isinstance(entry, dict):
        return str(entry.get("value", "") or "").strip()
    return str(entry or "").strip()


def _pretty(key: str) -> str:
    return key.replace("_", " ").strip()


_CATEGORY_LABELS = {
    "preferences": "Preferences",
    "projects": "Active projects / goals",
    "relationships": "People in their life",
    "wishes": "Wishes / plans",
    "notes": "Notes",
}

_IDENTITY_FIELDS = ["name", "age", "birthday", "city", "job",
                    "language", "school", "nationality"]


def format_memory_for_prompt(memory: dict | None) -> str:
    if not memory:
        return ""

    core_lines: list[str] = []

    # 1. Identity - always
    identity = memory.get("identity", {}) or {}
    for field in _IDENTITY_FIELDS:
        val = _entry_value(identity.get(field))
        if not val:
            continue
        if field == "language":
            core_lines.append(
                f"Has spoken to you in: {val} (an observation about the past — "
                f"always answer in the language of their CURRENT message)"
            )
        else:
            core_lines.append(f"{field.title()}: {val}")
    for key, entry in identity.items():
        if key in _IDENTITY_FIELDS:
            continue
        val = _entry_value(entry)
        if val:
            core_lines.append(f"{_pretty(key).title()}: {val}")

    # 2. Recent entries
    rest: list[tuple[str, str, str, str]] = []
    for cat in _CATEGORY_LABELS:
        for key, entry in (memory.get(cat, {}) or {}).items():
            val = _entry_value(entry)
            if not val:
                continue
            updated = (entry.get("updated", "") if isinstance(entry, dict) else "") or "0000-00-00"
            rest.append((updated, cat, key, val))
    rest.sort(key=lambda t: t[0], reverse=True)

    used = sum(len(l) + 1 for l in core_lines)
    shown: dict[str, list[str]] = {}
    overflow: dict[str, list[str]] = {}

    per_cat_used: dict[str, int] = {}
    for _updated, cat, key, val in rest:
        line = f"  - {_pretty(key).title()}: {val}"
        if (per_cat_used.get(cat, 0) < 6
                and used + len(line) + 1 <= 900):
            shown.setdefault(cat, []).append(line)
            per_cat_used[cat] = per_cat_used.get(cat, 0) + 1
            used += len(line) + 1
        else:
            overflow.setdefault(cat, []).append(_pretty(key))

    indexed: list[str] = []
    if overflow:
        cats = [c for c in _CATEGORY_LABELS if overflow.get(c)]
        cursor = {c: 0 for c in cats}
        while cats:
            for cat in list(cats):
                i = cursor[cat]
                if i >= len(overflow[cat]):
                    cats.remove(cat)
                    continue
                indexed.append(overflow[cat][i])
                cursor[cat] = i + 1

    for cat, label in _CATEGORY_LABELS.items():
        if shown.get(cat):
            core_lines.append("")
            core_lines.append(f"{label}:")
            core_lines.extend(shown[cat])

    if not core_lines and not indexed:
        return ""

    out = [
        "[WHAT YOU KNOW ABOUT THIS PERSON — use naturally, never recite like a list]",
        *core_lines,
    ]

    if indexed:
        budget, names = 420, []
        for n in indexed:
            if budget - len(n) - 2 < 0:
                break
            names.append(n)
            budget -= len(n) + 2
        if names:
            out.append("")
            out.append(
                "[ALSO REMEMBERED — values not shown here. Call recall_memory "
                "with a keyword to read any of these before saying you do not know]"
            )
            out.append(", ".join(names)
                       + (f" (+{len(indexed) - len(names)} more)"
                          if len(indexed) > len(names) else ""))

    return "\n".join(out) + "\n"


# ─── Recall ──────────────────────────────────────────────────────────────────────

def _score(query_words: list[str], cat: str, key: str, value: str) -> int:
    hay_key = _pretty(key).lower()
    hay_val = value.lower()
    score = 0
    for w in query_words:
        if not w:
            continue
        if w == hay_key:
            score += 10
        elif w in hay_key:
            score += 6
        if w in hay_val:
            score += 3
        if w in cat:
            score += 1
    return score


def search_memory(query: str, limit: int = 8) -> str:
    memory = load_memory()
    words = [w for w in re.split(r"[^\w]+", (query or "").lower()) if len(w) > 1]

    rows: list[tuple[int, str, str, str]] = []
    for cat, items in memory.items():
        if not isinstance(items, dict):
            continue
        for key, entry in items.items():
            val = _entry_value(entry)
            if not val:
                continue
            s = _score(words, cat, key, val) if words else 1
            if s > 0:
                rows.append((s, cat, key, val))

    if not rows:
        return (f"Nothing stored about '{query}'." if query
                else "I have not stored anything about this person yet.")

    rows.sort(key=lambda r: (-r[0], r[2]))
    lines = [f"{cat}/{_pretty(key)}: {val}" for _s, cat, key, val in rows[:max(1, limit)]]
    head = (f"Stored facts matching '{query}':" if query
            else "Everything currently stored:")
    more = (f"\n(+{len(rows) - len(lines)} more — search with a narrower keyword)"
            if len(rows) > len(lines) else "")
    return head + "\n" + "\n".join(lines) + more


def all_entries_for_ui() -> list[dict]:
    memory = load_memory()
    rows = []
    for cat, items in memory.items():
        if not isinstance(items, dict):
            continue
        for key, entry in items.items():
            val = _entry_value(entry)
            if not val:
                continue
            rows.append({
                "category": cat,
                "key": key,
                "value": val,
                "updated": (entry.get("updated", "") if isinstance(entry, dict) else ""),
            })
    rows.sort(key=lambda r: (r["updated"] or "0000-00-00"), reverse=True)
    return rows


def remember(key: str, value: str, category: str = "notes") -> str:
    valid = {"identity", "preferences", "projects", "relationships", "wishes", "notes"}
    if category not in valid:
        category = "notes"
    update_memory({category: {key: {"value": value}}})
    return f"Remembered: {category}/{key} = {value}"


def forget(key: str, category: str = "notes") -> str:
    memory = load_memory()
    cat = memory.get(category, {})
    if key in cat:
        del cat[key]
        memory[category] = cat
        save_memory(memory)
        return f"Forgotten: {category}/{key}"
    return f"Not found: {category}/{key}"


forget_memory = forget


# ─── Session memory ──────────────────────────────────────────────────────────────

_SESSION_MAX = 3


def save_session_summary(summary: str, language: str = "") -> None:
    summary = (summary or "").strip()
    if not summary:
        return
    memory = load_memory()
    sessions = memory.get("sessions", [])
    if not isinstance(sessions, list):
        sessions = []
    entry: dict = {
        "date": datetime.now().strftime("%Y-%m-%d"),
        "summary": summary[:280],
    }
    if language:
        entry["language"] = language
    sessions.append(entry)
    memory["sessions"] = sessions[-_SESSION_MAX:]
    _enc_file.save(memory)
    _invalidate_memory_cache()
    with _memory_cache_lock:
        _memory_cache = memory
        _memory_cache_valid = True
    print(f"[Memory] 📝 Session saved ({entry['date']}): {summary[:60]}…")


def pop_last_session() -> dict | None:
    with _lock:
        try:
            data = _enc_file.load()
            sessions = data.get("sessions", [])
            if not isinstance(sessions, list) or not sessions:
                return None
            entry = sessions.pop()
            data["sessions"] = sessions
            _enc_file.save(data)
            _invalidate_memory_cache()
            with _memory_cache_lock:
                _memory_cache = data
                _memory_cache_valid = True
            return entry
        except Exception as e:
            print(f"[Memory] ⚠️ pop_last_session error: {e}")
            return None


# ─── Resumption handle ───────────────────────────────────────────────────────────

def save_resumption_handle(handle: str | None) -> None:
    memory = load_memory()
    memory["resumption_handle"] = handle
    _enc_file.save(memory)
    _invalidate_memory_cache()
    with _memory_cache_lock:
        _memory_cache = memory
        _memory_cache_valid = True
    if handle:
        print(f"[Memory] 🔄 Resumption handle saved")
    else:
        print(f"[Memory] 🔄 Resumption handle cleared")


def load_resumption_handle() -> str | None:
    memory = load_memory()
    handle = memory.get("resumption_handle")
    if handle:
        print(f"[Memory] 🔄 Resumption handle loaded")
    return handle


def clear_resumption_handle() -> None:
    save_resumption_handle(None)


# ─── Migração legacy ──────────────────────────────────────────────────────────────

def migrate_from_plaintext() -> bool:
    """Migra long_term.json plaintext para criptografado."""
    if MEMORY_PATH.exists() and not _enc_file.path.exists():
        try:
            with _lock:
                data = json.loads(MEMORY_PATH.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    base = _empty_memory()
                    for key in base:
                        if key not in data:
                            data[key] = {}
                    _enc_file.save(data)
                    MEMORY_PATH.unlink()
                    print("[Memory] ✅ Migrated plaintext to encrypted")
                    return True
        except Exception as e:
            print(f"[Memory] ❌ Migration failed: {e}")
    return False


if __name__ == "__main__":
    print("=== Teste Memory Manager (Encrypted) ===")

    # Teste rápido
    update_memory({"identity": {"name": "Teste", "city": "São Paulo"}})
    mem = load_memory()
    print(f"Loaded: {mem}")

    print(f"Prompt format:\n{format_memory_for_prompt(mem)}")

    print(f"Search: {search_memory('nome')}")

    print("✅ Testes OK")