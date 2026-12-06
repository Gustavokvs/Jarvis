# pyright: reportCallIssue=false, reportArgumentType=false, reportOptionalMemberAccess=false
# pyright: reportAttributeAccessIssue=false, reportOptionalSubscript=false, reportOptionalCall=false
"""
Geração de Imagens por IA (Ideia #14) - Plugin
Suporta: DALL-E 3 (OpenAI), Stable Diffusion (local/Automatic1111/ComfyUI),
Midjourney (via Discord bot), Replicate, Hugging Face.
"""
import asyncio
import base64
import json
import os
import threading
import time
from pathlib import Path
from core import outcome

try:
    import aiohttp
    _AIOHTTP = True
except ImportError:
    _AIOHTTP = False

try:
    import openai
    _OPENAI = True
except ImportError:
    _OPENAI = False

try:
    import requests
    _REQUESTS = True
except ImportError:
    _REQUESTS = False


def _get_config_path():
    import sys
    from pathlib import Path
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent / "config" / "image_generation.json"
    return Path(__file__).resolve().parent.parent / "config" / "image_generation.json"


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
        "default_provider": "openai",
        "save_folder": "~/Pictures/AI_Generated",
        "openai": {
            "api_key": "",
            "model": "dall-e-3",
            "size": "1024x1024",
            "quality": "hd",
            "style": "vivid",
        },
        "stable_diffusion": {
            "url": "http://127.0.0.1:7860",  # Automatic1111/ComfyUI
            "api_type": "automatic1111",  # ou "comfyui"
        },
        "replicate": {
            "api_token": "",
            "model": "stability-ai/sdxl:39ed52f2a78e934b3ba6e2a89f5b1c712de7dfea535525255b1aa35c5565e08b",
        },
        "huggingface": {
            "api_token": "",
            "model": "stabilityai/stable-diffusion-xl-base-1.0",
        },
        "midjourney": {
            "discord_token": "",
            "channel_id": "",
            "guild_id": "",
        },
    }


def _expand_path(path_str: str) -> Path:
    return Path(os.path.expanduser(path_str)).expanduser().resolve()


def _save_image(data: bytes, filename: str, config: dict) -> Path:
    """Salva imagem na pasta configurada."""
    folder = _expand_path(config.get("save_folder", "~/Pictures/AI_Generated"))
    folder.mkdir(parents=True, exist_ok=True)
    filepath = folder / filename
    # Evita sobrescrever
    counter = 1
    original = filepath
    while filepath.exists():
        stem = original.stem
        suffix = original.suffix
        filepath = folder / f"{stem}_{counter}{suffix}"
        counter += 1
    filepath.write_bytes(data)
    return filepath


async def _generate_openai(prompt: str, config: dict, **kwargs) -> dict:
    """Gera imagem via OpenAI DALL-E."""
    if not _OPENAI:
        return {"success": False, "error": "openai não instalado (pip install openai)"}

    api_key = config.get("openai", {}).get("api_key", "") or os.getenv("OPENAI_API_KEY")
    if not api_key:
        return {"success": False, "error": "OpenAI API key não configurada"}

    client = openai.AsyncOpenAI(api_key=api_key)
    model = config.get("openai", {}).get("model", "dall-e-3")
    size = kwargs.get("size", config.get("openai", {}).get("size", "1024x1024"))
    quality = kwargs.get("quality", config.get("openai", {}).get("quality", "hd"))
    style = kwargs.get("style", config.get("openai", {}).get("style", "vivid"))
    n = kwargs.get("n", 1)

    try:
        response = await client.images.generate(
            model=model,
            prompt=prompt,
            size=size,
            quality=quality,
            style=style,
            n=n,
            response_format="b64_json",
        )
        images = []
        for img in response.data:
            if img.b64_json:
                images.append(base64.b64decode(img.b64_json))
        return {"success": True, "images": images, "provider": "openai", "model": model}
    except Exception as e:
        return {"success": False, "error": str(e)}


