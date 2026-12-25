"""Instagram Stories through the Zernio API (v2). Every request that creates something can be repeated safely."""
import os
from pathlib import Path

from . import base as b

TYPES = {".png": ("image/png", "image"), ".mp4": ("video/mp4", "video")}


class Refused(Exception):
    """Zernio said no in a way that trying again will not change."""


def call(method, path, key=None, **kw):
    r = b.c.requests.request(method, f"{b.c.ZERNIO}{path}", timeout=90,
                             headers=b.c.zh({"Idempotency-Key": key} if key else None), **kw)
    if r.status_code in (400, 402, 403):
        try:
            b.c.zcheck(r, path)
        except RuntimeError as e:
            raise Refused(str(e)) from e
    return r


def account():
    """The one Instagram account the Stories go to."""
    want = os.environ.get("ADHKAR_IG_USERNAME", "").strip().lstrip("@").lower()
    r = call("GET", "/accounts", params={"platforms": "instagram", "status": "connected"})
    found = b.c.zcheck(r, "list accounts").get("data", [])
    if want:
        found = [a for a in found if (a.get("username") or "").lstrip("@").lower() == want]
    if len(found) == 1:
        return found[0]["id"]
    if want:
        raise Refused("The Instagram account set in ADHKAR_IG_USERNAME is not connected in Zernio.")
    raise Refused("No Instagram account is connected in Zernio." if not found else
                  "Several Instagram accounts are connected in Zernio. Set the repository variable ADHKAR_IG_USERNAME.")


def upload(path, key):
    path = Path(path)
    kind = TYPES[path.suffix][0]
    size = path.stat().st_size
    if size > (8 if kind == "image/png" else 100) * 1024 * 1024:
        raise Refused(f"{path.name} is too big for an Instagram Story")
    j = b.c.zcheck(call("POST", "/media/uploads", key=key,
                        json={"filename": path.name, "contentType": kind, "size": size}), "start upload")
    with open(path, "rb") as f:
        put = b.c.requests.put(j["uploadUrl"], data=f, headers={"Content-Type": kind}, timeout=600)
    if put.status_code >= 300:
        raise RuntimeError(f"Zernio file upload failed ({put.status_code})")
    return b.c.zcheck(call("POST", f"/media/uploads/{j['id']}/complete"), "finish upload")["url"]


def find(external_id, account_id):
    """The post already made for this reminder, or None. This is what stops doubles after a restart."""
    params = {"externalId": external_id, "accountId": account_id, "limit": 100}
    for _ in range(50):
        j = b.c.zcheck(call("GET", "/posts", params=params), "look up post")
        for p in j.get("data", []):
            if p.get("externalId") == external_id:
                return p
        page = j.get("pagination") or {}
        if not page.get("hasMore"):
            return None
        params["cursor"] = page["nextCursor"]
    raise RuntimeError("could not finish checking for an existing post")


def body(external_id, account_id, url, suffix, when, zone):
    return {"externalId": external_id, "scheduledFor": when.isoformat(), "timezone": zone,
            "mediaItems": [{"type": TYPES[suffix][1], "url": url}],
            "platforms": [{"platform": "instagram", "accountId": account_id,
                           "platformOptions": {"contentType": "story"}}]}


def create(data, key):
    return b.c.zcheck(call("POST", "/posts", key=key, json=data), "create post")


def read(post_id):
    """→ the post, or None when it no longer exists."""
    r = call("GET", f"/posts/{post_id}")
    return None if r.status_code == 404 else b.c.zcheck(r, "read post")


def leg(post):
    return next((p for p in post.get("platforms", []) if p.get("platform") == "instagram"), {})


def error_text(l):
    e = l.get("error")
    return str((e.get("message") if isinstance(e, dict) else e) or "no reason given")[:300]


def retry(post_id, key):
    b.c.zcheck(call("POST", f"/posts/{post_id}/retries", key=key, json={}), "retry post")


def delete(post_id):
    """True when the post is gone; False when it is already published."""
    try:
        r = call("DELETE", f"/posts/{post_id}")
    except Refused:
        return False
    if r.status_code != 404:
        b.c.zcheck(r, "cancel post")
    return True
