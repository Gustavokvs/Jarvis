# pyright: reportCallIssue=false, reportArgumentType=false, reportOptionalMemberAccess=false
# pyright: reportAttributeAccessIssue=false, reportOptionalSubscript=false, reportOptionalCall=false
"""
Local RAG — Busca semântica 100% offline em arquivos locais.

Indexa: PDFs, código, markdown, texto, docs, emails.
Embedding: BGE-M3 (sentence-transformers) — 50+ línguas, CPU ~200ms/query.
Vector store: FAISS (local, rápido, sem servidor).
Indexação incremental via watchdog (só re-indexa o que mudou).
TODOS os dados (índice FAISS, metadados, hashes, config) são criptografados em repouso.
"""

from __future__ import annotations

import json
import os
import pickle
import threading
import time
import hashlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Dict, Optional, Any, Tuple
from datetime import datetime

# ── Lazy imports ──────────────────────────────────────────────────────────────
from core.lazyimport import LazyModule, installed

_NUMPY = installed("numpy")
_TORCH = installed("torch")
_FAISS = installed("faiss")
_SENTENCE_TRANSFORMERS = installed("sentence_transformers")
_WATCHDOG = installed("watchdog")

numpy = LazyModule("numpy") if _NUMPY else None
torch = LazyModule("torch") if _TORCH else None
faiss = LazyModule("faiss") if _FAISS else None
sentence_transformers = LazyModule("sentence_transformers") if _SENTENCE_TRANSFORMERS else None
watchdog = LazyModule("watchdog") if _WATCHDOG else None

from core.security import EncryptedFile, encrypt_data, decrypt_data


# ── Config ────────────────────────────────────────────────────────────────────

BASE_DIR = Path(__file__).resolve().parent.parent
INDEX_DIR = BASE_DIR / "memory" / "rag_index"
INDEX_DIR.mkdir(parents=True, exist_ok=True)

# Arquivos criptografados
_ENC_INDEX_FILE = INDEX_DIR / "faiss.enc.index"      # FAISS index criptografado
_ENC_META_FILE = EncryptedFile(INDEX_DIR / "metadata.enc.json")      # metadados JSON criptografado
_ENC_HASH_FILE = EncryptedFile(INDEX_DIR / "file_hashes.enc.json")   # hashes JSON criptografado
_ENC_CONFIG_FILE = EncryptedFile(INDEX_DIR / "config.enc.json")      # config JSON criptografado

DEFAULT_WATCH_FOLDERS = [
    str(Path.home() / "Documents"),
    str(Path.home() / "Desktop"),
    str(Path.home() / "Downloads"),
    str(BASE_DIR),  # o próprio projeto
]

SUPPORTED_EXTENSIONS = {
    ".txt", ".md", ".py", ".js", ".ts", ".jsx", ".tsx", ".json", ".yaml", ".yml",
    ".html", ".css", ".scss", ".sql", ".sh", ".bat", ".ps1", ".rs", ".go",
    ".java", ".kt", ".cpp", ".c", ".h", ".hpp", ".cs", ".php", ".rb", ".pl",
    ".lua", ".r", ".jl", ".swift", ".dart", ".vue", ".svelte", ".astro",
    ".pdf", ".docx", ".doc", ".rtf", ".odt", ".tex",
    ".csv", ".tsv", ".xml", ".ini", ".cfg", ".conf", ".toml",
    ".log", ".env", ".example", ".template",
}

CHUNK_SIZE = 512          # tokens aprox por chunk
CHUNK_OVERLAP = 64        # overlap entre chunks
EMBEDDING_MODEL = "BAAI/bge-m3"  # 1024 dim, 50+ línguas, CPU-friendly
EMBEDDING_DIM = 1024
MAX_FILE_SIZE_MB = 50     # ignora arquivos maiores
INDEX_BATCH_SIZE = 32     # batch para embedding


@dataclass
class RAGConfig:
    watch_folders: List[str] = field(default_factory=lambda: DEFAULT_WATCH_FOLDERS.copy())
    extensions: List[str] = field(default_factory=lambda: list(SUPPORTED_EXTENSIONS))
    chunk_size: int = CHUNK_SIZE
    chunk_overlap: int = CHUNK_OVERLAP
    embedding_model: str = EMBEDDING_MODEL
    max_file_size_mb: int = MAX_FILE_SIZE_MB
    auto_index: bool = True
    index_interval_seconds: int = 300  # 5 min


