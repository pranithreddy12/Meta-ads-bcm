"""The live write client. Endpoints and fields from Meta's lead ads guide, campaign, ad set,
ad creative and Page lead form references and the Python SDK, read 2026-12-24.

Not verified until a real launch: that the stored token may create lead forms (the guide uses a
Page token), that lead forms can be listed, the shape of the image upload reply, and that
daily_budget is in minor units. For video (advideos, Video and AdCreativeVideoData references,
read 2026-12-30): that processing shows as status.video_status, and that video_data reads back as
sent. If it does not, the launch stops with everything paused."""

import asyncio
import base64
import json
import logging
from collections.abc import Mapping
from typing import Any

import httpx

from core.vault import Secret
from products.meta_ads.meta import readback
from products.meta_ads.meta.account import act, to_minor
from products.meta_ads.meta.checks import Checks
from products.meta_ads.meta.client import (
    AccountRestricted,
    Kind,
    MetaError,
    MetaObject,
    MetaTimeout,
    RateLimited,
    Status,
)
from products.meta_ads.meta.graph import GRAPH, SLOW_AT_PCT, Graph, usage_pct

log = logging.getLogger(__name__)

EDGES = {
    Kind.CAMPAIGN: "campaigns",
    Kind.AD_SET: "adsets",
    Kind.CREATIVE: "adcreatives",
    Kind.AD: "ads",
}
READ = {
    Kind.LEAD_FORM: "id,name,questions,is_optimized_for_quality,follow_up_action_url,"
    "privacy_policy_url,legal_content",
    Kind.CAMPAIGN: "id,name,status,objective,buying_type,bid_strategy,daily_budget,spend_cap,"
    "special_ad_categories",
    Kind.AD_SET: "id,name,status,campaign_id,optimization_goal,billing_event,destination_type,"
    "promoted_object,targeting",
    Kind.CREATIVE: "id,name,object_story_spec,degrees_of_freedom_spec",
    Kind.AD: "id,name,status,adset_id,creative",
}
OBJECTIVE = {"leads": "OUTCOME_LEADS"}
# Meta must not rewrite or add to an ad that was checked against the claims ledger.
NO_CHANGES = (
    "add_text_overlay",
    "adapt_to_placement",
    "description_automation",
    "inline_comment",
    "product_extensions",
)


def _number(object_id: str) -> str:
    if not object_id.isdigit():  # it goes into the URL path
        raise ValueError("not a Meta object id")
    return object_id


def _hash(body: Any) -> str | None:
    """The reply nests the image under keys the docs do not name."""
    if isinstance(body, dict):
        if isinstance(body.get("hash"), str):
            return str(body["hash"])
        return next((found for v in body.values() if (found := _hash(v))), None)
    return None


def _where(spec: Mapping[str, Any]) -> dict[str, Any]:
    """A pin and a radius in place of the country: Meta adds up the places it is given. Basic
    targeting reference, read 2027-01-01."""
    area = spec.get("area")
    if not area:
        return {"countries": spec["countries"]}
    pin = {"latitude": area["latitude"], "longitude": area["longitude"]}
    return {
        "custom_locations": [{**pin, "radius": area["radius_km"], "distance_unit": "kilometer"}]
    }


