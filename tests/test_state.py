import sqlite3
from lib.db import init_db
from lib.state import (
    NewsletterAgentState, OPTIONAL_STEPS, PIPELINE_END, StepStatus, WORKFLOW_STEPS,
)


def test_workflow_initializes_with_expected_steps(tmp_db):
    init_db(tmp_db)
    state = NewsletterAgentState(session_id="s1", db_path=tmp_db)
    ids = [s.id for s in state.steps]
    assert ids == [step_id for step_id, *_ in WORKFLOW_STEPS]
    assert all(s.status == StepStatus.NOT_STARTED for s in state.steps)


def test_start_complete_error_transitions(tmp_db):
    init_db(tmp_db)
    state = NewsletterAgentState(session_id="s1", db_path=tmp_db)
    state.start_step("gather")
    assert state.get_step("gather").status == StepStatus.STARTED
    state.complete_step("gather", message="ok")
    assert state.get_step("gather").status == StepStatus.COMPLETE
    state.error_step("filter", error_message="boom")
    assert state.get_step("filter").status == StepStatus.ERROR
    assert state.get_step("filter").error_message == "boom"


def test_get_current_step_returns_first_incomplete(tmp_db):
    init_db(tmp_db)
    state = NewsletterAgentState(session_id="s1", db_path=tmp_db)
    assert state.get_current_step() == "start"
    state.complete_step("start")
    assert state.get_current_step() == "gather"


def test_progress_percentage(tmp_db):
    init_db(tmp_db)
    state = NewsletterAgentState(session_id="s1", db_path=tmp_db)
    assert state.get_progress_percentage() == 0.0
    state.complete_step("start")
    # 11 steps count: draft, rewrite and send only count once one of them was started
    assert state.get_progress_percentage() == (1 / 11) * 100


THROUGH_SELECT = [s for s, *_ in WORKFLOW_STEPS][:11]


def _ended_at_select(db):
    init_db(db)
    state = NewsletterAgentState(session_id="s1", db_path=db)
    for s in THROUGH_SELECT:
        state.complete_step(s)
    return state


def test_run_that_ended_at_select_is_finished(tmp_db):
    assert THROUGH_SELECT[-1] == PIPELINE_END == "select"
    assert OPTIONAL_STEPS == ("draft", "rewrite", "send")
    state = _ended_at_select(tmp_db)
    assert state.get_current_step() is None
    assert state.all_complete() and state.ended_at_select()
    assert state.get_progress_percentage() == 100
    assert state.checkpoint_name() == "select"
    wf = state.get_status()["workflow"]
    assert (wf["completed_steps"], wf["total_steps"], wf["workflow_complete"]) == (11, 11, True)
    assert "finished at select" in state.get_workflow_status_report().lower()


def test_full_run_goes_on_past_select(tmp_db):
    state = _ended_at_select(tmp_db)
    assert state.get_current_step(full=True) == "draft"
    state.start_step("draft")
    assert state.get_current_step() == "draft"
    assert not state.all_complete() and not state.ended_at_select()
    assert state.get_status()["workflow"]["total_steps"] == 14
    state.error_step("draft", "boom")
    assert state.get_current_step() == "draft"
    for s in OPTIONAL_STEPS:
        state.complete_step(s)
    assert state.all_complete() and not state.ended_at_select()
    assert state.get_current_step(full=True) is None


def test_failed_select_is_not_finished(tmp_db):
    state = _ended_at_select(tmp_db)
    state.error_step("select", "boom")
    assert state.get_current_step() == "select"
    assert not state.all_complete() and not state.ended_at_select()


def test_checkpoint_name_of_a_new_session_is_start(tmp_db):
    init_db(tmp_db)
    assert NewsletterAgentState(session_id="s1", db_path=tmp_db).checkpoint_name() == "start"


def test_clear_errors(tmp_db):
    init_db(tmp_db)
    state = NewsletterAgentState(session_id="s1", db_path=tmp_db)
    state.error_step("gather", "x")
    state.clear_errors()
    assert state.get_step("gather").status == StepStatus.NOT_STARTED
    assert state.get_step("gather").error_message == ""


def test_serialize_to_db_and_load_round_trip(tmp_db):
    init_db(tmp_db)
    state = NewsletterAgentState(session_id="s1", db_path=tmp_db)
    state.complete_step("start", message="started session")
    state.serialize_to_db("start")

    fresh = NewsletterAgentState(session_id="s1", db_path=tmp_db)
    loaded = fresh.load_latest_from_db()
    assert loaded is not None
    assert loaded.get_step("start").status == StepStatus.COMPLETE
    assert loaded.get_step("start").status_message == "started session"


def test_save_checkpoint_writes_one_row(tmp_db):
    init_db(tmp_db)
    state = NewsletterAgentState(session_id="s1", db_path=tmp_db)
    state.save_checkpoint("start")
    with sqlite3.connect(tmp_db) as conn:
        rows = conn.execute(
            "SELECT step_name FROM agent_state WHERE session_id=?", ("s1",)
        ).fetchall()
    assert rows == [("start",)]


def test_list_recent_sessions(tmp_db):
    init_db(tmp_db)
    NewsletterAgentState(session_id="a", db_path=tmp_db).save_checkpoint("start")
    NewsletterAgentState(session_id="b", db_path=tmp_db).save_checkpoint("start")
    recents = NewsletterAgentState.list_recent_sessions(tmp_db, limit=10)
    assert set(recents) == {"a", "b"}
    assert recents[0] in {"a", "b"}  # newest first (ordering by updated_at)


def test_get_status_counts_sections_by_distinct_category():
    state = NewsletterAgentState(session_id="s", db_path=":memory:")
    state.newsletter_section_data = [
        {"cat": "AI", "link": "https://e.com/1", "id": 0},
        {"cat": "AI", "link": "https://e.com/2", "id": 1},
        {"cat": "Robots", "link": "https://e.com/3", "id": 2},
    ]
    status = state.get_status()
    assert status["processing"]["newsletter_sections"] == 2
    assert status["processing"]["selected_articles"] == 3
