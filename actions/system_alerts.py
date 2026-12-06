# pyright: reportCallIssue=false, reportArgumentType=false, reportOptionalMemberAccess=false
# pyright: reportAttributeAccessIssue=false, reportOptionalSubscript=false, reportOptionalCall=false
"""
Monitoramento Proativo do Sistema com Alertas (Ideia #6)
Monitora CPU, RAM, Disco, Temperatura, Bateria, Rede.
Emite alertas via Discord/Notificação/Arquivo quando limites excedidos.
"""
import asyncio
import json
import platform
import threading
import time
from pathlib import Path
from core import outcome

try:
    import psutil
    _PSUTIL = True
except ImportError:
    _PSUTIL = False

try:
    import wmi
    _WMI = True
except ImportError:
    _WMI = False

try:
    import aiohttp
    _AIOHTTP = True
except ImportError:
    _AIOHTTP = False


def _get_config_path():
    import sys
    from pathlib import Path
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent / "config" / "system_alerts.json"
    return Path(__file__).resolve().parent.parent / "config" / "system_alerts.json"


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
        "thresholds": {
            "cpu_percent": 85,
            "ram_percent": 90,
            "disk_percent": 90,
            "cpu_temp_celsius": 80,
            "battery_percent_low": 20,
            "battery_percent_critical": 10,
        },
        "alert_channels": {
            "discord_webhook": "",
            "file_log": True,
            "windows_notification": True,
            "console": True,
        },
        "cooldown_seconds": 300,
    }


_LAST_ALERT_TIME = {}


def _should_alert(alert_type: str, cooldown: int) -> bool:
    now = time.time()
    last = _LAST_ALERT_TIME.get(alert_type, 0)
    if now - last >= cooldown:
        _LAST_ALERT_TIME[alert_type] = now
        return True
    return False


def _send_discord_alert(webhook_url: str, title: str, message: str, color: int = 0xFF0000) -> bool:
    if not _AIOHTTP or not webhook_url:
        return False
    try:
        payload = {
            "embeds": [{
                "title": title,
                "description": message,
                "color": color,
                "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "footer": {"text": "Ramma System Alerts"}
            }]
        }
        asyncio.run(_post_webhook(webhook_url, payload))
        return True
    except Exception:
        return False


async def _post_webhook(url: str, payload: dict) -> None:
    async with aiohttp.ClientSession() as session:
        await session.post(url, json=payload)


def _show_windows_notification(title: str, message: str) -> None:
    if platform.system() != "Windows":
        return
    try:
        import subprocess
        script = f"""
        $wshell = New-Object -ComObject WScript.Shell
        $wshell.Popup("{message}", 5, "{title}", 0x40)
        """
        subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                       capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
    except Exception:
        pass


def _log_alert_to_file(alert_type: str, message: str) -> None:
    try:
        log_path = Path(__file__).resolve().parent.parent / "logs" / "system_alerts.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        entry = f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] [{alert_type}] {message}\n"
        log_path.write_text(entry, encoding="utf-8", append=True)
    except Exception:
        pass


def _emit_alert(alert_type: str, title: str, message: str, color: int = 0xFF0000, config: dict = None) -> None:
    if config is None:
        config = _load_config()

    channels = config.get("alert_channels", {})

    if channels.get("console"):
        print(f"[ALERT:{alert_type}] {title}: {message}")

    if channels.get("file_log"):
        _log_alert_to_file(alert_type, f"{title}: {message}")

    if channels.get("windows_notification"):
        _show_windows_notification(f"Ramma: {title}", message)

    webhook = channels.get("discord_webhook", "").strip()
    if webhook:
        _send_discord_alert(webhook, title, message, color)


def _get_cpu_temp() -> float | None:
    """Tenta obter temperatura da CPU (Windows via WMI)."""
    if not _WMI or platform.system() != "Windows":
        return None
    try:
        c = wmi.WMI(namespace="root\\wmi")
        temps = c.MSAcpi_ThermalZoneTemperature()
        for t in temps:
            # CurrentTemperature em décimos de Kelvin
            temp_k = t.CurrentTemperature / 10.0
            temp_c = temp_k - 273.15
            if 0 < temp_c < 150:
                return round(temp_c, 1)
    except Exception:
        pass
    return None


