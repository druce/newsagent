"""Minimal Buffer GraphQL client: publish one post now (X via Buffer).

POST https://api.buffer.com with `Authorization: Bearer <BUFFER_API_KEY>`; `createPost`
with `mode: shareNow`, `schedulingType: automatic` (the only type X channels accept).
Request shape verified against the live API on 2026-12-20. Rate limits (free plan):
150 requests / 15 min, 600 / 24 h, 1,000 per channel / 30 days; exceeding one gives
HTTP 429 + Retry-After, or `RATE_LIMIT_EXCEEDED` in `errors` → `BufferRateLimited`.
"""
from __future__ import annotations

import httpx

API_URL = "https://api.buffer.com"

_CREATE_POST = """
mutation CreatePost($input: CreatePostInput!) {
  createPost(input: $input) {
    __typename
    ... on PostActionSuccess { post { id } }
    ... on MutationError { message }
  }
}
"""


class BufferError(Exception):
    """Buffer refused or failed the request."""


class BufferRateLimited(BufferError):
    def __init__(self, message: str, retry_after: int | None = None):
        super().__init__(message)
        self.retry_after = retry_after


def _retry_after(resp: httpx.Response) -> int | None:
    try:
        return int(resp.headers.get("Retry-After", ""))
    except ValueError:
        return None


def buffer_post(text: str, *, api_key: str, channel_id: str,
                client: httpx.Client | None = None) -> str:
    """Publish `text` on the Buffer channel now; return Buffer's post id."""
    body = {"query": _CREATE_POST, "variables": {"input": {
        "channelId": channel_id, "text": text,
        "schedulingType": "automatic", "mode": "shareNow"}}}
    headers = {"Authorization": f"Bearer {api_key}"}
    own = client is None
    client = client or httpx.Client(timeout=30)
    try:
        resp = client.post(API_URL, json=body, headers=headers)
    finally:
        if own:
            client.close()
    try:
        data = resp.json()
    except ValueError:
        data = {}
    errors = data.get("errors") or []
    codes = {(e.get("extensions") or {}).get("code") for e in errors}
    msg = "; ".join(e.get("message", "") for e in errors) or resp.text[:300]
    if resp.status_code == 429 or "RATE_LIMIT_EXCEEDED" in codes:
        raise BufferRateLimited(f"Buffer rate limit: {msg}", _retry_after(resp))
    if resp.status_code >= 400:
        raise BufferError(f"Buffer HTTP {resp.status_code}: {msg}")
    if errors:
        raise BufferError(f"Buffer error: {msg}")
    res = (data.get("data") or {}).get("createPost") or {}
    if res.get("__typename") != "PostActionSuccess":
        raise BufferError(f"Buffer {res.get('__typename', 'error')}: {res.get('message', res)}")
    return res["post"]["id"]
