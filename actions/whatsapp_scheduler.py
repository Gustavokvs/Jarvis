# pyright: reportCallIssue=false, reportArgumentType=false, reportOptionalMemberAccess=false
# pyright: reportAttributeAccessIssue=false, reportOptionalSubscript=false, reportOptionalCall=false
"""
Agendamento de Mensagens WhatsApp (Ideia #9)
Usa WhatsApp Web via CDP (Chrome DevTools Protocol) já implementado no projeto.
Agenda mensagens para contatos/grupos em horários específicos.
"""
import json
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from core import outcome


def _get_config_path():
    import sys
    from pathlib import Path
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent / "config" / "whatsapp_scheduler.json"
    return Path(__file__).resolve().parent.parent / "config" / "whatsapp_scheduler.json"


def _get_data_path():
    import sys
    from pathlib import Path
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent / "data" / "whatsapp_scheduled.json"
    return Path(__file__).resolve().parent.parent / "data" / "whatsapp_scheduled.json"


def _load_config() -> dict:
    path = _get_config_path()
    if not path.exists():
        return _default_config()
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return _default_config()


def _save_config(config: dict) -> None:
    path = _get_config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(config, indent=2, ensure_ascii=False), encoding="utf-8")


def _default_config() -> dict:
    return {
        "enabled": True,
        "check_interval_seconds": 30,
        "cdp_port": 9222,
        "chrome_path": "",
        "notification_channels": {
            "console": True,
            "windows_notification": True,
            "file_log": True,
        },
    }


def _load_scheduled() -> dict:
    path = _get_data_path()
    if not path.exists():
        return {"messages": [], "sent": [], "failed": []}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {"messages": [], "sent": [], "failed": []}


def _save_scheduled(data: dict) -> None:
    path = _get_data_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


_SCHEDULER_THREAD = None
_SCHEDULER_STOP = threading.Event()


def _send_notification(title: str, message: str, config: dict) -> None:
    channels = config.get("notification_channels", {})
    if channels.get("console"):
        print(f"[WA-Scheduler] {title}: {message}")
    if channels.get("file_log"):
        try:
            log_path = Path(__file__).resolve().parent.parent / "logs" / "whatsapp_scheduler.log"
            log_path.parent.mkdir(parents=True, exist_ok=True)
            entry = f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {title}: {message}\n"
            log_path.write_text(entry, encoding="utf-8", append=True)
        except Exception:
            pass
    if channels.get("windows_notification"):
        try:
            import subprocess
            script = f'$wshell = New-Object -ComObject WScript.Shell; $wshell.Popup("{message}", 10, "{title}", 0x40)'
            subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                           capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
        except Exception:
            pass


def _send_whatsapp_cdp(contact: str, message: str, config: dict, player=None) -> dict:
    """
    Envia mensagem via WhatsApp Web CDP.
    Requer Chrome rodando com --remote-debugging-port=9222
    """
    try:
        import asyncio
        import websockets
        import json as json_lib

        port = config.get("cdp_port", 9222)
        # Conecta ao CDP
        # NOTA: Esta é uma implementação simplificada.
        # O projeto já tem actions/whatsapp_cdp.py com implementação completa.
        # Aqui apenas delegamos para a ação existente se disponível.

        # Tenta usar a ação whatsapp_cdp existente
        try:
            from core.action_loader import ActionRegistry
            registry = ActionRegistry()
            result = registry.run("whatsapp_cdp", {
                "action": "send_message",
                "contact": contact,
                "message": message
            })
            return {"success": True, "result": str(result)[:200]}
        except Exception as e:
            return {"success": False, "error": f"WhatsApp CDP não disponível: {e}"}

    except Exception as e:
        return {"success": False, "error": str(e)}


