# pyright: reportCallIssue=false, reportArgumentType=false, reportOptionalMemberAccess=false
# pyright: reportAttributeAccessIssue=false, reportOptionalSubscript=false, reportOptionalCall=false
"""
Semantic Memory for Ramma - Embeddings-based vector search over long-term memory.

Uses sentence-transformers (local, CPU-friendly) for embeddings.
Falls back to keyword search if embeddings unavailable.
TODOS os dados (embeddings, metadados) são criptografados em repouso.
"""

from __future__ import annotations

import json
import pickle
import re
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

# Lazy imports for heavy modules
from core.lazyimport import LazyModule, installed

_NUMPY = installed("numpy")
_SENTENCE_TRANSFORMERS = installed("sentence_transformers")

numpy = LazyModule("numpy") if _NUMPY else None
sentence_transformers = LazyModule("sentence_transformers") if _SENTENCE_TRANSFORMERS else None

from memory.memory_manager import load_memory, _get_cached_memory
from core.security import get_semantic_cache_file, EncryptedFile


# ─── Configuration ──────────────────────────────────────────────────────────────

EMBEDDING_MODEL = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
EMBEDDING_DIM = 384
CACHE_DIR = Path(__file__).resolve().parent / "embeddings_cache"
CACHE_DIR.mkdir(parents=True, exist_ok=True)

# Arquivos criptografados
_ENC_INDEX_FILE = get_semantic_cache_file()  # usa EncryptedFile para JSON
# Para embeddings binários (numpy), usamos arquivo separado criptografado como blob
_ENC_EMBEDDINGS_FILE = CACHE_DIR / "semantic_embeddings.enc.bin"
VERSION = 1


# ─── Data Structures ────────────────────────────────────────────────────────────

@dataclass
class SemanticEntry:
    """A memory entry with embedding."""
    id: str                    # Unique ID: "category/key"
    category: str
    key: str
    text: str                  # Searchable text (value + context)
    embedding: numpy.ndarray      # Vector embedding
    metadata: dict = field(default_factory=dict)
    timestamp: str = field(default_factory=lambda: datetime.now().isoformat())


@dataclass
class SearchResult:
    """Semantic search result."""
    entry: SemanticEntry
    score: float               # Cosine similarity (0-1)
    rank: int


# ─── Global State ────────────────────────────────────────────────────────────────

_model = None
_index: dict[str, SemanticEntry] = {}  # id -> entry
_initialized = False


# ─── Model Loading ──────────────────────────────────────────────────────────────

def _get_model():
    """Lazy-load the sentence transformer model."""
    global _model
    if _model is None:
        try:
            if not sentence_transformers:
                raise ImportError("sentence_transformers not installed")
            from sentence_transformers import SentenceTransformer
            _model = SentenceTransformer(EMBEDDING_MODEL, device='cpu')
            print(f"[SemanticMemory] Loaded model: {EMBEDDING_MODEL}")
        except Exception as e:
            print(f"[SemanticMemory] Failed to load model: {e}")
            _model = False  # Sentinel for "tried and failed"
    return _model if _model is not False else None


def _get_embedding(text: str) -> Optional[numpy.ndarray]:
    """Get embedding for text, or None if unavailable."""
    model = _get_model()
    if model is None:
        return None
    try:
        emb = model.encode(text, convert_to_numpy=True, normalize_embeddings=True)
        return emb.astype(numpy.float32)
    except Exception as e:
        print(f"[SemanticMemory] Embedding failed: {e}")
        return None


# ─── Index Management ───────────────────────────────────────────────────────────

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

            # Get or compute embedding
            emb = _get_embedding(search_text)
            if emb is None:
                continue

            entry_id = f"{category}/{key}"
            index[entry_id] = SemanticEntry(
                id=entry_id,
                category=category,
                key=key,
                text=search_text,
                embedding=emb,
                metadata={
                    "original_value": val,
                    "updated": entry.get("updated", "") if isinstance(entry, dict) else ""
                }
            )

    return index


