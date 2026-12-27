"""Bright Data Web Unlocker fetcher.

Two transports (``BRIGHTDATA_MODE``):
  - ``proxy`` (default): the native proxy endpoint ``brd.superproxy.io:44445``
    with zone credentials. Adopted 2026-12-05 after the REST ``/request``
    endpoint started rejecting us with ``403 Access from this IP is not
    allowed``; Bright Data support offered the proxy as the workaround.
    Credentials: ``BRIGHTDATA_CUSTOMER_ID`` / ``BRIGHTDATA_ZONE_PASSWORD`` if set,
    otherwise looked up once per process from the account API with
    ``BRIGHTDATA_API_KEY`` (``/status`` → customer, ``/zone`` → password).
    The unlocker re-signs TLS, so point ``BRIGHTDATA_CA_CERT`` at Bright Data's
    CA bundle to verify; without it certificate checks are skipped (curl -k).
  - ``api``: the brightdata-sdk REST client (the original path).

Routes URLs through the Bright Data Web Unlocker proxy and returns extracted
article text + raw HTML. Used for domains we know are paywalled or aggressively
anti-bot (Bloomberg, WSJ, CNN, FT, Forbes, Fast Company, ...). Domains opt in
via `sites.bright_data_enabled=1`.

The functions mirror `lib.steps.download._http_fetch`'s return shape
`(text, html, final_url, error)` so the download step can route either path
through the same persistence code.

Concurrency model:
  - `scrape_urls_brightdata(urls)` uses the async `BrightDataClient` and runs
    requests in parallel under an `asyncio.Semaphore` (default 8). The caller
    surface stays synchronous via `asyncio.run`.
  - `scrape_single_url_brightdata(url)` uses the sync client for one-shot
    calls; cheap when you only need one URL.
"""
from __future__ import annotations

import asyncio
import os
from typing import Any, Iterable, Optional

import httpx

from lib.fetch.extract import extract_article_text

try:
    from brightdata import BrightDataClient, SyncBrightDataClient
except ImportError:  # pragma: no cover - dep is in pyproject
    BrightDataClient = None  # type: ignore[assignment,misc]
    SyncBrightDataClient = None  # type: ignore[assignment,misc]


_MIN_TEXT_CHARS = 400
# WSJ's landing page took ~110s through Web Unlocker (2026-11-30); at 90s the
# SDK gave up with "Request timeout after 90 seconds".
_DEFAULT_TIMEOUT = 180
_DEFAULT_CONCURRENCY = 8
_DEFAULT_ZONE = "sdk_unlocker"
_PROXY_URL = "http://brd.superproxy.io:44445"
_API = "https://api.brightdata.com"

_Result = tuple[Optional[str], Optional[str], Optional[str], Optional[str]]

# (customer, zone) -> password; filled lazily from the account API.
_cred_cache: dict[tuple[str, str], tuple[str, str]] = {}


def _mode() -> str:
    return (os.environ.get("BRIGHTDATA_MODE") or "proxy").strip().lower()


def _proxy_credentials(api_key: Optional[str], zone: str) -> tuple[str, str]:
    """Return (proxy_username, password) for `zone`. Raises RuntimeError with a
    short reason when they can't be determined."""
    customer = os.environ.get("BRIGHTDATA_CUSTOMER_ID")
    password = os.environ.get("BRIGHTDATA_ZONE_PASSWORD")
    if not (customer and password):
        if not api_key:
            raise RuntimeError("BRIGHTDATA_API_KEY not set")
        key = (api_key, zone)
        if key not in _cred_cache:
            auth = {"Authorization": f"Bearer {api_key}"}
            with httpx.Client(timeout=30) as c:
                if not customer:
                    r = c.get(f"{_API}/status", headers=auth)
                    r.raise_for_status()
                    customer = r.json().get("customer")
                if not password:
                    r = c.get(f"{_API}/zone", params={"zone": zone}, headers=auth)
                    r.raise_for_status()
                    pw = r.json().get("password")
                    password = pw[0] if isinstance(pw, list) and pw else pw
            if not customer or not password:
                raise RuntimeError(f"could not look up proxy credentials for zone {zone}")
            _cred_cache[key] = (customer, password)
        cached_customer, cached_password = _cred_cache[key]
        customer = customer or cached_customer
        password = password or cached_password
    return f"brd-customer-{customer}-zone-{zone}", password


def _verify() -> Any:
    return os.environ.get("BRIGHTDATA_CA_CERT") or False


