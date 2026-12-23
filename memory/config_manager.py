# pyright: reportCallIssue=false, reportArgumentType=false, reportOptionalMemberAccess=false
# pyright: reportAttributeAccessIssue=false, reportOptionalSubscript=false, reportOptionalCall=false
"""
Config Manager — Gerenciamento seguro de configuração.

TODOS os dados sensíveis (API keys, tokens, credenciais) são criptografados
em repouso via core.security.Only a chave mestra derivada da senha do usuário
pode descriptografar.

API pública mantida para compatibilidade.
"""

import json
import sys
from pathlib import Path
from typing import Any

from core.security import (
    get_api_keys_file,
    migrate_legacy_files,
    initialize_security,
    is_initialized,
    lock_security,
)

# ─── Compatibilidade: caminhos legados ────────────────────────────────────────────

def get_base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent.parent


BASE_DIR = get_base_dir()
CONFIG_DIR = BASE_DIR / "config"
CONFIG_FILE = CONFIG_DIR / "api_keys.json"  # legacy (plaintext)


# ─── Cache em memória (dados JÁ descriptografados) ────────────────────────────────

_config_cache: dict[str, Any] | None = None
_cache_valid: bool = False
_config_lock = __import__("threading").Lock()


def _invalidate_cache() -> None:
    """Marca cache como inválido. Chamado após escrita."""
    global _cache_valid
    with _config_lock:
        _cache_valid = False


def _get_cached_config() -> dict[str, Any]:
    """Retorna config descriptografada do cache, carregando se necessário."""
    global _config_cache, _cache_valid

    # Fast path
    with _config_lock:
        if _cache_valid and _config_cache is not None:
            return _config_cache

    # Tenta arquivo criptografado primeiro
    enc_file = get_api_keys_file()
    try:
        data = enc_file.load()
        if data:
            _config_cache = data
            _cache_valid = True
            return _config_cache
    except Exception:
        pass

    # Fallback: arquivo legacy plaintext (migração silenciosa)
    if CONFIG_FILE.exists():
        try:
            data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                _config_cache = data
                _cache_valid = True
                return _config_cache
        except Exception:
            pass

    _config_cache = {}
    _cache_valid = True
    return _config_cache


def ensure_config_dir() -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)


def config_exists() -> bool:
    """Verifica se há config (criptografada OU legacy)."""
    return get_api_keys_file().path.exists() or CONFIG_FILE.exists()


def _save_encrypted(data: dict) -> None:
    """Salva criptografado e invalida cache."""
    get_api_keys_file().save(data)
    _invalidate_cache()


# ─── API Keys ────────────────────────────────────────────────────────────────────

def save_api_keys(gemini_api_key: str) -> None:
    ensure_config_dir()
    data = _get_cached_config().copy()
    data["gemini_api_key"] = gemini_api_key.strip()
    _save_encrypted(data)


def load_api_keys() -> dict:
    """Retorna CÓPIA da config descriptografada."""
    return _get_cached_config().copy()


def get_gemini_key() -> str | None:
    return _get_cached_config().get("gemini_api_key")


def is_configured() -> bool:
    key = get_gemini_key()
    return bool(key and len(key) > 15)


# ─── Assistant Identity ──────────────────────────────────────────────────────────

def get_assistant_name() -> str:
    return _get_cached_config().get("assistant_name", "JARVIS") or "JARVIS"


def get_user_name() -> str:
    return _get_cached_config().get("user_name", "")


def save_assistant_config(assistant_name: str, user_name: str) -> None:
    ensure_config_dir()
    data = _get_cached_config().copy()
    data["assistant_name"] = assistant_name.strip() or "JARVIS"
    data["user_name"] = user_name.strip()
    _save_encrypted(data)


# ─── Voice ────────────────────────────────────────────────────────────────────────

AVAILABLE_VOICES = ["Charon", "Puck", "Kore", "Fenrir", "Aoede"]
DEFAULT_VOICE = "Charon"


def get_voice() -> str:
    v = _get_cached_config().get("voice_name", DEFAULT_VOICE) or DEFAULT_VOICE
    return v if v in AVAILABLE_VOICES else DEFAULT_VOICE


def save_voice(voice_name: str) -> None:
    ensure_config_dir()
    data = _get_cached_config().copy()
    v = (voice_name or "").strip()
    data["voice_name"] = v if v in AVAILABLE_VOICES else DEFAULT_VOICE
    _save_encrypted(data)


# ─── Wake Word ────────────────────────────────────────────────────────────────────

def get_wake_word_enabled() -> bool:
    return bool(_get_cached_config().get("wake_word_enabled", False))


def save_wake_word_enabled(enabled: bool) -> None:
    _save_flag("wake_word_enabled", enabled)


# ─── Push-to-Talk ────────────────────────────────────────────────────────────────

def get_push_to_talk_enabled() -> bool:
    return bool(_get_cached_config().get("push_to_talk_enabled", False))


def save_push_to_talk_enabled(enabled: bool) -> None:
    _save_flag("push_to_talk_enabled", enabled)


