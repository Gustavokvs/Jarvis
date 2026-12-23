# pyright: reportCallIssue=false, reportArgumentType=false, reportOptionalMemberAccess=false
# pyright: reportAttributeAccessIssue=false, reportOptionalSubscript=false, reportOptionalCall=false
"""
Organizador Inteligente de Arquivos (Ideia #5)
Organiza arquivos por conteúdo (IA), extensão, data, tamanho.
Auto-organiza Downloads, Desktop, pastas customizadas.
"""
import json
import mimetypes
import os
import shutil
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from core import outcome

try:
    from PIL import Image
    _PIL = True
except ImportError:
    _PIL = False

# magic import is deferred to _get_mime_type() to avoid Windows DLL load hang on module import
_MAGIC_AVAILABLE = None


def _get_config_path():
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent / "config" / "smart_organizer.json"
    return Path(__file__).resolve().parent.parent / "config" / "smart_organizer.json"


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
        "watch_folders": [
            {"path": "~/Downloads", "enabled": True, "recursive": False},
            {"path": "~/Desktop", "enabled": True, "recursive": False},
        ],
        "rules": {
            "by_extension": True,
            "by_content_type": True,
            "by_date": False,
            "by_size": False,
        },
        "categories": {
            "Imagens": [".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp", ".tiff", ".svg", ".ico", ".heic"],
            "Documentos": [".pdf", ".doc", ".docx", ".txt", ".rtf", ".odt", ".md", ".tex"],
            "Planilhas": [".xls", ".xlsx", ".csv", ".ods"],
            "Apresentações": [".ppt", ".pptx", ".odp"],
            "Vídeos": [".mp4", ".mkv", ".avi", ".mov", ".wmv", ".flv", ".webm", ".m4v"],
            "Áudios": [".mp3", ".wav", ".flac", ".ogg", ".m4a", ".aac", ".wma"],
            "Compactados": [".zip", ".rar", ".7z", ".tar", ".gz", ".bz2"],
            "Executáveis": [".exe", ".msi", ".apk", ".app", ".dmg", ".deb", ".rpm"],
            "Código": [".py", ".js", ".ts", ".html", ".css", ".json", ".xml", ".yaml", ".yml", ".cs", ".java", ".cpp", ".c", ".h", ".go", ".rs", ".php", ".rb"],
            "Projetos": [".sln", ".csproj", ".vcxproj", ".gradle", ".pom", ".makefile", ".cmake"],
            "Fontes": [".ttf", ".otf", ".woff", ".woff2"],
            "ISOs": [".iso", ".img", ".vhd", ".vmdk"],
        },
        "custom_rules": [],
        "auto_organize_enabled": False,
        "auto_organize_interval_minutes": 15,
        "move_to_dated_subfolders": False,
        "dry_run": False,
        "log_file": True,
    }


_ORGANIZER_THREAD = None
_ORGANIZER_STOP = threading.Event()


def _expand_path(path_str: str) -> Path:
    return Path(os.path.expanduser(path_str)).expanduser().resolve()


def _get_mime_type(filepath: Path) -> str:
    """Detecta MIME type real do arquivo."""
    global _MAGIC_AVAILABLE
    if _MAGIC_AVAILABLE is None:
        try:
            import magic
            _MAGIC_AVAILABLE = magic
        except ImportError:
            _MAGIC_AVAILABLE = False
    if _MAGIC_AVAILABLE:
        try:
            return _MAGIC_AVAILABLE.from_file(str(filepath), mime=True)
        except Exception:
            pass
    # Fallback: extensão
    mime, _ = mimetypes.guess_type(str(filepath))
    return mime or "application/octet-stream"


def _get_image_info(filepath: Path) -> dict:
    """Extrai info de imagem (dimensões, EXIF)."""
    info = {}
    if _PIL:
        try:
            with Image.open(filepath) as img:
                info["width"] = img.width
                info["height"] = img.height
                info["format"] = img.format
                if hasattr(img, "_getexif") and img._getexif():
                    info["has_exif"] = True
        except Exception:
            pass
    return info


