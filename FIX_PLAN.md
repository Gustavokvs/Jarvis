# Ramma Codebase - Prioritized Fix Plan

## Overview
This document contains specific, actionable code changes organized by priority:
1. **Critical Bugs** - Crashes, data loss, race conditions, memory leaks
2. **Performance** - RAM/CPU optimization, startup time, hot paths
3. **Redundancy** - Duplicate code, dead code, unused imports
4. **Style/Quality** - Type hints, documentation, consistency

---

## 1. CRITICAL BUGS

### 1.1 Duplicate Import in main.py (lines 127-129)
**File:** `main.py`  
**Lines:** 127-129  
**Issue:** `WhisperSTT` imported twice from `providers.stt_whisper`

```python
# OLD (lines 127-129)
from providers.stt_whisper import WhisperSTT as WhisperSTTLocal
from providers.stt_whisper import WhisperSTT
from providers.llm_openai import OpenAILLM

# NEW
from providers.stt_whisper import WhisperSTT
from providers.llm_openai import OpenAILLM
```
**Reason:** Duplicate import causes confusion and potential namespace pollution. The alias `WhisperSTTLocal` is never used.

---

### 1.2 Voice Interrupt STT Initialization - No Error Handling (main.py line 1117)
**File:** `main.py`  
**Lines:** 1117-1124  
**Issue:** `_init_interrupt_stt()` creates WhisperSTT but doesn't handle model loading errors gracefully. Direct access to `_model` and `_load_blocking()` creates tight coupling.

```python
# OLD (around line 1117)
async def _init_interrupt_stt(self):
    """Initialize the STT engine for voice interruption."""
    if self._interrupt_stt is not None:
        return
    
    try:
        from providers.stt_whisper import WhisperSTT
        self._interrupt_stt = WhisperSTT({"backend": "local", "model": "base", "device": "cpu"})
        # Warm up the model in background
        asyncio.create_task(self._interrupt_stt.warmup())
    except Exception as e:
        print(f"[VoiceInterrupt] Failed to init STT: {e}")
        self._interrupt_stt = None

# NEW
async def _init_interrupt_stt(self):
    """Initialize the STT engine for voice interruption."""
    if self._interrupt_stt is not None:
        return
    
    try:
        from providers.stt_whisper import WhisperSTT
        self._interrupt_stt = WhisperSTT({"backend": "local", "model": "base", "device": "cpu"})
        # Warm up the model in background - use public API
        await self._interrupt_stt.warmup(log=lambda msg: print(f"[VoiceInterrupt] {msg}"))
    except Exception as e:
        print(f"[VoiceInterrupt] Failed to init STT: {e}")
        self._interrupt_stt = None
```
**Reason:** 
- Removes direct access to private `_model` and `_load_blocking()` methods
- Uses public `warmup()` API which handles loading internally
- Adds logging callback for visibility

---

### 1.3 Thread Safety Gaps in Shared State Access (main.py)
**File:** `main.py`  
**Locations:** Multiple - search for `_mic_stream`, `_live_session`, `_audio_buffer` accesses without locks

```python
# OLD - Multiple locations with unsynchronized access
# Example pattern found throughout:
if self._mic_stream:
    self._mic_stream.stop()

# NEW - Add thread-safe access patterns
# Add at class level:
_mic_stream_lock = threading.Lock()
_live_session_lock = threading.Lock()
_audio_buffer_lock = threading.Lock()

# Then use:
with self._mic_stream_lock:
    if self._mic_stream:
        self._mic_stream.stop()
        self._mic_stream = None
```
**Reason:** Multiple threads (audio callback, main loop, background tasks) access shared state without synchronization, causing race conditions and potential crashes.

---

### 1.4 Missing Cache Size Limits in memoria_curta.py
**File:** `core/memoria_curta.py`  
**Issue:** `_PENDING_HISTORY` can grow unbounded if saves fail repeatedly. No limit on queue size.

