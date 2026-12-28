import httpx

from nocturna.freesound import Freesound, licence_from_url

from .conftest import needs_ffmpeg
from .test_api import to_review

SOUNDS = {
    1: {"id": 1, "name": "Rain on tin roof", "username": "nightrec",
        "license": "http://creativecommons.org/publicdomain/zero/1.0/",
        "url": "https://freesound.org/people/nightrec/sounds/1/",
        "previews": {"preview-hq-mp3": "https://cdn.freesound.org/previews/1.mp3"}, "duration": 12.0},
    2: {"id": 2, "name": "Cimbalom phrase", "username": "kay",
        "license": "https://creativecommons.org/licenses/by-nc/4.0/",
        "url": "https://freesound.org/people/kay/sounds/2/",
        "previews": {"preview-hq-mp3": "https://cdn.freesound.org/previews/2.mp3"}, "duration": 4.0},
}


def test_licence_from_url():
    assert licence_from_url("http://creativecommons.org/publicdomain/zero/1.0/") == "CC0 1.0"
    assert licence_from_url("https://creativecommons.org/licenses/by/4.0/") == "CC BY 4.0"
    assert licence_from_url("https://creativecommons.org/licenses/by-nc/4.0/") is None
    assert licence_from_url("http://creativecommons.org/licenses/sampling+/1.0/") is None


def fake_client(mp3: bytes = b"ID3fake"):
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host in {"freesound.org", "cdn.freesound.org"}
        path = request.url.path
        if path.startswith("/apiv2/search/text/"):
            assert request.url.params["token"] == "k"
            return httpx.Response(200, json={"results": list(SOUNDS.values())})
        if path.startswith("/apiv2/sounds/"):
            return httpx.Response(200, json=SOUNDS[int(path.split("/")[3])])
        if path.startswith("/previews/"):
            return httpx.Response(200, content=mp3)
        return httpx.Response(404)
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_search_marks_usable(settings, make_client):
    c = make_client(settings)
    c.app.dependency_overrides = {}
    fs = Freesound("k", fake_client())
    sounds = fs.search("rain")
    assert [(s.id, s.usable) for s in sounds] == [(1, True), (2, False)]


def test_search_endpoint_without_key_is_503(client):
    r = client.get("/api/freesound/search", params={"q": "rain"})
    assert r.status_code == 503 and "FREESOUND_API_KEY" in r.json()["detail"]


@needs_ffmpeg
def test_import_cc0_and_refuse_nc(settings, make_client, tmp_path):
    import subprocess
    mp3 = tmp_path / "p.mp3"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                    "anoisesrc=d=3:a=0.05", "-ac", "2", "-ar", "44100", str(mp3)], check=True)
    from fastapi.testclient import TestClient

    from nocturna.api import create_app
    with TestClient(create_app(settings, freesound_client=Freesound("k", fake_client(mp3.read_bytes())))) as c:
        rid = to_review(c)["id"]
        assert [s["usable"] for s in c.get("/api/freesound/search", params={"q": "rain"}).json()] == [True, False]
        r = c.post(f"/api/releases/{rid}/human/freesound", json={"sound_id": 1, "actor": "J"})
        assert r.status_code == 201, r.text
        prov = r.json()["provenance"]
        assert prov["source_type"] == "freesound" and prov["license"] == "CC0 1.0"
        assert prov["freesound_id"] == 1
        r = c.post(f"/api/releases/{rid}/human/freesound", json={"sound_id": 2})
        assert r.status_code == 422 and "commercial" in r.json()["detail"]
        detail = c.get(f"/api/releases/{rid}").json()
        assert [a["kind"] for a in detail["assets"]] == ["human"]
        assert detail["human_credits"] == ['"Rain on tin roof" by nightrec via Freesound (CC0 1.0)']


# ------------------------------------------------------------------ OAuth2 originals

from urllib.parse import parse_qs, urlparse

from nocturna.freesound import FreesoundOAuth, TokenStore


