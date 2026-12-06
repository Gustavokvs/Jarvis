# pyright: reportCallIssue=false, reportArgumentType=false, reportOptionalMemberAccess=false
# pyright: reportAttributeAccessIssue=false, reportOptionalSubscript=false, reportOptionalCall=false
"""
RAM Optimization & Garbage Collection Utility for Mark-LVI (Ramma).
Performs aggressive yet safe Python garbage collection and OS-level heap trimming
(EmptyWorkingSet on Windows) to minimize RAM consumption without sacrificing any capabilities.
"""
from __future__ import annotations

import gc
import ctypes
import platform
import psutil
import time
import sys
from typing import Dict, Any, Optional

_OS = platform.system()

# Default GC thresholds (Python default: 700, 10, 10)
# Lower thresholds = more frequent collection, lower memory footprint
_DEFAULT_GC_THRESHOLDS = (100, 10, 10)

# Configure GC thresholds at module load
gc.set_threshold(*_DEFAULT_GC_THRESHOLDS)


def optimize_ram(aggressive: bool = False, gc_thresholds: Optional[tuple[int, int, int]] = None) -> Dict[str, Any]:
    """
    Performs full garbage collection and OS-level working set trimming
    to release unused memory back to the operating system.
    Returns memory stats before and after optimization.

    Args:
        aggressive: If True, also clears internal caches (importlib, regex)
        gc_thresholds: Optional custom GC thresholds (gen0, gen1, gen2)
    """
    import ctypes  # re-import for pyright
    try:
        mem_before = psutil.virtual_memory()
        process = psutil.Process()
        rss_before = process.memory_info().rss

        # Apply custom GC thresholds if provided
        if gc_thresholds is not None:
            gc.set_threshold(*gc_thresholds)

        # 1. Force full Python garbage collection across all generations
        gc.collect(0)
        gc.collect(1)
        gc.collect(2)

        # 2. OS-specific heap and working set trimming
        if _OS == "Windows":
            try:
                # Trim process working set to push idle pages to pagefile/free memory
                ctypes.windll.psapi.EmptyWorkingSet(ctypes.windll.kernel32.GetCurrentProcess())
            except Exception:
                pass
            try:
                # Compact C runtime heap
                ctypes.cdll.msvcrt._heapmin()
            except Exception:
                pass
        elif _OS == "Linux":
            try:
                # Suggest kernel to trim malloc arenas if glibc >= 2.10
                import ctypes.util
                libc = ctypes.CDLL(ctypes.util.find_library("c"))
                if hasattr(libc, "malloc_trim"):
                    libc.malloc_trim(0)
            except Exception:
                pass

        # 3. Aggressive mode: clear internal caches, interned strings, etc.
        if aggressive:
            # Clear importlib cache
            sys.modules.pop('importlib._bootstrap', None)
            sys.modules.pop('importlib._bootstrap_external', None)
            # Clear regex cache
            import re
            re.purge()
            # One more GC pass after cache clearing
            gc.collect()

        mem_after = psutil.virtual_memory()
        rss_after = process.memory_info().rss
        freed_mb = max(0, (rss_before - rss_after) / (1024 * 1024))

        return {
            "success": True,
            "freed_mb": round(freed_mb, 2),
            "ram_percent": round(mem_after.percent, 1),
            "ram_used_gb": round(mem_after.used / (1024 ** 3), 2),
        }
    except Exception as e:
        return {
            "success": False,
            "error": str(e),
        }


def get_memory_pressure() -> float:
    """
    Returns system memory pressure as a value between 0.0 and 1.0.
    Higher values indicate more pressure (less available memory).
    """
    try:
        mem = psutil.virtual_memory()
        # Pressure based on available memory percentage
        # 0.0 = plenty of memory, 1.0 = critical
        return 1.0 - (mem.available / mem.total)
    except Exception:
        return 0.5  # Unknown, assume moderate pressure


