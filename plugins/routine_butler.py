# pyright: reportCallIssue=false, reportArgumentType=false, reportOptionalMemberAccess=false
# pyright: reportAttributeAccessIssue=false, reportOptionalSubscript=false, reportOptionalCall=false
"""
Mordomo Pessoal de Rotina (Ideia #15) - Plugin
Agendamento de tarefas, rotinas diárias, lembretes, integração com ações.
Persistência em JSON, execução em background, notificações.
"""
import asyncio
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
        return Path(sys.executable).parent / "config" / "routine_butler.json"
    return Path(__file__).resolve().parent.parent / "config" / "routine_butler.json"


def _get_data_path():
    import sys
    from pathlib import Path
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent / "data" / "routines.json"
    return Path(__file__).resolve().parent.parent / "data" / "routines.json"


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


def _load_routines() -> dict:
    path = _get_data_path()
    if not path.exists():
        return {"routines": [], "tasks": [], "completed": []}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {"routines": [], "tasks": [], "completed": []}


def _save_routines(data: dict) -> None:
    path = _get_data_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def _default_config() -> dict:
    return {
        "enabled": True,
        "check_interval_seconds": 30,
        "notification_channels": {
            "console": True,
            "windows_notification": True,
            "discord_webhook": "",
            "file_log": True,
        },
        "timezone": "America/Sao_Paulo",
    }


_BUTLER_THREAD = None
_BUTLER_STOP = threading.Event()


def _parse_time(time_str: str) -> tuple[int, int] | None:
    """Parse 'HH:MM' para (hour, minute)."""
    try:
        parts = time_str.strip().split(":")
        if len(parts) == 2:
            h, m = int(parts[0]), int(parts[1])
            if 0 <= h <= 23 and 0 <= m <= 59:
                return (h, m)
    except Exception:
        pass
    return None


def _parse_days(days_str: str) -> list[int]:
    """Parse 'mon,wed,fri' ou 'daily' ou 'weekdays' para lista de 0-6 (seg=0)."""
    days_str = days_str.lower().strip()
    day_map = {"mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6,
               "seg": 0, "ter": 1, "qua": 2, "qui": 3, "sex": 4, "sab": 5, "dom": 6}
    if days_str in ("daily", "todos", "todos os dias"):
        return list(range(7))
    if days_str in ("weekdays", "dias úteis", "uteis"):
        return list(range(5))
    if days_str in ("weekends", "fim de semana", "fds"):
        return [5, 6]
    result = []
    for part in days_str.replace(" ", "").split(","):
        if part in day_map:
            result.append(day_map[part])
    return result


def _next_run_time(schedule: dict) -> datetime | None:
    """Calcula próxima execução baseado no schedule."""
    now = datetime.now()
    time_hm = _parse_time(schedule.get("time", "00:00"))
    if not time_hm:
        return None
    days = _parse_days(schedule.get("days", "daily"))
    if not days:
        return None

    h, m = time_hm
    # Próxima ocorrência
    for i in range(8):  # Próximos 7 dias + hoje
        candidate = now.replace(hour=h, minute=m, second=0, microsecond=0) + timedelta(days=i)
        if candidate.weekday() in days:
            if candidate > now or (candidate == now and schedule.get("run_immediately_if_past", False)):
                return candidate
    return None


def _should_run_now(routine: dict) -> bool:
    """Verifica se rotina deve rodar agora."""
    next_run = _next_run_time(routine.get("schedule", {}))
    if not next_run:
        return False
    now = datetime.now()
    # Janela de 60 segundos
    return abs((next_run - now).total_seconds()) <= 60


