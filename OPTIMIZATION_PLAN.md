# Mark-LVI Optimization Plan

## Overview
This document outlines the key optimization opportunities identified in the Mark-LVI codebase and the implementation plan to address them without losing any functionality.

---

## 1. Config Manager Caching (HIGH IMPACT)

**Problem**: `config_manager.py` reads `api_keys.json` on every getter call (~50+ functions). Each read involves file I/O + JSON parsing.

**Solution**: Add an in-memory cache with explicit invalidation on writes.

**Files**: `memory/config_manager.py`

**Changes**:
- Add module-level `_config_cache` and `_cache_valid` flag
- `load_api_keys()` returns cached data when valid
- All setters (`_patch_config`, `save_*`) invalidate cache
- Add `invalidate_cache()` for external invalidation (e.g., panel apply)

**Expected Improvement**: Eliminates 95%+ of config file reads after first access.

---

## 2. Memory Manager Caching (HIGH IMPACT)

**Problem**: `memory_manager.py` loads `long_term.json` on every operation (load_memory, update_memory, search_memory, format_memory_for_prompt, all_entries_for_ui).

**Solution**: Add in-memory cache with write-through invalidation.

**Files**: `memory/memory_manager.py`

**Changes**:
- Add `_memory_cache` and `_cache_valid` flag
- `load_memory()` returns cached data when valid
- `save_memory()` and `update_memory()` invalidate cache
- `search_memory()` and `format_memory_for_prompt()` use cache

**Expected Improvement**: Eliminates repeated file I/O for memory operations.

---

## 3. Audio Devices - Minor Optimizations (MEDIUM IMPACT)

**Problem**: Good caching already exists but `_transport_works` probe runs synchronously on first access.

**Solution**: 
- Ensure prefetch runs early enough
- Minor error handling improvements

**Files**: `core/audio_devices.py`

---

## 4. RAM Optimizer Tuning (MEDIUM IMPACT)

**Problem**: Intervals are hardcoded; no adaptive behavior based on memory pressure.

**Solution**:
- Add memory-pressure-aware optimization
- Expose configuration for intervals
- Add metrics tracking

**Files**: `core/ram_optimizer.py`

---

## 5. Type Safety Improvements (MEDIUM IMPACT)

**Problem**: Many `Any` types, missing return annotations, dict access without validation.

**Solution**: 
- Add proper type hints to key modules
- Use TypedDict for config structures
- Add runtime validation where critical

**Files**: Multiple

---

## 6. Error Handling Standardization (LOW-MEDIUM IMPACT)

**Problem**: Inconsistent error handling - some bare `except Exception`, some silent failures.

**Solution**:
- Create common error handling utilities
- Standardize logging format
- Add structured error reporting

**Files**: Multiple

---

## 7. Code Consolidation (LOW IMPACT)

**Problem**: Some setter functions in config_manager still do their own read-modify-write instead of using `_patch_config`.

**Solution**: Refactor remaining setters to use `_patch_config` or `_patch_providers`.

**Files**: `memory/config_manager.py`

---

## 8. Provider System - Lazy Import Verification (LOW IMPACT)

**Problem**: Verify all provider modules follow the lazy import pattern correctly.

**Solution**: Audit provider modules for module-level heavy imports.

**Files**: `providers/*.py`

---

## Implementation Order

1. **Config Manager Caching** (immediate, high ROI)
2. **Memory Manager Caching** (immediate, high ROI)  
3. **Code Consolidation in Config Manager** (quick win)
4. **Type Safety** (incremental, ongoing)
5. **RAM Optimizer Enhancements** (feature improvement)
6. **Error Handling** (quality of life)
7. **Audio Devices** (minor polish)
8. **Provider Audit** (verification)

---

## Safety Guarantees

- All changes preserve existing behavior exactly
- Caches are write-through (never stale after write)
- No API changes - internal implementation only
- Comprehensive logging for cache hits/misses during transition
- Easy rollback (delete cache variables)