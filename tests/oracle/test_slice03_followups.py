"""Oracle (slice 3) slice 2 follow-ups: honest prompt approval fields, build tools outside the
runtime dependencies of the front, and a bounded number of Postgres connections."""

from __future__ import annotations

import json
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import yaml

from genai_platform.domain.answers import Message
from genai_platform.infrastructure.local.conversations import PostgresConversationStore
from genai_platform.infrastructure.local.postgres import connect
from genai_platform.infrastructure.local.prompts import YamlPromptRegistry

ROOT = Path(__file__).resolve().parents[2]
MAX_CONNECTIONS = 4  # per adapter


def test_prompt_files_do_not_claim_an_approval_that_did_not_happen(tmp_path: Path) -> None:
    for path in sorted((ROOT / "prompts").glob("*.yaml")):
        for version in yaml.safe_load(path.read_text(encoding="utf-8"))["versions"]:
            assert "approved_by" not in version and "approved_on" not in version, (path.name, version["version"])
            if version["status"] == "approved":
                assert "CODEOWNERS" in version["approval"], (path.name, version["version"])
    (tmp_path / "x.yaml").write_text(
        "name: x\nversions:\n  - {version: 1.0.0, status: approved, variables: [q], system: s, template: '{q}'}\n",
        encoding="utf-8",
    )
    try:
        YamlPromptRegistry(tmp_path).get("x")
    except KeyError:
        pass
    else:
        raise AssertionError("a version marked approved without an approval record must not be served")


def test_build_tools_are_dev_dependencies_of_the_front() -> None:
    package = json.loads((ROOT / "apps/web/package.json").read_text(encoding="utf-8"))
    runtime, dev = package["dependencies"], package["devDependencies"]
    for name in ["tailwindcss", "@tailwindcss/vite", "shadcn", "tw-animate-css"]:
        assert name not in runtime and name in dev, name
    lock = json.loads((ROOT / "apps/web/package-lock.json").read_text(encoding="utf-8"))["packages"]
    lightning = [k for k in lock if k.split("node_modules/")[-1].startswith("lightningcss")]
    assert lightning and all(lock[k].get("dev") is True for k in lightning)


def test_postgres_connections_are_bounded(database_url: str) -> None:
    app = f"pooltest{uuid.uuid4().hex[:12]}"
    store = PostgresConversationStore(f"{database_url}?application_name={app}")
    threads = 4 * MAX_CONNECTIONS
    gate = threading.Barrier(threads + 1)

    def work(_: int) -> None:
        store.history("pool-test")
        gate.wait(timeout=30)

    probe = connect(database_url)
    try:
        with ThreadPoolExecutor(threads) as pool:
            futures = [pool.submit(work, n) for n in range(threads)]
            gate.wait(timeout=30)  # every worker has run a query and is still alive
            opened = probe.run("SELECT count(*) FROM pg_stat_activity WHERE application_name = :a", a=app)[0][0]
            for f in futures:
                f.result()
        assert 1 <= opened <= MAX_CONNECTIONS, opened
        store.append("pool-test", [Message("user", "still works after the burst")])
    finally:
        probe.run("DELETE FROM conversation_messages WHERE conversation_id = 'pool-test'")
        probe.close()
