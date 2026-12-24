from fastapi import FastAPI

from core.registry import discover

app = FastAPI(title="Automation Platform")


@app.get("/healthz")
def healthz() -> dict[str, object]:
    return {"ok": True, "products": sorted(discover())}
