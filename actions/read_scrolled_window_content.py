# pyright: reportCallIssue=false, reportArgumentType=false, reportOptionalMemberAccess=false
# pyright: reportAttributeAccessIssue=false, reportOptionalSubscript=false, reportOptionalCall=false
"""
Leitura avançada de janela com rolagem - captura todo o texto via Ctrl+A + Ctrl+C + clipboard.
Funciona no Bloco de Notas, editores, terminais, etc.
"""
import sys
import time
import platform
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


def _get_window_rect(title: str) -> tuple[int, int, int, int] | None:
    """Obtém o retângulo (left, top, width, height) da janela pelo título (Windows)."""
    if platform.system() != "Windows":
        return None
    try:
        import ctypes
        user32 = ctypes.windll.user32

        # Encontra a janela pelo título (parcial)
        def enum_windows_callback(hwnd, results):
            if user32.IsWindowVisible(hwnd):
                length = user32.GetWindowTextLengthW(hwnd)
                if length > 0:
                    buff = ctypes.create_unicode_buffer(length + 1)
                    user32.GetWindowTextW(hwnd, buff, length + 1)
                    if title.lower() in buff.value.lower():
                        rect = ctypes.wintypes.RECT()
                        user32.GetWindowRect(hwnd, ctypes.byref(rect))
                        results.append((rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top))
            return True

        results = []
        EnumWindowsProc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_int, ctypes.c_int)
        user32.EnumWindows(EnumWindowsProc(enum_windows_callback), ctypes.byref(ctypes.c_void_p(id(results))))

        if results:
            return results[0]  # Primeira janela que corresponde
    except Exception:
        pass
    return None


def _focus_window(title: str) -> bool:
    """Tenta focar a janela pelo título (Windows) - usa SetForegroundWindow para melhor suporte a multi-monitor."""
    if platform.system() != "Windows":
        return False

    try:
        import ctypes
        user32 = ctypes.windll.user32

        # Tenta encontrar a janela pelo título
        def enum_windows_callback(hwnd, results):
            if user32.IsWindowVisible(hwnd):
                length = user32.GetWindowTextLengthW(hwnd)
                if length > 0:
                    buff = ctypes.create_unicode_buffer(length + 1)
                    user32.GetWindowTextW(hwnd, buff, length + 1)
                    if title.lower() in buff.value.lower():
                        results.append(hwnd)
            return True

        results = []
        EnumWindowsProc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_int, ctypes.c_int)
        user32.EnumWindows(EnumWindowsProc(enum_windows_callback), ctypes.byref(ctypes.c_void_p(id(results))))

        if results:
            hwnd = results[0]
            # Tenta trazer para frente
            user32.ShowWindow(hwnd, 9)  # SW_RESTORE
            # SetForegroundWindow pode falhar se outro processo tem foco - usa AttachThreadInput como fallback
            foreground_hwnd = user32.GetForegroundWindow()
            if foreground_hwnd != hwnd:
                # Tenta attach thread input
                current_thread = ctypes.windll.kernel32.GetCurrentThreadId()
                foreground_thread = ctypes.windll.user32.GetWindowThreadProcessId(foreground_hwnd, None)
                target_thread = ctypes.windll.user32.GetWindowThreadProcessId(hwnd, None)
                if foreground_thread != target_thread:
                    ctypes.windll.user32.AttachThreadInput(current_thread, foreground_thread, True)
                    ctypes.windll.user32.AttachThreadInput(current_thread, target_thread, True)
                user32.SetForegroundWindow(hwnd)
                if foreground_thread != target_thread:
                    ctypes.windll.user32.AttachThreadInput(current_thread, foreground_thread, False)
                    ctypes.windll.user32.AttachThreadInput(current_thread, target_thread, False)
            time.sleep(0.2)
            return True
    except Exception:
        pass

    # Fallback para o método original com PowerShell
    try:
        import subprocess
        script = f'(New-Object -ComObject WScript.Shell).AppActivate("{title}")'
        result = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True, timeout=3,
            creationflags=subprocess.CREATE_NO_WINDOW
        )
        return result.returncode == 0
    except Exception:
        return False


def _select_all_and_copy(window_title: str = "") -> str:
    """Seleciona tudo (Ctrl+A), copia (Ctrl+C) e retorna o clipboard.

    Clica no centro da janela alvo (não da tela) para garantir foco correto em multi-monitor.
    """
    _require_pyautogui()

    modifier = 'command' if sys.platform == 'darwin' else 'ctrl'

    # Obtém posição da janela para clicar no centro DELA, não da tela principal
    if window_title:
        rect = _get_window_rect(window_title)
        if rect:
            left, top, width, height = rect
            center_x = left + width // 2
            center_y = top + height // 2
            pyautogui.click(center_x, center_y)
            time.sleep(0.05)
        else:
            # Fallback: clica na posição atual do mouse
            pass
    else:
        # Fallback antigo: centro da tela primária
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

        # Captura o conteúdo (passa window_title para clicar no centro correto em multi-monitor)
        content = _select_all_and_copy(window_title)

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