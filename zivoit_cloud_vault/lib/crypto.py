# Part of ZivoIT Cloud Vault. See LICENSE file for full copyright and licensing details.
"""Streaming, authenticated client-side encryption (AES-256-GCM).

File format ``ZCV1``::

    MAGIC(4) | { NONCE(12) | LEN(4, big endian) | CIPHERTEXT+TAG(LEN) }*

Every chunk is authenticated with an additional data block containing the
magic, the chunk index and a "final" flag. Re-ordering, dropping or
truncating chunks is therefore detected on decryption.
"""
import base64
import os
import struct

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

MAGIC = b'ZCV1'
CHUNK_SIZE = 4 * 1024 * 1024
NONCE_SIZE = 12
TAG_SIZE = 16


class DecryptionError(Exception):
    pass


def generate_key() -> str:
    """Return a new random 256-bit key encoded in urlsafe base64."""
    return base64.urlsafe_b64encode(os.urandom(32)).decode()


def _decode_key(key: str) -> bytes:
    try:
        raw = base64.urlsafe_b64decode(key.encode())
    except Exception as e:  # noqa: BLE001
        raise ValueError("Invalid encryption key encoding") from e
    if len(raw) != 32:
        raise ValueError("Encryption key must be 32 bytes (AES-256)")
    return raw


def _aad(index: int, final: bool) -> bytes:
    return MAGIC + struct.pack('>QB', index, 1 if final else 0)


def encrypt_stream(key: str, src, dst, chunk_size: int = CHUNK_SIZE) -> int:
    """Encrypt ``src`` into ``dst``. Returns the number of bytes written."""
    aes = AESGCM(_decode_key(key))
    written = dst.write(MAGIC)
    index = 0
    current = src.read(chunk_size)
    while True:
        nxt = src.read(chunk_size) if current else b''
        final = not nxt
        nonce = os.urandom(NONCE_SIZE)
        ct = aes.encrypt(nonce, current, _aad(index, final))
        written += dst.write(nonce)
        written += dst.write(struct.pack('>I', len(ct)))
        written += dst.write(ct)
        if final:
            return written
        current = nxt
        index += 1


def _read_exact(src, size: int) -> bytes:
    buf = b''
    while len(buf) < size:
        part = src.read(size - len(buf))
        if not part:
            break
        buf += part
    return buf


def decrypt_stream(key: str, src, dst) -> int:
    """Decrypt ``src`` into ``dst``. Returns the number of plaintext bytes."""
    aes = AESGCM(_decode_key(key))
    if _read_exact(src, len(MAGIC)) != MAGIC:
        raise DecryptionError("Not a ZivoIT Cloud Vault encrypted object")
    index = 0
    total = 0
    while True:
        header = _read_exact(src, NONCE_SIZE + 4)
        if len(header) != NONCE_SIZE + 4:
            raise DecryptionError("Encrypted object is truncated")
        nonce, (length,) = header[:NONCE_SIZE], struct.unpack('>I', header[NONCE_SIZE:])
        if length < TAG_SIZE or length > CHUNK_SIZE * 2 + TAG_SIZE:
            raise DecryptionError("Corrupted chunk header")
        ct = _read_exact(src, length)
        if len(ct) != length:
            raise DecryptionError("Encrypted object is truncated")
        plain = None
        for final in (False, True):
            try:
                plain = aes.decrypt(nonce, ct, _aad(index, final))
            except Exception:  # noqa: BLE001, S112
                continue
            break
        if plain is None:
            raise DecryptionError("Authentication failed: wrong key or tampered data")
        total += len(plain)
        dst.write(plain)
        if final:
            if src.read(1):
                raise DecryptionError("Unexpected data after final chunk")
            return total
        index += 1