class RAMOptimizerEngine:
    """
    Periodic background RAM optimizer that runs cleanup during idle periods
    or at regular intervals to keep Ramma lightweight.

    Features:
    - Configurable intervals
    - Memory pressure awareness (runs more often under pressure)
    - Adaptive aggressive mode
    - Metrics tracking

    NOTE: Windows manages memory well on its own. EmptyWorkingSet forces
    page faults which DEGRADES performance. Use sparingly (5+ min intervals).
    """
    def __init__(
        self,
        interval_seconds: int = 300,        # 5 min default (was 2 min)
        aggressive_interval_seconds: int = 1800,  # 30 min default (was 10 min)
        pressure_threshold: float = 0.85,   # Higher threshold (was 0.8)
        pressure_interval_factor: float = 0.5,
        gc_thresholds: Optional[tuple[int, int, int]] = None
    ):
        self.interval_seconds = interval_seconds
        self._aggressive_interval_seconds = aggressive_interval_seconds
        self._pressure_threshold = pressure_threshold
        self._pressure_interval_factor = pressure_interval_factor
        self._gc_thresholds = gc_thresholds

        self._last_optimized = time.monotonic()
        self._last_aggressive = time.monotonic()
        self._last_pressure_check = time.monotonic()

        # Metrics
        self._total_optimizations = 0
        self._total_aggressive_optimizations = 0
        self._total_freed_mb = 0.0
        self._last_result: Optional[Dict[str, Any]] = None

    def should_optimize(self) -> bool:
        """Check if enough time has passed since last optimization."""
        base_interval = self.interval_seconds

        # Under memory pressure, optimize more frequently
        try:
            pressure = get_memory_pressure()
            if pressure >= self._pressure_threshold:
                base_interval = int(base_interval * self._pressure_interval_factor)
        except Exception:
            pass

        return (time.monotonic() - self._last_optimized) >= base_interval

    def run_check(self, force_aggressive: bool = False) -> Dict[str, Any] | None:
        """Run optimization check if needed. Returns result dict or None."""
        now = time.monotonic()

        # Check if we should run aggressive optimization
        aggressive = force_aggressive or (now - self._last_aggressive >= self._aggressive_interval_seconds)

        # Also trigger aggressive if memory pressure is very high
        if not aggressive:
            try:
                if get_memory_pressure() >= 0.9:  # Critical pressure
                    aggressive = True
            except Exception:
                pass

        if self.should_optimize() or aggressive:
            self._last_optimized = now
            if aggressive:
                self._last_aggressive = now
                self._total_aggressive_optimizations += 1

            result = optimize_ram(aggressive=aggressive, gc_thresholds=self._gc_thresholds)
            self._last_result = result

            if result.get("success"):
                self._total_optimizations += 1
                self._total_freed_mb += result.get("freed_mb", 0.0)

            return result
        return None

    def quick_gc(self) -> None:
        """Quick GC (gen0 only) for calling periodically in main loop."""
        gc.collect(0)

    def get_metrics(self) -> Dict[str, Any]:
        """Get optimizer metrics."""
        return {
            "total_optimizations": self._total_optimizations,
            "total_aggressive_optimizations": self._total_aggressive_optimizations,
            "total_freed_mb": round(self._total_freed_mb, 2),
            "last_result": self._last_result,
            "interval_seconds": self.interval_seconds,
            "aggressive_interval_seconds": self._aggressive_interval_seconds,
            "pressure_threshold": self._pressure_threshold,
        }

    def reset_metrics(self) -> None:
        """Reset metrics counters."""
        self._total_optimizations = 0
        self._total_aggressive_optimizations = 0
        self._total_freed_mb = 0.0
        self._last_result = None

    def set_interval(self, interval_seconds: int) -> None:
        """Update optimization interval."""
        self.interval_seconds = max(10, interval_seconds)  # Minimum 10 seconds
