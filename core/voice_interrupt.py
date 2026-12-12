# pyright: reportCallIssue=false, reportArgumentType=false, reportOptionalMemberAccess=false
# pyright: reportAttributeAccessIssue=false, reportOptionalSubscript=false, reportOptionalCall=false
"""
Voice Interruption System — allows user to interrupt assistant speech by speaking a specific phrase.

Two modes:
1. VAD-only (legacy): Any speech during TTS triggers interruption (requires webrtcvad)
2. Phrase-based (new): Records audio when speech detected, runs STT, checks for specific phrase like "Ramma, para de falar"

The phrase-based mode is more accurate and doesn't require webrtcvad.
"""
from __future__ import annotations

import asyncio
import threading
import time
import wave
import traceback
from dataclasses import dataclass, field
from pathlib import Path
from typing import AsyncIterator, Callable, Optional

# Lazy imports for heavy modules
from core.lazyimport import LazyModule, installed

_NUMPY = installed("numpy")
_SOUNDDEVICE = installed("sounddevice")

numpy = LazyModule("numpy") if _NUMPY else None
sounddevice = LazyModule("sounddevice") if _SOUNDDEVICE else None

# webrtcvad for VAD mode (optional)
try:
    import webrtcvad
    _VAD_AVAILABLE = True
except Exception:
    _VAD_AVAILABLE = False
    webrtcvad = None  # type: ignore

_SD_AVAILABLE = _SOUNDDEVICE
sd = sounddevice


# ─── Configuration ──────────────────────────────────────────────────────────
@dataclass
class InterruptConfig:
    """Configuration for voice interruption detection."""
    # Mode: "phrase" (recommended) or "vad" (legacy, requires webrtcvad)
    mode: str = "phrase"

    # ─── Phrase-based mode settings ───
    # Interruption phrases (case-insensitive, partial match)
    interrupt_phrases: tuple[str, ...] = (
        "ramma para de falar",
        "ramma para",
        "ramma, para",           # with comma
        "para de falar",
        "para ramma",
        "calma ramma",
        "espera ramma",
        "rampa para de falar",   # common misrecognition
    )
    # Seconds of audio to record after speech detected for STT
    record_duration_s: float = 2.5
    # Minimum speech duration before recording (ms)
    min_speech_duration_ms: int = 300
    # VAD aggressiveness for speech detection (0-3)
    # 0 = least sensitive, 3 = most sensitive. 2 = balanced for typical boosted audio.
    vad_aggressiveness: int = 2
    # Sample rate
    sample_rate: int = 16000
    # Frame duration in ms (10, 20, or 30 ms)
    frame_duration_ms: int = 30
    # Microphone gain boost (applied in detector callback/feed)
    # In shared-mic mode (main.py), main callback applies MIC_GAIN=6.0 before feed,
    # so this should be 1.0. In standalone mode, 2.0 is a reasonable default.
    mic_gain: float = 2.0
    # Minimum RMS energy to consider as potential speech (0.0-1.0, normalized to int16 max)
    # For audio with 6x gain (main.py MIC_GAIN=6.0): speech ~0.01-0.1, noise ~0.001-0.005
    # For audio with 2x gain (standalone): speech ~0.003-0.03, noise ~0.0003-0.0017
    # Default 0.01 works for both with appropriate mic_gain setting.
    min_rms_threshold: float = 0.01

    # ─── VAD-only mode settings (legacy) ───
    # Minimum consecutive speech frames to trigger
    min_speech_frames: int = 3
    # Maximum silence frames before resetting
    max_silence_frames: int = 10

    @property
    def frame_size(self) -> int:
        return int(self.sample_rate * self.frame_duration_ms / 1000)

    @property
    def bytes_per_frame(self) -> int:
        return self.frame_size * 2  # 16-bit = 2 bytes