def _get_gpu_temp() -> float | None:
    """Tenta obter temperatura da GPU via WMI (NVIDIA/AMD)."""
    if not _WMI or platform.system() != "Windows":
        return None
    try:
        c = wmi.WMI(namespace="root\\wmi")
        # Alguns drivers expõem GPU temp
        temps = c.MSAcpi_ThermalZoneTemperature()
        for t in temps:
            temp_k = t.CurrentTemperature / 10.0
            temp_c = temp_k - 273.15
            if 30 < temp_c < 120:
                return round(temp_c, 1)
    except Exception:
        pass
    return None


def _check_system(config: dict, player=None) -> dict:
    """Faz uma checagem completa e retorna alertas detectados."""
    if not _PSUTIL:
        return {"error": "psutil não instalado (pip install psutil)"}

    thresholds = config.get("thresholds", {})
    alerts = []

    # CPU
    cpu_pct = psutil.cpu_percent(interval=0.5)
    if cpu_pct >= thresholds.get("cpu_percent", 85):
        alerts.append({
            "type": "cpu_high",
            "title": "⚠️ CPU Alta",
            "message": f"Uso de CPU em {cpu_pct:.1f}% (limite: {thresholds['cpu_percent']}%)",
            "value": cpu_pct,
            "threshold": thresholds["cpu_percent"],
        })

    # RAM
    ram = psutil.virtual_memory()
    ram_pct = ram.percent
    if ram_pct >= thresholds.get("ram_percent", 90):
        alerts.append({
            "type": "ram_high",
            "title": "⚠️ RAM Alta",
            "message": f"Uso de RAM em {ram_pct:.1f}% ({ram.used//1024**3}GB/{ram.total//1024**3}GB, limite: {thresholds['ram_percent']}%)",
            "value": ram_pct,
            "threshold": thresholds["ram_percent"],
        })

    # Disco (partição do sistema)
    disk = psutil.disk_usage("C:\\" if platform.system() == "Windows" else "/")
    disk_pct = (disk.used / disk.total) * 100
    if disk_pct >= thresholds.get("disk_percent", 90):
        alerts.append({
            "type": "disk_full",
            "title": "⚠️ Disco Quase Cheio",
            "message": f"Disco C: em {disk_pct:.1f}% ({disk.used//1024**3}GB/{disk.total//1024**3}GB, limite: {thresholds['disk_percent']}%)",
            "value": disk_pct,
            "threshold": thresholds["disk_percent"],
        })

    # Temperatura CPU
    cpu_temp = _get_cpu_temp()
    if cpu_temp is not None:
        temp_threshold = thresholds.get("cpu_temp_celsius", 80)
        if cpu_temp >= temp_threshold:
            alerts.append({
                "type": "cpu_temp_high",
                "title": "🌡️ CPU Superaquecendo",
                "message": f"Temperatura da CPU: {cpu_temp}°C (limite: {temp_threshold}°C)",
                "value": cpu_temp,
                "threshold": temp_threshold,
            })

    # Bateria (laptop)
    if hasattr(psutil, "sensors_battery"):
        battery = psutil.sensors_battery()
        if battery:
            bat_pct = battery.percent
            if not battery.power_plugged:
                if bat_pct <= thresholds.get("battery_percent_critical", 10):
                    alerts.append({
                        "type": "battery_critical",
                        "title": "🔴 Bateria Crítica",
                        "message": f"Bateria em {bat_pct:.0f}% e não está carregando!",
                        "value": bat_pct,
                        "threshold": thresholds["battery_percent_critical"],
                    })
                elif bat_pct <= thresholds.get("battery_percent_low", 20):
                    alerts.append({
                        "type": "battery_low",
                        "title": "🟡 Bateria Baixa",
                        "message": f"Bateria em {bat_pct:.0f}% (não está carregando). Conecte o carregador.",
                        "value": bat_pct,
                        "threshold": thresholds["battery_percent_low"],
                    })

    # Rede - conexão perdida (opcional)
    try:
        import socket
        socket.create_connection(("8.8.8.8", 53), timeout=2)
    except OSError:
        alerts.append({
            "type": "network_down",
            "title": "🌐 Sem Internet",
            "message": "Não foi possível conectar à internet (8.8.8.8:53).",
            "value": 0,
            "threshold": 1,
        })

    return {"alerts": alerts, "cpu_temp": cpu_temp, "cpu_pct": cpu_pct, "ram_pct": ram_pct, "disk_pct": disk_pct}


