# pyright: reportCallIssue=false, reportArgumentType=false, reportOptionalMemberAccess=false
# pyright: reportAttributeAccessIssue=false, reportOptionalSubscript=false, reportOptionalCall=false
"""
Automação de Mídia (Ideia #7)
Download YouTube (yt-dlp), transcrição (whisper), conversão (ffmpeg),
extração de áudio, thumbnails, metadata.
"""
import json
import subprocess
import threading
import time
from pathlib import Path
from core import outcome

try:
    import yt_dlp
    _YT_DLP = True
except ImportError:
    _YT_DLP = False

try:
    import whisper
    _WHISPER = True
except ImportError:
    _WHISPER = False


def _get_config_path():
    import sys
    from pathlib import Path
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent / "config" / "media_automation.json"
    return Path(__file__).resolve().parent.parent / "config" / "media_automation.json"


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
        "download_folder": "~/Downloads/Media",
        "ffmpeg_path": "ffmpeg",
        "yt_dlp_options": {
            "format": "bestvideo+bestaudio/best",
            "merge_output_format": "mp4",
            "write_thumbnail": True,
            "write_info_json": True,
            "write_subtitles": True,
            "write_auto_subtitles": True,
            "subtitles_langs": ["pt", "en", "es"],
        },
        "whisper_model": "base",
        "whisper_language": "pt",
        "default_audio_format": "mp3",
        "default_video_format": "mp4",
    }


def _expand_path(path_str: str) -> Path:
    import os
    return Path(os.path.expanduser(path_str)).expanduser().resolve()


def _check_ffmpeg() -> bool:
    """Verifica se ffmpeg está disponível."""
    try:
        subprocess.run(["ffmpeg", "-version"], capture_output=True, timeout=5,
                       creationflags=subprocess.CREATE_NO_WINDOW if hasattr(subprocess, 'CREATE_NO_WINDOW') else 0)
        return True
    except Exception:
        return False


def _run_ffmpeg(args: list, timeout: int = 300) -> dict:
    """Executa ffmpeg e retorna resultado."""
    cmd = ["ffmpeg", "-y"] + args
    try:
        result = subprocess.run(cmd, capture_output=True, timeout=timeout,
                                creationflags=subprocess.CREATE_NO_WINDOW if hasattr(subprocess, 'CREATE_NO_WINDOW') else 0)
        return {"success": result.returncode == 0, "stdout": result.stdout.decode(errors="ignore"),
                "stderr": result.stderr.decode(errors="ignore"), "code": result.returncode}
    except subprocess.TimeoutExpired:
        return {"success": False, "error": "Timeout"}
    except Exception as e:
        return {"success": False, "error": str(e)}


def _download_youtube(url: str, config: dict, player=None, audio_only: bool = False) -> dict:
    """Baixa vídeo/áudio do YouTube usando yt-dlp."""
    if not _YT_DLP:
        return {"success": False, "error": "yt-dlp não instalado (pip install yt-dlp)"}

    download_dir = _expand_path(config.get("download_folder", "~/Downloads/Media"))
    download_dir.mkdir(parents=True, exist_ok=True)

    ydl_opts = config.get("yt_dlp_options", {}).copy()
    ydl_opts["outtmpl"] = str(download_dir / "%(title)s [%(id)s].%(ext)s")

    if audio_only:
        ydl_opts["format"] = "bestaudio/best"
        ydl_opts["postprocessors"] = [{
            "key": "FFmpegExtractAudio",
            "preferredcodec": config.get("default_audio_format", "mp3"),
            "preferredquality": "192",
        }]
    else:
        ydl_opts["format"] = ydl_opts.get("format", "bestvideo+bestaudio/best")

    if player:
        player.write_log(f"[MediaAuto] Baixando: {url}")

    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=True)
            filename = ydl.prepare_filename(info)
            # Se extraiu áudio, o arquivo final tem extensão diferente
            if audio_only:
                filename = str(Path(filename).with_suffix(f".{config.get('default_audio_format', 'mp3')}"))

            return {
                "success": True,
                "filepath": filename,
                "title": info.get("title", "Desconhecido"),
                "duration": info.get("duration", 0),
                "uploader": info.get("uploader", "Desconhecido"),
                "url": url,
            }
    except Exception as e:
        return {"success": False, "error": str(e)}


