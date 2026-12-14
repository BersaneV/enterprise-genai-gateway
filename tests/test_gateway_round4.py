from io import BytesIO
from pathlib import Path
from unittest.mock import Mock

import pytest
from botocore.exceptions import BotoCoreError
from doubles_agents import FakeRuntime, engine
from doubles_gateway import FakeClock, catalog_file, gateway_app
from fastapi.testclient import TestClient
from test_gateway_auth_routes import _plain_parts

from genai_platform.application.reviews import ReviewService
from genai_platform.composition.governance import access_policy
from genai_platform.domain.documents import DocumentMetadata, SourceDocument
from genai_platform.domain.models import CatalogError
from genai_platform.domain.sql import UnsafeSqlError, check_select, tables_read
from genai_platform.infrastructure.aws.appconfig import AppConfigCatalog
from genai_platform.infrastructure.local.catalog import FileModelCatalog
from genai_platform.presentation.api.app import create_app
from genai_platform.presentation.cli.security import QUESTION, SecurityCommands, demo


@pytest.mark.parametrize(
    ("user", "roles", "allowed"),
    [
        ("visitor", [], False),
        ("ana", [], False),
        ("other", ["employee"], False),
        ("ana", ["employee"], True),
        ("lea", ["compliance-analyst"], True),
    ],
)
def test_review_permissions(tmp_path: Path, user: str, roles: list[str], allowed: bool) -> None:
    api = gateway_app(tmp_path)
    service = ReviewService(
        runtime=FakeRuntime(), audit=api.audit, approvers=access_policy().approvers
    )
    answers, ingest = _plain_parts()
    client = TestClient(
        create_app(
            answers=answers, ingest=ingest, identity=api.identity, reviews=service, audit=api.audit
        )
    )
    client.headers.update(api.token(user, roles))
    review = service.run(service.create("q", requester="ana").id)
    url = f"/v1/reviews/{review.id}"
    pending = client.get("/v1/approvals").raise_for_status().json()
    assert [a["id"] for a in pending] == ([review.approvals[0].id] if allowed else [])
    assert client.get(url).status_code == (200 if allowed else 403)
    decision = client.post(
        f"/v1/approvals/{review.approvals[0].id}/decision",
        json={"decision": "approve", "decided_by": "x"},
    )
    assert decision.status_code == (202 if allowed else 403)
    assert client.post(url + "/cancel").status_code == (200 if allowed else 403)
    if not allowed:
        assert [e.kind for e in api.audit.find(user)] == ["access_denied"] * 3
        assert service.pending_approvals() == list(review.approvals)


@pytest.mark.parametrize("source", ["security_controls", "public.security_controls", "pg_class"])
def test_cte_reads(source: str) -> None:
    name = source.rsplit(".", maxsplit=1)[-1]
    sql = (
        f"WITH {name} AS (SELECT * FROM {source}) "  # noqa: S608 - parser input only
        f"SELECT * FROM {name} JOIN retention_schedule ON true"
    )
    assert name in tables_read(sql)
    with pytest.raises(UnsafeSqlError):
        check_select(sql, ["retention_schedule"])


@pytest.mark.parametrize("separator", [".", " . "])
def test_qualified_table_after_cte(separator: str) -> None:
    sql = "WITH pg_class AS (SELECT * FROM retention_schedule) SELECT * FROM public.pg_class"
    sql = sql.replace(".", separator)
    assert "pg_class" in tables_read(sql)


@pytest.mark.parametrize("tag", ["!!bool foo", '!!float ""', '!!int ""', "!!timestamp abc"])
def test_tags(tmp_path: Path, tag: str) -> None:
    path = catalog_file(tmp_path / "models.yaml")
    local = FileModelCatalog(path)
    old = local.current()
    client = Mock()
    client.start_configuration_session.return_value = {"InitialConfigurationToken": "first"}
    client.get_latest_configuration.side_effect = [
        {"NextPollConfigurationToken": "next", "Configuration": BytesIO(data)}
        for data in (path.read_bytes(), tag.encode())
    ]
    remote = AppConfigCatalog(client, application="a", environment="e", profile="p", poll_seconds=0)
    assert remote.current() == old
    path.write_text(tag)
    assert local.current() == remote.current() == old
    with pytest.raises(CatalogError):
        FileModelCatalog(path)


@pytest.mark.parametrize(
    "section",
    [
        {"limits": {"tokens": {"amount": 1, "window_seconds": 10**400}}},
        {"resilience": {"backoff_base_ms": 1e300, "backoff_cap_ms": 1e300}},
    ],
)
def test_bounds(tmp_path: Path, section: dict[str, dict[str, object]]) -> None:
    with pytest.raises(CatalogError):
        FileModelCatalog(catalog_file(tmp_path / "models.yaml", **section))


def test_poll(tmp_path: Path) -> None:
    client = Mock()
    clock = FakeClock()
    client.start_configuration_session.side_effect = [
        {"InitialConfigurationToken": t} for t in ("one", "two")
    ]
    data = catalog_file(tmp_path / "models.yaml").read_bytes()
    client.get_latest_configuration.side_effect = [
        {"NextPollConfigurationToken": "used", "Configuration": BytesIO(data)},
        BotoCoreError(),
        {
            "NextPollConfigurationToken": "new",
            "Configuration": BytesIO(data.replace(b"1.0.0", b"2.0.0")),
        },
    ]
    remote = AppConfigCatalog(
        client, application="a", environment="e", profile="p", clock=clock.now
    )
    old = remote.current()
    clock.advance(30)
    assert remote.current() == old
    clock.advance(30)
    assert remote.current().version == "2.0.0"
    client.get_latest_configuration.assert_called_with(ConfigurationToken="two")


def test_security_demo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    api = gateway_app(tmp_path)
    answers, ingest = _plain_parts()
    guard = engine()
    for part in (answers, ingest):
        monkeypatch.setattr(part, "_guard", guard)
        monkeypatch.setattr(part, "_audit", api.audit)
    ingest.execute(
        SourceDocument(
            "policy.md", QUESTION.encode(), DocumentMetadata("Larkspur", "identity", "1")
        )
    )
    app = create_app(
        answers=answers,
        ingest=ingest,
        audit=api.audit,
        identity=api.identity,
        issuer=api.identity,
        dev_users={"caio": ["compliance-analyst"]},
    )
    assert demo(SecurityCommands(Mock(), lambda: app, Mock(), "scripted"), tmp_path) == 0
