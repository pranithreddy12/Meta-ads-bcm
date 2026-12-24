"""Envelope encryption: a fresh data key per secret, wrapped by a master key.
Ciphertext is bound to its tenant and provider, so a copied row will not decrypt."""

import base64
import json
import os
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Protocol
from uuid import UUID

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from sqlalchemy import text

from core.contract import TenantContext


class Secret:
    """Call .reveal() at the point of use. Printing or logging shows nothing."""

    def __init__(self, value: str) -> None:
        self._value = value

    def reveal(self) -> str:
        return self._value

    def __repr__(self) -> str:
        return "Secret([REDACTED])"


@dataclass(frozen=True)
class Sealed:
    ciphertext: bytes
    wrapped_key: bytes
    key_id: str


class KeyProvider(Protocol):
    """Where the master key lives. A cloud KMS implements this too."""

    key_id: str

    def wrap(self, data_key: bytes, context: bytes) -> bytes: ...

    def unwrap(self, wrapped: bytes, key_id: str, context: bytes) -> bytes: ...


def _seal(key: bytes, data: bytes, context: bytes) -> bytes:
    nonce = os.urandom(12)
    return nonce + AESGCM(key).encrypt(nonce, data, context)


def _open(key: bytes, data: bytes, context: bytes) -> bytes:
    return AESGCM(key).decrypt(data[:12], data[12:], context)


class LocalKeys:
    """Master keys from the environment. Old ids stay readable after rotation."""

    # ponytail: keys sit in the process environment; use a managed KMS before real client tokens.
    def __init__(self, keys: Mapping[str, bytes], current: str) -> None:
        self.keys, self.key_id = dict(keys), current

    @classmethod
    def from_env(cls) -> "LocalKeys":
        """VAULT_KEYS='{"v1": "<base64 of 32 bytes>"}' VAULT_KEY_ID=v1"""
        keys = json.loads(os.environ["VAULT_KEYS"])
        return cls({k: base64.b64decode(v) for k, v in keys.items()}, os.environ["VAULT_KEY_ID"])

    def wrap(self, data_key: bytes, context: bytes) -> bytes:
        return _seal(self.keys[self.key_id], data_key, context)

    def unwrap(self, wrapped: bytes, key_id: str, context: bytes) -> bytes:
        return _open(self.keys[key_id], wrapped, context)


def _context(tenant_id: UUID, provider: str) -> bytes:
    return f"{tenant_id}|{provider}".encode()


def seal(keys: KeyProvider, tenant_id: UUID, provider: str, secret: Secret) -> Sealed:
    context = _context(tenant_id, provider)
    data_key = AESGCM.generate_key(256)
    return Sealed(
        _seal(data_key, secret.reveal().encode(), context),
        keys.wrap(data_key, context),
        keys.key_id,
    )


def unseal(keys: KeyProvider, tenant_id: UUID, provider: str, sealed: Sealed) -> Secret:
    context = _context(tenant_id, provider)
    data_key = keys.unwrap(sealed.wrapped_key, sealed.key_id, context)
    return Secret(_open(data_key, sealed.ciphertext, context).decode())


async def store(ctx: TenantContext, keys: KeyProvider, provider: str, secret: Secret) -> None:
    sealed = seal(keys, ctx.tenant_id, provider, secret)
    await ctx.session.execute(
        text(
            "INSERT INTO connections (tenant_id, provider, ciphertext, wrapped_key, key_id) "
            "VALUES (:t, :p, :c, :w, :k) ON CONFLICT (tenant_id, provider) DO UPDATE SET "
            "ciphertext = :c, wrapped_key = :w, key_id = :k, status = 'active'"
        ),
        {
            "t": ctx.tenant_id,
            "p": provider,
            "c": sealed.ciphertext,
            "w": sealed.wrapped_key,
            "k": sealed.key_id,
        },
    )


async def load(ctx: TenantContext, keys: KeyProvider, provider: str) -> Secret | None:
    row = (
        await ctx.session.execute(
            text(
                # Named: the watchdog's role sees every tenant's row.
                "SELECT ciphertext, wrapped_key, key_id FROM connections "
                "WHERE tenant_id = :t AND provider = :p AND status = 'active'"
            ),
            {"t": ctx.tenant_id, "p": provider},
        )
    ).first()
    if row is None:
        return None
    return unseal(keys, ctx.tenant_id, provider, Sealed(row[0], row[1], row[2]))
