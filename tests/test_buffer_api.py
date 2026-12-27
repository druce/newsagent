"""lib/buffer_api.py — Buffer GraphQL createPost (X via Buffer)."""
import json

import httpx
import pytest

from lib.buffer_api import BufferError, BufferRateLimited, buffer_post


def _client(handler):
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_buffer_post_success_returns_id_and_sends_input():
    seen = {}

    def h(req):
        seen["auth"] = req.headers["authorization"]
        seen["url"] = str(req.url)
        seen["body"] = json.loads(req.content)
        return httpx.Response(200, json={"data": {"createPost": {
            "__typename": "PostActionSuccess", "post": {"id": "p1"}}}})
    assert buffer_post("hi https://e.com", api_key="K", channel_id="C", client=_client(h)) == "p1"
    assert seen["auth"] == "Bearer K" and seen["url"].startswith("https://api.buffer.com")
    assert seen["body"]["variables"]["input"] == {
        "channelId": "C", "text": "hi https://e.com", "schedulingType": "automatic",
        "mode": "shareNow"}


def test_buffer_post_mutation_error():
    h = lambda req: httpx.Response(200, json={"data": {"createPost": {
        "__typename": "InvalidInputError", "message": "too long"}}})
    with pytest.raises(BufferError, match="too long"):
        buffer_post("t", api_key="K", channel_id="C", client=_client(h))


def test_buffer_post_top_level_errors():
    h = lambda req: httpx.Response(200, json={"errors": [
        {"message": "nope", "extensions": {"code": "UNAUTHORIZED"}}]})
    with pytest.raises(BufferError, match="nope") as e:
        buffer_post("t", api_key="K", channel_id="C", client=_client(h))
    assert not isinstance(e.value, BufferRateLimited)


def test_buffer_post_http_429():
    h = lambda req: httpx.Response(429, headers={"Retry-After": "120"}, json={"errors": [
        {"message": "slow down", "extensions": {"code": "RATE_LIMIT_EXCEEDED", "window": "15m"}}]})
    with pytest.raises(BufferRateLimited) as e:
        buffer_post("t", api_key="K", channel_id="C", client=_client(h))
    assert e.value.retry_after == 120


def test_buffer_post_rate_limit_code_on_200():
    h = lambda req: httpx.Response(200, json={"errors": [
        {"message": "limit", "extensions": {"code": "RATE_LIMIT_EXCEEDED"}}]})
    with pytest.raises(BufferRateLimited):
        buffer_post("t", api_key="K", channel_id="C", client=_client(h))


def test_buffer_post_http_500():
    h = lambda req: httpx.Response(500, text="oops")
    with pytest.raises(BufferError, match="500"):
        buffer_post("t", api_key="K", channel_id="C", client=_client(h))