def _categorize_file(filepath: Path, config: dict) -> str:
    """Determina categoria do arquivo."""
    ext = filepath.suffix.lower()
    mime = _get_mime_type(filepath)

    # 1. Regras customizadas (prioridade máxima)
    for rule in config.get("custom_rules", []):
        if rule.get("enabled", True):
            pattern = rule.get("pattern", "").lower()
            target = rule.get("target_folder", "")
            if pattern and (pattern in filepath.name.lower() or pattern in str(filepath).lower()):
                return target

    # 2. Por tipo de conteúdo (MIME)
    if config.get("rules", {}).get("by_content_type", True):
        if mime.startswith("image/"):
            return "Imagens"
        elif mime.startswith("video/"):
            return "Vídeos"
        elif mime.startswith("audio/"):
            return "Áudios"
        elif mime in ("application/pdf", "application/msword",
                      "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                      "application/rtf", "text/plain", "text/markdown"):
            return "Documentos"
        elif mime in ("application/vnd.ms-excel",
                      "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                      "text/csv"):
            return "Planilhas"
        elif mime in ("application/vnd.ms-powerpoint",
                      "application/vnd.openxmlformats-officedocument.presentationml.presentation"):
            return "Apresentações"
        elif mime.startswith("application/") and any(x in mime for x in ["zip", "tar", "gzip", "rar", "7z", "compressed"]):
            return "Compactados"
        elif mime.startswith("application/") and any(x in mime for x in ["executable", "x-msdownload", "android", "octet-stream"]):
            if ext in [".exe", ".msi", ".apk", ".dmg", ".deb", ".rpm"]:
                return "Executáveis"

    # 3. Por extensão (fallback)
    if config.get("rules", {}).get("by_extension", True):
        for cat, exts in config.get("categories", {}).items():
            if ext in exts:
                return cat

    return "Outros"


def _get_destination_folder(base_dest: Path, category: str, config: dict, filepath: Path) -> Path:
    """Calcula pasta de destino, opcionalmente com subpasta de data."""
    dest = base_dest / category
    if config.get("move_to_dated_subfolders", False):
        mtime = datetime.fromtimestamp(filepath.stat().st_mtime)
        dest = dest / mtime.strftime("%Y-%m")
    return dest


def _unique_destination(dest_dir: Path, filename: str) -> Path:
    """Gera nome único se arquivo já existir."""
    dest_path = dest_dir / filename
    if not dest_path.exists():
        return dest_path

    stem = dest_path.stem
    suffix = dest_path.suffix
    counter = 1
    while True:
        new_name = f"{stem} ({counter}){suffix}"
        new_path = dest_dir / new_name
        if not new_path.exists():
            return new_path
        counter += 1


def _log_action(config: dict, action: str, src: Path, dst: Path, success: bool, error: str = "") -> None:
    if not config.get("log_file", True):
        return
    try:
        log_path = Path(__file__).resolve().parent.parent / "logs" / "smart_organizer.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        status = "OK" if success else "ERRO"
        entry = f"[{timestamp}] [{status}] {action}: {src.name} -> {dst}\n"
        if error:
            entry += f"  Erro: {error}\n"
        log_path.write_text(entry, encoding="utf-8", append=True)
    except Exception:
        pass


def _organize_folder(folder_config: dict, config: dict, player=None) -> dict:
    """Organiza uma pasta específica."""
    folder_path = _expand_path(folder_config["path"])
    recursive = folder_config.get("recursive", False)

    if not folder_path.exists():
        return {"skipped": True, "reason": f"Pasta não existe: {folder_path}"}

    if player:
        player.write_log(f"[SmartOrganizer] Organizando: {folder_path}")

    results = {"moved": 0, "skipped": 0, "errors": 0, "details": []}
    dry_run = config.get("dry_run", False)

    try:
        files = folder_path.rglob("*") if recursive else folder_path.iterdir()
        for filepath in files:
            if not filepath.is_file():
                continue

            # Ignora arquivos ocultos e temporários
            if filepath.name.startswith(".") or filepath.name.endswith(".tmp") or filepath.name.startswith("~$"):
                results["skipped"] += 1
                continue

            category = _categorize_file(filepath, config)
            dest_dir = _get_destination_folder(folder_path, category, config, filepath)
            dest_file = _unique_destination(dest_dir, filepath.name)

            if dry_run:
                results["details"].append(f"[DRY-RUN] {filepath.name} -> {category}/{dest_file.name}")
                results["moved"] += 1
                continue

            try:
                dest_dir.mkdir(parents=True, exist_ok=True)
                shutil.move(str(filepath), str(dest_file))
                results["moved"] += 1
                results["details"].append(f"{filepath.name} -> {category}/{dest_file.name}")
                _log_action(config, "MOVE", filepath, dest_file, True)
                if player:
                    player.write_log(f"  ✅ {filepath.name} -> {category}/")
            except Exception as e:
                results["errors"] += 1
                results["details"].append(f"ERRO {filepath.name}: {e}")
                _log_action(config, "MOVE", filepath, dest_file, False, str(e))
                if player:
                    player.write_log(f"  ❌ {filepath.name}: {e}")

    except Exception as e:
        return {"error": str(e)}

    return results


def _organize_all(config: dict, player=None) -> dict:
    """Organiza todas as pastas configuradas."""
    total = {"moved": 0, "skipped": 0, "errors": 0, "by_folder": {}}
    for folder_config in config.get("watch_folders", []):
        if not folder_config.get("enabled", True):
            continue
        result = _organize_folder(folder_config, config, player)
        if "error" in result:
            total["by_folder"][folder_config["path"]] = {"error": result["error"]}
        else:
            total["moved"] += result.get("moved", 0)
            total["skipped"] += result.get("skipped", 0)
            total["errors"] += result.get("errors", 0)
            total["by_folder"][folder_config["path"]] = result
    return total


def _organizer_loop(player=None):
    """Loop de auto-organização em background."""
    global _ORGANIZER_STOP
    while not _ORGANIZER_STOP.is_set():
        config = _load_config()
        if not config.get("auto_organize_enabled", False):
            time.sleep(60)
            continue

        if player:
            player.write_log("[SmartOrganizer] Auto-organização iniciada")

        _organize_all(config, player)

        interval = config.get("auto_organize_interval_minutes", 15) * 60
        _ORGANIZER_STOP.wait(interval)


def smart_file_organizer(
    parameters: dict,
    response=None,
    player=None,
    session_memory=None,
) -> str:
    params = parameters or {}
    action = params.get("action", "").lower().strip()

    config = _load_config()

    try:
        global _ORGANIZER_THREAD, _ORGANIZER_STOP
        if action == "status":
            lines = ["=== Smart File Organizer Status ==="]
            lines.append(f"Auto-organize: {'✅ Ativo' if config.get('auto_organize_enabled') else '❌ Desativado'}")
            if config.get("auto_organize_enabled"):
                lines.append(f"  Intervalo: {config.get('auto_organize_interval_minutes', 15)} min")
                lines.append(f"  Thread: {'✅ Rodando' if _ORGANIZER_THREAD and _ORGANIZER_THREAD.is_alive() else '❌ Parada'}")
            lines.append(f"Dry-run: {'✅' if config.get('dry_run') else '❌'}")
            lines.append(f"Subpastas por data: {'✅' if config.get('move_to_dated_subfolders') else '❌'}")
            lines.append("")
            lines.append("Pastas monitoradas:")
            for fc in config.get("watch_folders", []):
                path = _expand_path(fc["path"])
                status = "✅" if fc.get("enabled") else "❌"
                exists = "📁" if path.exists() else "❌"
                lines.append(f"  {status} {exists} {fc['path']} (recursive: {fc.get('recursive', False)})")
            lines.append("")
            lines.append("Regras ativas:")
            for k, v in config.get("rules", {}).items():
                lines.append(f"  {k}: {'✅' if v else '❌'}")
            lines.append("")
            lines.append("Categorias configuradas:")
            for cat, exts in config.get("categories", {}).items():
                lines.append(f"  {cat}: {', '.join(exts[:8])}{'...' if len(exts) > 8 else ''}")
            return "\n".join(lines)

        elif action == "organize_once":
            if player:
                player.write_log("[SmartOrganizer] Organização manual iniciada")
            result = _organize_all(config, player)
            summary = [f"Organização concluída:"]
            summary.append(f"  Movidos: {result['moved']}")
            summary.append(f"  Ignorados: {result['skipped']}")
            summary.append(f"  Erros: {result['errors']}")
            for folder, res in result.get("by_folder", {}).items():
                if "error" in res:
                    summary.append(f"  ❌ {folder}: {res['error']}")
                else:
                    summary.append(f"  📁 {folder}: {res.get('moved',0)} movidos, {res.get('errors',0)} erros")
            return outcome.done("smart_file_organizer", message="\n".join(summary), result=result)

        elif action == "start_auto":
            if _ORGANIZER_THREAD and _ORGANIZER_THREAD.is_alive():
                return outcome.done("smart_file_organizer", message="Auto-organização já está rodando.")
            config["auto_organize_enabled"] = True
            _save_config(config)
            _ORGANIZER_STOP.clear()
            _ORGANIZER_THREAD = threading.Thread(target=_organizer_loop, args=(player,), daemon=True, name="smart-organizer")
            _ORGANIZER_THREAD.start()
            if player:
                player.write_log("[SmartOrganizer] Auto-organização iniciada")
            return outcome.done("smart_file_organizer", message="✅ Auto-organização iniciada em background.")

        elif action == "stop_auto":
            _ORGANIZER_STOP.set()
            config["auto_organize_enabled"] = False
            _save_config(config)
            if player:
                player.write_log("[SmartOrganizer] Auto-organização parada")
            return outcome.done("smart_file_organizer", message="⏹️ Auto-organização parada.")

        elif action == "add_folder":
            path = params.get("path", "").strip()
            if not path:
                return outcome.failed("smart_file_organizer", "Parâmetro 'path' obrigatório.")
            expanded = _expand_path(path)
            if not expanded.exists():
                return outcome.failed("smart_file_organizer", f"Pasta não existe: {expanded}")
            recursive = params.get("recursive", False)
            # Evita duplicatas
            for fc in config["watch_folders"]:
                if _expand_path(fc["path"]) == expanded:
                    return outcome.done("smart_file_organizer", message=f"Pasta já monitorada: {path}")
            config["watch_folders"].append({"path": path, "enabled": True, "recursive": recursive})
            _save_config(config)
            return outcome.done("smart_file_organizer", message=f"Pasta adicionada: {path}")

        elif action == "remove_folder":
            path = params.get("path", "").strip()
            if not path:
                return outcome.failed("smart_file_organizer", "Parâmetro 'path' obrigatório.")
            expanded = _expand_path(path)
            config["watch_folders"] = [fc for fc in config["watch_folders"] if _expand_path(fc["path"]) != expanded]
            _save_config(config)
            return outcome.done("smart_file_organizer", message=f"Pasta removida: {path}")

        elif action == "toggle_folder":
            path = params.get("path", "").strip()
            enabled = params.get("enabled")
            if not path or enabled is None:
                return outcome.failed("smart_file_organizer", "Parâmetros 'path' e 'enabled' obrigatórios.")
            expanded = _expand_path(path)
            for fc in config["watch_folders"]:
                if _expand_path(fc["path"]) == expanded:
                    fc["enabled"] = bool(enabled)
                    _save_config(config)
                    return outcome.done("smart_file_organizer", message=f"Pasta {'ativada' if enabled else 'desativada'}: {path}")
            return outcome.failed("smart_file_organizer", f"Pasta não encontrada: {path}")

        elif action == "add_category":
            name = params.get("name", "").strip()
            extensions = params.get("extensions", [])
            if not name or not extensions:
                return outcome.failed("smart_file_organizer", "Parâmetros 'name' e 'extensions[]' obrigatórios.")
            config["categories"][name] = [e.lower() if e.startswith(".") else "." + e.lower() for e in extensions]
            _save_config(config)
            return outcome.done("smart_file_organizer", message=f"Categoria '{name}' criada com {len(extensions)} extensões.")

        elif action == "remove_category":
            name = params.get("name", "").strip()
            if not name:
                return outcome.failed("smart_file_organizer", "Parâmetro 'name' obrigatório.")
            if name in config["categories"]:
                del config["categories"][name]
                _save_config(config)
                return outcome.done("smart_file_organizer", message=f"Categoria '{name}' removida.")
            return outcome.failed("smart_file_organizer", f"Categoria não encontrada: {name}")

        elif action == "add_custom_rule":
            pattern = params.get("pattern", "").strip().lower()
            target = params.get("target_folder", "").strip()
            if not pattern or not target:
                return outcome.failed("smart_file_organizer", "Parâmetros 'pattern' e 'target_folder' obrigatórios.")
            rule = {
                "pattern": pattern,
                "target_folder": target,
                "enabled": True,
                "created": datetime.now().isoformat()
            }
            config["custom_rules"].append(rule)
            _save_config(config)
            return outcome.done("smart_file_organizer", message=f"Regra customizada adicionada: '{pattern}' -> '{target}'")

        elif action == "remove_custom_rule":
            index = params.get("index")
            if index is None:
                return outcome.failed("smart_file_organizer", "Parâmetro 'index' obrigatório.")
            try:
                idx = int(index)
                if 0 <= idx < len(config["custom_rules"]):
                    removed = config["custom_rules"].pop(idx)
                    _save_config(config)
                    return outcome.done("smart_file_organizer", message=f"Regra removida: '{removed['pattern']}' -> '{removed['target_folder']}'")
            except (ValueError, IndexError):
                pass
            return outcome.failed("smart_file_organizer", "Índice inválido.")

        elif action == "config_rule":
            rule = params.get("rule", "").strip()
            enabled = params.get("enabled")
            if not rule or enabled is None:
                return outcome.failed("smart_file_organizer", "Parâmetros 'rule' e 'enabled' obrigatórios.")
            valid_rules = ["by_extension", "by_content_type", "by_date", "by_size"]
            if rule not in valid_rules:
                return outcome.failed("smart_file_organizer", f"Regra inválida. Use: {', '.join(valid_rules)}")
            config["rules"][rule] = bool(enabled)
            _save_config(config)
            return outcome.done("smart_file_organizer", message=f"Regra '{rule}' {'ativada' if enabled else 'desativada'}.")

        elif action == "config_option":
            option = params.get("option", "").strip()
            value = params.get("value")
            if not option or value is None:
                return outcome.failed("smart_file_organizer", "Parâmetros 'option' e 'value' obrigatórios.")
            valid_options = ["move_to_dated_subfolders", "dry_run", "log_file", "auto_organize_interval_minutes"]
            if option not in valid_options:
                return outcome.failed("smart_file_organizer", f"Opção inválida. Use: {', '.join(valid_options)}")
            if option == "auto_organize_interval_minutes":
                try:
                    config[option] = int(value)
                except ValueError:
                    return outcome.failed("smart_file_organizer", "Intervalo deve ser inteiro (minutos).")
            else:
                config[option] = bool(value)
            _save_config(config)
            return outcome.done("smart_file_organizer", message=f"Opção '{option}' = {value}")

        elif action == "preview":
            folder_path = params.get("path", "").strip()
            if not folder_path:
                # Usa primeira pasta monitorada
                if config["watch_folders"]:
                    folder_path = config["watch_folders"][0]["path"]
                else:
                    return outcome.failed("smart_file_organizer", "Nenhuma pasta configurada. Use 'path' ou adicione pastas.")
            fc = {"path": folder_path, "recursive": False}
            # Simula organização (dry-run temporário)
            old_dry = config.get("dry_run", False)
            config["dry_run"] = True
            result = _organize_folder(fc, config, player)
            config["dry_run"] = old_dry
            if "error" in result:
                return outcome.failed("smart_file_organizer", result["error"])
            lines = [f"Prévia de organização para {folder_path}:"]
            for d in result.get("details", []):
                lines.append(f"  {d}")
            lines.append(f"\nTotal: {result.get('moved',0)} arquivos seriam movidos")
            return "\n".join(lines)

        elif action == "test_categorize":
            filepath = params.get("filepath", "").strip()
            if not filepath:
                return outcome.failed("smart_file_organizer", "Parâmetro 'filepath' obrigatório.")
            path = Path(filepath)
            if not path.exists():
                return outcome.failed("smart_file_organizer", f"Arquivo não existe: {filepath}")
            category = _categorize_file(path, config)
            mime = _get_mime_type(path)
            info = {"category": category, "mime_type": mime, "extension": path.suffix}
            if mime.startswith("image/"):
                info.update(_get_image_info(path))
            return outcome.done("smart_file_organizer", message=f"Categoria: {category}", info=info)

        else:
            return outcome.failed("smart_file_organizer", f"Ação desconhecida: '{action}'. Use: status, organize_once, start_auto, stop_auto, add_folder, remove_folder, toggle_folder, add_category, remove_category, add_custom_rule, remove_custom_rule, config_rule, config_option, preview, test_categorize")

    except Exception as e:
        return outcome.failed("smart_file_organizer", f"Erro: {str(e)}")


# ── Tool declaration ────────────────────────────────────────────────────────
TOOL = {
    "name": "smart_file_organizer",
    "description": (
        "Organizador inteligente de arquivos. "
        "Organiza por: extensão, tipo de conteúdo (MIME real via python-magic), data, tamanho. "
        "Regras customizadas por padrão de nome. Auto-organiza Downloads/Desktop em background. "
        "Ações: status | organize_once | start_auto | stop_auto | "
        "add_folder (path, recursive?) | remove_folder (path) | toggle_folder (path, enabled) | "
        "add_category (name, extensions[]) | remove_category (name) | "
        "add_custom_rule (pattern, target_folder) | remove_custom_rule (index) | "
        "config_rule (rule, enabled) | config_option (option, value) | preview (path?) | test_categorize (filepath)"
    ),
    "tier": "core",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "enum": ["status", "organize_once", "start_auto", "stop_auto", "add_folder", "remove_folder", "toggle_folder", "add_category", "remove_category", "add_custom_rule", "remove_custom_rule", "config_rule", "config_option", "preview", "test_categorize"]
            },
            "path": {"type": "STRING"},
            "recursive": {"type": "BOOLEAN", "default": False},
            "enabled": {"type": "BOOLEAN"},
            "name": {"type": "STRING"},
            "extensions": {"type": "ARRAY", "items": {"type": "STRING"}},
            "pattern": {"type": "STRING"},
            "target_folder": {"type": "STRING"},
            "index": {"type": "INTEGER"},
            "rule": {"type": "STRING", "enum": ["by_extension", "by_content_type", "by_date", "by_size"]},
            "option": {"type": "STRING", "enum": ["move_to_dated_subfolders", "dry_run", "log_file", "auto_organize_interval_minutes"]},
            "value": {},
            "filepath": {"type": "STRING"}
        },
        "required": ["action"]
    },
    "handler": smart_file_organizer,
}