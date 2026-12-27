"""Tests for the redesigned lib/steps/select.py.

Three prepare phases + apply + classic mode:
  Phase A: --prepare-repechage  (LLM mines HDBSCAN noise for new themes)
  Phase B: --prepare-consolidate (LLM unifies HDBSCAN + repechage names)
  Phase C: --prepare-reassign   (LLM assigns every headline to a final name)
  Apply:   --apply-results       (load reassign results → global MMR → sections)
  Classic: in-process pipeline through call_prompt
"""
import json
from collections import defaultdict
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from click.testing import CliRunner

import lib.prompts  # noqa: F401 — register prompts
from lib.db import init_db
from lib.state import NewsletterAgentState


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _emb(x: float, y: float) -> list:
    return [x, y]


def _seed_state(
    tmp_db: str, session_id: str = "s1",
    headlines: list | None = None,
) -> NewsletterAgentState:
    init_db(tmp_db)
    state = NewsletterAgentState(session_id=session_id, db_path=tmp_db)
    for s in ["start", "gather", "filter", "download", "dedupe",
              "summarize", "rate", "cluster"]:
        state.complete_step(s)

    if headlines is None:
        headlines = []
        # Cluster 0: 4 AI headlines
        for i in range(4):
            headlines.append({
                "id": i,
                "title": f"AI headline {i}",
                "url": f"https://ai.com/{i}",
                "summary": f"AI summary {i}",
                "short_summary": f"AI s{i}",
                "cluster_id": 0,
                "cluster_name": "Artificial Intelligence",
                "embedding": _emb(1.0 + i * 0.01, 0.0),
                "rating": float(4 - i),
            })
        # Cluster 1: 4 robotics
        for i in range(4):
            headlines.append({
                "id": 4 + i,
                "title": f"Robotics headline {i}",
                "url": f"https://robotics.com/{i}",
                "summary": f"Robotics summary {i}",
                "short_summary": f"Rob s{i}",
                "cluster_id": 1,
                "cluster_name": "Robotics",
                "embedding": _emb(0.0, 1.0 + i * 0.01),
                "rating": float(4 - i),
            })
        # Two noise headlines (cluster_id=-1)
        headlines.append({
            "id": 8,
            "title": "Noise headline about AI chips",
            "url": "https://noise.com/0",
            "summary": "About AI chip developments",
            "short_summary": "AI chip story",
            "cluster_id": -1,
            "cluster_name": "",
            "embedding": _emb(1.0, 0.01),
            "rating": 3.0,
        })
        headlines.append({
            "id": 9,
            "title": "Completely unrelated noise",
            "url": "https://noise.com/1",
            "summary": "Off-topic content",
            "short_summary": "off topic",
            "cluster_id": -1,
            "cluster_name": "",
            "embedding": _emb(0.5, 0.5),
            "rating": 1.0,
        })
    state.headline_data = headlines
    by_name: dict = defaultdict(list)
    for h in headlines:
        cid = h.get("cluster_id", -1)
        if cid >= 0:
            by_name[h.get("cluster_name", "")].append(h.get("url", ""))
    state.clusters = dict(by_name)
    state.save_checkpoint("cluster")
    return state


# ---------------------------------------------------------------------------
# Phase A: --prepare-repechage
# ---------------------------------------------------------------------------

