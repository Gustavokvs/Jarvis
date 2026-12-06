# pyright: reportCallIssue=false, reportArgumentType=false, reportOptionalMemberAccess=false
# pyright: reportAttributeAccessIssue=false, reportOptionalSubscript=false, reportOptionalCall=false
"""
Discord em Background - Envia mensagens sem roubar foco.
Usa Webhook (simples, só envio) ou Bot (completo, precisa token + discord.py).
"""
import asyncio
import threading
from core import outcome

try:
    import aiohttp
    _AIOHTTP = True
except ImportError:
    _AIOHTTP = False

try:
    import discord
    _DISCORD = True
except ImportError:
    _DISCORD = False
    discord = None


def _get_config_path():
    import sys
    from pathlib import Path
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent / "config" / "discord_config.json"
    return Path(__file__).resolve().parent.parent / "config" / "discord_config.json"


def _load_config() -> dict:
    path = _get_config_path()
    if not path.exists():
        return {}
    try:
        import json
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save_config(config: dict) -> None:
    import json
    path = _get_config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(config, indent=2, ensure_ascii=False), encoding="utf-8")


async def _send_webhook(webhook_url: str, content: str, username: str = None, avatar_url: str = None) -> dict:
    if not _AIOHTTP:
        return {"success": False, "error": "aiohttp não instalado (pip install aiohttp)"}
    try:
        payload = {"content": content}
        if username:
            payload["username"] = username
        if avatar_url:
            payload["avatar_url"] = avatar_url
        async with aiohttp.ClientSession() as session:
            async with session.post(webhook_url, json=payload) as resp:
                if resp.status in (200, 204):
                    return {"success": True}
                text = await resp.text()
                return {"success": False, "error": f"HTTP {resp.status}: {text}"}
    except Exception as e:
        return {"success": False, "error": str(e)}


async def _send_bot_message(bot_token: str, channel_id: str, content: str) -> dict:
    """Envia mensagem via bot Discord usando discord.py"""
    if not _DISCORD:
        return {"success": False, "error": "discord.py não disponível"}

    # Intents mínimos para enviar mensagens
    intents = discord.Intents.default()
    intents.message_content = True

    client = discord.Client(intents=intents)
    result = {"success": False, "error": "Timeout"}

    @client.event
    async def on_ready():
        try:
            channel = client.get_channel(int(channel_id))
            if channel is None:
                # Tenta buscar o canal via API
                channel = await client.fetch_channel(int(channel_id))

            if channel is None:
                result["error"] = f"Canal {channel_id} não encontrado ou bot sem acesso"
                await client.close()
                return

            await channel.send(content)
            result["success"] = True
            result["error"] = None
        except discord.NotFound:
            result["error"] = f"Canal {channel_id} não encontrado"
        except discord.Forbidden:
            result["error"] = f"Bot sem permissão para enviar no canal {channel_id}"
        except discord.HTTPException as e:
            result["error"] = f"Erro HTTP Discord: {e}"
        except ValueError:
            result["error"] = f"channel_id inválido: {channel_id}"
        except Exception as e:
            result["error"] = str(e)
        finally:
            await client.close()

    try:
        await asyncio.wait_for(client.start(bot_token), timeout=30.0)
    except asyncio.TimeoutError:
        result["error"] = "Timeout conectando ao Discord"
        await client.close()
    except discord.LoginFailure:
        result["error"] = "Token de bot inválido"
        await client.close()
    except Exception as e:
        result["error"] = str(e)
        await client.close()

    return result


async def _send_dm_by_user_id(bot_token: str, user_id: str, content: str) -> dict:
    """Envia DM via bot Discord criando canal DM com o usuário"""
    if not _DISCORD:
        return {"success": False, "error": "discord.py não disponível"}

    intents = discord.Intents.default()
    intents.message_content = True

    client = discord.Client(intents=intents)
    result = {"success": False, "error": "Timeout"}

    @client.event
    async def on_ready():
        try:
            user = await client.fetch_user(int(user_id))
            dm_channel = await user.create_dm()
            await dm_channel.send(content)
            result["success"] = True
            result["error"] = None
        except discord.NotFound:
            result["error"] = f"Usuário {user_id} não encontrado"
        except discord.Forbidden:
            result["error"] = f"Não posso enviar DM para {user_id} (DMs fechadas ou bot bloqueado)"
        except discord.HTTPException as e:
            result["error"] = f"Erro HTTP Discord: {e}"
        except ValueError:
            result["error"] = f"user_id inválido: {user_id}"
        except Exception as e:
            result["error"] = str(e)
        finally:
            await client.close()

    try:
        await asyncio.wait_for(client.start(bot_token), timeout=30.0)
    except asyncio.TimeoutError:
        result["error"] = "Timeout conectando ao Discord"
        await client.close()
    except discord.LoginFailure:
        result["error"] = "Token de bot inválido"
        await client.close()
    except Exception as e:
        result["error"] = str(e)
        await client.close()

    return result