def oauth_client(calls: list, original: bytes = b"RIFFfakewav", expected_challenge=None):
    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        path = request.url.path
        if path == "/apiv2/oauth2/access_token/":
            form = parse_qs(request.content.decode())
            assert form["client_id"] == ["cid"] and form["client_secret"] == ["k"]
            if form["grant_type"] == ["authorization_code"]:
                import base64
                import hashlib
                verifier = form.get("code_verifier", [""])[0]
                challenge = base64.urlsafe_b64encode(
                    hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
                if expected_challenge and challenge != expected_challenge[0]:
                    return httpx.Response(400, json={"error": "invalid_grant",
                                                     "error_description": "PKCE mismatch"})
                if form["code"] != ["good"]:
                    return httpx.Response(400, json={"error": "invalid_grant"})
                return httpx.Response(200, json={"access_token": "A1", "refresh_token": "R1",
                                                 "scope": "read", "expires_in": 86399})
            assert form["grant_type"] == ["refresh_token"] and form["refresh_token"] == ["R1"]
            return httpx.Response(200, json={"access_token": "A2", "refresh_token": "R2",
                                             "expires_in": 86399})
        if path.endswith("/download/"):
            if request.headers.get("authorization") not in {"Bearer A1", "Bearer A2"}:
                return httpx.Response(401)
            return httpx.Response(200, content=original)
        return httpx.Response(404)
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_token_store_is_private_and_refreshes(tmp_path):
    now = [1000.0]
    store = TokenStore(tmp_path / "t.json", clock=lambda: now[0])
    calls = []
    oauth = FreesoundOAuth("cid", "k", store, oauth_client(calls))
    oauth.exchange("good", "v" * 50)
    assert (store.path.stat().st_mode & 0o777) == 0o600
    assert oauth.access_token() == "A1" and store.status()["connected"]
    now[0] += 86399 - 100  # inside the refresh margin
    assert oauth.access_token() == "A2" and store.load()["refresh_token"] == "R2"
    dest = tmp_path / "o.wav"
    oauth.download_original(7, dest, 1 << 20)
    assert dest.read_bytes() == b"RIFFfakewav"
    assert calls[-1].headers["authorization"] == "Bearer A2"
    store.clear()
    assert store.status() == {"connected": False}


@needs_ffmpeg
def test_connect_callback_flow_and_original_import(settings, tmp_path):
    from fastapi.testclient import TestClient

    from nocturna.api import create_app

    from .conftest import make_tone
    settings.freesound_client_id = "cid"
    settings.freesound_api_key = "k"
    calls, challenge = [], []
    app = create_app(settings, freesound_client=Freesound("k", fake_client()),
                     freesound_oauth_client=oauth_client(
                         calls, make_tone(tmp_path / "orig.wav", seconds=2, volume=0.1).read_bytes(),
                         expected_challenge=challenge))
    with TestClient(app) as c:
        assert c.get("/health").json()["freesound_originals"] == {"configured": True, "connected": False}
        r = c.get("/api/freesound/connect", follow_redirects=False)
        assert r.status_code == 302
        url = urlparse(r.headers["location"])
        q = parse_qs(url.query)
        assert url.netloc == "freesound.org" and url.path == "/apiv2/oauth2/authorize/"
        assert q["client_id"] == ["cid"] and q["response_type"] == ["code"]
        assert q["code_challenge_method"] == ["S256"] and len(q["code_challenge"][0]) == 43
        state = q["state"][0]
        challenge.append(q["code_challenge"][0])  # the token exchange must prove this verifier
        # a forged or replayed state is refused and nothing is stored
        assert c.get("/api/freesound/callback", params={"code": "good", "state": "x"}).status_code == 400
        r = c.get("/api/freesound/callback", params={"code": "good", "state": state}, follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"].startswith("/")
        assert c.get("/api/freesound/callback", params={"code": "good", "state": state}).status_code == 400
        assert c.get("/api/freesound/status").json()["connected"] is True
        # the token never appears in an API response
        assert "A1" not in c.get("/health").text and "R1" not in c.get("/api/freesound/status").text

        rid = to_review(c)["id"]
        SOUNDS[1]["type"] = "wav"
        try:
            r = c.post(f"/api/releases/{rid}/human/freesound",
                       json={"sound_id": 1, "actor": "J", "original": True})
        finally:
            SOUNDS[1].pop("type")
        assert r.status_code == 201, r.text
        assert r.json()["path"].endswith(".wav")
        prov = r.json()["provenance"]
        assert prov["freesound_file"] == "original" and prov["license"] == "CC0 1.0"
        assert any(req.url.path == "/apiv2/sounds/1/download/" for req in calls)
        assert c.post("/api/freesound/disconnect").json()["connected"] is False


def test_original_import_needs_connection(settings):
    from fastapi.testclient import TestClient

    from nocturna.api import create_app
    with TestClient(create_app(settings, freesound_client=Freesound("k", fake_client()))) as c:
        rid = to_review(c)["id"]
        r = c.post(f"/api/releases/{rid}/human/freesound", json={"sound_id": 1, "original": True})
        assert r.status_code == 503 and "FREESOUND_CLIENT_ID" in r.json()["detail"]
        assert c.get("/api/freesound/connect", follow_redirects=False).status_code == 503


def test_callback_reports_freesound_error_description(settings):
    from fastapi.testclient import TestClient

    from nocturna.api import create_app
    settings.freesound_client_id = "cid"
    settings.freesound_api_key = "k"
    with TestClient(create_app(settings, freesound_client=Freesound("k", fake_client()))) as c:
        loc = c.get("/api/freesound/connect", follow_redirects=False).headers["location"]
        state = parse_qs(urlparse(loc).query)["state"][0]
        r = c.get("/api/freesound/callback", params={
            "state": state, "error": "invalid_request", "error_description": "PKCE is required."})
        assert r.status_code == 400 and "PKCE is required." in r.json()["detail"]
