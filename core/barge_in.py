# pyright: reportCallIssue=false, reportArgumentType=false, reportOptionalMemberAccess=false
# pyright: reportAttributeAccessIssue=false, reportOptionalSubscript=false, reportOptionalCall=false
"""
Barge-In Detector — Interrupção por voz em tempo real durante TTS.

Permite ao usuário cortar a fala do assistente simplesmente falando.
Usa WebRTC VAD (leve, C, roda em CPU) + energy threshold.
Zero dependências de nuvem, 100% local.
"""

from __future__ import annotations

import threading
import time
import numpy as np
from dataclasses import dataclass
from typing import Optional, Callable
from pathlib import Path

try:
    import sounddevice as sd
    import webrtcvad
    _AVAILABLE = True
except Exception:
    _AVAILABLE = False
    sd = None  # type: ignore
    webrtcvad = None  # type: ignore


@dataclass
class BargeInConfig:
    """Configuração do detector de barge-in."""
    input_device: Optional[int] = None      # None = default
    sample_rate: int = 16000                # VAD requer 8k/16k/32k/48k
    frame_duration_ms: int = 30             # 10, 20 ou 30ms (VAD)
    vad_aggressiveness: int = 3             # 0-3 (3 = mais agressivo)
    speech_frames_threshold: int = 3        # frames consecutivos de fala p/ trigger
    silence_frames_reset: int = 10          # frames de silêncio p/ resetar contador
    energy_threshold: float = 0.01          # threshold RMS adicional (0-1)
    cooldown_seconds: float = 1.0           # cooldown após trigger


class BargeInDetector:
    """
    Detecta fala do usuário ENQUANTO TTS está tocando.

    Roda em thread separada com stream de áudio non-blocking.
    Emite evento via callback quando detecta interrupção.

    Dois modos:
    1. Standalone (default): Abre seu próprio stream de microfone via sounddevice.
    2. Shared mic mode: Recebe áudio via feed() do callback principal do microfone.
       Útil quando já há um stream aberto (ex: sessão Live) para evitar conflitos.
    """

    def __init__(
        self,
        config: Optional[BargeInConfig] = None,
        on_barge_in: Optional[Callable[[], None]] = None,
        logger: Optional[Callable[[str], None]] = None
    ):
        if not _AVAILABLE:
            raise RuntimeError(
                "Barge-in requer 'sounddevice' e 'webrtcvad'. "
                "Instale: pip install sounddevice webrtcvad"
            )

        self.config = config or BargeInConfig()
        self.on_barge_in = on_barge_in
        self.logger = logger or (lambda msg: print(f"[BargeIn] {msg}"))

        # Estado interno
        self._stream: Optional[sd.InputStream] = None
        self._vad = webrtcvad.Vad(self.config.vad_aggressiveness)
        self._speech_frames = 0
        self._silence_frames = 0
        self._triggered = threading.Event()
        self._running = False
        self._thread: Optional[threading.Thread] = None
        self._last_trigger = 0.0
        self._bytes_per_frame = int(self.config.sample_rate * self.config.frame_duration_ms / 1000) * 2  # 16-bit mono
        self._shared_mic_mode = False  # Quando True, usa feed() em vez de stream próprio

        # Stats para debug
        self.stats = {
            "total_frames": 0,
            "speech_frames": 0,
            "triggers": 0,
            "last_trigger_at": 0.0
        }

    def set_shared_mic_mode(self, enabled: bool) -> None:
        """Habilita/desabilita modo de microfone compartilhado.
        Quando habilitado, o detector não abre seu próprio stream e espera
        áudio ser entregue via feed() pelo callback principal do microfone."""
        self._shared_mic_mode = enabled

    def start(self) -> bool:
        """Inicia monitoramento. Retorna True se conseguiu abrir stream (ou se em shared mode)."""
        if self._running:
            return True

        if self._triggered.is_set():
            self._triggered.clear()

        # Em shared mic mode, não abre stream próprio - só marca como rodando
        if self._shared_mic_mode:
            self._running = True
            self.logger(f"Barge-in iniciado (shared mic mode, sr={self.config.sample_rate})")
            return True

        try:
            self._stream = sd.InputStream(
                device=self.config.input_device,
                samplerate=self.config.sample_rate,
                channels=1,
                dtype='int16',
                blocksize=int(self.config.sample_rate * self.config.frame_duration_ms / 1000),
                callback=self._audio_callback,
            )
            self._stream.start()
            self._running = True
            self.logger(f"Barge-in iniciado (device={self.config.input_device}, sr={self.config.sample_rate})")
            return True
        except Exception as e:
            self.logger(f"Falha ao iniciar barge-in: {e}")
            self._running = False
            return False

    def stop(self) -> None:
        """Para monitoramento e limpa recursos."""
        self._running = False
        if self._stream:
            try:
                self._stream.stop()
                self._stream.close()
            except Exception:
                pass
            self._stream = None
        self._triggered.clear()
        self._speech_frames = 0
        self._silence_frames = 0
        self.logger("Barge-in parado")

    def feed(self, indata: np.ndarray) -> None:
        """
        Recebe dados de áudio de fonte externa (ex: callback principal do microfone).
        Chamado da thread de áudio - deve ser rápido.
        Funciona mesmo se _running=False mas _shared_mic_mode=True.
        """
        # Quick check sem lock para hot path
        if not self._running and not self._shared_mic_mode:
            return

        # Converte para bytes (VAD espera bytes)
        audio_bytes = indata.tobytes()

        # Energy check rápido (RMS) - filtro barato antes do VAD
        rms = np.sqrt(np.mean(indata.astype(np.float32) ** 2)) / 32768.0  # normaliza 16-bit
        if rms < self.config.energy_threshold:
            self._silence_frames += 1
            if self._silence_frames >= self.config.silence_frames_reset:
                self._speech_frames = 0
            return

        # VAD frame a frame
        try:
            is_speech = self._vad.is_speech(audio_bytes, self.config.sample_rate)
        except Exception:
            is_speech = False

        self.stats["total_frames"] += 1

        if is_speech:
            self._speech_frames += 1
            self._silence_frames = 0
            self.stats["speech_frames"] += 1

            if self._speech_frames >= self.config.speech_frames_threshold:
                now = time.monotonic()
                if now - self._last_trigger > self.config.cooldown_seconds:
                    self._triggered.set()
                    self._last_trigger = now
                    self.stats["triggers"] += 1
                    self.stats["last_trigger_at"] = now
                    self.logger(f"Barge-in DETECTADO! (rms={rms:.4f}, speech_frames={self._speech_frames})")
                    if self.on_barge_in:
                        # Chama callback em thread separada para não bloquear audio callback
                        threading.Thread(target=self.on_barge_in, daemon=True).start()
        else:
            self._silence_frames += 1
            if self._silence_frames >= self.config.silence_frames_reset:
                self._speech_frames = 0

    def _audio_callback(self, indata: np.ndarray, frames: int, time_info, status) -> None:
        """Callback de áudio (roda em thread de áudio do sounddevice)."""
        if not self._running:
            return

        if status:
            self.logger(f"Stream status: {status}")

        # Converte para bytes (VAD espera bytes)
        audio_bytes = indata.tobytes()

        # Energy check rápido (RMS) - filtro barato antes do VAD
        rms = np.sqrt(np.mean(indata.astype(np.float32) ** 2)) / 32768.0  # normaliza 16-bit
        if rms < self.config.energy_threshold:
            self._silence_frames += 1
            if self._silence_frames >= self.config.silence_frames_reset:
                self._speech_frames = 0
            return

        # VAD frame a frame
        try:
            is_speech = self._vad.is_speech(audio_bytes, self.config.sample_rate)
        except Exception:
            is_speech = False

        self.stats["total_frames"] += 1

        if is_speech:
            self._speech_frames += 1
            self._silence_frames = 0
            self.stats["speech_frames"] += 1

            if self._speech_frames >= self.config.speech_frames_threshold:
                now = time.monotonic()
                if now - self._last_trigger > self.config.cooldown_seconds:
                    self._triggered.set()
                    self._last_trigger = now
                    self.stats["triggers"] += 1
                    self.stats["last_trigger_at"] = now
                    self.logger(f"Barge-in DETECTADO! (rms={rms:.4f}, speech_frames={self._speech_frames})")
                    if self.on_barge_in:
                        # Chama callback em thread separada para não bloquear audio callback
                        threading.Thread(target=self.on_barge_in, daemon=True).start()
        else:
            self._silence_frames += 1
            if self._silence_frames >= self.config.silence_frames_reset:
                self._speech_frames = 0

    @property
    def triggered(self) -> bool:
        """Verifica se houve interrupção (non-blocking)."""
        return self._triggered.is_set()

    def clear_trigger(self) -> None:
        """Limpa flag de trigger."""
        self._triggered.clear()

    def wait_for_trigger(self, timeout: Optional[float] = None) -> bool:
        """Bloqueia até detectar interrupção ou timeout."""
        return self._triggered.wait(timeout)

    def get_stats(self) -> dict:
        """Retorna estatísticas para debug."""
        return dict(self.stats)

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.stop()