def _save_index(index: dict[str, SemanticEntry]) -> None:
    """Persist index to disk (criptografado)."""
    try:
        # Save embeddings as encrypted binary blob
        embeddings = {eid: entry.embedding for eid, entry in index.items()}

        # Serializa embeddings para bytes
        import io
        buf = io.BytesIO()
        numpy.savez_compressed(buf, **embeddings)
        embeddings_bytes = buf.getvalue()

        # Criptografa os embeddings
        from core.security import encrypt_data
        encrypted_embeddings = encrypt_data(embeddings_bytes)

        # Salva embeddings criptografados
        _ENC_EMBEDDINGS_FILE.write_text(encrypted_embeddings, encoding="utf-8")

        # Meta salvo via EncryptedFile (JSON criptografado)
        meta = {
            "version": VERSION,
            "model": EMBEDDING_MODEL,
            "dim": EMBEDDING_DIM,
            "count": len(index),
            "updated": datetime.now().isoformat(),
            "entries": {
                eid: {
                    "category": e.category,
                    "key": e.key,
                    "text": e.text,
                    "metadata": e.metadata,
                    "timestamp": e.timestamp
                }
                for eid, e in index.items()
            }
        }

        _ENC_INDEX_FILE.save(meta)

        print(f"[SemanticMemory] Saved encrypted index: {len(index)} entries")
    except Exception as e:
        print(f"[SemanticMemory] Save failed: {e}")


def _load_index() -> dict[str, SemanticEntry]:
    """Load index from disk (descriptografado)."""
    global _index
    try:
        # Carrega meta via EncryptedFile
        meta = _ENC_INDEX_FILE.load()
        if not meta or meta.get("version") != VERSION or meta.get("model") != EMBEDDING_MODEL:
            print("[SemanticMemory] Version/model mismatch or empty, rebuilding")
            return {}

        # Carrega e descriptografa embeddings
        if not _ENC_EMBEDDINGS_FILE.exists():
            print("[SemanticMemory] Embeddings file missing")
            return {}

        from core.security import decrypt_data
        encrypted_embeddings = _ENC_EMBEDDINGS_FILE.read_text(encoding="utf-8")
        embeddings_bytes = decrypt_data(encrypted_embeddings)

        # Deserializa embeddings
        import io
        buf = io.BytesIO(embeddings_bytes)
        data = numpy.load(buf, allow_pickle=False)
        embeddings = {k: data[k] for k in data.files}

        index = {}
        for eid, emb in embeddings.items():
            if eid not in meta["entries"]:
                continue
            m = meta["entries"][eid]
            index[eid] = SemanticEntry(
                id=eid,
                category=m["category"],
                key=m["key"],
                text=m["text"],
                embedding=emb.astype(numpy.float32),
                metadata=m["metadata"],
                timestamp=m["timestamp"]
            )

        print(f"[SemanticMemory] Loaded encrypted index: {len(index)} entries")
        return index
    except Exception as e:
        print(f"[SemanticMemory] Load failed: {e}")
        return {}


def initialize_semantic_memory(force_rebuild: bool = False) -> bool:
    """Initialize or rebuild the semantic index."""
    global _index, _initialized

    if _initialized and not force_rebuild:
        return len(_index) > 0

    # Try to load existing
    if not force_rebuild:
        _index = _load_index()
        if _index:
            _initialized = True
            return True

    # Build fresh
    print("[SemanticMemory] Building index...")
    _index = _build_index()
    if _index:
        _save_index(_index)

    _initialized = True
    return len(_index) > 0


def rebuild_index() -> int:
    """Force rebuild of semantic index."""
    global _index
    _index = _build_index()
    _save_index(_index)
    return len(_index)


# ─── Search ──────────────────────────────────────────────────────────────────────

def cosine_similarity(a: numpy.ndarray, b: numpy.ndarray) -> float:
    """Cosine similarity between normalized vectors."""
    return float(numpy.dot(a, b))


def semantic_search(query: str, top_k: int = 5, min_score: float = 0.3) -> list[SearchResult]:
    """Search memory using semantic similarity."""
    if not _initialized:
        initialize_semantic_memory()

    if not _index:
        return []

    # Get query embedding
    q_emb = _get_embedding(query)
    if q_emb is None:
        return []

    # Score all entries
    scored = []
    for entry in _index.values():
        score = cosine_similarity(q_emb, entry.embedding)
        if score >= min_score:
            scored.append((score, entry))

    # Sort and return top_k
    scored.sort(key=lambda x: x[0], reverse=True)
    return [
        SearchResult(entry=entry, score=score, rank=i)
        for i, (score, entry) in enumerate(scored[:top_k])
    ]


def semantic_search_by_category(query: str, category: str, top_k: int = 5, min_score: float = 0.3) -> list[SearchResult]:
    """Search within a specific memory category."""
    results = semantic_search(query, top_k * 3, min_score)  # Get more, filter
    return [r for r in results if r.entry.category == category][:top_k]


