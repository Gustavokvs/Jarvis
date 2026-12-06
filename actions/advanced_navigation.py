# pyright: reportCallIssue=false, reportArgumentType=false, reportOptionalMemberAccess=false
# pyright: reportAttributeAccessIssue=false, reportOptionalSubscript=false, reportOptionalCall=false
"""
Controle Avançado de Navegação (Ideia #10)
Automação browser: navegação, scraping, formulários, screenshots, PDF,
extração de dados, espera por elementos, cookies, localStorage.
Usa CDP (Chrome DevTools Protocol) ou Playwright/Selenium.
"""
import asyncio
import json
import os
import threading
import time
from pathlib import Path
from core import outcome

try:
    import websockets
    _WEBSOCKETS = True
except ImportError:
    _WEBSOCKETS = False

try:
    from playwright.async_api import async_playwright
    _PLAYWRIGHT = True
except ImportError:
    _PLAYWRIGHT = False

try:
    import aiohttp
    _AIOHTTP = True
except ImportError:
    _AIOHTTP = False


def _get_config_path():
    import sys
    from pathlib import Path
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent / "config" / "advanced_navigation.json"
    return Path(__file__).resolve().parent.parent / "config" / "advanced_navigation.json"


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
        "engine": "playwright",  # "playwright" | "cdp" | "selenium"
        "cdp_port": 9222,
        "chrome_path": "",
        "headless": False,
        "default_timeout": 30000,
        "download_folder": "~/Downloads/Browser",
        "screenshot_folder": "~/Pictures/Browser_Screenshots",
        "user_agent": "",
        "proxy": "",
    }


def _expand_path(path_str: str) -> Path:
    return Path(os.path.expanduser(path_str)).expanduser().resolve()


_NAV_BROWSER = None
_NAV_CONTEXT = None
_NAV_PAGE = None
_PLAYWRIGHT_INSTANCE = None


async def _get_playwright_page(config: dict):
    """Obtém ou cria página Playwright."""
    global _NAV_BROWSER, _NAV_CONTEXT, _NAV_PAGE, _PLAYWRIGHT_INSTANCE

    if _NAV_PAGE and not _NAV_PAGE.is_closed():
        return _NAV_PAGE

    if not _PLAYWRIGHT:
        raise RuntimeError("Playwright não instalado (pip install playwright && playwright install)")

    _PLAYWRIGHT_INSTANCE = await async_playwright().start()
    browser_type = _PLAYWRIGHT_INSTANCE.chromium

    launch_args = {"headless": config.get("headless", False)}
    if config.get("chrome_path"):
        launch_args["executable_path"] = config["chrome_path"]
    if config.get("proxy"):
        launch_args["proxy"] = {"server": config["proxy"]}

    _NAV_BROWSER = await browser_type.launch(**launch_args)
    _NAV_CONTEXT = await _NAV_BROWSER.new_context(
        user_agent=config.get("user_agent") or None,
        viewport={"width": 1920, "height": 1080},
        accept_downloads=True,
    )
    _NAV_PAGE = await _NAV_CONTEXT.new_page()
    _NAV_PAGE.set_default_timeout(config.get("default_timeout", 30000))
    return _NAV_PAGE


async def _close_playwright():
    """Fecha recursos Playwright."""
    global _NAV_BROWSER, _NAV_CONTEXT, _NAV_PAGE, _PLAYWRIGHT_INSTANCE
    try:
        if _NAV_PAGE and not _NAV_PAGE.is_closed():
            await _NAV_PAGE.close()
        if _NAV_CONTEXT:
            await _NAV_CONTEXT.close()
        if _NAV_BROWSER:
            await _NAV_BROWSER.close()
        if _PLAYWRIGHT_INSTANCE:
            await _PLAYWRIGHT_INSTANCE.stop()
    except Exception:
        pass
    _NAV_BROWSER = _NAV_CONTEXT = _NAV_PAGE = _PLAYWRIGHT_INSTANCE = None


def _run_async(coro):
    """Executa coroutine em novo event loop."""
    try:
        loop = asyncio.get_event_loop()
    except RuntimeError:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
    return loop.run_until_complete(coro)