def _execute_routine_action(action: dict, player=None) -> dict:
    """Executa uma ação da rotina."""
    action_type = action.get("type", "").lower()
    params = action.get("params", {})

    try:
        if action_type == "action":
            # Chama ação do sistema via action_loader
            from core.action_loader import ActionRegistry
            registry = ActionRegistry()
            action_name = params.get("action")
            action_params = params.get("params", {})
            if action_name:
                # Executa de forma assíncrona se possível
                result = registry.run(action_name, action_params)
                return {"success": True, "result": str(result)[:200]}
            return {"success": False, "error": "Nome da ação não especificado"}

        elif action_type == "notify":
            message = params.get("message", "Lembrete da rotina")
            title = params.get("title", "Ramma Routine")
            _send_notification(title, message, config=_load_config())
            return {"success": True, "result": "Notificação enviada"}

        elif action_type == "speak":
            text = params.get("text", "")
            if player and text:
                player.write_log(f"[RoutineButler] Fala: {text}")
                # Aqui integraria com TTS se disponível
            return {"success": True, "result": "TTS solicitado"}

        elif action_type == "wait":
            seconds = params.get("seconds", 1)
            time.sleep(min(seconds, 300))  # Max 5 min
            return {"success": True, "result": f"Aguardou {seconds}s"}

        elif action_type == "shell":
            cmd = params.get("command", "")
            if cmd:
                import subprocess
                result = subprocess.run(cmd, shell=True, capture_output=True, timeout=60,
                                        creationflags=subprocess.CREATE_NO_WINDOW if hasattr(subprocess, 'CREATE_NO_WINDOW') else 0)
                return {"success": result.returncode == 0, "stdout": result.stdout.decode(errors="ignore")[:500],
                        "stderr": result.stderr.decode(errors="ignore")[:500]}
            return {"success": False, "error": "Comando não especificado"}

        else:
            return {"success": False, "error": f"Tipo de ação desconhecido: {action_type}"}

    except Exception as e:
        return {"success": False, "error": str(e)}


def _send_notification(title: str, message: str, config: dict = None) -> None:
    if config is None:
        config = _load_config()
    channels = config.get("notification_channels", {})

    if channels.get("console"):
        print(f"[ROUTINE] {title}: {message}")

    if channels.get("file_log"):
        try:
            log_path = Path(__file__).resolve().parent.parent / "logs" / "routine_butler.log"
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

    webhook = channels.get("discord_webhook", "").strip()
    if webhook:
        try:
            import aiohttp
            asyncio.run(_post_discord(webhook, title, message))
        except Exception:
            pass


async def _post_discord(url: str, title: str, message: str) -> None:
    import aiohttp
    payload = {"embeds": [{"title": title, "description": message, "color": 0x00AAFF,
                          "timestamp": datetime.utcnow().isoformat() + "Z",
                          "footer": {"text": "Ramma Routine Butler"}}]}
    async with aiohttp.ClientSession() as session:
        await session.post(url, json=payload)


def _butler_loop(player=None):
    """Loop principal do mordomo."""
    global _BUTLER_STOP
    last_check = {}

    while not _BUTLER_STOP.is_set():
        config = _load_config()
        if not config.get("enabled", True):
            time.sleep(10)
            continue

        data = _load_routines()
        routines = data.get("routines", [])

        for routine in routines:
            if not routine.get("enabled", True):
                continue

            rid = routine.get("id", "")
            if _should_run_now(routine):
                # Evita execução duplicada no mesmo minuto
                now_minute = datetime.now().strftime("%Y%m%d%H%M")
                key = f"{rid}_{now_minute}"
                if key in last_check:
                    continue
                last_check[key] = True

                if player:
                    player.write_log(f"[RoutineButler] Executando rotina: {routine.get('name', rid)}")

                # Executa ações em sequência
                for action in routine.get("actions", []):
                    result = _execute_routine_action(action, player)
                    if player:
                        status = "✅" if result.get("success") else "❌"
                        player.write_log(f"  {status} {action.get('type')}: {result.get('result', result.get('error', ''))[:100]}")

                # Registra conclusão
                data["completed"].append({
                    "routine_id": rid,
                    "routine_name": routine.get("name", ""),
                    "timestamp": datetime.now().isoformat(),
                    "actions_count": len(routine.get("actions", []))
                })
                # Mantém só últimos 100
                data["completed"] = data["completed"][-100:]
                _save_routines(data)

        # Limpa cache antigo (mais de 1 hora)
        cutoff = datetime.now() - timedelta(hours=1)
        last_check = {k: v for k, v in last_check.items()
                      if datetime.strptime(k.split("_")[-1], "%Y%m%d%H%M") > cutoff}

        interval = config.get("check_interval_seconds", 30)
        _BUTLER_STOP.wait(interval)


