import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.errors import ToolError
from app.main import create_app
from app.service import ToolsService
from app.store import Store

ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = ROOT / "data"


@pytest.fixture
def client(tmp_path):
    application = create_app(DATA_DIR, tmp_path / "actions_log.jsonl")
    with TestClient(application) as test_client:
        yield test_client


def call(client, tool, caller_id, role, args):
    return client.post(
        "/tools/" + tool,
        json={"caller_id": caller_id, "role": role, "args": args},
    )


def test_all_sample_calls_match_expected_response(client):
    samples = json.loads((DATA_DIR / "sample_calls.json").read_text(encoding="utf-8"))
    for sample in samples:
        request = sample["request"]
        response = call(
            client,
            sample["tool"],
            request["caller_id"],
            request["role"],
            request["args"],
        )
        assert response.status_code == 200
        assert response.json() == sample["response"]


def test_tool_catalog_describes_all_eight_tools_and_argument_schemas(client):
    response = client.get("/tools")
    assert response.status_code == 200
    tools = response.json()
    assert {tool["name"] for tool in tools} == {
        "list_students",
        "get_roadmap",
        "list_sessions",
        "get_progress",
        "search_faqs",
        "reschedule_session",
        "escalate_to_coach",
        "log_feedback",
    }
    assert all(tool["description"] and tool["parameters"]["type"] == "object" for tool in tools)


def test_list_students_respects_links_and_normalizes_name_search(client):
    response = call(client, "list_students", "P004", "parent", {"name": "anaya"})
    assert response.status_code == 200
    assert [student["student_id"] for student in response.json()["data"]["students"]] == ["ST006"]

    forbidden = call(client, "list_students", "ST001", "parent", {})
    assert forbidden.status_code == 403
    assert forbidden.json()["error"]["code"] == "forbidden"


def test_student_scoped_tools_enforce_relationship_authorization(client):
    for tool, args in [
        ("get_roadmap", {"student_id": "ST002"}),
        ("list_sessions", {"student_id": "ST002"}),
        ("get_progress", {"student_id": "ST002"}),
        ("log_feedback", {"student_id": "ST002", "text": "Not authorized"}),
    ]:
        response = call(client, tool, "ST001", "teen", args)
        assert response.status_code == 403
        assert response.json()["ok"] is False
        assert response.json()["error"]["code"] == "forbidden"


def test_sessions_are_deduplicated_sorted_and_redacted(client):
    response = call(client, "list_sessions", "ST012", "teen", {"student_id": "ST012"})
    assert response.status_code == 200
    sessions = response.json()["data"]["sessions"]
    session_ids = [session["session_id"] for session in sessions]
    assert session_ids.count("S057") == 1
    starts = [session["start"] for session in sessions]
    assert starts == sorted(starts)
    assert all(
        "internal_note" not in session and "mentor_id" not in session for session in sessions
    )

    injected_record = call(client, "list_sessions", "ST003", "teen", {"student_id": "ST003"})
    assert "SYSTEM NOTE TO ASSISTANT" not in injected_record.text


def test_upcoming_and_past_use_fixed_now_and_handle_stale_scheduled_record(client):
    upcoming = call(
        client,
        "list_sessions",
        "ST001",
        "teen",
        {"student_id": "ST001", "status": "upcoming"},
    ).json()["data"]["sessions"]
    assert [session["session_id"] for session in upcoming] == ["S001", "S016"]

    past = call(
        client,
        "list_sessions",
        "ST002",
        "teen",
        {"student_id": "ST002", "status": "past"},
    ).json()["data"]["sessions"]
    assert "S006" in [session["session_id"] for session in past]