@dataclass
class DocumentChunk:
    id: str
    file_path: str
    content: str
    chunk_index: int
    start_char: int
    end_char: int
    file_mtime: float
    file_hash: str
    metadata: Dict[str, Any] = field(default_factory=dict)


# ── Text Extractors ───────────────────────────────────────────────────────────

def extract_text(file_path: Path) -> Optional[str]:
    """Extrai texto de arquivo conforme extensão."""
    ext = file_path.suffix.lower()

    try:
        if ext in {".txt", ".md", ".py", ".js", ".ts", ".jsx", ".tsx", ".json",
                   ".yaml", ".yml", ".html", ".css", ".scss", ".sql", ".sh",
                   ".bat", ".ps1", ".rs", ".go", ".java", ".kt", ".cpp", ".c",
                   ".h", ".hpp", ".cs", ".php", ".rb", ".pl", ".lua", ".r",
                   ".jl", ".swift", ".dart", ".vue", ".svelte", ".astro",
                   ".xml", ".ini", ".cfg", ".conf", ".toml", ".log", ".env",
                   ".example", ".template", ".csv", ".tsv"}:
            return file_path.read_text(encoding="utf-8", errors="ignore")

        elif ext == ".pdf":
            return _extract_pdf(file_path)

        elif ext in {".docx", ".doc"}:
            return _extract_docx(file_path)

        elif ext == ".rtf":
            return _extract_rtf(file_path)

        elif ext == ".odt":
            return _extract_odt(file_path)

    except Exception as e:
        print(f"[LocalRAG] Erro ao extrair {file_path}: {e}")

    return None


def _extract_pdf(path: Path) -> Optional[str]:
    try:
        import fitz  # PyMuPDF
        doc = fitz.open(path)
        text = "\n".join(page.get_text() for page in doc)
        doc.close()
        return text
    except Exception:
        try:
            import pdfplumber
            with pdfplumber.open(path) as pdf:
                return "\n".join(page.extract_text() or "" for page in pdf.pages)
        except Exception:
            return None


def _extract_docx(path: Path) -> Optional[str]:
    try:
        from docx import Document
        doc = Document(path)
        return "\n".join(p.text for p in doc.paragraphs)
    except Exception:
        return None


def _extract_rtf(path: Path) -> Optional[str]:
    try:
        from striprtf.striprtf import rtf_to_text
        return rtf_to_text(path.read_text(encoding="utf-8", errors="ignore"))
    except Exception:
        return None


def _extract_odt(path: Path) -> Optional[str]:
    try:
        from odf.opendocument import load
        from odf.text import P
        doc = load(path)
        return "\n".join(p.firstChild.data for p in doc.getElementsByType(P) if p.firstChild)
    except Exception:
        return None


# ── Chunking ──────────────────────────────────────────────────────────────────

def chunk_text(text: str, chunk_size: int = CHUNK_SIZE, overlap: int = CHUNK_OVERLAP) -> List[Tuple[str, int, int]]:
    """
    Divide texto em chunks com overlap.
    Retorna lista de (chunk_text, start_char, end_char).
    """
    if not text or not text.strip():
        return []

    # Normaliza whitespace
    text = " ".join(text.split())
    tokens = text.split()  # aproximação simples por palavras

    if len(tokens) <= chunk_size:
        return [(text, 0, len(text))]

    chunks = []
    start = 0
    while start < len(tokens):
        end = min(start + chunk_size, len(tokens))
        chunk_tokens = tokens[start:end]
        chunk_text = " ".join(chunk_tokens)

        # Calcula posições no texto original
        char_start = len(" ".join(tokens[:start])) + (1 if start > 0 else 0)
        char_end = char_start + len(chunk_text)

        chunks.append((chunk_text, char_start, char_end))

        if end >= len(tokens):
            break
        start = end - overlap

    return chunks


def file_hash(path: Path) -> str:
    """Hash rápido do arquivo (tamanho + mtime + hash parcial)."""
    stat = path.stat()
    # Hash dos primeiros 64KB + últimos 64KB + tamanho + mtime
    h = hashlib.md5()
    h.update(str(stat.st_size).encode())
    h.update(str(stat.st_mtime).encode())
    try:
        with open(path, "rb") as f:
            h.update(f.read(65536))
            f.seek(max(0, stat.st_size - 65536))
            h.update(f.read(65536))
    except Exception:
        pass
    return h.hexdigest()