def _interpret_response(url: str, resp: httpx.Response) -> _Result:
    """Map a proxy HTTP response into our (text, html, final_url, error) tuple."""
    final_url = str(resp.url) or url
    if resp.status_code != 200:
        reason = resp.headers.get("x-brd-err-msg") or resp.headers.get("x-brd-error") or ""
        msg = f"bright data proxy HTTP {resp.status_code}"
        if reason:
            msg = f"{msg}: {reason}"
        return None, None, final_url, msg[:200]
    html = resp.text
    if not html:
        return None, None, final_url, "bright data returned empty body"
    text = _extract_text(html)
    if not text or len(text) < _MIN_TEXT_CHARS:
        return None, html, final_url, f"thin extract ({len(text) if text else 0} chars)"
    return text, html, final_url, None


def _proxy_client_kwargs(username: str, password: str, timeout: int) -> dict[str, Any]:
    return dict(
        proxy=httpx.Proxy(_PROXY_URL, auth=(username, password)),
        verify=_verify(),
        timeout=httpx.Timeout(timeout, connect=30),
        follow_redirects=True,
    )


async def _proxy_scrape_many(
    urls: list[str],
    *,
    username: str,
    password: str,
    timeout: int,
    concurrency: int,
    transport: Optional[httpx.AsyncBaseTransport] = None,
) -> dict[str, _Result]:
    sem = asyncio.Semaphore(concurrency)
    kwargs = _proxy_client_kwargs(username, password, timeout)
    if transport is not None:
        kwargs = {"transport": transport, "follow_redirects": True}

    async def one(c: httpx.AsyncClient, u: str) -> _Result:
        async with sem:
            try:
                resp = await c.get(u)
            except Exception as exc:
                return None, None, None, f"bright data proxy error: {type(exc).__name__}: {exc}"[:200]
        return _interpret_response(u, resp)

    async with httpx.AsyncClient(**kwargs) as c:
        results = await asyncio.gather(*(one(c, u) for u in urls))
    return dict(zip(urls, results))


def _extract_text(html: str) -> Optional[str]:
    return extract_article_text(html)


def _interpret_result(
    url: str, result: Any
) -> tuple[Optional[str], Optional[str], Optional[str], Optional[str]]:
    """Map a BD ScrapeResult into our (text, html, final_url, error) tuple."""
    status = getattr(result, "status", None)
    data = getattr(result, "data", None)
    if status and status != "ready":
        # The SDK doesn't raise on failures like timeouts — it returns
        # success=False with the reason in .error. Surface it.
        reason = getattr(result, "error", None)
        msg = f"bright data status={status}"
        if reason:
            msg = f"{msg}: {reason}"[:200]
        return None, None, url, msg
    html = data if isinstance(data, str) else (str(data) if data else "")
    if not html:
        return None, None, url, "bright data returned empty body"
    text = _extract_text(html)
    if not text or len(text) < _MIN_TEXT_CHARS:
        return None, html, url, f"thin extract ({len(text) if text else 0} chars)"
    return text, html, url, None


def _scrape_with(
    client: Any, url: str, zone: Optional[str]
) -> tuple[Optional[str], Optional[str], Optional[str], Optional[str]]:
    """Scrape `url` using an already-entered SYNC `client`."""
    try:
        result = client.scrape_url(url, zone=zone) if zone else client.scrape_url(url)
    except Exception as exc:
        return None, None, None, f"bright data error: {exc}"[:200]
    return _interpret_result(url, result)


def scrape_single_url_brightdata(
    url: str,
    *,
    api_key: Optional[str] = None,
    zone: Optional[str] = None,
    timeout: int = _DEFAULT_TIMEOUT,
    client: Optional[Any] = None,
) -> tuple[Optional[str], Optional[str], Optional[str], Optional[str]]:
    """Fetch a single URL via Bright Data Web Unlocker. Convenience one-shot
    wrapper — for multiple URLs, prefer `scrape_urls_brightdata` to amortize
    client setup and run concurrently.

    Returns:
        (text, html, final_url, error). On success: text/html/final_url are set
        and error is None. On failure: text is None and error is a short
        message; html may still be populated when extraction was too thin.

        `final_url` echoes back the input URL — Web Unlocker doesn't surface
        a post-redirect canonical URL. Downstream can parse
        `<link rel="canonical">` from the HTML if needed.
    """
    if client is not None:
        zone = zone or os.environ.get("BRIGHTDATA_ZONE") or None
        return _scrape_with(client, url, zone)

    if _mode() == "proxy":
        return scrape_urls_brightdata(
            [url], api_key=api_key, zone=zone, timeout=timeout, concurrency=1
        )[url]

    if SyncBrightDataClient is None:
        return None, None, None, "brightdata-sdk not installed"

    api_key = api_key or os.environ.get("BRIGHTDATA_API_KEY")
    if not api_key:
        return None, None, None, "BRIGHTDATA_API_KEY not set"

    zone = zone or os.environ.get("BRIGHTDATA_ZONE") or None

    try:
        with SyncBrightDataClient(
            token=api_key,
            timeout=timeout,
            web_unlocker_zone=zone,
            auto_create_zones=True,
            validate_token=False,
        ) as c:
            return _scrape_with(c, url, zone)
    except Exception as exc:
        return None, None, None, f"bright data client error: {exc}"[:200]