def _scheduler_loop(player=None):
    """Loop de verificação de mensagens agendadas."""
    global _SCHEDULER_STOP

    while not _SCHEDULER_STOP.is_set():
        config = _load_config()
        if not config.get("enabled", True):
            time.sleep(10)
            continue

        data = _load_scheduled()
        now = datetime.now()
        messages = data.get("messages", [])
        pending = []

        for msg in messages:
            if msg.get("sent", False) or msg.get("failed", False):
                continue

            try:
                run_at = datetime.fromisoformat(msg["run_at"].replace("Z", "+00:00"))
            except Exception:
                continue

            if run_at <= now:
                # Hora de enviar
                if player:
                    player.write_log(f"[WAScheduler] Enviando para {msg['contact']}: {msg['message'][:40]}...")

                result = _send_whatsapp_cdp(msg["contact"], msg["message"], config, player)

                if result.get("success"):
                    msg["sent"] = True
                    msg["sent_at"] = datetime.now().isoformat()
                    msg["result"] = result.get("result", "")
                    data["sent"].append(msg.copy())
                    _send_notification("WhatsApp Enviado", f"Para {msg['contact']}: {msg['message'][:50]}", config)
                    if player:
                        player.write_log(f"[WAScheduler] ✅ Enviado para {msg['contact']}")
                else:
                    msg["failed"] = True
                    msg["failed_at"] = datetime.now().isoformat()
                    msg["error"] = result.get("error", "Erro desconhecido")
                    data["failed"].append(msg.copy())
                    _send_notification("WhatsApp Falhou", f"Para {msg['contact']}: {result.get('error')}", config)
                    if player:
                        player.write_log(f"[WAScheduler] ❌ Falha para {msg['contact']}: {result.get('error')}")
            else:
                pending.append(msg)

        # Mantém só pendentes na lista principal
        data["messages"] = pending
        # Limita histórico
        data["sent"] = data["sent"][-100:]
        data["failed"] = data["failed"][-50:]
        _save_scheduled(data)

        interval = config.get("check_interval_seconds", 30)
        _SCHEDULER_STOP.wait(interval)