# ── Embedder ──────────────────────────────────────────────────────────────────

class LocalEmbedder:
    """Wrapper para sentence-transformers com cache e batch."""

    _instance: Optional["LocalEmbedder"] = None
    _lock = threading.Lock()

    def __new__(cls, model_name: str = EMBEDDING_MODEL):
        with cls._lock:
            if cls._instance is None:
                cls._instance = super().__new__(cls)
                cls._instance._initialized = False
            return cls._instance

    def __init__(self, model_name: str = EMBEDDING_MODEL):
        if self._initialized:
            return
        if not _SENTENCE_TRANSFORMERS:
            raise RuntimeError("sentence-transformers não instalado. pip install sentence-transformers")
        if not _TORCH:
            raise RuntimeError("torch não instalado. pip install torch")

        self.model_name = model_name
        self._model = None
        self._device = "cpu"
        self._load_model()
        self._initialized = True

    def _load_model(self):
        print(f"[LocalRAG] Carregando modelo de embedding: {self.model_name}...")
        start = time.time()
        self._model = sentence_transformers.SentenceTransformer(self.model_name, device=self._device)
        print(f"[LocalRAG] Modelo carregado em {time.time() - start:.1f}s")

    def embed(self, texts: List[str], batch_size: int = INDEX_BATCH_SIZE, show_progress: bool = False) -> "numpy.ndarray":
        """Gera embeddings para lista de textos."""
        if not texts:
            return numpy.array([]).reshape(0, EMBEDDING_DIM)

        embeddings = self._model.encode(
            texts,
            batch_size=batch_size,
            show_progress_bar=show_progress,
            convert_to_numpy=True,
            normalize_embeddings=True  # para cosine similarity via inner product
        )
        return embeddings.astype(numpy.float32)

    def embed_single(self, text: str) -> "numpy.ndarray":
        return self.embed([text])[0]


# ── FAISS Index ────────────────────────────────────────────────────────────────