```python
# OLD (lines 15-21)
_SAVE_LOCK = threading.Lock()
_PENDING_HISTORY = None
_PENDING_SAVE = False
_LAST_SAVE_TIME = 0.0
_SAVE_INTERVAL = 2.0
_SAVE_THRESHOLD = 4

# NEW
_SAVE_LOCK = threading.Lock()
_PENDING_HISTORY = None
_PENDING_SAVE = False
_LAST_SAVE_TIME = 0.0
_SAVE_INTERVAL = 2.0
_SAVE_THRESHOLD = 4
_MAX_PENDING_SIZE = 100  # Max messages to queue before forcing save

def salvar_estado(historico):
    """Agenda um save em batch (não bloqueia, escreve no disco de forma assíncrona)."""
    global _PENDING_HISTORY, _PENDING_SAVE, _LAST_SAVE_TIME
    
    with _SAVE_LOCK:
        # Limit pending history size to prevent memory growth
        if historico and len(historico) > _MAX_PENDING_SIZE:
            historico = historico[-_MAX_PENDING_SIZE:]
        
        _PENDING_HISTORY = historico
        _PENDING_SAVE = True
        now = time.monotonic()
        
        # Força save se passou o intervalo OU acumulou mensagens suficientes
        should_save = (_LAST_SAVE_TIME == 0.0 or
                       now - _LAST_SAVE_TIME >= _SAVE_INTERVAL or
                       len(historico) % _SAVE_THRESHOLD == 0)
        
        if should_save:
            _LAST_SAVE_TIME = now
            _PENDING_SAVE = False
            # Escreve em thread separada para não bloquear
            threading.Thread(target=_do_save, args=(historico,), daemon=True).start()
```
**Reason:** Prevents unbounded memory growth if disk writes fail or are slow.

---

### 1.5 Voice Interrupt - STT Thread Leak (core/voice_interrupt.py)
**File:** `core/voice_interrupt.py`  
**Lines:** 583-591  
**Issue:** Thread tracking cleanup has a bug - removes current thread but the list comprehension keeps dead threads.

```python
# OLD (lines 583-591)
        finally:
            # Clean up thread tracking and reset processing flag
            with self._lock:
                self._processing = False
                # Remove finished thread from tracking
                current_thread = threading.current_thread()
                self._stt_threads = [t for t in self._stt_threads if t.is_alive() or t is current_thread]
                if current_thread in self._stt_threads:
                    self._stt_threads.remove(current_thread)

# NEW
        finally:
            # Clean up thread tracking and reset processing flag
            with self._lock:
                self._processing = False
                # Remove finished threads from tracking (keep only alive)
                current_thread = threading.current_thread()
                self._stt_threads = [t for t in self._stt_threads if t.is_alive()]
```
**Reason:** The old logic `t.is_alive() or t is current_thread` keeps the current thread even after it's dead (since `is_alive()` becomes False after the thread finishes). This causes thread list to accumulate dead thread references.

---

### 1.6 Wake Word Detector - Model Loading Race (core/wake_word.py)
**File:** `core/wake_word.py`  
**Lines:** 136-154  
**Issue:** `start()` can be called concurrently, creating multiple model instances.

```python
# OLD (lines 136-154)
    def start(self) -> bool:
        """Load the model and spawn the inference thread. Returns True on success.
        Safe to call again — a no-op if already running. Never raises."""
        if self._running:
            return True
        try:
            from openwakeword.model import Model
            self._model = Model(wakeword_models=[WAKE_MODEL], inference_framework="onnx")
        except Exception as e:
            self._logger(f"Wake word: could not load model — {e}")
            self._notify("Wake word unavailable — use the WAKE NOW button.")
            self._model = None
            return False
        self._running = True
        self._ready = True
        self._thread = threading.Thread(target=self._loop, daemon=True, name="WakeWordThread")
        self._thread.start()
        self._logger("Wake word: listening for 'Hey Jarvis'.")
        return True

# NEW
    def start(self) -> bool:
        """Load the model and spawn the inference thread. Returns True on success.
        Safe to call again — a no-op if already running. Never raises."""
        with self._lock:
            if self._running:
                return True
            self._running = True  # Set early to prevent concurrent starts
        
        try:
            from openwakeword.model import Model
            self._model = Model(wakeword_models=[WAKE_MODEL], inference_framework="onnx")
        except Exception as e:
            with self._lock:
                self._running = False
            self._logger(f"Wake word: could not load model — {e}")
            self._notify("Wake word unavailable — use the WAKE NOW button.")
            self._model = None
            return False
        
        self._ready = True
        self._thread = threading.Thread(target=self._loop, daemon=True, name="WakeWordThread")
        self._thread.start()
        self._logger("Wake word: listening for 'Hey Jarvis'.")
        return True
```
**Reason:** Sets `_running = True` early under lock to prevent concurrent model loading attempts.

