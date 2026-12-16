"""SQLite case store: the source of truth. Every write also appends an event to the outbox in the same transaction."""

from __future__ import annotations

import json
import os
import re
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Iterator

from .redact import redact, redact_data

SCHEMA = """
CREATE TABLE IF NOT EXISTS cases (
    id TEXT PRIMARY KEY, org TEXT NOT NULL, profile TEXT NOT NULL, kind TEXT NOT NULL,
    domain TEXT NOT NULL, title TEXT NOT NULL, description TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'open', version INTEGER NOT NULL DEFAULT 1,
    source TEXT NOT NULL DEFAULT 'live', opened_by TEXT NOT NULL,
    opened_at TEXT NOT NULL, updated_at TEXT NOT NULL, resolved_at TEXT,
    root_cause TEXT, resolution TEXT, verification TEXT, helpful_refs TEXT
);
CREATE INDEX IF NOT EXISTS cases_org_status ON cases(org, status, domain);
CREATE TABLE IF NOT EXISTS external_refs (
    case_id TEXT NOT NULL REFERENCES cases(id), system TEXT NOT NULL,
    object_type TEXT NOT NULL, object_id TEXT NOT NULL,
    UNIQUE(case_id, system, object_type, object_id)
);
CREATE INDEX IF NOT EXISTS refs_lookup ON external_refs(system, object_type, object_id);
CREATE TABLE IF NOT EXISTS observations (
    id TEXT PRIMARY KEY, case_id TEXT NOT NULL REFERENCES cases(id), observed_at TEXT NOT NULL,
    source TEXT NOT NULL, summary TEXT NOT NULL, data TEXT, recorded_by TEXT NOT NULL, recorded_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS hypotheses (
    id TEXT PRIMARY KEY, case_id TEXT NOT NULL REFERENCES cases(id), statement TEXT NOT NULL,
    status TEXT NOT NULL, supports TEXT NOT NULL DEFAULT '[]', refutes TEXT NOT NULL DEFAULT '[]',
    note TEXT, recorded_by TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS actions (
    id TEXT PRIMARY KEY, case_id TEXT NOT NULL REFERENCES cases(id), description TEXT NOT NULL,
    status TEXT NOT NULL, requires_approval INTEGER NOT NULL DEFAULT 0, approved_by TEXT,
    result TEXT, recorded_by TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS knowledge (
    id TEXT PRIMARY KEY, org TEXT NOT NULL, domain TEXT NOT NULL, title TEXT NOT NULL, body TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'proposed', source_cases TEXT NOT NULL DEFAULT '[]',
    proposed_by TEXT NOT NULL, approved_by TEXT, invalidated_reason TEXT,
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS outbox (
    seq INTEGER PRIMARY KEY AUTOINCREMENT, event_id TEXT NOT NULL UNIQUE, type TEXT NOT NULL,
    case_id TEXT, org TEXT NOT NULL, domain TEXT NOT NULL, payload TEXT NOT NULL,
    created_at TEXT NOT NULL, projected_at TEXT
);
CREATE INDEX IF NOT EXISTS outbox_pending ON outbox(projected_at, seq);
CREATE VIRTUAL TABLE IF NOT EXISTS case_text USING fts5(case_id UNINDEXED, body, tokenize='unicode61 remove_diacritics 2');
CREATE VIRTUAL TABLE IF NOT EXISTS knowledge_text USING fts5(knowledge_id UNINDEXED, body, tokenize='unicode61 remove_diacritics 2');
"""

CASE_STATUSES = ("open", "resolved")
HYPOTHESIS_STATUSES = ("proposed", "confirmed", "rejected")
ACTION_STATUSES = ("proposed", "approved", "executed", "failed", "cancelled")
VERIFICATIONS = ("verified", "unverified")
_MAX_LIST = 200
_TOKEN_RE = re.compile(r"\w{3,}", re.UNICODE)


class CasebookError(Exception):
    """A request that cannot be fulfilled; the message is safe to show to the agent."""


class NotFound(CasebookError):
    pass


class Conflict(CasebookError):
    pass

ACTION_TERMINAL = frozenset({"executed", "failed", "cancelled"})


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def _clean(text: str | None, limit: int) -> str:
    return redact((text or "").strip())[:limit]