def whatsapp_scheduler(
    parameters: dict,
    response=None,
    player=None,
    session_memory=None,
) -> str:
    params = parameters or {}
    action = params.get("action", "").lower().strip()

    config = _load_config()
    data = _load_scheduled()

    try:
        global _SCHEDULER_THREAD, _SCHEDULER_STOP
        if action == "status":
            lines = ["=== WhatsApp Scheduler Status ==="]
            lines.append(f"Agendador: {'✅ Ativo' if config.get('enabled') else '❌ Desativado'}")
            if config.get("enabled"):
                lines.append(f"  Intervalo: {config.get('check_interval_seconds', 30)}s")
                lines.append(f"  Thread: {'✅ Rodando' if _SCHEDULER_THREAD and _SCHEDULER_THREAD.is_alive() else '❌ Parada'}")
            lines.append(f"CDP Port: {config.get('cdp_port', 9222)}")
            lines.append("")
            lines.append(f"Mensagens agendadas: {len(data.get('messages', []))}")
            lines.append(f"Enviadas (histórico): {len(data.get('sent', []))}")
            lines.append(f"Falhas (histórico): {len(data.get('failed', []))}")
            if data.get("messages"):
                lines.append("")
                lines.append("Próximos envios:")
                for msg in sorted(data["messages"], key=lambda x: x["run_at"])[:10]:
                    run_dt = datetime.fromisoformat(msg["run_at"].replace("Z", "+00:00"))
                    lines.append(f"  📅 {run_dt.strftime('%d/%m %H:%M')} - {msg['contact']}: {msg['message'][:50]}...")
            return "\n".join(lines)

        elif action == "schedule":
            contact = params.get("contact", "").strip()
            message = params.get("message", "").strip()
            run_at = params.get("run_at", "").strip()  # ISO format: 2025-12-25T10:30:00
            msg_id = params.get("id", "").strip().lower().replace(" ", "_")

            if not contact or not message or not run_at:
                return outcome.failed("whatsapp_scheduler", "Parâmetros 'contact', 'message', 'run_at' obrigatórios.")

            try:
                run_dt = datetime.fromisoformat(run_at.replace("Z", "+00:00"))
            except ValueError:
                return outcome.failed("whatsapp_scheduler", "Formato run_at inválido. Use ISO: 2025-12-25T10:30:00")

            if run_dt <= datetime.now():
                return outcome.failed("whatsapp_scheduler", "Data/hora deve ser no futuro.")

            if not msg_id:
                msg_id = f"msg_{int(time.time())}"

            # Verifica ID único
            for m in data["messages"]:
                if m.get("id") == msg_id:
                    return outcome.failed("whatsapp_scheduler", f"ID '{msg_id}' já existe.")

            scheduled_msg = {
                "id": msg_id,
                "contact": contact,
                "message": message,
                "run_at": run_dt.isoformat(),
                "created": datetime.now().isoformat(),
                "sent": False,
                "failed": False,
            }
            data["messages"].append(scheduled_msg)
            _save_scheduled(data)
            return outcome.done("whatsapp_scheduler",
                message=f"Mensagem agendada para {run_dt.strftime('%d/%m/%Y %H:%M')}\nPara: {contact}\nTexto: {message[:80]}...",
                scheduled_msg=scheduled_msg)

        elif action == "schedule_recurring":
            """Agenda mensagem recorrente (diária, semanal, etc.)."""
            contact = params.get("contact", "").strip()
            message = params.get("message", "").strip()
            schedule = params.get("schedule", {})  # {time: "10:30", days: "mon,wed,fri"}
            msg_id = params.get("id", "").strip().lower().replace(" ", "_")

            if not contact or not message or not schedule.get("time"):
                return outcome.failed("whatsapp_scheduler", "Parâmetros 'contact', 'message', 'schedule{time,days?}' obrigatórios.")

            # Cria múltiplas mensagens para os próximos 30 dias
            time_hm = schedule.get("time")
            try:
                h, m = map(int, time_hm.split(":"))
            except Exception:
                return outcome.failed("whatsapp_scheduler", "Formato time inválido. Use HH:MM.")

            days_str = schedule.get("days", "daily")
            day_map = {"mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6,
                       "seg": 0, "ter": 1, "qua": 2, "qui": 3, "sex": 4, "sab": 5, "dom": 6}
            if days_str in ("daily", "todos"):
                target_days = list(range(7))
            elif days_str in ("weekdays", "uteis"):
                target_days = list(range(5))
            elif days_str in ("weekends", "fds"):
                target_days = [5, 6]
            else:
                target_days = [day_map.get(d.strip()[:3].lower(), 0) for d in days_str.split(",") if d.strip()[:3].lower() in day_map]

            if not target_days:
                return outcome.failed("whatsapp_scheduler", "Dias inválidos.")

            now = datetime.now()
            created = 0
            for i in range(30):  # Próximos 30 dias
                candidate = now + timedelta(days=i)
                if candidate.weekday() in target_days:
                    run_dt = candidate.replace(hour=h, minute=m, second=0, microsecond=0)
                    if run_dt > now:
                        rec_id = f"{msg_id}_{run_dt.strftime('%Y%m%d')}"
                        scheduled_msg = {
                            "id": rec_id,
                            "contact": contact,
                            "message": message,
                            "run_at": run_dt.isoformat(),
                            "created": datetime.now().isoformat(),
                            "sent": False,
                            "failed": False,
                            "recurring": True,
                            "recurring_id": msg_id,
                        }
                        data["messages"].append(scheduled_msg)
                        created += 1

            _save_scheduled(data)
            return outcome.done("whatsapp_scheduler", message=f"Recorrência criada: {created} mensagens agendadas para '{days_str}' às {time_hm}.")

        elif action == "cancel":
            msg_id = params.get("id", "").strip()
            if not msg_id:
                return outcome.failed("whatsapp_scheduler", "Parâmetro 'id' obrigatório.")

            # Cancela da lista pendente
            found = False
            for msg in data["messages"]:
                if msg.get("id") == msg_id:
                    msg["failed"] = True
                    msg["cancelled"] = True
                    msg["cancelled_at"] = datetime.now().isoformat()
                    data["failed"].append(msg.copy())
                    found = True
                    break

            # Remove da lista principal
            data["messages"] = [m for m in data["messages"] if m.get("id") != msg_id]
            _save_scheduled(data)

            if found:
                return outcome.done("whatsapp_scheduler", message=f"Mensagem '{msg_id}' cancelada.")
            return outcome.failed("whatsapp_scheduler", f"Mensagem '{msg_id}' não encontrada.")

        elif action == "cancel_recurring":
            recurring_id = params.get("recurring_id", "").strip()
            if not recurring_id:
                return outcome.failed("whatsapp_scheduler", "Parâmetro 'recurring_id' obrigatório.")

            cancelled = 0
            new_messages = []
            for msg in data["messages"]:
                if msg.get("recurring_id") == recurring_id:
                    msg["failed"] = True
                    msg["cancelled"] = True
                    msg["cancelled_at"] = datetime.now().isoformat()
                    data["failed"].append(msg.copy())
                    cancelled += 1
                else:
                    new_messages.append(msg)
            data["messages"] = new_messages
            _save_scheduled(data)
            return outcome.done("whatsapp_scheduler", message=f"{cancelled} mensagens recorrentes de '{recurring_id}' canceladas.")

        elif action == "list_pending":
            messages = data.get("messages", [])
            if not messages:
                return "Nenhuma mensagem pendente."
            lines = ["Mensagens agendadas:"]
            for msg in sorted(messages, key=lambda x: x["run_at"]):
                run_dt = datetime.fromisoformat(msg["run_at"].replace("Z", "+00:00"))
                rec = " 🔄" if msg.get("recurring") else ""
                lines.append(f"  {msg['id']}{rec} - {run_dt.strftime('%d/%m %H:%M')} - {msg['contact']}: {msg['message'][:60]}...")
            return "\n".join(lines)

        elif action == "list_history":
            limit = params.get("limit", 20)
            sent = data.get("sent", [])[-limit:]
            failed = data.get("failed", [])[-limit:]
            lines = [f"Últimas {limit} enviadas:"]
            for msg in reversed(sent):
                dt = datetime.fromisoformat(msg["sent_at"].replace("Z", "+00:00"))
                lines.append(f"  ✅ {dt.strftime('%d/%m %H:%M')} - {msg['contact']}: {msg['message'][:50]}...")
            lines.append(f"\nÚltimas {limit} falhas:")
            for msg in reversed(failed):
                dt = datetime.fromisoformat(msg.get("failed_at", msg.get("cancelled_at", "")).replace("Z", "+00:00"))
                err = msg.get("error", "Cancelada")
                lines.append(f"  ❌ {dt.strftime('%d/%m %H:%M')} - {msg['contact']}: {err[:50]}")
            return "\n".join(lines)

        elif action == "config":
            key = params.get("key", "").strip()
            value = params.get("value")
            if not key or value is None:
                return outcome.failed("whatsapp_scheduler", "Parâmetros 'key' e 'value' obrigatórios.")

            valid_keys = ["enabled", "check_interval_seconds", "cdp_port", "chrome_path"]
            if key not in valid_keys and not key.startswith("notification_channels."):
                return outcome.failed("whatsapp_scheduler", f"Chave inválida. Use: {', '.join(valid_keys)} ou notification_channels.*")

            if key.startswith("notification_channels."):
                subkey = key.split(".", 1)[1]
                config["notification_channels"][subkey] = bool(value)
            else:
                if key in ["check_interval_seconds", "cdp_port"]:
                    try:
                        value = int(value)
                    except ValueError:
                        return outcome.failed("whatsapp_scheduler", "Valor deve ser inteiro.")
                elif key == "enabled":
                    value = bool(value)
                config[key] = value
            _save_config(config)
            return outcome.done("whatsapp_scheduler", message=f"Config '{key}' = '{value}'")

        elif action == "start":
            if _SCHEDULER_THREAD and _SCHEDULER_THREAD.is_alive():
                return outcome.done("whatsapp_scheduler", message="Agendador já está rodando.")
            config["enabled"] = True
            _save_config(config)
            _SCHEDULER_STOP.clear()
            _SCHEDULER_THREAD = threading.Thread(target=_scheduler_loop, args=(player,), daemon=True, name="wa-scheduler")
            _SCHEDULER_THREAD.start()
            if player:
                player.write_log("[WAScheduler] Iniciado")
            return outcome.done("whatsapp_scheduler", message="✅ Agendador WhatsApp iniciado em background.")

        elif action == "stop":
            _SCHEDULER_STOP.set()
            config["enabled"] = False
            _save_config(config)
            if player:
                player.write_log("[WAScheduler] Parado")
            return outcome.done("whatsapp_scheduler", message="⏹️ Agendador parado.")

        elif action == "test_send":
            """Testa envio imediato (não agenda)."""
            contact = params.get("contact", "").strip()
            message = params.get("message", "").strip()
            if not contact or not message:
                return outcome.failed("whatsapp_scheduler", "Parâmetros 'contact' e 'message' obrigatórios.")

            result = _send_whatsapp_cdp(contact, message, config, player)
            if result.get("success"):
                return outcome.done("whatsapp_scheduler", message=f"✅ Mensagem de teste enviada para {contact}")
            return outcome.failed("whatsapp_scheduler", f"Falha no teste: {result.get('error')}")

        else:
            return outcome.failed("whatsapp_scheduler", f"Ação desconhecida: '{action}'. Use: status, schedule, schedule_recurring, cancel, cancel_recurring, list_pending, list_history, config, start, stop, test_send")

    except Exception as e:
        return outcome.failed("whatsapp_scheduler", f"Erro: {str(e)}")