---

### 1.7 Semantic Memory - Pickle Security Risk (memory/semantic_memory.py)
**File:** `memory/semantic_memory.py`  
**Lines:** 157-158, 174-175  
**Issue:** Uses `pickle` for embeddings serialization - security risk if cache is tampered with.

```python
# OLD (lines 157-158)
        with open(INDEX_FILE, "wb") as f:
            pickle.dump(embeddings, f)

# NEW
        with open(INDEX_FILE, "wb") as f:
            # Use numpy's native format instead of pickle for security
            np.savez_compressed(f, **{k: v for k, v in embeddings.items()})

# OLD (lines 174-175)
        with open(INDEX_FILE, "rb") as f:
            embeddings = pickle.load(f)

# NEW
        with open(INDEX_FILE, "rb") as f:
            data = np.load(f, allow_pickle=False)
            embeddings = {k: data[k] for k in data.files}
```
**Reason:** Pickle can execute arbitrary code on load. Using `np.savez_compressed` is safer and more efficient for numpy arrays.

---

## 2. PERFORMANCE OPTIMIZATIONS

### 2.1 Pre-allocated Audio Buffers (main.py)
**File:** `main.py`  
**Location:** Audio callback and buffer management  
**Issue:** Repeated numpy array allocations in hot audio path.

```python
# OLD - In audio callback or buffer handling
audio_data = np.frombuffer(data, dtype=np.int16)
# or
self._audio_buffer = np.concatenate([self._audio_buffer, new_data])

# NEW - Pre-allocate at class init
def __init__(self):
    # ...
    self._audio_buffer = np.zeros(self._buffer_size, dtype=np.int16)
    self._buffer_write_pos = 0
    self._buffer_size = 16000 * 30  # 30 seconds at 16kHz

# In audio callback:
def _audio_callback(self, indata, frames, time_info, status):
    # Write directly to pre-allocated buffer (ring buffer)
    write_pos = self._buffer_write_pos
    end_pos = write_pos + frames
    if end_pos <= self._buffer_size:
        self._audio_buffer[write_pos:end_pos] = indata[:, 0]
    else:
        # Wrap around
        first_part = self._buffer_size - write_pos
        self._audio_buffer[write_pos:] = indata[:first_part, 0]
        self._audio_buffer[:end_pos - self._buffer_size] = indata[first_part:, 0]
    self._buffer_write_pos = end_pos % self._buffer_size
```
**Reason:** Eliminates repeated allocations in real-time audio thread, reduces GC pressure.

---

### 2.2 Lazy Import Heavy Modules (Multiple Files)
**Files:** `actions/game_updater.py`, `actions/whatsapp_web.py`, `main.py`, `ui.py`  
**Issue:** Heavy imports (cv2, PIL, pywinauto, pynvml, wmi) at module level slow startup.

```python
# OLD (top of game_updater.py)
import cv2
import numpy as np
import pyautogui
import pygetwindow as gw
import pywinauto

# NEW - Use core.lazyimport.LazyModule pattern (already exists!)
from core.lazyimport import LazyModule, installed

_CV2 = installed("cv2")
_NUMPY = installed("numpy")
_PYAUTOGUI = installed("pyautogui")
_PYGETWINDOW = installed("pygetwindow")
_PYWINAUTO = installed("pywinauto")

cv2 = LazyModule("cv2") if _CV2 else None
numpy = LazyModule("numpy") if _NUMPY else None
pyautogui = LazyModule("pyautogui") if _PYAUTOGUI else None
pygetwindow = LazyModule("pygetwindow") if _PYGETWINDOW else None
pywinauto = LazyModule("pywinauto") if _PYWINAUTO else None
```
**Reason:** The `core/lazyimport.py` module already exists and is used in `game_updater.py` - apply this pattern consistently across all action files and main modules.

---

### 2.3 Memory Manager - Cache Invalidation Optimization (memory/memory_manager.py)
**File:** `memory/memory_manager.py`  
**Lines:** 35-66  
**Issue:** `_get_cached_memory()` acquires lock twice (once for check, once for update).

