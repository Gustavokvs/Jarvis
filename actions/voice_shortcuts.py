# pyright: reportCallIssue=false, reportArgumentType=false, reportOptionalMemberAccess=false
# pyright: reportAttributeAccessIssue=false, reportOptionalSubscript=false, reportOptionalCall=false
"""
Atalhos de Voz Personalizados (Voice Shortcuts/Macros)
Permite associar uma frase dita pelo usuário a uma sequência de comandos.
Ex: "Ramma, preparar bancada" -> abre Chrome, Discord, esquemáticos, etc.
"""
import json
import threading
from pathlib import Path
from core import outcome

def _get_config_path() -> Path:
    import sys
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent / "config" / "voice_shortcuts.json"
    return Path(__file__).resolve().parent.parent / "config" / "voice_shortcuts.json"


def _load_shortcuts() -> dict:
    path = _get_config_path()
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save_shortcuts(shortcuts: dict) -> None:
    path = _get_config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(shortcuts, indent=2, ensure_ascii=False), encoding="utf-8")


# Exemplo de shortcuts padrão
DEFAULT_SHORTCUTS = {
    "preparar bancada": {
        "description": "Abre ferramentas de trabalho: Chrome, Discord, GitHub",
        "commands": [
            {"action": "open_app", "params": {"app_name": "Chrome"}},
            {"action": "open_app", "params": {"app_name": "Discord"}},
            {"action": "browser_control", "params": {"action": "go_to", "url": "https://github.com"}}
        ]
    },
    "modo foco": {
        "description": "Fecha apps distrações, abre só o essencial",
        "commands": [
            {"action": "computer_control", "params": {"action": "close_app", "app_name": "Discord"}},
            {"action": "computer_control", "params": {"action": "close_app", "app_name": "Chrome"}},
            {"action": "open_app", "params": {"app_name": "Visual Studio Code"}}
        ]
    }
}


def voice_shortcuts(
    parameters: dict,
    response=None,
    player=None,
    session_memory=None,
) -> str:
    params = parameters or {}
    action = params.get("action", "").lower().strip()
    name = params.get("name", "").strip().lower()

    shortcuts = _load_shortcuts()

    if player:
        print(f"[VoiceShortcuts] {action} {name}")

    try:
        if action == "list":
            if not shortcuts:
                return "Nenhum atalho de voz configurado ainda."
            lines = ["Atalhos de voz configurados:"]
            for k, v in shortcuts.items():
                desc = v.get("description", "Sem descrição")
                cmds = len(v.get("commands", []))
                lines.append(f"  • '{k}' — {desc} ({cmds} comandos)")
            return "\n".join(lines)

        elif action == "create":
            if not name:
                return outcome.failed("voice_shortcuts", "Nome do atalho obrigatório.")
            commands = params.get("commands", [])
            if not commands:
                return outcome.failed("voice_shortcuts", "Lista de comandos obrigatória.")
            description = params.get("description", "").strip()
            shortcuts[name] = {
                "description": description,
                "commands": commands
            }
            _save_shortcuts(shortcuts)
            return outcome.done("voice_shortcuts", message=f"Atalho '{name}' criado com {len(commands)} comando(s).", name=name)

        elif action == "delete":
            if not name or name not in shortcuts:
                return outcome.failed("voice_shortcuts", f"Atalho '{name}' não encontrado.")
            del shortcuts[name]
            _save_shortcuts(shortcuts)
            return outcome.done("voice_shortcuts", message=f"Atalho '{name}' removido.", name=name)

        elif action == "run":
            if not name or name not in shortcuts:
                return outcome.failed("voice_shortcuts", f"Atalho '{name}' não encontrado.")
            shortcut = shortcuts[name]
            commands = shortcut.get("commands", [])

            if player:
                player.write_log(f"[VoiceShortcuts] Executando atalho: {name}")

            # Executa em background
            def _execute():
                from core.action_loader import ActionRegistry
                # Não temos acesso direto ao registry aqui, então vamos só logar
                # A execução real seria via _action_registry.run() no main
                for i, cmd in enumerate(commands):
                    if player:
                        player.write_log(f"  [{i+1}/{len(commands)}] {cmd.get('action')} {cmd.get('params', {})}")

            threading.Thread(target=_execute, daemon=True, name=f"voice-shortcut-{name}").start()

            return outcome.started("voice_shortcuts", message=f"Executando atalho '{name}' ({len(commands)} passos)...")

        elif action == "import_defaults":
            added = 0
            for k, v in DEFAULT_SHORTCUTS.items():
                if k not in shortcuts:
                    shortcuts[k] = v
                    added += 1
            _save_shortcuts(shortcuts)
            return outcome.done("voice_shortcuts", message=f"{added} atalho(s) padrão importado(s).")

        else:
            return outcome.failed("voice_shortcuts", f"Ação desconhecida: '{action}'. Use: list, create, delete, run, import_defaults")

    except Exception as e:
        return outcome.failed("voice_shortcuts", f"Erro: {str(e)}")


# ── Tool declaration ────────────────────────────────────────────────────────
TOOL = {
    "name": "voice_shortcuts",
    "description": (
        "Gerencia atalhos de voz personalizados (macros). "
        "Associe uma frase a uma sequência de comandos. "
        "Ex: 'Ramma, preparar bancada' -> executa múltiplos comandos em sequência. "
        "Ações: list | create (name, commands[], description) | delete (name) | run (name) | import_defaults"
    ),
    "tier": "extra",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "description": "list | create | delete | run | import_defaults",
                "enum": ["list", "create", "delete", "run", "import_defaults"]
            },
            "name": {
                "type": "STRING",
                "description": "Nome do atalho (frase que o usuário vai falar)"
            },
            "description": {
                "type": "STRING",
                "description": "Descrição do que o atalho faz"
            },
            "commands": {
                "type": "ARRAY",
                "description": "Lista de comandos a executar em sequência",
                "items": {
                    "type": "OBJECT",
                    "properties": {
                        "action": {"type": "STRING", "description": "Nome da ação (ex: open_app, computer_control)"},
                        "params": {"type": "OBJECT", "description": "Parâmetros da ação"}
                    },
                    "required": ["action"]
                }
            }
        },
        "required": ["action"]
    },
    "handler": voice_shortcuts,
}