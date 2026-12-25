"""Ed25519 manifest signing and verification (adapted from OpenUltron)."""

from __future__ import annotations

import base64
import logging
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class KeyPair:
    """Ed25519 raw key pair."""

    private_key: bytes
    public_key: bytes


def generate_keypair() -> KeyPair:
    """Generate a new Ed25519 key pair using ``cryptography``."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    private_key = Ed25519PrivateKey.generate()
    private_bytes = private_key.private_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PrivateFormat.Raw,
        encryption_algorithm=serialization.NoEncryption(),
    )
    public_bytes = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    return KeyPair(private_key=private_bytes, public_key=public_bytes)


def sign(data: bytes, private_key: bytes) -> bytes:
    """Sign *data* with a raw 32-byte Ed25519 *private_key*."""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    key = Ed25519PrivateKey.from_private_bytes(private_key)
    return key.sign(data)


def verify(data: bytes, signature: bytes, public_key: bytes) -> bool:
    """Verify an Ed25519 *signature* on *data* with *public_key*."""
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    key = Ed25519PublicKey.from_public_bytes(public_key)
    try:
        key.verify(signature, data)
        return True
    except InvalidSignature:
        return False


def sign_b64(data: bytes, private_key: bytes) -> str:
    """Sign and return base64-encoded signature."""
    return base64.b64encode(sign(data, private_key)).decode("ascii")


def verify_b64(data: bytes, signature_b64: str, public_key: bytes) -> bool:
    """Verify a base64-encoded signature."""
    try:
        raw = base64.b64decode(signature_b64)
    except Exception as exc:
        logger.warning("Signature verification failed: %s", exc)
        return False
    return verify(data, raw, public_key)


def load_public_key(path: str | Path) -> bytes:
    """Load a raw 32-byte Ed25519 public key (raw or base64-encoded)."""
    raw = Path(path).read_bytes()
    if len(raw) > 32:
        raw = base64.b64decode(raw.strip())
    return raw


def save_keypair(keypair: KeyPair, private_path: str | Path, public_path: str | Path) -> None:
    """Save base64-encoded keypair to disk."""
    Path(private_path).write_text(base64.b64encode(keypair.private_key).decode("ascii"), encoding="utf-8")
    Path(public_path).write_text(base64.b64encode(keypair.public_key).decode("ascii"), encoding="utf-8")


__all__ = [
    "KeyPair",
    "generate_keypair",
    "load_public_key",
    "save_keypair",
    "sign",
    "sign_b64",
    "verify",
    "verify_b64",
]