class NullBargeInDetector:
    """Dummy detector quando dependências não estão disponíveis."""

    def __init__(self, *args, **kwargs):
        self._triggered = threading.Event()
        self.logger = kwargs.get('logger', lambda msg: None)
        self._running = False
        self._shared_mic_mode = False
        self.logger("Barge-in desabilitado (dependências não instaladas)")

    def set_shared_mic_mode(self, enabled: bool) -> None:
        self._shared_mic_mode = enabled

    def start(self) -> bool:
        self._running = True
        return False

    def stop(self) -> None:
        self._running = False
        pass

    @property
    def triggered(self) -> bool:
        return False

    def clear_trigger(self) -> None:
        pass

    def wait_for_trigger(self, timeout=None) -> bool:
        return False

    def get_stats(self) -> dict:
        return {"disabled": True}

    def feed(self, indata) -> None:
        pass

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass


def create_barge_in_detector(
    config: Optional[BargeInConfig] = None,
    on_barge_in: Optional[Callable[[], None]] = None,
    logger: Optional[Callable[[str], None]] = None
) -> BargeInDetector | NullBargeInDetector:
    """Factory que retorna detector real ou dummy conforme disponibilidade."""
    if _AVAILABLE:
        return BargeInDetector(config, on_barge_in, logger)
    return NullBargeInDetector(logger=logger)


# ── Test standalone ─────────────────────────────────────────────────────────────
if __name__ == "__main__":
    import sys

    def on_trigger():
        print(">>> INTERRUPÇÃO DETECTADA! <<<")

    print("Teste de Barge-In — fale durante 5 segundos...")
    print("Dependências:", "OK" if _AVAILABLE else "FALTANDO (pip install sounddevice webrtcvad)")

    if not _AVAILABLE:
        sys.exit(1)

    detector = create_barge_in_detector(on_barge_in=on_trigger)

    if detector.start():
        try:
            time.sleep(5)
        finally:
            detector.stop()
            print("Stats:", detector.get_stats())
    else:
        print("Falha ao iniciar. Verifique dispositivo de entrada.")
        print("Dispositivos disponíveis:")
        print(sd.query_devices())