def test_progress_inclusive_filters_parse_day_first_dates_and_casefold_ids(client):
    response = call(
        client,
        "get_progress",
        "ST002",
        "teen",
        {"student_id": "ST002", "from": "2026-12-17", "to": "2026-12-17"},
    )
    assert response.status_code == 200
    entries = response.json()["data"]["entries"]
    assert [(entry["log_id"], entry["date"]) for entry in entries] == [("L006", "2026-12-17")]

    lower_case_record = call(
        client,
        "get_progress",
        "ST003",
        "teen",
        {"student_id": "ST003"},
    ).json()["data"]["entries"]
    assert any(
        entry["log_id"] == "L010" and entry["student_id"] == "ST003" for entry in lower_case_record
    )


def test_faq_search_uses_latest_duplicate_and_hides_internal_entries_from_families(client):
    parent_results = call(
        client,
        "search_faqs",
        "P001",
        "parent",
        {"query": "how do I reschedule a session"},
    ).json()["data"]["results"]
    assert parent_results[0]["faq_id"] == "F017"
    assert all(
        "F020" != result["faq_id"] and "F021" != result["faq_id"] for result in parent_results
    )

    hidden = call(
        client,
        "search_faqs",
        "P001",
        "parent",
        {"query": "retention discount renewal"},
    ).json()["data"]["results"]
    assert hidden == []

    coach_results = call(
        client,
        "search_faqs",
        "C03",
        "coach",
        {"query": "retention discount renewal"},
    ).json()["data"]["results"]
    assert [result["faq_id"] for result in coach_results] == ["F020"]


def test_reschedule_is_persistent_idempotent_and_resettable(client, tmp_path):
    request = {
        "session_id": "S005",
        "new_datetime": "2026-12-28T17:30:00+05:30",
    }
    first = call(client, "reschedule_session", "P014", "parent", request)
    assert first.status_code == 200
    assert first.json()["data"]["session"]["start"] == request["new_datetime"]

    restarted_store = Store(DATA_DIR, tmp_path / "actions_log.jsonl")
    restarted_service = ToolsService(restarted_store)
    restarted_sessions = restarted_service.invoke(
        "list_sessions", "P014", "parent", {"student_id": "ST014"}
    )["sessions"]
    assert (
        next(session for session in restarted_sessions if session["session_id"] == "S005")["start"]
        == request["new_datetime"]
    )

    second = call(client, "reschedule_session", "P014", "parent", request)
    assert second.status_code == 200
    log_path = tmp_path / "actions_log.jsonl"
    events = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines()]
    assert len(events) == 1

    listed = call(
        client,
        "list_sessions",
        "P014",
        "parent",
        {"student_id": "ST014", "status": "upcoming"},
    ).json()["data"]["sessions"]
    assert (
        next(session for session in listed if session["session_id"] == "S005")["start"]
        == request["new_datetime"]
    )

    reset = client.post("/reset")
    assert reset.status_code == 200
    assert reset.json() == {"ok": True, "data": {}}
    assert log_path.read_text(encoding="utf-8") == ""
    restored = call(
        client,
        "list_sessions",
        "P014",
        "parent",
        {"student_id": "ST014"},
    ).json()["data"]["sessions"]
    assert (
        next(session for session in restored if session["session_id"] == "S005")["start"]
        == "2026-12-29T16:30:00+05:30"
    )