async def _generate_stable_diffusion(prompt: str, config: dict, **kwargs) -> dict:
    """Gera imagem via Stable Diffusion (Automatic1111 ou ComfyUI)."""
    if not _AIOHTTP:
        return {"success": False, "error": "aiohttp não instalado (pip install aiohttp)"}

    sd_config = config.get("stable_diffusion", {})
    base_url = sd_config.get("url", "http://127.0.0.1:7860").rstrip("/")
    api_type = sd_config.get("api_type", "automatic1111")

    try:
        async with aiohttp.ClientSession() as session:
            if api_type == "automatic1111":
                # Automatic1111 WebUI API
                payload = {
                    "prompt": prompt,
                    "negative_prompt": kwargs.get("negative_prompt", ""),
                    "steps": kwargs.get("steps", 20),
                    "sampler_name": kwargs.get("sampler", "DPM++ 2M Karras"),
                    "cfg_scale": kwargs.get("cfg_scale", 7),
                    "width": kwargs.get("width", 1024),
                    "height": kwargs.get("height", 1024),
                    "batch_size": kwargs.get("n", 1),
                    "restore_faces": kwargs.get("restore_faces", False),
                    "enable_hr": kwargs.get("hires_fix", False),
                }
                async with session.post(f"{base_url}/sdapi/v1/txt2img", json=payload) as resp:
                    if resp.status != 200:
                        return {"success": False, "error": f"HTTP {resp.status}"}
                    data = await resp.json()
                    images = []
                    for b64_img in data.get("images", []):
                        images.append(base64.b64decode(b64_img))
                    return {"success": True, "images": images, "provider": "stable_diffusion", "model": "auto1111"}

            elif api_type == "comfyui":
                # ComfyUI API (mais complexo, precisa de workflow)
                # Implementação simplificada - requer workflow JSON
                return {"success": False, "error": "ComfyUI requer workflow personalizado. Use Automatic1111 ou implemente workflow."}
            else:
                return {"success": False, "error": f"Unknown api_type: {api_type}"}

    except Exception as e:
        return {"success": False, "error": str(e)}


async def _generate_replicate(prompt: str, config: dict, **kwargs) -> dict:
    """Gera imagem via Replicate API."""
    if not _AIOHTTP:
        return {"success": False, "error": "aiohttp não instalado"}

    token = config.get("replicate", {}).get("api_token", "") or os.getenv("REPLICATE_API_TOKEN")
    if not token:
        return {"success": False, "error": "Replicate API token não configurado"}

    model = config.get("replicate", {}).get("model", "stability-ai/sdxl")
    try:
        async with aiohttp.ClientSession() as session:
            headers = {"Authorization": f"Token {token}", "Content-Type": "application/json"}
            payload = {
                "version": model.split(":")[-1] if ":" in model else "latest",
                "input": {
                    "prompt": prompt,
                    "negative_prompt": kwargs.get("negative_prompt", ""),
                    "width": kwargs.get("width", 1024),
                    "height": kwargs.get("height", 1024),
                    "num_outputs": kwargs.get("n", 1),
                    "guidance_scale": kwargs.get("cfg_scale", 7),
                    "num_inference_steps": kwargs.get("steps", 20),
                }
            }
            async with session.post("https://api.replicate.com/v1/predictions", headers=headers, json=payload) as resp:
                if resp.status != 201:
                    return {"success": False, "error": f"HTTP {resp.status}"}
                prediction = await resp.json()
                prediction_id = prediction["id"]

                # Poll até completar
                while True:
                    await asyncio.sleep(2)
                    async with session.get(f"https://api.replicate.com/v1/predictions/{prediction_id}", headers=headers) as r:
                        status_data = await r.json()
                        if status_data["status"] == "succeeded":
                            output_urls = status_data.get("output", [])
                            images = []
                            for url in output_urls:
                                async with session.get(url) as img_resp:
                                    images.append(await img_resp.read())
                            return {"success": True, "images": images, "provider": "replicate", "model": model}
                        elif status_data["status"] == "failed":
                            return {"success": False, "error": status_data.get("error", "Falha na geração")}
    except Exception as e:
        return {"success": False, "error": str(e)}