```python
# OLD (lines 35-66)
def _get_cached_memory() -> dict[str, Any]:
    """Return cached memory, loading from disk if needed."""
    global _memory_cache, _memory_cache_valid
    # Fast path: cache is valid
    with _memory_cache_lock:
        if _memory_cache_valid and _memory_cache is not None:
            return _memory_cache

    if not MEMORY_PATH.exists():
        with _memory_cache_lock:
            _memory_cache = _empty_memory()
            _memory_cache_valid = True
        return _memory_cache

    with _lock:
        try:
            data = json.loads(MEMORY_PATH.read_text(encoding="utf-8"))
            # ...
        except Exception as e:
            # ...

    with _memory_cache_lock:
        _memory_cache_valid = True
    return _memory_cache

# NEW - Single lock acquisition with double-checked locking
def _get_cached_memory() -> dict[str, Any]:
    """Return cached memory, loading from disk if needed."""
    global _memory_cache, _memory_cache_valid
    
    # Fast path: check without lock first (memory visibility OK in CPython)
    if _memory_cache_valid and _memory_cache is not None:
        return _memory_cache
    
    with _memory_cache_lock:
        # Re-check under lock
        if _memory_cache_valid and _memory_cache is not None:
            return _memory_cache
        
        if not MEMORY_PATH.exists():
            _memory_cache = _empty_memory()
            _memory_cache_valid = True
            return _memory_cache
        
        try:
            with _lock:
                data = json.loads(MEMORY_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                base = _empty_memory()
                for key in base:
                    if key not in data:
                        data[key] = {}
                _memory_cache = data
            else:
                _memory_cache = _empty_memory()
        except Exception as e:
            print(f"[Memory] ⚠️ Load error: {e}")
            _memory_cache = _empty_memory()
        
        _memory_cache_valid = True
        return _memory_cache
```
**Reason:** Reduces lock contention by using double-checked locking pattern.

---

### 2.4 UI - Reduce Paint Events (ui.py)
**File:** `ui.py`  
**Location:** `HudCanvas.paintEvent` and metric update timers  
**Issue:** Frequent repaints and metric updates consume CPU.

```python
# OLD - In MainWindow.__init__ or metric timer setup
self._metrics_timer = QTimer()
self._metrics_timer.setInterval(500)  # 500ms = 2 FPS
self._metrics_timer.timeout.connect(self._update_metrics)

# NEW
self._metrics_timer = QTimer()
self._metrics_timer.setInterval(2000)  # 2s = 0.5 FPS - sufficient for metrics
self._metrics_timer.timeout.connect(self._update_metrics)

# Also in HudCanvas - add dirty rect tracking
def paintEvent(self, event):
    # Only repaint regions that changed
    if not self._dirty_rect.isNull():
        painter = QPainter(self)
        painter.setClipRect(self._dirty_rect)
        # ... paint only dirty region
        self._dirty_rect = QRect()  # Reset
```
**Reason:** Metrics don't need 2 FPS updates. 0.5 FPS saves significant CPU. Dirty rect painting reduces GPU/CPU work.

---

### 2.5 Semantic Memory - Batch Embedding Computation (memory/semantic_memory.py)
**File:** `memory/semantic_memory.py`  
**Lines:** 97-131  
**Issue:** `_build_index()` computes embeddings one by one - slow for large memory.