# ─── Speech Detector (VAD-based with RMS fallback) ────────────────────────────
class SpeechDetector:
    """
    Detects when user starts speaking using VAD (webrtcvad) or RMS fallback.
    Runs in a dedicated thread, calls callback when speech segment detected.
    """

    def __init__(self, config: InterruptConfig, on_speech_segment: Callable[[numpy.ndarray], None], shared_mic_mode: bool = False):
        if not _SD_AVAILABLE:
            raise RuntimeError("sounddevice not available")

        self._config = config
        self._on_speech_segment = on_speech_segment
        self._vad = webrtcvad.Vad(config.vad_aggressiveness) if _VAD_AVAILABLE else None
        self._stream: Optional[sd.InputStream] = None
        self._thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()
        self._running = False
        self._shared_mic_mode = shared_mic_mode  # When True, feed() works even if not running
        self._use_vad = _VAD_AVAILABLE
        self._lock = threading.Lock()  # For thread-safe state access

        # State
        self._speech_frames = 0
        self._silence_frames = 0
        self._speech_start_time: Optional[float] = None
        self._recording = False
        self._recorded_frames: list[numpy.ndarray] = []

    def start(self, device: Optional[int] = None) -> bool:
        if self._running:
            return True
        if not _SD_AVAILABLE:
            return False

        self._stop_event.clear()
        self._speech_frames = 0
        self._silence_frames = 0
        self._speech_start_time = None
        self._recording = False
        self._recorded_frames = []

        # Try to open the microphone with the given device first
        # If it fails (e.g., device busy), try alternative host APIs for the same physical device
        devices_to_try = [device]

        # If a specific device was given, find alternative device indices for the same hardware
        # under different host APIs (Windows: DirectSound, WASAPI, MME)
        if device is not None:
            try:
                all_devices = sd.query_devices()
                target_dev = all_devices[device]
                target_name = (target_dev.get("name") or "").strip()
                target_channels = target_dev.get("max_input_channels", 0)
                # Find other devices with same name and input channels (different host API)
                for idx, dev in enumerate(all_devices):
                    if idx == device:
                        continue
                    name = (dev.get("name") or "").strip()
                    if (name == target_name and
                        dev.get("max_input_channels", 0) == target_channels and
                        dev.get("max_input_channels", 0) > 0):
                        devices_to_try.append(idx)
            except Exception:
                pass

        last_error = None
        for dev_idx in devices_to_try:
            try:
                self._stream = sd.InputStream(
                    samplerate=self._config.sample_rate,
                    channels=1,
                    dtype="int16",
                    blocksize=self._config.frame_size,
                    device=dev_idx,
                    callback=self._audio_callback,
                )
                self._stream.start()
                self._running = True
                mode = "VAD" if self._use_vad else "RMS"
                api_name = "default"
                if dev_idx is not None:
                    try:
                        api_idx = sd.query_devices()[dev_idx].get("hostapi", -1)
                        apis = sd.query_hostapis()
                        if 0 <= api_idx < len(apis):
                            api_name = apis[api_idx].get("name", "unknown")
                    except Exception:
                        pass
                print(f"[VoiceInterrupt] Speech detector started (mode={self._config.mode}, detection={mode}, device={dev_idx}, api={api_name})")
                return True
            except Exception as e:
                last_error = e
                print(f"[VoiceInterrupt] Failed to start on device {dev_idx}: {e}")
                continue

        print(f"[VoiceInterrupt] Failed to start speech detector on all devices: {last_error}")
        self._running = False
        return False

    def stop(self) -> None:
        if not self._running:
            return
        self._running = False
        self._stop_event.set()
        if self._stream:
            try:
                self._stream.stop()
                self._stream.close()
            except Exception:
                pass
            self._stream = None
        print("[VoiceInterrupt] Speech detector stopped")

    def _audio_callback(self, indata, frames, time_info, status):
        """Sounddevice callback - runs in audio thread, must be fast."""
        if not self._running:
            return

        # Apply gain boost
        if self._config.mic_gain != 1.0:
            indata = numpy.clip(indata * self._config.mic_gain, -32768, 32767).astype(numpy.int16)

        # Quick RMS check
        rms = numpy.sqrt(numpy.mean(indata.astype(numpy.float32) ** 2)) / 32768.0
        if rms < self._config.min_rms_threshold:
            self._process_vad_result(False, indata)
            return

        # Run VAD if available, otherwise treat as speech (RMS fallback)
        if self._use_vad and self._vad:
            pcm_bytes = indata.tobytes()
            try:
                is_speech = self._vad.is_speech(pcm_bytes, self._config.sample_rate)
            except Exception:
                is_speech = True  # Fallback: treat as speech on VAD error
        else:
            # RMS-only mode: audio above threshold = speech
            is_speech = True

        self._process_vad_result(is_speech, indata)

    def _process_vad_result(self, is_speech: bool, frame: numpy.ndarray):
        """Process VAD result, manage recording state."""
        now = time.monotonic()

        with self._lock:
            if is_speech:
                self._speech_frames += 1
                self._silence_frames = 0
                if self._speech_start_time is None:
                    self._speech_start_time = now

                # Start recording after minimum speech duration
                if (not self._recording and
                    self._speech_frames >= self._config.min_speech_frames and
                    self._speech_start_time and
                    (now - self._speech_start_time) * 1000 >= self._config.min_speech_duration_ms):
                    self._recording = True
                    self._recorded_frames = []
                    print("[VINT] [REC] Recording STARTED: speech_frames={}, duration_ms={:.0f}, min_frames={}, min_ms={}".format(
                        self._speech_frames, (now - self._speech_start_time) * 1000,
                        self._config.min_speech_frames, self._config.min_speech_duration_ms))

                if self._recording:
                    self._recorded_frames.append(frame.copy())

                # Check if recording duration reached
                if self._recording:
                    recorded_duration = len(self._recorded_frames) * self._config.frame_duration_ms / 1000
                    if recorded_duration >= self._config.record_duration_s:
                        print("[VINT] [REC] Max duration reached ({:.1f}s / {:.1f}s), finalizing".format(
                            recorded_duration, self._config.record_duration_s))
                        self._finalize_recording()
                    else:
                        print("[VINT] [REC] Recording... {:.1f}s / {:.1f}s (frames={})".format(
                            recorded_duration, self._config.record_duration_s, len(self._recorded_frames)))

            else:
                self._silence_frames += 1
                if self._recording:
                    self._recorded_frames.append(frame.copy())
                    # Stop recording after brief silence
                    if self._silence_frames >= 3:
                        print("[VINT] [REC] Silence detected ({}/3 frames), finalizing".format(self._silence_frames))
                        self._finalize_recording()
                elif self._silence_frames >= self._config.max_silence_frames:
                    print("[VINT] [REC] Max silence frames reached ({}), resetting speech state".format(self._silence_frames))
                    self._speech_frames = 0
                    self._speech_start_time = None

    def _finalize_recording(self):
        """Finalize recording and send to callback."""
        with self._lock:
            if not self._recorded_frames:
                self._reset_recording()
                return

            # Concatenate frames
            audio = numpy.concatenate(self._recorded_frames, axis=0)
            duration = len(audio) / self._config.sample_rate
            print("[VINT] [STT] Recorded {:.1f}s, sending for STT...".format(duration))

            # Call callback with recorded audio (runs in audio thread, so dispatch)
            try:
                self._on_speech_segment(audio)
            except Exception as e:
                print("[VINT] [ERR] Callback error: {}".format(e))

            self._reset_recording()

    def _reset_recording(self):
        with self._lock:
            self._recording = False
            self._recorded_frames = []
            self._speech_frames = 0
            self._silence_frames = 0
            self._speech_start_time = None

    def feed(self, indata: numpy.ndarray) -> None:
        """
        Feed audio data from external source (e.g., main mic callback).
        This allows sharing the microphone stream instead of opening a separate one.
        Called from the audio thread - must be fast.
        """
        # Quick check without lock for hot path
        if not self._running and not self._shared_mic_mode:
            return

        # Apply gain boost
        if self._config.mic_gain != 1.0:
            indata = numpy.clip(indata * self._config.mic_gain, -32768, 32767).astype(numpy.int16)

        # Quick RMS check
        rms = numpy.sqrt(numpy.mean(indata.astype(numpy.float32) ** 2)) / 32768.0
        if rms < self._config.min_rms_threshold:
            self._process_vad_result(False, indata)
            return

        # Run VAD if available, otherwise treat as speech (RMS fallback)
        if self._use_vad and self._vad:
            pcm_bytes = indata.tobytes()
            try:
                is_speech = self._vad.is_speech(pcm_bytes, self._config.sample_rate)
            except Exception:
                is_speech = True  # Fallback: treat as speech on VAD error
        else:
            # RMS-only mode: audio above threshold = speech
            is_speech = True

        self._process_vad_result(is_speech, indata)


