# pyright: reportCallIssue=false, reportArgumentType=false, reportOptionalMemberAccess=false
# pyright: reportAttributeAccessIssue=false, reportOptionalSubscript=false, reportOptionalCall=false
"""
Spotify Control — playback, volume, playlists via Windows Media Control API
and Spotify Local HTTP API (when desktop app is running).
"""
from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Optional

import requests

from core import outcome
from core.lazyimport import installed

# ─── Windows Media Control API (SMTC) ──────────────────────────────────────
# Works for any app that registers with Windows System Media Transport Controls
# (Spotify, YouTube Music, VLC, browsers with media session, etc.)
_WINRT_AVAILABLE = sys.platform == "win32" and installed("winsdk")

# ─── Spotify Local API ──────────────────────────────────────────────────────
# Spotify Desktop exposes a local HTTP API on localhost:4370 (or 4380)
# No auth needed for basic playback control when app is running.
_SPOTIFY_LOCAL_PORTS = (4370, 4380)
_SPOTIFY_LOCAL_BASE = "http://127.0.0.1:{port}/remote"


def _try_spotify_local(endpoint: str, method: str = "GET", **kwargs) -> Optional[dict]:
    """Try Spotify local API on known ports. Returns parsed JSON or None."""
    for port in _SPOTIFY_LOCAL_PORTS:
        url = _SPOTIFY_LOCAL_BASE.format(port=port) + endpoint
        try:
            resp = requests.request(method, url, timeout=2, **kwargs)
            if resp.status_code == 200:
                return resp.json()
            if resp.status_code == 404:
                continue  # Try next port
        except Exception:
            continue
    return None


async def _run_async(func, *args, **kwargs):
    """Run sync function in thread pool."""
    loop = asyncio.get_event_loop()
    return await loop.run_in_executor(None, lambda: func(*args, **kwargs))


# ─── Tool: Spotify Playback Control ────────────────────────────────────────
def spotify_control(
    parameters: dict,
    response=None,
    player=None,
    session_memory=None,
) -> str:
    """
    Control Spotify playback: play, pause, next, previous, volume, info.
    """
    params = parameters or {}
    action = params.get("acao", "").strip().lower()

    if not action:
        return outcome.failed(
            "spotify_control",
            "Ação não especificada. Use: play, pause, next, previous, volume, info, add_to_playlist",
        )

    # ─── Volume via pycaw (already works for any app) ───
    if action == "volume":
        volume = params.get("volume", 50)
        try:
            from actions.adjust_app_volume import mudar_volume
            return mudar_volume({"alvo": "spotify", "volume": volume}, response, player, session_memory)
        except Exception as e:
            return outcome.failed("spotify_control", f"Erro ao ajustar volume: {e}")

    # ─── Try Windows Media Control API first (works for any media app) ───
    if _WINRT_AVAILABLE and action in ("play", "pause", "next", "previous", "info"):
        try:
            return _smtc_control(action, params)
        except Exception as e:
            print(f"[Spotify] SMTC failed, falling back to local API: {e}")

    # ─── Fallback: Spotify Local HTTP API ───
    return _spotify_local_control(action, params)


def _smtc_control(action: str, params: dict) -> str:
    """Control media via Windows System Media Transport Controls (SMTC)."""
    import winsdk.windows.media.control as mc
    import winsdk.windows.foundation as wf

    async def _do():
        # Get the system media transport controls manager
        manager = mc.GlobalSystemMediaTransportControlsSessionManager.get_default()
        sessions = await manager.get_sessions()

        # Find Spotify session
        spotify_session = None
        for session in sessions:
            try:
                props = await session.try_get_media_properties_async()
                source = session.source_app_user_model_id.lower()
                if "spotify" in source or (props and "spotify" in (props.title or "").lower()):
                    spotify_session = session
                    break
            except Exception:
                continue

        if not spotify_session:
            return outcome.failed(
                "spotify_control",
                "Spotify não encontrado no Windows Media Control. Abra o Spotify e toque algo primeiro.",
            )

        if action == "play":
            await spotify_session.try_play_async()
            return outcome.done("spotify_control", "Spotify: reproduzindo ▶️")

        if action == "pause":
            await spotify_session.try_pause_async()
            return outcome.done("spotify_control", "Spotify: pausado ⏸️")

        if action == "next":
            await spotify_session.try_skip_next_async()
            return outcome.done("spotify_control", "Spotify: próxima faixa ⏭️")

        if action == "previous":
            await spotify_session.try_skip_previous_async()
            return outcome.done("spotify_control", "Spotify: faixa anterior ⏮️")

        if action == "info":
            props = await spotify_session.try_get_media_properties_async()
            playback = spotify_session.get_playback_info()
            status = "▶️ Tocando" if playback.playback_status == mc.GlobalSystemMediaTransportControlsSessionPlaybackStatus.PLAYING else "⏸️ Pausado"
            title = props.title or "Desconhecido"
            artist = props.artist or "Desconhecido"
            album = props.album_title or "Desconhecido"
            return outcome.done(
                "spotify_control",
                f"Spotify: {status}\n🎵 {title}\n👤 {artist}\n💿 {album}",
            )

        return outcome.failed("spotify_control", f"Ação SMTC desconhecida: {action}")

    try:
        return asyncio.run(_do())
    except RuntimeError:
        # Already in event loop
        loop = asyncio.get_event_loop()
        return loop.run_until_complete(_do())


