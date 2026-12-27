import json
import sqlite3
from pathlib import Path
from unittest.mock import patch
from click.testing import CliRunner

from lib.db import init_db, Site
from lib.state import NewsletterAgentState, StepStatus
from lib.steps.download import cli as download_cli


def _body(label: str) -> str:
    """An extracted article body comfortably above the 500-char min."""
    return f"Article body {label}. " + ("Long-form text. " * 50)


def _setup(tmp_db):
    init_db(tmp_db)
    state = NewsletterAgentState(session_id="d1", db_path=tmp_db)
    state.complete_step("start")
    state.complete_step("gather")
    state.headline_data = [
        {"source": "S", "title": "T1", "url": "https://example.com/a"},
        {"source": "S", "title": "T2", "url": "https://example.com/b"},
    ]
    state.save_checkpoint("gather")
    with sqlite3.connect(tmp_db) as conn:
        for h in state.headline_data:
            conn.execute(
                "INSERT INTO urls (initial_url, final_url, title, source) "
                "VALUES (?, ?, ?, ?)",
                (h["url"], h["url"], h["title"], h["source"]),
            )
        conn.commit()
    return state


def test_download_phase1_http_success_writes_paired_files(tmp_path, tmp_db, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _setup(tmp_db)

    def fake_http(url):
        if url.endswith("/a"):
            return _body("A"), "<html>RAW-A</html>", "https://canonical.example.com/article-a", None
        return _body("B"), "<html>RAW-B</html>", "https://example.com/b", None

    with patch("lib.steps.download._http_fetch", side_effect=fake_http):
        with patch("lib.steps.download.fetch_urls_html_batch") as pw:
            runner = CliRunner()
            result = runner.invoke(download_cli, ["--db", tmp_db, "--session", "d1"])
    assert result.exit_code == 0, result.output
    pw.assert_not_called()

    state = NewsletterAgentState(session_id="d1", db_path=tmp_db).load_latest_from_db()
    for h in state.headline_data:
        txt = Path(h["text_path"])
        html = Path(h["html_path"])
        assert txt.exists() and html.exists()
        assert txt.parent.name == "txt"
        assert html.parent.name == "html"
        # Paired filenames: same stem, different extension
        assert txt.stem == html.stem
        # Domain-prefixed
        assert txt.name.startswith(h["final_url"].split("//")[1].split("/")[0] + ".")

    # urls.final_url should reflect redirect
    with sqlite3.connect(tmp_db) as conn:
        rows = dict(conn.execute("SELECT initial_url, final_url FROM urls").fetchall())
    assert rows["https://example.com/a"] == "https://canonical.example.com/article-a"


def test_download_clears_directories_at_start(tmp_path, tmp_db, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _setup(tmp_db)

    # Pre-populate with stale files that must be deleted before the run
    Path("download/txt").mkdir(parents=True)
    Path("download/html").mkdir(parents=True)
    Path("download/txt/stale.txt").write_text("OLD")
    Path("download/html/stale.html").write_text("OLD")

    def fake_http(url):
        return _body("ok"), "<html>ok</html>", url, None

    with patch("lib.steps.download._http_fetch", side_effect=fake_http):
        runner = CliRunner()
        runner.invoke(download_cli, ["--db", tmp_db, "--session", "d1"])

    assert not Path("download/txt/stale.txt").exists()
    assert not Path("download/html/stale.html").exists()
    # The two new articles should be there
    assert len(list(Path("download/txt").glob("*.txt"))) == 2
    assert len(list(Path("download/html").glob("*.html"))) == 2


def test_download_falls_back_to_playwright_on_http_failure(tmp_path, tmp_db, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _setup(tmp_db)

    def fake_http(url):
        return None, None, None, "http 403"

    pw_return = {
        "https://example.com/a": (
            "<html><body>" + _body("A") + "</body></html>",
            "https://example.com/a-final",
            None,
        ),
        "https://example.com/b": (
            "<html><body>" + _body("B") + "</body></html>",
            "https://example.com/b-final",
            None,
        ),
    }
    with patch("lib.steps.download._http_fetch", side_effect=fake_http):
        with patch("lib.steps.download.fetch_urls_html_batch",
                   return_value=pw_return) as pw:
            runner = CliRunner()
            result = runner.invoke(download_cli, ["--db", tmp_db, "--session", "d1"])
    assert result.exit_code == 0, result.output
    pw.assert_called_once()

    # Per policy: download must NOT auto-write sites.scrape_method based on
    # a successful Playwright fallback. The sites table is operator-curated;
    # the runtime adapts via the fallback chain regardless.
    with sqlite3.connect(tmp_db) as conn:
        s = Site.get_by_domain(conn, "example.com")
    if s is not None:
        assert s.scrape_method is None

    # Both txt and html written for playwright path too
    assert len(list(Path("download/txt").glob("*.txt"))) == 2
    assert len(list(Path("download/html").glob("*.html"))) == 2


def test_download_skips_http_for_pinned_playwright_domains(tmp_path, tmp_db, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _setup(tmp_db)
    with sqlite3.connect(tmp_db) as conn:
        Site(domain="example.com", scrape_method="playwright").upsert(conn)

    pw_return = {
        "https://example.com/a": (
            "<html>" + _body("A") + "</html>",
            "https://example.com/a", None,
        ),
        "https://example.com/b": (
            "<html>" + _body("B") + "</html>",
            "https://example.com/b", None,
        ),
    }
    with patch("lib.steps.download._http_fetch") as http_mock:
        with patch("lib.steps.download.fetch_urls_html_batch",
                   return_value=pw_return) as pw:
            runner = CliRunner()
            runner.invoke(download_cli, ["--db", tmp_db, "--session", "d1"])
    http_mock.assert_not_called()
    pw.assert_called_once()


def test_download_writes_report(tmp_path, tmp_db, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _setup(tmp_db)

    def fake_http(url):
        return _body("ok"), "<html>ok</html>", url, None

    with patch("lib.steps.download._http_fetch", side_effect=fake_http):
        runner = CliRunner()
        runner.invoke(download_cli, ["--db", tmp_db, "--session", "d1"])

    report = json.loads(Path("runs/d1/download.json").read_text())
    assert report["downloaded"] == 2
    assert report["http_succeeded"] == 1


def test_download_records_failures_when_both_phases_fail(tmp_path, tmp_db, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _setup(tmp_db)

    def fake_http(url):
        return None, None, None, "http 500"

    pw_return = {
        "https://example.com/a": (None, None, "Timeout"),
        "https://example.com/b": (None, None, "Timeout"),
    }
    with patch("lib.steps.download._http_fetch", side_effect=fake_http):
        with patch("lib.steps.download.fetch_urls_html_batch",
                   return_value=pw_return):
            runner = CliRunner()
            runner.invoke(download_cli, ["--db", tmp_db, "--session", "d1"])

    report = json.loads(Path("runs/d1/download.json").read_text())
    assert report["downloaded"] == 0
    assert len(report["failures"]) == 2


def test_download_routes_bright_data_enabled_domain_through_bd(
    tmp_path, tmp_db, monkeypatch
):
    """Domains marked bright_data_enabled=1 must skip http+playwright entirely
    and go straight through the Bright Data fetcher."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("BRIGHTDATA_API_KEY", "test-key")
    init_db(tmp_db)
    state = NewsletterAgentState(session_id="bd1", db_path=tmp_db)
    state.complete_step("start")
    state.complete_step("gather")
    state.headline_data = [
        {"source": "S", "title": "T", "url": "https://www.wsj.com/article-x"},
    ]
    state.save_checkpoint("gather")
    with sqlite3.connect(tmp_db) as conn:
        conn.execute(
            "INSERT INTO urls (initial_url, final_url, title, source) "
            "VALUES (?, ?, ?, ?)",
            (state.headline_data[0]["url"], state.headline_data[0]["url"], "T", "S"),
        )
        conn.commit()

    bd_text = _body("WSJ")
    bd_html = "<html>" + bd_text + "</html>"
    bd_return = {
        "https://www.wsj.com/article-x":
            (bd_text, bd_html, "https://www.wsj.com/article-x", None),
    }
    with patch("lib.steps.download.scrape_urls_brightdata",
               return_value=bd_return) as bd:
        with patch("lib.steps.download._http_fetch") as http_mock:
            with patch("lib.steps.download.fetch_urls_html_batch") as pw:
                runner = CliRunner()
                result = runner.invoke(
                    download_cli, ["--db", tmp_db, "--session", "bd1"]
                )
    assert result.exit_code == 0, result.output
    bd.assert_called_once()
    # The BD-enabled URL was passed in as a Phase-0 candidate.
    called_with_urls = list(bd.call_args[0][0])
    assert called_with_urls == ["https://www.wsj.com/article-x"]
    http_mock.assert_not_called()
    pw.assert_not_called()

    # sites.scrape_method should NOT be set to 'bright_data' — that column
    # is for http/playwright. The bright_data_enabled flag governs BD.
    with sqlite3.connect(tmp_db) as conn:
        s = Site.get_by_domain(conn, "www.wsj.com")
    assert s is not None
    assert s.scrape_method is None
    assert s.bright_data_enabled is True


def test_download_falls_back_to_bright_data_on_playwright_failure(
    tmp_path, tmp_db, monkeypatch
):
    """When http AND playwright both fail on a normal domain, the URL falls
    through to a Bright Data attempt and can still be rescued."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("BRIGHTDATA_API_KEY", "test-key")
    _setup(tmp_db)

    def fake_http(url):
        return None, None, None, "http 403"

    pw_return = {
        "https://example.com/a": (None, None, "Timeout"),
        "https://example.com/b": (None, None, "Timeout"),
    }
    bd_text = _body("rescued")
    bd_html = "<html>" + bd_text + "</html>"
    bd_return = {
        "https://example.com/a": (bd_text, bd_html, "https://example.com/a", None),
        "https://example.com/b": (bd_text, bd_html, "https://example.com/b", None),
    }

    with patch("lib.steps.download._http_fetch", side_effect=fake_http):
        with patch("lib.steps.download.fetch_urls_html_batch",
                   return_value=pw_return):
            with patch("lib.steps.download.scrape_urls_brightdata",
                       return_value=bd_return) as bd:
                runner = CliRunner()
                result = runner.invoke(
                    download_cli, ["--db", tmp_db, "--session", "d1"]
                )
    assert result.exit_code == 0, result.output
    bd.assert_called_once()
    fallback_urls = sorted(bd.call_args[0][0])
    assert fallback_urls == ["https://example.com/a", "https://example.com/b"]

    report = json.loads(Path("runs/d1/download.json").read_text())
    assert report["downloaded"] == 2  # both rescued by BD
    assert report["failures"] == []


def test_download_bright_data_failure_is_recorded_with_prior_error(
    tmp_path, tmp_db, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("BRIGHTDATA_API_KEY", "test-key")
    _setup(tmp_db)

    def fake_http(url):
        return None, None, None, "http 500"

    pw_return = {
        "https://example.com/a": (None, None, "pw timeout"),
        "https://example.com/b": (None, None, "pw timeout"),
    }
    bd_return = {
        "https://example.com/a": (None, None, None, "bd failed"),
        "https://example.com/b": (None, None, None, "bd failed"),
    }

    with patch("lib.steps.download._http_fetch", side_effect=fake_http):
        with patch("lib.steps.download.fetch_urls_html_batch",
                   return_value=pw_return):
            with patch("lib.steps.download.scrape_urls_brightdata",
                       return_value=bd_return):
                runner = CliRunner()
                runner.invoke(download_cli, ["--db", tmp_db, "--session", "d1"])

    report = json.loads(Path("runs/d1/download.json").read_text())
    assert report["downloaded"] == 0
    assert len(report["failures"]) == 2
    for f in report["failures"]:
        assert f["phase"] == "bright_data_fallback"
        assert "pw timeout" in f["error"]
        assert "bd failed" in f["error"]


def test_download_respects_max_flag(tmp_path, tmp_db, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _setup(tmp_db)

    calls: list[str] = []

    def fake_http(url):
        calls.append(url)
        return _body("ok"), "<html>ok</html>", url, None

    with patch("lib.steps.download._http_fetch", side_effect=fake_http):
        runner = CliRunner()
        runner.invoke(download_cli, ["--db", tmp_db, "--session", "d1", "--max", "1"])
    assert len(calls) == 1


def test_download_uses_canonical_url_when_present(tmp_path, tmp_db, monkeypatch):
    """When the fetched HTML carries a same-domain <link rel='canonical'>,
    final_url and the cache key should follow the canonical, not the
    post-redirect URL."""
    monkeypatch.chdir(tmp_path)
    _setup(tmp_db)

    canonical_html = (
        '<html><head>'
        '<link rel="canonical" href="https://example.com/canonical-a">'
        '</head><body>' + ("body text " * 100) + '</body></html>'
    )

    def fake_http(url):
        if url.endswith("/a"):
            return _body("A"), canonical_html, "https://example.com/redirected-a", None
        return _body("B"), "<html>nope</html>", "https://example.com/b", None

    with patch("lib.steps.download._http_fetch", side_effect=fake_http):
        with patch("lib.steps.download.fetch_urls_html_batch"):
            runner = CliRunner()
            result = runner.invoke(download_cli, ["--db", tmp_db, "--session", "d1"])
            assert result.exit_code == 0, result.output

    with sqlite3.connect(tmp_db) as conn:
        row = conn.execute(
            "SELECT final_url FROM urls WHERE initial_url=?",
            ("https://example.com/a",),
        ).fetchone()
    assert row[0] == "https://example.com/canonical-a"


def test_download_ignores_cross_domain_canonical(tmp_path, tmp_db, monkeypatch):
    """A canonical pointing to a different domain must be rejected; the
    post-redirect URL wins."""
    monkeypatch.chdir(tmp_path)
    _setup(tmp_db)

    hostile_html = (
        '<html><head>'
        '<link rel="canonical" href="https://attacker.com/take-over">'
        '</head><body>' + ("body text " * 100) + '</body></html>'
    )

    def fake_http(url):
        return _body("X"), hostile_html, "https://example.com/redirected-a", None

    with patch("lib.steps.download._http_fetch", side_effect=fake_http):
        with patch("lib.steps.download.fetch_urls_html_batch"):
            runner = CliRunner()
            result = runner.invoke(download_cli, ["--db", tmp_db, "--session", "d1"])
            assert result.exit_code == 0, result.output

    with sqlite3.connect(tmp_db) as conn:
        rows = {r[0] for r in conn.execute("SELECT final_url FROM urls").fetchall()}
    assert "https://example.com/redirected-a" in rows
    assert not any("attacker.com" in u for u in rows)


def test_site_name_resolves_via_domain_regardless_of_source_label(tmp_path, tmp_db, monkeypatch):
    """An article gathered with source='Hacker News' whose final_url is on
    nytimes.com must be labeled with the NYT name from sites.name — no
    aggregator allowlist required."""
    monkeypatch.chdir(tmp_path)
    init_db(tmp_db)
    # Seed the publisher domain in sites.
    with sqlite3.connect(tmp_db) as conn:
        conn.execute(
            "INSERT INTO sites(domain, name) VALUES(?, ?)",
            ("nytimes.com", "The New York Times"),
        )
        conn.commit()

    state = NewsletterAgentState(session_id="d1", db_path=tmp_db)
    state.complete_step("start")
    state.complete_step("gather")
    state.headline_data = [
        {"source": "Hacker News", "title": "T", "url": "https://news.ycombinator.com/item?id=1"},
    ]
    state.save_checkpoint("gather")
    with sqlite3.connect(tmp_db) as conn:
        conn.execute(
            "INSERT INTO urls(initial_url, final_url, title, source) VALUES(?, ?, ?, ?)",
            ("https://news.ycombinator.com/item?id=1",
             "https://news.ycombinator.com/item?id=1",
             "T", "Hacker News"),
        )
        conn.commit()

    def fake_http(url):
        # HN linkout resolves to NYT after redirect.
        return _body("nyt"), "<html><body>" + ("text " * 200) + "</body></html>", \
            "https://www.nytimes.com/2026/foo", None

    with patch("lib.steps.download._http_fetch", side_effect=fake_http):
        with patch("lib.steps.download.fetch_urls_html_batch"):
            runner = CliRunner()
            result = runner.invoke(download_cli, ["--db", tmp_db, "--session", "d1"])
            assert result.exit_code == 0, result.output

    reloaded = NewsletterAgentState(session_id="d1", db_path=tmp_db).load_latest_from_db()
    assert reloaded is not None
    h = reloaded.headline_data[0]
    assert h.get("site_name") == "The New York Times", h


def test_download_writes_sitename_batches_instead_of_llm_call(tmp_path, tmp_db, monkeypatch):
    """Default run must NOT call any LLM; unknown domains become batch files."""
    monkeypatch.chdir(tmp_path)
    _setup(tmp_db)

    def fake_http(url):
        return _body("X"), "<html>RAW</html>", url, None

    def boom(*args, **kwargs):
        raise AssertionError("call_prompt must not run in default download mode")

    with patch("lib.steps.download._http_fetch", side_effect=fake_http):
        with patch("lib.steps.download.fetch_urls_html_batch"):
            with patch("lib.steps.download.call_prompt", side_effect=boom):
                runner = CliRunner()
                result = runner.invoke(download_cli, ["--db", tmp_db, "--session", "d1"])
    assert result.exit_code == 0, result.output

    batch_path = tmp_path / "runs" / "d1" / "sitename-batches" / "batch-000.json"
    assert batch_path.exists()
    assert str(batch_path) in result.output          # prepare prints every path
    payload = json.loads(batch_path.read_text())
    assert payload["ids"] == ["0"]
    assert payload["items"] == [{"id": "0", "domain": "example.com"}]
    assert "system_prompt" in payload and "site name" in payload["system_prompt"].lower()
    assert "example.com" in payload["user_prompt"]
    assert payload["output_schema"]["title"] == "SitenameOutput"
    # step still completes; headlines got the fallback name for now
    state = NewsletterAgentState(session_id="d1", db_path=tmp_db).load_latest_from_db()
    assert state.get_step("download").status == StepStatus.COMPLETE
    assert all(h.get("site_name") for h in state.headline_data)


def test_download_writes_no_sitename_batches_when_domains_known(tmp_path, tmp_db, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _setup(tmp_db)
    with sqlite3.connect(tmp_db) as conn:
        Site(domain="example.com", name="Example News").upsert(conn)

    def fake_http(url):
        return _body("X"), "<html>RAW</html>", url, None

    with patch("lib.steps.download._http_fetch", side_effect=fake_http):
        with patch("lib.steps.download.fetch_urls_html_batch"):
            runner = CliRunner()
            result = runner.invoke(download_cli, ["--db", tmp_db, "--session", "d1"])
    assert result.exit_code == 0, result.output
    assert not (tmp_path / "runs" / "d1" / "sitename-batches").exists()
    state = NewsletterAgentState(session_id="d1", db_path=tmp_db).load_latest_from_db()
    assert all(h["site_name"] == "Example News" for h in state.headline_data)


def _write_sitename_fixture(tmp_path, session_id="d1"):
    """A prepared batch (as Task 1 writes it) + a matching Haiku result file."""
    batches = tmp_path / "runs" / session_id / "sitename-batches"
    results = tmp_path / "runs" / session_id / "sitename-results"
    batches.mkdir(parents=True)
    results.mkdir(parents=True)
    (batches / "batch-000.json").write_text(json.dumps({
        "batch_id": 0,
        "session_id": session_id,
        "ids": ["0"],
        "items": [{"id": "0", "domain": "example.com"}],
        "system_prompt": "s",
        "user_prompt": "u",
        "output_schema": {},
    }))
    (results / "batch-000.json").write_text(json.dumps({
        "results": [{"id": "0", "domain": "example.com", "site_name": "Example News"}],
    }))
    return results


def test_apply_sitenames_upserts_and_reassigns(tmp_path, tmp_db, monkeypatch):
    monkeypatch.chdir(tmp_path)
    state = _setup(tmp_db)
    for h in state.headline_data:
        h["site_name"] = "example.com"          # stale bare-domain fallback
    state.complete_step("download")
    state.save_checkpoint("download")
    results = _write_sitename_fixture(tmp_path)

    runner = CliRunner()
    result = runner.invoke(download_cli, [
        "--db", tmp_db, "--session", "d1", "--apply-sitenames", str(results),
    ])
    assert result.exit_code == 0, result.output

    with sqlite3.connect(tmp_db) as conn:
        row = conn.execute(
            "SELECT name FROM sites WHERE domain='example.com'").fetchone()
    assert row == ("Example News",)
    state = NewsletterAgentState(session_id="d1", db_path=tmp_db).load_latest_from_db()
    assert all(h["site_name"] == "Example News" for h in state.headline_data)
    report = json.loads((tmp_path / "runs" / "d1" / "sitename.json").read_text())
    assert report["resolved"] == 1


def test_apply_sitenames_reports_missing_ids(tmp_path, tmp_db, monkeypatch):
    monkeypatch.chdir(tmp_path)
    state = _setup(tmp_db)
    state.complete_step("download")
    state.save_checkpoint("download")
    results = _write_sitename_fixture(tmp_path)
    # batch expects ids {"0","1"} but the result only covers "0"
    batches = tmp_path / "runs" / "d1" / "sitename-batches"
    payload = json.loads((batches / "batch-000.json").read_text())
    payload["ids"] = ["0", "1"]
    payload["items"].append({"id": "1", "domain": "other.com"})
    (batches / "batch-000.json").write_text(json.dumps(payload))

    runner = CliRunner()
    result = runner.invoke(download_cli, [
        "--db", tmp_db, "--session", "d1", "--apply-sitenames", str(results),
    ])
    assert result.exit_code == 0, result.output   # partial results still apply
    assert "missing" in result.output
    with sqlite3.connect(tmp_db) as conn:
        assert conn.execute(
            "SELECT name FROM sites WHERE domain='example.com'").fetchone()


def test_apply_sitenames_without_batches_is_noop(tmp_path, tmp_db, monkeypatch):
    monkeypatch.chdir(tmp_path)
    state = _setup(tmp_db)
    state.complete_step("download")
    state.save_checkpoint("download")
    runner = CliRunner()
    result = runner.invoke(download_cli, [
        "--db", tmp_db, "--session", "d1",
        "--apply-sitenames", str(tmp_path / "runs" / "d1" / "sitename-results"),
    ])
    assert result.exit_code == 0, result.output
    assert "nothing to apply" in result.output.lower()


def test_download_engine_flag_resolves_sitenames_in_process(tmp_path, tmp_db, monkeypatch):
    """--engine keeps the classic path for cron: no batch files, direct upsert."""
    from lib.prompts.sitename import SitenameOutput, SitenameRecord

    monkeypatch.chdir(tmp_path)
    _setup(tmp_db)

    def fake_http(url):
        return _body("X"), "<html>RAW</html>", url, None

    fake_out = SitenameOutput(results=[
        SitenameRecord(id="0", domain="example.com", site_name="Example News"),
    ])
    with patch("lib.steps.download._http_fetch", side_effect=fake_http):
        with patch("lib.steps.download.fetch_urls_html_batch"):
            with patch("lib.steps.download.call_prompt", return_value=fake_out) as cp:
                runner = CliRunner()
                result = runner.invoke(download_cli, [
                    "--db", tmp_db, "--session", "d1",
                    "--engine", "google:gemini-3.1-flash-lite",
                ])
    assert result.exit_code == 0, result.output
    cp.assert_called_once()
    assert cp.call_args.kwargs.get("engine") == "google:gemini-3.1-flash-lite"
    assert not (tmp_path / "runs" / "d1" / "sitename-batches").exists()
    with sqlite3.connect(tmp_db) as conn:
        assert conn.execute(
            "SELECT name FROM sites WHERE domain='example.com'"
        ).fetchone() == ("Example News",)


def test_sitename_prompt_does_not_default_to_openrouter():
    from lib.prompts.sitename import SITENAME
    assert not SITENAME.default_engine.startswith("openrouter:")


def test_download_blocks_domains_pre_and_post_redirect(tmp_path, tmp_db, monkeypatch):
    monkeypatch.chdir(tmp_path)
    state = _setup(tmp_db)
    # Third headline: aggregator link that redirects to a blocked domain.
    state.headline_data.append(
        {"source": "S", "title": "T3", "url": "https://news.google.com/read/xyz"}
    )
    # Fourth headline: blocked before any fetch (initial URL).
    state.headline_data.append(
        {"source": "S", "title": "T4", "url": "https://www.fool.com/investing/hot-stock"}
    )
    state.save_checkpoint("gather")
    with sqlite3.connect(tmp_db) as conn:
        for h in state.headline_data[2:]:
            conn.execute(
                "INSERT INTO urls (initial_url, final_url, title, source) "
                "VALUES (?, ?, ?, ?)",
                (h["url"], h["url"], h["title"], h["source"]),
            )
        conn.commit()
    (tmp_path / "config.yaml").write_text("blocked_domains:\n  - fool.com\n")

    def fake_http(url):
        if url.endswith("/a"):
            return _body("A"), "<html>RAW-A</html>", "https://example.com/a", None
        if url.endswith("/b"):
            return _body("B"), "<html>RAW-B</html>", "https://example.com/b", None
        # news.google.com redirect resolves to the blocked domain
        return _body("C"), "<html>RAW-C</html>", "https://www.fool.com/investing/hot-stock-2", None

    with patch("lib.steps.download._http_fetch", side_effect=fake_http) as mock_http:
        with patch("lib.steps.download.fetch_urls_html_batch") as pw:
            runner = CliRunner()
            result = runner.invoke(download_cli, ["--db", tmp_db, "--session", "d1"])
    assert result.exit_code == 0, result.output
    pw.assert_not_called()

    # fool.com initial URL never fetched
    fetched = {c.args[0] for c in mock_http.call_args_list}
    assert "https://www.fool.com/investing/hot-stock" not in fetched

    # Both blocked headlines removed from state; the two good ones survive.
    state = NewsletterAgentState(session_id="d1", db_path=tmp_db).load_latest_from_db()
    urls = {h["url"] for h in state.headline_data}
    assert urls == {"https://example.com/a", "https://example.com/b"}

    # No text file written for the post-redirect block.
    txt_dir = tmp_path / "download" / "txt"
    assert not any("fool.com" in p.name for p in txt_dir.iterdir())

    # urls.final_url updated for the post-redirect block (audit trail).
    with sqlite3.connect(tmp_db) as conn:
        rows = dict(conn.execute("SELECT initial_url, final_url FROM urls").fetchall())
    assert rows["https://news.google.com/read/xyz"] == (
        "https://www.fool.com/investing/hot-stock-2"
    )

    # Report records both, tagged by where they were caught.
    report = json.loads((tmp_path / "runs" / "d1" / "download.json").read_text())
    wheres = {b["where"] for b in report["blocked"]}
    assert wheres == {"pre-fetch", "post-redirect"}


def test_identical_text_groups_flags_same_domain_duplicates(tmp_path):
    from lib.steps.download import _identical_text_groups

    def write(name, text):
        p = tmp_path / name
        p.write_text(text)
        return str(p)

    sidebar = "TOP STORIES\nAI\n-\nsame sidebar for every page"
    successes = [
        ("u1", "https://www.theregister.com/a", write("r1.txt", sidebar)),
        ("u2", "https://www.theregister.com/b", write("r2.txt", sidebar)),
        ("u3", "https://www.theregister.com/c", write("r3.txt", sidebar)),
        ("u4", "https://www.theregister.com/d", write("r4.txt", "a real distinct body")),
        # Same text on another domain is a different group (syndication is dedupe's job).
        ("u5", "https://other.com/x", write("o1.txt", sidebar)),
        # One article reached via two initial URLs shares a text_path: not a duplicate.
        ("u6", "https://example.com/p", write("e1.txt", "body")),
        ("u7", "https://example.com/p", str(tmp_path / "e1.txt")),
    ]
    groups = _identical_text_groups(successes)
    assert len(groups) == 1
    g = groups[0]
    assert g["domain"] == "www.theregister.com"
    assert sorted(g["urls"]) == [
        "https://www.theregister.com/a",
        "https://www.theregister.com/b",
        "https://www.theregister.com/c",
    ]
    assert g["preview"].startswith("TOP STORIES")


def test_identical_text_groups_needs_three_urls(tmp_path):
    from lib.steps.download import _identical_text_groups

    for n in ("a", "b"):
        (tmp_path / f"{n}.txt").write_text("same")
    successes = [
        ("u1", "https://s.com/a", str(tmp_path / "a.txt")),
        ("u2", "https://s.com/b", str(tmp_path / "b.txt")),
    ]
    assert _identical_text_groups(successes) == []