async def _nav_goto(url: str, config: dict, wait_until: str = "networkidle") -> dict:
    page = await _get_playwright_page(config)
    try:
        response = await page.goto(url, wait_until=wait_until, timeout=config.get("default_timeout", 30000))
        return {
            "success": True,
            "url": page.url,
            "title": await page.title(),
            "status": response.status if response else 0,
        }
    except Exception as e:
        return {"success": False, "error": str(e)}


async def _nav_click(selector: str, config: dict, timeout: int = None) -> dict:
    page = await _get_playwright_page(config)
    try:
        await page.click(selector, timeout=timeout or config.get("default_timeout", 30000))
        return {"success": True}
    except Exception as e:
        return {"success": False, "error": str(e)}


async def _nav_fill(selector: str, value: str, config: dict) -> dict:
    page = await _get_playwright_page(config)
    try:
        await page.fill(selector, value, timeout=config.get("default_timeout", 30000))
        return {"success": True}
    except Exception as e:
        return {"success": False, "error": str(e)}


async def _nav_type(selector: str, text: str, config: dict, delay: int = 50) -> dict:
    page = await _get_playwright_page(config)
    try:
        await page.type(selector, text, delay=delay, timeout=config.get("default_timeout", 30000))
        return {"success": True}
    except Exception as e:
        return {"success": False, "error": str(e)}


async def _nav_wait(selector: str, config: dict, state: str = "visible", timeout: int = None) -> dict:
    page = await _get_playwright_page(config)
    try:
        await page.wait_for_selector(selector, state=state, timeout=timeout or config.get("default_timeout", 30000))
        return {"success": True}
    except Exception as e:
        return {"success": False, "error": str(e)}


async def _nav_screenshot(config: dict, full_page: bool = False, selector: str = None) -> dict:
    page = await _get_playwright_page(config)
    try:
        folder = _expand_path(config.get("screenshot_folder", "~/Pictures/Browser_Screenshots"))
        folder.mkdir(parents=True, exist_ok=True)
        filename = f"screenshot_{time.strftime('%Y%m%d_%H%M%S')}.png"
        filepath = folder / filename

        if selector:
            element = await page.query_selector(selector)
            if element:
                await element.screenshot(path=str(filepath))
            else:
                return {"success": False, "error": f"Elemento não encontrado: {selector}"}
        else:
            await page.screenshot(path=str(filepath), full_page=full_page)

        return {"success": True, "filepath": str(filepath)}
    except Exception as e:
        return {"success": False, "error": str(e)}


async def _nav_pdf(config: dict) -> dict:
    page = await _get_playwright_page(config)
    try:
        folder = _expand_path(config.get("download_folder", "~/Downloads/Browser"))
        folder.mkdir(parents=True, exist_ok=True)
        filename = f"page_{time.strftime('%Y%m%d_%H%M%S')}.pdf"
        filepath = folder / filename
        await page.pdf(path=str(filepath), format="A4", print_background=True)
        return {"success": True, "filepath": str(filepath)}
    except Exception as e:
        return {"success": False, "error": str(e)}


async def _nav_extract(selector: str, config: dict, attribute: str = "textContent") -> dict:
    page = await _get_playwright_page(config)
    try:
        if attribute == "textContent":
            result = await page.text_content(selector)
        elif attribute == "innerHTML":
            result = await page.inner_html(selector)
        elif attribute == "outerHTML":
            result = await page.eval_on_selector(selector, "el => el.outerHTML")
        else:
            result = await page.get_attribute(selector, attribute)
        return {"success": True, "value": result}
    except Exception as e:
        return {"success": False, "error": str(e)}


async def _nav_extract_all(selector: str, config: dict, attribute: str = "textContent") -> dict:
    page = await _get_playwright_page(config)
    try:
        elements = await page.query_selector_all(selector)
        values = []
        for el in elements:
            if attribute == "textContent":
                val = await el.text_content()
            elif attribute == "innerHTML":
                val = await el.inner_html()
            elif attribute == "outerHTML":
                val = await el.evaluate("el => el.outerHTML")
            else:
                val = await el.get_attribute(attribute)
            values.append(val)
        return {"success": True, "values": values, "count": len(values)}
    except Exception as e:
        return {"success": False, "error": str(e)}


async def _nav_evaluate(script: str, config: dict) -> dict:
    page = await _get_playwright_page(config)
    try:
        result = await page.evaluate(script)
        return {"success": True, "result": result}
    except Exception as e:
        return {"success": False, "error": str(e)}