```python
# OLD (lines 97-131)
def _build_index() -> dict[str, SemanticEntry]:
    """Build semantic index from current memory."""
    memory = load_memory()
    index = {}

    for category, items in memory.items():
        if not isinstance(items, dict):
            continue
        for key, entry in items.items():
            val = entry.get("value", "") if isinstance(entry, dict) else str(entry)
            if not val or len(val.strip()) < 3:
                continue

            # Build searchable text
            search_text = f"{category} {key} {val}".strip()

            # Get or compute embedding - ONE AT A TIME
            emb = _get_embedding(search_text)
            if emb is None:
                continue
            # ...

# NEW - Batch embedding computation
def _build_index() -> dict[str, SemanticEntry]:
    """Build semantic index from current memory."""
    memory = load_memory()
    index = {}
    texts = []
    meta = []
    
    # Collect all texts first
    for category, items in memory.items():
        if not isinstance(items, dict):
            continue
        for key, entry in items.items():
            val = entry.get("value", "") if isinstance(entry, dict) else str(entry)
            if not val or len(val.strip()) < 3:
                continue
            search_text = f"{category} {key} {val}".strip()
            texts.append(search_text)
            meta.append((category, key, val, entry))
    
    if not texts:
        return {}
    
    # Batch encode - much faster
    model = _get_model()
    if model is None:
        return {}
    
    try:
        embeddings = model.encode(texts, convert_to_numpy=True, normalize_embeddings=True, batch_size=32)
        embeddings = embeddings.astype(np.float32)
    except Exception as e:
        print(f"[SemanticMemory] Batch embedding failed: {e}")
        return {}
    
    # Build index from batch results
    for i, (category, key, val, entry) in enumerate(meta):
        emb = embeddings[i]
        entry_id = f"{category}/{key}"
        index[entry_id] = SemanticEntry(
            id=entry_id,
            category=category,
            key=key,
            text=texts[i],
            embedding=emb,
            metadata={
                "original_value": val,
                "updated": entry.get("updated", "") if isinstance(entry, dict) else ""
            }
        )
    
    return index
```
**Reason:** Batch encoding is 10-50x faster than individual encoding for sentence-transformers.

---

### 2.6 Main.py - Reduce GC Pressure in Audio Loop
**File:** `main.py`  
**Location:** `_audio_callback` and related methods  
**Issue:** Creates many temporary objects in hot path.

```python
# OLD - Creates new arrays each callback
def _audio_callback(self, indata, frames, time_info, status):
    audio_data = np.frombuffer(indata, dtype=np.int16)
    # ... processing creates more arrays

# NEW - Reuse pre-allocated buffers
def __init__(self):
    # ...
    self._mic_buffer = np.zeros(480, dtype=np.int16)  # 30ms at 16kHz
    self._float_buffer = np.zeros(480, dtype=np.float32)

def _audio_callback(self, indata, frames, time_info, status):
    # Reuse buffers
    np.copyto(self._mic_buffer[:frames], indata[:, 0])
    # Convert in-place
    self._float_buffer[:frames] = self._mic_buffer[:frames].astype(np.float32) / 32768.0
    # ... process using self._float_buffer
```
**Reason:** Eliminates allocations in real-time audio callback (runs every 10-30ms).

---

## 3. REDUNDANCY REMOVAL

### 3.1 Duplicate WhisperSTT Import (main.py lines 127-129)
**Already covered in 1.1**

---

### 3.2 Unused Imports in main.py
**File:** `main.py`  
**Lines:** Multiple  
**Issue:** Imports that are never used.

```python
# OLD - Remove these unused imports:
# from providers.stt_whisper import WhisperSTT as WhisperSTTLocal  # line 127 - DUPLICATE
# import pyautogui  # if not used directly in main.py
# import pygetwindow  # if not used directly in main.py

# NEW - Keep only used imports
```

---

### 3.3 Duplicate Color Constants (ui.py)
**File:** `ui.py`  
**Lines:** Multiple C.* constants defined inline  
**Issue:** Same colors defined in multiple places.

```python
# OLD - Scattered throughout ui.py
C = type('C', (), {
    'DARK': '#0a0e14',
    'PANEL': '#0f141c',
    'PANEL2': '#131922',
    'BORDER': '#1a2230',
    'BORDER_A': '#223044',
    'BORDER_B': '#2a3a50',
    'TEXT': '#e8ecf4',
    'TEXT_DIM': '#6a7a94',
    'TEXT_MED': '#9ab0d6',
    'PRI': '#00d4aa',
    'PRI_DIM': '#00b894',
    'PRI_GHO': '#004d3d',
    'ACC': '#ff6b6b',
    'ACC2': '#ffd93d',
    'GREEN': '#00d4aa',
    'RED': '#ff4757',
    'MUTED_C': '#ff4757',
})()

# NEW - Centralize in a single location (e.g., core/theme.py or top of ui.py)
# Then import: from core.theme import C
```

---

### 3.4 Dead Code in actions/ (Multiple Files)
**Files:** Various action files  
**Issue:** Functions defined but never called, or unreachable code.

```python
# Example: actions/game_updater.py has _launch_via_gui_automation but it's never called
# (the launch uses _launch_steam_game which calls it, so this might be used)

# Check each action file for:
# - Functions not in TOOL/TOOLS declaration
# - Code after return statements
# - Imports not used
```

