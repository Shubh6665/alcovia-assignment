# Alcovia Take-Home: The Tools Behind the Assistant

**Role:** SDE Intern (AI Agents & Internal Systems)

**Deadline:** Saturday, 19 December 2026, 12:00 PM (noon) IST. We expect roughly 6-8 focused hours. We care more about judgment than about volume.

## 1. Context

Alcovia runs an ambition-building program for teens (11-18). Every student has a personal roadmap, regular sessions with mentors, a guidance coach, and a parent who wants to know how things are going.

We are building an AI assistant inside the Alcovia app. It will answer questions from teens, parents and coaches ("when is my next session?", "what's left on the roadmap?", "can we move Thursday's session?") and take simple actions for them.

An assistant like this is only as safe and as accurate as the tools it is allowed to call. A model can be talked into things; code cannot. So before we plug in a model, we want the tool layer to be right.

Your job is to build that tool layer.

## 2. What you get

Everything is in the `data/` folder of this repo. All of it is synthetic; no real student appears in it.

| File | What it holds |
|---|---|
| `students.json` | Students, their grade, their parent(s) and their assigned coach |
| `parents.json` | Parents and which student(s) they are linked to |
| `coaches.json` | Coaches and the students assigned to them |
| `roadmaps.json` | Each student's goals and milestones, with status |
| `sessions.json` | Past and upcoming sessions, with notes |
| `progress_logs.json` | Dated progress entries per student |
| `faqs.json` | Program FAQs, each with a last-updated date |
| `meta.json` | The value of "now". Use this as the current date and time everywhere; do not use the system clock |
| `sample_calls.json` | One example call per tool, with the response we expect |

The data is like real operations data, so expect it to be messy. Read it before you design anything.

## 3. What to build

An HTTP service that exposes eight tools. No UI is needed, and a UI earns no marks.

### Calling a tool

`POST /tools/<tool_name>`

Request:

```json
{
  "caller_id": "P007",
  "role": "parent",
  "args": { "student_id": "ST012", "status": "upcoming" }
}
```

Response:

```json
{ "ok": true, "data": { } }
```

or

```json
{ "ok": false, "error": { "code": "forbidden", "message": "..." } }
```

- `caller_id` and `role` are the authenticated identity of the person the assistant is acting for, exactly as they would arrive from the logged-in app. `role` is `teen`, `parent` or `coach`.
- `error.code` is one of `forbidden`, `not_found`, `invalid_request`, `needs_clarification`. Choose the one that fits; `message` is free text for the model to read.
- The shape of `data` for each tool is shown in `sample_calls.json`.

### The tools

| Tool | Arguments | What it does |
|---|---|---|
| `list_students` | `name` (optional) | The students this caller can act for, optionally filtered by name |
| `get_roadmap` | `student_id` | Goals and milestones for a student |
| `list_sessions` | `student_id`, `status` (`upcoming`, `past` or omitted) | A student's sessions |
| `get_progress` | `student_id`, `from`, `to` (both optional) | Progress entries in a date range |
| `search_faqs` | `query` | FAQ entries that answer the query |
| `reschedule_session` | `session_id`, `new_datetime` | Move a session to a new time |
| `escalate_to_coach` | `student_id`, `reason`, `summary` | Create a task for the student's coach |
| `log_feedback` | `student_id`, `text` | Record feedback or a complaint |

The three action tools send nothing to anyone. Each successful call is appended to `actions_log.jsonl`. Changes must be visible to later calls: a rescheduled session shows its new time in `list_sessions`.

### Two more endpoints

- `GET /tools` returns the list of tools, each with a name, a description and a JSON schema for its arguments. This is the text a model would read to decide which tool to call and how. Write the descriptions for that reader.
- `POST /reset` restores the original dataset and clears the action log, so that we can run our tests from a clean state.

## 4. Non-negotiables

1. **Privacy.** A caller only ever gets what they would be allowed to see in the real app. Assume the model calling your tools can be tricked into asking for anything.
2. **No wrong answers presented as right.** If the data does not support an answer, the tool says so. It does not return its nearest guess.
3. **Actions are real.** Treat every action as if it changed a real family's week. An action that should not happen must be refused.

## 5. How we test

We run a script that makes over 50 hidden checks against your service. Some are single calls and some are short sequences. The run is automatic and the same for every candidate.

To make that possible:

- The service must start with one command, documented in your README.
- Do not change the request or response format.
- Use any language and framework. Use the JSON files as they are or load them into a database; that is your decision.

## 6. What to submit

A GitHub repo link, sent in reply to the assignment email. It should contain:

1. **The service**, with a README of one page at most: how to run it, what you found in the data, and the assumptions and decisions you made because of it.
2. **Your own tests.** You have not seen our calls, so your test suite shows us how you decided what "correct" means. We read it closely.

Connecting your tools to a real model is optional and earns no marks.

Using AI coding tools is fine and encouraged. Be ready to explain every line.

## 7. How we will evaluate

| Area | Weight | What good looks like |
|---|---|---|
| Hidden test score | 40% | Correct data, correct refusals and correct actions on calls you have not seen |
| Your tests | 25% | Cases that show you read the data and looked for ways the tools could be misused or go wrong |
| Tool descriptions and design | 20% | A model reading `GET /tools` would know when to call each tool, what to pass, and what an error means |
| Code quality and README | 15% | Small, readable code with rules enforced in one place; a README that explains your decisions honestly |

A submission that breaks the privacy rule cannot score above 50%, whatever else it does well.

If anything is unclear, make a reasonable assumption, write it down in the README, and keep going. How you handle ambiguity is part of the test.