def _spotify_local_control(action: str, params: dict) -> str:
    """Control Spotify via its local HTTP API."""
    if action == "play":
        # Try to play/resume
        result = _try_spotify_local("/play", "PUT", params={"context": "spotify:playlist:37i9dQZF1DXcBWIGoYBM5M"})  # dummy context
        if result is not None:
            return outcome.done("spotify_control", "Spotify: reproduzindo ▶️ (via API local)")

        # Fallback: simulate space key
        try:
            import pyautogui
            pyautogui.press("playpause")
            return outcome.done("spotify_control", "Spotify: play/pause via tecla de mídia")
        except Exception:
            return outcome.failed("spotify_control", "Não foi possível controlar Spotify. Abra o app primeiro.")

    if action == "pause":
        result = _try_spotify_local("/pause", "PUT")
        if result is not None:
            return outcome.done("spotify_control", "Spotify: pausado ⏸️ (via API local)")
        try:
            import pyautogui
            pyautogui.press("playpause")
            return outcome.done("spotify_control", "Spotify: play/pause via tecla de mídia")
        except Exception:
            return outcome.failed("spotify_control", "Não foi possível pausar Spotify.")

    if action == "next":
        result = _try_spotify_local("/skip", "POST", params={"direction": "next"})
        if result is not None:
            return outcome.done("spotify_control", "Spotify: próxima faixa ⏭️")
        try:
            import pyautogui
            pyautogui.press("nexttrack")
            return outcome.done("spotify_control", "Spotify: próxima via tecla de mídia")
        except Exception:
            return outcome.failed("spotify_control", "Não foi possível avançar faixa.")

    if action == "previous":
        result = _try_spotify_local("/skip", "POST", params={"direction": "prev"})
        if result is not None:
            return outcome.done("spotify_control", "Spotify: faixa anterior ⏮️")
        try:
            import pyautogui
            pyautogui.press("prevtrack")
            return outcome.done("spotify_control", "Spotify: anterior via tecla de mídia")
        except Exception:
            return outcome.failed("spotify_control", "Não foi possível voltar faixa.")

    if action == "info":
        result = _try_spotify_local("/status")
        if result and "track" in result:
            t = result["track"]
            status = "▶️ Tocando" if not result.get("paused", True) else "⏸️ Pausado"
            return outcome.done(
                "spotify_control",
                f"Spotify: {status}\n🎵 {t.get('track_resource', {}).get('name', 'Desconhecido')}\n"
                f"👤 {t.get('artist_resource', {}).get('name', 'Desconhecido')}\n"
                f"💿 {t.get('album_resource', {}).get('name', 'Desconhecido')}",
            )
        return outcome.failed("spotify_control", "Não foi possível obter info do Spotify. Está tocando algo?")

    if action == "add_to_playlist":
        playlist_id = params.get("playlist_id") or params.get("playlist", "").strip()
        if not playlist_id:
            return outcome.failed("spotify_control", "ID da playlist não fornecido. Use playlist_id ou playlist.")

        # Get current track
        status = _try_spotify_local("/status")
        if not status or "track" not in status:
            return outcome.failed("spotify_control", "Nenhuma faixa tocando no momento.")

        track_uri = status["track"].get("track_resource", {}).get("uri")
        if not track_uri:
            return outcome.failed("spotify_control", "Não foi possível obter URI da faixa atual.")

        # Add to playlist via local API (requires OAuth, usually not available locally)
        # Fallback: open playlist in browser
        try:
            import webbrowser
            webbrowser.open(f"spotify:playlist:{playlist_id}")
            return outcome.done(
                "spotify_control",
                f"Abri a playlist no Spotify. Adicione '{status['track']['track_resource']['name']}' manualmente (Ctrl+Arrastar).",
            )
        except Exception as e:
            return outcome.failed("spotify_control", f"Erro ao abrir playlist: {e}")

    return outcome.failed("spotify_control", f"Ação desconhecida: {action}")


