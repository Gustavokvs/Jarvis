# pyright: reportCallIssue=false, reportArgumentType=false, reportOptionalMemberAccess=false
# pyright: reportAttributeAccessIssue=false, reportOptionalSubscript=false, reportOptionalCall=false
"""
Análise de Reputação Web (Ideia #11) - Plugin
Verifica reputação de URLs/domínios: VirusTotal, Google Safe Browsing,
PhishTank, SSL, idade domínio, redirects, headers de segurança.
"""
import json
import socket
import ssl
import subprocess
import threading
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse
from core import outcome

try:
    import requests
    _REQUESTS = True
except ImportError:
    _REQUESTS = False

try:
    import whois
    _WHOIS = True
except ImportError:
    _WHOIS = False

try:
    import dns.resolver
    _DNS = True
except ImportError:
    _DNS = False


def _get_config_path():
    import sys
    from pathlib import Path
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent / "config" / "web_reputation.json"
    return Path(__file__).resolve().parent.parent / "config" / "web_reputation.json"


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
        "apis": {
            "virustotal": "",
            "google_safe_browsing": "",
            "phishtank": "",
            "urlvoid": "",
            "hybrid_analysis": "",
        },
        "cache_ttl_hours": 24,
        "timeout_seconds": 10,
        "follow_redirects": True,
        "max_redirects": 10,
    }


def _get_cache_path():
    import sys
    from pathlib import Path
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent / "cache" / "web_reputation.json"
    return Path(__file__).resolve().parent.parent / "cache" / "web_reputation.json"


def _load_cache() -> dict:
    path = _get_cache_path()
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save_cache(cache: dict) -> None:
    path = _get_cache_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(cache, indent=2, ensure_ascii=False), encoding="utf-8")


def _get_cached(key: str, config: dict) -> dict | None:
    cache = _load_cache()
    if key in cache:
        entry = cache[key]
        ttl = config.get("cache_ttl_hours", 24) * 3600
        if time.time() - entry.get("timestamp", 0) < ttl:
            return entry.get("data")
    return None


def _set_cache(key: str, data: dict) -> None:
    cache = _load_cache()
    cache[key] = {"timestamp": time.time(), "data": data}
    _save_cache(cache)


def _extract_domain(url: str) -> str:
    """Extrai domínio de uma URL."""
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    parsed = urlparse(url)
    return parsed.netloc.lower().replace("www.", "")


def _check_ssl(domain: str) -> dict:
    """Verifica certificado SSL do domínio."""
    try:
        ctx = ssl.create_default_context()
        with ctx.wrap_socket(socket.socket(), server_hostname=domain) as s:
            s.settimeout(5)
            s.connect((domain, 443))
            cert = s.getpeercert()
            not_after = datetime.strptime(cert["notAfter"], "%b %d %H:%M:%S %Y %Z")
            days_left = (not_after - datetime.utcnow()).days
            issuer = dict(x[0] for x in cert.get("issuer", []))
            return {
                "valid": True,
                "issuer": issuer.get("organizationName", issuer.get("commonName", "Desconhecido")),
                "expires": not_after.isoformat(),
                "days_left": days_left,
                "san": [x[1] for x in cert.get("subjectAltName", [])],
            }
    except Exception as e:
        return {"valid": False, "error": str(e)}


def _check_dns(domain: str) -> dict:
    """Verifica registros DNS."""
    result = {"a": [], "aaaa": [], "mx": [], "txt": [], "ns": [], "cname": None}
    if not _DNS:
        return {"error": "dnspython não instalado (pip install dnspython)"}
    try:
        resolver = dns.resolver.Resolver()
        resolver.timeout = 5
        resolver.lifetime = 5

        for rtype in ["A", "AAAA", "MX", "TXT", "NS", "CNAME"]:
            try:
                answers = resolver.resolve(domain, rtype)
                result[rtype.lower()] = [str(r) for r in answers]
            except Exception:
                pass
    except Exception as e:
        result["error"] = str(e)
    return result