# ─── HUD Style ────────────────────────────────────────────────────────────────────

HUD_STYLES = ("face", "core")


def get_hud_style() -> str:
    v = str(_get_cached_config().get("hud_style", "face")).strip().lower()
    return v if v in HUD_STYLES else "face"


def save_hud_style(style: str) -> None:
    s = str(style or "").strip().lower()
    _save_flag("hud_style", s if s in HUD_STYLES else "face")


# ─── Live Tuning ──────────────────────────────────────────────────────────────────

def get_thinking_enabled() -> bool:
    return bool(_get_cached_config().get("thinking_enabled", False))


def save_thinking_enabled(enabled: bool) -> None:
    _save_flag("thinking_enabled", enabled)


def get_turn_tuning() -> dict:
    cfg = _get_cached_config().get("turn_tuning")
    cfg = cfg if isinstance(cfg, dict) else {}

    def _int(key, default, lo, hi):
        try:
            return max(lo, min(hi, int(cfg.get(key, default))))
        except (TypeError, ValueError):
            return default

    return {
        "enabled": bool(cfg.get("enabled", False)),
        "silence_ms": _int("silence_ms", 550, 200, 3000),
        "prefix_ms": _int("prefix_ms", 150, 0, 1000),
        "end_sensitivity": str(cfg.get("end_sensitivity", "high")).lower(),
        "start_sensitivity": str(cfg.get("start_sensitivity", "default")).lower(),
    }


def save_turn_tuning(values: dict) -> None:
    ensure_config_dir()
    data = _get_cached_config().copy()
    cur = data.get("turn_tuning")
    cur = dict(cur) if isinstance(cur, dict) else {}
    cur.update(values or {})
    data["turn_tuning"] = cur
    _save_encrypted(data)


def get_proactive_audio_enabled() -> bool:
    return bool(_get_cached_config().get("proactive_audio", True))


def save_proactive_audio_enabled(enabled: bool) -> None:
    _save_flag("proactive_audio", enabled)


MEDIA_RESOLUTIONS = ("default", "low", "medium", "high")


def get_media_resolution() -> str:
    v = str(_get_cached_config().get("media_resolution", "medium")).strip().lower()
    return v if v in MEDIA_RESOLUTIONS else "medium"


def save_media_resolution(value: str) -> None:
    v = str(value or "").strip().lower()
    _save_flag("media_resolution", v if v in MEDIA_RESOLUTIONS else "medium")


def get_tts_volume() -> float:
    return float(_get_cached_config().get("tts_volume", 1.0))


def save_tts_volume(volume: float) -> None:
    v = max(0.0, min(1.0, float(volume)))
    _save_flag("tts_volume", v)


def _save_flag(key: str, value) -> None:
    ensure_config_dir()
    data = _get_cached_config().copy()
    data[key] = bool(value) if isinstance(value, bool) else value
    _save_encrypted(data)


def get_brief_enabled() -> bool:
    return bool(_get_cached_config().get("morning_brief_enabled", True))


def save_brief_enabled(enabled: bool) -> None:
    ensure_config_dir()
    data = _get_cached_config().copy()
    data["morning_brief_enabled"] = enabled
    _save_encrypted(data)


# ─── Audio Devices ────────────────────────────────────────────────────────────────

def _patch_config(**fields) -> None:
    ensure_config_dir()
    data = _get_cached_config().copy()
    data.update(fields)
    _save_encrypted(data)


def get_input_device() -> str:
    return (_get_cached_config().get("input_device", "") or "").strip()


def save_input_device(name: str) -> None:
    _patch_config(input_device=(name or "").strip())


def get_output_device() -> str:
    return (_get_cached_config().get("output_device", "") or "").strip()


def save_output_device(name: str) -> None:
    _patch_config(output_device=(name or "").strip())


# ─── Plugins ──────────────────────────────────────────────────────────────────────

def get_plugin_enabled(plugin_name: str) -> bool:
    return bool(_get_cached_config().get("plugins_enabled", {}).get(plugin_name, True))


def get_plugin_config(namespace: str) -> dict:
    cfg = _get_cached_config().get("plugin_config")
    val = cfg.get(namespace) if isinstance(cfg, dict) else None
    return dict(val) if isinstance(val, dict) else {}


def get_plugin_setting(namespace: str, key: str, default=None):
    return get_plugin_config(namespace).get(key, default)


def save_plugin_config(namespace: str, values: dict) -> None:
    ensure_config_dir()
    data = _get_cached_config().copy()
    pc = data.get("plugin_config")
    if not isinstance(pc, dict):
        pc = {}
    cur = pc.get(namespace)
    if not isinstance(cur, dict):
        cur = {}
    cur.update(values)
    pc[namespace] = cur
    data["plugin_config"] = pc
    _save_encrypted(data)


def save_plugin_enabled(plugin_name: str, enabled: bool) -> None:
    ensure_config_dir()
    data = _get_cached_config().copy()
    plugins_cfg = data.get("plugins_enabled")
    if not isinstance(plugins_cfg, dict):
        plugins_cfg = {}
    plugins_cfg[plugin_name] = enabled
    data["plugins_enabled"] = plugins_cfg
    _save_encrypted(data)