class FAISSIndex:
    """Wrapper para índice FAISS com persistência."""

    def __init__(self, dim: int = EMBEDDING_DIM):
        if not _FAISS:
            raise RuntimeError("faiss-cpu não instalado. pip install faiss-cpu")
        self.dim = dim
        self.index = faiss.IndexFlatIP(dim)  # Inner Product = Cosine (já normalizado)
        self._id_to_chunk: Dict[int, DocumentChunk] = {}
        self._next_id = 0

    def add(self, embeddings: "numpy.ndarray", chunks: List[DocumentChunk]) -> List[int]:
        """Adiciona embeddings e retorna IDs atribuídos."""
        ids = list(range(self._next_id, self._next_id + len(chunks)))
        self.index.add(embeddings)
        for i, chunk in zip(ids, chunks):
            self._id_to_chunk[i] = chunk
        self._next_id += len(chunks)
        return ids

    def search(self, query_embedding: "numpy.ndarray", k: int = 5) -> List[Tuple[DocumentChunk, float]]:
        """Busca k vizinhos mais próximos. Retorna [(chunk, score), ...]."""
        if self.index.ntotal == 0:
            return []

        k = min(k, self.index.ntotal)
        scores, indices = self.index.search(query_embedding.reshape(1, -1), k)

        results = []
        for idx, score in zip(indices[0], scores[0]):
            if idx >= 0 and idx in self._id_to_chunk:
                results.append((self._id_to_chunk[idx], float(score)))
        return results

    def remove_by_file(self, file_path: str) -> int:
        """Remove todos chunks de um arquivo. FAISS não suporta delete direto, reconstrói."""
        to_remove = [idx for idx, chunk in self._id_to_chunk.items() if chunk.file_path == file_path]
        if not to_remove:
            return 0

        # Reconstrói índice sem os removidos
        keep_chunks = [c for idx, c in self._id_to_chunk.items() if idx not in to_remove]
        self.index = faiss.IndexFlatIP(self.dim)
        self._id_to_chunk = {}
        self._next_id = 0

        if keep_chunks:
            embedder = LocalEmbedder()
            texts = [c.content for c in keep_chunks]
            embs = embedder.embed(texts)
            self.add(embs, keep_chunks)

        return len(to_remove)

    def save(self):
        """Salva índice FAISS e metadados criptografados."""
        # Salva FAISS index em arquivo temporário e depois criptografa
        import tempfile
        with tempfile.NamedTemporaryFile(suffix=".index", delete=False) as tmp:
            tmp_path = Path(tmp.name)
        try:
            faiss.write_index(self.index, str(tmp_path))
            # Criptografa o arquivo do índice
            index_data = tmp_path.read_bytes()
            encrypted_index = encrypt_data(index_data)
            _ENC_INDEX_FILE.write_text(encrypted_index, encoding="utf-8")
        finally:
            if tmp_path.exists():
                tmp_path.unlink()

        # Salva metadados criptografados
        meta = {
            "next_id": self._next_id,
            "chunks": {str(k): {
                "id": v.id,
                "file_path": v.file_path,
                "content": v.content,
                "chunk_index": v.chunk_index,
                "start_char": v.start_char,
                "end_char": v.end_char,
                "file_mtime": v.file_mtime,
                "file_hash": v.file_hash,
                "metadata": v.metadata,
            } for k, v in self._id_to_chunk.items()}
        }
        _ENC_META_FILE.save(meta)

    @classmethod
    def load(cls) -> "FAISSIndex":
        obj = cls()
        # Carrega índice FAISS criptografado
        if _ENC_INDEX_FILE.exists():
            try:
                encrypted_index = _ENC_INDEX_FILE.read_text(encoding="utf-8").strip()
                if encrypted_index:
                    index_data = decrypt_data(encrypted_index)
                    import tempfile
                    with tempfile.NamedTemporaryFile(suffix=".index", delete=False) as tmp:
                        tmp_path = Path(tmp.name)
                    try:
                        tmp_path.write_bytes(index_data)
                        obj.index = faiss.read_index(str(tmp_path))
                    finally:
                        if tmp_path.exists():
                            tmp_path.unlink()
            except Exception as e:
                print(f"[LocalRAG] Erro ao carregar índice criptografado: {e}")

        # Carrega metadados criptografados
        meta = _ENC_META_FILE.load()
        if meta:
            obj._next_id = meta.get("next_id", 0)
            for k, v in meta.get("chunks", {}).items():
                obj._id_to_chunk[int(k)] = DocumentChunk(**v)
        return obj

    def stats(self) -> Dict:
        return {
            "total_chunks": self.index.ntotal,
            "unique_files": len(set(c.file_path for c in self._id_to_chunk.values())),
            "dim": self.dim,
        }


# ── Indexer (background) ──────────────────────────────────────────────────────

