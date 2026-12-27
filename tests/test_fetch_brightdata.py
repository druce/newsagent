"""Tests for lib.fetch.brightdata.

Unit tests inject a fake SyncBrightDataClient via the `client=` kwarg so we
don't touch the network. A live integration test (`test_brightdata_live_wsj`)
is gated behind BRIGHTDATA_API_KEY + RUN_LIVE=1 so we don't burn proxy credits
on every test run.
"""
from __future__ import annotations

import os
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from lib.fetch import brightdata


_WSJ = (
    "https://www.wsj.com/tech/ai/"
    "the-american-rebellion-against-ai-is-gaining-steam-94b72529"
)


def _fake_result(status: str = "ready", data: object = None) -> SimpleNamespace:
    return SimpleNamespace(status=status, data=data)


def test_brightdata_returns_text_html_final_url_on_success():
    html = (
        "<html><body>"
        "<article><p>" + ("This is a substantial article body. " * 60) + "</p></article>"
        "</body></html>"
    )
    client = MagicMock()
    client.scrape_url.return_value = _fake_result(data=html)

    text, raw_html, final_url, err = brightdata.scrape_single_url_brightdata(
        "https://www.wsj.com/x", client=client
    )
    assert err is None
    assert raw_html == html
    assert text and len(text) > 100
    assert final_url == "https://www.wsj.com/x"
    client.scrape_url.assert_called_once_with("https://www.wsj.com/x")


def test_brightdata_thin_extract_returns_error():
    html = "<html><body><p>short</p></body></html>"
    client = MagicMock()
    client.scrape_url.return_value = _fake_result(data=html)
    text, raw_html, final_url, err = brightdata.scrape_single_url_brightdata(
        "https://www.wsj.com/x", client=client
    )
    assert text is None
    assert raw_html == html
    assert err is not None and "thin" in err.lower()


def test_brightdata_error_status_returns_error():
    client = MagicMock()
    client.scrape_url.return_value = _fake_result(status="error", data="")
    text, _, _, err = brightdata.scrape_single_url_brightdata(
        "https://www.wsj.com/x", client=client
    )
    assert text is None
    assert err and "status=error" in err


def test_brightdata_error_status_includes_sdk_error_message():
    # The SDK doesn't raise on timeout; it returns success=False with the
    # reason in .error. That reason must reach the pipeline's error string.
    client = MagicMock()
    client.scrape_url.return_value = SimpleNamespace(
        status="error",
        data=None,
        error="Unexpected error: Request timeout after 90 seconds",
    )
    _, _, _, err = brightdata.scrape_single_url_brightdata(
        "https://www.wsj.com/x", client=client
    )
    assert err is not None
    assert err.startswith("bright data status=error")
    assert "Request timeout after 90 seconds" in err


def test_brightdata_default_timeout_allows_slow_wsj_landing():
    # WSJ's landing page took ~110s through Web Unlocker on 2026-11-30.
    assert brightdata._DEFAULT_TIMEOUT >= 180


def test_brightdata_empty_data_returns_error():
    client = MagicMock()
    client.scrape_url.return_value = _fake_result(data="")
    text, _, _, err = brightdata.scrape_single_url_brightdata(
        "https://www.wsj.com/x", client=client
    )
    assert text is None
    assert err and "empty" in err.lower()


def test_brightdata_no_api_key_returns_error(monkeypatch):
    monkeypatch.delenv("BRIGHTDATA_API_KEY", raising=False)
    text, raw_html, final_url, err = brightdata.scrape_single_url_brightdata(
        "https://www.wsj.com/x"
    )
    assert text is None
    assert raw_html is None
    assert err is not None and "BRIGHTDATA_API_KEY" in err


def test_brightdata_passes_zone_when_set():
    client = MagicMock()
    client.scrape_url.return_value = _fake_result(data="<html>" + "x " * 600 + "</html>")
    brightdata.scrape_single_url_brightdata(
        "https://target.example/a", client=client, zone="myzone"
    )
    client.scrape_url.assert_called_once_with("https://target.example/a", zone="myzone")


def test_brightdata_sdk_exception_returns_error():
    client = MagicMock()
    client.scrape_url.side_effect = RuntimeError("boom")
    text, _, _, err = brightdata.scrape_single_url_brightdata(
        "https://x.example/a", client=client
    )
    assert text is None
    assert err and "boom" in err


def test_brightdata_batch_uses_async_client_concurrently(monkeypatch):
    monkeypatch.setenv("BRIGHTDATA_MODE", "api")
    html = "<html>" + ("x " * 600) + "</html>"

    class FakeAsyncClient:
        def __init__(self, **kwargs):
            self.calls: list[str] = []
            self.init_kwargs = kwargs

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def scrape_url(self, url, zone=None):
            self.calls.append(url)
            return _fake_result(data=html)

    instance = FakeAsyncClient()
    from unittest.mock import patch
    with patch("lib.fetch.brightdata.BrightDataClient", return_value=instance):
        results = brightdata.scrape_urls_brightdata(
            ["https://a.example/x", "https://b.example/y"],
            api_key="tok",
            concurrency=8,
        )
    assert set(results.keys()) == {"https://a.example/x", "https://b.example/y"}
    assert all(r[3] is None for r in results.values())  # no errors
    assert sorted(instance.calls) == [
        "https://a.example/x",
        "https://b.example/y",
    ]


