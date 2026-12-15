"""Thin PostgreSQL adapter giving psycopg the small subset of the sqlite3 API that ``Store`` uses.

SQL is written once with ``?`` placeholders; the adapter rewrites them (and ``INSERT OR IGNORE``) for PostgreSQL.
Rows come back as dicts. Transactions are explicit (``BEGIN``/``COMMIT``) over an autocommit connection.
"""

from __future__ import annotations

from typing import Any, Iterable, Sequence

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
    seq BIGSERIAL PRIMARY KEY, event_id TEXT NOT NULL UNIQUE, type TEXT NOT NULL,
    case_id TEXT, org TEXT NOT NULL, domain TEXT NOT NULL, payload TEXT NOT NULL,
    created_at TEXT NOT NULL, projected_at TEXT
);
CREATE INDEX IF NOT EXISTS outbox_pending ON outbox(projected_at, seq);
CREATE TABLE IF NOT EXISTS case_text (
    case_id TEXT NOT NULL, body TEXT NOT NULL,
    tsv tsvector GENERATED ALWAYS AS (to_tsvector('simple', body)) STORED
);
CREATE INDEX IF NOT EXISTS case_text_tsv ON case_text USING GIN(tsv);
CREATE TABLE IF NOT EXISTS knowledge_text (
    knowledge_id TEXT NOT NULL, body TEXT NOT NULL,
    tsv tsvector GENERATED ALWAYS AS (to_tsvector('simple', body)) STORED
);
CREATE INDEX IF NOT EXISTS knowledge_text_tsv ON knowledge_text USING GIN(tsv);
"""


def _translate(sql: str) -> str:
    if sql.lstrip().upper().startswith("INSERT OR IGNORE"):
        sql = sql.replace("INSERT OR IGNORE", "INSERT", 1).rstrip() + " ON CONFLICT DO NOTHING"
    return sql.replace("?", "%s")


class PgConnection:
    def __init__(self, dsn: str) -> None:
        import psycopg
        from psycopg.rows import dict_row

        self._conn = psycopg.connect(dsn, autocommit=True, row_factory=dict_row)
        for statement in SCHEMA.split(";\n"):
            if statement.strip():
                self._conn.execute(statement)

    def execute(self, sql: str, params: Sequence[Any] = ()):
        return self._conn.execute(_translate(sql), params)

    def executemany(self, sql: str, rows: Iterable[Sequence[Any]]) -> None:
        with self._conn.cursor() as cur:
            cur.executemany(_translate(sql), list(rows))

    def close(self) -> None:
        self._conn.close()