# ─── Providers ────────────────────────────────────────────────────────────────────

PROVIDER_MODE_GEMINI = "gemini"
PROVIDER_MODE_PIPELINE = "pipeline"


def get_providers() -> dict:
    val = _get_cached_config().get("providers")
    return dict(val) if isinstance(val, dict) else {}


def get_provider_mode() -> str:
    mode = str(get_providers().get("mode", "") or "").strip().lower()
    return mode if mode in (PROVIDER_MODE_GEMINI, PROVIDER_MODE_PIPELINE) else PROVIDER_MODE_GEMINI


def get_provider_config(provider_id: str) -> dict:
    creds = get_providers().get("creds")
    val = creds.get(provider_id) if isinstance(creds, dict) else None
    return dict(val) if isinstance(val, dict) else {}


def get_pipeline() -> dict:
    val = get_providers().get("pipeline")
    return dict(val) if isinstance(val, dict) else {}


def get_sidecar_provider() -> str:
    return str(get_providers().get("sidecar", "") or "").strip()


def _patch_providers(**fields) -> None:
    p = get_providers()
    p.update(fields)
    _patch_config(providers=p)


def save_provider_mode(mode: str) -> None:
    mode = (mode or "").strip().lower()
    _patch_providers(mode=mode if mode in (PROVIDER_MODE_GEMINI, PROVIDER_MODE_PIPELINE) else PROVIDER_MODE_GEMINI)


def save_provider_config(provider_id: str, values: dict) -> None:
    p = get_providers()
    creds = p.get("creds")
    if not isinstance(creds, dict):
        creds = {}
    cur = creds.get(provider_id)
    cur = dict(cur) if isinstance(cur, dict) else {}
    cur.update(values or {})
    creds[provider_id] = cur
    p["creds"] = creds
    _patch_config(providers=p)


def save_pipeline(stt: str = None, llm: str = None, tts: str = None) -> None:
    p = get_providers()
    pipe = p.get("pipeline")
    pipe = dict(pipe) if isinstance(pipe, dict) else {}
    for slot, value in (("stt", stt), ("llm", llm), ("tts", tts)):
        if value is not None:
            pipe[slot] = str(value).strip()
    p["pipeline"] = pipe
    _patch_config(providers=p)


def save_sidecar_provider(provider_id: str) -> None:
    _patch_providers(sidecar=(provider_id or "").strip())


def get_sidecar_first() -> bool:
    return bool(get_providers().get("sidecar_first", False))


def save_sidecar_first(enabled: bool) -> None:
    _patch_providers(sidecar_first=bool(enabled))


def save_providers(mode: str = None, pipeline: dict = None, creds: dict = None,
                   sidecar: str = None, sidecar_first: bool = None) -> None:
    ensure_config_dir()
    data = _get_cached_config().copy()

    block = data.get("providers")
    block = dict(block) if isinstance(block, dict) else {}

    if mode is not None:
        m = str(mode).strip().lower()
        block["mode"] = m if m in (PROVIDER_MODE_GEMINI, PROVIDER_MODE_PIPELINE) else PROVIDER_MODE_GEMINI
    if pipeline is not None:
        current = block.get("pipeline")
        current = dict(current) if isinstance(current, dict) else {}
        current.update({k: str(v or "").strip() for k, v in pipeline.items()})
        block["pipeline"] = current
    if creds is not None:
        store = block.get("creds")
        store = dict(store) if isinstance(store, dict) else {}
        for pid, values in (creds or {}).items():
            one = store.get(pid)
            one = dict(one) if isinstance(one, dict) else {}
            one.update(values or {})
            store[pid] = one
        block["creds"] = store
    if sidecar is not None:
        block["sidecar"] = str(sidecar or "").strip()
    if sidecar_first is not None:
        block["sidecar_first"] = bool(sidecar_first)

    data["providers"] = block
    _save_encrypted(data)


# ─── Segurança / Inicialização ────────────────────────────────────────────────────

def initialize_security_from_password(password: str) -> bool:
    """Inicializa criptografia com senha. Retorna True se OK."""
    return initialize_security(password)


def is_security_initialized() -> bool:
    return is_initialized()


def lock_security_vault() -> None:
    """Limpa chave mestra da memória (lock)."""
    lock_security()


def migrate_plaintext_configs() -> dict[str, bool]:
    """Migra configs plaintext para criptografadas. Chama na inicialização."""
    return migrate_legacy_files()


def change_master_password(old_password: str, new_password: str) -> bool:
    """Troca senha mestra (re-criptografa tudo)."""
    from core.security import change_password
    return change_password(old_password, new_password)


def try_auto_unlock_vault() -> bool:
    """Tenta desbloquear automaticamente via keyring do SO."""
    from core.security import try_auto_unlock
    return try_auto_unlock()


def save_password_to_keyring(password: str) -> bool:
    from core.security import save_to_keyring
    return save_to_keyring(password)


def remove_password_from_keyring() -> None:
    from core.security import remove_from_keyring
    remove_from_keyring()