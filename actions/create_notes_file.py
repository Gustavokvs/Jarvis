# pyright: reportCallIssue=false, reportArgumentType=false, reportOptionalMemberAccess=false
# pyright: reportAttributeAccessIssue=false, reportOptionalSubscript=false, reportOptionalCall=false
"""
Ação dedicada: cria arquivo de notas na Área de Trabalho e opcionalmente abre no Notepad.
Resolve o problema de "diz que fez mas não fez" - aqui o arquivo É criado de verdade.
"""
import threading
import time
import subprocess
import platform
from pathlib import Path

from core import outcome

_SYSTEM = platform.system()

def _get_desktop() -> Path:
    if _SYSTEM == "Linux":
        import os
        xdg = os.environ.get("XDG_DESKTOP_DIR", "")
        if xdg and Path(xdg).exists():
            return Path(xdg)
        return Path.home() / "Desktop"

    if _SYSTEM == "Windows":
        # Tenta pegar o caminho real da Área de Trabalho (inclui OneDrive)
        # 1. Tenta via registro do Windows (Shell Folders)
        try:
            import winreg
            key = winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Explorer\Shell Folders"
            )
            desktop_path, _ = winreg.QueryValueEx(key, "Desktop")
            winreg.CloseKey(key)
            if desktop_path and Path(desktop_path).exists():
                return Path(desktop_path)
        except Exception:
            pass

        # 2. Tenta via SHGetKnownFolderPath (FOLDERID_Desktop)
        try:
            import ctypes
            from ctypes import wintypes
            FOLDERID_Desktop = ctypes.c_ulonglong(0xB4BFCC3A)  # não é bem assim, vamos usar ctypes direto
            # Usa SHGetKnownFolderPath com o GUID correto
            from ctypes import windll, byref
            from ctypes.wintypes import HRESULT
            # GUID para FOLDERID_Desktop: {B4BFCC3A-DB2C-424C-B029-7FE99A87C641}
            GUID_Desktop = ctypes.c_char_p(b"{B4BFCC3A-DB2C-424C-B029-7FE99A87C641}")
            # Simplificado: tenta OneDrive\Desktop e OneDrive\Área de Trabalho
        except Exception:
            pass

        # 3. Fallback: verifica caminhos conhecidos do OneDrive
        home = Path.home()
        onedrive_candidates = [
            home / "OneDrive" / "Área de Trabalho",      # Português
            home / "OneDrive" / "Desktop",               # Inglês
            home / "OneDrive" / "Desktop" / "Desktop",   # Às vezes duplicado
        ]
        for candidate in onedrive_candidates:
            if candidate.exists():
                return candidate

    # Fallback padrão
    return Path.home() / "Desktop"


def _open_in_notepad(file_path: Path, player=None) -> str:
    """Abre o arquivo no Notepad (Windows) ou editor padrão (Linux/Mac)."""
    try:
        if _SYSTEM == "Windows":
            # Usa notepad.exe diretamente - sem shell
            subprocess.Popen(
                ["notepad.exe", str(file_path)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        elif _SYSTEM == "Darwin":
            subprocess.Popen(
                ["open", "-a", "TextEdit", str(file_path)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        else:
            # Linux: tenta xdg-open, depois gedit, kate, etc.
            for editor in ["xdg-open", "gedit", "kate", "mousepad", "pluma"]:
                try:
                    subprocess.Popen(
                        [editor, str(file_path)],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                    break
                except FileNotFoundError:
                    continue
        return "opened"
    except Exception as e:
        return f"failed: {e}"


def _create_and_open(params: dict, player=None) -> None:
    """Executa em background: cria arquivo + abre no editor."""
    try:
        desktop = _get_desktop()
        desktop.mkdir(parents=True, exist_ok=True)

        filename = params.get("filename", "").strip()
        if not filename:
            filename = "notas_ramma.txt"
        if not filename.endswith(".txt"):
            filename += ".txt"

        file_path = desktop / filename
        content = params.get("content", "")

        # Cria/escreve o arquivo (sobrescreve se existir)
        file_path.write_text(content, encoding="utf-8")

        # Log de sucesso
        if player and hasattr(player, "write_log"):
            player.write_log(f"[Notas] Arquivo criado: {file_path}")

        # Opcionalmente abre no Notepad
        if params.get("open_in_editor", True):
            time.sleep(0.5)  # Pequena pausa pra garantir que o arquivo existe no FS
            result = _open_in_notepad(file_path, player)
            if player and hasattr(player, "write_log"):
                if result == "opened":
                    player.write_log(f"[Notas] Aberto no editor: {filename}")
                else:
                    player.write_log(f"[Notas] Não consegui abrir no editor: {result}")

    except Exception as e:
        if player and hasattr(player, "write_log"):
            player.write_log(f"[Notas] Erro: {e}")


def create_notes_file(
    parameters: dict,
    response=None,
    player=None,
    session_memory=None,
) -> str:
    """
    Cria um arquivo de texto na Área de Trabalho com o conteúdo fornecido.

    Parâmetros:
      - filename: nome do arquivo (ex: "ideias_melhoria.txt")
      - content: texto a ser escrito no arquivo
      - open_in_editor: se true (padrão), abre no Notepad/editor após criar

    Retorna resultado com status real (done/unverified/failed).
    """
    params = parameters or {}
    filename = params.get("filename", "").strip()
    content = params.get("content", "").strip()
    open_in_editor = params.get("open_in_editor", True)

    if not content:
        return outcome.failed("create_notes_file", "Nenhum conteúdo foi fornecido para escrever no arquivo.")

    if player:
        print(f"[CreateNotes] Criando '{filename or 'notas_ramma.txt'}' na Área de Trabalho...")

    # Executa em thread separada pra não bloquear a resposta
    thread = threading.Thread(
        target=_create_and_open,
        args=(params, player),
        daemon=True,
        name="create-notes-file",
    )
    thread.start()

    # Retorna imediatamente - o arquivo será criado em background
    msg = f"Criando arquivo na Área de Trabalho"
    if filename:
        msg += f": {filename}"
    if open_in_editor:
        msg += " e abrindo no editor"
    msg += "..."

    return outcome.started("create_notes_file", status=msg)


# ── Tool declaration (auto-discovered by core/action_loader.py) ──────────────
TOOL = {
    "name": "create_notes_file",
    "description": (
        "Cria um arquivo de texto na Área de Trabalho com o conteúdo especificado "
        "e, opcionalmente, abre no Notepad/editor de texto para o usuário ver. "
        "Use quando o usuário pedir para 'criar um bloco de notas', 'salvar ideias', "
        "'fazer um arquivo de texto na área de trabalho', 'anotar isso', etc. "
        "O arquivo É criado de verdade no disco - não é simulação."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "filename": {
                "type": "STRING",
                "description": "Nome do arquivo (ex: 'ideias_melhoria.txt'). Se vazio, usa 'notas_ramma.txt'."
            },
            "content": {
                "type": "STRING",
                "description": "Texto completo a ser escrito no arquivo."
            },
            "open_in_editor": {
                "type": "BOOLEAN",
                "description": "Se true (padrão), abre o arquivo no Notepad/editor após criar.",
                "default": True
            }
        },
        "required": ["content"]
    },
    "handler": create_notes_file,
}