# ─── Phrase Matcher ──────────────────────────────────────────────────────────
class PhraseMatcher:
    """Checks if transcript contains any interruption phrase."""

    def __init__(self, phrases: tuple[str, ...]):
        self._phrases = tuple(p.lower().strip() for p in phrases)

    def check(self, transcript: str) -> Optional[str]:
        """Returns matched phrase if found, else None."""
        text = transcript.lower().strip()
        for phrase in self._phrases:
            if phrase in text:
                return phrase
        return None


# ─── Interruption Manager ───────────────────────────────────────────────────
class InterruptionManager:
    """
    High-level manager that coordinates speech detection + STT with TTS playback.

    Phrase mode (recommended):
    - TTS starts → starts speech detector
    - User speaks → records ~2.5s audio → runs STT → checks for phrase
    - Phrase matched → calls interrupt handlers

    VAD mode (legacy):
    - TTS starts → starts VAD
    - Any speech detected → immediate interrupt
    """

    def __init__(self, config: Optional[InterruptConfig] = None, stt_engine=None):
        self._config = config or InterruptConfig()
        self._stt_engine = stt_engine
        self._detector: Optional[SpeechDetector] = None
        self._phrase_matcher = PhraseMatcher(self._config.interrupt_phrases)
        self._interrupt_handlers: list[Callable[[], None]] = []
        self._tts_playing = False
        self._interrupted = False  # Set when interruption detected
        self._lock = threading.Lock()
        self._mic_device: Optional[int] = None
        self._processing = False  # Prevent concurrent STT runs
        self._shared_mic_mode = False  # When True, uses main mic callback feed instead of own stream
        self._stt_threads: list[threading.Thread] = []  # Track STT threads for cleanup
        self._stt_cancel_event = threading.Event()  # Signal STT thread to cancel

    def set_stt_engine(self, stt_engine) -> None:
        """Set the STT engine for phrase-based mode."""
        self._stt_engine = stt_engine

    def register_interrupt_handler(self, handler: Callable[[], None]) -> None:
        with self._lock:
            self._interrupt_handlers.append(handler)

    def unregister_interrupt_handler(self, handler: Callable[[], None]) -> None:
        with self._lock:
            if handler in self._interrupt_handlers:
                self._interrupt_handlers.remove(handler)

    def set_mic_device(self, device: Optional[int]) -> None:
        self._mic_device = device

    def on_tts_start(self) -> None:
        """Call when TTS starts playing - activates speech detector."""
        print("[VINT] [MANAGER] on_tts_start: tts_playing={}, shared_mic_mode={}, mode={}".format(
            self._tts_playing, self._shared_mic_mode, self._config.mode))
        with self._lock:
            if self._tts_playing:
                print("[VINT] [MANAGER] on_tts_start: already playing, returning")
                return
            self._tts_playing = True
            self._interrupted = False  # Reset interruption flag
            # Clear any stale STT threads
            self._stt_threads = []
            # Reset cancellation event for new STT runs
            self._stt_cancel_event.clear()

        if self._config.mode == "phrase":
            self._start_phrase_mode()
        else:
            self._start_vad_mode()

    def _start_phrase_mode(self) -> None:
        """Start phrase-based interruption (VAD + STT or RMS + STT).

        In shared-mic mode (Live session), the detector is created but NOT started
        with its own stream. Instead, the main mic callback feeds audio via feed().
        In standalone mode (pipeline), it starts its own stream as fallback.
        """
        print("[VINT] [MANAGER] _start_phrase_mode: stt_engine={}, shared_mic_mode={}, mic_device={}".format(
            self._stt_engine is not None, self._shared_mic_mode, self._mic_device))
        if not _SD_AVAILABLE:
            print("[VINT] [MANAGER] [WARN] sounddevice not available")
            return
        if self._stt_engine is None:
            print("[VINT] [MANAGER] [WARN] No STT engine set. Call set_stt_engine() first.")
            return

        def on_speech_segment(audio: numpy.ndarray):
            """Called from audio thread when speech segment recorded."""
            # Prevent concurrent STT processing - use atomic check-and-set
            with self._lock:
                if self._processing:
                    print("[VINT] [MANAGER] on_speech_segment: already processing, skipping")
                    return
                self._processing = True
            print("[VINT] [MANAGER] on_speech_segment: starting STT thread for {:.1f}s audio".format(len(audio) / self._config.sample_rate))

            # Run STT in background thread
            stt_thread = threading.Thread(
                target=self._process_speech_segment,
                args=(audio,),
                daemon=True,
                name="VoiceInterrupt-STT"
            )
            with self._lock:
                self._stt_threads.append(stt_thread)
            stt_thread.start()

        self._detector = SpeechDetector(self._config, on_speech_segment, shared_mic_mode=self._shared_mic_mode)
        print("[VINT] [MANAGER] SpeechDetector created, shared_mic_mode={}".format(self._shared_mic_mode))

        # Check if we're in shared-mic mode (mic_device is set externally to signal this)
        # If _mic_device is a special sentinel or None but we're in Live mode, don't start own stream
        # For now, we use a flag: if _shared_mic_mode is True, don't start stream
        if self._shared_mic_mode:
            print("[VINT] [MANAGER] [SHARED] Detector ready, waiting for main mic feed...")
            mode = "VAD+STT" if _VAD_AVAILABLE else "RMS+STT"
            print("[VINT] [MANAGER] Listening for 'Ramma, para de falar'... ({}, shared mic)".format(mode))
        else:
            # Standalone mode (pipeline engine) - start own stream
            print("[VINT] [MANAGER] Starting detector with own stream (mic_device={})".format(self._mic_device))
            if self._detector.start(self._mic_device):
                mode = "VAD+STT" if _VAD_AVAILABLE else "RMS+STT"
                print("[VINT] [MANAGER] Listening for 'Ramma, para de falar'... ({})".format(mode))
            else:
                print("[VINT] [MANAGER] [ERR] Failed to start speech detector")

    def feed(self, indata: numpy.ndarray) -> None:
        """Feed audio data from external source (e.g., main mic callback).
        Called from the audio thread - must be fast."""
        # Quick check without lock for hot path
        if not self._tts_playing or self._detector is None:
            return

        # Verify state with lock
        with self._lock:
            if not self._tts_playing or self._detector is None:
                return
            detector = self._detector

        rms = float(numpy.sqrt(numpy.mean(indata.astype(numpy.float32) ** 2)) / 32768.0)
        detector.feed(indata)

    def set_shared_mic_mode(self, enabled: bool) -> None:
        """Enable/disable shared microphone mode.
        When enabled, the detector won't start its own stream and expects
        audio to be fed via feed() from the main microphone callback."""
        self._shared_mic_mode = enabled

    def _process_speech_segment(self, audio: numpy.ndarray):
        """Run STT on recorded audio and check for interruption phrase."""
        try:
            # Convert to int16 bytes (16-bit PCM) for STT
            # Audio from sounddevice callback with dtype="int16" is already int16
            if audio.dtype == numpy.int16:
                audio_bytes = audio.tobytes()
            else:
                # Float32 [-1, 1] -> int16
                audio_bytes = (audio * 32767).astype(numpy.int16).tobytes()

            print("[VINT] [STT] Processing {:.1f}s audio ({} bytes), sample_rate={}".format(
                len(audio) / self._config.sample_rate, len(audio_bytes), self._config.sample_rate))

            # Run STT (blocking call, runs in background thread)
            transcript = ""
            if hasattr(self._stt_engine, 'transcribe'):
                # WhisperSTT - transcribe is async, use shared event loop
                print("[VINT] [STT] Calling WhisperSTT.transcribe()...")
                try:
                    loop = _get_stt_loop()
                    # WhisperSTT.transcribe expects bytes and sample_rate
                    future = asyncio.run_coroutine_threadsafe(
                        self._stt_engine.transcribe(audio_bytes, sample_rate=self._config.sample_rate),
                        loop
                    )
                    transcript = future.result(timeout=10.0)
                    print("[VINT] [STT] WhisperSTT.transcribe() returned")
                except Exception as e:
                    print("[VINT] [STT] [ERR] WhisperSTT error: {}".format(e))
                    traceback.print_exc()
            elif hasattr(self._stt_engine, 'process_chunk'):
                # VoskSTT - need to feed chunks
                print("[VINT] [STT] Calling VoskSTT.process_chunk()...")
                transcript, _ = self._stt_engine.process_chunk(audio_bytes)
            else:
                print("[VINT] [STT] [ERR] No compatible STT engine (no transcribe or process_chunk)")
                transcript = ""

            transcript = transcript.strip()
            print("[VINT] [STT] Raw transcript: '{}'".format(transcript))

            # Check if cancelled before processing result
            if self._stt_cancel_event.is_set():
                print("[VINT] [STT] Cancelled before phrase check, skipping")
                return

            # Check for interruption phrase
            print("[VINT] [MATCH] Checking against {} phrases: {}".format(
                len(self._phrase_matcher._phrases), self._phrase_matcher._phrases))
            matched = self._phrase_matcher.check(transcript)
            if matched:
                # Double-check cancellation before triggering interrupt
                if self._stt_cancel_event.is_set():
                    print("[VINT] [STT] Cancelled after phrase match, not interrupting")
                    return
                print("[VINT] [MATCH] [OK] Phrase matched: '{}' -> INTERRUPTING!".format(matched))
                self._trigger_interrupt()
            else:
                print("[VINT] [MATCH] [NO] No interruption phrase detected in: '{}'".format(transcript))
                # Show which phrases were checked and why they didn't match
                text_lower = transcript.lower().strip()
                for phrase in self._phrase_matcher._phrases:
                    if phrase in text_lower:
                        print("[VINT] [MATCH] [DBG] Would have matched: '{}' (but check() said no?)".format(phrase))
                    # else:
                    #     print("[VINT] [MATCH] [DBG] No match for: '{}'".format(phrase))

        except Exception as e:
            print("[VINT] [STT] [ERR] STT processing error: {}".format(e))
            traceback.print_exc()
        finally:
            # Clean up thread tracking and reset processing flag
            with self._lock:
                self._processing = False
                # Remove finished threads from tracking (keep only alive)
                current_thread = threading.current_thread()
                self._stt_threads = [t for t in self._stt_threads if t.is_alive()]

    def _start_vad_mode(self) -> None:
        """Start legacy VAD-only mode (immediate interrupt on any speech)."""
        if not _VAD_AVAILABLE:
            print("[VoiceInterrupt] [WARN] webrtcvad not installed for VAD mode")
            return

        # Reuse SpeechDetector but with immediate callback
        def on_speech_segment(audio: numpy.ndarray):
            print("[VoiceInterrupt] [SPEECH] Speech detected (VAD mode) - interrupting!")
            self._trigger_interrupt()

        self._detector = SpeechDetector(self._config, on_speech_segment)
        if self._detector.start(self._mic_device):
            print("[VoiceInterrupt] [MIC] VAD mode active - any speech will interrupt")
        else:
            print("[VoiceInterrupt] [WARN] Failed to start VAD")

    def _trigger_interrupt(self) -> None:
        """Call all registered interrupt handlers."""
        with self._lock:
            handlers = list(self._interrupt_handlers)
            self._interrupted = True
        for handler in handlers:
            try:
                handler()
            except Exception as e:
                print(f"[VoiceInterrupt] Handler error: {e}")
        # Auto-stop detector after interrupt
        self.on_tts_stop()

    def on_tts_stop(self) -> None:
        """Call when TTS stops playing - deactivates detector."""
        print("[VINT] [MANAGER] on_tts_stop: tts_playing={}, shared_mic_mode={}, detector={}".format(
            self._tts_playing, self._shared_mic_mode, self._detector is not None))
        with self._lock:
            if not self._tts_playing:
                print("[VINT] [MANAGER] on_tts_stop: already stopped, returning")
                return
            self._tts_playing = False
            # Signal cancellation to any running STT threads
            self._stt_cancel_event.set()
            # Copy threads to wait for them outside the lock
            stt_threads = list(self._stt_threads)

        if self._detector:
            self._detector.stop()
            self._detector = None
            print("[VINT] [MANAGER] [STOP] Speech detector deactivated")
        else:
            print("[VINT] [MANAGER] [STOP] No detector to stop")

        # Wait for any running STT threads to complete (with timeout)
        for t in stt_threads:
            if t.is_alive():
                t.join(timeout=2.0)
                if t.is_alive():
                    print("[VINT] [MANAGER] [WARN] STT thread did not finish in time")

    @property
    def is_active(self) -> bool:
        # In shared mic mode, detector._running is False but we still want to feed audio
        with self._lock:
            if self._shared_mic_mode:
                return self._tts_playing and self._detector is not None
            return self._tts_playing and self._detector is not None and self._detector._running