async def _generate_huggingface(prompt: str, config: dict, **kwargs) -> dict:
    """Gera imagem via Hugging Face Inference API."""
    if not _AIOHTTP:
        return {"success": False, "error": "aiohttp não instalado"}

    token = config.get("huggingface", {}).get("api_token", "") or os.getenv("HF_API_TOKEN")
    if not token:
        return {"success": False, "error": "Hugging Face API token não configurado"}

    model = config.get("huggingface", {}).get("model", "stabilityai/stable-diffusion-xl-base-1.0")
    try:
        async with aiohttp.ClientSession() as session:
            headers = {"Authorization": f"Bearer {token}"}
            payload = {
                "inputs": prompt,
                "parameters": {
                    "negative_prompt": kwargs.get("negative_prompt", ""),
                    "width": kwargs.get("width", 1024),
                    "height": kwargs.get("height", 1024),
                    "num_inference_steps": kwargs.get("steps", 20),
                    "guidance_scale": kwargs.get("cfg_scale", 7),
                }
            }
            async with session.post(f"https://api-inference.huggingface.co/models/{model}", headers=headers, json=payload) as resp:
                if resp.status == 200:
                    image_bytes = await resp.read()
                    return {"success": True, "images": [image_bytes], "provider": "huggingface", "model": model}
                elif resp.status == 503:
                    # Modelo carregando, tenta novamente
                    await asyncio.sleep(10)
                    async with session.post(f"https://api-inference.huggingface.co/models/{model}", headers=headers, json=payload) as r2:
                        if r2.status == 200:
                            return {"success": True, "images": [await r2.read()], "provider": "huggingface", "model": model}
                        return {"success": False, "error": f"Modelo indisponível: {await r2.text()}"}
                return {"success": False, "error": f"HTTP {resp.status}: {await resp.text()}"}
    except Exception as e:
        return {"success": False, "error": str(e)}


def _generate_midjourney(prompt: str, config: dict, **kwargs) -> dict:
    """Envia prompt para Midjourney via Discord (requer bot token)."""
    # Midjourney não tem API oficial. Implementação requer:
    # 1. Bot Discord com permissão no servidor do Midjourney
    # 2. Interação com slash command /imagine
    # 3. Captura de resultado via webhook ou monitoramento de mensagens
    return {
        "success": False,
        "error": "Midjourney não tem API oficial. Use Discord bot personalizado ou migre para DALL-E/SD/Replicate."
    }


def _run_generation(prompt: str, provider: str, config: dict, player=None, **kwargs) -> dict:
    """Executa geração síncrona (wrapper para async)."""
    if player:
        player.write_log(f"[ImageGen] Gerando com {provider}: {prompt[:50]}...")

    generators = {
        "openai": _generate_openai,
        "stable_diffusion": _generate_stable_diffusion,
        "replicate": _generate_replicate,
        "huggingface": _generate_huggingface,
        "midjourney": lambda p, c, **kw: _generate_midjourney(p, c, **kw),
    }

    if provider not in generators:
        return {"success": False, "error": f"Provider desconhecido: {provider}"}

    gen_func = generators[provider]
    if asyncio.iscoroutinefunction(gen_func):
        result = asyncio.run(gen_func(prompt, config, **kwargs))
    else:
        result = gen_func(prompt, config, **kwargs)

    if result.get("success") and result.get("images"):
        saved_files = []
        for i, img_bytes in enumerate(result["images"]):
            timestamp = time.strftime("%Y%m%d_%H%M%S")
            filename = f"{provider}_{timestamp}_{i+1}.png"
            filepath = _save_image(img_bytes, filename, config)
            saved_files.append(str(filepath))
        result["saved_files"] = saved_files
        if player:
            player.write_log(f"[ImageGen] ✅ {len(saved_files)} imagem(ns) salva(s) em {config.get('save_folder')}")

    return result


