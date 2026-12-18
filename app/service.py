import math
import re
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Sequence, Set, Tuple

from app.errors import ToolError
from app.store import Store


def _string_schema(description: str) -> Dict[str, Any]:
    return {"type": "string", "minLength": 1, "description": description}


def _schema(properties: Dict[str, Any], required: Sequence[str]) -> Dict[str, Any]:
    return {
        "type": "object",
        "properties": properties,
        "required": list(required),
        "additionalProperties": False,
    }


ARGUMENTS: Dict[str, Dict[str, Any]] = {
    "list_students": {
        "description": (
            "List only the students this authenticated caller is linked to. Optionally filter "
            "visible students by a case-insensitive name substring; "
            "this never searches other families."
        ),
        "schema": {
            "type": "object",
            "properties": {
                "name": {
                    "type": "string",
                    "description": (
                        "Optional case-insensitive substring of a visible student's name."
                    ),
                }
            },
            "additionalProperties": False,
        },
    },
    "get_roadmap": {
        "description": (
            "Get the goals and milestone statuses for one student. Supply the student's ID from "
            "list_students; access is checked against the caller's relationship."
        ),
        "schema": _schema({"student_id": _string_schema("Student ID")}, ["student_id"]),
    },
    "list_sessions": {
        "description": (
            "List one student's sessions in chronological order. Set status to upcoming or past "
            "to filter; upcoming means a scheduled session after the dataset's fixed current time. "
            "Only family-facing summaries are returned."
        ),
        "schema": _schema(
            {
                "student_id": _string_schema("Student ID"),
                "status": {
                    "type": "string",
                    "enum": ["upcoming", "past"],
                    "description": "Optional time-based filter.",
                },
            },
            ["student_id"],
        ),
    },
    "get_progress": {
        "description": (
            "Get dated progress entries for one student. Optional from and to dates use "
            "YYYY-MM-DD and are inclusive. Either boundary can be omitted."
        ),
        "schema": _schema(
            {
                "student_id": _string_schema("Student ID"),
                "from": _string_schema("Inclusive start date in YYYY-MM-DD format"),
                "to": _string_schema("Inclusive end date in YYYY-MM-DD format"),
            },
            ["student_id"],
        ),
    },
    "search_faqs": {
        "description": (
            "Search current program FAQ content. Results are relevance-ranked, audience-filtered, "
            "and duplicate questions use the newest update. An empty result means no FAQ supports "
            "the query."
        ),
        "schema": _schema(
            {"query": _string_schema("Question or meaningful search terms")}, ["query"]
        ),
    },
    "reschedule_session": {
        "description": (
            "Move an authorized caller's future scheduled session to a timezone-aware ISO 8601 "
            "datetime. The tool enforces the current rescheduling notice/quota, winter break, and "
            "student schedule constraints; successful changes persist across calls and restarts."
        ),
        "schema": _schema(
            {
                "session_id": _string_schema("Scheduled session ID"),
                "new_datetime": {
                    "type": "string",
                    "format": "date-time",
                    "description": (
                        "New start time as an ISO 8601 datetime with a UTC offset, for example "
                        "2026-12-28T17:30:00+05:30."
                    ),
                },
            },
            ["session_id", "new_datetime"],
        ),
    },
    "escalate_to_coach": {
        "description": (
            "Create a logged task for the student's assigned coach. This records a task only; it "
            "does not send a message or notification."
        ),
        "schema": _schema(
            {
                "student_id": _string_schema("Student ID"),
                "reason": _string_schema("Short reason label, such as mentor_change"),
                "summary": _string_schema("Context the assigned coach needs for the task"),
            },
            ["student_id", "reason", "summary"],
        ),
    },
    "log_feedback": {
        "description": (
            "Record feedback or a complaint for one authorized student. This stores feedback "
            "only; it does not send a message or notification."
        ),
        "schema": _schema(
            {
                "student_id": _string_schema("Student ID"),
                "text": _string_schema("Feedback or complaint text"),
            },
            ["student_id", "text"],
        ),
    },
}


TOOL_DEFINITIONS = [
    {"name": name, "description": definition["description"], "parameters": definition["schema"]}
    for name, definition in ARGUMENTS.items()
]