class LocalRAGIndexer:
    """Indexador em background com watchdog para updates incrementais."""

    def __init__(self, config: RAGConfig):
        # Tenta carregar config salvo, senão usa o passado
        saved_config = _ENC_CONFIG_FILE.read_json()
        if saved_config:
            # Mescla config salvo com o passado (prioriza passado para novos valores)
            merged = {**saved_config, **config.__dict__}
            self.config = RAGConfig(**merged)
        else:
            self.config = config
        self.index = FAISSIndex()
        self.file_hashes: Dict[str, str] = {}
        self._running = False
        self._thread: Optional[threading.Thread] = None
        self._watcher: Optional[Any] = None
        self._lock = threading.Lock()
        self._last_full_index = 0
        self._load_state()

    def _load_state(self):
        """Carrega índice, hashes e config do disco (criptografados)."""
        if _ENC_INDEX_FILE.exists() and _ENC_META_FILE.path.exists():
            print("[LocalRAG] Carregando índice existente...")
            self.index = FAISSIndex.load()
            print(f"[LocalRAG] Índice carregado: {self.index.stats()}")

        hashes = _ENC_HASH_FILE.read_json()
        if hashes:
            self.file_hashes = hashes

        # Salva config atual (para persistir watch_folders adicionados em runtime)
        self._save_config()

    def _save_state(self):
        """Salva índice e hashes no disco (criptografados)."""
        with self._lock:
            self.index.save()
            _ENC_HASH_FILE.write_json(self.file_hashes)

    def _save_config(self):
        """Salva configuração (watch_folders, etc.) criptografada."""
        config_dict = {
            "watch_folders": self.config.watch_folders,
            "extensions": self.config.extensions,
            "chunk_size": self.config.chunk_size,
            "chunk_overlap": self.config.chunk_overlap,
            "embedding_model": self.config.embedding_model,
            "max_file_size_mb": self.config.max_file_size_mb,
            "auto_index": self.config.auto_index,
            "index_interval_seconds": self.config.index_interval_seconds,
        }
        _ENC_CONFIG_FILE.write_json(config_dict)

    def _should_index_file(self, path: Path) -> bool:
        if not path.is_file():
            return False
        if path.suffix.lower() not in self.config.extensions:
            return False
        try:
            if path.stat().st_size > self.config.max_file_size_mb * 1024 * 1024:
                return False
        except Exception:
            return False
        # Ignora arquivos ocultos, __pycache__, .git, node_modules, venv
        parts = path.parts
        if any(p.startswith(".") for p in parts):
            return False
        if any(p in {"__pycache__", ".git", "node_modules", ".venv", "venv", "env",
                     "dist", "build", ".pytest_cache", ".ruff_cache", "__pycache__"} for p in parts):
            return False
        return True

    def _scan_files(self) -> List[Path]:
        """Escaneia pastas configuradas por arquivos indexáveis."""
        files = []
        for folder in self.config.watch_folders:
            p = Path(folder).expanduser()
            if not p.exists():
                continue
            for f in p.rglob("*"):
                if self._should_index_file(f):
                    files.append(f)
        return files

    def _process_file(self, path: Path) -> List[DocumentChunk]:
        """Processa um arquivo: extrai texto, chunking, cria DocumentChunks."""
        text = extract_text(path)
        if not text or not text.strip():
            return []

        chunks_data = chunk_text(text, self.config.chunk_size, self.config.chunk_overlap)
        if not chunks_data:
            return []

        file_hash_val = file_hash(path)
        mtime = path.stat().st_mtime

        chunks = []
        for i, (content, start, end) in enumerate(chunks_data):
            chunk_id = hashlib.md5(f"{path}:{i}:{file_hash_val}".encode()).hexdigest()[:16]
            chunks.append(DocumentChunk(
                id=chunk_id,
                file_path=str(path),
                content=content,
                chunk_index=i,
                start_char=start,
                end_char=end,
                file_mtime=mtime,
                file_hash=file_hash_val,
                metadata={"extension": path.suffix.lower(), "folder": str(path.parent)}
            ))
        return chunks

    def index_file(self, path: Path) -> int:
        """Indexa (ou re-indexa) um único arquivo."""
        if not self._should_index_file(path):
            return 0

        current_hash = file_hash(path)
        if self.file_hashes.get(str(path)) == current_hash:
            return 0  # não mudou

        # Remove chunks antigos se existirem
        removed = self.index.remove_by_file(str(path))
        if removed:
            print(f"[LocalRAG] Re-indexando (atualizado): {path} ({removed} chunks removidos)")

        # Processa e adiciona novos chunks
        chunks = self._process_file(path)
        if not chunks:
            return 0

        embedder = LocalEmbedder()
        texts = [c.content for c in chunks]
        embeddings = embedder.embed(texts)

        with self._lock:
            self.index.add(embeddings, chunks)
            self.file_hashes[str(path)] = current_hash

        print(f"[LocalRAG] Indexado: {path} ({len(chunks)} chunks)")
        return len(chunks)

    def full_index(self, force: bool = False) -> int:
        """Indexação completa de todas as pastas."""
        now = time.time()
        if not force and now - self._last_full_index < self.config.index_interval_seconds:
            return 0

        print("[LocalRAG] Iniciando indexação completa...")
        start = time.time()
        files = self._scan_files()
        total_chunks = 0

        for f in files:
            total_chunks += self.index_file(f)

        self._save_state()
        self._last_full_index = now
        elapsed = time.time() - start
        print(f"[LocalRAG] Indexação completa: {len(files)} arquivos, {total_chunks} chunks em {elapsed:.1f}s")
        return total_chunks

    def incremental_index(self) -> int:
        """Indexação incremental: só arquivos novos/modificados."""
        files = self._scan_files()
        total_chunks = 0
        for f in files:
            total_chunks += self.index_file(f)
        if total_chunks > 0:
            self._save_state()
        return total_chunks

    def remove_file(self, path: Path):
        """Remove arquivo do índice."""
        removed = self.index.remove_by_file(str(path))
        if removed:
            self.file_hashes.pop(str(path), None)
            self._save_state()
            print(f"[LocalRAG] Removido do índice: {path} ({removed} chunks)")

    def start_watcher(self):
        """Inicia watchdog para monitorar mudanças em tempo real."""
        if not _WATCHDOG:
            print("[LocalRAG] watchdog não instalado, monitoramento desabilitado")
            return
        if self._watcher:
            return

        class Handler(watchdog.events.FileSystemEventHandler):
            def __init__(self, indexer):
                self.indexer = indexer
                self._debounce: Dict[str, float] = {}

            def _debounced(self, path: str, delay: float = 2.0) -> bool:
                now = time.time()
                if path in self._debounce and now - self._debounce[path] < delay:
                    return True
                self._debounce[path] = now
                return False

            def on_created(self, event):
                if not event.is_directory:
                    p = Path(event.src_path)
                    if self.indexer._should_index_file(p) and not self._debounced(str(p)):
                        self.indexer.index_file(p)
                        self.indexer._save_state()

            def on_modified(self, event):
                if not event.is_directory:
                    p = Path(event.src_path)
                    if self.indexer._should_index_file(p) and not self._debounced(str(p)):
                        self.indexer.index_file(p)
                        self.indexer._save_state()

            def on_deleted(self, event):
                if not event.is_directory:
                    p = Path(event.src_path)
                    self.indexer.remove_file(p)

            def on_moved(self, event):
                self.on_deleted(type('obj', (object,), {'src_path': event.src_path, 'is_directory': False})())
                self.on_created(type('obj', (object,), {'src_path': event.dest_path, 'is_directory': False})())

        self._watcher = watchdog.observers.Observer()
        for folder in self.config.watch_folders:
            p = Path(folder).expanduser()
            if p.exists():
                self._watcher.schedule(Handler(self), str(p), recursive=True)
        self._watcher.start()
        print("[LocalRAG] Watchdog iniciado")

    def stop_watcher(self):
        if self._watcher:
            self._watcher.stop()
            self._watcher.join()
            self._watcher = None
            print("[LocalRAG] Watchdog parado")

    def search(self, query: str, k: int = 5) -> List[Tuple[DocumentChunk, float]]:
        """Busca semântica."""
        embedder = LocalEmbedder()
        query_emb = embedder.embed_single(query)
        return self.index.search(query_emb, k)

    def get_stats(self) -> Dict:
        stats = self.index.stats()
        stats["watch_folders"] = self.config.watch_folders
        stats["indexed_files"] = len(self.file_hashes)
        return stats