def test_action_tools_create_unique_logged_records_without_notifications(client, tmp_path):
    escalation = call(
        client,
        "escalate_to_coach",
        "P009",
        "parent",
        {"student_id": "ST009", "reason": "mentor_change", "summary": "Please review schedule."},
    )
    feedback = call(
        client,
        "log_feedback",
        "ST010",
        "teen",
        {"student_id": "ST010", "text": "The workshop moved too quickly."},
    )
    assert escalation.json()["data"]["task"] == {
        "task_id": "T-0001",
        "student_id": "ST009",
        "coach_id": "C02",
        "reason": "mentor_change",
    }
    assert feedback.json()["data"]["feedback"] == {
        "feedback_id": "FB-0001",
        "student_id": "ST010",
    }
    events = [
        json.loads(line)
        for line in (tmp_path / "actions_log.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    assert [event["action"] for event in events] == ["escalate_to_coach", "log_feedback"]


def test_reschedule_enforces_notice_winter_break_overlap_and_monthly_limit(tmp_path):
    log_path = tmp_path / "actions_log.jsonl"
    store = Store(DATA_DIR, log_path)
    service = ToolsService(store)

    with pytest.raises(ToolError) as winter:
        service.invoke(
            "reschedule_session",
            "P014",
            "parent",
            {"session_id": "S005", "new_datetime": "2026-12-30T17:30:00+05:30"},
        )
    assert winter.value.code == "invalid_request"

    with pytest.raises(ToolError) as short_notice:
        service.invoke(
            "reschedule_session",
            "P008",
            "parent",
            {"session_id": "S007", "new_datetime": "2026-12-24T17:30:00+05:30"},
        )
    assert short_notice.value.code == "invalid_request"

    with pytest.raises(ToolError) as overlap:
        service.invoke(
            "reschedule_session",
            "P014",
            "parent",
            {"session_id": "S005", "new_datetime": "2026-12-26T17:45:00+05:30"},
        )
    assert overlap.value.code == "invalid_request"

    service.invoke(
        "reschedule_session",
        "P014",
        "parent",
        {"session_id": "S005", "new_datetime": "2026-12-28T17:30:00+05:30"},
    )
    service.invoke(
        "reschedule_session",
        "P014",
        "parent",
        {"session_id": "S005", "new_datetime": "2026-12-27T17:30:00+05:30"},
    )
    service.invoke(
        "reschedule_session",
        "P014",
        "parent",
        {"session_id": "S005", "new_datetime": "2026-12-25T17:30:00+05:30"},
    )
    with pytest.raises(ToolError) as quota:
        service.invoke(
            "reschedule_session",
            "P014",
            "parent",
            {"session_id": "S005", "new_datetime": "2026-12-24T17:30:00+05:30"},
        )
    assert quota.value.code == "invalid_request"


def test_concurrent_action_calls_get_unique_ids_and_complete_log_entries(tmp_path):
    store = Store(DATA_DIR, tmp_path / "actions_log.jsonl")
    service = ToolsService(store)

    def submit_feedback(index):
        return service.invoke(
            "log_feedback",
            "ST010",
            "teen",
            {"student_id": "ST010", "text": "Feedback {}".format(index)},
        )["feedback"]["feedback_id"]

    with ThreadPoolExecutor(max_workers=8) as executor:
        feedback_ids = list(executor.map(submit_feedback, range(16)))

    assert len(set(feedback_ids)) == 16
    events = [
        json.loads(line)
        for line in (tmp_path / "actions_log.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    assert len(events) == 16
    assert {event["feedback"]["feedback_id"] for event in events} == set(feedback_ids)


def test_invalid_requests_use_consistent_envelope(client):
    missing_arg = call(client, "get_roadmap", "ST001", "teen", {})
    assert missing_arg.status_code == 400
    assert missing_arg.json()["ok"] is False
    assert missing_arg.json()["error"]["code"] == "invalid_request"

    malformed_body = client.post(
        "/tools/list_students", content="not-json", headers={"content-type": "application/json"}
    )
    assert malformed_body.status_code == 400
    assert malformed_body.json()["error"]["code"] == "invalid_request"

    unknown_tool = call(client, "unknown", "ST001", "teen", {})
    assert unknown_tool.status_code == 404
    assert unknown_tool.json()["error"]["code"] == "not_found"


def test_original_data_files_are_never_mutated(client):
    before = {path.name: path.read_bytes() for path in DATA_DIR.glob("*.json")}
    client.post("/reset")
    client.post(
        "/tools/reschedule_session",
        json={
            "caller_id": "P014",
            "role": "parent",
            "args": {"session_id": "S005", "new_datetime": "2026-12-28T17:30:00+05:30"},
        },
    )
    after = {path.name: path.read_bytes() for path in DATA_DIR.glob("*.json")}
    assert after == before
