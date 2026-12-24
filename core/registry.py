"""Finds products by folder, so core never imports one by name."""

import importlib
from pathlib import Path
from uuid import UUID

import yaml
from sqlalchemy import text

from core.contract import Manifest, Product
from core.db import Sessions, tenant_session


def load_manifest(folder: Path) -> Manifest:
    return Manifest.model_validate(yaml.safe_load((folder / "manifest.yaml").read_text("utf-8")))


def discover(package: str = "products") -> dict[str, Product]:
    """A folder is a product once it has product.py; then its manifest must be valid."""
    root = Path(importlib.import_module(package).__path__[0])
    found: dict[str, Product] = {}
    for entry in sorted(root.glob("*/product.py")):
        folder = entry.parent
        product: Product = importlib.import_module(f"{package}.{folder.name}.product").product
        if product.manifest != load_manifest(folder) or product.manifest.key != folder.name:
            raise ValueError(f"{folder}: manifest and folder or product.py disagree")
        if set(product.consumers()) != set(product.manifest.consumes):
            raise ValueError(f"{folder}: consumers() does not match manifest consumes")
        found[folder.name] = product
    return found


async def install(sessions: Sessions, tenant_id: UUID, product: Product) -> None:
    async with tenant_session(sessions, tenant_id) as session:
        await session.execute(
            text(
                "INSERT INTO product_installs (tenant_id, product_key, version) "
                "VALUES (:t, :k, :v) ON CONFLICT (tenant_id, product_key) "
                "DO UPDATE SET version = :v, status = CASE WHEN product_installs.status = 'off' "
                "THEN 'off' ELSE 'installed' END"  # only the operator turns it back on
            ),
            {"t": tenant_id, "k": product.manifest.key, "v": product.manifest.version},
        )