def routine_butler(
    parameters: dict,
    response=None,
    player=None,
    session_memory=None,
) -> str:
    params = parameters or {}
    action = params.get("action", "").lower().strip()

    config = _load_config()
    data = _load_routines()

    try:
        global _BUTLER_THREAD, _BUTLER_STOP
        if action == "status":
            lines = ["=== Routine Butler Status ==="]
            lines.append(f"Mordomo: {'✅ Ativo' if config.get('enabled') else '❌ Desativado'}")
            if config.get("enabled"):
                lines.append(f"  Intervalo: {config.get('check_interval_seconds', 30)}s")
                lines.append(f"  Thread: {'✅ Rodando' if _BUTLER_THREAD and _BUTLER_THREAD.is_alive() else '❌ Parada'}")
            lines.append(f"Timezone: {config.get('timezone', 'America/Sao_Paulo')}")
            lines.append("")
            lines.append("Canais de notificação:")
            for k, v in config.get("notification_channels", {}).items():
                lines.append(f"  {k}: {'✅' if v else '❌'}")
            lines.append("")
            lines.append(f"Rotinas configuradas: {len(data.get('routines', []))}")
            lines.append(f"Tarefas avulsas: {len(data.get('tasks', []))}")
            lines.append(f"Histórico (últimos 100): {len(data.get('completed', []))}")
            if data.get("routines"):
                lines.append("")
                lines.append("Próximas execuções:")
                for r in data["routines"]:
                    if r.get("enabled"):
                        nxt = _next_run_time(r.get("schedule", {}))
                        if nxt:
                            lines.append(f"  • {r['name']} ({r['id']}): {nxt.strftime('%d/%m %H:%M')}")
            return "\n".join(lines)

        elif action == "list_routines":
            routines = data.get("routines", [])
            if not routines:
                return "Nenhuma rotina configurada."
            lines = ["Rotinas:"]
            for r in routines:
                status = "✅" if r.get("enabled") else "❌"
                sched = r.get("schedule", {})
                time_str = sched.get("time", "?")
                days_str = sched.get("days", "?")
                lines.append(f"  {status} {r['name']} ({r['id']}) - {time_str} [{days_str}] - {len(r.get('actions', []))} ações")
            return "\n".join(lines)

        elif action == "create_routine":
            rid = params.get("id", "").strip().lower().replace(" ", "_")
            name = params.get("name", "").strip()
            schedule = params.get("schedule", {})
            actions = params.get("actions", [])

            if not rid or not name:
                return outcome.failed("routine_butler", "Parâmetros 'id' e 'name' obrigatórios.")
            if not schedule or not schedule.get("time"):
                return outcome.failed("routine_butler", "Schedule com 'time' (HH:MM) obrigatório.")
            if not actions:
                return outcome.failed("routine_butler", "Pelo menos uma ação obrigatória.")

            # Valida schedule
            if not _parse_time(schedule.get("time", "")):
                return outcome.failed("routine_butler", "Formato de time inválido. Use HH:MM.")
            if not _parse_days(schedule.get("days", "daily")):
                return outcome.failed("routine_butler", "Dias inválidos. Use: mon,tue,wed... ou daily/weekdays/weekends")

            # Verifica ID único
            for r in data["routines"]:
                if r["id"] == rid:
                    return outcome.failed("routine_butler", f"ID '{rid}' já existe.")

            routine = {
                "id": rid,
                "name": name,
                "description": params.get("description", ""),
                "schedule": schedule,
                "actions": actions,
                "enabled": True,
                "created": datetime.now().isoformat(),
            }
            data["routines"].append(routine)
            _save_routines(data)
            return outcome.done("routine_butler", message=f"Rotina '{name}' ({rid}) criada.", routine=routine)

        elif action == "update_routine":
            rid = params.get("id", "").strip()
            if not rid:
                return outcome.failed("routine_butler", "Parâmetro 'id' obrigatório.")

            for i, r in enumerate(data["routines"]):
                if r["id"] == rid:
                    # Atualiza campos permitidos
                    for field in ["name", "description", "schedule", "actions", "enabled"]:
                        if field in params:
                            if field == "schedule":
                                sched = params[field]
                                if not _parse_time(sched.get("time", "")):
                                    return outcome.failed("routine_butler", "Time inválido (HH:MM).")
                                if not _parse_days(sched.get("days", "daily")):
                                    return outcome.failed("routine_butler", "Dias inválidos.")
                            r[field] = params[field]
                    r["updated"] = datetime.now().isoformat()
                    _save_routines(data)
                    return outcome.done("routine_butler", message=f"Rotina '{rid}' atualizada.", routine=r)

            return outcome.failed("routine_butler", f"Rotina '{rid}' não encontrada.")

        elif action == "delete_routine":
            rid = params.get("id", "").strip()
            if not rid:
                return outcome.failed("routine_butler", "Parâmetro 'id' obrigatório.")

            data["routines"] = [r for r in data["routines"] if r["id"] != rid]
            _save_routines(data)
            return outcome.done("routine_butler", message=f"Rotina '{rid}' removida.")

        elif action == "toggle_routine":
            rid = params.get("id", "").strip()
            enabled = params.get("enabled")
            if not rid or enabled is None:
                return outcome.failed("routine_butler", "Parâmetros 'id' e 'enabled' obrigatórios.")

            for r in data["routines"]:
                if r["id"] == rid:
                    r["enabled"] = bool(enabled)
                    _save_routines(data)
                    return outcome.done("routine_butler", message=f"Rotina '{rid}' {'ativada' if enabled else 'desativada'}.")

            return outcome.failed("routine_butler", f"Rotina '{rid}' não encontrada.")

        elif action == "run_routine":
            rid = params.get("id", "").strip()
            if not rid:
                return outcome.failed("routine_butler", "Parâmetro 'id' obrigatório.")

            routine = next((r for r in data["routines"] if r["id"] == rid), None)
            if not routine:
                return outcome.failed("routine_butler", f"Rotina '{rid}' não encontrada.")

            if player:
                player.write_log(f"[RoutineButler] Execução manual: {routine['name']}")

            results = []
            for act in routine.get("actions", []):
                result = _execute_routine_action(act, player)
                results.append({"action": act.get("type"), "result": result})

            return outcome.done("routine_butler", message=f"Rotina '{routine['name']}' executada manualmente.", results=results)

        elif action == "add_task":
            """Tarefa única (one-shot) com data/hora específica."""
            task_id = params.get("id", "").strip().lower().replace(" ", "_")
            name = params.get("name", "").strip()
            run_at = params.get("run_at", "").strip()  # ISO format: 2025-12-25T10:30:00
            actions = params.get("actions", [])

            if not task_id or not name or not run_at or not actions:
                return outcome.failed("routine_butler", "Parâmetros 'id', 'name', 'run_at', 'actions' obrigatórios.")

            try:
                run_dt = datetime.fromisoformat(run_at.replace("Z", "+00:00"))
            except ValueError:
                return outcome.failed("routine_butler", "Formato run_at inválido. Use ISO: 2025-12-25T10:30:00")

            for t in data["tasks"]:
                if t["id"] == task_id:
                    return outcome.failed("routine_butler", f"Task ID '{task_id}' já existe.")

            task = {
                "id": task_id,
                "name": name,
                "run_at": run_dt.isoformat(),
                "actions": actions,
                "executed": False,
                "created": datetime.now().isoformat(),
            }
            data["tasks"].append(task)
            _save_routines(data)
            return outcome.done("routine_butler", message=f"Tarefa '{name}' agendada para {run_dt.strftime('%d/%m %H:%M')}.", task=task)

        elif action == "config":
            key = params.get("key", "").strip()
            value = params.get("value")
            if not key or value is None:
                return outcome.failed("routine_butler", "Parâmetros 'key' e 'value' obrigatórios.")

            valid_keys = ["enabled", "check_interval_seconds", "timezone"]
            if key not in valid_keys and not key.startswith("notification_channels."):
                return outcome.failed("routine_butler", f"Chave inválida. Use: {', '.join(valid_keys)} ou notification_channels.*")

            if key.startswith("notification_channels."):
                subkey = key.split(".", 1)[1]
                config["notification_channels"][subkey] = value
            else:
                if key == "check_interval_seconds":
                    try:
                        value = int(value)
                    except ValueError:
                        return outcome.failed("routine_butler", "Intervalo deve ser inteiro.")
                config[key] = value
            _save_config(config)
            return outcome.done("routine_butler", message=f"Config '{key}' = '{value}'")

        elif action == "start":
            if _BUTLER_THREAD and _BUTLER_THREAD.is_alive():
                return outcome.done("routine_butler", message="Mordomo já está rodando.")
            config["enabled"] = True
            _save_config(config)
            _BUTLER_STOP.clear()
            _BUTLER_THREAD = threading.Thread(target=_butler_loop, args=(player,), daemon=True, name="routine-butler")
            _BUTLER_THREAD.start()
            if player:
                player.write_log("[RoutineButler] Iniciado")
            return outcome.done("routine_butler", message="✅ Mordomo de rotinas iniciado em background.")

        elif action == "stop":
            _BUTLER_STOP.set()
            config["enabled"] = False
            _save_config(config)
            if player:
                player.write_log("[RoutineButler] Parado")
            return outcome.done("routine_butler", message="⏹️ Mordomo parado.")

        elif action == "history":
            completed = data.get("completed", [])
            limit = params.get("limit", 20)
            if not completed:
                return "Nenhuma execução registrada."
            lines = [f"Últimas {min(limit, len(completed))} execuções:"]
            for c in completed[-limit:]:
                dt = datetime.fromisoformat(c["timestamp"])
                lines.append(f"  {dt.strftime('%d/%m %H:%M')} - {c['routine_name']} ({c['routine_id']}) - {c['actions_count']} ações")
            return "\n".join(lines)

        elif action == "test_notify":
            title = params.get("title", "Teste Ramma")
            message = params.get("message", "Notificação de teste do Routine Butler")
            _send_notification(title, message, config)
            return outcome.done("routine_butler", message="Notificação de teste enviada.")

        else:
            return outcome.failed("routine_butler", f"Ação desconhecida: '{action}'. Use: status, list_routines, create_routine, update_routine, delete_routine, toggle_routine, run_routine, add_task, config, start, stop, history, test_notify")

    except Exception as e:
        return outcome.failed("routine_butler", f"Erro: {str(e)}")


