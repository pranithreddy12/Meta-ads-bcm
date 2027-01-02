from httpx import AsyncClient
from sqlalchemy import text

from core.db import Sessions
from tests.test_api import auth, client, make_tenant  # noqa: F401


async def test_an_invited_person_works_leads_until_removed(
    client: AsyncClient,  # noqa: F811
    sessions: dict[str, Sessions],
) -> None:
    a = await make_tenant(client, "alice", "A")
    base, owner, mel = f"/tenants/{a}", auth("alice"), auth("mel")
    made = await client.post(f"{base}/team/invites", json={"name": "Mel"}, headers=owner)
    link = {"token": made.json()["token"]}

    mine = await client.post("/invites/accept", json=link, headers=owner)
    assert mine.status_code == 409  # and the link is not used up
    assert (await client.post("/invites/accept", json=link, headers=mel)).json() == {"id": a}
    again = await client.post("/invites/accept", json=link, headers=auth("mallory"))
    assert again.status_code == 404

    assert (await client.get(base, headers=mel)).json()["role"] == "member"
    assert (await client.get(f"{base}/leads", headers=mel)).status_code == 200
    assert (await client.get(f"{base}/team", headers=mel)).status_code == 403
    invite = await client.post(f"{base}/team/invites", json={"name": "x"}, headers=mel)
    assert invite.status_code == 403
    log = (await client.get(f"{base}/audit", headers=owner)).json()
    assert [e["name"] for e in log if e["action"] == "team.joined"] == ["Mel"]

    assert (await client.delete(f"{base}/team/alice", headers=owner)).status_code == 404
    assert (await client.delete(f"{base}/team/mel", headers=owner)).status_code == 204
    assert (await client.get(base, headers=mel)).status_code == 404


async def test_a_link_expires_and_can_be_withdrawn(
    client: AsyncClient,  # noqa: F811
    sessions: dict[str, Sessions],
) -> None:
    a = await make_tenant(client, "alice", "A")
    base, owner = f"/tenants/{a}", auth("alice")
    for name in ("late", "withdrawn"):
        made = await client.post(f"{base}/team/invites", json={"name": name}, headers=owner)
        link = {"token": made.json()["token"]}
        if name == "late":
            async with sessions["admin"]() as session, session.begin():
                await session.execute(text("UPDATE invites SET expires_at = now()"))
        else:
            [waiting] = (await client.get(f"{base}/team", headers=owner)).json()["invites"]
            gone = await client.delete(f"{base}/team/{waiting['id']}", headers=owner)
            assert gone.status_code == 204
        dead = await client.post("/invites/accept", json=link, headers=auth("mel"))
        assert dead.status_code == 404
    bad = await client.post("/invites/accept", json={"token": "nonsense"}, headers=auth("mel"))
    assert bad.status_code == 404
