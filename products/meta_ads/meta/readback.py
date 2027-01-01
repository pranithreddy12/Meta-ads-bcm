"""Turns what we send into what Meta should read back, and compares every field of it.

Read-side names: the ad set, ad and creative reference pages, and for lead forms the Python
SDK's LeadgenForm (read 2026-12-24). The layout inside `legal_content` is not documented
anywhere we could read: if Meta lays it out differently, the launch stops rather than passes."""

import json
from collections.abc import Mapping
from typing import Any

from products.meta_ads.meta.client import Kind

ENCODED = {
    "questions",
    "privacy_policy",
    "custom_disclaimer",
    "special_ad_categories",
    "promoted_object",
    "targeting",
    "object_story_spec",
    "degrees_of_freedom_spec",
    "creative",
}
# Inside targeting, anything we did not send widens or narrows the audience. Except these,
# which Meta fills in itself.
TARGETING_DEFAULTS = {"age_max", "location_types"}
# What Meta adds to a pin to describe it. They do not move it. Not verified until a real one.
PIN_DEFAULTS = {"country", "name", "address_string", "primary_city_id", "region_id"}


def expected(kind: Kind, sent: Mapping[str, str]) -> dict[str, Any]:
    """`sent` is write.payload(). `status` is left out: activation checks it itself."""
    out: dict[str, Any] = {
        k: json.loads(v) if k in ENCODED else v for k, v in sent.items() if k != "status"
    }
    if kind is Kind.LEAD_FORM:
        policy = out.pop("privacy_policy")
        out["privacy_policy_url"] = policy["url"]
        out["legal_content"] = {
            "privacy_policy": policy,
            "custom_disclaimer": out.pop("custom_disclaimer"),
        }
    if kind is Kind.AD:
        out["creative"] = {"id": out["creative"]["creative_id"]}
    return out


def _text(value: Any) -> str:
    return str(value).lower() if isinstance(value, bool) else str(value)


def _compare(want: Any, got: Any, path: str, targeting: bool) -> list[str]:
    targeting = targeting or path == "targeting"
    if isinstance(want, dict):
        if not isinstance(got, Mapping):
            return [path]
        wrong = [
            found
            for k, v in want.items()
            for found in _compare(v, got.get(k), f"{path}.{k}" if path else k, targeting)
        ]
        if targeting:
            extra = set(got) - set(want) - TARGETING_DEFAULTS
            if "custom_locations" in path:
                extra -= PIN_DEFAULTS
            wrong += [f"{path}.{k}" for k in sorted(extra)]
        return wrong
    if isinstance(want, list):
        if not isinstance(got, list) or len(got) != len(want):
            return [path]
        if all(isinstance(v, str) for v in want):
            return [] if sorted(want) == sorted(map(_text, got)) else [path]
        return [
            found
            for i, (w, g) in enumerate(zip(want, got, strict=True))
            for found in _compare(w, g, f"{path}.{i}", targeting)
        ]
    if targeting and isinstance(want, float | int) and not isinstance(want, bool):
        try:  # 10 may read back as 10.0, and a pin within ten metres is the same pin
            return [] if abs(want - float(got)) < 0.0001 else [path]
        except (TypeError, ValueError):
            return [path]
    # A boolean is sent as "true" and read as true.
    return [] if got is not None and _text(want) == _text(got) else [path]


def differences(kind: Kind, sent: Mapping[str, str], read: Mapping[str, Any]) -> list[str]:
    want = expected(kind, sent)
    if kind is Kind.CAMPAIGN and not read.get("special_ad_categories"):
        read = {**read, "special_ad_categories": ["NONE"]}  # Meta reads "none" as empty
    return _compare(want, read, "", False)