# Tool declaration
TOOL = {
    "name": "whatsapp_scheduler",
    "description": (
        "Agendamento de mensagens WhatsApp via WhatsApp Web CDP (já implementado no projeto). "
        "Mensagens únicas ou recorrentes (diárias, dias da semana, horários). "
        "Requer Chrome com --remote-debugging-port=9222 e WhatsApp Web logado. "
        "Ações: status | schedule (contact, message, run_at ISO, id?) | "
        "schedule_recurring (contact, message, schedule{time,days}, id?) | "
        "cancel (id) | cancel_recurring (recurring_id) | list_pending | list_history | "
        "config (key, value) | start | stop | test_send (contact, message)"
    ),
    "tier": "extra",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "enum": ["status", "schedule", "schedule_recurring", "cancel", "cancel_recurring", "list_pending", "list_history", "config", "start", "stop", "test_send"]
            },
            "contact": {"type": "STRING"},
            "message": {"type": "STRING"},
            "run_at": {"type": "STRING", "description": "ISO datetime: 2025-12-25T10:30:00"},
            "id": {"type": "STRING"},
            "schedule": {
                "type": "OBJECT",
                "properties": {
                    "time": {"type": "STRING", "description": "HH:MM"},
                    "days": {"type": "STRING", "description": "mon,tue,wed... ou daily/weekdays/weekends"}
                }
            },
            "recurring_id": {"type": "STRING"},
            "key": {"type": "STRING"},
            "value": {},
            "limit": {"type": "INTEGER", "default": 20}
        },
        "required": ["action"]
    },
    "handler": whatsapp_scheduler,
}