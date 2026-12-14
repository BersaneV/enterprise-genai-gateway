"""Governance use cases: text-to-SQL over allowlisted tables (deterministic answers) and the data
retention job."""

from __future__ import annotations

import uuid
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, NoReturn

from genai_platform.application.ports import (
    AccessDeniedError,
    AuditLog,
    GuardrailEngine,
    LLMProvider,
    PromptRegistry,
    Purgeable,
    SqlExecutor,
    SqlPermissionError,
)
from genai_platform.application.structured import parse_json_object
from genai_platform.domain.agents import AccessPolicy
from genai_platform.domain.answers import Message
from genai_platform.domain.governance import AuditEvent
from genai_platform.domain.sql import UnsafeSqlError, check_select, tables_read

SQL_PROMPT = "text-to-sql"
SQL_SCHEMA: Mapping[str, Any] = {  # the model's structured output
    "type": "object",
    "required": ["sql"],
    "properties": {"sql": {"type": "string", "minLength": 1, "maxLength": 2000}},
    "additionalProperties": False,
}


@dataclass(frozen=True)
class SqlAnswer:
    id: str
    question: str  # as sent to the model (PII masked)
    sql: str
    columns: list[str]
    rows: list[list[object]]


class SqlRejectedError(ValueError):
    def __init__(self, reason: str, answer_id: str) -> None:
        super().__init__(reason)
        self.reason, self.answer_id = reason, answer_id


class AnswerWithSql:
    """Question -> SQL (governed prompt, JSON Schema) -> allowlist check -> read-only role."""

    def __init__(  # noqa: PLR0913 - ports plus the allowlist, keyword-only
        self,
        *,
        llm: LLMProvider,
        prompts: PromptRegistry,
        executor: SqlExecutor,
        guardrails: GuardrailEngine,
        audit: AuditLog | None = None,
        allowed_tables: Sequence[str],
        max_rows: int = 100,
        access: AccessPolicy | None = None,
    ) -> None:
        self._access = access
        self._llm, self._prompts, self._executor = llm, prompts, executor
        self._guard, self._audit, self._tables = guardrails, audit, tuple(allowed_tables)
        self._max_rows = max_rows

    def execute(
        self, question: str, *, roles: Collection[str] | None = None, subject: str = ""
    ) -> SqlAnswer:
        """`roles` (with an access policy) limits the answer to tables those roles may read: a
        statement that touches any other table is refused (AccessDeniedError) and audited."""
        answer_id = uuid.uuid4().hex
        checked = self._guard.check_input(question)
        if not checked.allowed:
            self._reject(answer_id, checked.text, checked.reason)
        template = self._prompts.get(SQL_PROMPT)
        prompt = template.render(question=checked.text, tables=", ".join(self._tables))
        raw = self._llm.complete(
            [Message("user", prompt)], system=template.system, max_tokens=256
        ).text
        payload = parse_json_object(raw)
        if errors := self._guard.validate(payload, SQL_SCHEMA):
            self._reject(answer_id, checked.text, f"model output breaks the schema: {errors[0]}")
        assert isinstance(payload, dict)  # noqa: S101 - guaranteed by the schema
        try:
            sql = check_select(str(payload["sql"]), self._tables)
            self._authorize(sql, roles, subject or answer_id, answer_id)
            columns, rows = self._executor.query(sql, self._max_rows)
        except UnsafeSqlError as error:
            self._reject(answer_id, checked.text, f"unsafe SQL: {error}", payload["sql"])
        except SqlPermissionError as error:
            self._reject(answer_id, checked.text, f"database refused ({error.code})", sql)
        if self._audit:
            detail = {
                "question": checked.text,
                "sql": sql,
                "rows": len(rows),
                "prompt": template.ref,
            }
            self._audit.record(AuditEvent("sql_query", answer_id, detail=detail))
        return SqlAnswer(answer_id, checked.text, sql, columns, rows)

    def _authorize(
        self, sql: str, roles: Collection[str] | None, subject: str, answer_id: str
    ) -> None:
        if self._access is None or roles is None:
            return
        for table in sorted(tables_read(sql)):
            if self._access.allows_table(roles, table):
                continue
            shown = ", ".join(sorted(roles)) or "(none)"
            message = f"table {table!r} is not available to role(s) {shown}"
            if self._audit:
                detail = {"kind": "table", "resource": table, "roles": sorted(roles),
                          "answer_id": answer_id}  # fmt: skip
                self._audit.record(AuditEvent("access_denied", subject, message, detail))
            raise AccessDeniedError(message, kind="table", resource=table)

    def _reject(self, answer_id: str, question: str, reason: str, sql: object = None) -> NoReturn:
        if self._audit:
            detail = {"question": question, "sql": sql}
            self._audit.record(AuditEvent("sql_rejected", answer_id, reason, detail))
        raise SqlRejectedError(reason, answer_id)


class ApplyRetention:
    """Purge what is older than each store's retention period (policy `retention_days`)."""

    def __init__(
        self,
        *,
        targets: Mapping[str, Purgeable],
        days: Mapping[str, int],
        audit: AuditLog | None = None,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._targets, self._days, self._audit, self._now = targets, days, audit, now

    def execute(self) -> dict[str, int]:
        now = self._now()
        purged = {
            name: target.purge(now - timedelta(days=self._days[name]))
            for name, target in self._targets.items()
        }
        if self._audit:
            detail = {"purged": purged, "days": {k: self._days[k] for k in self._targets}}
            self._audit.record(AuditEvent("retention", f"retention@{now.isoformat()}", "", detail))
        return purged