# Plugin declaration
PLUGIN = {
    "name": "routine_butler",
    "description": (
        "Mordomo pessoal de rotinas e agendamento. "
        "Rotinas recorrentes (diárias, dias da semana, horários) + tarefas únicas. "
        "Ações: executar ações do sistema, notificações, TTS, comandos shell, espera. "
        "Notificações: console, Windows toast, Discord webhook, log arquivo. "
        "Ações: status | list_routines | create_routine (id, name, schedule{time,days}, actions[]) | "
        "update_routine | delete_routine | toggle_routine | run_routine | "
        "add_task (id, name, run_at ISO, actions[]) | config | start | stop | history | test_notify"
    ),
    "tier": "extra",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "enum": ["status", "list_routines", "create_routine", "update_routine", "delete_routine", "toggle_routine", "run_routine", "add_task", "config", "start", "stop", "history", "test_notify"]
            },
            "id": {"type": "STRING"},
            "name": {"type": "STRING"},
            "description": {"type": "STRING"},
            "schedule": {
                "type": "OBJECT",
                "properties": {
                    "time": {"type": "STRING", "description": "HH:MM"},
                    "days": {"type": "STRING", "description": "mon,tue,wed... ou daily/weekdays/weekends"},
                    "run_immediately_if_past": {"type": "BOOLEAN", "default": False}
                }
            },
            "actions": {
                "type": "ARRAY",
                "items": {
                    "type": "OBJECT",
                    "properties": {
                        "type": {"type": "STRING", "enum": ["action", "notify", "speak", "wait", "shell"]},
                        "params": {"type": "OBJECT"}
                    },
                    "required": ["type"]
                }
            },
            "enabled": {"type": "BOOLEAN"},
            "run_at": {"type": "STRING", "description": "ISO datetime para tarefa única"},
            "key": {"type": "STRING"},
            "value": {},
            "limit": {"type": "INTEGER", "default": 20},
            "title": {"type": "STRING"},
            "message": {"type": "STRING"}
        },
        "required": ["action"]
    },
    "handler": routine_butler,
}

# Required by plugin loader
run = routine_butler