def test_prepare_repechage_writes_batches_for_noise_only(tmp_db, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    _seed_state(tmp_db, session_id="s_rep")

    from lib.steps.select import cli as select_cli
    runner = CliRunner()
    result = runner.invoke(select_cli, [
        "--db", tmp_db, "--session", "s_rep",
        "--prepare-repechage", "--repechage-batch-size", "10",
    ])
    assert result.exit_code == 0, result.output

    batches_dir = Path("runs/s_rep/select-repechage-batches")
    files = sorted(batches_dir.glob("batch-*.json"))
    assert len(files) == 1
    payload = json.loads(files[0].read_text())
    assert len(payload["headlines"]) == 2  # only the two noise headlines
    # ids should be the state.headline_data indices of the noise points
    assert set(payload["ids"]) == {"8", "9"}
    assert "system_prompt" in payload
    assert "user_prompt" in payload
    assert "output_schema" in payload


def test_prepare_repechage_no_noise_writes_nothing(tmp_db, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    headlines = [
        {"title": "h", "url": "u", "summary": "s", "short_summary": "ss",
         "cluster_id": 0, "cluster_name": "X", "embedding": [1.0, 0.0],
         "rating": 1.0},
    ]
    _seed_state(tmp_db, session_id="s_rep0", headlines=headlines)
    from lib.steps.select import cli as select_cli
    runner = CliRunner()
    result = runner.invoke(select_cli, [
        "--db", tmp_db, "--session", "s_rep0", "--prepare-repechage",
    ])
    assert result.exit_code == 0, result.output
    batches_dir = Path("runs/s_rep0/select-repechage-batches")
    assert not list(batches_dir.glob("batch-*.json"))


# ---------------------------------------------------------------------------
# Phase B: --prepare-consolidate
# ---------------------------------------------------------------------------

def test_prepare_consolidate_combines_hdbscan_plus_repechage(tmp_db, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    _seed_state(tmp_db, session_id="s_con")

    # Pretend Phase A ran: write a single repechage result that proposes one new cluster.
    rep_dir = Path("runs/s_con/select-repechage-results")
    rep_dir.mkdir(parents=True)
    (rep_dir / "batch-000.json").write_text(json.dumps({
        "proposed_clusters": [
            {"name": "Noise-Mined Theme", "member_ids": ["8", "9"]}
        ],
        "unclustered_ids": [],
    }))

    from lib.steps.select import cli as select_cli
    runner = CliRunner()
    result = runner.invoke(select_cli, [
        "--db", tmp_db, "--session", "s_con", "--prepare-consolidate",
    ])
    assert result.exit_code == 0, result.output

    cbatch = Path("runs/s_con/select-consolidate-batches/batch-000.json")
    assert cbatch.exists()
    payload = json.loads(cbatch.read_text())
    cluster_names = [c["name"] for c in payload["clusters"]]
    cluster_ids = [c["cluster_id"] for c in payload["clusters"]]
    # 2 HDBSCAN + 1 repechage = 3 entries
    assert "Artificial Intelligence" in cluster_names
    assert "Robotics" in cluster_names
    assert "Noise-Mined Theme" in cluster_names
    assert any(cid.startswith("hdbscan-") for cid in cluster_ids)
    assert any(cid.startswith("repechage-") for cid in cluster_ids)


def test_prepare_consolidate_includes_section_seeds(tmp_db, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    Path("config.yaml").write_text("section_seeds:\n  - Nvidia\n  - China\n")
    _seed_state(tmp_db, session_id="s_seed")
    rep_dir = Path("runs/s_seed/select-repechage-results")
    rep_dir.mkdir(parents=True)
    (rep_dir / "batch-000.json").write_text(json.dumps(
        {"proposed_clusters": [], "unclustered_ids": ["8", "9"]}))
    from lib.steps.select import cli as select_cli
    result = CliRunner().invoke(select_cli, [
        "--db", tmp_db, "--session", "s_seed", "--prepare-consolidate"])
    assert result.exit_code == 0, result.output
    payload = json.loads(Path("runs/s_seed/select-consolidate-batches/batch-000.json").read_text())
    assert payload["section_seeds"] == ["Nvidia", "China"]
    assert "- Nvidia\n- China" in payload["user_prompt"]


def test_classic_consolidate_passes_section_seeds(tmp_db, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    Path("config.yaml").write_text("section_seeds:\n  - Nvidia\n")
    state = _seed_state(tmp_db, session_id="s_cseed")
    import lib.steps.select as sel
    seen = {}

    def fake_call(name, inputs, engine=None):
        if name == "consolidate_cluster_names":
            seen.update(inputs)
            raise RuntimeError("stop here")
        raise RuntimeError("skip")
    monkeypatch.setattr(sel, "call_prompt", fake_call)
    sel._classic_run(state, None, 50, 25)
    assert seen["section_seeds"] == ["Nvidia"]


# ---------------------------------------------------------------------------
# Phase C: --prepare-reassign
# ---------------------------------------------------------------------------

def test_prepare_reassign_writes_per_headline_batches(tmp_db, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    _seed_state(tmp_db, session_id="s_rea")

    # Seed repechage + consolidate results.
    Path("runs/s_rea/select-repechage-results").mkdir(parents=True)
    Path("runs/s_rea/select-repechage-results/batch-000.json").write_text(json.dumps({
        "proposed_clusters": [],
        "unclustered_ids": ["8", "9"],
    }))
    # Run prepare-consolidate so the consolidate input batch is on disk.
    from lib.steps.select import cli as select_cli
    runner = CliRunner()
    pc = runner.invoke(select_cli, [
        "--db", tmp_db, "--session", "s_rea", "--prepare-consolidate",
    ])
    assert pc.exit_code == 0, pc.output
    # Now write a consolidate result mapping both HDBSCAN clusters to one final name.
    cres_dir = Path("runs/s_rea/select-consolidate-results")
    cres_dir.mkdir(parents=True)
    (cres_dir / "batch-000.json").write_text(json.dumps({
        "final_names": ["AI & Robotics"],
        "mapping": [
            {"cluster_id": "hdbscan-0", "final_name": "AI & Robotics"},
            {"cluster_id": "hdbscan-1", "final_name": "AI & Robotics"},
        ],
    }))

    result = runner.invoke(select_cli, [
        "--db", tmp_db, "--session", "s_rea",
        "--prepare-reassign", "--reassign-batch-size", "4",
    ])
    assert result.exit_code == 0, result.output

    batches = sorted(Path("runs/s_rea/select-reassign-batches").glob("batch-*.json"))
    # 10 headlines / batch-size 4 = 3 batches (4+4+2)
    assert len(batches) == 3
    payload0 = json.loads(batches[0].read_text())
    assert len(payload0["headlines"]) == 4
    # Every batch carries the same cluster_choices list.
    cluster_names = [c["name"] for c in payload0["clusters"]]
    assert cluster_names == ["AI & Robotics"]


# ---------------------------------------------------------------------------
# Apply: --apply-results runs/<SID>
# ---------------------------------------------------------------------------

def test_apply_results_runs_global_mmr_and_builds_sections(tmp_db, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    _seed_state(tmp_db, session_id="s_app")

    # Write a reassign result that puts everything into one section.
    rdir = Path("runs/s_app/select-reassign-results")
    rdir.mkdir(parents=True)
    assignments = [{"id": str(i), "assignment": "AI & Robotics"} for i in range(10)]
    (rdir / "batch-000.json").write_text(json.dumps({"assignments": assignments}))

    # Stub embed_texts so any missing-embedding path is harmless.
    monkeypatch.setattr(
        "lib.steps.select.embed_texts",
        lambda texts: [[0.0] * 8 for _ in texts],
    )

    from lib.steps.select import cli as select_cli
    runner = CliRunner()
    result = runner.invoke(select_cli, [
        "--db", tmp_db, "--session", "s_app",
        "--apply-results", "runs/s_app",
        "--k", "5",  # global top-K
    ])
    assert result.exit_code == 0, result.output

    state = NewsletterAgentState(session_id="s_app", db_path=tmp_db).load_latest_from_db()
    assert len(state.newsletter_section_data) == 5
    # All sections share the assigned label.
    cats = {s["cat"] for s in state.newsletter_section_data}
    assert cats == {"AI & Robotics"}
    # state.clusters reflects survivors only.
    assert set(state.clusters.keys()) == {"AI & Robotics"}


def test_apply_routes_unmapped_to_other(tmp_db, monkeypatch, tmp_path):
    """Headlines whose ids aren't in the reassign results land in 'Other'."""
    monkeypatch.chdir(tmp_path)
    _seed_state(tmp_db, session_id="s_other")
    # Only assign half the headlines explicitly.
    rdir = Path("runs/s_other/select-reassign-results")
    rdir.mkdir(parents=True)
    (rdir / "batch-000.json").write_text(json.dumps({
        "assignments": [
            {"id": "0", "assignment": "Cluster A"},
            {"id": "1", "assignment": "Other"},
        ]
    }))
    monkeypatch.setattr(
        "lib.steps.select.embed_texts",
        lambda texts: [[0.0] * 8 for _ in texts],
    )

    from lib.steps.select import cli as select_cli
    runner = CliRunner()
    result = runner.invoke(select_cli, [
        "--db", tmp_db, "--session", "s_other",
        "--apply-results", "runs/s_other",
        "--k", "10",
    ])
    assert result.exit_code == 0, result.output

    state = NewsletterAgentState(session_id="s_other", db_path=tmp_db).load_latest_from_db()
    cats = {s["cat"] for s in state.newsletter_section_data}
    # Unassigned items default to "Other".
    assert "Other" in cats
    assert "Cluster A" in cats


def test_apply_sections_use_final_url_and_site_name(tmp_db, monkeypatch, tmp_path):
    """Section payloads link to the post-redirect final_url and carry site_name.

    Regression: an aggregator redirect permalink (news.google.com/rss/articles/...)
    reached the published newsletter because select copied the gather-time url
    even though download had resolved final_url + site_name.
    """
    monkeypatch.chdir(tmp_path)
    headlines = [
        {
            "id": 0,
            "title": "Redirected story",
            "url": "https://news.google.com/rss/articles/CBMiabc",
            "final_url": "https://www.bloomberg.com/news/articles/real-story",
            "site_name": "Bloomberg",
            "summary": "s0",
            "short_summary": "ss0",
            "cluster_id": 0,
            "cluster_name": "Artificial Intelligence",
            "embedding": _emb(1.0, 0.0),
            "rating": 4.0,
        },
        {
            "id": 1,
            "title": "Direct story",
            "url": "https://ai.com/1",
            "summary": "s1",
            "short_summary": "ss1",
            "cluster_id": 0,
            "cluster_name": "Artificial Intelligence",
            "embedding": _emb(1.01, 0.0),
            "rating": 3.0,
        },
    ]
    _seed_state(tmp_db, session_id="s_final", headlines=headlines)
    rdir = Path("runs/s_final/select-reassign-results")
    rdir.mkdir(parents=True)
    (rdir / "batch-000.json").write_text(json.dumps({
        "assignments": [
            {"id": "0", "assignment": "AI"},
            {"id": "1", "assignment": "AI"},
        ]
    }))
    monkeypatch.setattr(
        "lib.steps.select.embed_texts",
        lambda texts: [[0.0] * 8 for _ in texts],
    )

    from lib.steps.select import cli as select_cli
    runner = CliRunner()
    result = runner.invoke(select_cli, [
        "--db", tmp_db, "--session", "s_final",
        "--apply-results", "runs/s_final",
        "--k", "2",
    ])
    assert result.exit_code == 0, result.output

    state = NewsletterAgentState(session_id="s_final", db_path=tmp_db).load_latest_from_db()
    by_id = {s["id"]: s for s in state.newsletter_section_data}
    # Resolved redirect: link is the final article URL, pretty name rides along.
    assert by_id[0]["link"] == "https://www.bloomberg.com/news/articles/real-story"
    assert by_id[0]["site_name"] == "Bloomberg"
    # No final_url (e.g. failed download): fall back to the gather-time url.
    assert by_id[1]["link"] == "https://ai.com/1"
    assert by_id[1].get("site_name") is None


# ---------------------------------------------------------------------------
# Classic mode (in-process)
# ---------------------------------------------------------------------------

def test_classic_runs_three_phases_and_finalizes(tmp_db, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    _seed_state(tmp_db, session_id="s_classic")

    def fake_call_prompt(name, inputs, *, engine=None):
        out = MagicMock()
        if name == "extract_noise_clusters":
            # Pretend we found one new cluster covering both noise headlines.
            out.proposed_clusters = [
                MagicMock(name="AI Chips", member_ids=["8", "9"])
            ]
            # MagicMock(name=...) sets the mock's repr name, not an attribute.
            # Use a tiny adapter:
            out.proposed_clusters = [
                type("PC", (), {"name": "AI Chips", "member_ids": ["8", "9"]})()
            ]
            out.unclustered_ids = []
            return out
        if name == "consolidate_cluster_names":
            out.final_names = ["AI & Robotics"]
            out.mapping = [
                type("CM", (), {"cluster_id": "hdbscan-0", "final_name": "AI & Robotics"})(),
                type("CM", (), {"cluster_id": "hdbscan-1", "final_name": "AI & Robotics"})(),
                type("CM", (), {"cluster_id": "repechage-0", "final_name": "AI & Robotics"})(),
            ]
            return out
        if name == "reassign_to_clusters":
            ids = [h["id"] for h in inputs["headlines"]]
            out.assignments = [
                type("HA", (), {"id": i, "assignment": "AI & Robotics"})() for i in ids
            ]
            return out
        raise AssertionError(f"unexpected prompt {name!r}")

    monkeypatch.setattr(
        "lib.steps.select.embed_texts",
        lambda texts: [[0.0] * 8 for _ in texts],
    )

    from lib.steps.select import cli as select_cli
    runner = CliRunner()
    with patch("lib.steps.select.call_prompt", side_effect=fake_call_prompt):
        result = runner.invoke(select_cli, [
            "--db", tmp_db, "--session", "s_classic",
            "--engine", "subagent",
            "--k", "4",
            "--repechage-batch-size", "10",
            "--reassign-batch-size", "5",
        ])
    assert result.exit_code == 0, result.output

    state = NewsletterAgentState(session_id="s_classic", db_path=tmp_db).load_latest_from_db()
    assert len(state.newsletter_section_data) == 4
    assert {s["cat"] for s in state.newsletter_section_data} == {"AI & Robotics"}


# ---------------------------------------------------------------------------
# CLI guardrails
# ---------------------------------------------------------------------------

def test_mutually_exclusive_prepare_flags(tmp_db, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    _seed_state(tmp_db, session_id="s_excl")
    from lib.steps.select import cli as select_cli
    runner = CliRunner()
    result = runner.invoke(select_cli, [
        "--db", tmp_db, "--session", "s_excl",
        "--prepare-repechage", "--prepare-consolidate",
    ])
    assert result.exit_code != 0
    assert "mutually exclusive" in result.output


def test_prepare_consolidate_errors_without_repechage_results(tmp_db, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    _seed_state(tmp_db, session_id="s_missing")
    from lib.steps.select import cli as select_cli
    runner = CliRunner()
    result = runner.invoke(select_cli, [
        "--db", tmp_db, "--session", "s_missing", "--prepare-consolidate",
    ])
    assert result.exit_code != 0


# ---------------------------------------------------------------------------
# published_articles: recorded at the end of select (before draft)
# ---------------------------------------------------------------------------

def test_apply_results_records_rated_articles_unpublished(tmp_db, monkeypatch, tmp_path):
    import sqlite3
    monkeypatch.chdir(tmp_path)
    _seed_state(tmp_db, session_id="s_pub")
    rdir = Path("runs/s_pub/select-reassign-results")
    rdir.mkdir(parents=True)
    assignments = [{"id": str(i), "assignment": "AI & Robotics"} for i in range(10)]
    (rdir / "batch-000.json").write_text(json.dumps({"assignments": assignments}))
    monkeypatch.setattr("lib.steps.select.embed_texts",
                        lambda texts: [[0.0] * 8 for _ in texts])

    from lib.steps.select import cli as select_cli
    result = CliRunner().invoke(select_cli, [
        "--db", tmp_db, "--session", "s_pub", "--apply-results", "runs/s_pub", "--k", "5",
    ])
    assert result.exit_code == 0, result.output
    assert "Recorded 10 rated article(s) (5 selected)" in result.output

    with sqlite3.connect(tmp_db) as conn:
        rows = conn.execute(
            "SELECT selected, COUNT(*), SUM(embedding IS NOT NULL), "
            "SUM(published_at IS NOT NULL), SUM(summary IS NOT NULL) "
            "FROM published_articles WHERE session_id='s_pub' GROUP BY selected "
            "ORDER BY selected").fetchall()
    assert rows == [(0, 5, 0, 0, 5), (1, 5, 5, 0, 5)]


def test_select_recording_failure_does_not_fail_select(tmp_db, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    _seed_state(tmp_db, session_id="s_boom")
    rdir = Path("runs/s_boom/select-reassign-results")
    rdir.mkdir(parents=True)
    (rdir / "batch-000.json").write_text(json.dumps(
        {"assignments": [{"id": str(i), "assignment": "AI"} for i in range(10)]}))
    monkeypatch.setattr("lib.steps.select.embed_texts",
                        lambda texts: [[0.0] * 8 for _ in texts])

    def boom(texts):
        raise RuntimeError("no OpenAI key")

    monkeypatch.setattr("lib.published.embed_texts", boom)
    from lib.steps.select import cli as select_cli
    result = CliRunner().invoke(select_cli, [
        "--db", tmp_db, "--session", "s_boom", "--apply-results", "runs/s_boom", "--k", "5",
    ])
    assert result.exit_code == 0, result.output
    assert "could not record" in result.output
    state = NewsletterAgentState(session_id="s_boom", db_path=tmp_db).load_latest_from_db()
    assert len(state.newsletter_section_data) == 5


# ---------------------------------------------------------------------------
# Pinned headlines, mmr-cut.json, --no-record
# ---------------------------------------------------------------------------

def _pin_headlines(pinned: bool) -> list:
    embs = [[1.0, 0.0], [0.0, 1.0], [-1.0, 0.0], [0.0, -1.0], [1.0, 0.0]]
    ratings = [5.0, 4.0, 3.0, 2.0, 0.1]
    hs = []
    for i in range(5):
        h = {
            "id": i, "title": f"T{i}", "url": f"https://x.com/{i}",
            "summary": f"sum {i}", "short_summary": f"s{i}",
            "embedding": embs[i], "rating": ratings[i], "pa_id": 100 + i,
        }
        if pinned and i == 4:
            h["pinned"] = True
        hs.append(h)
    return hs


def test_pinned_never_cut(tmp_db, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    state = _seed_state(tmp_db, session_id="s_pin", headlines=_pin_headlines(True))
    from lib.steps.select import _apply_reassignments_and_mmr
    n, _ = _apply_reassignments_and_mmr(state, {}, 2, 0.7)
    ids = [s["id"] for s in state.newsletter_section_data]
    assert 4 in ids
    assert len(ids) == 2 == n
    by_id = {s["id"]: s for s in state.newsletter_section_data}
    assert by_id[4]["pa_id"] == 104 and by_id[4]["short_summary"] == "s4"


def test_pinned_exceeding_k_keeps_all(tmp_db, monkeypatch, tmp_path, capsys):
    monkeypatch.chdir(tmp_path)
    hs = _pin_headlines(True)
    for h in hs[:3]:
        h["pinned"] = True
    state = _seed_state(tmp_db, session_id="s_pin3", headlines=hs)
    from lib.steps.select import _apply_reassignments_and_mmr
    n, _ = _apply_reassignments_and_mmr(state, {}, 2, 0.7)
    assert n == 4
    assert "4 pinned stories ≥ k=2; keeping all pinned" in capsys.readouterr().err


def test_apply_mmr_without_pins_unchanged(tmp_db, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    hs = _pin_headlines(False)
    state = _seed_state(tmp_db, session_id="s_nopin", headlines=hs)
    from lib.mmr import mmr_select
    expected = mmr_select([h["embedding"] for h in hs],
                          [h["rating"] for h in hs], k=2, lambda_=0.7)
    from lib.steps.select import _apply_reassignments_and_mmr
    _apply_reassignments_and_mmr(state, {}, 2, 0.7)
    assert [s["id"] for s in state.newsletter_section_data] == expected


def test_mmr_cut_json_lists_unselected(tmp_db, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    state = _seed_state(tmp_db, session_id="s_cut", headlines=_pin_headlines(True))
    from lib.steps.select import _apply_reassignments_and_mmr
    _apply_reassignments_and_mmr(state, {"0": "Alpha"}, 2, 0.7)
    sel = {s["id"] for s in state.newsletter_section_data}
    cut = json.loads((Path("runs") / "s_cut" / "mmr-cut.json").read_text())
    assert {c["idx"] for c in cut} == set(range(5)) - sel
    assert len(cut) == 3
    row = cut[0]
    assert set(row) == {"idx", "pa_id", "title", "cat", "rating"}
    assert row["pa_id"] == 100 + row["idx"]
    assert row["title"] == f"T{row['idx']}"


def test_no_record_skips_published_articles(tmp_db, monkeypatch, tmp_path):
    import sqlite3
    monkeypatch.chdir(tmp_path)
    _seed_state(tmp_db, session_id="s_norec")
    rdir = Path("runs/s_norec/select-reassign-results")
    rdir.mkdir(parents=True)
    (rdir / "batch-000.json").write_text(json.dumps(
        {"assignments": [{"id": str(i), "assignment": "AI"} for i in range(10)]}))
    monkeypatch.setattr("lib.steps.select.embed_texts",
                        lambda texts: [[0.0] * 8 for _ in texts])
    from lib.steps.select import cli as select_cli
    result = CliRunner().invoke(select_cli, [
        "--db", tmp_db, "--session", "s_norec", "--apply-results", "runs/s_norec",
        "--k", "5", "--no-record",
    ])
    assert result.exit_code == 0, result.output
    assert "Skipped published_articles (--no-record)." in result.output
    with sqlite3.connect(tmp_db) as conn:
        assert conn.execute("SELECT COUNT(*) FROM published_articles").fetchone()[0] == 0


def test_prepare_consolidate_without_noise_skips_repechage(tmp_db, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    headlines = [
        {"title": f"h{i}", "url": f"u{i}", "summary": "s", "short_summary": "ss",
         "cluster_id": i % 2, "cluster_name": ["X", "Y"][i % 2],
         "embedding": [1.0, float(i)], "rating": 1.0}
        for i in range(4)
    ]
    _seed_state(tmp_db, session_id="s_nonoise", headlines=headlines)
    from lib.steps.select import cli as select_cli
    runner = CliRunner()
    result = runner.invoke(select_cli, [
        "--db", tmp_db, "--session", "s_nonoise", "--prepare-repechage",
    ])
    assert result.exit_code == 0, result.output
    assert "No noise headlines; skipping repechage." in result.output
    result = runner.invoke(select_cli, [
        "--db", tmp_db, "--session", "s_nonoise", "--prepare-consolidate",
    ])
    assert result.exit_code == 0, result.output
    assert "No noise headlines; skipping repechage." in result.output
    payload = json.loads(
        Path("runs/s_nonoise/select-consolidate-batches/batch-000.json").read_text())
    assert sorted(c["name"] for c in payload["clusters"]) == ["X", "Y"]


def test_edition_session_never_records(tmp_db, monkeypatch, tmp_path):
    import sqlite3
    monkeypatch.chdir(tmp_path)
    sid = "edition-2026-11-29-09-00-00"
    _seed_state(tmp_db, session_id=sid)
    rdir = Path(f"runs/{sid}/select-reassign-results")
    rdir.mkdir(parents=True)
    (rdir / "batch-000.json").write_text(json.dumps(
        {"assignments": [{"id": str(i), "assignment": "AI"} for i in range(10)]}))
    monkeypatch.setattr("lib.steps.select.embed_texts",
                        lambda texts: [[0.0] * 8 for _ in texts])
    from lib.steps.select import cli as select_cli
    result = CliRunner().invoke(select_cli, [
        "--db", tmp_db, "--session", sid, "--apply-results", f"runs/{sid}", "--k", "5",
    ])
    assert result.exit_code == 0, result.output
    assert "Skipped published_articles (--no-record)." in result.output
    with sqlite3.connect(tmp_db) as conn:
        assert conn.execute("SELECT COUNT(*) FROM published_articles").fetchone()[0] == 0


# ---------------------------------------------------------------------------
# Edition cut review: mmr-kept.json + apply_keep_list
# ---------------------------------------------------------------------------

def _review_state(tmp_db, sid="s_rev"):
    hl = []
    for i in range(6):
        hl.append({
            "id": i, "title": f"T{i}", "url": f"https://x.com/{i}",
            "summary": f"S{i}", "short_summary": f"s{i}", "site_name": "X",
            "rating": float(6 - i), "cluster_id": 0 if i < 3 else 1,
            "cluster_name": "A" if i < 3 else "B", "pa_id": 100 + i,
            "embedding": _emb(1.0 + i, float(i % 2)),
        })
    hl[5]["pinned"] = True
    return _seed_state(tmp_db, session_id=sid, headlines=hl)


def _assign(state):
    return {str(i): h["cluster_name"] for i, h in enumerate(state.headline_data)}


def test_mmr_writes_kept_order_and_clears_review_files(tmp_db, monkeypatch, tmp_path):
    from lib.steps.select import _apply_reassignments_and_mmr
    monkeypatch.chdir(tmp_path)
    state = _review_state(tmp_db)
    rd = Path("runs") / state.session_id
    rd.mkdir(parents=True)
    (rd / "cut-review.json").write_text("{}")
    (rd / "final-cut.json").write_text("[]")
    _apply_reassignments_and_mmr(state, _assign(state), top_k=3, mmr_lambda=0.5)
    kept = json.loads((rd / "mmr-kept.json").read_text())
    assert kept == [r["id"] for r in state.newsletter_section_data]
    assert 5 in kept
    assert not (rd / "cut-review.json").exists()
    assert not (rd / "final-cut.json").exists()
    assert all("by" not in r for r in json.loads((rd / "mmr-cut.json").read_text()))


def test_apply_keep_list_restore_and_drop(tmp_db, tmp_path):
    from lib.steps.select import apply_keep_list
    state = _review_state(tmp_db)
    summary = apply_keep_list(state, [0, 3, 5], [0, 1, 5], tmp_path)
    assert {k: summary[k] for k in ("selected", "mmr", "restored", "dropped")} == \
        {"selected": 3, "mmr": 3, "restored": 1, "dropped": 1}
    assert [r["id"] for r in state.newsletter_section_data] == [0, 5, 3]
    assert summary["sections"] == {"A": 1, "B": 2}
    cut = {r["idx"]: r for r in json.loads((tmp_path / "final-cut.json").read_text())}
    assert set(cut) == {1, 2, 4}
    assert cut[1]["by"] == "editor"
    assert cut[2]["by"] == "mmr"
    assert cut[1]["pa_id"] == 101


def test_apply_keep_list_rows_match_mmr_rows(tmp_db, monkeypatch, tmp_path):
    from lib.steps.select import _apply_reassignments_and_mmr, apply_keep_list
    monkeypatch.chdir(tmp_path)
    state = _review_state(tmp_db)
    _apply_reassignments_and_mmr(state, _assign(state), top_k=3, mmr_lambda=0.5)
    mmr_rows = {r["id"]: r for r in state.newsletter_section_data}
    mmr_clusters = dict(state.clusters)
    apply_keep_list(state, list(mmr_rows), list(mmr_rows), tmp_path)
    assert {r["id"]: r for r in state.newsletter_section_data} == mmr_rows
    assert state.clusters == mmr_clusters


def test_apply_keep_list_forces_pinned(tmp_db, tmp_path):
    from lib.steps.select import apply_keep_list
    state = _review_state(tmp_db)
    apply_keep_list(state, [0], [0, 5], tmp_path)
    assert 5 in [r["id"] for r in state.newsletter_section_data]


def test_apply_keep_list_drops_empty_section(tmp_db, tmp_path):
    from lib.steps.select import apply_keep_list
    state = _review_state(tmp_db)
    state.headline_data[5]["pinned"] = False
    apply_keep_list(state, [0, 1, 2], [0, 1, 3], tmp_path)
    assert set(state.clusters) == {"A"}
    assert {r["cat"] for r in state.newsletter_section_data} == {"A"}


def test_default_k_comes_from_curation_config_for_editions(monkeypatch):
    import lib.steps.select as sel
    from lib.appconfig import AppConfig, Curation
    monkeypatch.setattr(sel, "load_app_config",
                        lambda: AppConfig(curation=Curation(preselect=42)))
    assert sel._default_k("edition-2026-12-26-08-00-00") == 42
    assert sel._default_k("2026-12-26-07-00-11") == 60