def test_brightdata_batch_no_api_key_returns_per_url_errors(monkeypatch):
    monkeypatch.delenv("BRIGHTDATA_API_KEY", raising=False)
    results = brightdata.scrape_urls_brightdata(
        ["https://a.example/x", "https://b.example/y"],
    )
    assert set(results.keys()) == {"https://a.example/x", "https://b.example/y"}
    for _, _, _, err in results.values():
        assert err and "BRIGHTDATA_API_KEY" in err


# ── native proxy transport (default since 2026-12-05) ──────────────────

import asyncio

import httpx

_ARTICLE = "<html><body><article><p>" + ("A substantial article body. " * 60) + "</p></article></body></html>"


def _run_proxy(urls, handler, concurrency=8):
    return asyncio.run(
        brightdata._proxy_scrape_many(
            urls,
            username="u",
            password="p",
            timeout=10,
            concurrency=concurrency,
            transport=httpx.MockTransport(handler),
        )
    )


def test_proxy_is_default_mode():
    assert brightdata._mode() == "proxy"


def test_proxy_success_returns_text_and_final_url():
    def handler(req):
        if req.url.path == "/old":
            return httpx.Response(301, headers={"location": "https://a.example/new"})
        return httpx.Response(200, text=_ARTICLE)

    res = _run_proxy(["https://a.example/old"], handler)
    text, html, final_url, err = res["https://a.example/old"]
    assert err is None
    assert text and len(text) > 400
    assert html == _ARTICLE
    assert final_url == "https://a.example/new"


def test_proxy_http_error_surfaces_brd_reason():
    def handler(req):
        return httpx.Response(502, headers={"x-brd-err-msg": "target blocked"}, text="")

    text, html, _, err = _run_proxy(["https://a.example/x"], handler)["https://a.example/x"]
    assert text is None and html is None
    assert err == "bright data proxy HTTP 502: target blocked"


def test_proxy_thin_extract_keeps_html():
    page = "<html><body><p>Subscribe to read</p></body></html>"
    text, html, _, err = _run_proxy(
        ["https://a.example/x"], lambda req: httpx.Response(200, text=page)
    )["https://a.example/x"]
    assert text is None
    assert html == page
    assert "thin" in err


def test_proxy_transport_exception_is_per_url():
    def handler(req):
        if "bad" in str(req.url):
            raise httpx.ConnectTimeout("slow")
        return httpx.Response(200, text=_ARTICLE)

    res = _run_proxy(["https://a.example/good", "https://a.example/bad"], handler)
    assert res["https://a.example/good"][3] is None
    assert "ConnectTimeout" in res["https://a.example/bad"][3]


def test_proxy_credentials_from_env_skip_api(monkeypatch):
    monkeypatch.setenv("BRIGHTDATA_CUSTOMER_ID", "hl_test")
    monkeypatch.setenv("BRIGHTDATA_ZONE_PASSWORD", "secret")
    user, pw = brightdata._proxy_credentials(None, "zone1")
    assert user == "brd-customer-hl_test-zone-zone1"
    assert pw == "secret"


def test_proxy_credentials_looked_up_from_api_and_cached(monkeypatch):
    calls = []

    class FakeClient:
        def __init__(self, **kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def get(self, url, headers=None, params=None):
            calls.append(url)
            req = httpx.Request("GET", url)
            if url.endswith("/status"):
                return httpx.Response(200, json={"customer": "hl_x"}, request=req)
            return httpx.Response(200, json={"password": ["pw1"]}, request=req)

    monkeypatch.setattr(brightdata, "_cred_cache", {})
    monkeypatch.setattr(brightdata.httpx, "Client", FakeClient)
    assert brightdata._proxy_credentials("tok", "z") == ("brd-customer-hl_x-zone-z", "pw1")
    assert brightdata._proxy_credentials("tok", "z") == ("brd-customer-hl_x-zone-z", "pw1")
    assert len(calls) == 2  # second call served from cache


def test_proxy_mode_batch_routes_through_proxy(monkeypatch):
    monkeypatch.setenv("BRIGHTDATA_CUSTOMER_ID", "hl_test")
    monkeypatch.setenv("BRIGHTDATA_ZONE_PASSWORD", "secret")
    seen = {}

    async def fake_many(urls, **kw):
        seen.update(kw)
        return {u: ("t", "h", u, None) for u in urls}

    monkeypatch.setattr(brightdata, "_proxy_scrape_many", fake_many)
    out = brightdata.scrape_urls_brightdata(["https://a.example/x"])
    assert out == {"https://a.example/x": ("t", "h", "https://a.example/x", None)}
    assert seen["username"] == "brd-customer-hl_test-zone-sdk_unlocker"
    assert seen["password"] == "secret"
    one = brightdata.scrape_single_url_brightdata("https://a.example/y")
    assert one == ("t", "h", "https://a.example/y", None)


@pytest.mark.skipif(
    not (os.environ.get("BRIGHTDATA_API_KEY") and os.environ.get("RUN_LIVE")),
    reason="set BRIGHTDATA_API_KEY and RUN_LIVE=1 to run live Bright Data test",
)
def test_brightdata_live_wsj():  # pragma: no cover - network
    text, raw_html, final_url, err = brightdata.scrape_single_url_brightdata(_WSJ)
    assert err is None, f"Bright Data error: {err}"
    assert raw_html and len(raw_html) > 5000
    assert text and len(text) > 1000
    assert "AI" in text or "ai" in text.lower()