# ── Global instance ───────────────────────────────────────────────────────────

_indexer: Optional[LocalRAGIndexer] = None
_indexer_lock = threading.Lock()


def get_indexer(config: Optional[RAGConfig] = None) -> LocalRAGIndexer:
    global _indexer
    with _indexer_lock:
        if _indexer is None:
            _indexer = LocalRAGIndexer(config or RAGConfig())
            # Inicia indexação inicial em background
            threading.Thread(target=_indexer.full_index, daemon=True, name="LocalRAG-InitialIndex").start()
            if _indexer.config.auto_index:
                _indexer.start_watcher()
        return _indexer


def shutdown_indexer():
    global _indexer
    with _indexer_lock:
        if _indexer:
            _indexer.stop_watcher()
            _indexer._save_state()
            _indexer = None


# ── Tool Handler ──────────────────────────────────────────────────────────────

def local_rag_tool(
    parameters: dict,
    response=None,
    player=None,
    session_memory=None
) -> str:
    """
    Busca semântica local (RAG) em arquivos indexados.

    Operações:
    - search: busca por query, retorna top-k chunks com citações
    - stats: mostra estatísticas do índice
    - reindex: força re-indexação completa
    - incremental: indexação incremental
    - add_folder: adiciona pasta aos watch folders
    - remove_folder: remove pasta dos watch folders
    """
    params = parameters or {}
    op = params.get("operation", "search").lower()

    indexer = get_indexer()

    if op == "search":
        query = params.get("query", "").strip()
        k = params.get("max_results", 5)
        if not query:
            return "Forneça uma query para buscar (parâmetro 'query')"

        results = indexer.search(query, k)
        if not results:
            return "Nenhum resultado encontrado. O índice pode estar vazio — tente 'reindex' ou 'incremental'."

        lines = [f"🔍 **Resultados para:** \"{query}\" ({len(results)} encontrado(s))"]
        for i, (chunk, score) in enumerate(results, 1):
            # Trunca conteúdo para exibição
            preview = chunk.content[:300].replace("\n", " ")
            if len(chunk.content) > 300:
                preview += "..."
            lines.append(f"\n**{i}.** [{score:.3f}] `{Path(chunk.file_path).name}` (chunk {chunk.chunk_index})")
            lines.append(f"    📁 `{chunk.file_path}`")
            lines.append(f"    📄 {preview}")
        return "\n".join(lines)

    elif op == "stats":
        stats = indexer.get_stats()
        lines = ["📊 **Estatísticas do Local RAG**"]
        lines.append(f"  • Chunks indexados: {stats['total_chunks']}")
        lines.append(f"  • Arquivos únicos: {stats['unique_files']}")
        lines.append(f"  • Arquivos no hash map: {stats['indexed_files']}")
        lines.append(f"  • Dimensão embedding: {stats['dim']}")
        lines.append(f"  • Pastas monitoradas: {len(stats['watch_folders'])}")
        for f in stats['watch_folders']:
            lines.append(f"    - {f}")
        return "\n".join(lines)

    elif op == "reindex":
        threading.Thread(target=lambda: indexer.full_index(force=True), daemon=True, name="LocalRAG-Reindex").start()
        return "🔄 Re-indexação completa iniciada em background. Verifique stats em alguns minutos."

    elif op == "incremental":
        count = indexer.incremental_index()
        return f"✅ Indexação incremental concluída: {count} novos chunks adicionados."

    elif op == "add_folder":
        folder = params.get("folder", "").strip()
        if not folder:
            return "Forneça o caminho da pasta (parâmetro 'folder')"
        p = Path(folder).expanduser()
        if not p.exists():
            return f"Pasta não existe: {folder}"
        if str(p) not in indexer.config.watch_folders:
            indexer.config.watch_folders.append(str(p))
            indexer.start_watcher()  # reinicia watcher com nova pasta
            indexer._save_config()  # persiste config criptografada
            return f"✅ Pasta adicionada: {p}"
        return f"Pasta já monitorada: {p}"

    elif op == "remove_folder":
        folder = params.get("folder", "").strip()
        if not folder:
            return "Forneça o caminho da pasta (parâmetro 'folder')"
        p = str(Path(folder).expanduser())
        if p in indexer.config.watch_folders:
            indexer.config.watch_folders.remove(p)
            indexer.start_watcher()  # reinicia
            indexer._save_config()  # persiste config criptografada
            return f"✅ Pasta removida: {p}"
        return f"Pasta não estava sendo monitorada: {p}"

    return "Operações: search(query, max_results), stats, reindex, incremental, add_folder(folder), remove_folder(folder)"


