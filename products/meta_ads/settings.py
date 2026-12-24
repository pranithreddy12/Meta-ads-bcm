from pydantic import BaseModel, Field


class Settings(BaseModel):
    target_cpl_minor: int | None = Field(default=None, gt=0)  # T; no cost rules without it
    offer: str | None = None  # what the managed campaigns sell, and where
    locations: list[str] = []