def discord_background(
    parameters: dict,
    response=None,
    player=None,
    session_memory=None,
) -> str:
    params = parameters or {}
    action = params.get("action", "").lower().strip()

    config = _load_config()
    webhook_url = config.get("webhook_url", "").strip()
    bot_token = config.get("bot_token", "").strip()

    if player:
        print(f"[DiscordBG] {action}")

    try:
        if action == "config_webhook":
            url = params.get("webhook_url", "").strip()
            if not url:
                return outcome.failed("discord_background", "URL do webhook obrigatória.")
            config["webhook_url"] = url
            _save_config(config)
            return outcome.done("discord_background", message="Webhook configurado com sucesso.")

        elif action == "config_bot":
            token = params.get("bot_token", "").strip()
            if not token:
                return outcome.failed("discord_background", "Token do bot obrigatório.")
            config["bot_token"] = token
            _save_config(config)
            return outcome.done("discord_background", message="Bot token configurado.")

        elif action == "send_webhook":
            if not webhook_url:
                return outcome.failed("discord_background", "Webhook não configurado. Use action='config_webhook' primeiro.")
            content = params.get("content", "").strip()
            if not content:
                return outcome.failed("discord_background", "Conteúdo da mensagem obrigatório.")
            username = params.get("username", "Ramma")
            avatar_url = params.get("avatar_url", "")

            def _send():
                result = asyncio.run(_send_webhook(webhook_url, content, username, avatar_url or None))
                if player:
                    if result["success"]:
                        player.write_log(f"[DiscordBG] ✅ Mensagem enviada via webhook")
                    else:
                        player.write_log(f"[DiscordBG] ❌ Falha: {result['error']}")

            threading.Thread(target=_send, daemon=True, name="discord-webhook").start()
            return outcome.started("discord_background", message="Enviando mensagem via webhook...")

        elif action == "send_bot":
            if not bot_token:
                return outcome.failed("discord_background", "Bot token não configurado. Use action='config_bot' primeiro.")
            channel_id = params.get("channel_id", "").strip()
            content = params.get("content", "").strip()
            if not channel_id or not content:
                return outcome.failed("discord_background", "channel_id e content obrigatórios.")

            if not _DISCORD:
                return outcome.failed("discord_background", "discord.py não instalado (pip install discord.py)")

            def _send():
                try:
                    result = asyncio.run(_send_bot_message(bot_token, channel_id, content))
                    if player:
                        if result["success"]:
                            player.write_log(f"[DiscordBG] ✅ Mensagem enviada via bot para canal {channel_id}")
                        else:
                            player.write_log(f"[DiscordBG] ❌ Falha bot: {result['error']}")
                except Exception as e:
                    if player:
                        player.write_log(f"[DiscordBG] ❌ Erro inesperado: {str(e)}")

            threading.Thread(target=_send, daemon=True, name="discord-bot").start()
            return outcome.started("discord_background", message=f"Enviando mensagem via bot para canal {channel_id}...")

        elif action == "send_dm_user":
            if not bot_token:
                return outcome.failed("discord_background", "Bot token não configurado. Use action='config_bot' primeiro.")
            user_id = params.get("user_id", "").strip()
            content = params.get("content", "").strip()
            if not user_id or not content:
                return outcome.failed("discord_background", "user_id e content obrigatórios.")

            if not _DISCORD:
                return outcome.failed("discord_background", "discord.py não instalado (pip install discord.py)")

            def _send_dm():
                try:
                    result = asyncio.run(_send_dm_by_user_id(bot_token, user_id, content))
                    if player:
                        if result["success"]:
                            player.write_log(f"[DiscordBG] ✅ DM enviada para usuário {user_id}")
                        else:
                            player.write_log(f"[DiscordBG] ❌ Falha DM: {result['error']}")
                except Exception as e:
                    if player:
                        player.write_log(f"[DiscordBG] ❌ Erro inesperado: {str(e)}")

            threading.Thread(target=_send_dm, daemon=True, name="discord-dm").start()
            return outcome.started("discord_background", message=f"Enviando DM para usuário {user_id}...")

        elif action == "status":
            lines = ["Discord Background Status:"]
            lines.append(f"  Webhook: {'✅ Configurado' if webhook_url else '❌ Não configurado'}")
            lines.append(f"  Bot Token: {'✅ Configurado' if bot_token else '❌ Não configurado'}")
            lines.append(f"  aiohttp: {'✅' if _AIOHTTP else '❌ (pip install aiohttp)'}")
            lines.append(f"  discord.py: {'✅' if _DISCORD else '❌ (pip install discord.py)'}")
            return "\n".join(lines)

        elif action == "test":
            if not webhook_url and not bot_token:
                return outcome.failed("discord_background", "Webhook ou Bot Token não configurado.")
            test_msg = params.get("content", "🤖 Teste da Ramma - Discord Background funcionando!")
            if webhook_url:
                result = asyncio.run(_send_webhook(webhook_url, test_msg, "Ramma Test"))
                if result["success"]:
                    return outcome.done("discord_background", message="Mensagem de teste enviada via webhook!")
                return outcome.failed("discord_background", f"Falha no teste webhook: {result['error']}")
            else:
                # Test via bot
                channel_id = params.get("channel_id", "").strip()
                if not channel_id:
                    return outcome.failed("discord_background", "channel_id obrigatório para teste via bot.")
                result = asyncio.run(_send_bot_message(bot_token, channel_id, test_msg))
                if result["success"]:
                    return outcome.done("discord_background", message="Mensagem de teste enviada via bot!")
                return outcome.failed("discord_background", f"Falha no teste bot: {result['error']}")

        else:
            return outcome.failed("discord_background", f"Ação desconhecida: '{action}'. Use: config_webhook, config_bot, send_webhook, send_bot, send_dm_user, status, test")

    except Exception as e:
        return outcome.failed("discord_background", f"Erro: {str(e)}")


