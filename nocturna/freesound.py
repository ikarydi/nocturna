"""Search Freesound for human-recorded sounds that Nocturna may use commercially.

Only CC0 and CC BY sounds are returned as usable; NC and Sampling+ sounds are marked blocked.
Imports use Freesound's high-quality MP3 preview, which needs only an API key. Full-quality
originals need an OAuth2 user token: FreesoundOAuth below (one sign-in from the dashboard).
Docs: https://freesound.org/docs/api/
"""

from dataclasses import dataclass

import httpx

API = "https://freesound.org/apiv2"
FIELDS = "id,name,username,license,url,previews,duration,tags,type"


class FreesoundError(RuntimeError):
    pass


def licence_from_url(url: str) -> str | None:
    """Map a Freesound licence URL to a usable licence name, or None if not allowed."""
    u = (url or "").lower()
    if "publicdomain/zero" in u:
        return "CC0 1.0"
    if "/licenses/by/" in u:
        version = u.rstrip("/").rsplit("/", 1)[-1]
        return f"CC BY {version}" if version[:1].isdigit() else "CC BY"
    return None  # by-nc, sampling+, anything else


@dataclass
class Sound:
    id: int
    name: str
    username: str
    licence_url: str
    licence: str | None
    url: str
    preview_url: str | None
    duration_s: float | None
    original_type: str = ""  # file type of the uploaded original (wav, flac, aiff, mp3, ogg...)

    @property
    def usable(self) -> bool:
        return self.licence is not None

    def as_dict(self) -> dict:
        return {"id": self.id, "name": self.name, "username": self.username,
                "license": self.licence, "license_url": self.licence_url, "usable": self.usable,
                "url": self.url, "preview_url": self.preview_url, "duration_s": self.duration_s}


def _sound(data: dict) -> Sound:
    previews = data.get("previews") or {}
    return Sound(
        id=int(data["id"]), name=data.get("name", ""), username=data.get("username", ""),
        licence_url=data.get("license", ""), licence=licence_from_url(data.get("license", "")),
        url=data.get("url", ""), preview_url=previews.get("preview-hq-mp3"),
        duration_s=data.get("duration"), original_type=(data.get("type") or "").lower(),
    )


class Freesound:
    def __init__(self, api_key: str, client: httpx.Client | None = None):
        if not api_key:
            raise FreesoundError("set FREESOUND_API_KEY (free at https://freesound.org/apiv2/apply)")
        self.api_key = api_key
        self.client = client or httpx.Client(timeout=30, follow_redirects=True)

    def _get(self, path: str, **params) -> dict:
        try:
            r = self.client.get(f"{API}{path}", params={**params, "token": self.api_key})
        except httpx.HTTPError as exc:
            raise FreesoundError(f"Freesound unreachable: {exc}") from exc
        if r.status_code != 200:
            raise FreesoundError(f"Freesound returned {r.status_code}")
        return r.json()

    def search(self, query: str, page_size: int = 20) -> list[Sound]:
        data = self._get("/search/text/", query=query, fields=FIELDS, page_size=page_size)
        return [_sound(d) for d in data.get("results", [])]

    def sound(self, sound_id: int) -> Sound:
        return _sound(self._get(f"/sounds/{int(sound_id)}/", fields=FIELDS))

    def download_preview(self, sound: Sound, dest, max_bytes: int) -> None:
        if not sound.preview_url:
            raise FreesoundError("this sound has no preview to download")
        written = 0
        try:
            with self.client.stream("GET", sound.preview_url) as r, open(dest, "wb") as out:
                if r.status_code != 200:
                    raise FreesoundError(f"preview download returned {r.status_code}")
                for chunk in r.iter_bytes():
                    written += len(chunk)
                    if written > max_bytes:
                        raise FreesoundError("preview is larger than the upload limit")
                    out.write(chunk)
        except httpx.HTTPError as exc:
            raise FreesoundError(f"preview download failed: {exc}") from exc


# ------------------------------------------------------------------ OAuth2 (original files)
# Freesound serves originals only to an OAuth2 user token (an API key gets 401). Flow, per
# https://freesound.org/docs/api/authentication.html: send the user to AUTHORIZE, Freesound
# redirects to the credential's callback URL with ?code= (valid 10 minutes, single use), the
# code is exchanged at ACCESS_TOKEN for an access token (24 h) and a refresh token. The client
# secret is the credential's API key.

AUTHORIZE = f"{API}/oauth2/authorize/"
ACCESS_TOKEN = f"{API}/oauth2/access_token/"
REFRESH_MARGIN_S = 300


def pkce_pair() -> tuple[str, str]:
    """(code_verifier, S256 code_challenge). Freesound requires PKCE with S256."""
    import base64
    import hashlib
    import secrets
    verifier = secrets.token_urlsafe(64)[:96]
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=")
    return verifier, challenge.decode()


def authorize_url(client_id: str, state: str, code_challenge: str) -> str:
    return str(httpx.URL(AUTHORIZE, params={"client_id": client_id, "response_type": "code",
                                            "state": state, "code_challenge": code_challenge,
                                            "code_challenge_method": "S256"}))