def _transcribe_audio(filepath: Path, config: dict, player=None) -> dict:
    """Transcreve áudio usando Whisper."""
    if not _WHISPER:
        return {"success": False, "error": "whisper não instalado (pip install openai-whisper)"}

    model_name = config.get("whisper_model", "base")
    language = config.get("whisper_language", "pt")

    if player:
        player.write_log(f"[MediaAuto] Carregando modelo Whisper '{model_name}'...")

    try:
        model = whisper.load_model(model_name)
        if player:
            player.write_log(f"[MediaAuto] Transcrevendo: {filepath.name}")

        result = model.transcribe(str(filepath), language=language, fp16=False)

        # Salva transcrição
        transcript_path = filepath.with_suffix(".txt")
        transcript_path.write_text(result["text"], encoding="utf-8")

        # Salva SRT
        srt_path = filepath.with_suffix(".srt")
        _write_srt(result["segments"], srt_path)

        return {
            "success": True,
            "text": result["text"],
            "language": result.get("language", language),
            "segments": result["segments"],
            "transcript_file": str(transcript_path),
            "srt_file": str(srt_path),
        }
    except Exception as e:
        return {"success": False, "error": str(e)}


def _write_srt(segments: list, output_path: Path) -> None:
    """Escreve arquivo SRT a partir dos segmentos do Whisper."""
    lines = []
    for i, seg in enumerate(segments, 1):
        start = _format_time(seg["start"])
        end = _format_time(seg["end"])
        text = seg["text"].strip()
        lines.append(str(i))
        lines.append(f"{start} --> {end}")
        lines.append(text)
        lines.append("")
    output_path.write_text("\n".join(lines), encoding="utf-8")