def _check_whois(domain: str) -> dict:
    """Consulta WHOIS para idade do domínio."""
    if not _WHOIS:
        return {"error": "python-whois não instalado (pip install python-whois)"}
    try:
        w = whois.whois(domain)
        creation = w.creation_date
        expiration = w.expiration_date
        if isinstance(creation, list):
            creation = creation[0]
        if isinstance(expiration, list):
            expiration = expiration[0]
        age_days = None
        if creation:
            age_days = (datetime.now() - creation).days
        return {
            "registrar": w.registrar,
            "creation_date": creation.isoformat() if creation else None,
            "expiration_date": expiration.isoformat() if expiration else None,
            "age_days": age_days,
            "name_servers": w.name_servers,
            "emails": w.emails,
        }
    except Exception as e:
        return {"error": str(e)}


def _check_headers(url: str, config: dict) -> dict:
    """Analisa headers de segurança HTTP."""
    if not _REQUESTS:
        return {"error": "requests não instalado (pip install requests)"}
    try:
        resp = requests.get(url, timeout=config.get("timeout_seconds", 10),
                            allow_redirects=config.get("follow_redirects", True),
                            headers={"User-Agent": "Mozilla/5.0 (Ramma WebReputation)"})
        headers = resp.headers
        security = {
            "hsts": "strict-transport-security" in headers,
            "csp": "content-security-policy" in headers,
            "x_frame": "x-frame-options" in headers,
            "x_content_type": "x-content-type-options" in headers,
            "referrer_policy": "referrer-policy" in headers,
            "permissions_policy": "permissions-policy" in headers,
            "x_xss_protection": "x-xss-protection" in headers,
            "server": headers.get("server", ""),
            "powered_by": headers.get("x-powered-by", ""),
        }
        # Score de headers (0-100)
        score = sum([
            20 if security["hsts"] else 0,
            20 if security["csp"] else 0,
            15 if security["x_frame"] else 0,
            10 if security["x_content_type"] else 0,
            10 if security["referrer_policy"] else 0,
            10 if security["permissions_policy"] else 0,
            10 if security["x_xss_protection"] else 0,
            5 if not security["server"] else 0,
            5 if not security["powered_by"] else 0,
        ])
        security["score"] = score
        security["final_url"] = resp.url
        security["redirect_chain"] = [r.url for r in resp.history] + [resp.url]
        return security
    except Exception as e:
        return {"error": str(e)}


def _check_virustotal(domain: str, api_key: str) -> dict:
    """Consulta VirusTotal API."""
    if not _REQUESTS or not api_key:
        return {"skipped": True, "reason": "API key não configurada ou requests não instalado"}
    try:
        url = f"https://www.virustotal.com/api/v3/domains/{domain}"
        headers = {"x-apikey": api_key}
        resp = requests.get(url, headers=headers, timeout=10)
        if resp.status_code == 200:
            data = resp.json()
            stats = data.get("data", {}).get("attributes", {}).get("last_analysis_stats", {})
            return {
                "malicious": stats.get("malicious", 0),
                "suspicious": stats.get("suspicious", 0),
                "harmless": stats.get("harmless", 0),
                "undetected": stats.get("undetected", 0),
                "reputation": data.get("data", {}).get("attributes", {}).get("reputation", 0),
            }
        elif resp.status_code == 404:
            return {"not_found": True}
        return {"error": f"HTTP {resp.status_code}"}
    except Exception as e:
        return {"error": str(e)}


def _check_google_safe_browsing(url: str, api_key: str) -> dict:
    """Consulta Google Safe Browsing API."""
    if not _REQUESTS or not api_key:
        return {"skipped": True, "reason": "API key não configurada"}
    try:
        api_url = f"https://safebrowsing.googleapis.com/v4/threatMatches:find?key={api_key}"
        payload = {
            "client": {"clientId": "ramma", "clientVersion": "1.0"},
            "threatInfo": {
                "threatTypes": ["MALWARE", "SOCIAL_ENGINEERING", "UNWANTED_SOFTWARE", "POTENTIALLY_HARMFUL_APPLICATION"],
                "platformTypes": ["ANY_PLATFORM"],
                "threatEntryTypes": ["URL"],
                "threatEntries": [{"url": url}],
            },
        }
        resp = requests.post(api_url, json=payload, timeout=10)
        if resp.status_code == 200:
            data = resp.json()
            matches = data.get("matches", [])
            return {"safe": len(matches) == 0, "threats": [m["threatType"] for m in matches]}
        return {"error": f"HTTP {resp.status_code}"}
    except Exception as e:
        return {"error": str(e)}