PLUGIN = {
    "name": "local_rag",
    "description": "Busca semântica 100% offline em arquivos locais (PDFs, código, docs, notas). Usa BGE-M3 + FAISS. Operações: search(query, max_results=5), stats, reindex, incremental, add_folder(folder), remove_folder(folder). Ideal para: 'procura no meu código', 'acha aquele PDF sobre X', 'o que eu escrevi sobre Y'.",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "operation": {"type": "STRING", "description": "search | stats | reindex | incremental | add_folder | remove_folder"},
            "query": {"type": "STRING", "description": "Texto para busca semântica (search)"},
            "max_results": {"type": "INTEGER", "description": "Número de resultados (default 5)"},
            "folder": {"type": "STRING", "description": "Caminho da pasta (add_folder/remove_folder)"},
        },
        "required": ["operation"],
    },
    "handler": local_rag_tool,
}


# ── Standalone test ───────────────────────────────────────────────────────────

if __name__ == "__main__":
    import sys

    if not _SENTENCE_TRANSFORMERS or not _FAISS:
        print("Dependências faltando: pip install sentence-transformers faiss-cpu")
        sys.exit(1)

    print("=== Teste Local RAG ===")
    indexer = get_indexer()

    # Aguarda indexação inicial
    time.sleep(3)

    # Stats
    print("\n--- Stats ---")
    print(indexer.get_stats())

    # Busca teste
    if len(sys.argv) > 1:
        query = " ".join(sys.argv[1:])
        print(f"\n--- Busca: {query} ---")
        results = indexer.search(query, 3)
        for chunk, score in results:
            print(f"  [{score:.3f}] {chunk.file_path}#{chunk.chunk_index}: {chunk.content[:100]}...")


# Required by plugin loader
run = local_rag_tool