# pyright: reportCallIssue=false, reportArgumentType=false, reportOptionalMemberAccess=false
# pyright: reportAttributeAccessIssue=false, reportOptionalSubscript=false, reportOptionalCall=false
"""
Leitura avançada de janela com rolagem - captura todo o texto via Ctrl+A + Ctrl+C + clipboard.
Funciona no Bloco de Notas, editores, terminais, etc.
"""
import sys
import time
import platform
import traceback
from core import outcome
from core.lazyimport import LazyModule, installed

_PYAUTOGUI = installed("pyautogui")
_PYPERCLIP = installed("pyperclip")

pyautogui = LazyModule("pyautogui")
pyperclip = LazyModule("pyperclip")

# Configurações de delay ajustáveis para multi-monitor
_CLIPBOARD_DELAYS = {
    "focus_settle": 0.3,      # Tempo para janela ganhar foco (era 0.2)
    "post_click": 0.1,        # Após clicar no centro da janela (era 0.05)
    "post_select_all": 0.2,   # Após Ctrl+A (era 0.1)
    "post_copy": 0.3,         # Após Ctrl+C (era 0.15) - crucial para multi-monitor
    "clipboard_read_retry": 3, # Tentativas de ler clipboard
    "clipboard_retry_wait": 0.1,
}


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
            time.sleep(_CLIPBOARD_DELAYS["focus_settle"])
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


def _read_clipboard_with_retry(player=None) -> str:
    """Lê clipboard com retry - essencial para multi-monitor onde o clipboard pode demorar."""
    if not _require_pyperclip():
        return ""

    for attempt in range(_CLIPBOARD_DELAYS["clipboard_read_retry"]):
        try:
            content = pyperclip.paste()
            if content and content.strip():
                return content
        except Exception:
            pass
        if attempt < _CLIPBOARD_DELAYS["clipboard_read_retry"] - 1:
            time.sleep(_CLIPBOARD_DELAYS["clipboard_retry_wait"])
    return ""


def _select_all_and_copy(window_title: str = "", player=None) -> str:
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
            time.sleep(_CLIPBOARD_DELAYS["post_click"])
        else:
            # Fallback: clica na posição atual do mouse
            pass
    else:
        # Fallback antigo: centro da tela primária
        screen_size = pyautogui.size()
        pyautogui.click(screen_size.width / 2, screen_size.height / 2)
        time.sleep(_CLIPBOARD_DELAYS["post_click"])

    # Seleciona tudo
    pyautogui.hotkey(modifier, 'a')
    time.sleep(_CLIPBOARD_DELAYS["post_select_all"])

    # Copia
    pyautogui.hotkey(modifier, 'c')
    time.sleep(_CLIPBOARD_DELAYS["post_copy"])

    # Lê clipboard com retry
    content = _read_clipboard_with_retry(player)
    if content:
        return content

    # Fallback: Ctrl+V num editor temporário (não ideal)
    return "[ERRO: Clipboard vazio após múltiplas tentativas. Verifique se a janela tem texto selecionável e pyperclip está instalado.]"


def _try_uiautomation_capture(window_title: str) -> str | None:
    """Tenta capturar texto via UI Automation (Windows) - não depende de clipboard.

    Mais confiável para multi-monitor e apps que não respondem bem a Ctrl+A/Ctrl+C.
    Requer: pip install comtypes
    """
    if platform.system() != "Windows":
        return None
    try:
        import ctypes
        from ctypes import wintypes
        import comtypes
        from comtypes import client as cc
        from comtypes.gen import UIAutomationClient as uia
    except Exception:
        return None

    try:
        # Inicializa UI Automation
        uia_auto = cc.CreateObject(uia.CUIAutomation)
        if not uia_auto:
            return None

        # Encontra a janela
        user32 = ctypes.windll.user32
        hwnd = None

        def enum_windows_callback(hwnd_found, results):
            if user32.IsWindowVisible(hwnd_found):
                length = user32.GetWindowTextLengthW(hwnd_found)
                if length > 0:
                    buff = ctypes.create_unicode_buffer(length + 1)
                    user32.GetWindowTextW(hwnd_found, buff, length + 1)
                    if window_title.lower() in buff.value.lower():
                        results.append(hwnd_found)
            return True

        results = []
        EnumWindowsProc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_int, ctypes.c_int)
        user32.EnumWindows(EnumWindowsProc(enum_windows_callback), ctypes.byref(ctypes.c_void_p(id(results))))

        if not results:
            return None
        hwnd = results[0]

        # Obtém elemento da janela
        element = uia_auto.ElementFromHandle(hwnd)
        if not element:
            return None

        # Procura por elementos de texto (TextPattern)
        condition = uia_auto.CreatePropertyCondition(uia.UIA_ControlTypePropertyId, uia.UIA_TextControlTypeId)
        text_elements = element.FindAll(uia.TreeScope_Subtree, condition)

        if text_elements.Length == 0:
            # Tenta DocumentControlType (editores, navegadores)
            condition = uia_auto.CreatePropertyCondition(uia.UIA_ControlTypePropertyId, uia.UIA_DocumentControlTypeId)
            text_elements = element.FindAll(uia.TreeScope_Subtree, condition)

        if text_elements.Length == 0:
            return None

        # Extrai texto de todos os elementos encontrados
        texts = []
        for i in range(text_elements.Length):
            el = text_elements.GetElement(i)
            try:
                pattern = el.GetCurrentPattern(uia.UIA_TextPatternId)
                if pattern:
                    range_all = pattern.DocumentRange
                    if range_all:
                        text = range_all.GetText(-1)
                        if text and text.strip():
                            texts.append(text.strip())
            except Exception:
                continue

        if texts:
            # Remove duplicatas mantendo ordem
            seen = set()
            unique_texts = []
            for t in texts:
                if t not in seen:
                    seen.add(t)
                    unique_texts.append(t)
            return "\n\n".join(unique_texts)

    except Exception:
        pass
    return None