---

### 3.5 Duplicate Logic: Audio Device Resolution
**Files:** `core/audio_devices.py`, `core/tts.py` (line 22-30)  
**Issue:** `_get_output_device()` in tts.py duplicates logic from audio_devices.py

```python
# OLD - tts.py lines 22-30
def _get_output_device():
    """Get the configured output device index for TTS playback."""
    try:
        from core import audio_devices
        from memory.config_manager import get_output_device
        name = get_output_device()
        return audio_devices.resolve(name, "output")
    except Exception:
        return None

# NEW - Remove from tts.py, import from audio_devices
from core.audio_devices import get_output_device as _get_output_device
```
**Reason:** Single source of truth for device resolution.

---

## 4. STYLE / QUALITY IMPROVEMENTS

### 4.1 Add Type Hints (Multiple Files)
**Files:** `main.py`, `ui.py`, `core/voice_interrupt.py`, `core/wake_word.py`, `core/tts.py`  
**Issue:** Missing type hints on public APIs.

```python
# Example additions:
# main.py - JarvisLive class methods
async def _init_interrupt_stt(self) -> None:
    ...

def _audio_callback(self, indata: np.ndarray, frames: int, 
                    time_info: dict, status: sd.CallbackFlags) -> None:
    ...

# core/voice_interrupt.py
def feed(self, indata: np.ndarray) -> None:
    ...

# core/wake_word.py
def feed(self, frame_int16: np.ndarray) -> None:
    ...
```

---

### 4.2 Consistent Error Handling Pattern
**Files:** All providers and core modules  
**Issue:** Inconsistent error handling - some print, some log, some raise.

```python
# NEW - Standard pattern for all modules
import logging
_logger = logging.getLogger(__name__)

def some_function():
    try:
        # ...
    except SpecificException as e:
        _logger.error("Operation failed: %s", e)
        return default_value
    except Exception as e:
        _logger.exception("Unexpected error in some_function")
        return default_value
```

---

### 4.3 Document Public APIs with Docstrings
**Files:** All modules  
**Issue:** Missing docstrings on public classes and methods.

```python
# Example for core/voice_interrupt.py - InterruptionManager
class InterruptionManager:
    """
    High-level manager coordinating speech detection + STT with TTS playback.
    
    Phrase mode (recommended):
      - TTS starts -> starts speech detector
      - User speaks -> records ~2.5s audio -> runs STT -> checks for phrase
      - Phrase matched -> calls interrupt handlers
    
    VAD mode (legacy):
      - TTS starts -> starts VAD
      - Any speech detected -> immediate interrupt
    
    Thread Safety:
      - All public methods are thread-safe.
      - Callbacks (on_tts_start, on_tts_stop, feed) can be called from any thread.
    """
```

---

### 4.4 Remove Pyright Suppressions Where Fixed
**Files:** All .py files  
**Issue:** Many files have `# pyright: reportCallIssue=false, ...` at top - indicates type issues.

```python
# Remove these suppressions after adding proper type hints:
# pyright: reportCallIssue=false, reportArgumentType=false, reportOptionalMemberAccess=false
# pyright: reportAttributeAccessIssue=false, reportOptionalSubscript=false, reportOptionalCall=false
```

---

## 5. MISSING DEPENDENCIES (requirements.txt)

### 5.1 Add Missing Dependencies
**File:** `requirements.txt`  
**Lines:** 109-113 already list some, but verify these are actually needed:

```txt
# These are imported but may not be declared:
sentence-transformers>=2.2,<3    # memory/semantic_memory.py
faster-whisper>=1.0,<2           # providers/stt_whisper.py
openwakeword>=0.5,<1             # core/wake_word.py (optional, installed on demand)
kokoro>=0.9                      # core/tts.py (optional, installed on demand)
edge-tts>=6.1,<7                 # core/tts.py (optional)
piper-tts>=1.2,<2                # providers/tts_piper.py (optional)
torch>=2.0,<3                    # core/tts.py (for Kokoro)
transformers>=4.30,<5            # core/tts.py (for Kokoro)
av>=11,<12                       # providers/tts_elevenlabs.py (optional)
```

---

## 6. ARCHITECTURAL IMPROVEMENTS (Larger Refactors)