async def _nav_cookies(config: dict, action: str = "get", cookies: list = None) -> dict:
    page = await _get_playwright_page(config)
    try:
        if action == "get":
            cookies_list = await _NAV_CONTEXT.cookies()
            return {"success": True, "cookies": cookies_list}
        elif action == "set":
            await _NAV_CONTEXT.add_cookies(cookies or [])
            return {"success": True}
        elif action == "clear":
            await _NAV_CONTEXT.clear_cookies()
            return {"success": True}
        else:
            return {"success": False, "error": f"Unknown action: {action}"}
    except Exception as e:
        return {"success": False, "error": str(e)}


async def _nav_local_storage(config: dict, action: str = "get", key: str = None, value: str = None) -> dict:
    page = await _get_playwright_page(config)
    try:
        if action == "get":
            if key:
                result = await page.evaluate(f"() => localStorage.getItem('{key}')")
                return {"success": True, "value": result}
            else:
                result = await page.evaluate("() => Object.fromEntries(Object.entries(localStorage))")
                return {"success": True, "storage": result}
        elif action == "set":
            await page.evaluate(f"() => localStorage.setItem('{key}', '{value}')")
            return {"success": True}
        elif action == "remove":
            await page.evaluate(f"() => localStorage.removeItem('{key}')")
            return {"success": True}
        elif action == "clear":
            await page.evaluate("() => localStorage.clear()")
            return {"success": True}
        else:
            return {"success": False, "error": f"Unknown action: {action}"}
    except Exception as e:
        return {"success": False, "error": str(e)}


async def _nav_download(url: str, config: dict, suggested_filename: str = None) -> dict:
    page = await _get_playwright_page(config)
    try:
        folder = _expand_path(config.get("download_folder", "~/Downloads/Browser"))
        folder.mkdir(parents=True, exist_ok=True)

        async with page.expect_download() as download_info:
            await page.goto(url)
        download = await download_info.value

        if suggested_filename:
            filepath = folder / suggested_filename
        else:
            filepath = folder / download.suggested_filename

        await download.save_as(str(filepath))
        return {"success": True, "filepath": str(filepath)}
    except Exception as e:
        return {"success": False, "error": str(e)}


async def _nav_scroll(config: dict, direction: str = "down", pixels: int = None, selector: str = None) -> dict:
    page = await _get_playwright_page(config)
    try:
        if selector:
            # Scroll elemento específico
            await page.evaluate(f"""
                (sel) => {{
                    const el = document.querySelector(sel);
                    if (el) el.scrollBy({{top: {pixels or 500}, behavior: 'smooth'}});
                }}
            """, selector)
        else:
            # Scroll página
            if direction == "down":
                await page.mouse.wheel(0, pixels or 500)
            elif direction == "up":
                await page.mouse.wheel(0, -(pixels or 500))
            elif direction == "top":
                await page.evaluate("() => window.scrollTo(0, 0)")
            elif direction == "bottom":
                await page.evaluate("() => window.scrollTo(0, document.body.scrollHeight)")
        return {"success": True}
    except Exception as e:
        return {"success": False, "error": str(e)}


async def _nav_hover(selector: str, config: dict) -> dict:
    page = await _get_playwright_page(config)
    try:
        await page.hover(selector, timeout=config.get("default_timeout", 30000))
        return {"success": True}
    except Exception as e:
        return {"success": False, "error": str(e)}


async def _nav_select_option(selector: str, value: str, config: dict) -> dict:
    page = await _get_playwright_page(config)
    try:
        await page.select_option(selector, value=value, timeout=config.get("default_timeout", 30000))
        return {"success": True}
    except Exception as e:
        return {"success": False, "error": str(e)}


async def _nav_press_key(key: str, config: dict, selector: str = None) -> dict:
    page = await _get_playwright_page(config)
    try:
        if selector:
            await page.focus(selector)
        await page.keyboard.press(key)
        return {"success": True}
    except Exception as e:
        return {"success": False, "error": str(e)}