# ─── Tool: Spotify Search & Play ───────────────────────────────────────────
def spotify_search_play(
    parameters: dict,
    response=None,
    player=None,
    session_memory=None,
) -> str:
    """
    Search for a track/artist/album on Spotify and play it.
    Uses Spotify Web API (requires token) or falls back to opening Spotify URI.
    """
    params = parameters or {}
    query = params.get("query", "").strip()
    tipo = params.get("tipo", "track").strip().lower()  # track, artist, album, playlist

    if not query:
        return outcome.failed("spotify_search_play", "Termo de busca não fornecido.")

    # Try to open spotify: URI directly (works if Spotify is installed)
    try:
        import webbrowser
        # Search URI format: spotify:search:<encoded_query>
        from urllib.parse import quote
        search_uri = f"spotify:search:{quote(query)}"
        webbrowser.open(search_uri)
        return outcome.done(
            "spotify_search_play",
            f"Abri busca no Spotify por '{query}'. Selecione o resultado para tocar.",
        )
    except Exception as e:
        return outcome.failed("spotify_search_play", f"Erro ao abrir Spotify: {e}")


# ─── Tool: Spotify Playlist Management ─────────────────────────────────────
def spotify_playlist(
    parameters: dict,
    response=None,
    player=None,
    session_memory=None,
) -> str:
    """
    Manage playlists: create, list user playlists, get playlist tracks.
    Opens in browser since local API doesn't support full playlist management.
    """
    params = parameters or {}
    action = params.get("acao", "").strip().lower()

    if action == "listar" or action == "list":
        try:
            import webbrowser
            webbrowser.open("spotify:playlist:library")
            return outcome.done("spotify_playlist", "Abri suas playlists no Spotify.")
        except Exception as e:
            return outcome.failed("spotify_playlist", f"Erro: {e}")

    if action == "criar" or action == "create":
        nome = params.get("nome", "").strip()
        if not nome:
            return outcome.failed("spotify_playlist", "Nome da playlist não fornecido.")
        try:
            import webbrowser
            from urllib.parse import quote
            webbrowser.open(f"spotify:create-playlist:{quote(nome)}")
            return outcome.done("spotify_playlist", f"Abri criação de playlist '{nome}' no Spotify.")
        except Exception as e:
            return outcome.failed("spotify_playlist", f"Erro: {e}")

    return outcome.failed("spotify_playlist", "Ação desconhecida. Use: listar, criar")


# ─── Tool Declarations ─────────────────────────────────────────────────────
TOOL_SPOTIFY_CONTROL = {
    "name": "spotify_control",
    "description": (
        "Controla reprodução do Spotify: play, pause, next, previous, volume, info, add_to_playlist. "
        "Funciona via Windows Media Control API (preferencial) ou API local do Spotify Desktop. "
        "Para volume, use alvo='spotify' e volume 0-100. "
        "Para add_to_playlist, forneça playlist_id."
    ),
    "tier": "core",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "acao": {
                "type": "STRING",
                "description": "Ação: play, pause, next, previous, volume, info, add_to_playlist",
            },
            "volume": {"type": "INTEGER", "description": "0-100 (apenas para acao=volume)"},
            "playlist_id": {"type": "STRING", "description": "ID da playlist (para add_to_playlist)"},
            "playlist": {"type": "STRING", "description": "Nome/ID da playlist (alias)"},
        },
        "required": ["acao"],
    },
    "handler": spotify_control,
}

TOOL_SPOTIFY_SEARCH_PLAY = {
    "name": "spotify_search_play",
    "description": "Busca e toca música/artista/álbum no Spotify. Abre a busca no app Spotify.",
    "tier": "core",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "query": {"type": "STRING", "description": "Termo de busca (música, artista, álbum)"},
            "tipo": {"type": "STRING", "description": "Tipo: track, artist, album, playlist (padrão: track)"},
        },
        "required": ["query"],
    },
    "handler": spotify_search_play,
}

TOOL_SPOTIFY_PLAYLIST = {
    "name": "spotify_playlist",
    "description": "Gerencia playlists do Spotify: listar, criar. Abre no app Spotify.",
    "tier": "core",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "acao": {"type": "STRING", "description": "Ação: listar, criar"},
            "nome": {"type": "STRING", "description": "Nome da nova playlist (para criar)"},
        },
        "required": ["acao"],
    },
    "handler": spotify_playlist,
}


# Export all tools
TOOLS = [TOOL_SPOTIFY_CONTROL, TOOL_SPOTIFY_SEARCH_PLAY, TOOL_SPOTIFY_PLAYLIST]