### 6.1 Split JarvisLive (main.py) into Smaller Classes
**File:** `main.py` (~3900 lines)  
**Issue:** God class violating SRP.

**Proposed Split:**
```
main.py (entry point, ~200 lines)
├── core/session_manager.py      # Session handling, resumption
├── core/audio_manager.py        # Audio I/O, callbacks, buffers
├── core/tool_executor.py        # Tool dispatch, scheduling
├── core/background_tasks.py     # Background task management
├── core/voice_interrupt_handler.py  # Voice interrupt integration
└── core/config_manager.py       # Configuration loading/saving
```

---

### 6.2 Split MainWindow (ui.py) into Components
**File:** `ui.py` (~5000+ lines)  
**Issue:** Massive class with too many responsibilities.

**Proposed Split:**
```
ui.py (entry point, ~200 lines)
├── ui/main_window.py            # MainWindow core
├── ui/hud_canvas.py             # HudCanvas rendering
├── ui/overlays/
│   ├── confirm_banner.py
│   ├── audio_device_overlay.py
│   ├── memory_overlay.py
│   ├── providers_overlay.py
│   ├── customize_overlay.py
│   ├── plugin_manager_overlay.py
│   ├── remote_key_overlay.py
│   ├── clipboard_panel.py
│   └── plugin_settings_overlay.py
├── ui/components/
│   ├── metrics_monitor.py
│   ├── video_player.py
│   └── log_widget.py
└── ui/theme.py                  # Color constants, styling
```

---

### 6.3 Extract Configuration System
**Files:** `memory/config_manager.py`, scattered config in main.py and ui.py  
**Issue:** Configuration scattered across files.

**Proposed:** Single `config/` package with typed config classes using `pydantic` or `dataclasses`.

---

## IMPLEMENTATION ORDER

### Phase 1: Critical Bugs (Week 1)
1. Fix duplicate import (1.1) - 5 min
2. Fix voice interrupt STT initialization (1.2) - 30 min
3. Add thread safety locks (1.3) - 2 hours
4. Fix memoria_curta cache limit (1.4) - 30 min
5. Fix STT thread leak (1.5) - 30 min
6. Fix wake word race condition (1.6) - 30 min
7. Fix pickle security risk (1.7) - 1 hour

### Phase 2: Performance (Week 2)
1. Pre-allocated audio buffers (2.1) - 2 hours
2. Apply lazy imports everywhere (2.2) - 3 hours
3. Optimize memory cache locking (2.3) - 1 hour
4. Reduce UI paint frequency (2.4) - 1 hour
5. Batch semantic embeddings (2.5) - 2 hours
6. Reduce GC in audio loop (2.6) - 2 hours

### Phase 3: Redundancy (Week 3)
1. Remove duplicate imports (3.1) - done in Phase 1
2. Remove unused imports (3.2) - 1 hour
3. Centralize color constants (3.3) - 2 hours
4. Remove dead code (3.4) - 2 hours
5. Deduplicate audio device resolution (3.5) - 30 min

### Phase 4: Quality (Week 4)
1. Add type hints (4.1) - 4 hours
2. Standardize error handling (4.2) - 3 hours
3. Document public APIs (4.3) - 3 hours
4. Remove pyright suppressions (4.4) - 2 hours
5. Add missing dependencies (5.1) - 30 min

### Phase 5: Architecture (Ongoing)
1. Split JarvisLive (6.1) - 2-3 days
2. Split MainWindow (6.2) - 2-3 days
3. Extract config system (6.3) - 1-2 days

---

## TESTING CHECKLIST

After each fix, verify:
- [ ] App starts without errors
- [ ] Voice conversation works (Gemini Live)
- [ ] Wake word detection works
- [ ] Voice interruption works ("Ramma, para de falar")
- [ ] TTS playback works (all engines)
- [ ] Memory persistence works (short & long term)
- [ ] Semantic memory search works
- [ ] Actions/plugins load correctly
- [ ] UI responsive, no flickering
- [ ] No memory leaks (monitor for 30 min)
- [ ] CPU usage reasonable (<10% idle)

---

## NOTES

- All changes should be made incrementally with git commits
- Run existing tests (if any) after each phase
- Consider adding unit tests for critical paths
- Profile memory/CPU before and after major changes