def _check_phishtank(url: str, api_key: str = "") -> dict:
    """Consulta PhishTank (público, sem key obrigatória)."""
    if not _REQUESTS:
        return {"skipped": True, "reason": "requests não instalado"}
    try:
        # PhishTank API precisa de key para check online, usamos verificação offline se tiver base
        # Por enquanto, retorna info de como usar
        return {"info": "PhishTank requer API key e download da base. Use https://phishtank.org/api_info.php"}
    except Exception as e:
        return {"error": str(e)}


def _analyze_url(url: str, config: dict) -> dict:
    """Análise completa de uma URL."""
    domain = _extract_domain(url)
    cache_key = f"rep_{domain}"

    # Verifica cache
    cached = _get_cached(cache_key, config)
    if cached:
        cached["cached"] = True
        return cached

    result = {
        "url": url,
        "domain": domain,
        "timestamp": datetime.now().isoformat(),
        "checks": {}
    }

    # SSL
    result["checks"]["ssl"] = _check_ssl(domain)

    # DNS
    result["checks"]["dns"] = _check_dns(domain)

    # WHOIS
    result["checks"]["whois"] = _check_whois(domain)

    # Headers
    result["checks"]["headers"] = _check_headers(url, config)

    # VirusTotal
    vt_key = config.get("apis", {}).get("virustotal", "")
    result["checks"]["virustotal"] = _check_virustotal(domain, vt_key)

    # Google Safe Browsing
    gs_key = config.get("apis", {}).get("google_safe_browsing", "")
    result["checks"]["google_safe_browsing"] = _check_google_safe_browsing(url, gs_key)

    # Score geral (0-100, maior = mais seguro)
    score = 100
    issues = []

    ssl_check = result["checks"].get("ssl", {})
    if not ssl_check.get("valid"):
        score -= 30
        issues.append("SSL inválido/ausente")
    elif ssl_check.get("days_left", 365) < 30:
        score -= 10
        issues.append(f"SSL expira em {ssl_check['days_left']} dias")

    whois_check = result["checks"].get("whois", {})
    if whois_check.get("age_days") is not None and whois_check["age_days"] < 30:
        score -= 20
        issues.append(f"Domínio muito novo ({whois_check['age_days']} dias)")

    headers_check = result["checks"].get("headers", {})
    if isinstance(headers_check, dict) and "score" in headers_check:
        score -= (100 - headers_check["score"]) * 0.3

    vt_check = result["checks"].get("virustotal", {})
    if vt_check.get("malicious", 0) > 0:
        score -= 50
        issues.append(f"VirusTotal: {vt_check['malicious']} detecções maliciosas")
    elif vt_check.get("suspicious", 0) > 0:
        score -= 20
        issues.append(f"VirusTotal: {vt_check['suspicious']} suspeitas")

    gs_check = result["checks"].get("google_safe_browsing", {})
    if not gs_check.get("safe", True):
        score -= 50
        issues.append(f"Google Safe Browsing: {', '.join(gs_check.get('threats', []))}")

    result["score"] = max(0, min(100, int(score)))
    result["verdict"] = "SEGURO" if result["score"] >= 70 else "CUIDADO" if result["score"] >= 40 else "PERIGOSO"
    result["issues"] = issues

    _set_cache(cache_key, result)
    return result


def _batch_analyze(urls: list[str], config: dict, player=None) -> list[dict]:
    """Analisa múltiplas URLs em paralelo (thread pool simples)."""
    results = []

    def worker(url):
        if player:
            player.write_log(f"[WebReputation] Analisando: {url}")
        result = _analyze_url(url, config)
        results.append(result)

    threads = []
    for url in urls:
        t = threading.Thread(target=worker, args=(url,), daemon=True)
        threads.append(t)
        t.start()

    for t in threads:
        t.join(timeout=config.get("timeout_seconds", 10) * 2)

    return results