def payload(kind: Kind, name: str, spec: Mapping[str, Any], page_id: str) -> dict[str, str]:
    j = json.dumps
    if kind is Kind.LEAD_FORM:
        questions = [{"type": "FULL_NAME", "key": "full_name"}, {"type": "EMAIL", "key": "email"}]
        for q in spec["questions"]:
            custom = {"type": "CUSTOM", "key": q["key"], "label": q["label"]}
            if q.get("options"):
                custom["options"] = [{"key": o["key"], "value": o["label"]} for o in q["options"]]
            questions.append(custom)
        also = spec.get("also_consent")
        if also:
            questions.append({"type": "PHONE", "key": "phone_number"})
        boxes = [(spec["consent_key"], spec["consent_text"])]
        boxes += [(also["key"], also["text"])] if also else []
        return {
            "name": name,
            "questions": j(questions),
            "is_optimized_for_quality": "true",  # the "higher intent" review step
            "privacy_policy": j({"url": spec["privacy_url"], "link_text": "Privacy policy"}),
            "follow_up_action_url": spec["follow_up_url"],
            "custom_disclaimer": j(
                {
                    "title": "Contact consent",
                    "body": {"text": spec["consent_text"]},
                    "checkboxes": [
                        {
                            "text": words,
                            "key": key,
                            # Consent must be a choice, never a condition or a default.
                            "is_required": False,
                            "is_checked_by_default": False,
                        }
                        for key, words in boxes
                    ],
                }
            ),
        }
    if kind is Kind.CAMPAIGN:
        return {
            "name": name,
            "objective": OBJECTIVE[spec["objective"]],
            "status": "PAUSED",
            "buying_type": "AUCTION",
            "bid_strategy": "LOWEST_COST_WITHOUT_CAP",  # the default needs a bid cap
            "daily_budget": str(spec["daily_budget_minor"]),
            "spend_cap": str(spec["spend_cap_minor"]),
            "special_ad_categories": j([spec["special_ad_category"]]),
        }
    if kind is Kind.AD_SET:
        return {
            "name": name,
            "campaign_id": spec["campaign_id"],
            "status": "PAUSED",
            "optimization_goal": "LEAD_GENERATION",
            "billing_event": "IMPRESSIONS",
            "destination_type": "ON_AD",
            "promoted_object": j({"page_id": page_id}),
            "targeting": j(
                {
                    "geo_locations": _where(spec),
                    "age_min": 18,  # a hard limit, like location; Meta allows 18-25 here
                    "targeting_automation": {"advantage_audience": 1},
                }
            ),
        }
    if kind is Kind.CREATIVE:
        link_data = {
            "message": spec["primary_text"],
            "name": spec["headline"],
            "description": spec["description"],
            "image_hash": spec["image_hash"],
            "link": "https://fb.me/",  # the only link an instant form ad may carry
            "call_to_action": {
                "type": "SIGN_UP",
                "value": {"lead_gen_form_id": spec["form_id"]},
            },
        }
        story: dict[str, Any] = {"link_data": link_data}
        if spec.get("video_id"):
            story = {
                "video_data": {
                    "video_id": spec["video_id"],
                    "image_hash": spec["image_hash"],
                    "message": spec["primary_text"],
                    "title": spec["headline"],
                    "link_description": spec["description"],
                    "call_to_action": link_data["call_to_action"],
                }
            }
        return {
            "name": name,
            "object_story_spec": j({"page_id": page_id, **story}),
            "degrees_of_freedom_spec": j(
                {"creative_features_spec": {f: {"enroll_status": "OPT_OUT"} for f in NO_CHANGES}}
            ),
        }
    return {
        "name": name,
        "adset_id": spec["ad_set_id"],
        "creative": j({"creative_id": spec["creative_id"]}),
        "status": "PAUSED",
    }