class TokenStore:
    """The user token on disk (data/, git-ignored), readable by the owner only."""

    def __init__(self, path, clock=None):
        import time
        from pathlib import Path
        self.path = Path(path)
        self.clock = clock or time.time

    def load(self) -> dict | None:
        import json
        try:
            return json.loads(self.path.read_text())
        except (OSError, ValueError):
            return None

    def save(self, token: dict) -> dict:
        import json
        import os
        data = {"access_token": token["access_token"], "refresh_token": token.get("refresh_token", ""),
                "scope": token.get("scope", ""),
                "expires_at": self.clock() + float(token.get("expires_in") or 86399)}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as fh:
            json.dump(data, fh)
        os.replace(tmp, self.path)
        return data

    def clear(self) -> None:
        self.path.unlink(missing_ok=True)

    def status(self) -> dict:
        data = self.load()
        if not data:
            return {"connected": False}
        return {"connected": True, "expires_in_s": max(0, int(data["expires_at"] - self.clock())),
                "refreshable": bool(data.get("refresh_token"))}


class FreesoundOAuth:
    def __init__(self, client_id: str, client_secret: str, store: TokenStore,
                 client: httpx.Client | None = None):
        if not client_id or not client_secret:
            raise FreesoundError("set FREESOUND_CLIENT_ID and FREESOUND_API_KEY to download originals")
        self.client_id, self.client_secret, self.store = client_id, client_secret, store
        self.client = client or httpx.Client(timeout=60, follow_redirects=True)

    def _token(self, **grant) -> dict:
        try:
            r = self.client.post(ACCESS_TOKEN, data={"client_id": self.client_id,
                                                     "client_secret": self.client_secret, **grant})
        except httpx.HTTPError as exc:
            raise FreesoundError(f"Freesound unreachable: {exc}") from exc
        if r.status_code != 200:
            try:
                why = r.json().get("error_description") or r.json().get("error") or ""
            except ValueError:
                why = ""
            raise FreesoundError(f"Freesound refused the token request ({r.status_code}) {why}".strip())
        return self.store.save(r.json())

    def exchange(self, code: str, code_verifier: str) -> dict:
        return self._token(grant_type="authorization_code", code=code, code_verifier=code_verifier)

    def access_token(self) -> str:
        data = self.store.load()
        if not data:
            raise FreesoundError("connect Freesound first (dashboard → Connect Freesound)")
        if data["expires_at"] - self.store.clock() < REFRESH_MARGIN_S:
            if not data.get("refresh_token"):
                raise FreesoundError("the Freesound sign-in expired: connect again")
            data = self._token(grant_type="refresh_token", refresh_token=data["refresh_token"])
        return data["access_token"]

    def download_original(self, sound_id: int, dest, max_bytes: int) -> None:
        """The sound in the format and quality it was uploaded in."""
        written = 0
        headers = {"Authorization": f"Bearer {self.access_token()}"}
        try:
            with self.client.stream("GET", f"{API}/sounds/{int(sound_id)}/download/",
                                    headers=headers) as r, open(dest, "wb") as out:
                if r.status_code == 401:
                    raise FreesoundError("Freesound rejected the sign-in (401): connect again")
                if r.status_code != 200:
                    raise FreesoundError(f"original download returned {r.status_code}")
                for chunk in r.iter_bytes():
                    written += len(chunk)
                    if written > max_bytes:
                        raise FreesoundError("original is larger than the upload limit")
                    out.write(chunk)
        except httpx.HTTPError as exc:
            raise FreesoundError(f"original download failed: {exc}") from exc
        if not written:
            raise FreesoundError("original download was empty")


def main(argv=None) -> int:
    """python -m nocturna.freesound originals ID [ID...] --dest DIR

    Downloads originals for sounds already used outside the desk (for example in hand-built
    arrangements), with the token from the dashboard's Connect Freesound sign-in."""
    import argparse
    from pathlib import Path

    from .config import get_settings

    p = argparse.ArgumentParser(prog="python -m nocturna.freesound")
    sub = p.add_subparsers(dest="cmd", required=True)
    o = sub.add_parser("originals", help="download original files")
    o.add_argument("ids", nargs="+", type=int)
    o.add_argument("--dest", type=Path, required=True)
    args = p.parse_args(argv)
    s = get_settings()
    fs = Freesound(s.freesound_api_key)
    oauth = FreesoundOAuth(s.freesound_client_id, s.freesound_api_key, TokenStore(s.freesound_token_path))
    args.dest.mkdir(parents=True, exist_ok=True)
    failed = 0
    for sid in args.ids:
        try:
            sound = fs.sound(sid)
            if not sound.usable:
                raise FreesoundError(f"licence not allowed ({sound.licence_url})")
            dest = args.dest / f"{sid}.{sound.original_type or 'wav'}"
            oauth.download_original(sid, dest, s.max_upload_mb << 20)
            print(f"{sid}\t{dest}\t{sound.licence}\t{sound.username}\t{sound.name}")
        except FreesoundError as exc:
            failed += 1
            print(f"{sid}\tFAILED\t{exc}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
