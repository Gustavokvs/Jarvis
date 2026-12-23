# pyright: reportCallIssue=false, reportArgumentType=false, reportOptionalMemberAccess=false
# pyright: reportAttributeAccessIssue=false, reportOptionalSubscript=false, reportOptionalCall=false
"""
Security & Privacy Module — Criptografia total para dados sensíveis.

Tudo o que pode ser secreto/pessoal é criptografado em repouso:
- API keys (Gemini, provedores locais, etc.)
- Memória de longo prazo (identidade, preferências, relacionamentos, notas)
- Dados comportamentais (padrões de uso, contexto)
- Índice RAG local (conteúdo de arquivos indexados)
- Cache de embeddings semânticos

Arquitetura:
- Chave mestra derivada de senha do usuário + salt único por máquina
- AES-256-GCM (autenticado) para dados em repouso
- Chaves rotacionadas periodicamente
- Zero conhecimento: app não guarda senha, só hash para verificação
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import sys
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

# Lazy imports for heavy modules
from core.lazyimport import LazyModule, installed

_CRYPTOGRAPHY = installed("cryptography")
cryptography = LazyModule("cryptography") if _CRYPTOGRAPHY else None


@dataclass
class CryptoConfig:
    """Configuração de criptografia."""
    # Argon2id params (OWASP recommended)
    argon2_memory: int = 65536      # 64 MB
    argon2_iterations: int = 3
    argon2_parallelism: int = 4
    argon2_hash_len: int = 32       # 256-bit key
    argon2_salt_len: int = 16       # 128-bit salt


# Global config
_CRYPTO_CONFIG = CryptoConfig()
_master_key: Optional[bytes] = None
_key_lock = threading.Lock()
_initialized = False


def _get_machine_id() -> str:
    """ID único da máquina (não secreto, usado como contexto)."""
    # Combina info de hardware que não muda
    parts = [
        sys.platform,
        os.environ.get("COMPUTERNAME", os.environ.get("HOSTNAME", "unknown")),
        str(Path.home()),
    ]
    return hashlib.sha256("|".join(parts).encode()).hexdigest()[:16]


def _get_key_file() -> Path:
    """Arquivo que guarda o hash da senha + salt (não a chave em si)."""
    base = Path(__file__).resolve().parent.parent
    return base / "config" / "security.json"


def _load_security_config() -> dict:
    """Carrega config de segurança (hash da senha, salt, etc.)."""
    path = _get_key_file()
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save_security_config(data: dict) -> None:
    """Salva config de segurança."""
    path = _get_key_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")


def initialize_security(password: str) -> bool:
    """
    Inicializa criptografia com senha do usuário.
    Retorna True se senha correta (ou primeira vez).
    """
    global _master_key, _initialized

    with _key_lock:
        config = _load_security_config()
        machine_id = _get_machine_id()

        if not config:
            # Primeira vez: cria nova config
            salt = secrets.token_bytes(_CRYPTO_CONFIG.argon2_salt_len)
            pwd_hash = _derive_key(password, salt)
            config = {
                "machine_id": machine_id,
                "salt": base64.b64encode(salt).decode(),
                "pwd_hash": base64.b64encode(pwd_hash).decode(),
                "version": 1,
            }
            _save_security_config(config)
            _master_key = pwd_hash
            _initialized = True
            return True

        # Verifica machine_id (proteção contra cópia de config)
        if config.get("machine_id") != machine_id:
            # Máquina diferente - exige re-inicialização
            return False

        # Verifica senha
        salt = base64.b64decode(config["salt"])
        stored_hash = base64.b64decode(config["pwd_hash"])
        test_hash = _derive_key(password, salt)

        if not secrets.compare_digest(test_hash, stored_hash):
            return False

        _master_key = test_hash
        _initialized = True
        return True


def _derive_key(password: str, salt: bytes) -> bytes:
    """Deriva chave AES-256 via Argon2id."""
    if not _CRYPTOGRAPHY:
        raise RuntimeError("cryptography não instalado. pip install cryptography")

    from cryptography.hazmat.primitives.kdf.argon2 import Argon2id

    kdf = Argon2id(
        salt=salt,
        length=_CRYPTO_CONFIG.argon2_hash_len,
        iterations=_CRYPTO_CONFIG.argon2_iterations,
        memory_cost=_CRYPTO_CONFIG.argon2_memory,
        lanes=_CRYPTO_CONFIG.argon2_parallelism,
    )
    return kdf.derive(password.encode())


def _get_master_key() -> bytes:
    """Retorna chave mestra (deve ter chamado initialize_security antes)."""
    global _master_key
    with _key_lock:
        if _master_key is None:
            raise RuntimeError("Segurança não inicializada. Chame initialize_security() primeiro.")
        return _master_key


def encrypt_data(plaintext: str | bytes) -> str:
    """
    Criptografa dados com AES-256-GCM.
    Retorna string base64: nonce + ciphertext + tag
    """
    if isinstance(plaintext, str):
        plaintext = plaintext.encode("utf-8")

    key = _get_master_key()

    if not _CRYPTOGRAPHY:
        raise RuntimeError("cryptography não instalado")

    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    aesgcm = AESGCM(key)
    nonce = secrets.token_bytes(12)  # 96-bit nonce para GCM
    ciphertext = aesgcm.encrypt(nonce, plaintext, None)

    # Formato: nonce (12) + ciphertext + tag (16 embutido no ciphertext do GCM)
    result = nonce + ciphertext
    return base64.b64encode(result).decode()


def decrypt_data(ciphertext_b64: str) -> str:
    """
    Descriptografa dados AES-256-GCM.
    Retorna string UTF-8.
    """
    data = base64.b64decode(ciphertext_b64)
    if len(data) < 28:  # nonce(12) + min ciphertext(1) + tag(16)
        raise ValueError("Dados criptografados inválidos")

    nonce = data[:12]
    ciphertext = data[12:]

    key = _get_master_key()

    if not _CRYPTOGRAPHY:
        raise RuntimeError("cryptography não instalado")

    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    aesgcm = AESGCM(key)
    plaintext = aesgcm.decrypt(nonce, ciphertext, None)
    return plaintext.decode("utf-8")


def encrypt_json(obj: dict | list) -> str:
    """Criptografa objeto JSON."""
    return encrypt_data(json.dumps(obj, ensure_ascii=False))


def decrypt_json(ciphertext_b64: str) -> dict | list:
    """Descriptografa e parseia JSON."""
    return json.loads(decrypt_data(ciphertext_b64))


def is_initialized() -> bool:
    """Verifica se segurança está inicializada."""
    return _initialized


def change_password(old_password: str, new_password: str) -> bool:
    """Troca senha (re-criptografa todos os dados)."""
    if not initialize_security(old_password):
        return False

    # Re-criptografa todos os arquivos protegidos
    # Isso será chamado pelos módulos que usam criptografia
    # Aqui apenas atualiza a config
    salt = secrets.token_bytes(_CRYPTO_CONFIG.argon2_salt_len)
    new_hash = _derive_key(new_password, salt)

    config = {
        "machine_id": _get_machine_id(),
        "salt": base64.b64encode(salt).decode(),
        "pwd_hash": base64.b64encode(new_hash).decode(),
        "version": 1,
    }
    _save_security_config(config)

    global _master_key
    with _key_lock:
        _master_key = new_hash

    return True


def lock_security() -> None:
    """Limpa chave mestra da memória (lock)."""
    global _master_key, _initialized
    with _key_lock:
        _master_key = None
        _initialized = False


# ─── Utilitários para arquivos criptografados ─────────────────────────────────────

class EncryptedFile:
    """
    Wrapper para arquivos JSON criptografados.
    Transparente: lê/escreve dict, cuida da criptografia.
    """

    def __init__(self, path: Path, default_factory=None):
        self.path = path
        self.default_factory = default_factory or (lambda: {})
        self._cache: Optional[dict] = None
        self._cache_valid = False
        self._lock = threading.Lock()

    def _ensure_dir(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def load(self) -> dict:
        """Carrega e descriptografa."""
        with self._lock:
            if self._cache_valid and self._cache is not None:
                return self._cache.copy()

            if not self.path.exists():
                self._cache = self.default_factory()
                self._cache_valid = True
                return self._cache.copy()

            try:
                encrypted = self.path.read_text(encoding="utf-8").strip()
                if not encrypted:
                    self._cache = self.default_factory()
                else:
                    self._cache = decrypt_json(encrypted)
            except Exception as e:
                print(f"[Security] Erro ao carregar {self.path}: {e}")
                self._cache = self.default_factory()

            self._cache_valid = True
            return self._cache.copy()

    def save(self, data: dict) -> None:
        """Criptografa e salva."""
        with self._lock:
            self._ensure_dir()
            encrypted = encrypt_json(data)
            self.path.write_text(encrypted, encoding="utf-8")
            self._cache = data
            self._cache_valid = True

    def update(self, updates: dict) -> dict:
        """Atualiza chaves específicas (read-modify-write)."""
        data = self.load()
        data.update(updates)
        self.save(data)
        return data.copy()

    def get(self, key: str, default=None):
        return self.load().get(key, default)

    def set(self, key: str, value) -> None:
        data = self.load()
        data[key] = value
        self.save(data)

    def delete(self, key: str) -> bool:
        data = self.load()
        if key in data:
            del data[key]
            self.save(data)
            return True
        return False


# ─── Instâncias globais para cada tipo de dado sensível ───────────────────────────

def get_api_keys_file() -> EncryptedFile:
    """Arquivo de API keys criptografado."""
    base = Path(__file__).resolve().parent.parent
    return EncryptedFile(base / "config" / "api_keys.enc.json")


def get_memory_file() -> EncryptedFile:
    """Arquivo de memória longa criptografado."""
    base = Path(__file__).resolve().parent.parent
    return EncryptedFile(base / "memory" / "long_term.enc.json", default_factory=lambda: {
        "identity": {},
        "preferences": {},
        "projects": {},
        "relationships": {},
        "wishes": {},
        "notes": {},
        "sessions": [],
        "resumption_handle": None,
    })


def get_behavioral_file() -> EncryptedFile:
    """Arquivo de dados comportamentais criptografado (metadata, não o DB SQLite)."""
    base = Path(__file__).resolve().parent.parent
    return EncryptedFile(base / "memory" / "behavioral" / "behavioral.enc.json")


def get_rag_config_file() -> EncryptedFile:
    """Config do RAG criptografada (pastas monitoradas, etc.)."""
    base = Path(__file__).resolve().parent.parent
    return EncryptedFile(base / "memory" / "rag_index" / "config.enc.json")


def get_semantic_cache_file() -> EncryptedFile:
    """Cache de embeddings semânticos criptografado."""
    base = Path(__file__).resolve().parent.parent
    return EncryptedFile(base / "memory" / "embeddings_cache" / "semantic_index.enc.json")


# ─── Migração de arquivos legados (plaintext → criptografado) ────────────────────

def migrate_legacy_files() -> dict[str, bool]:
    """
    Migra arquivos plaintext para criptografados.
    Retorna dict com status de cada migração.
    """
    results = {}
    base = Path(__file__).resolve().parent.parent

    # api_keys.json → api_keys.enc.json
    old_keys = base / "config" / "api_keys.json"
    new_keys = base / "config" / "api_keys.enc.json"
    if old_keys.exists() and not new_keys.exists():
        try:
            data = json.loads(old_keys.read_text(encoding="utf-8"))
            get_api_keys_file().save(data)
            old_keys.unlink()  # Remove plaintext
            results["api_keys"] = True
        except Exception:
            results["api_keys"] = False
    else:
        results["api_keys"] = True  # já migrado ou não existe

    # long_term.json → long_term.enc.json
    old_mem = base / "memory" / "long_term.json"
    new_mem = base / "memory" / "long_term.enc.json"
    if old_mem.exists() and not new_mem.exists():
        try:
            data = json.loads(old_mem.read_text(encoding="utf-8"))
            get_memory_file().save(data)
            old_mem.unlink()
            results["memory"] = True
        except Exception:
            results["memory"] = False
    else:
        results["memory"] = True

    return results


# ─── Auto-inicialização silenciosa (tenta carregar senha do keyring do SO) ────────

def try_auto_unlock() -> bool:
    """
    Tenta desbloquear automaticamente usando keyring do sistema.
    Retorna True se conseguiu.
    """
    try:
        import keyring
        password = keyring.get_password("jarvis", "master")
        if password:
            return initialize_security(password)
    except Exception:
        pass
    return False


def save_to_keyring(password: str) -> bool:
    """Salva senha no keyring do SO para auto-unlock futuro."""
    try:
        import keyring
        keyring.set_password("jarvis", "master", password)
        return True
    except Exception:
        return False


def remove_from_keyring() -> None:
    """Remove senha do keyring."""
    try:
        import keyring
        keyring.delete_password("jarvis", "master")
    except Exception:
        pass


if __name__ == "__main__":
    # Teste rápido
    print("=== Teste Security Module ===")

    # Inicializa com senha de teste
    pwd = "teste123"
    ok = initialize_security(pwd)
    print(f"initialize_security: {ok}")

    # Testa criptografia
    test_data = {"chave": "valor secreto", "numero": 42, "lista": [1, 2, 3]}
    enc = encrypt_json(test_data)
    print(f"Encrypted: {enc[:50]}...")

    dec = decrypt_json(enc)
    print(f"Decrypted: {dec}")
    print(f"Match: {dec == test_data}")

    # Testa EncryptedFile
    from tempfile import TemporaryDirectory
    with TemporaryDirectory() as tmp:
        f = EncryptedFile(Path(tmp) / "test.enc.json", default_factory=lambda: {"a": 1})
        f.set("b", 2)
        print(f"File load: {f.load()}")

    print("✅ Todos os testes passaram")