class LiveMeta(Checks):
    def __init__(
        self, token: Secret, page_id: str, transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        self.transport, self.graph = transport, Graph(transport)
        self.token, self.page_id = token, _number(page_id)

    async def _post(
        self, path: str, data: dict[str, str], video: bytes | None = None
    ) -> dict[str, Any]:
        files = {"source": ("reel.mp4", video, "video/mp4")} if video else None
        try:
            async with httpx.AsyncClient(
                transport=self.transport, timeout=300 if video else 30
            ) as client:
                response = await client.post(
                    f"{GRAPH}/{path}",
                    data=data,
                    files=files,
                    headers={"Authorization": f"Bearer {self.token.reveal()}"},
                )
        except httpx.TransportError as error:
            raise MetaTimeout(f"no answer to {path}") from error
        if response.status_code >= 500:
            raise MetaTimeout(f"{response.status_code} from {path}")
        if usage_pct(response.headers) >= SLOW_AT_PCT:
            log.warning("Meta usage is high, slowing down")
            await asyncio.sleep(30)
        body: dict[str, Any] = response.json()
        if response.is_success:
            return body
        error_body = body.get("error", {})
        message = str(error_body.get("message", response.status_code))
        if response.status_code == 429 or error_body.get("code") in (613, 80004):
            raise RateLimited(message)
        if error_body.get("code") == 368:
            raise AccountRestricted(message)
        raise MetaError(f"Meta refused: {message}")

    async def upload_image(self, account_id: str, image: bytes) -> str:
        body = await self._post(
            f"{act(account_id)}/adimages", {"bytes": base64.b64encode(image).decode()}
        )
        found = _hash(body)
        if not found:
            raise MetaError("the image upload reply had no hash")
        return found

    async def upload_video(self, account_id: str, video: bytes) -> str:
        body = await self._post(f"{act(account_id)}/advideos", {}, video)
        if not str(body.get("id", "")).isdigit():
            raise MetaError("the video upload reply had no id")
        return str(body["id"])

    async def video_picture(self, video_id: str) -> bytes | None:
        try:
            found = await self.graph.get(self.token, _number(video_id), fields="status,picture")
            state = found.get("status", {}).get("video_status")
            if state == "error":
                raise MetaError("Meta could not process the video")
            if state != "ready":
                return None
            url = str(found["picture"])
            if not url.startswith("https://"):
                raise MetaError("the video has no picture")
            # Meta's file server: no token goes with it.
            async with httpx.AsyncClient(transport=self.transport, timeout=30) as client:
                response = await client.get(url)
                response.raise_for_status()
        except (httpx.HTTPError, KeyError) as error:
            raise MetaError(f"could not read the video: {type(error).__name__}") from error
        return response.content

    async def create(self, account_id: str, kind: Kind, name: str, spec: Mapping[str, Any]) -> str:
        edge = (
            f"{self.page_id}/leadgen_forms"
            if kind is Kind.LEAD_FORM
            else f"{act(account_id)}/{EDGES[kind]}"
        )
        return str((await self._post(edge, payload(kind, name, spec, self.page_id)))["id"])

    async def find(self, account_id: str, kind: Kind, name: str) -> list[str]:
        edge = (
            f"{self.page_id}/leadgen_forms"
            if kind is Kind.LEAD_FORM
            else f"{act(account_id)}/{EDGES[kind]}"
        )
        try:
            found = await self.graph.all(self.token, edge, fields="id,name", limit="200")
        except httpx.HTTPError as error:
            # If we cannot look, we must not create.
            raise MetaError(f"could not list {kind}: {type(error).__name__}") from error
        return [str(o["id"]) for o in found if o.get("name") == name]

    async def get(self, kind: Kind, object_id: str) -> MetaObject:
        try:
            o = await self.graph.get(self.token, _number(object_id), fields=READ[kind])
        except httpx.HTTPError as error:
            raise MetaError(f"could not read {kind}: {type(error).__name__}") from error
        details: dict[str, Any] = {}
        if kind is Kind.CAMPAIGN:
            categories = o.get("special_ad_categories") or ["NONE"]
            details = {
                "objective": {v: k for k, v in OBJECTIVE.items()}.get(o.get("objective", "")),
                "daily_budget_minor": int(o["daily_budget"]) if o.get("daily_budget") else None,
                "special_ad_category": categories[0],
                "spend_cap_minor": int(o["spend_cap"]) if o.get("spend_cap") else None,
            }
        elif kind is Kind.AD_SET:
            geo = o.get("targeting", {}).get("geo_locations", {})
            details = {
                "campaign_id": o.get("campaign_id"),
                "countries": sorted(geo.get("countries", [])),
            }
        elif kind is Kind.AD:
            details = {"ad_set_id": o.get("adset_id")}
        status = Status.ACTIVE if o.get("status") == "ACTIVE" else Status.PAUSED
        return MetaObject(str(o["id"]), kind, str(o["name"]), status, details, o)

    def differences(
        self, kind: Kind, name: str, spec: Mapping[str, Any], read: MetaObject
    ) -> list[str]:
        wrong = readback.differences(kind, payload(kind, name, spec, self.page_id), read.raw)
        if kind is Kind.AD_SET and spec.get("area"):
            # Meta says which country the pin is in: latitude and longitude swapped land elsewhere.
            pins = read.raw.get("targeting", {}).get("geo_locations", {}).get("custom_locations")
            found = {p.get("country") for p in pins or []} - {None, *spec["countries"]}
            wrong += ["targeting.country"] if found else []
        return wrong

    async def set_status(self, object_id: str, status: Status) -> None:
        await self._post(_number(object_id), {"status": status.value.upper()})

    async def set_budget(self, object_id: str, daily_budget_minor: int) -> None:
        await self._post(_number(object_id), {"daily_budget": str(daily_budget_minor)})

    async def set_spend_cap(self, object_id: str, spend_cap_minor: int) -> None:
        await self._post(_number(object_id), {"spend_cap": str(spend_cap_minor)})

    async def lifetime_spend(self, object_id: str, currency: str) -> int:
        try:
            rows = await self.graph.all(
                self.token,
                f"{_number(object_id)}/insights",
                fields="spend",
                date_preset="maximum",
            )
        except httpx.HTTPError as error:
            raise MetaError(f"could not read spend: {type(error).__name__}") from error
        return sum(to_minor(r["spend"], currency) for r in rows)

    async def delete(self, object_id: str) -> None:
        await self._post(_number(object_id), {"status": "DELETED"})

    async def send_events(
        self, dataset_id: str, events: list[dict[str, Any]], test_code: str | None = None
    ) -> None:
        test = {"test_event_code": test_code} if test_code else {}
        body = await self._post(
            f"{_number(dataset_id)}/events", {"data": json.dumps(events), **test}
        )
        if body.get("events_received") != len(events):  # the reply's shape is unverified
            raise MetaError("Meta did not confirm receiving the events")
