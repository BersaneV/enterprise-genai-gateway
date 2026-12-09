"""Oracle (slice 3) SqlExecutor contract: Postgres read-only role and RDS Data API (Stubber) return
columns and rows, and turn a permission failure of the database into SqlPermissionError."""

from __future__ import annotations

from collections.abc import Iterator

import boto3
import pytest
from botocore.stub import Stubber

from genai_platform.application.ports import SqlExecutor, SqlPermissionError
from genai_platform.infrastructure.aws.sql import RdsDataSqlExecutor
from genai_platform.infrastructure.local.sql import PostgresReadOnlyExecutor, reader_url

SELECT = "SELECT record_type, retention_period FROM retention_schedule WHERE record_type = 'Payroll records'"
DELETE = "DELETE FROM retention_schedule"
ARN = "arn:aws:rds:us-east-1:123456789012:cluster:genai"
SECRET = "arn:aws:secretsmanager:us-east-1:123456789012:secret:genai-reader-AbCdEf"


@pytest.fixture(params=["postgres", "rds-data"])
def executor(request: pytest.FixtureRequest) -> Iterator[SqlExecutor]:
    if request.param == "postgres":
        yield PostgresReadOnlyExecutor(reader_url(request.getfixturevalue("database_url")))
        return
    client = boto3.client("rds-data", region_name="us-east-1", aws_access_key_id="x", aws_secret_access_key="x")
    base = {"resourceArn": ARN, "secretArn": SECRET, "database": "genai", "includeResultMetadata": True}
    with Stubber(client) as stub:
        stub.add_response("execute_statement", {
            "columnMetadata": [{"name": "record_type"}, {"name": "retention_period"}],
            "records": [[{"stringValue": "Payroll records"}, {"stringValue": "6 years"}]],
        }, {**base, "sql": SELECT})  # fmt: skip
        stub.add_client_error("execute_statement", "DatabaseErrorException",
                              "ERROR: permission denied for table retention_schedule; SQLState: 42501",
                              400, expected_params={**base, "sql": DELETE})  # fmt: skip
        yield RdsDataSqlExecutor(client, resource_arn=ARN, secret_arn=SECRET, database="genai")
        stub.assert_no_pending_responses()


def test_select_returns_columns_and_rows(executor: SqlExecutor) -> None:
    columns, rows = executor.query(SELECT)
    assert columns == ["record_type", "retention_period"] and rows == [["Payroll records", "6 years"]]
    with pytest.raises(SqlPermissionError) as error:
        executor.query(DELETE)
    assert error.value.code == "42501"