_MONITOR_THREAD = None
_MONITOR_STOP = threading.Event()


def _monitor_loop(player=None):
    """Loop de monitoramento em background."""
    global _MONITOR_STOP
    while not _MONITOR_STOP.is_set():
        config = _load_config()
        if not config.get("enabled", True):
            time.sleep(10)
            continue

        result = _check_system(config, player)
        alerts = result.get("alerts", [])
        cooldown = config.get("cooldown_seconds", 300)

        for alert in alerts:
            atype = alert["type"]
            if _should_alert(atype, cooldown):
                _emit_alert(atype, alert["title"], alert["message"], config=config)

        interval = config.get("check_interval_seconds", 30)
        _MONITOR_STOP.wait(interval)


def system_alerts(
    parameters: dict,
    response=None,
    player=None,
    session_memory=None,
) -> str:
    params = parameters or {}
    action = params.get("action", "").lower().strip()

    if not _PSUTIL:
        return outcome.failed("system_alerts", "psutil não instalado. Rode: pip install psutil")

    config = _load_config()

    try:
        global _MONITOR_THREAD, _MONITOR_STOP
        if action == "status":
            result = _check_system(config, player)
            alerts = result.get("alerts", [])
            lines = ["=== System Alerts Status ==="]
            lines.append(f"Monitoramento: {'✅ Ativo' if config.get('enabled') else '❌ Desativado'}")
            lines.append(f"Intervalo: {config.get('check_interval_seconds', 30)}s")
            lines.append(f"Cooldown: {config.get('cooldown_seconds', 300)}s")
            lines.append(f"Thread ativa: {'✅' if _MONITOR_THREAD and _MONITOR_THREAD.is_alive() else '❌'}")
            lines.append("")
            lines.append("Limiares:")
            for k, v in config.get("thresholds", {}).items():
                lines.append(f"  {k}: {v}")
            lines.append("")
            lines.append("Canais de alerta:")
            for k, v in config.get("alert_channels", {}).items():
                lines.append(f"  {k}: {'✅' if v else '❌'}")
            lines.append("")
            if alerts:
                lines.append("Alertas ATIVOS agora:")
                for a in alerts:
                    lines.append(f"  • {a['title']}: {a['message']}")
            else:
                lines.append("✅ Nenhum alerta no momento")
            if result.get("cpu_temp"):
                lines.append(f"\nTemperatura CPU: {result['cpu_temp']}°C")
            return "\n".join(lines)

        elif action == "check_once":
            result = _check_system(config, player)
            alerts = result.get("alerts", [])
            if not alerts:
                return outcome.done("system_alerts", message="✅ Sistema OK - nenhum alerta.", alerts=alerts)
            msgs = [f"⚠️ {len(alerts)} alerta(s) detectado(s):"]
            for a in alerts:
                msgs.append(f"  • {a['title']}: {a['message']}")
            return outcome.done("system_alerts", message="\n".join(msgs), alerts=alerts)

        elif action == "start":
            if _MONITOR_THREAD and _MONITOR_THREAD.is_alive():
                return outcome.done("system_alerts", message="Monitoramento já está rodando.")
            _MONITOR_STOP.clear()
            config["enabled"] = True
            _save_config(config)
            _MONITOR_THREAD = threading.Thread(target=_monitor_loop, args=(player,), daemon=True, name="system-alerts")
            _MONITOR_THREAD.start()
            if player:
                player.write_log("[SystemAlerts] Monitoramento iniciado")
            return outcome.done("system_alerts", message="✅ Monitoramento proativo iniciado em background.")

        elif action == "stop":
            _MONITOR_STOP.set()
            config["enabled"] = False
            _save_config(config)
            if player:
                player.write_log("[SystemAlerts] Monitoramento parado")
            return outcome.done("system_alerts", message="⏹️ Monitoramento parado.")

        elif action == "config_threshold":
            key = params.get("key", "").strip()
            value = params.get("value")
            if not key or value is None:
                return outcome.failed("system_alerts", "Parâmetros 'key' e 'value' obrigatórios.")
            valid_keys = ["cpu_percent", "ram_percent", "disk_percent", "cpu_temp_celsius", "battery_percent_low", "battery_percent_critical"]
            if key not in valid_keys:
                return outcome.failed("system_alerts", f"Chave inválida. Use: {', '.join(valid_keys)}")
            try:
                config["thresholds"][key] = float(value)
                _save_config(config)
                return outcome.done("system_alerts", message=f"Limiar '{key}' alterado para {value}.")
            except ValueError:
                return outcome.failed("system_alerts", "Valor deve ser numérico.")

        elif action == "config_channel":
            channel = params.get("channel", "").strip()
            value = params.get("value")
            if not channel or value is None:
                return outcome.failed("system_alerts", "Parâmetros 'channel' e 'value' obrigatórios.")
            valid_channels = ["discord_webhook", "file_log", "windows_notification", "console"]
            if channel not in valid_channels:
                return outcome.failed("system_alerts", f"Canal inválido. Use: {', '.join(valid_channels)}")
            if channel == "discord_webhook":
                config["alert_channels"][channel] = str(value).strip()
            else:
                config["alert_channels"][channel] = bool(value)
            _save_config(config)
            return outcome.done("system_alerts", message=f"Canal '{channel}' configurado.")

        elif action == "config_interval":
            interval = params.get("interval")
            if interval is None:
                return outcome.failed("system_alerts", "Parâmetro 'interval' obrigatório (segundos).")
            try:
                config["check_interval_seconds"] = int(interval)
                _save_config(config)
                return outcome.done("system_alerts", message=f"Intervalo de checagem alterado para {interval}s.")
            except ValueError:
                return outcome.failed("system_alerts", "Intervalo deve ser inteiro (segundos).")

        elif action == "config_cooldown":
            cooldown = params.get("cooldown")
            if cooldown is None:
                return outcome.failed("system_alerts", "Parâmetro 'cooldown' obrigatório (segundos).")
            try:
                config["cooldown_seconds"] = int(cooldown)
                _save_config(config)
                return outcome.done("system_alerts", message=f"Cooldown de alertas alterado para {cooldown}s.")
            except ValueError:
                return outcome.failed("system_alerts", "Cooldown deve ser inteiro (segundos).")

        elif action == "test_alert":
            _emit_alert("test", "🧪 Teste de Alerta", "Este é um alerta de teste do sistema Ramma.", 0x00FF00, config)
            return outcome.done("system_alerts", message="Alerta de teste enviado para todos os canais configurados.")

        else:
            return outcome.failed("system_alerts", f"Ação desconhecida: '{action}'. Use: status, check_once, start, stop, config_threshold, config_channel, config_interval, config_cooldown, test_alert")

    except Exception as e:
        return outcome.failed("system_alerts", f"Erro: {str(e)}")


