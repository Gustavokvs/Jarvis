# pyright: reportCallIssue=false, reportArgumentType=false, reportOptionalMemberAccess=false
# pyright: reportAttributeAccessIssue=false, reportOptionalSubscript=false, reportOptionalCall=false
import os
import sys
from core import outcome
from core.lazyimport import installed

_PYCAW = installed("pycaw")

def mudar_volume(
    parameters: dict,
    response=None,
    player=None,
    session_memory=None,
) -> str:
    params = parameters or {}
    alvo = params.get("alvo", "").strip().lower()
    volume = params.get("volume", 50)

    if not alvo:
        return outcome.failed("mudar_volume", "O alvo (nome do app, 'sistema' ou 'proprio') não foi fornecido.")

    if sys.platform != "win32":
        return outcome.failed("mudar_volume", "Esta ferramenta funciona apenas no Windows.")

    if not _PYCAW:
        return outcome.failed(
            "mudar_volume",
            "A biblioteca pycaw não está instalada. Rode no terminal: pip install pycaw comtypes"
        )

    target_volume = max(0.0, min(1.0, volume / 100.0))

    # Check if it's the AI's own volume (uses internal TTS volume, works anytime)
    sinonimos_ia = ["proprio", "próprio", "seu", "sua", "você", "voce", "ia", "mim", "mesma", "ramma", "heloisa", "heloísa", "assistente"]
    is_propria_ia = any(sinonimo in alvo for sinonimo in sinonimos_ia)

    if is_propria_ia:
        # Set internal TTS volume - works even when AI is quiet
        # This is stored in main.py's _tts_volume and passed to PipelineEngine/Live playback
        try:
            # Try to access main.py's JarvisLive instance to set _tts_volume
            # We'll use a global-like approach via config or direct access
            from memory.config_manager import save_tts_volume
            save_tts_volume(target_volume)
            print(f"[Volume] 🔊 Volume interno da IA (TTS) ajustado para {volume}%")
            return outcome.done("mudar_volume", message=f"Volume da voz da IA ajustado para {volume}%.")
        except Exception as e:
            return outcome.failed("mudar_volume", f"Erro ao salvar volume da IA: {e}")

    # ==========================================
    # VOLUME DO SISTEMA OU DE OUTRO APP (usa pycaw - precisa de sessão ativa)
    # ==========================================

    # Run COM operations in a separate thread with timeout to prevent hangs
    import threading
    import queue

    result_queue = queue.Queue()

    def _do_volume_change():
        try:
            import comtypes
            comtypes.CoInitialize()

            try:
                from pycaw.pycaw import AudioUtilities, ISimpleAudioVolume, IAudioEndpointVolume
                from ctypes import cast, POINTER

                # 1. VOLUME GERAL DO SISTEMA
                palavras_sistema = ["tudo", "sistema", "geral", "master", "pc", "computador", "windows"]
                is_sistema = any(palavra in alvo for palavra in palavras_sistema)

                if is_sistema:
                    from pycaw.pycaw import IMMDeviceEnumerator
                    from pycaw.constants import CLSID_MMDeviceEnumerator

                    enumerator = comtypes.CoCreateInstance(
                        CLSID_MMDeviceEnumerator,
                        IMMDeviceEnumerator,
                        comtypes.CLSCTX_ALL
                    )

                    speakers = enumerator.GetDefaultAudioEndpoint(0, 1)
                    interface = speakers.Activate(IAudioEndpointVolume._iid_, comtypes.CLSCTX_ALL, None)
                    volume_master = cast(interface, POINTER(IAudioEndpointVolume))
                    volume_master.SetMasterVolumeLevelScalar(target_volume, None)

                    result_queue.put(("success", f"Volume geral do sistema ajustado para {volume}%."))
                    return

                # 2. VOLUME DE OUTRO APLICATIVO
                sessions = AudioUtilities.GetAllSessions()
                encontrou_app = False

                for session in sessions:
                    process = session.Process
                    if not process:
                        continue

                    nome_processo = process.name().lower() if process.name() else ""

                    nome_exibicao = ""
                    try:
                        nome_exibicao = session._ctl.GetDisplayName().lower()
                    except Exception:
                        pass

                    is_app_alvo = (alvo in nome_processo) or (alvo in nome_exibicao)

                    if is_app_alvo:
                        volume_interface = session._ctl.QueryInterface(ISimpleAudioVolume)
                        volume_interface.SetMasterVolume(target_volume, None)
                        encontrou_app = True

                        nome_sucesso = nome_exibicao or nome_processo
                        print(f"[Volume] 🔊 {nome_sucesso} alterado para {volume}%")

                if encontrou_app:
                    result_queue.put(("success", f"Volume ajustado para {volume}%."))
                else:
                    result_queue.put(("failed", f"Não encontrei áudio ativo para '{alvo}'. O app precisa estar emitindo som no momento."))

            finally:
                try:
                    comtypes.CoUninitialize()
                except Exception:
                    pass

        except Exception as e:
            result_queue.put(("error", f"Erro inesperado: {e}"))

    # Run with timeout
    thread = threading.Thread(target=_do_volume_change, daemon=True)
    thread.start()
    thread.join(timeout=5.0)  # 5 second timeout

    if thread.is_alive():
        return outcome.failed("mudar_volume", "Timeout ao ajustar volume (operção COM travou).")

    try:
        status, msg = result_queue.get_nowait()
        if status == "success":
            return outcome.done("mudar_volume", message=msg)
        else:
            return outcome.failed("mudar_volume", msg)
    except queue.Empty:
        return outcome.failed("mudar_volume", "Erro interno: sem resultado da thread de volume.")

# ── Declaração da Ferramenta para a IA ──────────────
TOOL = {
    "name": "mudar_volume",
    "description": (
        "Altera o volume do sistema inteiro, de um aplicativo específico ou o SEU PRÓPRIO volume no Windows. "
        "Use alvo='sistema' para o volume geral do PC. Use alvo='proprio' SEMPRE que o usuário mandar alterar o "
        "seu volume (ex: 'abaixe sua voz', 'aumente o volume da Heloisa'). Para outros apps, use o nome (ex: 'spotify', 'discord', 'chrome'). "
        "O aplicativo alvo precisa estar emitindo som para funcionar."
    ),
    "tier": "core",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "alvo": {
                "type": "STRING",
                "description": "O que alterar: 'sistema', 'proprio' (para a sua própria voz), ou nome do aplicativo (ex: 'discord')."
            },
            "volume": {
                "type": "INTEGER",
                "description": "Nível do volume desejado de 0 a 100."
            }
        },
        "required": ["alvo", "volume"]
    },
    "handler": mudar_volume,
}