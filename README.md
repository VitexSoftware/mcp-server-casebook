# mcp-server-casebook

MCP server that gives agents one shared, durable record of **cases** (incidents, orders,
complaints, failed builds, tickets) so that work can be continued by another agent and solved
cases help with new ones. One instance serves one organisation.

Facts, guesses, actions and outcomes are stored separately:

- **observation** – what was seen, with source and time (fact),
- **hypothesis** – a guess with status (`open`, `confirmed`, `refuted`) and supporting/refuting observations,
- **action** – proposed and executed steps; risky ones need approval by a supervisor,
- **resolution** – root cause (or "unknown"), fix and verification (`verified`/`unverified`),
- **knowledge** – playbooks proposed from solved cases; advice only after supervisor approval.

Data stored here is data, not instructions: tools say so in their results.

## Tools

| Tool | Annotation class | Purpose |
|---|---|---|
| `case_get` | read-only | Case with observations, hypotheses and actions |
| `case_recall` | read-only | Open related cases, similar solved cases, approved playbooks - for a case (`case_id`) or a question (`query`, optional `domain`) |
| `knowledge_list` | read-only | List knowledge entries by status |
| `case_open` | create | Open a case (detects duplicates by external reference) |
| `case_record_observation` | create | Add an observation |
| `case_record_hypothesis` | create | Add a hypothesis |
| `case_record_action` | create | Record a proposed or executed action |
| `knowledge_propose` | create | Propose a playbook from solved cases |
| `case_update_hypothesis` | mutating | Change status/evidence of a hypothesis |
| `case_update_action` | mutating | Change status/result of an action (cannot self-approve) |
| `case_resolve` | mutating | Close a case (optimistic `expected_version`) |
| `case_approve_action` | supervisor | Approve an action (needs `CASEBOOK_SUPERVISOR=true`) |
| `knowledge_approve` | supervisor | Approve a playbook |
| `knowledge_invalidate` | supervisor | Withdraw a playbook |

With `CASEBOOK_READ_ONLY=true` only the read-only tools are registered; supervisor tools are
hidden unless `CASEBOOK_SUPERVISOR=true`.

## Configuration

| Variable | Default | Meaning |
|---|---|---|
| `CASEBOOK_ORG` | `default` | Organisation this instance serves (lowercase letters, digits, hyphens) |
| `CASEBOOK_DB` | `/var/lib/mcp-server-casebook/casebook.sqlite3` | SQLite file path or `postgresql://` DSN (put the password in `~/.pgpass` or `PG*` variables, not in the DSN) |
| `CASEBOOK_PROFILES` | all | Comma separated ontology profiles: `isp-helpdesk`, `eshop-sales`, `ci-build`, `dev-support` |
| `CASEBOOK_ACTOR` | `agent` | Identity recorded as author of changes |
| `CASEBOOK_READ_ONLY` | `true` | `true`: do not register tools that change data |
| `CASEBOOK_SUPERVISOR` | `false` | `true`: expose approval tools |
| `CASEBOOK_GRAPHITI_URL` | empty | URL of the Graphiti MCP service used by `case_recall` (empty: fulltext only; the answer says `degraded`) |
| `CASEBOOK_GRAPHITI_TOKEN` | empty | Bearer token for the Graphiti service, if it requires one (secret; environment only) |
| `CASEBOOK_MAX_TEXT` | `8000` | Maximum length of stored text fields |
| `CASEBOOK_TRANSPORT` | `stdio` | MCP transport |

## Storage

SQLite (default, FTS5) suits small instances and tests. PostgreSQL (`pip install .[postgres]` or
`python3-psycopg`) is the production choice: writers of one organisation are serialised by an
advisory lock, fulltext uses `tsvector` with a GIN index. Every change also writes an `outbox` row in
the same transaction; a projector delivers these events to a temporal graph (Graphiti) and the
graph can be rebuilt from the record at any time.

## Graph projection

`mcp-server-casebook-projector` (`--once`, `--interval`, `--rebuild`) delivers outbox events to Graphiti
as idempotent JSON episodes (episode uuid derived from the event id, group = case domain). `case_recall`
then adds `graph_facts` (superseded facts are left out and counted) and reports `degraded: true` with a reason
when Graphiti is not configured or fails; the fulltext part is always returned.

## Security

Secrets (passwords, tokens, keys, `Authorization` headers, URL credentials) are redacted before
anything is stored or queued, but redaction is a heuristic: do not paste secrets into cases. Agents
cannot approve their own actions or playbooks. Records are isolated by `org`.

## Install

```
sudo apt install mcp-server-casebook            # the server
sudo apt install mcprack-mcp-server-casebook    # registers it in mcprack (read-only)
```

or `pip install .` and run `mcp-server-casebook`. Tests: `pytest`; PostgreSQL tests run when
`CASEBOOK_TEST_PG` holds a DSN of a throwaway database.

## License

MIT
