import pytest
from fastapi.testclient import TestClient

from arthanetra.api.app import app, get_session

from .conftest import needs_private

ADMIN = {"Authorization": "Bearer test-token-0123456789"}
MOBILE = "/v1/industries/telecom.mobile_access"


@pytest.fixture
def client(db):
    app.dependency_overrides[get_session] = lambda: db
    yield TestClient(app)
    app.dependency_overrides.clear()


@pytest.mark.parametrize(
    "path",
    [
        "/health",
        "/v1/industries",
        f"{MOBILE}/participants",
        f"{MOBILE}/coverage",
        f"{MOBILE}/compare",
        f"{MOBILE}/composite",
        f"{MOBILE}/years",
        "/v1/sectors/years",
        f"{MOBILE}/developments",
        f"{MOBILE}/forecast",
        f"{MOBILE}/peer-sets",
        f"{MOBILE}/report",
        "/v1/companies?q=jio",
        "/v1/companies/reliance-jio",
        "/v1/resolve?name=Geo&context=telecom",
        "/v1/forecasts/issued",
        "/v1/sources",
    ],
)
def test_read_routes(client, path):
    assert client.get(path).status_code == 200


def test_compare_with_peers_and_cutoff(client):
    body = client.get(f"{MOBILE}/compare", params={"peers": ["reliance-jio", "bsnl"], "as_of": "2026-12-24"}).json()
    assert [r["entity_id"] for r in body["rows"]] == ["reliance-jio", "bsnl"]
    assert client.get(f"{MOBILE}/compare", params={"as_of": "2026-12-23"}).json()["rows"] == []


@pytest.mark.parametrize(
    ("path", "status"),
    [
        ("/v1/industries/none/compare", 404),
        ("/v1/industries/none/years", 404),
        (f"{MOBILE}/years?month=11&earlier=2026&later=2025", 422),
        ("/v1/companies/none", 404),
        (f"{MOBILE}/compare?metric=none", 404),
        (f"{MOBILE}/compare?as_of=yesterday", 422),
        (f"{MOBILE}/report?format=exe", 422),
    ],
)
def test_bad_requests(client, path, status):
    assert client.get(path).status_code == status


@pytest.mark.parametrize("kind", ["pdf", "csv", "md", "zip"])
def test_exports(client, kind):
    reply = client.get(f"{MOBILE}/report?format={kind}")
    assert reply.status_code == 200 and len(reply.content) > 500


def test_ask(client):
    assert client.post("/v1/ask", json={"question": "Largest port by cargo"}).json()["status"] == "answered"
    assert client.post("/v1/ask", json={"question": ""}).status_code == 422


@pytest.mark.parametrize("path", ["/v1/admin/review", "/v1/admin/log"])
def test_admin_needs_the_token(client, path, monkeypatch):
    assert client.get(path).status_code == 401
    assert client.get(path, headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert client.get(path, headers=ADMIN).status_code == 200
    monkeypatch.setenv("ARTHANETRA_ADMIN_TOKEN", "")
    assert client.get(path, headers={"Authorization": "Bearer "}).status_code == 403


def test_writes_without_token_are_refused(client):
    for path in (
        "/v1/admin/refresh",
        "/v1/admin/import",
        "/v1/admin/corrections",
        f"{MOBILE}/peer-sets",
        "/v1/admin/review/1/close",
        "/v1/admin/sources/trai-tsd?enabled=false",
    ):
        assert client.post(path).status_code == 401


def test_peer_set_and_review(client):
    made = client.post(f"{MOBILE}/peer-sets", json={"name": "Two", "members": ["bsnl", "mtnl"]}, headers=ADMIN)
    assert made.status_code == 201
    assert "Two" in [p["name"] for p in client.get(f"{MOBILE}/peer-sets").json()]
    assert client.post(f"{MOBILE}/peer-sets", json={"name": "x", "members": ["sbi"]}, headers=ADMIN).status_code == 422
    item = client.get("/v1/admin/review", headers=ADMIN).json()[0]
    assert (
        client.post(f"/v1/admin/review/{item['id']}/close", json={"resolution": "Checked"}, headers=ADMIN).status_code
        == 200
    )


def test_upload(client):
    good = "entity_id,text,context,kind\nbsnl,Test Nickname,telecom,alias\n"
    reply = client.post("/v1/admin/import", files={"file": ("aliases.csv", good)}, headers=ADMIN)
    assert reply.status_code == 200 and reply.json()["added"] == {"aliases": 1}
    assert client.post("/v1/admin/import", files={"file": ("x.exe", b"MZ")}, headers=ADMIN).status_code == 422


@needs_private
def test_listed_companies(client):
    body = client.get("/v1/listed", params={"q": "INFY", "limit": 5}).json()
    assert body["matching"] >= 1 and body["rows"][0]["sector"] == "Information Technology"


def test_sector_list_endpoint(client):
    found = client.get("/v1/sectors").json()
    assert len(found) == 60 and all(s["groups"] for s in found)


def test_whats_new(client):
    found = client.get("/v1/whats-new", params={"days": 7, "as_of": "2026-12-24"}).json()
    assert found["days"][0]["day"] == "2026-12-24"
    assert client.get("/v1/whats-new", params={"code": "no.such"}).status_code == 404