def advanced_navigation(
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
            lines = ["=== Advanced Navigation Status ==="]
            lines.append(f"Engine: {config.get('engine', 'playwright')}")
            lines.append(f"Playwright: {'✅' if _PLAYWRIGHT else '❌ (pip install playwright && playwright install)'}")
            lines.append(f"WebSockets (CDP): {'✅' if _WEBSOCKETS else '❌'}")
            lines.append(f"Browser ativo: {'✅' if _NAV_PAGE and not getattr(_NAV_PAGE, 'is_closed', lambda: True)() else '❌'}")
            lines.append(f"Headless: {config.get('headless', False)}")
            lines.append(f"Timeout: {config.get('default_timeout', 30000)}ms")
            lines.append(f"Download: {config.get('download_folder')}")
            lines.append(f"Screenshots: {config.get('screenshot_folder')}")
            return "\n".join(lines)

        elif action == "goto":
            url = params.get("url", "").strip()
            if not url:
                return outcome.failed("advanced_navigation", "Parâmetro 'url' obrigatório.")
            wait_until = params.get("wait_until", "networkidle")
            result = _run_async(_nav_goto(url, config, wait_until))
            if result.get("success"):
                return outcome.done("advanced_navigation", message=f"✅ Navegou para: {result['url']}\nTítulo: {result['title']}\nStatus: {result['status']}", result=result)
            return outcome.failed("advanced_navigation", f"Falha: {result['error']}")

        elif action == "click":
            selector = params.get("selector", "").strip()
            if not selector:
                return outcome.failed("advanced_navigation", "Parâmetro 'selector' obrigatório.")
            timeout = params.get("timeout")
            result = _run_async(_nav_click(selector, config, timeout))
            if result.get("success"):
                return outcome.done("advanced_navigation", message=f"✅ Clicado: {selector}")
            return outcome.failed("advanced_navigation", f"Falha: {result['error']}")

        elif action == "fill":
            selector = params.get("selector", "").strip()
            value = params.get("value", "")
            if not selector:
                return outcome.failed("advanced_navigation", "Parâmetros 'selector' e 'value' obrigatórios.")
            result = _run_async(_nav_fill(selector, value, config))
            if result.get("success"):
                return outcome.done("advanced_navigation", message=f"✅ Preenchido: {selector}")
            return outcome.failed("advanced_navigation", f"Falha: {result['error']}")

        elif action == "type":
            selector = params.get("selector", "").strip()
            text = params.get("text", "")
            delay = params.get("delay", 50)
            if not selector or not text:
                return outcome.failed("advanced_navigation", "Parâmetros 'selector' e 'text' obrigatórios.")
            result = _run_async(_nav_type(selector, text, config, delay))
            if result.get("success"):
                return outcome.done("advanced_navigation", message=f"✅ Digitado em: {selector}")
            return outcome.failed("advanced_navigation", f"Falha: {result['error']}")

        elif action == "wait":
            selector = params.get("selector", "").strip()
            state = params.get("state", "visible")
            timeout = params.get("timeout")
            if not selector:
                return outcome.failed("advanced_navigation", "Parâmetro 'selector' obrigatório.")
            result = _run_async(_nav_wait(selector, config, state, timeout))
            if result.get("success"):
                return outcome.done("advanced_navigation", message=f"✅ Elemento '{selector}' está {state}")
            return outcome.failed("advanced_navigation", f"Falha: {result['error']}")

        elif action == "screenshot":
            full_page = params.get("full_page", False)
            selector = params.get("selector")
            result = _run_async(_nav_screenshot(config, full_page, selector))
            if result.get("success"):
                return outcome.done("advanced_navigation", message=f"✅ Screenshot salvo: {result['filepath']}", result=result)
            return outcome.failed("advanced_navigation", f"Falha: {result['error']}")

        elif action == "pdf":
            result = _run_async(_nav_pdf(config))
            if result.get("success"):
                return outcome.done("advanced_navigation", message=f"✅ PDF salvo: {result['filepath']}", result=result)
            return outcome.failed("advanced_navigation", f"Falha: {result['error']}")

        elif action == "extract":
            selector = params.get("selector", "").strip()
            attribute = params.get("attribute", "textContent")
            if not selector:
                return outcome.failed("advanced_navigation", "Parâmetro 'selector' obrigatório.")
            result = _run_async(_nav_extract(selector, config, attribute))
            if result.get("success"):
                val = result.get("value", "")
                preview = val[:200] + ("..." if len(val) > 200 else "")
                return outcome.done("advanced_navigation", message=f"✅ Extraído ({attribute}):\n{preview}", result=result)
            return outcome.failed("advanced_navigation", f"Falha: {result['error']}")

        elif action == "extract_all":
            selector = params.get("selector", "").strip()
            attribute = params.get("attribute", "textContent")
            if not selector:
                return outcome.failed("advanced_navigation", "Parâmetro 'selector' obrigatório.")
            result = _run_async(_nav_extract_all(selector, config, attribute))
            if result.get("success"):
                lines = [f"✅ {result['count']} elementos encontrados:"]
                for i, v in enumerate(result["values"][:10]):
                    preview = (v or "")[:100]
                    lines.append(f"  {i+1}. {preview}")
                if result["count"] > 10:
                    lines.append(f"  ... e mais {result['count'] - 10}")
                return "\n".join(lines)
            return outcome.failed("advanced_navigation", f"Falha: {result['error']}")

        elif action == "evaluate":
            script = params.get("script", "").strip()
            if not script:
                return outcome.failed("advanced_navigation", "Parâmetro 'script' obrigatório.")
            result = _run_async(_nav_evaluate(script, config))
            if result.get("success"):
                return outcome.done("advanced_navigation", message=f"✅ Resultado: {json.dumps(result['result'], ensure_ascii=False)[:500]}", result=result)
            return outcome.failed("advanced_navigation", f"Falha: {result['error']}")

        elif action == "cookies":
            sub_action = params.get("sub_action", "get")
            cookies = params.get("cookies")
            result = _run_async(_nav_cookies(config, sub_action, cookies))
            if result.get("success"):
                if sub_action == "get":
                    return outcome.done("advanced_navigation", message=f"✅ {len(result['cookies'])} cookies", result=result)
                return outcome.done("advanced_navigation", message=f"✅ Cookies {sub_action}")
            return outcome.failed("advanced_navigation", f"Falha: {result['error']}")

        elif action == "local_storage":
            sub_action = params.get("sub_action", "get")
            key = params.get("key")
            value = params.get("value")
            result = _run_async(_nav_local_storage(config, sub_action, key, value))
            if result.get("success"):
                if sub_action == "get":
                    if key:
                        return outcome.done("advanced_navigation", message=f"✅ {key}: {result.get('value')}", result=result)
                    return outcome.done("advanced_navigation", message=f"✅ LocalStorage: {json.dumps(result.get('storage', {}), ensure_ascii=False)[:500]}", result=result)
                return outcome.done("advanced_navigation", message=f"✅ LocalStorage {sub_action}")
            return outcome.failed("advanced_navigation", f"Falha: {result['error']}")

        elif action == "download":
            url = params.get("url", "").strip()
            filename = params.get("filename")
            if not url:
                return outcome.failed("advanced_navigation", "Parâmetro 'url' obrigatório.")
            result = _run_async(_nav_download(url, config, filename))
            if result.get("success"):
                return outcome.done("advanced_navigation", message=f"✅ Download: {result['filepath']}", result=result)
            return outcome.failed("advanced_navigation", f"Falha: {result['error']}")

        elif action == "scroll":
            direction = params.get("direction", "down")
            pixels = params.get("pixels")
            selector = params.get("selector")
            result = _run_async(_nav_scroll(config, direction, pixels, selector))
            if result.get("success"):
                return outcome.done("advanced_navigation", message=f"✅ Scroll {direction}")
            return outcome.failed("advanced_navigation", f"Falha: {result['error']}")

        elif action == "hover":
            selector = params.get("selector", "").strip()
            if not selector:
                return outcome.failed("advanced_navigation", "Parâmetro 'selector' obrigatório.")
            result = _run_async(_nav_hover(selector, config))
            if result.get("success"):
                return outcome.done("advanced_navigation", message=f"✅ Hover: {selector}")
            return outcome.failed("advanced_navigation", f"Falha: {result['error']}")

        elif action == "select":
            selector = params.get("selector", "").strip()
            value = params.get("value", "").strip()
            if not selector or not value:
                return outcome.failed("advanced_navigation", "Parâmetros 'selector' e 'value' obrigatórios.")
            result = _run_async(_nav_select_option(selector, value, config))
            if result.get("success"):
                return outcome.done("advanced_navigation", message=f"✅ Selecionado: {value}")
            return outcome.failed("advanced_navigation", f"Falha: {result['error']}")

        elif action == "press":
            key = params.get("key", "").strip()
            selector = params.get("selector")
            if not key:
                return outcome.failed("advanced_navigation", "Parâmetro 'key' obrigatório (ex: Enter, Tab, Escape, ArrowDown).")
            result = _run_async(_nav_press_key(key, config, selector))
            if result.get("success"):
                return outcome.done("advanced_navigation", message=f"✅ Tecla: {key}")
            return outcome.failed("advanced_navigation", f"Falha: {result['error']}")

        elif action == "close":
            _run_async(_close_playwright())
            return outcome.done("advanced_navigation", message="✅ Browser fechado")

        elif action == "config":
            key = params.get("key", "").strip()
            value = params.get("value")
            if not key or value is None:
                return outcome.failed("advanced_navigation", "Parâmetros 'key' e 'value' obrigatórios.")

            valid_keys = ["engine", "cdp_port", "chrome_path", "headless", "default_timeout",
                          "download_folder", "screenshot_folder", "user_agent", "proxy"]
            if key not in valid_keys:
                return outcome.failed("advanced_navigation", f"Chave inválida. Use: {', '.join(valid_keys)}")

            if key in ["cdp_port", "default_timeout"]:
                try:
                    value = int(value)
                except ValueError:
                    return outcome.failed("advanced_navigation", "Valor deve ser inteiro.")
            elif key == "headless":
                value = bool(value)

            config[key] = value
            _save_config(config)

            # Se mudou engine ou headless, fecha browser atual
            if key in ["engine", "headless", "chrome_path", "proxy"]:
                _run_async(_close_playwright())

            return outcome.done("advanced_navigation", message=f"Config '{key}' = '{value}'")

        else:
            return outcome.failed("advanced_navigation", f"Ação desconhecida: '{action}'. Use: status, goto, click, fill, type, wait, screenshot, pdf, extract, extract_all, evaluate, cookies, local_storage, download, scroll, hover, select, press, close, config")

    except Exception as e:
        return outcome.failed("advanced_navigation", f"Erro: {str(e)}")


# Tool declaration
TOOL = {
    "name": "advanced_navigation",
    "description": (
        "Controle avançado de navegador via Playwright (CDP/Selenium alternativos). "
        "Navegação, cliques, preenchimento, extração, screenshots, PDF, cookies, localStorage, "
        "downloads, scroll, hover, select, teclas, eval JS. Sessão persistente. "
        "Ações: status | goto (url, wait_until?) | click (selector, timeout?) | "
        "fill (selector, value) | type (selector, text, delay?) | wait (selector, state?, timeout?) | "
        "screenshot (full_page?, selector?) | pdf | extract (selector, attribute?) | "
        "extract_all (selector, attribute?) | evaluate (script) | "
        "cookies (get|set|clear, cookies?) | local_storage (get|set|remove|clear, key?, value?) | "
        "download (url, filename?) | scroll (direction?, pixels?, selector?) | "
        "hover (selector) | select (selector, value) | press (key, selector?) | close | config (key, value)"
    ),
    "tier": "core",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "enum": ["status", "goto", "click", "fill", "type", "wait", "screenshot", "pdf", "extract", "extract_all", "evaluate", "cookies", "local_storage", "download", "scroll", "hover", "select", "press", "close", "config"]
            },
            "url": {"type": "STRING"},
            "wait_until": {"type": "STRING", "enum": ["load", "domcontentloaded", "networkidle", "commit"]},
            "selector": {"type": "STRING"},
            "value": {"type": "STRING"},
            "text": {"type": "STRING"},
            "delay": {"type": "INTEGER", "default": 50},
            "state": {"type": "STRING", "enum": ["attached", "detached", "visible", "hidden"]},
            "timeout": {"type": "INTEGER"},
            "full_page": {"type": "BOOLEAN", "default": False},
            "attribute": {"type": "STRING", "default": "textContent"},
            "script": {"type": "STRING"},
            "sub_action": {"type": "STRING", "enum": ["get", "set", "clear", "remove"]},
            "cookies": {"type": "ARRAY", "items": {"type": "OBJECT"}},
            "key": {"type": "STRING"},
            "direction": {"type": "STRING", "enum": ["down", "up", "top", "bottom"]},
            "pixels": {"type": "INTEGER"},
            "filename": {"type": "STRING"},
        },
        "required": ["action"]
    },
    "handler": advanced_navigation,
}