# ─── TTS Provider Wrapper ───────────────────────────────────────────────────
def wrap_tts_with_interrupt(tts_provider, interrupt_manager: InterruptionManager):
    """
    Wrap a TTS provider's speak() method to notify interruption manager.
    Stops yielding audio chunks when interruption is detected.
    """
    original_speak = tts_provider.speak

    async def wrapped_speak(text: str, **kwargs) -> AsyncIterator[bytes]:
        interrupt_manager.on_tts_start()
        try:
            async for chunk in original_speak(text, **kwargs):
                # Check if interruption was triggered
                if interrupt_manager._interrupted:
                    print("[VoiceInterrupt] TTS stopped due to interruption")
                    break
                yield chunk
        finally:
            interrupt_manager.on_tts_stop()

    tts_provider.speak = wrapped_speak
    return tts_provider


# ─── Shared event loop for STT processing ────────────────────────────────────
_stt_loop: Optional[asyncio.AbstractEventLoop] = None
_stt_loop_thread: Optional[threading.Thread] = None
_stt_loop_ready = threading.Event()


def _get_stt_loop() -> asyncio.AbstractEventLoop:
    """Get or create a dedicated event loop for STT processing."""
    global _stt_loop, _stt_loop_thread
    if _stt_loop is not None and not _stt_loop.is_closed():
        return _stt_loop

    def _run_loop():
        global _stt_loop
        _stt_loop = asyncio.new_event_loop()
        asyncio.set_event_loop(_stt_loop)
        _stt_loop_ready.set()
        _stt_loop.run_forever()

    _stt_loop_thread = threading.Thread(target=_run_loop, daemon=True, name="STT-EventLoop")
    _stt_loop_thread.start()
    _stt_loop_ready.wait(timeout=5.0)
    return _stt_loop


# ─── Global instance ────────────────────────────────────────────────────────
_interrupt_manager: Optional[InterruptionManager] = None


def get_interrupt_manager() -> InterruptionManager:
    global _interrupt_manager
    if _interrupt_manager is None:
        _interrupt_manager = InterruptionManager()
    return _interrupt_manager


def init_voice_interrupt(config: Optional[InterruptConfig] = None, stt_engine=None) -> InterruptionManager:
    """Initialize the global interruption manager with custom config and STT engine."""
    global _interrupt_manager
    _interrupt_manager = InterruptionManager(config, stt_engine)
    # Ensure STT loop is started
    _get_stt_loop()
    return _interrupt_manager


def shutdown_voice_interrupt() -> None:
    global _interrupt_manager, _stt_loop
    if _interrupt_manager:
        _interrupt_manager.on_tts_stop()
        _interrupt_manager = None
    if _stt_loop is not None and not _stt_loop.is_closed():
        _stt_loop.call_soon_threadsafe(_stt_loop.stop)
        _stt_loop = None