# ── Tool declaration ────────────────────────────────────────────────────────
TOOL = {
    "name": "discord_background",
    "description": (
        "Envia mensagens no Discord em BACKGROUND (sem abrir janela, sem roubar foco). "
        "--- MODO WEBHOOK (simples, só envio): config_webhook(webhook_url) | send_webhook(content, username?, avatar_url?) "
        "--- MODO BOT (completo, precisa token + discord.py): "
        "  • send_bot(channel_id, content) — envia em canal de servidor OU DM existente (já tem o channel_id) "
        "  • send_dm_user(user_id, content) — CRIA e envia DM para usuário pelo User ID (não precisa channel_id) "
        "  • config_bot(bot_token) — configura token do bot "
        "  • status — vê o que está configurado "
        "  • test — manda mensagem de teste "
        "TOKEN DO BOT JÁ CONFIGURADO NO SISTEMA. Use send_bot ou send_dm_user diretamente."
    ),
    "tier": "extra",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "description": "config_webhook | config_bot | send_webhook | send_bot | send_dm_user | status | test",
                "enum": ["config_webhook", "config_bot", "send_webhook", "send_bot", "send_dm_user", "status", "test"]
            },
            "webhook_url": {"type": "STRING", "description": "URL do webhook do Discord"},
            "bot_token": {"type": "STRING", "description": "Token do bot Discord"},
            "channel_id": {"type": "STRING", "description": "ID do canal (para send_bot)"},
            "user_id": {"type": "STRING", "description": "ID do usuário (para send_dm_user)"},
            "content": {"type": "STRING", "description": "Texto da mensagem"},
            "username": {"type": "STRING", "description": "Nome do bot (webhook)", "default": "Ramma"},
            "avatar_url": {"type": "STRING", "description": "URL do avatar (webhook)"}
        },
        "required": ["action"]
    },
    "handler": discord_background,
}