def read_scrolled_window_content(
    parameters: dict,
    response=None,
    player=None,
    session_memory=None,
) -> str:
    params = parameters or {}
    window_title = params.get("window_title", "").strip()
    scroll_pause = params.get("scroll_pause", 0.1)
    use_uia = params.get("use_uiautomation", False)  # Novo parâmetro opcional

    if not window_title:
        return outcome.failed("read_scrolled_window_content", "Parâmetro 'window_title' obrigatório.")

    if not _PYAUTOGUI:
        return outcome.failed("read_scrolled_window_content", "PyAutoGUI não instalado. Rode: pip install pyautogui")

    if player:
        print(f"[ReadScrolledWindow] Lendo janela: '{window_title}' (UIA: {use_uia})")

    # Tenta UI Automation primeiro se solicitado (mais confiável para multi-monitor)
    if use_uia:
        uia_content = _try_uiautomation_capture(window_title)
        if uia_content and uia_content.strip():
            if player:
                player.write_log(f"[ReadScrolledWindow] ✅ Capturado via UI Automation: {len(uia_content)} chars")
            return outcome.done("read_scrolled_window_content", content=uia_content[:50000])

    try:
        # Tenta focar a janela
        focused = _focus_window(window_title)
        if not focused and player:
            player.write_log(f"[ReadScrolledWindow] ⚠️ Não consegui focar '{window_title}' - assumindo que já está em foco")

        time.sleep(_CLIPBOARD_DELAYS["focus_settle"])

        # Captura o conteúdo (passa window_title para clicar no centro correto em multi-monitor)
        content = _select_all_and_copy(window_title, player)

        if not content or content.strip() == "":
            # Último recurso: tenta UI Automation se ainda não tentou
            if not use_uia:
                uia_content = _try_uiautomation_capture(window_title)
                if uia_content and uia_content.strip():
                    if player:
                        player.write_log(f"[ReadScrolledWindow] ✅ Fallback UI Automation: {len(uia_content)} chars")
                    return outcome.done("read_scrolled_window_content", content=uia_content[:50000])
            return outcome.failed("read_scrolled_window_content", "Clipboard vazio - a janela pode não ter texto selecionável ou não está em foco. Tente use_uiautomation=true.")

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
        "Método padrão: foca a janela, faz Ctrl+A + Ctrl+C e lê o clipboard (com retry e delays otimizados para multi-monitor). "
        "Método alternativo (use_uiautomation=true): usa UI Automation do Windows para extrair texto diretamente - "
        "mais confiável, não depende de clipboard, funciona melhor em segundo monitor. "
        "Requer: pyautogui + pyperclip (pip install pyautogui pyperclip); "
        "UI Automation opcional: pip install comtypes."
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
            },
            "use_uiautomation": {
                "type": "BOOLEAN",
                "description": "Usa UI Automation do Windows em vez de clipboard. Mais confiável para multi-monitor e apps que não respondem a Ctrl+A/Ctrl+C. Requer: pip install comtypes.",
                "default": False
            }
        },
        "required": ["window_title"]
    },
    "handler": read_scrolled_window_content,
}