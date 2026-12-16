# Changelog

## 0.2.0 - 2026-12-16

- `case_recall` accepts free text (`query`, optionally `domain`) instead of `case_id`, so a
  question can be answered without opening a case.

## 0.1.0 - 2026-12-15

- Initial release: `case_open`, `case_get`, `case_record_observation`, `case_record_hypothesis`,
  `case_update_hypothesis`, `case_record_action`, `case_update_action`, `case_approve_action`,
  `case_resolve`, `case_recall`, `knowledge_propose`, `knowledge_list`, `knowledge_approve`,
  `knowledge_invalidate`.
- Storage: SQLite (default) or PostgreSQL (`CASEBOOK_DB=postgresql://…`).
