# Alcovia Assistant Tools

## Run and test

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Run checks with `pytest -q`, `ruff check app tests`, and `mypy app`. The service exposes `GET /tools`, `POST /tools/<tool_name>`, and `POST /reset`.

## Design and data notes

The service reads the supplied JSON files in `data/` without modifying them. The eight tools share one relationship-based authorization check: teens see themselves, parents see linked students, and coaches see assigned students. Student-facing session output contains only family-safe summaries. `actions_log.jsonl` is the only runtime state file; reschedules are replayed from it on startup, and reset atomically clears it and restores original session times.

All time-dependent rules use `meta.json` (`2026-12-21T10:00:00+05:30`), not the system clock. The data includes duplicate session `S057`, non-ISO progress dates and a lowercase student ID; duplicates are collapsed, day-first progress dates are parsed, and ID matching is case-insensitive. Roadmap status remains authoritative over conflicting progress text. For duplicate FAQs, the newest entry wins; internal FAQs are coach-only. Rescheduling uses the latest FAQ policy (12 hours' notice, three per student per month), prevents overlapping sessions, and respects the winter break. Action tools only append local records; they do not notify anyone.

Errors use `{ "ok": false, "error": { "code", "message" } }` with HTTP 400 (`invalid_request`), 403 (`forbidden`), 404 (`not_found`), or 409 (`needs_clarification`). Successful tool calls and reset use `{ "ok": true, "data": ... }`; `GET /tools` returns the tool-definition list directly. The caller identity is trusted as the authenticated app identity supplied by the caller; this local assignment service does not implement login or cryptographic authentication.