def _tokens(text: str, cap: int = 30) -> list[str]:
    seen: list[str] = []
    for token in _TOKEN_RE.findall(text.lower()):
        if token not in seen:
            seen.append(token)
        if len(seen) >= cap:
            break
    return seen


def _fts_query(text: str) -> str | None:
    tokens = _tokens(text)
    return " OR ".join(f'"{t}"' for t in tokens) if tokens else None


def _tsquery(text: str) -> str | None:
    tokens = _tokens(text)
    return " | ".join(tokens) if tokens else None


class Store:
    def __init__(self, path: str, org: str, max_text: int = 8000) -> None:
        self.org = org
        self.max_text = max_text
        self._pg = path.startswith(("postgresql://", "postgres://"))
        self._lock = threading.RLock()
        if self._pg:
            from .pgdb import PgConnection

            self._db = PgConnection(path)
            return
        if path != ":memory:":
            os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA foreign_keys=ON")
        if path != ":memory:":
            self._db.execute("PRAGMA journal_mode=WAL")
        self._db.executescript(SCHEMA)

    def close(self) -> None:
        self._db.close()

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            self._db.execute("BEGIN" if self._pg else "BEGIN IMMEDIATE")
            try:
                if self._pg:  # one writer per org, like SQLite's single writer: keeps version checks race-free
                    self._db.execute("SELECT pg_advisory_xact_lock(hashtext(?))", (f"casebook:{self.org}",))
                yield self._db
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
            else:
                self._db.execute("COMMIT")

    # -- helpers -----------------------------------------------------------------
    def _text(self, value: str | None) -> str:
        return _clean(value, self.max_text)

    def _event(self, db: sqlite3.Connection, type_: str, case: sqlite3.Row | dict, payload: dict[str, Any]) -> str:
        event_id = new_id("evt")
        db.execute(
            "INSERT INTO outbox(event_id, type, case_id, org, domain, payload, created_at) VALUES (?,?,?,?,?,?,?)",
            (event_id, type_, case["id"], self.org, case["domain"], json.dumps(redact_data(payload), ensure_ascii=False), now()),
        )
        return event_id

    def _case_row(self, db: sqlite3.Connection, case_id: str) -> sqlite3.Row:
        row = db.execute("SELECT * FROM cases WHERE id=? AND org=?", (case_id, self.org)).fetchone()
        if row is None:
            raise NotFound(f"Case {case_id} not found")
        return row

    def _index(self, db: sqlite3.Connection, case_id: str, text: str) -> None:
        db.execute("INSERT INTO case_text(case_id, body) VALUES (?,?)", (case_id, text))

    def _touch(self, db: sqlite3.Connection, case_id: str) -> None:
        db.execute("UPDATE cases SET updated_at=?, version=version+1 WHERE id=?", (now(), case_id))

    @staticmethod
    def _require_open(case: sqlite3.Row) -> None:
        if case["status"] != "open":
            raise CasebookError(f"Case {case['id']} is {case['status']}; only open cases accept new records")

    # -- cases ------------------------------------------------------------------
    def open_case(
        self,
        *,
        profile: str,
        kind: str,
        domain: str,
        title: str,
        description: str,
        actor: str,
        external_refs: list[dict[str, str]],
        source: str = "live",
        allow_duplicate: bool = False,
    ) -> tuple[dict[str, Any], dict[str, Any] | None]:
        """Create a case. Returns (case, duplicate_of): an open case sharing an external reference is returned instead."""
        title, description = self._text(title)[:300], self._text(description)
        refs = [
            {k: _clean(r[k], 200) for k in ("system", "object_type", "object_id")} for r in external_refs[:50]
        ]
        with self._tx() as db:
            if refs and not allow_duplicate:
                for ref in refs:
                    dup = db.execute(
                        "SELECT c.* FROM cases c JOIN external_refs r ON r.case_id=c.id "
                        "WHERE c.org=? AND c.domain=? AND c.status='open' AND r.system=? AND r.object_type=? AND r.object_id=? "
                        "ORDER BY c.opened_at LIMIT 1",
                        (self.org, domain, ref["system"], ref["object_type"], ref["object_id"]),
                    ).fetchone()
                    if dup is not None:
                        return self._case_dict(db, dup), self._case_dict(db, dup)
            case_id = new_id("case")
            ts = now()
            db.execute(
                "INSERT INTO cases(id, org, profile, kind, domain, title, description, source, opened_by, opened_at, updated_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (case_id, self.org, profile, kind, domain, title, description, source, actor, ts, ts),
            )
            for ref in refs:
                db.execute(
                    "INSERT OR IGNORE INTO external_refs(case_id, system, object_type, object_id) VALUES (?,?,?,?)",
                    (case_id, ref["system"], ref["object_type"], ref["object_id"]),
                )
            self._index(db, case_id, f"{title}\n{description}")
            case = self._case_row(db, case_id)
            self._event(
                db, "case.created", case,
                {"case_id": case_id, "profile": profile, "kind": kind, "title": title,
                 "description": description, "external_refs": refs, "source": source, "opened_at": ts},
            )
            return self._case_dict(db, case), None

    def _case_dict(self, db: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
        data = dict(row)
        data["helpful_refs"] = json.loads(data["helpful_refs"]) if data.get("helpful_refs") else []
        data["external_refs"] = [
            dict(r) for r in db.execute(
                "SELECT system, object_type, object_id FROM external_refs WHERE case_id=? ORDER BY system, object_type, object_id", (row["id"],)
            )
        ]
        return data

    def get_case(self, case_id: str) -> dict[str, Any]:
        with self._lock:
            db = self._db
            case = self._case_dict(db, self._case_row(db, case_id))
            for table, key in (("observations", "observed_at"), ("hypotheses", "created_at"), ("actions", "created_at")):
                rows = db.execute(
                    f"SELECT * FROM {table} WHERE case_id=? ORDER BY {key}, id LIMIT {_MAX_LIST}", (case_id,)
                ).fetchall()
                case[table] = [self._decode(dict(r)) for r in rows]
            return case

    @staticmethod
    def _decode(row: dict[str, Any]) -> dict[str, Any]:
        for key in ("supports", "refutes", "data"):
            if key in row and isinstance(row[key], str):
                row[key] = json.loads(row[key])
        if "requires_approval" in row:
            row["requires_approval"] = bool(row["requires_approval"])
        return row

    def record_observation(
        self, case_id: str, *, source: str, summary: str, data: dict[str, Any] | None, observed_at: str | None, actor: str
    ) -> dict[str, Any]:
        summary = self._text(summary)
        source = _clean(source, 100)
        payload_data = redact_data(data) if data else None
        if observed_at:
            try:
                datetime.fromisoformat(observed_at.replace("Z", "+00:00"))
            except ValueError:
                raise CasebookError("observed_at must be an ISO 8601 timestamp") from None
        with self._tx() as db:
            case = self._case_row(db, case_id)
            self._require_open(case)
            obs_id, ts = new_id("obs"), now()
            db.execute(
                "INSERT INTO observations(id, case_id, observed_at, source, summary, data, recorded_by, recorded_at) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (obs_id, case_id, observed_at or ts, source, summary,
                 json.dumps(payload_data, ensure_ascii=False) if payload_data else None, actor, ts),
            )
            self._index(db, case_id, summary)
            self._touch(db, case_id)
            self._event(
                db, "observation.recorded", case,
                {"case_id": case_id, "observation_id": obs_id, "source": source, "summary": summary,
                 "data": payload_data, "observed_at": observed_at or ts},
            )
            return {"id": obs_id, "case_id": case_id, "observed_at": observed_at or ts}

    def record_hypothesis(
        self, case_id: str, *, statement: str, supports: list[str], refutes: list[str], actor: str
    ) -> dict[str, Any]:
        statement = self._text(statement)
        with self._tx() as db:
            case = self._case_row(db, case_id)
            self._require_open(case)
            hid, ts = new_id("hyp"), now()
            db.execute(
                "INSERT INTO hypotheses(id, case_id, statement, status, supports, refutes, recorded_by, created_at, updated_at) "
                "VALUES (?,?,?,?,?,?,?,?,?)",
                (hid, case_id, statement, "proposed", json.dumps(supports), json.dumps(refutes), actor, ts, ts),
            )
            self._index(db, case_id, statement)
            self._touch(db, case_id)
            self._event(
                db, "hypothesis.recorded", case,
                {"case_id": case_id, "hypothesis_id": hid, "statement": statement, "status": "proposed",
                 "supports": supports, "refutes": refutes},
            )
            return {"id": hid, "case_id": case_id, "status": "proposed"}

    def update_hypothesis(self, hypothesis_id: str, *, status: str, note: str | None, actor: str) -> dict[str, Any]:
        if status not in HYPOTHESIS_STATUSES:
            raise CasebookError(f"status must be one of {', '.join(HYPOTHESIS_STATUSES)}")
        note = self._text(note) or None
        with self._tx() as db:
            row = db.execute(
                "SELECT h.*, c.domain FROM hypotheses h JOIN cases c ON c.id=h.case_id WHERE h.id=? AND c.org=?",
                (hypothesis_id, self.org),
            ).fetchone()
            if row is None:
                raise NotFound(f"Hypothesis {hypothesis_id} not found")
            case = self._case_row(db, row["case_id"])
            self._require_open(case)
            if row["status"] == status and (note or row["note"]) == row["note"]:
                return {"id": hypothesis_id, "status": status, "unchanged": True}
            db.execute(
                "UPDATE hypotheses SET status=?, note=COALESCE(?, note), updated_at=? WHERE id=?",
                (status, note, now(), hypothesis_id),
            )
            if note:
                self._index(db, row["case_id"], note)
            self._touch(db, row["case_id"])
            event = "hypothesis.rejected" if status == "rejected" else "hypothesis.updated"
            self._event(
                db, event, case,
                {"case_id": row["case_id"], "hypothesis_id": hypothesis_id, "statement": row["statement"],
                 "status": status, "note": note},
            )
            return {"id": hypothesis_id, "status": status, "unchanged": False}

    def record_action(
        self, case_id: str, *, description: str, requires_approval: bool, actor: str
    ) -> dict[str, Any]:
        description = self._text(description)
        with self._tx() as db:
            case = self._case_row(db, case_id)
            self._require_open(case)
            aid, ts = new_id("act"), now()
            db.execute(
                "INSERT INTO actions(id, case_id, description, status, requires_approval, recorded_by, created_at, updated_at) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (aid, case_id, description, "proposed", int(requires_approval), actor, ts, ts),
            )
            self._index(db, case_id, description)
            self._touch(db, case_id)
            self._event(
                db, "action.recorded", case,
                {"case_id": case_id, "action_id": aid, "description": description, "status": "proposed",
                 "requires_approval": requires_approval},
            )
            return {"id": aid, "case_id": case_id, "status": "proposed", "requires_approval": requires_approval}

    def update_action(self, action_id: str, *, status: str, result: str | None, actor: str) -> dict[str, Any]:
        """Agent-facing transition. Approval is never granted here: see :meth:`approve_action`."""
        if status not in ACTION_STATUSES:
            raise CasebookError(f"status must be one of {', '.join(ACTION_STATUSES)}")
        result = self._text(result) or None
        with self._tx() as db:
            row, case = self._action_row(db, action_id)
            current = row["status"]
            if status == current and not result:
                return {"id": action_id, "status": status, "unchanged": True}
            if current in ACTION_TERMINAL:
                raise CasebookError(f"Action is already {current}; it cannot change any more")
            if row["requires_approval"]:
                if status == "approved":
                    raise CasebookError("Approval is granted only by a supervisor (case_approve_action)")
                if status == "executed" and current != "approved":
                    raise CasebookError("This action requires approval by a supervisor before it can be executed")
            elif status == "approved" and current != "proposed":
                raise CasebookError(f"Cannot approve an action that is {current}")
            db.execute(
                "UPDATE actions SET status=?, result=COALESCE(?, result), updated_at=?, "
                "approved_by=CASE WHEN ?='proposed' THEN NULL ELSE approved_by END WHERE id=?",
                (status, result, now(), status, action_id),
            )
            if result:
                self._index(db, row["case_id"], result)
            self._touch(db, row["case_id"])
            event = "action.completed" if status in ("executed", "failed") else "action.updated"
            self._event(
                db, event, case,
                {"case_id": row["case_id"], "action_id": action_id, "description": row["description"],
                 "status": status, "result": result,
                 "approved_by": None if status == "proposed" else row["approved_by"]},
            )
            return {"id": action_id, "status": status, "unchanged": False}

    def approve_action(self, action_id: str, *, actor: str) -> dict[str, Any]:
        """Record ``actor`` (the server-configured identity, never caller input) as the approver."""
        with self._tx() as db:
            row, case = self._action_row(db, action_id)
            if row["status"] != "proposed":
                raise CasebookError(f"Only proposed actions can be approved (status is {row['status']})")
            db.execute(
                "UPDATE actions SET status='approved', approved_by=?, updated_at=? WHERE id=?",
                (actor, now(), action_id),
            )
            self._touch(db, row["case_id"])
            self._event(
                db, "action.updated", case,
                {"case_id": row["case_id"], "action_id": action_id, "description": row["description"],
                 "status": "approved", "approved_by": actor},
            )
            return {"id": action_id, "status": "approved", "approved_by": actor}

    def _action_row(self, db: sqlite3.Connection, action_id: str) -> tuple[sqlite3.Row, sqlite3.Row]:
        row = db.execute(
            "SELECT a.* FROM actions a JOIN cases c ON c.id=a.case_id WHERE a.id=? AND c.org=?",
            (action_id, self.org),
        ).fetchone()
        if row is None:
            raise NotFound(f"Action {action_id} not found")
        case = self._case_row(db, row["case_id"])
        self._require_open(case)
        return row, case

    def resolve_case(
        self, case_id: str, *, root_cause: str, resolution: str, verification: str,
        helpful_refs: list[str], expected_version: int | None, actor: str,
    ) -> dict[str, Any]:
        if verification not in VERIFICATIONS:
            raise CasebookError(f"verification must be one of {', '.join(VERIFICATIONS)}")
        root_cause, resolution = self._text(root_cause), self._text(resolution)
        with self._tx() as db:
            case = self._case_row(db, case_id)
            self._require_open(case)
            if expected_version is not None and expected_version != case["version"]:
                raise Conflict(
                    f"Case {case_id} changed (version {case['version']}, you expected {expected_version}); read it again"
                )
            ts = now()
            db.execute(
                "UPDATE cases SET status='resolved', root_cause=?, resolution=?, verification=?, helpful_refs=?, "
                "resolved_at=?, updated_at=?, version=version+1 WHERE id=?",
                (root_cause, resolution, verification, json.dumps(helpful_refs[:50]), ts, ts, case_id),
            )
            self._index(db, case_id, f"{root_cause}\n{resolution}")
            self._event(
                db, "case.resolved", case,
                {"case_id": case_id, "root_cause": root_cause, "resolution": resolution,
                 "verification": verification, "helpful_refs": helpful_refs[:50], "resolved_at": ts},
            )
            return {"id": case_id, "status": "resolved", "verification": verification, "resolved_at": ts}

    # -- knowledge --------------------------------------------------------------
    def propose_knowledge(
        self, *, domain: str, title: str, body: str, source_cases: list[str], actor: str
    ) -> dict[str, Any]:
        title, body = self._text(title)[:300], self._text(body)
        with self._tx() as db:
            for cid in source_cases:
                self._case_row(db, cid)
            kid, ts = new_id("kn"), now()
            db.execute(
                "INSERT INTO knowledge(id, org, domain, title, body, source_cases, proposed_by, created_at, updated_at) "
                "VALUES (?,?,?,?,?,?,?,?,?)",
                (kid, self.org, domain, title, body, json.dumps(source_cases), actor, ts, ts),
            )
            db.execute("INSERT INTO knowledge_text(knowledge_id, body) VALUES (?,?)", (kid, f"{title}\n{body}"))
            self._event(
                db, "knowledge.proposed", {"id": None, "domain": domain},
                {"knowledge_id": kid, "title": title, "body": body, "source_cases": source_cases},
            )
            return {"id": kid, "status": "proposed"}

    def set_knowledge_status(
        self, knowledge_id: str, *, status: str, reason: str | None, actor: str
    ) -> dict[str, Any]:
        if status not in ("approved", "invalidated"):
            raise CasebookError("status must be approved or invalidated")
        with self._tx() as db:
            row = db.execute("SELECT * FROM knowledge WHERE id=? AND org=?", (knowledge_id, self.org)).fetchone()
            if row is None:
                raise NotFound(f"Knowledge {knowledge_id} not found")
            if row["status"] == status:
                return {"id": knowledge_id, "status": status, "unchanged": True}
            if status == "approved" and row["status"] != "proposed":
                raise CasebookError(f"Only proposed knowledge can be approved (it is {row['status']})")
            db.execute(
                "UPDATE knowledge SET status=?, approved_by=CASE WHEN ?='approved' THEN ? ELSE approved_by END, "
                "invalidated_reason=?, updated_at=? WHERE id=?",
                (status, status, actor, self._text(reason) or None, now(), knowledge_id),
            )
            self._event(
                db, f"knowledge.{status}", {"id": None, "domain": row["domain"]},
                {"knowledge_id": knowledge_id, "title": row["title"], "body": row["body"], "by": actor,
                 "reason": reason, "previous_status": row["status"]},
            )
            return {"id": knowledge_id, "status": status, "unchanged": False}

    def list_knowledge(self, *, domain: str | None, status: str | None, limit: int) -> list[dict[str, Any]]:
        clauses, args = ["org=?"], [self.org]
        if domain:
            clauses.append("domain=?")
            args.append(domain)
        if status:
            clauses.append("status=?")
            args.append(status)
        with self._lock:
            rows = self._db.execute(
                f"SELECT * FROM knowledge WHERE {' AND '.join(clauses)} ORDER BY updated_at DESC LIMIT ?",
                (*args, limit),
            ).fetchall()
        return [{**dict(r), "source_cases": json.loads(r["source_cases"])} for r in rows]

    def _rank_cases(self, db: Any, query: str, case_id: str) -> list[Any]:
        if self._pg:
            return db.execute(
                "SELECT case_id, max(ts_rank(tsv, q)) AS score FROM case_text, to_tsquery('simple', ?) q "
                "WHERE tsv @@ q AND case_id<>? GROUP BY case_id ORDER BY score DESC LIMIT 50",
                (query, case_id),
            ).fetchall()
        return db.execute(
            "SELECT case_id, -min(rank) AS score FROM "
            "(SELECT case_id, rank FROM case_text WHERE case_text MATCH ?) "
            "WHERE case_id<>? GROUP BY case_id ORDER BY min(rank) LIMIT 50",
            (query, case_id),
        ).fetchall()

    def _rank_knowledge(self, db: Any, query: str) -> list[Any]:
        if self._pg:
            return db.execute(
                "SELECT knowledge_id, max(ts_rank(tsv, q)) AS score FROM knowledge_text, to_tsquery('simple', ?) q "
                "WHERE tsv @@ q GROUP BY knowledge_id ORDER BY score DESC LIMIT 20",
                (query,),
            ).fetchall()
        return db.execute(
            "SELECT knowledge_id, -rank AS score FROM knowledge_text WHERE knowledge_text MATCH ? "
            "ORDER BY rank LIMIT 20", (query,),
        ).fetchall()

    # -- recall (fulltext fallback; the graph adds temporal and relational context) --
    def recall(
        self, case_id: str | None = None, *, text: str | None = None, domain: str | None = None,
        limit: int = 5, snippet: int = 600,
    ) -> dict[str, Any]:
        """Recall for an existing case (``case_id``) or for free ``text``, optionally limited to one domain."""
        with self._lock:
            db = self._db
            if case_id is None:
                source_text = text or ""
            else:
                case = self._case_dict(db, self._case_row(db, case_id))
                domain = case["domain"]
                observations = db.execute(
                    "SELECT summary FROM observations WHERE case_id=? ORDER BY observed_at DESC LIMIT 20", (case_id,)
                ).fetchall()
                source_text = "\n".join([case["title"], case["description"], *(o["summary"] for o in observations)])
            query = (_tsquery if self._pg else _fts_query)(source_text)

            def cut(text: str | None) -> str | None:
                return text if text is None or len(text) <= snippet else text[:snippet] + "…"

            shared = [] if case_id is None else db.execute(
                "SELECT DISTINCT c.id, c.title, c.status, c.opened_at FROM cases c "
                "JOIN external_refs r ON r.case_id=c.id JOIN external_refs mine "
                "ON mine.system=r.system AND mine.object_type=r.object_type AND mine.object_id=r.object_id "
                "WHERE mine.case_id=? AND c.id<>? AND c.org=? AND c.status='open' ORDER BY c.opened_at DESC LIMIT ?",
                (case_id, case_id, self.org, limit),
            ).fetchall()
            ranked: list[sqlite3.Row] = []
            if query:
                ranked = self._rank_cases(db, query, case_id or "")
            similar: list[dict[str, Any]] = []
            open_related = [dict(r) | {"reason": "shares an external reference"} for r in shared]
            seen_open = {r["id"] for r in open_related}
            for hit in ranked:
                row = db.execute(
                    "SELECT * FROM cases WHERE id=? AND org=?", (hit["case_id"], self.org)
                ).fetchone()
                if row is None or domain not in (None, row["domain"]):
                    continue
                if row["status"] == "open":
                    if row["id"] not in seen_open and len(open_related) < limit:
                        open_related.append({"id": row["id"], "title": row["title"], "status": "open",
                                             "opened_at": row["opened_at"], "reason": "similar text", "score": hit["score"]})
                    continue
                similar.append({
                    "case_id": row["id"], "title": cut(row["title"]), "root_cause": cut(row["root_cause"]),
                    "resolution": cut(row["resolution"]), "verification": row["verification"],
                    "source": row["source"], "resolved_at": row["resolved_at"], "score": round(hit["score"], 3),
                })
            similar.sort(key=lambda s: (s["verification"] != "verified", -s["score"]))
            playbooks: list[dict[str, Any]] = []
            if query:
                for hit in self._rank_knowledge(db, query):
                    row = db.execute(
                        "SELECT * FROM knowledge WHERE id=? AND org=? AND status='approved'",
                        (hit["knowledge_id"], self.org),
                    ).fetchone()
                    if row is not None and domain in (None, row["domain"]) and len(playbooks) < limit:
                        playbooks.append({"knowledge_id": row["id"], "title": row["title"], "body": cut(row["body"]),
                                          "approved_by": row["approved_by"], "source_cases": json.loads(row["source_cases"]),
                                          "score": round(hit["score"], 3)})
            return {"open_related": open_related[:limit], "similar_resolved": similar[:limit], "playbooks": playbooks}

    def domains(self) -> list[str]:
        """Memory domains this org already has cases or knowledge in."""
        with self._lock:
            rows = self._db.execute(
                "SELECT domain FROM cases WHERE org=? UNION SELECT domain FROM knowledge WHERE org=?", (self.org, self.org)
            ).fetchall()
        return [r["domain"] for r in rows]

    def unapproved_knowledge_ids(self) -> list[str]:
        with self._lock:
            rows = self._db.execute("SELECT id FROM knowledge WHERE org=? AND status<>'approved'", (self.org,)).fetchall()
        return [r["id"] for r in rows]

    # -- outbox -------------------------------------------------------------------
    def pending_events(self, limit: int = 100) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM outbox WHERE projected_at IS NULL AND org=? ORDER BY seq LIMIT ?", (self.org, limit)
            ).fetchall()
        return [{**dict(r), "payload": json.loads(r["payload"])} for r in rows]

    def mark_projected(self, event_ids: list[str]) -> None:
        with self._tx() as db:
            db.executemany(
                "UPDATE outbox SET projected_at=? WHERE event_id=? AND org=?", [(now(), e, self.org) for e in event_ids]
            )

    def reset_projection(self) -> int:
        """Mark every event pending again, so a projector can rebuild an empty graph from the record."""
        with self._tx() as db:
            return db.execute(
                "UPDATE outbox SET projected_at=NULL WHERE projected_at IS NOT NULL AND org=?", (self.org,)
            ).rowcount