async def _ascrape_one(
    client: Any,
    sem: asyncio.Semaphore,
    url: str,
    zone: Optional[str],
) -> tuple[Optional[str], Optional[str], Optional[str], Optional[str]]:
    async with sem:
        try:
            result = (
                await client.scrape_url(url, zone=zone)
                if zone
                else await client.scrape_url(url)
            )
        except Exception as exc:
            return None, None, None, f"bright data error: {exc}"[:200]
    return _interpret_result(url, result)


async def _ascrape_many(
    urls: list[str],
    *,
    api_key: str,
    zone: Optional[str],
    timeout: int,
    concurrency: int,
) -> dict[str, tuple[Optional[str], Optional[str], Optional[str], Optional[str]]]:
    assert BrightDataClient is not None  # gated by caller
    sem = asyncio.Semaphore(concurrency)
    async with BrightDataClient(
        token=api_key,
        timeout=timeout,
        web_unlocker_zone=zone,
        auto_create_zones=True,
        validate_token=False,
    ) as c:
        results = await asyncio.gather(
            *(_ascrape_one(c, sem, u, zone) for u in urls)
        )
    return {u: r for u, r in zip(urls, results)}


def scrape_urls_brightdata(
    urls: Iterable[str],
    *,
    api_key: Optional[str] = None,
    zone: Optional[str] = None,
    timeout: int = _DEFAULT_TIMEOUT,
    concurrency: int = _DEFAULT_CONCURRENCY,
) -> dict[str, tuple[Optional[str], Optional[str], Optional[str], Optional[str]]]:
    """Scrape many URLs concurrently via the async Bright Data client.

    Returns:
        Dict mapping each input URL to its `(text, html, final_url, error)`
        tuple. Order of the input is preserved by insertion order of the dict.
        Up to `concurrency` (default 8) requests run in parallel under an
        asyncio.Semaphore.
    """
    urls = list(urls)
    out: dict[str, tuple[Optional[str], Optional[str], Optional[str], Optional[str]]] = {}

    if not urls:
        return out

    if _mode() == "proxy":
        api_key = api_key or os.environ.get("BRIGHTDATA_API_KEY")
        zone = zone or os.environ.get("BRIGHTDATA_ZONE") or _DEFAULT_ZONE
        try:
            username, password = _proxy_credentials(api_key, zone)
        except Exception as exc:
            err = f"bright data proxy credentials: {exc}"[:200]
            return {u: (None, None, None, err) for u in urls}
        try:
            return asyncio.run(
                _proxy_scrape_many(
                    urls,
                    username=username,
                    password=password,
                    timeout=timeout,
                    concurrency=concurrency,
                )
            )
        except Exception as exc:
            err = f"bright data proxy error: {exc}"[:200]
            return {u: (None, None, None, err) for u in urls}

    if BrightDataClient is None:
        for u in urls:
            out[u] = (None, None, None, "brightdata-sdk not installed")
        return out

    api_key = api_key or os.environ.get("BRIGHTDATA_API_KEY")
    if not api_key:
        for u in urls:
            out[u] = (None, None, None, "BRIGHTDATA_API_KEY not set")
        return out

    zone = zone or os.environ.get("BRIGHTDATA_ZONE") or None

    try:
        return asyncio.run(
            _ascrape_many(
                urls,
                api_key=api_key,
                zone=zone,
                timeout=timeout,
                concurrency=concurrency,
            )
        )
    except Exception as exc:
        err = f"bright data client error: {exc}"[:200]
        for u in urls:
            out.setdefault(u, (None, None, None, err))
    return out
