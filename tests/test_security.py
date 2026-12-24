import base64
import logging
import os
from uuid import UUID, uuid4

import pytest
from cryptography.exceptions import InvalidTag

from core import redact, vault
from core.contract import TenantContext
from core.db import Sessions, tenant_session
from core.niche import load_packs, read

KEYS = vault.LocalKeys({"v1": os.urandom(32)}, "v1")
TOKEN = "EAAB" + "x1" * 30


def test_vault_binds_ciphertext_to_tenant_and_provider_and_survives_rotation() -> None:
    a, b = uuid4(), uuid4()
    sealed = vault.seal(KEYS, a, "meta", vault.Secret(TOKEN))
    assert TOKEN.encode() not in sealed.ciphertext
    assert vault.unseal(KEYS, a, "meta", sealed).reveal() == TOKEN
    for tenant, provider in ((b, "meta"), (a, "other")):
        with pytest.raises(InvalidTag):
            vault.unseal(KEYS, tenant, provider, sealed)
    rotated = vault.LocalKeys({**KEYS.keys, "v2": os.urandom(32)}, "v2")
    assert vault.unseal(rotated, a, "meta", sealed).reveal() == TOKEN
    assert TOKEN not in repr(vault.Secret(TOKEN)) + str(vault.Secret(TOKEN))


def test_keys_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VAULT_KEYS", f'{{"v9": "{base64.b64encode(bytes(32)).decode()}"}}')
    monkeypatch.setenv("VAULT_KEY_ID", "v9")
    assert vault.LocalKeys.from_env().key_id == "v9"


async def test_stored_tokens_are_per_tenant(
    sessions: dict[str, Sessions], tenants: tuple[UUID, UUID]
) -> None:
    a, b = tenants
    async with tenant_session(sessions["app"], a) as session:
        await vault.store(TenantContext(a, session), KEYS, "meta", vault.Secret(TOKEN))
    async with tenant_session(sessions["app"], a) as session:
        loaded = await vault.load(TenantContext(a, session), KEYS, "meta")
        assert loaded and loaded.reveal() == TOKEN
    async with tenant_session(sessions["app"], b) as session:
        assert await vault.load(TenantContext(b, session), KEYS, "meta") is None


@pytest.mark.parametrize(
    "secret",
    [
        TOKEN,
        "Bearer abc.def-123",
        "access_token=s3cr3tvalue",
        '{"client_secret": "s3cr3tvalue"}',
        "postgresql://user:s3cr3tvalue@host/db",
        "eyJhbGciOi.eyJzdWIiOi.c2lnbmF0dXJl",
    ],
)
def test_logs_and_tracebacks_are_scrubbed(secret: str, caplog: pytest.LogCaptureFixture) -> None:
    previous = logging.getLogRecordFactory()
    redact.install()
    try:
        try:
            raise ValueError(f"failed with {secret}")
        except ValueError:
            logging.getLogger("t").exception("calling with %s", secret)
        output = caplog.text
    finally:
        logging.setLogRecordFactory(previous)
    assert "REDACTED" in output
    for part in ("s3cr3tvalue", "abc.def-123", TOKEN, "c2lnbmF0dXJl"):
        assert part not in output


async def test_niche_packs_load_once_and_are_immutable(
    sessions: dict[str, Sessions], tmp_path: pytest.TempPathFactory
) -> None:
    from pathlib import Path

    from sqlalchemy import text

    source = Path("niches/care_software_au.yaml")
    assert read(source).key == "care_software_au"
    await load_packs(sessions["admin"])
    await load_packs(sessions["admin"])
    changed = Path(str(tmp_path))
    (changed / "p.yaml").write_text(source.read_text("utf-8").replace("AUD", "NZD"), "utf-8")  # noqa: ASYNC240
    with pytest.raises(ValueError, match="version"):
        await load_packs(sessions["admin"], changed)
    async with sessions["app"]() as session:
        assert await session.scalar(text("SELECT count(*) FROM niche_pack_versions")) == 1
