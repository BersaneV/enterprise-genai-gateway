"""SqlExecutor on the RDS Data API, signed in as a read-only database user (its secret ARN)."""

from __future__ import annotations

import re
from typing import Any

from botocore.exceptions import ClientError

from genai_platform.application.ports import SqlPermissionError

_FIELD = ("stringValue", "longValue", "doubleValue", "booleanValue", "isNull")


def _value(cell: dict[str, Any]) -> object:
    for key in _FIELD:
        if key in cell:
            return None if key == "isNull" else cell[key]
    return None


class RdsDataSqlExecutor:
    def __init__(self, client: Any, *, resource_arn: str, secret_arn: str, database: str) -> None:
        self._rds, self._arn, self._secret, self._db = client, resource_arn, secret_arn, database

    def query(self, sql: str, max_rows: int = 100) -> tuple[list[str], list[list[object]]]:
        try:
            out = self._rds.execute_statement(
                resourceArn=self._arn,
                secretArn=self._secret,
                database=self._db,
                sql=sql,
                includeResultMetadata=True,
            )
        except ClientError as error:
            message = error.response["Error"].get("Message", "")
            if code := re.search(r"SQLState: (42501|25006)", message):
                raise SqlPermissionError(message, code.group(1)) from error
            raise
        columns = [c["name"] for c in out.get("columnMetadata", [])]
        rows = [[_value(cell) for cell in record] for record in out.get("records", [])]
        return columns, rows[:max_rows]
