"""core never imports products; products never import each other or the simulator."""

import ast
from pathlib import Path


def imports(path: Path) -> list[str]:
    package = list(path.with_suffix("").parts[:-1])
    found: list[str] = []
    for node in ast.walk(ast.parse(path.read_text("utf-8"))):
        if isinstance(node, ast.Import):
            found += [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            base = package[: len(package) - node.level + 1] if node.level else []
            module = ".".join(base + ([node.module] if node.module else []))
            found += [f"{module}.{a.name}" for a in node.names]
    return found


def violations(path: Path, names: list[str]) -> list[str]:
    top = path.parts[0]
    bad = []
    for name in names:
        parts = name.split(".")
        if top == "core" and parts[0] in ("products", "apps", "simulator"):
            bad.append(f"{path}: {name}")
        if top == "products" and (
            parts[0] in ("apps", "simulator")
            or (parts[0] == "products" and parts[1:2] != list(path.parts[1:2]))
        ):
            bad.append(f"{path}: {name}")
    return bad


def test_import_boundaries() -> None:
    files = [p for top in ("core", "products") for p in Path(top).rglob("*.py")]
    assert files
    assert [v for p in files for v in violations(p, imports(p))] == []


def test_the_checker_catches_breaches() -> None:
    assert violations(Path("core/x.py"), ["products.meta_ads.y"])
    assert violations(Path("products/a/x.py"), ["products.b.y"])
    assert not violations(Path("products/a/x.py"), ["products.a.y", "core.events.emit"])


def test_the_fault_model_shares_no_code_with_the_diagnosis() -> None:
    ours = [
        m for m in imports(Path("simulator/funnel.py"))
        if m.split(".")[0] in {"core", "apps", "products", "simulator"}
    ]
    assert sorted(ours) == [  # the two records it fills in
        "products.meta_ads.funnel.Day",
        "products.meta_ads.funnel.Lead",
    ]


def test_the_spending_model_shares_no_code_with_the_cap_check() -> None:
    ours = [
        m for m in imports(Path("simulator/market.py"))
        if m.split(".")[0] in {"core", "apps", "products", "simulator"}
    ]
    assert sorted(ours) == [  # plain data, no logic
        "products.meta_ads.meta.account.AdObject",
        "products.meta_ads.meta.account.Insight",
        "simulator.account.SimulatedAccount",
    ]