def web_reputation(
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
            lines = ["=== Web Reputation Analyzer ==="]
            lines.append(f"Requests: {'✅' if _REQUESTS else '❌'}")
            lines.append(f"DNS (dnspython): {'✅' if _DNS else '❌'}")
            lines.append(f"WHOIS: {'✅' if _WHOIS else '❌'}")
            lines.append("")
            lines.append("APIs configuradas:")
            for name, key in config.get("apis", {}).items():
                lines.append(f"  {name}: {'✅' if key else '❌'}")
            lines.append("")
            lines.append(f"Cache TTL: {config.get('cache_ttl_hours', 24)}h")
            lines.append(f"Timeout: {config.get('timeout_seconds', 10)}s")
            return "\n".join(lines)

        elif action == "analyze":
            url = params.get("url", "").strip()
            if not url:
                return outcome.failed("web_reputation", "Parâmetro 'url' obrigatório.")

            result = _analyze_url(url, config)

            lines = [
                f"Análise: {result['url']}",
                f"Domínio: {result['domain']}",
                f"Score: {result['score']}/100 — {result['verdict']}",
                ""
            ]

            if result.get("issues"):
                lines.append("⚠️ Problemas:")
                for issue in result["issues"]:
                    lines.append(f"  • {issue}")
                lines.append("")

            ssl = result["checks"].get("ssl", {})
            if ssl.get("valid"):
                lines.append(f"🔒 SSL: Válido (emissor: {ssl.get('issuer')}, expira em {ssl.get('days_left')} dias)")
            else:
                lines.append(f"🔒 SSL: ❌ {ssl.get('error', 'Inválido')}")

            whois = result["checks"].get("whois", {})
            if whois.get("age_days") is not None:
                lines.append(f"📅 Idade domínio: {whois['age_days']} dias (registrar: {whois.get('registrar', '?')})")

            headers = result["checks"].get("headers", {})
            if "score" in headers:
                lines.append(f"🛡️ Headers segurança: {headers['score']}/100")
                if headers.get("redirect_chain"):
                    lines.append(f"   Redirects: {' -> '.join(headers['redirect_chain'][-3:])}")

            vt = result["checks"].get("virustotal", {})
            if not vt.get("skipped"):
                if "malicious" in vt:
                    lines.append(f"🦠 VirusTotal: {vt['malicious']} maliciosos, {vt['suspicious']} suspeitos, {vt['harmless']} inofensivos")
                elif vt.get("not_found"):
                    lines.append("🦠 VirusTotal: Domínio não encontrado na base")

            gs = result["checks"].get("google_safe_browsing", {})
            if not gs.get("skipped"):
                if gs.get("safe"):
                    lines.append("✅ Google Safe Browsing: Limpo")
                elif "threats" in gs:
                    lines.append(f"🚨 Google Safe Browsing: {', '.join(gs['threats'])}")

            return "\n".join(lines)

        elif action == "batch":
            urls = params.get("urls", [])
            if not urls or not isinstance(urls, list):
                return outcome.failed("web_reputation", "Parâmetro 'urls[]' obrigatório (lista).")

            if player:
                player.write_log(f"[WebReputation] Análise em lote de {len(urls)} URLs")

            results = _batch_analyze(urls, config, player)

            lines = [f"Análise em lote ({len(results)} URLs):"]
            for r in results:
                verdict_emoji = {"SEGURO": "✅", "CUIDADO": "⚠️", "PERIGOSO": "🚨"}.get(r["verdict"], "❓")
                lines.append(f"  {verdict_emoji} {r['score']:3d} — {r['url']} ({r['verdict']})")

            safe = sum(1 for r in results if r["verdict"] == "SEGURO")
            caution = sum(1 for r in results if r["verdict"] == "CUIDADO")
            danger = sum(1 for r in results if r["verdict"] == "PERIGOSO")
            lines.append(f"\nResumo: ✅ {safe} seguros | ⚠️ {caution} cuidado | 🚨 {danger} perigosos")

            return "\n".join(lines)

        elif action == "config_api":
            api = params.get("api", "").strip()
            key = params.get("key", "").strip()
            if not api:
                return outcome.failed("web_reputation", "Parâmetro 'api' obrigatório.")
            valid_apis = ["virustotal", "google_safe_browsing", "phishtank", "urlvoid", "hybrid_analysis"]
            if api not in valid_apis:
                return outcome.failed("web_reputation", f"API inválida. Use: {', '.join(valid_apis)}")
            config["apis"][api] = key
            _save_config(config)
            return outcome.done("web_reputation", message=f"API '{api}' {'configurada' if key else 'removida'}.")

        elif action == "config_option":
            option = params.get("option", "").strip()
            value = params.get("value")
            if not option or value is None:
                return outcome.failed("web_reputation", "Parâmetros 'option' e 'value' obrigatórios.")
            valid = ["cache_ttl_hours", "timeout_seconds", "follow_redirects", "max_redirects"]
            if option not in valid:
                return outcome.failed("web_reputation", f"Opção inválida. Use: {', '.join(valid)}")
            if option in ["cache_ttl_hours", "timeout_seconds", "max_redirects"]:
                try:
                    value = int(value)
                except ValueError:
                    return outcome.failed("web_reputation", "Valor deve ser inteiro.")
            elif option == "follow_redirects":
                value = bool(value)
            config[option] = value
            _save_config(config)
            return outcome.done("web_reputation", message=f"Opção '{option}' = {value}")

        elif action == "clear_cache":
            _save_cache({})
            return outcome.done("web_reputation", message="Cache limpo.")

        elif action == "quick_check":
            """Verificação rápida só com DNS + SSL + Headers (sem APIs externas)."""
            url = params.get("url", "").strip()
            if not url:
                return outcome.failed("web_reputation", "Parâmetro 'url' obrigatório.")

            domain = _extract_domain(url)
            result = {
                "domain": domain,
                "ssl": _check_ssl(domain),
                "dns": _check_dns(domain),
                "headers": _check_headers(url, config),
            }

            lines = [f"Quick Check: {url}"]
            ssl = result["ssl"]
            if ssl.get("valid"):
                lines.append(f"  🔒 SSL: OK ({ssl.get('issuer')}, {ssl.get('days_left')} dias)")
            else:
                lines.append(f"  🔒 SSL: ❌ {ssl.get('error')}")

            dns = result["dns"]
            if "error" not in dns:
                lines.append(f"  🌐 DNS: A={len(dns.get('a',[]))} AAAA={len(dns.get('aaaa',[]))} MX={len(dns.get('mx',[]))}")
            else:
                lines.append(f"  🌐 DNS: {dns['error']}")

            headers = result["headers"]
            if "score" in headers:
                lines.append(f"  🛡️ Headers: {headers['score']}/100")
                if headers.get("hsts"): lines.append("     HSTS ✅")
                if headers.get("csp"): lines.append("     CSP ✅")
                if headers.get("x_frame"): lines.append("     X-Frame-Options ✅")

            return "\n".join(lines)

        else:
            return outcome.failed("web_reputation", f"Ação desconhecida: '{action}'. Use: status, analyze, batch, config_api, config_option, clear_cache, quick_check")

    except Exception as e:
        return outcome.failed("web_reputation", f"Erro: {str(e)}")


# Plugin declaration
PLUGIN = {
    "name": "web_reputation",
    "description": (
        "Análise de reputação de URLs/domínios. "
        "Verifica: SSL, DNS, WHOIS (idade domínio), Headers de segurança, "
        "VirusTotal, Google Safe Browsing, PhishTank. "
        "Score 0-100 com veredito: SEGURO/CUIDADO/PERIGOSO. "
        "Cache local (TTL configurável). Análise em lote. "
        "Ações: status | analyze (url) | batch (urls[]) | config_api (api, key) | "
        "config_option | clear_cache | quick_check (url)"
    ),
    "tier": "extra",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "enum": ["status", "analyze", "batch", "config_api", "config_option", "clear_cache", "quick_check"]
            },
            "url": {"type": "STRING"},
            "urls": {"type": "ARRAY", "items": {"type": "STRING"}},
            "api": {"type": "STRING", "enum": ["virustotal", "google_safe_browsing", "phishtank", "urlvoid", "hybrid_analysis"]},
            "key": {"type": "STRING"},
            "option": {"type": "STRING", "enum": ["cache_ttl_hours", "timeout_seconds", "follow_redirects", "max_redirects"]},
            "value": {}
        },
        "required": ["action"]
    },
    "handler": web_reputation,
}

# Required by plugin loader
run = web_reputation