def _format_time(seconds: float) -> str:
    """Formata segundos para SRT (HH:MM:SS,mmm)."""
    hours = int(seconds // 3600)
    minutes = int((seconds % 3600) // 60)
    secs = int(seconds % 60)
    millis = int((seconds - int(seconds)) * 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{millis:03d}"


def _convert_media(input_path: Path, output_format: str, config: dict, extra_args: list = None) -> dict:
    """Converte mídia para outro formato usando ffmpeg."""
    if not _check_ffmpeg():
        return {"success": False, "error": "ffmpeg não encontrado no PATH"}

    output_path = input_path.with_suffix(f".{output_format}")
    args = ["-i", str(input_path)]

    if extra_args:
        args.extend(extra_args)

    args.append(str(output_path))

    result = _run_ffmpeg(args)
    if result["success"]:
        return {"success": True, "output": str(output_path)}
    return {"success": False, "error": result.get("stderr", "Erro desconhecido")}


def _extract_audio(input_path: Path, config: dict, audio_format: str = None) -> dict:
    """Extrai áudio de vídeo."""
    fmt = audio_format or config.get("default_audio_format", "mp3")
    args = ["-i", str(input_path), "-vn", "-acodec", "libmp3lame" if fmt == "mp3" else "copy"]
    return _convert_media(input_path, fmt, config, args)


def _get_video_info(filepath: Path) -> dict:
    """Obtém info do vídeo via ffprobe."""
    try:
        cmd = ["ffprobe", "-v", "quiet", "-print_format", "json", "-show_format", "-show_streams", str(filepath)]
        result = subprocess.run(cmd, capture_output=True, timeout=10,
                                creationflags=subprocess.CREATE_NO_WINDOW if hasattr(subprocess, 'CREATE_NO_WINDOW') else 0)
        if result.returncode == 0:
            import json
            return json.loads(result.stdout.decode())
    except Exception:
        pass
    return {}


def media_automation(
    parameters: dict,
    response=None,
    player=None,
    session_memory=None,
) -> str:
    params = parameters or {}
    action = params.get("action", "").lower().strip()

    config = _load_config()

    try:
        if action == "status":
            lines = ["=== Media Automation Status ==="]
            lines.append(f"yt-dlp: {'✅' if _YT_DLP else '❌ (pip install yt-dlp)'}")
            lines.append(f"Whisper: {'✅' if _WHISPER else '❌ (pip install openai-whisper)'}")
            lines.append(f"ffmpeg: {'✅' if _check_ffmpeg() else '❌ (instale ffmpeg)'}")
            lines.append("")
            lines.append(f"Pasta download: {config.get('download_folder')}")
            lines.append(f"Modelo Whisper: {config.get('whisper_model')}")
            lines.append(f"Idioma Whisper: {config.get('whisper_language')}")
            lines.append(f"Formato áudio padrão: {config.get('default_audio_format')}")
            lines.append(f"Formato vídeo padrão: {config.get('default_video_format')}")
            return "\n".join(lines)

        elif action == "download_video":
            url = params.get("url", "").strip()
            if not url:
                return outcome.failed("media_automation", "Parâmetro 'url' obrigatório.")
            result = _download_youtube(url, config, player, audio_only=False)
            if result["success"]:
                return outcome.done("media_automation",
                    message=f"✅ Vídeo baixado: {result['title']}\nArquivo: {result['filepath']}",
                    result=result)
            return outcome.failed("media_automation", f"Falha no download: {result['error']}")

        elif action == "download_audio":
            url = params.get("url", "").strip()
            if not url:
                return outcome.failed("media_automation", "Parâmetro 'url' obrigatório.")
            result = _download_youtube(url, config, player, audio_only=True)
            if result["success"]:
                return outcome.done("media_automation",
                    message=f"✅ Áudio baixado: {result['title']}\nArquivo: {result['filepath']}",
                    result=result)
            return outcome.failed("media_automation", f"Falha no download: {result['error']}")

        elif action == "transcribe":
            filepath = params.get("filepath", "").strip()
            if not filepath:
                return outcome.failed("media_automation", "Parâmetro 'filepath' obrigatório.")
            path = Path(filepath)
            if not path.exists():
                return outcome.failed("media_automation", f"Arquivo não encontrado: {filepath}")

            # Permite sobrescrever config
            if "whisper_model" in params:
                config["whisper_model"] = params["whisper_model"]
            if "whisper_language" in params:
                config["whisper_language"] = params["whisper_language"]

            result = _transcribe_audio(path, config, player)
            if result["success"]:
                preview = result["text"][:500] + ("..." if len(result["text"]) > 500 else "")
                return outcome.done("media_automation",
                    message=f"✅ Transcrição concluída ({len(result['text'])} chars)\nArquivo: {result['transcript_file']}\nSRT: {result['srt_file']}\n\nPrévia:\n{preview}",
                    result=result)
            return outcome.failed("media_automation", f"Falha na transcrição: {result['error']}")

        elif action == "convert":
            filepath = params.get("filepath", "").strip()
            output_format = params.get("format", "").strip().lower()
            if not filepath or not output_format:
                return outcome.failed("media_automation", "Parâmetros 'filepath' e 'format' obrigatórios.")
            path = Path(filepath)
            if not path.exists():
                return outcome.failed("media_automation", f"Arquivo não encontrado: {filepath}")

            extra = params.get("extra_args", [])
            result = _convert_media(path, output_format, config, extra)
            if result["success"]:
                return outcome.done("media_automation", message=f"✅ Convertido para {output_format}: {result['output']}", result=result)
            return outcome.failed("media_automation", f"Falha na conversão: {result['error']}")

        elif action == "extract_audio":
            filepath = params.get("filepath", "").strip()
            audio_format = params.get("format", config.get("default_audio_format", "mp3")).lower()
            if not filepath:
                return outcome.failed("media_automation", "Parâmetro 'filepath' obrigatório.")
            path = Path(filepath)
            if not path.exists():
                return outcome.failed("media_automation", f"Arquivo não encontrado: {filepath}")

            result = _extract_audio(path, config, audio_format)
            if result["success"]:
                return outcome.done("media_automation", message=f"✅ Áudio extraído ({audio_format}): {result['output']}", result=result)
            return outcome.failed("media_automation", f"Falha na extração: {result['error']}")

        elif action == "info":
            filepath = params.get("filepath", "").strip()
            if not filepath:
                return outcome.failed("media_automation", "Parâmetro 'filepath' obrigatório.")
            path = Path(filepath)
            if not path.exists():
                return outcome.failed("media_automation", f"Arquivo não encontrado: {filepath}")

            info = _get_video_info(path)
            if not info:
                return outcome.failed("media_automation", "Não foi possível obter info (ffprobe falhou).")

            lines = [f"Info: {path.name}"]
            fmt = info.get("format", {})
            lines.append(f"  Formato: {fmt.get('format_name', 'N/A')}")
            lines.append(f"  Duração: {float(fmt.get('duration', 0)):.1f}s")
            lines.append(f"  Tamanho: {int(fmt.get('size', 0)) / 1024 / 1024:.1f} MB")
            lines.append(f"  Bitrate: {int(fmt.get('bit_rate', 0)) / 1000:.0f} kbps")
            lines.append("")
            lines.append("Streams:")
            for s in info.get("streams", []):
                codec = s.get("codec_name", "?")
                ctype = s.get("codec_type", "?")
                if ctype == "video":
                    lines.append(f"  🎬 Video: {codec} {s.get('width','?')}x{s.get('height','?')} @ {s.get('r_frame_rate','?')}fps")
                elif ctype == "audio":
                    lines.append(f"  🔊 Audio: {codec} {s.get('sample_rate','?')}Hz {s.get('channels','?')}ch")
                elif ctype == "subtitle":
                    lines.append(f"  📝 Legenda: {codec} ({s.get('tags',{}).get('language','?')})")
            return "\n".join(lines)

        elif action == "download_playlist":
            url = params.get("url", "").strip()
            audio_only = params.get("audio_only", False)
            if not url:
                return outcome.failed("media_automation", "Parâmetro 'url' obrigatório.")

            if not _YT_DLP:
                return outcome.failed("media_automation", "yt-dlp não instalado (pip install yt-dlp)")

            download_dir = _expand_path(config.get("download_folder", "~/Downloads/Media"))
            download_dir.mkdir(parents=True, exist_ok=True)

            ydl_opts = config.get("yt_dlp_options", {}).copy()
            ydl_opts["outtmpl"] = str(download_dir / "%(playlist_title)s/%(playlist_index)s - %(title)s [%(id)s].%(ext)s")

            if audio_only:
                ydl_opts["format"] = "bestaudio/best"
                ydl_opts["postprocessors"] = [{
                    "key": "FFmpegExtractAudio",
                    "preferredcodec": config.get("default_audio_format", "mp3"),
                    "preferredquality": "192",
                }]

            if player:
                player.write_log(f"[MediaAuto] Baixando playlist: {url}")

            def _dl():
                try:
                    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                        ydl.download([url])
                    if player:
                        player.write_log("[MediaAuto] Playlist baixada com sucesso")
                except Exception as e:
                    if player:
                        player.write_log(f"[MediaAuto] Erro na playlist: {e}")

            threading.Thread(target=_dl, daemon=True, name="media-playlist").start()
            return outcome.started("media_automation", message="Baixando playlist em background...")

        elif action == "config":
            key = params.get("key", "").strip()
            value = params.get("value")
            if not key or value is None:
                return outcome.failed("media_automation", "Parâmetros 'key' e 'value' obrigatórios.")

            valid_keys = ["download_folder", "ffmpeg_path", "whisper_model", "whisper_language",
                          "default_audio_format", "default_video_format"]
            if key not in valid_keys:
                return outcome.failed("media_automation", f"Chave inválida. Use: {', '.join(valid_keys)}")

            config[key] = value
            _save_config(config)
            return outcome.done("media_automation", message=f"Config '{key}' = '{value}'")

        elif action == "batch_transcribe":
            folder = params.get("folder", "").strip()
            pattern = params.get("pattern", "*.mp3")
            if not folder:
                return outcome.failed("media_automation", "Parâmetro 'folder' obrigatório.")
            path = _expand_path(folder)
            if not path.exists():
                return outcome.failed("media_automation", f"Pasta não encontrada: {folder}")

            files = list(path.glob(pattern))
            if not files:
                return outcome.failed("media_automation", f"Nenhum arquivo encontrado: {pattern}")

            def _batch():
                for f in files:
                    if player:
                        player.write_log(f"[MediaAuto] Transcrevendo {f.name}...")
                    _transcribe_audio(f, config, player)

            threading.Thread(target=_batch, daemon=True, name="media-batch-transcribe").start()
            return outcome.started("media_automation", message=f"Iniciando transcrição em lote de {len(files)} arquivo(s)...")

        else:
            return outcome.failed("media_automation", f"Ação desconhecida: '{action}'. Use: status, download_video, download_audio, transcribe, convert, extract_audio, info, download_playlist, config, batch_transcribe")

    except Exception as e:
        return outcome.failed("media_automation", f"Erro: {str(e)}")


# ── Tool declaration ────────────────────────────────────────────────────────
TOOL = {
    "name": "media_automation",
    "description": (
        "Automação de mídia: download YouTube (yt-dlp), transcrição (Whisper), "
        "conversão/extração (ffmpeg), info de arquivos, playlists. "
        "Ações: status | download_video (url) | download_audio (url) | "
        "transcribe (filepath, whisper_model?, whisper_language?) | "
        "convert (filepath, format, extra_args?) | extract_audio (filepath, format?) | "
        "info (filepath) | download_playlist (url, audio_only?) | config (key, value) | batch_transcribe (folder, pattern)"
    ),
    "tier": "extra",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "enum": ["status", "download_video", "download_audio", "transcribe", "convert", "extract_audio", "info", "download_playlist", "config", "batch_transcribe"]
            },
            "url": {"type": "STRING"},
            "filepath": {"type": "STRING"},
            "format": {"type": "STRING"},
            "extra_args": {"type": "ARRAY", "items": {"type": "STRING"}},
            "audio_only": {"type": "BOOLEAN", "default": False},
            "whisper_model": {"type": "STRING", "enum": ["tiny", "base", "small", "medium", "large"]},
            "whisper_language": {"type": "STRING"},
            "key": {"type": "STRING"},
            "value": {},
            "folder": {"type": "STRING"},
            "pattern": {"type": "STRING", "default": "*.mp3"}
        },
        "required": ["action"]
    },
    "handler": media_automation,
}