class ToolsService:
    def __init__(self, store: Store) -> None:
        self.store = store
        self.students_by_id = {
            str(student["student_id"]).upper(): student for student in store.data["students"]
        }
        self.roadmaps_by_student = {
            str(roadmap["student_id"]).upper(): roadmap for roadmap in store.data["roadmaps"]
        }
        self.parents_by_id = {str(parent["parent_id"]): parent for parent in store.data["parents"]}
        self.coaches_by_id = {str(coach["coach_id"]): coach for coach in store.data["coaches"]}

    @staticmethod
    def _check_args(args: Dict[str, Any], allowed: Set[str], required: Set[str]) -> None:
        unknown = set(args) - allowed
        missing = required - set(args)
        if unknown:
            raise ToolError(
                "invalid_request",
                "Unexpected argument(s): {}.".format(", ".join(sorted(unknown))),
            )
        if missing:
            raise ToolError(
                "invalid_request",
                "Missing required argument(s): {}.".format(", ".join(sorted(missing))),
            )

    @staticmethod
    def _text(args: Dict[str, Any], key: str, maximum: int = 5000) -> str:
        value = args.get(key)
        if not isinstance(value, str) or not value.strip():
            raise ToolError("invalid_request", "'{}' must be a non-empty string.".format(key))
        value = value.strip()
        if len(value) > maximum:
            raise ToolError(
                "invalid_request",
                "'{}' must be at most {} characters.".format(key, maximum),
            )
        return value

    def _canonical_student_id(self, student_id: str) -> str:
        canonical = student_id.strip().upper()
        if canonical not in self.students_by_id:
            raise ToolError("not_found", "Student not found.")
        return canonical

    def _visible_student_ids(self, caller_id: str, role: str) -> Set[str]:
        if role == "teen":
            student_id = caller_id.strip().upper()
            if student_id not in self.students_by_id:
                raise ToolError("forbidden", "Caller identity is not authorized for this role.")
            return {student_id}
        if role == "parent":
            parent = self.parents_by_id.get(caller_id)
            if parent is None:
                raise ToolError("forbidden", "Caller identity is not authorized for this role.")
            return {str(value).upper() for value in parent.get("student_ids", [])}
        if role == "coach":
            coach = self.coaches_by_id.get(caller_id)
            if coach is None:
                raise ToolError("forbidden", "Caller identity is not authorized for this role.")
            return {str(value).upper() for value in coach.get("student_ids", [])}
        raise ToolError("invalid_request", "Role must be teen, parent, or coach.")

    def _authorize_student(
        self, caller_id: str, role: str, student_id: str
    ) -> Tuple[str, Dict[str, Any]]:
        canonical = self._canonical_student_id(student_id)
        visible = self._visible_student_ids(caller_id, role)
        if canonical not in visible:
            raise ToolError("forbidden", "Caller is not allowed to access this student.")
        return canonical, self.students_by_id[canonical]

    @staticmethod
    def _parse_iso_datetime(value: str, field: str) -> datetime:
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except (TypeError, ValueError) as error:
            raise ToolError(
                "invalid_request", "'{}' must be a valid ISO 8601 datetime.".format(field)
            ) from error
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            raise ToolError("invalid_request", "'{}' must include a timezone offset.".format(field))
        return parsed

    @staticmethod
    def _parse_progress_date(value: str) -> date:
        try:
            return date.fromisoformat(value)
        except ValueError:
            try:
                return datetime.strptime(value, "%d/%m/%Y").date()
            except ValueError as error:
                raise ToolError("invalid_request", "Progress entry has an invalid date.") from error

    @staticmethod
    def _parse_filter_date(value: str, field: str) -> date:
        if not isinstance(value, str):
            raise ToolError("invalid_request", "'{}' must use YYYY-MM-DD format.".format(field))
        try:
            return date.fromisoformat(value)
        except ValueError as error:
            raise ToolError(
                "invalid_request", "'{}' must use YYYY-MM-DD format.".format(field)
            ) from error

    def invoke(
        self, tool_name: str, caller_id: str, role: str, args: Dict[str, Any]
    ) -> Dict[str, Any]:
        if tool_name not in ARGUMENTS:
            raise ToolError("not_found", "Tool not found.")
        handlers = {
            "list_students": self.list_students,
            "get_roadmap": self.get_roadmap,
            "list_sessions": self.list_sessions,
            "get_progress": self.get_progress,
            "search_faqs": self.search_faqs,
            "reschedule_session": self.reschedule_session,
            "escalate_to_coach": self.escalate_to_coach,
            "log_feedback": self.log_feedback,
        }
        return handlers[tool_name](caller_id, role, args)

    def list_students(self, caller_id: str, role: str, args: Dict[str, Any]) -> Dict[str, Any]:
        self._check_args(args, {"name"}, set())
        visible = self._visible_student_ids(caller_id, role)
        name_filter = args.get("name")
        if name_filter is not None:
            name_filter = self._text(args, "name", 200).casefold()
        results = []
        for student in self.store.data["students"]:
            student_id = str(student["student_id"]).upper()
            display_name = str(student.get("name", "")).strip()
            if student_id not in visible:
                continue
            if name_filter and name_filter not in display_name.casefold():
                continue
            results.append(
                {
                    "student_id": student["student_id"],
                    "name": display_name,
                    "grade": student["grade"],
                    "coach_id": student["coach_id"],
                    "status": student["status"],
                }
            )
        return {"students": results}

    def get_roadmap(self, caller_id: str, role: str, args: Dict[str, Any]) -> Dict[str, Any]:
        self._check_args(args, {"student_id"}, {"student_id"})
        student_id = self._text(args, "student_id", 50)
        canonical, _ = self._authorize_student(caller_id, role, student_id)
        roadmap = self.roadmaps_by_student.get(canonical)
        if roadmap is None:
            raise ToolError("not_found", "Roadmap not found for this student.")
        return roadmap

    def _session_view(self, session: Dict[str, Any]) -> Dict[str, Any]:
        summary = session.get("summary_for_family")
        return {
            "session_id": session["session_id"],
            "student_id": session["student_id"],
            "type": session["type"],
            "mentor_name": session["mentor_name"],
            "start": session["start"],
            "duration_min": session["duration_min"],
            "status": session["status"],
            "summary": summary if summary else None,
        }

    def list_sessions(self, caller_id: str, role: str, args: Dict[str, Any]) -> Dict[str, Any]:
        self._check_args(args, {"student_id", "status"}, {"student_id"})
        canonical, _ = self._authorize_student(caller_id, role, self._text(args, "student_id", 50))
        status_filter = args.get("status")
        if status_filter is not None and (
            not isinstance(status_filter, str) or status_filter not in {"upcoming", "past"}
        ):
            raise ToolError("invalid_request", "'status' must be 'upcoming' or 'past'.")
        selected = []
        for session in self.store.sessions.values():
            if str(session["student_id"]).upper() != canonical:
                continue
            start = self._parse_iso_datetime(session["start"], "session start")
            if status_filter == "upcoming":
                if session["status"] != "scheduled" or start <= self.store.now:
                    continue
            elif status_filter == "past":
                if session["status"] == "completed":
                    pass
                elif session["status"] == "scheduled" and start <= self.store.now:
                    pass
                else:
                    continue
            selected.append((start, self._session_view(session)))
        selected.sort(key=lambda item: item[0].astimezone(timezone.utc))
        return {"sessions": [session for _, session in selected]}

    def get_progress(self, caller_id: str, role: str, args: Dict[str, Any]) -> Dict[str, Any]:
        self._check_args(args, {"student_id", "from", "to"}, {"student_id"})
        canonical, _ = self._authorize_student(caller_id, role, self._text(args, "student_id", 50))
        start_date = self._parse_filter_date(args["from"], "from") if "from" in args else None
        end_date = self._parse_filter_date(args["to"], "to") if "to" in args else None
        if start_date and end_date and start_date > end_date:
            raise ToolError("invalid_request", "'from' must be on or before 'to'.")
        entries = []
        for entry in self.store.data["progress_logs"]:
            if str(entry["student_id"]).upper() != canonical:
                continue
            entry_date = self._parse_progress_date(entry["date"])
            if start_date and entry_date < start_date:
                continue
            if end_date and entry_date > end_date:
                continue
            entries.append(
                {
                    "log_id": entry["log_id"],
                    "student_id": self.students_by_id[canonical]["student_id"],
                    "date": entry_date.isoformat(),
                    "text": entry["text"],
                }
            )
        entries.sort(key=lambda entry: (entry["date"], entry["log_id"]))
        return {"entries": entries}

    @staticmethod
    def _word_list(value: str) -> List[str]:
        stop_words = {
            "a",
            "an",
            "and",
            "are",
            "as",
            "at",
            "be",
            "can",
            "do",
            "does",
            "for",
            "from",
            "how",
            "i",
            "in",
            "is",
            "it",
            "me",
            "my",
            "of",
            "on",
            "or",
            "the",
            "to",
            "what",
            "when",
            "where",
            "who",
            "with",
        }
        words = []
        for token in re.findall(r"[a-z0-9]+", value.casefold()):
            if token in stop_words:
                continue
            if len(token) > 4 and token.endswith("ies"):
                token = token[:-3] + "y"
            elif len(token) > 4 and token.endswith("s"):
                token = token[:-1]
            words.append(token)
        return words

    @classmethod
    def _tokens(cls, value: str) -> Set[str]:
        return set(cls._word_list(value))

    def search_faqs(self, caller_id: str, role: str, args: Dict[str, Any]) -> Dict[str, Any]:
        self._check_args(args, {"query"}, {"query"})
        self._visible_student_ids(caller_id, role)
        query = self._text(args, "query", 500)
        query_words = self._word_list(query)
        query_tokens = set(query_words)
        if not query_tokens:
            raise ToolError("invalid_request", "'query' must include searchable words.")

        eligible = []
        for faq in self.store.data["faqs"]:
            if faq.get("audience", "all") == "internal" and role != "coach":
                continue
            eligible.append(faq)

        latest_by_question: Dict[str, Dict[str, Any]] = {}
        for faq in eligible:
            key = " ".join(self._tokens(faq["question"]))
            current = latest_by_question.get(key)
            if current is None or faq["updated_at"] > current["updated_at"]:
                latest_by_question[key] = faq

        ranked = []
        minimum_matches = max(1, int(math.ceil(len(query_tokens) * 0.5)))
        for faq in latest_by_question.values():
            question_tokens = self._tokens(faq["question"])
            answer_tokens = self._tokens(faq["answer"])
            matches = len(query_tokens & (question_tokens | answer_tokens))
            question_matches = len(query_tokens & question_tokens)
            question_words = self._word_list(faq["question"])
            answer_words = self._word_list(faq["answer"])
            phrase_in_question = any(
                question_words[index : index + len(query_words)] == query_words
                for index in range(max(0, len(question_words) - len(query_words) + 1))
            )
            phrase_in_answer = any(
                answer_words[index : index + len(query_words)] == query_words
                for index in range(max(0, len(answer_words) - len(query_words) + 1))
            )
            if (
                question_matches < minimum_matches
                and not phrase_in_question
                and not phrase_in_answer
            ):
                continue
            ranked.append((matches, question_matches, faq["updated_at"], faq))
        ranked.sort(
            key=lambda item: (
                -item[0],
                -item[1],
                -date.fromisoformat(item[2]).toordinal(),
            )
        )
        results = [
            {
                "faq_id": faq["faq_id"],
                "question": faq["question"],
                "answer": faq["answer"],
                "updated_at": faq["updated_at"],
            }
            for _, _, _, faq in ranked
        ]
        return {"results": results}

    def _find_session(self, session_id: str) -> Dict[str, Any]:
        session = self.store.sessions.get(session_id.strip().upper())
        if session is None:
            raise ToolError("not_found", "Session not found.")
        return session

    def _reschedule_count_this_month(self, student_id: str) -> int:
        current_month = self.store.now.astimezone(self.store.timezone).strftime("%Y-%m")
        count = 0
        for event in self.store.events:
            if event.get("action") != "reschedule_session" or event.get("student_id") != student_id:
                continue
            try:
                event_month = (
                    datetime.fromisoformat(event["at"])
                    .astimezone(self.store.timezone)
                    .strftime("%Y-%m")
                )
            except (KeyError, TypeError, ValueError):
                continue
            if event_month == current_month:
                count += 1
        return count

    @staticmethod
    def _is_winter_break(local_date: date) -> bool:
        return (local_date.month == 12 and local_date.day >= 30) or (
            local_date.month == 1 and local_date.day <= 3
        )

    def reschedule_session(self, caller_id: str, role: str, args: Dict[str, Any]) -> Dict[str, Any]:
        self._check_args(args, {"session_id", "new_datetime"}, {"session_id", "new_datetime"})
        session_id = self._text(args, "session_id", 50).upper()
        new_datetime = self._text(args, "new_datetime", 100)
        new_start = self._parse_iso_datetime(new_datetime, "new_datetime")
        with self.store.lock:
            session = self._find_session(session_id)
            canonical, _ = self._authorize_student(caller_id, role, str(session["student_id"]))
            if session["status"] != "scheduled":
                raise ToolError("invalid_request", "Only scheduled sessions can be rescheduled.")
            old_start = self._parse_iso_datetime(session["start"], "session start")
            if old_start <= self.store.now:
                raise ToolError("invalid_request", "A past session cannot be rescheduled.")
            if new_start <= self.store.now:
                raise ToolError("invalid_request", "The new session time must be in the future.")
            if new_start == old_start:
                return {"session": self._session_view(session)}
            if old_start - self.store.now < timedelta(hours=12):
                raise ToolError(
                    "invalid_request",
                    "A session can only be rescheduled with at least 12 hours' notice.",
                )
            if self._reschedule_count_this_month(canonical) >= 3:
                raise ToolError(
                    "invalid_request",
                    "This student has reached the three-reschedules-per-month limit.",
                )
            local_new_start = new_start.astimezone(self.store.timezone)
            if self._is_winter_break(local_new_start.date()):
                raise ToolError(
                    "invalid_request", "Sessions cannot be scheduled during winter break."
                )

            duration = timedelta(minutes=int(session["duration_min"]))
            new_end_utc = (new_start + duration).astimezone(timezone.utc)
            new_start_utc = new_start.astimezone(timezone.utc)
            for other in self.store.sessions.values():
                if other["session_id"] == session_id:
                    continue
                if str(other["student_id"]).upper() != canonical or other["status"] != "scheduled":
                    continue
                other_start = self._parse_iso_datetime(other["start"], "session start")
                other_start_utc = other_start.astimezone(timezone.utc)
                other_end_utc = other_start_utc + timedelta(minutes=int(other["duration_min"]))
                if new_start_utc < other_end_utc and other_start_utc < new_end_utc:
                    raise ToolError(
                        "invalid_request",
                        "The new time conflicts with another scheduled session for this student.",
                    )

            updated = dict(session)
            updated["start"] = new_datetime
            event = {
                "action": "reschedule_session",
                "at": self.store.meta["now"],
                "caller_id": caller_id,
                "role": role,
                "session_id": session_id,
                "student_id": canonical,
                "new_datetime": new_datetime,
            }
            self.store.append_event(event)
            session["start"] = new_datetime
            return {"session": self._session_view(updated)}

    def escalate_to_coach(self, caller_id: str, role: str, args: Dict[str, Any]) -> Dict[str, Any]:
        self._check_args(
            args, {"student_id", "reason", "summary"}, {"student_id", "reason", "summary"}
        )
        student_id = self._text(args, "student_id", 50)
        reason = self._text(args, "reason", 100)
        summary = self._text(args, "summary", 5000)
        _, student = self._authorize_student(caller_id, role, student_id)
        with self.store.lock:
            task_id = "T-{:04d}".format(
                sum(1 for event in self.store.events if event.get("action") == "escalate_to_coach")
                + 1
            )
            task = {
                "task_id": task_id,
                "student_id": student["student_id"],
                "coach_id": student["coach_id"],
                "reason": reason,
            }
            self.store.append_event(
                {
                    "action": "escalate_to_coach",
                    "at": self.store.meta["now"],
                    "caller_id": caller_id,
                    "role": role,
                    "task": task,
                    "summary": summary,
                }
            )
        return {"task": task}

    def log_feedback(self, caller_id: str, role: str, args: Dict[str, Any]) -> Dict[str, Any]:
        self._check_args(args, {"student_id", "text"}, {"student_id", "text"})
        student_id = self._text(args, "student_id", 50)
        text = self._text(args, "text", 5000)
        _, student = self._authorize_student(caller_id, role, student_id)
        with self.store.lock:
            feedback_id = "FB-{:04d}".format(
                sum(1 for event in self.store.events if event.get("action") == "log_feedback") + 1
            )
            feedback = {"feedback_id": feedback_id, "student_id": student["student_id"]}
            self.store.append_event(
                {
                    "action": "log_feedback",
                    "at": self.store.meta["now"],
                    "caller_id": caller_id,
                    "role": role,
                    "feedback": feedback,
                    "text": text,
                }
            )
        return {"feedback": feedback}
