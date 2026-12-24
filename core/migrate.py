"""Run core migrations plus every installed product's: python -m core.migrate"""

import importlib
import os
from pathlib import Path

from alembic import command
from alembic.config import Config

CORE = Path(__file__).parent / "migrations"


def upgrade(url: str, product_packages: tuple[str, ...] = ("products",)) -> None:
    locations = [CORE / "versions"]
    for name in product_packages:
        root = Path(importlib.import_module(name).__path__[0])
        locations += sorted(root.glob("*/migrations"))
    config = Config()
    config.set_main_option("script_location", str(CORE))
    config.set_main_option("path_separator", "os")
    config.set_main_option("version_locations", os.pathsep.join(map(str, locations)))
    config.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    command.upgrade(config, "heads")


if __name__ == "__main__":
    upgrade(os.environ["DATABASE_URL_MIGRATOR"])