# ── Tool declaration ────────────────────────────────────────────────────────
TOOL = {
    "name": "system_alerts",
    "description": (
        "Monitoramento proativo do sistema com alertas automáticos. "
        "Monitora: CPU, RAM, Disco, Temperatura CPU, Bateria, Internet. "
        "Alertas via: Discord Webhook, Notificação Windows, Log arquivo, Console. "
        "Ações: status | check_once | start | stop | "
        "config_threshold (key, value) | config_channel (channel, value) | "
        "config_interval (interval) | config_cooldown (cooldown) | test_alert"
    ),
    "tier": "core",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "description": "status | check_once | start | stop | config_threshold | config_channel | config_interval | config_cooldown | test_alert",
                "enum": ["status", "check_once", "start", "stop", "config_threshold", "config_channel", "config_interval", "config_cooldown", "test_alert"]
            },
            "key": {"type": "STRING", "description": "Chave do limiar (cpu_percent, ram_percent, disk_percent, cpu_temp_celsius, battery_percent_low, battery_percent_critical)"},
            "value": {"type": "NUMBER", "description": "Valor do limiar"},
            "channel": {"type": "STRING", "description": "Canal de alerta (discord_webhook, file_log, windows_notification, console)"},
            "interval": {"type": "INTEGER", "description": "Intervalo de checagem em segundos"},
            "cooldown": {"type": "INTEGER", "description": "Cooldown entre alertas do mesmo tipo em segundos"}
        },
        "required": ["action"]
    },
    "handler": system_alerts,
}