def image_generation(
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
            lines = ["=== Image Generation Status ==="]
            lines.append(f"Provider padrão: {config.get('default_provider', 'openai')}")
            lines.append(f"Pasta salvamento: {config.get('save_folder')}")
            lines.append("")
            lines.append("Providers disponíveis:")
            lines.append(f"  OpenAI DALL-E: {'✅' if _OPENAI else '❌'} - Key: {'✅' if config.get('openai',{}).get('api_key') or os.getenv('OPENAI_API_KEY') else '❌'}")
            lines.append(f"  Stable Diffusion: {'✅' if _AIOHTTP else '❌'} - URL: {config.get('stable_diffusion',{}).get('url','não configurado')}")
            lines.append(f"  Replicate: {'✅' if _AIOHTTP else '❌'} - Token: {'✅' if config.get('replicate',{}).get('api_token') or os.getenv('REPLICATE_API_TOKEN') else '❌'}")
            lines.append(f"  Hugging Face: {'✅' if _AIOHTTP else '❌'} - Token: {'✅' if config.get('huggingface',{}).get('api_token') or os.getenv('HF_API_TOKEN') else '❌'}")
            lines.append(f"  Midjourney: ⚠️ Sem API oficial")
            return "\n".join(lines)

        elif action == "generate":
            prompt = params.get("prompt", "").strip()
            if not prompt:
                return outcome.failed("image_generation", "Parâmetro 'prompt' obrigatório.")

            provider = params.get("provider", config.get("default_provider", "openai")).lower()
            n = params.get("n", 1)

            # Parâmetros específicos
            kwargs = {
                "size": params.get("size"),
                "quality": params.get("quality"),
                "style": params.get("style"),
                "negative_prompt": params.get("negative_prompt", ""),
                "steps": params.get("steps"),
                "cfg_scale": params.get("cfg_scale"),
                "width": params.get("width"),
                "height": params.get("height"),
                "sampler": params.get("sampler"),
                "restore_faces": params.get("restore_faces", False),
                "hires_fix": params.get("hires_fix", False),
                "n": min(n, 4),  # Limite
            }
            # Remove None
            kwargs = {k: v for k, v in kwargs.items() if v is not None}

            # Executa em background se múltiplas ou provedor lento
            if n > 1 or provider in ["replicate", "huggingface", "stable_diffusion"]:
                def _bg_gen():
                    result = _run_generation(prompt, provider, config, player, **kwargs)
                    if player:
                        if result.get("success"):
                            player.write_log(f"[ImageGen] Concluído: {result.get('saved_files')}")
                        else:
                            player.write_log(f"[ImageGen] Erro: {result.get('error')}")

                threading.Thread(target=_bg_gen, daemon=True, name=f"img-gen-{provider}").start()
                return outcome.started("image_generation", message=f"Gerando {n} imagem(ns) com {provider} em background...")

            # Síncrono para 1 imagem OpenAI (rápido)
            result = _run_generation(prompt, provider, config, player, **kwargs)
            if result.get("success"):
                files = result.get("saved_files", [])
                return outcome.done("image_generation",
                    message=f"✅ Imagem gerada com {provider}\nSalva em: {files[0] if files else 'N/A'}",
                    result=result)
            return outcome.failed("image_generation", f"Falha: {result.get('error')}")

        elif action == "batch":
            prompts = params.get("prompts", [])
            if not prompts or not isinstance(prompts, list):
                return outcome.failed("image_generation", "Parâmetro 'prompts[]' obrigatório (lista).")

            provider = params.get("provider", config.get("default_provider", "openai")).lower()

            def _bg_batch():
                for i, prompt in enumerate(prompts):
                    if player:
                        player.write_log(f"[ImageGen] Batch {i+1}/{len(prompts)}: {prompt[:40]}...")
                    _run_generation(prompt, provider, config, player)
                    time.sleep(1)  # Rate limit básico

            threading.Thread(target=_bg_batch, daemon=True, name="img-gen-batch").start()
            return outcome.started("image_generation", message=f"Gerando {len(prompts)} imagens em lote com {provider}...")

        elif action == "config_provider":
            provider = params.get("provider", "").lower().strip()
            if not provider:
                return outcome.failed("image_generation", "Parâmetro 'provider' obrigatório.")
            valid = ["openai", "stable_diffusion", "replicate", "huggingface", "midjourney"]
            if provider not in valid:
                return outcome.failed("image_generation", f"Provider inválido. Use: {', '.join(valid)}")

            # Atualiza config do provider
            if provider == "openai":
                for key in ["api_key", "model", "size", "quality", "style"]:
                    if key in params:
                        config["openai"][key] = params[key]
            elif provider == "stable_diffusion":
                for key in ["url", "api_type"]:
                    if key in params:
                        config["stable_diffusion"][key] = params[key]
            elif provider == "replicate":
                for key in ["api_token", "model"]:
                    if key in params:
                        config["replicate"][key] = params[key]
            elif provider == "huggingface":
                for key in ["api_token", "model"]:
                    if key in params:
                        config["huggingface"][key] = params[key]
            elif provider == "midjourney":
                for key in ["discord_token", "channel_id", "guild_id"]:
                    if key in params:
                        config["midjourney"][key] = params[key]

            _save_config(config)
            return outcome.done("image_generation", message=f"Provider '{provider}' configurado.")

        elif action == "config_default":
            provider = params.get("provider", "").lower().strip()
            if not provider:
                return outcome.failed("image_generation", "Parâmetro 'provider' obrigatório.")
            config["default_provider"] = provider
            _save_config(config)
            return outcome.done("image_generation", message=f"Provider padrão: {provider}")

        elif action == "config_folder":
            folder = params.get("folder", "").strip()
            if not folder:
                return outcome.failed("image_generation", "Parâmetro 'folder' obrigatório.")
            config["save_folder"] = folder
            _save_config(config)
            _expand_path(folder).mkdir(parents=True, exist_ok=True)
            return outcome.done("image_generation", message=f"Pasta de salvamento: {folder}")

        elif action == "open_folder":
            folder = _expand_path(config.get("save_folder", "~/Pictures/AI_Generated"))
            if not folder.exists():
                folder.mkdir(parents=True, exist_ok=True)
            import subprocess
            subprocess.Popen(f'explorer "{folder}"', shell=True)
            return outcome.done("image_generation", message=f"Pasta aberta: {folder}")

        else:
            return outcome.failed("image_generation", f"Ação desconhecida: '{action}'. Use: status, generate, batch, config_provider, config_default, config_folder, open_folder")

    except Exception as e:
        return outcome.failed("image_generation", f"Erro: {str(e)}")


# Plugin declaration
PLUGIN = {
    "name": "image_generation",
    "description": (
        "Geração de imagens por IA. Providers: OpenAI DALL-E 3, Stable Diffusion (Automatic1111/ComfyUI local), "
        "Replicate, Hugging Face, Midjourney (via Discord bot - limitado). "
        "Salva automaticamente em pasta configurada. Suporte a batch. "
        "Ações: status | generate (prompt, provider?, n?, size?, quality?, style?, negative_prompt?, steps?, cfg_scale?, width?, height?, sampler?, restore_faces?, hires_fix?) | "
        "batch (prompts[], provider?) | config_provider (provider, api_key?, model?, ...) | "
        "config_default (provider) | config_folder (folder) | open_folder"
    ),
    "tier": "extra",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "enum": ["status", "generate", "batch", "config_provider", "config_default", "config_folder", "open_folder"]
            },
            "prompt": {"type": "STRING"},
            "provider": {"type": "STRING", "enum": ["openai", "stable_diffusion", "replicate", "huggingface", "midjourney"]},
            "n": {"type": "INTEGER", "default": 1, "minimum": 1, "maximum": 4},
            "size": {"type": "STRING", "enum": ["256x256", "512x512", "1024x1024", "1792x1024", "1024x1792"]},
            "quality": {"type": "STRING", "enum": ["standard", "hd"]},
            "style": {"type": "STRING", "enum": ["vivid", "natural"]},
            "negative_prompt": {"type": "STRING"},
            "steps": {"type": "INTEGER"},
            "cfg_scale": {"type": "NUMBER"},
            "width": {"type": "INTEGER"},
            "height": {"type": "INTEGER"},
            "sampler": {"type": "STRING"},
            "restore_faces": {"type": "BOOLEAN"},
            "hires_fix": {"type": "BOOLEAN"},
            "prompts": {"type": "ARRAY", "items": {"type": "STRING"}},
            "folder": {"type": "STRING"}
        },
        "required": ["action"]
    },
    "handler": image_generation,
}

# Required by plugin loader
run = image_generation