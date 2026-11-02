"""
Leitura avançada de janela com rolagem - captura todo o texto via Ctrl+A + Ctrl+C + clipboard.
Funciona no Bloco de Notas, editores, terminais, etc.
"""
import sys
import time
from core import outcome
from core.lazyimport import LazyModule, installed

_PYAUTOGUI = installed("pyautogui")
_PYPERCLIP = installed("pyperclip")

pyautogui = LazyModule("pyautogui")
pyperclip = LazyModule("pyperclip")


def _require_pyautogui():
    if not _PYAUTOGUI:
        raise RuntimeError("PyAutoGUI não instalado. Rode: pip install pyautogui")


def _require_pyperclip() -> bool:
    return _PYPERCLIP


def _focus_window(title: str) -> bool:
    """Tenta focar a janela pelo título (Windows)."""
    import subprocess
    import platform

    if platform.system() != "Windows":
        return False

    try:
        script = f'(New-Object -ComObject WScript.Shell).AppActivate("{title}")'
        result = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True, timeout=3,
            creationflags=subprocess.CREATE_NO_WINDOW
        )
        return result.returncode == 0
    except Exception:
        return False


def _select_all_and_copy() -> str:
    """Seleciona tudo (Ctrl+A), copia (Ctrl+C) e retorna o clipboard."""
    _require_pyautogui()

    modifier = 'command' if sys.platform == 'darwin' else 'ctrl'

    # Clica no centro pra garantir foco
    screen_size = pyautogui.size()
    pyautogui.click(screen_size.width / 2, screen_size.height / 2)
    time.sleep(0.05)

    # Seleciona tudo
    pyautogui.hotkey(modifier, 'a')
    time.sleep(0.1)

    # Copia
    pyautogui.hotkey(modifier, 'c')
    time.sleep(0.15)

    # Lê clipboard
    if _require_pyperclip():
        return pyperclip.paste() or ""

    # Fallback: Ctrl+V num editor temporário (não ideal)
    return "[ERRO: pyperclip não instalado - pip install pyperclip]"


def read_scrolled_window_content(
    parameters: dict,
    response=None,
    player=None,
    session_memory=None,
) -> str:
    params = parameters or {}
    window_title = params.get("window_title", "").strip()
    scroll_pause = params.get("scroll_pause", 0.1)

    if not window_title:
        return outcome.failed("read_scrolled_window_content", "Parâmetro 'window_title' obrigatório.")

    if not _PYAUTOGUI:
        return outcome.failed("read_scrolled_window_content", "PyAutoGUI não instalado. Rode: pip install pyautogui")

    if player:
        print(f"[ReadScrolledWindow] Lendo janela: '{window_title}'")

    try:
        # Tenta focar a janela
        focused = _focus_window(window_title)
        if not focused and player:
            player.write_log(f"[ReadScrolledWindow] ⚠️ Não consegui focar '{window_title}' - assumindo que já está em foco")

        time.sleep(0.2)

        # Captura o conteúdo
        content = _select_all_and_copy()

        if not content or content.strip() == "":
            return outcome.failed("read_scrolled_window_content", "Clipboard vazio - a janela pode não ter texto selecionável ou não está em foco.")

        if player:
            player.write_log(f"[ReadScrolledWindow] ✅ Capturado {len(content)} chars de '{window_title}'")

        return outcome.done("read_scrolled_window_content", content=content[:50000])  # Limite 50k chars

    except Exception as e:
        return outcome.failed("read_scrolled_window_content", f"Erro: {str(e)}")


# ── Tool declaration ────────────────────────────────────────────────────────
TOOL = {
    "name": "read_scrolled_window_content",
    "description": (
        "Lê TODO o conteúdo textual de uma janela com rolagem (Bloco de Notas, editores, terminais, etc.). "
        "Foca a janela, faz Ctrl+A + Ctrl+C e lê o clipboard. "
        "Útil para ler textos longos, logs, código, sem precisar rolar manualmente. "
        "Requer: pyautogui + pyperclip (pip install pyautogui pyperclip)."
    ),
    "tier": "core",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "window_title": {
                "type": "STRING",
                "description": "Título (ou parte) da janela alvo (ex: 'Bloco de Notas', 'Notepad', 'CMD', 'Visual Studio Code')."
            },
            "scroll_pause": {
                "type": "NUMBER",
                "description": "Pausa entre ações (padrão: 0.1s).",
                "default": 0.1
            }
        },
        "required": ["window_title"]
    },
    "handler": read_scrolled_window_content,
}