# ─── Hybrid Search (Semantic + Keyword) ──────────────────────────────────────────

def hybrid_search(query: str, top_k: int = 5) -> list[SearchResult]:
    """Combine semantic and keyword search for best recall."""
    # Semantic search
    sem_results = semantic_search(query, top_k, min_score=0.25)

    # Keyword search from memory_manager
    from memory.memory_manager import search_memory
    kw_result = search_memory(query, top_k)

    # Parse keyword results (format: "category/key: value")
    kw_entries = []
    for line in kw_result.split("\n"):
        if ":" in line and not line.startswith("Nothing"):
            parts = line.split(":", 1)
            if len(parts) == 2:
                cat_key = parts[0].strip()
                val = parts[1].strip()
                if "/" in cat_key:
                    cat, key = cat_key.split("/", 1)
                    # Find in index
                    eid = f"{cat}/{key}"
                    if eid in _index:
                        kw_entries.append(_index[eid])

    # Merge results (semantic first, then keyword-only)
    seen = set()
    merged = []
    for r in sem_results:
        if r.entry.id not in seen:
            seen.add(r.entry.id)
            merged.append(r)

    for entry in kw_entries:
        if entry.id not in seen:
            seen.add(entry.id)
            # Score with simple keyword overlap
            q_words = set(query.lower().split())
            t_words = set(entry.text.lower().split())
            overlap = len(q_words & t_words) / max(len(q_words), 1)
            merged.append(SearchResult(entry=entry, score=overlap, rank=len(merged)))

    merged.sort(key=lambda x: x.score, reverse=True)
    return merged[:top_k]


# ─── Convenience Functions ───────────────────────────────────────────────────────

def get_related_memories(query: str, top_k: int = 3) -> str:
    """Get formatted related memories for context injection."""
    results = hybrid_search(query, top_k)
    if not results:
        return ""

    lines = ["[Memórias relacionadas]"]
    for r in results:
        e = r.entry
        val = e.metadata.get("original_value", "")
        lines.append(f"  • {e.category}/{e.key}: {val} (sim: {r.score:.2f})")
    return "\n".join(lines)


def add_to_index(category: str, key: str, value: str) -> bool:
    """Add/update a single entry in the semantic index."""
    global _index

    if not _initialized:
        initialize_semantic_memory()

    text = f"{category} {key} {value}".strip()
    emb = _get_embedding(text)
    if emb is None:
        return False

    eid = f"{category}/{key}"
    _index[eid] = SemanticEntry(
        id=eid,
        category=category,
        key=key,
        text=text,
        embedding=emb,
        metadata={"original_value": value}
    )

    _save_index(_index)
    return True


def remove_from_index(category: str, key: str) -> bool:
    """Remove an entry from the semantic index."""
    global _index
    eid = f"{category}/{key}"
    if eid in _index:
        del _index[eid]
        _save_index(_index)
        return True
    return False


def get_index_stats() -> dict:
    """Get statistics about the semantic index."""
    return {
        "initialized": _initialized,
        "entries": len(_index),
        "categories": len(set(e.category for e in _index.values())),
        "model": EMBEDDING_MODEL,
        "dim": EMBEDDING_DIM,
        "cache_size_mb": round(INDEX_FILE.stat().st_size / 1e6, 2) if INDEX_FILE.exists() else 0
    }


def clear_index() -> None:
    """Clear the entire semantic index (memory and disk)."""
    global _index, _initialized
    _index = {}
    _initialized = True  # Keep initialized to allow re-adding
    if INDEX_FILE.exists():
        INDEX_FILE.unlink()
    print("[SemanticMemory] Index cleared")


# ─── Quick Test ──────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    print("Testing Semantic Memory...")

    # Initialize
    count = initialize_semantic_memory(force_rebuild=True)
    print(f"Indexed {count} entries")

    # Test searches
    test_queries = [
        "meu nome",
        "gosto de café",
        "projeto python",
        "irmã rafaela",
    ]

    for q in test_queries:
        print(f"\nQuery: '{q}'")
        results = hybrid_search(q, 3)
        for r in results:
            e = r.entry
            print(f"  [{r.score:.3f}] {e.category}/{e.key}: {e.metadata.get('original_value', '')[:80]}")

    print(f"\nStats: {get_index_stats()}")