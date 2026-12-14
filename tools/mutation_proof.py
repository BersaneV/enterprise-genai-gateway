# ruff: noqa: E501 - the mutation table reads best one rule per line
"""Proves that the oracles bite: each rule is switched off in turn (a text mutation of the source)
and the tests that guard it must go red. The file is restored afterwards, whatever happens.
Slice 4 rules first, then the slice 4 review residues, the slice 5a gateway rules and the slice 5b
cost and cache rules.

    uv run python tools/mutation_proof.py            # all mutations, writes evals/reports/slice-05b/
    uv run python tools/mutation_proof.py sql        # only the mutations whose name contains "sql"

Exit code 1 if any mutation survives or a run is inconclusive.
"""

from __future__ import annotations

import json
import os
import shlex
import signal
import subprocess
import sys
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
# The same defaults as the Makefile: the Postgres tests must run, not skip.
ENVIRONMENT = {
    "DATABASE_URL": "postgresql://genai:local-dev-only@127.0.0.1:5432/genai",
    "ENV": "local",
    **os.environ,
}
REPORT = ROOT / "evals" / "reports" / "slice-05b"
SRC = "src/genai_platform"
ORACLE = "tests/oracle"
SQL = f"{ORACLE}/test_sql_session_state.py"
LOGIC = f"{ORACLE}/test_agent_logic.py"
RUNTIME = f"{ORACLE}/test_agent_runtime.py"
MCP = f"{ORACLE}/test_mcp_protocol.py"
LEGACY = f"{ORACLE}/test_legacy_integration.py"
API = f"{ORACLE}/test_reviews_api.py"
RESILIENCE = f"{ORACLE}/test_gateway_resilience.py"
GATEWAY_API = f"{ORACLE}/test_gateway_api.py"
GW = "tests/test_gateway_"
RF = f"{GW}review_fixes.py"
TOKENS = f"{ORACLE}/test_token_efficiency.py"
CACHING = f"{ORACLE}/test_answer_caching.py"
BATCH = f"{ORACLE}/test_batch_and_concurrency.py"
BEDROCK_CACHE = f"{ORACLE}/test_prompt_caching.py"
COST = "tests/test_cost_guards.py"
CACHE_CONTRACT = "tests/contract/test_answer_cache_contract.py"
RAG = f"{SRC}/application/rag.py"
CACHER = f"{SRC}/application/caching.py"
APP = f"{SRC}/presentation/api/app.py"
ANSWERS = f"{SRC}/domain/answers.py"


@dataclass(frozen=True)
class Mutation:
    name: str
    file: str
    old: str
    new: str
    tests: str  # pytest arguments
    web: bool = False


MUTATIONS = [
    Mutation(
        "r4: review ownership",
        f"{SRC}/application/reviews.py",
        "bool(who.roles) and who.subject == review.requester",
        "bool(who.roles)",
        "tests/test_gateway_round4.py -k review_permissions",
    ),
    Mutation(
        "r4: approval filter",
        f"{SRC}/application/reviews.py",
        "if self._allowed(r, who)",
        "if True",
        "tests/test_gateway_round4.py -k review_permissions",
    ),
    Mutation(
        "r4: approval claim",
        f"{SRC}/application/reviews.py",
        "self._authorize(review, who)\n                    if approval.status",
        "if approval.status",
        "tests/test_gateway_round4.py -k review_permissions",
    ),
    Mutation(
        "r4: cte visibility",
        f"{SRC}/domain/sql.py",
        "ref.start() < visible.get(name, len(scan))",
        'name.split(".")[-1] not in visible',
        "tests/test_gateway_round4.py -k cte",
    ),
    Mutation(
        "r4: local tags",
        f"{SRC}/infrastructure/local/catalog.py",
        "except Exception as error:",
        "except yaml.YAMLError as error:",
        "tests/test_gateway_round4.py -k tags",
    ),
    Mutation(
        "r4: window bound",
        f"{SRC}/domain/models.py",
        "window > MAX_WINDOW_SECONDS",
        "False",
        "tests/test_gateway_round4.py -k bounds",
    ),
    Mutation(
        "r4: backoff bound",
        f"{SRC}/domain/models.py",
        "> MAX_WAIT_MS",
        "< 0",
        "tests/test_gateway_round4.py -k bounds",
    ),
    Mutation(
        "r4: poll recovery",
        f"{SRC}/infrastructure/aws/appconfig.py",
        "token, self._token = self._token, None",
        "token = self._token",
        "tests/test_gateway_round4.py -k poll",
    ),
    Mutation(
        "r4: web load",
        "tools/mutation_proof.py",
        "if mutation.web " + "and any(",
        "if False and any(",
        "tests/test_mutation_proof.py -k web_runner",
    ),
    Mutation(
        "r4: demo login",
        f"{SRC}/presentation/cli/security.py",
        'client.headers["Authorization"]',
        'client.headers["Ignored"]',
        "tests/test_gateway_round4.py -k security_demo",
    ),
    Mutation(
        "sql: function allowlist off",
        f"{SRC}/domain/sql.py",
        "if name not in _NOT_CALLS and name not in SAFE_FUNCTIONS:",
        "if False:",
        f"{SQL} -k functions_that_change",
    ),
    Mutation(
        "sql: connection not reset",
        f"{SRC}/infrastructure/local/sql.py",
        '        db.run("DISCARD ALL")',
        "        pass",
        f"{SQL} -k 'comes_back_clean or advisory_locks'",
    ),
    Mutation(
        "env: unset ENV counts as local (executor)",
        f"{SRC}/infrastructure/local/sql.py",
        'os.environ.get("ENV") != "local"',
        "False",
        f"{SQL} -k default_reader_password",
    ),
    Mutation(
        "env: unset ENV counts as local (migration)",
        "db/migrations/versions/0003_governance.py",
        'os.environ.get("ENV") != "local"',
        "False",
        f"{SQL} -k migration_refuses",
    ),
    Mutation(
        "mcp: create_ticket ignores the approval token",
        f"{SRC}/presentation/mcp/enterprise_tools.py",
        'if not verify_approval_token(approval_secret, approval_token, "create_ticket", arguments):',
        "if False:",
        f"{MCP} -k 'refuses_to_run or covers_exactly'",
    ),
    Mutation(
        "mcp: docs-search not stateless",
        f"{SRC}/presentation/mcp/__init__.py",
        "stateless_http=True",
        "stateless_http=False",
        "tests/test_mcp_stateless.py",
    ),
    Mutation(
        "gate: input guardrail off",
        f"{SRC}/application/agents.py",
        "                if not checked.allowed:\n                    return self._blocked(",
        "                if False:\n                    return self._blocked(",
        f"{LOGIC} -k 'injection_in_the_arguments' {RUNTIME} -k injected_tool_call",
    ),
    Mutation(
        "gate: tool output guardrail off",
        f"{SRC}/application/agents.py",
        "if ok and tool not in self._internal:",
        "if False:",
        f"{LOGIC} -k poisoned_tool_result",
    ),
    Mutation(
        "gate: model-supplied approval token kept",
        f"{SRC}/application/agents.py",
        "            if key == APPROVAL_FIELD:\n                continue  # a model cannot present its own approval\n",
        "",
        f"{RUNTIME} -k forged",
    ),
    Mutation(
        "search: RBAC off",
        f"{SRC}/application/agents.py",
        'if not self._access.allows_any(role.split(","), domain):',
        "if False:",
        f"{LOGIC} -k 'only_what_the_role' {MCP} -k filtered_by_role",
    ),
    Mutation(
        "ensemble: tie goes to the least severe",
        f"{SRC}/domain/agents.py",
        "key=_SEVERITY.__getitem__",
        "key=lambda lb: -_SEVERITY[lb]",
        f"{LOGIC} -k tie",
    ),
    Mutation(
        "chain: no conditional branch",
        f"{SRC}/application/agents.py",
        "lambda _out: branch",
        'lambda _out: "ticket"',
        f"{LOGIC} -k deviates",
    ),
    Mutation(
        "runtime: no human pause",
        f"{SRC}/infrastructure/strands_runtime.py",
        'answer = event.interrupt("approval", reason=reason)',
        'answer = {"approved": True}',
        f"{RUNTIME} -k 'expected_tools or contract_approval'",
    ),
    Mutation(
        "runtime: a denial does not end the run",
        f"{SRC}/infrastructure/strands_runtime.py",
        "            run.signal.set()  # a denial ends",
        "            pass  # a denial ends",
        f"{RUNTIME} -k denying",
    ),
    Mutation(
        "limit: turns ignored",
        f"{SRC}/infrastructure/strands_runtime.py",
        '"turns": limits.turns',
        '"turns": 10**6',
        f"{RUNTIME} -k turn_limit",
    ),
    Mutation(
        "limit: tokens ignored",
        f"{SRC}/infrastructure/strands_runtime.py",
        '"total_tokens": limits.total_tokens',
        '"total_tokens": 10**9',
        f"{RUNTIME} -k token_limit",
    ),
    Mutation(
        "limit: timer never starts",
        f"{SRC}/infrastructure/strands_runtime.py",
        "                timer.start()",
        "                pass",
        f"{RUNTIME} -k time_limit_stops_a_run",
    ),
    Mutation(
        "limit: graph node limit ignored",
        f"{SRC}/infrastructure/strands_runtime.py",
        "builder.set_max_node_executions(limits.nodes)",
        "pass",
        f"{RUNTIME} -k node_limit",
    ),
    Mutation(
        "limit: graph time limit ignored",
        f"{SRC}/infrastructure/strands_runtime.py",
        "builder.set_execution_timeout(limits.timeout_seconds)",
        "pass",
        f"{RUNTIME} -k time_limit_stops_the_graph",
    ),
    Mutation(
        "limit: swarm handoff limit ignored",
        f"{SRC}/infrastructure/strands_runtime.py",
        "max_handoffs=limits.handoffs",
        "max_handoffs=10**6",
        f"{RUNTIME} -k handoff_limit",
    ),
    Mutation(
        "cancel: agents are not cancelled",
        f"{SRC}/infrastructure/strands_runtime.py",
        "        run.signal.set()\n        for agent in list(run.agents.values()):\n            agent.cancel()\n        if not run.executing",
        "        if not run.executing",
        "tests/test_agent_cancel.py",
    ),
    Mutation(
        "graph: the writer always runs",
        f"{SRC}/infrastructure/strands_runtime.py",
        "is not Label.COMPLIANT",
        "is not None",
        f"{RUNTIME} -k graph_runs_the_pipeline",
    ),
    Mutation(
        "memory: no session manager",
        f"{SRC}/infrastructure/strands_runtime.py",
        'extra["session_manager"] = self._sessions(task.session_id)',
        "pass",
        f"{RUNTIME} -k session_remembers",
    ),
    Mutation(
        "legacy: no idempotency key",
        f"{SRC}/infrastructure/legacy.py",
        '"Idempotency-Key": idempotency_key',
        '"X-Unused": idempotency_key',
        f"{LEGACY} -k 'never_duplicates or exactly_once or once_per'",
    ),
    Mutation(
        "legacy: no retry",
        f"{SRC}/infrastructure/legacy.py",
        "for attempt in range(1, self._attempts + 1):",
        "for attempt in range(1, 2):",
        f"{LEGACY} -k 'transient or recovers'",
    ),
    Mutation(
        "reviews: an approval can be decided twice",
        f"{SRC}/application/reviews.py",
        'if approval.status != "pending":',
        "if False:",
        f"{LOGIC} -k decided_exactly_once",
    ),
    Mutation(
        "api: webhook signature not checked",
        f"{SRC}/presentation/api/app.py",
        "        if not verify_webhook_signature(",
        "        if False and not verify_webhook_signature(",
        f"{API} -k webhooks_need",
    ),
    Mutation(
        "cancel: a review cancelled before it began still runs (service)",
        f"{SRC}/application/reviews.py",
        "        if review.status is RunStatus.CANCELLED:\n            self._runtime.close(review_id)  # start() will never come: drop the runtime's marker\n            return review  # cancelled before it began: nothing may run\n",
        "",
        "tests/test_cancel_before_start.py -k service_does_not_run",
    ),
    Mutation(
        "cancel: a run cancelled before start still executes (runtime)",
        f"{SRC}/infrastructure/strands_runtime.py",
        "self._precancelled.add(run_id)  # not started yet: start() will refuse it",
        "pass",
        "tests/test_cancel_before_start.py",
    ),
    Mutation(
        "secrets: an unset ENV yields the development secret",
        f"{SRC}/composition/agents.py",
        'if env != "local" or os.environ.get("ENV") != "local":',
        'if env != "local":',
        "tests/test_secrets_need_explicit_env.py",
    ),
    Mutation(
        "gate: short values skip the PII mask",
        f"{SRC}/application/agents.py",
        "clean[key] = self._guard.redact(value)  # too short to carry an instruction, not PII",
        "clean[key] = value",
        "tests/test_gate_short_values.py",
    ),
    Mutation(
        "api: limits a mode ignores are accepted",
        f"{SRC}/presentation/api/schemas.py",
        "unused = self.limits.model_fields_set - ENFORCED[self.mode]",
        "unused: set[str] = set()",
        "tests/test_review_limits_api.py",
    ),
    Mutation(
        "sql: comma joins accepted",
        f"{SRC}/domain/sql.py",
        "    if _has_comma_join(scan):",
        "    if False:",
        "tests/test_sql_comma_join.py",
    ),
    Mutation(
        "aws: every S3 session shares one id",
        f"{SRC}/infrastructure/aws/agents.py",
        "session_id=session_id, bucket=bucket",
        'session_id="shared", bucket=bucket',
        "tests/test_s3_sessions.py",
    ),
    Mutation(
        "cancel: a cancel during build leaves the MCP clients open",
        f"{SRC}/infrastructure/strands_runtime.py",
        "        if early:\n            _stop(run.clients)\n",
        "        if early:\n",
        "tests/test_cancel_during_build.py -k during_build",
    ),
    Mutation(
        "cancel: a start that never comes leaves its marker (service)",
        f"{SRC}/application/reviews.py",
        "            self._runtime.close(review_id)  # start() will never come: drop the runtime's marker\n",
        "",
        "tests/test_cancel_during_build.py -k leaves_no_marker",
    ),
    Mutation(
        "cancel: close keeps the marker (runtime)",
        f"{SRC}/infrastructure/strands_runtime.py",
        "            self._precancelled.discard(run_id)  # a start() that will not come needs no marker\n",
        "",
        "tests/test_cancel_during_build.py -k leaves_no_marker",
    ),
    Mutation(
        "cancel: a finished review is cancelled in the runtime",
        f"{SRC}/application/reviews.py",
        "        if review.status in {RunStatus.RUNNING, RunStatus.AWAITING_APPROVAL}:\n            self._runtime.cancel(review_id)",
        "        if True:\n            self._runtime.cancel(review_id)",
        "tests/test_cancel_during_build.py -k finished_review",
    ),
    Mutation(
        "cancel: a failure overwrites a cancel that raced it",
        f"{SRC}/application/reviews.py",
        "                if current.status is RunStatus.CANCELLED:\n                    return current  # a cancel that raced the failure stands\n",
        "",
        "tests/test_cancel_during_build.py -k overwritten",
    ),
    Mutation(
        "sql: a join grouped in parentheses hides its first table",
        f"{SRC}/domain/sql.py",
        r'r"\b(?:from|join)\b\s*((?:\(\s*)*)([A-Za-z_][\w.]*)"',
        r'r"\b(?:from|join)\b\s*((?:\(\s*){0})([A-Za-z_][\w.]*)"',
        "tests/test_sql_allowlist_holes.py",
    ),
    Mutation(
        "sql: a table of another schema is read as the allowed one",
        f"{SRC}/domain/sql.py",
        'found.add(name.removeprefix("public."))',
        'found.add(name.split(".")[-1])',
        "tests/test_gateway_round5.py",
    ),
    Mutation(
        "sql: non-ascii accepted outside literals",
        f"{SRC}/domain/sql.py",
        "not scan.isascii() or ",
        "",
        "tests/test_gateway_round5.py",
    ),
    Mutation(
        "sql: backslash accepted inside a literal",
        f"{SRC}/domain/sql.py",
        'if "\\\\" in statement or any(',
        "if any(",
        "tests/test_gateway_round5.py",
    ),
    Mutation(
        "catalog: a failed AppConfig body read keeps the consumed session",
        f"{SRC}/infrastructure/aws/appconfig.py",
        'body = out["Configuration"].read()',
        'self._token = "next"; body = out["Configuration"].read()',
        "tests/test_gateway_round5.py",
    ),
    Mutation(
        "sql: the TABLE shorthand is not read as a table",
        f"{SRC}/domain/sql.py",
        "for pattern in (_TABLE_SHORTHAND, _TABLE):",
        "for pattern in (_TABLE,):",
        "tests/test_sql_allowlist_holes.py",
    ),
    Mutation(
        "sql: the syntax FROM of trim/extract may span a closing parenthesis",
        f"{SRC}/domain/sql.py",
        r"\(([^()]*?)\bfrom\b",
        r"\((.*?)\bfrom\b",
        "tests/test_sql_allowlist_holes.py",
    ),
    # --- slice 5a: the gateway ---
    Mutation(
        "round3: cost ignores latency on ties",
        f"{SRC}/application/routing.py",
        "(price(n), measured[n].latency_ms)",
        "(price(n), 0)",
        f"{GW}units.py -k equal_cost",
    ),
    Mutation(
        "round3: jitter ignores attempt",
        f"{SRC}/domain/resilience.py",
        'f"{seed}:{attempt}"',
        'f"{seed}:0"',
        f"{GW}units.py -k jitter_changes",
    ),
    Mutation(
        "round3: planning fallback attributed to answer",
        "apps/web/src/components/Turn.tsx",
        "model !== route.selected && ",
        "",
        "Gateway.test",
        web=True,
    ),
    Mutation(
        "breaker: never opens",
        f"{SRC}/domain/resilience.py",
        "            if self._failures >= self._threshold:",
        "            if False:",
        f"{RESILIENCE} -k 'breaker'",
    ),
    Mutation(
        "breaker: half-open lets every call through",
        f"{SRC}/domain/resilience.py",
        "            if self._probe_since is None or now - self._probe_since >= self._reset:",
        "            if True:",
        f"{RESILIENCE} -k 'breaker'",
    ),
    Mutation(
        "backoff: not exponential",
        f"{SRC}/domain/resilience.py",
        "    ceiling = min(cap, base * 2 ** min(attempt, _MAX_DOUBLINGS))",
        "    ceiling = min(cap, base)",
        f"{RESILIENCE} -k 'backoff'",
    ),
    Mutation(
        "backoff: no jitter",
        f"{SRC}/domain/resilience.py",
        "    return float(ceiling * (1 - jitter * unit))",
        "    return float(ceiling)",
        f"{RESILIENCE} -k 'backoff'",
    ),
    Mutation(
        "gateway: no deadline on a model call",
        f"{SRC}/application/gateway.py",
        "            return future.result(cfg.call_timeout_ms / 1000)",
        "            return future.result()",
        f"{RESILIENCE} -k stalled",
    ),
    Mutation(
        "gateway: an open breaker is still called",
        f"{SRC}/application/gateway.py",
        "            if not breaker.allow():",
        "            if False:",
        f"{RESILIENCE} -k 'stops_calling'",
    ),
    Mutation(
        "gateway: retries do not wait",
        f"{SRC}/application/gateway.py",
        "                if attempt:",
        "                if False:",
        f"{RESILIENCE} -k 'backoff'",
    ),
    Mutation(
        "gateway: a fallback may be a model the role may not use",
        f"{SRC}/application/routing.py",
        "if m in request.allowed and m != selected)",
        "if m != selected)",
        f"{RESILIENCE} -k 'never_a_model'",
    ),
    Mutation(
        "gateway: the token quota is not enforced",
        f"{SRC}/application/gateway.py",
        "        if before >= limit.amount:",
        "        if False:",
        f"{GATEWAY_API} -k token_quota",
    ),
    Mutation(
        "gateway: the rate limit is not enforced",
        f"{SRC}/application/gateway.py",
        "        if count > limit.amount:",
        "        if False:",
        f"{GATEWAY_API} -k rate_limit",
    ),
    Mutation(
        "rbac: any model may be named",
        f"{SRC}/application/gateway.py",
        "            if model not in allowed:",
        "            if False:",
        f"{GATEWAY_API} -k 'model_the_role'",
    ),
    Mutation(
        "rbac: a document the role may not read is served",
        f"{SRC}/application/rag.py",
        "            if denied:",
        "            if False:",
        f"{GATEWAY_API} -k 'document'",
    ),
    Mutation(
        "rbac: passages are not filtered by role",
        f"{SRC}/application/rag.py",
        '        allowed = [h for h in hits if self._access.allows_any(roles, h.metadata.get("domain", ""))]',
        "        allowed = list(hits)",
        f"{GATEWAY_API} -k 'passage'",
    ),
    Mutation(
        "rbac: an unmapped table is readable",
        f"{SRC}/domain/agents.py",
        "        return domain is not None and self.allows_any(roles, domain)",
        "        return domain is None or self.allows_any(roles, domain)",
        f"{GW}sql_rbac.py::test_a_table_the_policy_does_not_map_to_a_domain_is_refused_for_everyone",
    ),
    Mutation(
        "rbac: text-to-SQL ignores the role",
        f"{SRC}/application/governance.py",
        "            self._authorize(sql, roles, subject or answer_id, answer_id)",
        "            pass",
        f"{GW}sql_rbac.py",
    ),
    Mutation(
        "rbac: the tools server trusts every caller as an analyst",
        f"{SRC}/presentation/mcp/enterprise_tools.py",
        "            role = request.headers.get(ROLE_HEADER, DEFAULT_ROLE) if request else DEFAULT_ROLE",
        '            role = "compliance-analyst"',
        f"{GW}sql_rbac.py -k mcp_tool",
    ),
    Mutation(
        "rbac: the runtime stops sending its role to the tools server",
        f"{SRC}/infrastructure/strands_runtime.py",
        "            MCPClient(url=self._tools_url, headers={ROLE_HEADER: role}),",
        "            MCPClient(url=self._tools_url),",
        f"{GW}sql_rbac.py -k runtime_sends",
    ),
    Mutation(
        "routing: content routing never picks the large model",
        f"{SRC}/application/routing.py",
        "        complex_ = score >= cfg.complexity_threshold",
        "        complex_ = False",
        f"{GATEWAY_API} -k routing_by_content",
    ),
    Mutation(
        "routing: metric routing keeps a model that mostly fails",
        f"{SRC}/application/routing.py",
        "            and m.error_rate <= cfg.max_error_rate",
        "            and True",
        f"{GATEWAY_API} -k routing_by_metric",
    ),
    Mutation(
        "routing: the answer hides how the model was chosen",
        f"{SRC}/application/rag.py",
        '                detail["route"] = asdict(llm.info())',
        "                pass",
        f"{GW}units.py -k audit_record",
    ),
    Mutation(
        "catalog: an edited file is not picked up",
        f"{SRC}/infrastructure/local/catalog.py",
        "                if hashlib.sha256(raw).hexdigest() != self._digest:",
        "                if False:",
        f"{GATEWAY_API} -k 'editing_the_catalog'",
    ),
    Mutation(
        "catalog: a broken file replaces the last good catalog",
        f"{SRC}/infrastructure/local/catalog.py",
        "            except (OSError, CatalogError) as error:",
        "            except OSError as error:",
        f"{GATEWAY_API} -k 'broken_catalog'",
    ),
    Mutation(
        "catalog: AppConfig failures drop the last good catalog",
        f"{SRC}/infrastructure/aws/appconfig.py",
        "                except Exception as error:  # any failure keeps the last valid catalog",
        "                except CatalogError as error:",
        f"{GW}aws_adapters.py -k 'appconfig or invalid_version'",
    ),
    Mutation(
        "auth: the bearer token is not required",
        f"{SRC}/presentation/api/app.py",
        "    if identity is not None:\n        app.add_middleware(_Authenticate, identity=identity)",
        "    if False:\n        app.add_middleware(_Authenticate, identity=identity)",
        f"{GW}auth_routes.py -k without_a_token",
    ),
    Mutation(
        "auth: an expired token is accepted",
        f"{SRC}/infrastructure/local/identity.py",
        '        if claims["exp"] <= self._clock():',
        "        if False:",
        f"{GATEWAY_API} -k expired",
    ),
    Mutation(
        "auth: the audience is not checked",
        f"{SRC}/infrastructure/local/identity.py",
        '                    "verify_nbf": False,',
        '                    "verify_nbf": False,\n                    "verify_aud": False,',
        f"{GATEWAY_API} -k bad_tokens",
    ),
    Mutation(
        "auth: Cognito tokens of another app client are accepted",
        f"{SRC}/infrastructure/aws/identity.py",
        "        if audience != self._client_id:",
        "        if False:",
        f"{GW}aws_adapters.py -k 'audience or another_pool'",
    ),
    Mutation(
        "auth: Cognito accepts any signing algorithm",
        f"{SRC}/infrastructure/aws/identity.py",
        '            if header.get("alg") != "RS256" or not header.get("kid"):',
        "            if False:",
        f"{GW}aws_adapters.py -k hmac",
    ),
    Mutation(
        "quota: DynamoDB counters overwrite instead of adding",
        f"{SRC}/infrastructure/aws/quota.py",
        'UpdateExpression="ADD #total :a SET #expires = :e"',
        'UpdateExpression="SET #total = :a, #expires = :e"',
        f"{GW}aws_adapters.py -k quota_stores_count",
    ),
    Mutation(
        "bedrock: no cross-Region inference profile",
        f"{SRC}/infrastructure/aws/bedrock.py",
        "            target = inference_profile_id(model, self._prefix) if self._prefix else model",
        "            target = model",
        f"{GW}aws_adapters.py -k inference_profile_on_the_wire",
    ),
    Mutation(
        "web: a refusal invites a retry",
        "apps/web/src/components/Turn.tsx",
        "turn.errorStatus === 401 || turn.errorStatus === 403 || turn.errorStatus === 429 ? '' : ' Try again.'",
        "false ? '' : ' Try again.'",
        "Gateway",
        web=True,
    ),
    Mutation(
        "web: the model used is not shown",
        "apps/web/src/components/Turn.tsx",
        "<ModelLine model={turn.model} route={turn.route} usage={turn.usage} />",
        "null",
        "Gateway",
        web=True,
    ),
    Mutation(
        "r4: web attributes fixed replies to a model",
        "apps/web/src/components/Turn.tsx",
        "!turn.blocked && !turn.clarification && turn.grounded &&",
        "true &&",
        "Gateway",
        web=True,
    ),
    Mutation(
        "web: no sign-in retry after the first 401",
        "apps/web/src/lib/auth.ts",
        "  if (!(await login(session?.user ?? DEFAULT_USER))) return first",
        "  return first",
        "Gateway",
        web=True,
    ),
    # --- slice 5a, round 1 of the independent review ---
    Mutation(
        "env: the dev login exists whenever the env argument is local",
        f"{SRC}/composition/gateway.py",
        '    local_login = env == "local" and os.environ.get("ENV") == "local"',
        '    local_login = env == "local"',
        f"{RF} -k dev_login",
    ),
    Mutation(
        "quota: parallel requests all pass on a stale total",
        f"{SRC}/application/gateway.py",
        "        if before >= limit.amount:",
        "        if False:",
        f"{RF} -k 'parallel or exactly_spent'",
    ),
    Mutation(
        "quota: a quota that is exactly spent still admits a request",
        f"{SRC}/application/gateway.py",
        "        if before >= limit.amount:",
        "        if before > limit.amount:",
        f"{RF} -k exactly_spent",
    ),
    Mutation(
        "quota: a refused reservation is not rolled back",
        f"{SRC}/application/gateway.py",
        "            self._quota.add(key, -amount, window_seconds=limit.window_seconds, now=now)",
        "            pass",
        f"{RF} -k parallel",
    ),
    Mutation(
        "quota: the unused reservation is never released",
        f"{SRC}/application/gateway.py",
        "        if limit is not None and call.reserved > 0:",
        "        if False:",
        f"{RF} -k 'releases or parallel'",
    ),
    Mutation(
        "quota: usage is not taken off the reservation it is billed against",
        f"{SRC}/application/gateway.py",
        "        call.reserved -= absorbed",
        "        pass",
        f"{RF} -k 'parallel or overrun'",
    ),
    Mutation(
        "stream: a stream closed by the client is not billed or measured",
        f"{SRC}/application/gateway.py",
        "        finally:\n            # also when the client closes the stream early",
        "        else:\n            # also when the client closes the stream early",
        f"{RF} -k closed_by_the_client",
    ),
    Mutation(
        "stream: a document refusal is an error event inside a 200 stream",
        f"{SRC}/presentation/api/app.py",
        "        first = next(events)",
        "        first = PlanEvent(None)",
        f"{GW}auth_routes.py -k same_403",
    ),
    Mutation(
        "jwks: the ttl does not apply to keys already known",
        f"{SRC}/infrastructure/aws/identity.py",
        "            due = now - self._fetched_at >= self._ttl or (",
        "            due = False or (",
        f"{RF} -k 'ttl'",
    ),
    Mutation(
        "jwks: a failed fetch is retried for every token",
        f"{SRC}/infrastructure/aws/identity.py",
        "            if due and now >= self._retry_at:",
        "            if due:",
        f"{RF} -k unreachable",
    ),
    Mutation(
        "jwks: stale keys are dropped when a refetch fails",
        f"{SRC}/infrastructure/aws/identity.py",
        "                    if not self._keys:\n                        raise IdentityUnavailableError(",
        "                    if True:\n                        raise IdentityUnavailableError(",
        f"{RF} -k keep_serving",
    ),
    Mutation(
        "jwks: an unreachable identity provider is a 500",
        f"{SRC}/presentation/api/app.py",
        "        except IdentityUnavailableError as error:",
        "        except OSError as error:",
        f"{RF} -k 503",
    ),
    Mutation(
        "reviews: the agents use the service role instead of the caller's",
        f"{SRC}/infrastructure/strands_runtime.py",
        '        role = ",".join(task.roles) or self._role',
        "        role = self._role",
        f"{GW}reviews_roles.py",
    ),
    Mutation(
        "reviews: a caller without a role may start a review",
        f"{SRC}/presentation/api/app.py",
        "        if who is not None and not roles:",
        "        if False:",
        f"{GW}reviews_roles.py -k without_a_role",
    ),
    Mutation(
        "reviews: the service forgets the roles of the caller",
        f"{SRC}/application/reviews.py",
        "review.limits, review.mode, review.roles",
        "review.limits, review.mode",
        f"{GW}reviews_roles.py",
    ),
    Mutation(
        "reviews: docs-search reads only the first of the caller's roles",
        f"{SRC}/application/agents.py",
        '            if not self._access.allows_any(role.split(","), domain):',
        "            if not self._access.allows_any([role], domain):",
        f"{GW}reviews_roles.py -k roles_of_the_caller",
    ),
    Mutation(
        "reviews: the tools server reads only one role",
        f"{SRC}/presentation/mcp/enterprise_tools.py",
        'roles=frozenset(role.split(",")),',
        "roles=frozenset([role]),",
        f"{GW}reviews_roles.py -k roles_of_the_caller",
    ),
    Mutation(
        "gateway: the cascade of a named model may use a model the role may not use",
        f"{SRC}/application/gateway.py",
        "            cascade = tuple(m for m in catalog.routing.cascade if m in allowed and m != model)",
        "            cascade = tuple(m for m in catalog.routing.cascade if m != model)",
        f"{RF} -k naming_an_allowed_model",
    ),
    Mutation(
        "routing: a score equal to the threshold counts as simple",
        f"{SRC}/application/routing.py",
        "        complex_ = score >= cfg.complexity_threshold",
        "        complex_ = score > cfg.complexity_threshold",
        f"{RF} -k equals_the_threshold",
    ),
    Mutation(
        "web: no focus move after a decision",
        "apps/web/src/components/Reviews.tsx",
        "if (focusStatus > 0) statusEl.current?.focus()",
        "if (false) statusEl.current?.focus()",
        "ReviewsA11y",
        web=True,
    ),
    Mutation(
        "web: buttons never named per request",
        "apps/web/src/components/Reviews.tsx",
        "many={waiting.length > 1}",
        "many={false}",
        "ReviewsA11y",
        web=True,
    ),
    Mutation(
        "web: no polling while awaiting approval",
        "apps/web/src/components/Reviews.tsx",
        "if (!id || (status !== 'running' && status !== 'awaiting_approval')) return",
        "if (!id || status !== 'running') return",
        "ReviewsA11y",
        web=True,
    ),
    Mutation(
        "web: the approver name is optional",
        "apps/web/src/components/Reviews.tsx",
        "    if (!name.trim()) {",
        "    if (false) {",
        "Reviews",
        web=True,
    ),
    Mutation(
        "5b: roles in the cache scope",
        RAG,
        "None if who.roles is None else sorted(who.roles),",
        "None,",
        f"{COST} -k another_gets",
    ),
    Mutation(
        "5b: access policy in the scope",
        RAG,
        "                self._access,\n                sorted(set(who.documents)),",
        "                sorted(set(who.documents)),",
        f"{CACHING} -k access_or_guardrail",
    ),
    Mutation(
        "5b: documents in the scope",
        RAG,
        "sorted(set(who.documents)),",
        "[],",
        f"{CACHING} -k documents_asked",
    ),
    Mutation(
        "5b: answer length in the scope",
        RAG,
        "                max_tokens,\n                self._prompts.get(ANSWER_PROMPT),",
        "                self._prompts.get(ANSWER_PROMPT),",
        f"{CACHING} -k documents_asked",
    ),
    Mutation(
        "5b: answer prompt version in the scope",
        RAG,
        "                self._prompts.get(ANSWER_PROMPT),\n                self._prompts.get(PLANNER_PROMPT),",
        "                self._prompts.get(PLANNER_PROMPT),",
        f"{CACHING} -k new_prompt_version",
    ),
    Mutation(
        "5b: planner prompt version in the scope",
        RAG,
        "                self._prompts.get(PLANNER_PROMPT),\n                self._guard.policy_version",
        "                self._guard.policy_version",
        f"{COST} -k planner_prompt",
    ),
    Mutation(
        "5b: guardrail policy in the scope",
        RAG,
        "self._guard.policy_version if self._guard else None,",
        "None,",
        f"{CACHING} -k access_or_guardrail",
    ),
    Mutation(
        "5b: corpus version in the scope",
        RAG,
        "                corpus,\n",
        "",
        f"{CACHING} -k ingesting",
    ),
    Mutation(
        "5b: catalog in the scope",
        f"{SRC}/application/gateway.py",
        "return fingerprint([self.catalog, asked])",
        "return fingerprint([asked])",
        f"{CACHING} -k editing_the_catalog",
    ),
    Mutation(
        "5b: asked model in the scope",
        f"{SRC}/application/gateway.py",
        "return fingerprint([self.catalog, asked])",
        "return fingerprint([self.catalog])",
        f"{CACHING} -k documents_asked",
    ),
    Mutation(
        "5b: history never uses the cache",
        RAG,
        "if self._cache and not history:",
        "if self._cache:",
        f"{CACHING} -k conversation",
    ),
    Mutation(
        "5b: passages rechecked on a hit",
        RAG,
        "return all(self._access.allows_any(who.roles, domain) for domain in entry.domains)",
        "return True",
        f"{CACHING} -k ignores_the_scope",
    ),
    Mutation(
        "5b: no evidence is not cached",
        RAG,
        "if self._cache and scope and answer.grounded and release.blocked is None:",
        "if self._cache and scope and release.blocked is None:",
        f"{COST} -k finds_no_evidence",
    ),
    Mutation(
        "5b: a cut answer is not cached",
        RAG,
        "if self._cache and scope and answer.grounded and release.blocked is None:",
        "if self._cache and scope and answer.grounded:",
        f"{CACHING} -k guardrail_stopped",
    ),
    Mutation(
        "5b: unreadable corpus version means no cache",
        RAG,
        '        except Exception:\n            log.warning("corpus version unavailable',
        '        except ValueError:\n            log.warning("corpus version unavailable',
        f"{COST} -k unreadable_corpus",
    ),
    Mutation(
        "5b: in-memory version moves on write",
        f"{SRC}/infrastructure/local/memory.py",
        "        self._writes += 1\n\n    def version",
        "\n    def version",
        f"{CACHING} -k ingesting",
    ),
    Mutation(
        "5b: pgvector reports the corpus version",
        f"{SRC}/infrastructure/local/pgvector.py",
        "return str(rows[0][0])",
        'return "1"',
        f"{CACHE_CONTRACT} -k corpus_version",
    ),
    Mutation(
        "5b: semantic threshold",
        CACHER,
        "if not similarity >= self._threshold or entry.terms",
        "if entry.terms",
        f"{CACHING} -k threshold",
    ),
    Mutation(
        "5b: identifiers and negations must match",
        CACHER,
        " or entry.terms != guard_terms(question):",
        ":",
        f"{CACHING} -k identifiers",
    ),
    Mutation(
        "5b: the stored entry keeps its terms",
        CACHER,
        "replace(entry, terms=guard_terms(question)),",
        "entry,",
        f"{COST} -k same_identifier",
    ),
    Mutation(
        "5b: contractions count as negation",
        f"{SRC}/domain/cache.py",
        'negations.add("not")',
        "pass",
        f"{CACHING} -k identifiers",
    ),
    Mutation(
        "5b: negation words",
        f"{SRC}/domain/cache.py",
        "if t in _NEGATIONS}",
        "if False}",
        f"{CACHING} -k identifiers",
    ),
    Mutation(
        "5b: a failing cache lookup",
        CACHER,
        '        except Exception:\n            log.warning("answer cache lookup failed',
        '        except ValueError:\n            log.warning("answer cache lookup failed',
        f"{CACHING} -k cache_that_fails",
    ),
    Mutation(
        "5b: a failing cache write",
        CACHER,
        '        except Exception:\n            log.warning("answer cache write failed',
        '        except ValueError:\n            log.warning("answer cache write failed',
        f"{CACHING} -k cache_that_fails",
    ),
    Mutation(
        "5b: cache namespace",
        CACHER,
        "scope = self._namespace + scope",
        "pass",
        f"{COST} -k namespace",
    ),
    Mutation(
        "5b: retention purges the cache",
        f"{SRC}/composition/governance.py",
        '        targets["answer_cache"] = PostgresAnswerCache(os.environ["DATABASE_URL"])\n',
        "",
        f"{COST} -k retention",
    ),
    Mutation(
        "5b: a hit claims no routing",
        f"{SRC}/presentation/api/schemas.py",
        "route=RouteOut.of(route) if route and not a.cache else None,",
        "route=RouteOut.of(route) if route else None,",
        f"{CACHING} -k repeated_question",
    ),
    Mutation(
        "5b: a hit names the model that wrote it",
        f"{SRC}/presentation/api/schemas.py",
        "model=a.cache.model if a.cache else model,",
        "model=model,",
        f"{COST} -k wrote_it",
    ),
    Mutation(
        "5b: the audit names the model that wrote it",
        RAG,
        '"model": answer.cache.model if answer.cache else llm.model,',
        '"model": llm.model,',
        f"{COST} -k wrote_it",
    ),
    Mutation(
        "5b: lineage says cached",
        f"{SRC}/presentation/api/schemas.py",
        'cached=bool(d.get("cache")),',
        "cached=False,",
        f"{CACHING} -k audited",
    ),
    Mutation(
        "5b: reported tokens counted",
        RAG,
        "            meter.input += completion.input_tokens\n            meter.output += completion.output_tokens\n            meter.reported = True",
        "            meter.reported = True",
        f"{TOKENS} -k usage_is_in",
    ),
    Mutation(
        "5b: stream tokens estimated",
        RAG,
        "            meter.input += meter.estimated_prompt\n",
        "",
        f"{TOKENS} -k stream_is_counted",
    ),
    Mutation(
        "5b: estimate held before a call",
        f"{SRC}/application/gateway.py",
        "        self._hold(call, prompt_tokens(system, messages) + max_tokens)\n        result",
        "        result",
        f"{TOKENS} -k estimate_is_held",
    ),
    Mutation(
        "5b: estimate held before a stream",
        f"{SRC}/application/gateway.py",
        "        self._hold(call, prompt_tokens(system, messages) + max_tokens)\n        chunks",
        "        chunks",
        f"{COST} -k holds_its_estimate",
    ),
    Mutation(
        "5b: history pruned",
        RAG,
        "history = fit_history(history, room - need)",
        "history = list(history)",
        f"{TOKENS} -k never_exceeds",
    ),
    Mutation(
        "5b: context within the room left",
        RAG,
        "numbered_context(citations, min(self._max_context, room))",
        "numbered_context(citations, self._max_context)",
        f"{TOKENS} -k never_exceeds",
    ),
    Mutation(
        "5b: planning prompt pruned",
        RAG,
        'if prompt_tokens(template.system, [Message("user", prompt)]) <= self._max_prompt:',
        "if True:",
        f"{TOKENS} -k never_exceeds",
    ),
    Mutation(
        "5b: too large a question is refused before any call",
        RAG,
        "        if room < MIN_PASSAGE_TOKENS:\n",
        "        if False:\n",
        f"{COST} -k before_the_planner",
    ),
    Mutation(
        "5b: an oversized passage is cut",
        ANSWERS,
        "blocks.append(cut_text(head + c.text, max_tokens * 4))",
        "blocks.append(head + c.text)",
        f"{TOKENS} -k single_passage",
    ),
    Mutation(
        "5b: response size limit",
        RAG,
        "        if len(segment) > room:\n",
        "        if False:\n",
        f"{TOKENS} -k cut_at_the_requested",
    ),
    Mutation(
        "5b: server cap on the response",
        RAG,
        "limit = min(max_tokens, self._max_answer)\n\n        def generate(prepared: _Prepared, meter: _Meter) -> Iterator[str]:\n            completion",
        "limit = max_tokens\n\n        def generate(prepared: _Prepared, meter: _Meter) -> Iterator[str]:\n            completion",
        f"{TOKENS} -k server_caps",
    ),
    Mutation(
        "5b: the limit refuses the excess",
        f"{SRC}/application/concurrency.py",
        "if got < 1:",
        "if False:",
        f"{BATCH} -k above_the_limit",
    ),
    Mutation(
        "5b: a slot is counted",
        f"{SRC}/application/concurrency.py",
        "self._taken += got",
        "pass",
        f"{BATCH} -k above_the_limit",
    ),
    Mutation(
        "5b: a slot is given back",
        APP,
        "    finally:\n        slot.release()",
        "    finally:\n        pass",
        f"{BATCH} -k give_their_slot_back",
    ),
    Mutation(
        "5b: a job keeps its slot",
        APP,
        "lambda: _answer(request, *admitted), slot.keep())",
        "lambda: _answer(request, *admitted), lambda: None)",
        f"{COST} -k hold_their_slot",
    ),
    Mutation(
        "5b: a batch gives its slots back",
        APP,
        "            limit.give(workers)",
        "            pass",
        f"{BATCH} -k give_their_slot_back",
    ),
    Mutation(
        "5b: a batch runs no wider than its slots",
        APP,
        "len(running) + len(ready) < workers:",
        "True:",
        f"{BATCH} -k no_more_at_once",
    ),
    Mutation(
        "5b: batch size limit",
        APP,
        "if len(request.items) > max_batch_items:",
        "if False:",
        f"{BATCH} -k size_limit",
    ),
    Mutation(
        "5b: batch items are admitted by the gateway",
        APP,
        "ready.append((following, _admission(item, gateway, who)))",
        "ready.append((following, _admission(item, None, who)))",
        f"{BATCH} -k rate_limit",
    ),
    Mutation(
        "5b: a prompt too large is a status before the stream",
        APP,
        "except (AccessDeniedError, PromptTooLargeError):",
        "except AccessDeniedError:",
        f"{COST} -k status_on_the_stream",
    ),
    Mutation(
        "5b: cache point on the wire",
        f"{SRC}/infrastructure/aws/bedrock.py",
        '[{"text": system}, *self._cache_point]',
        '[{"text": system}]',
        f"{BEDROCK_CACHE} -k follows_the_flag",
    ),
    Mutation(
        "5b: the registry passes the flag",
        f"{SRC}/infrastructure/aws/bedrock.py",
        "self._client, target, prompt_caching=self._caching",
        "self._client, target",
        f"{BEDROCK_CACHE} -k follows_the_flag",
    ),
    Mutation(
        "5b: prompt cache tokens counted",
        f"{SRC}/infrastructure/aws/bedrock.py",
        "sum(int(usage.get(k, 0)) for k in sent),",
        'int(usage.get("inputTokens", 0)),',
        f"{BEDROCK_CACHE} -k read_from",
    ),
    Mutation(
        "5b: flag from the environment (gateway)",
        f"{SRC}/composition/gateway.py",
        'caching = os.environ.get("BEDROCK_PROMPT_CACHING") == "1"',
        "caching = False",
        f"{COST} -k bedrock_flag",
    ),
    Mutation(
        "5b: flag from the environment (default model)",
        f"{SRC}/composition/api.py",
        'prompt_caching=os.environ.get("BEDROCK_PROMPT_CACHING") == "1",',
        "prompt_caching=False,",
        f"{COST} -k bedrock_flag",
    ),
    Mutation(
        "5b: cache off when asked",
        f"{SRC}/composition/api.py",
        'if env != "local" or os.environ.get("ANSWER_CACHE") == "off":',
        'if env != "local":',
        f"{COST} -k off_on_aws",
    ),
    Mutation(
        "5b web: cache line instead of model line",
        "apps/web/src/components/Turn.tsx",
        "(turn.cache ? (",
        "(false && turn.cache ? (",
        "Cache",
        web=True,
    ),
    Mutation(
        "5b web: no search claimed on a hit",
        "apps/web/src/components/Turn.tsx",
        " && !turn.blocked && !turn.cache && <Reasoning",
        " && !turn.blocked && <Reasoning",
        "Cache",
        web=True,
    ),
    Mutation(
        "5b web: says it was cut",
        "apps/web/src/components/Turn.tsx",
        "{turn.status === 'done' && turn.truncated && (",
        "{false && turn.truncated && (",
        "Cache",
        web=True,
    ),
    Mutation(
        "5b: a provider stop at max_tokens is a cut answer",
        RAG,
        'meter.cut = completion.stop_reason == "max_tokens"',
        "meter.cut = False",
        f"{COST} -k stopped_by_the_provider",
    ),
    Mutation(
        "5b: a streamed stop at max_tokens is a cut answer",
        RAG,
        '== "max_tokens"\n\n        return self._answer',
        '== "never"\n\n        return self._answer',
        f"{COST} -k stopped_by_the_provider",
    ),
    Mutation(
        "5b: the gateway passes the stream's stop reason on",
        f"{SRC}/application/gateway.py",
        'stop = cast("str | None", end.value)',
        "stop = None",
        f"{COST} -k stopped_by_the_provider",
    ),
    Mutation(
        "5b: the Ollama stream reports its stop reason",
        f"{SRC}/infrastructure/local/ollama_chat.py",
        'return "max_tokens" if data.get("done_reason") == "length" else None',
        "return None",
        f"{COST} -k adapters_report",
    ),
    Mutation(
        "5b: the Bedrock stream reports its stop reason",
        f"{SRC}/infrastructure/aws/bedrock.py",
        'stop = event.get("messageStop", {}).get("stopReason", stop)',
        "pass",
        f"{COST} -k adapters_report",
    ),
    Mutation(
        "5b: a batch admits only what can start",
        APP,
        "len(running) + len(ready) < workers:",
        "True:",
        f"{COST} -k only_what_can_start",
    ),
    Mutation(
        "5b: one item per conversation in a batch",
        f"{SRC}/presentation/api/schemas.py",
        "if len(named) != len(set(named)):",
        "if False:",
        f"{COST} -k one_conversation",
    ),
    Mutation(
        "5b: the embedding and reranking models are in the scope",
        RAG,
        "                [self._max_prompt, models],",
        "                [self._max_prompt],",
        f"{COST} -k another_embedding",
    ),
    Mutation(
        "5b: numbers keep their order",
        f"{SRC}/domain/cache.py",
        "return (*numbers, *sorted(negations))",
        "return (*sorted(numbers), *sorted(negations))",
        f"{COST} -k signed_and_ordered",
    ),
    Mutation(
        "5b: numbers keep their sign",
        f"{SRC}/domain/cache.py",
        "(?<![a-z0-9])-?[a-z0-9]+",
        "(?<![a-z0-9])[a-z0-9]+",
        f"{COST} -k signed_and_ordered",
    ),
]


def _check(mutation: Mutation) -> tuple[str, str]:
    args = shlex.split(mutation.tests)
    cwd = ROOT / "apps/web" if mutation.web else ROOT
    with TemporaryDirectory() as directory:
        report = Path(directory) / "results.xml"
        if mutation.web:
            cmd = ["npm", "test", "--", *args, "--reporter=junit", f"--outputFile={report}"]
        else:
            cmd = [
                sys.executable,
                "-B",
                "-m",
                "pytest",
                *args,
                "--no-cov",
                "-q",
                "-p",
                "no:cacheprovider",
                f"--junitxml={report}",
            ]
        done = subprocess.run(  # noqa: S603 - fixed argument lists built above
            cmd, cwd=cwd, capture_output=True, text=True, timeout=600, check=False, env=ENVIRONMENT
        )
        lines = (done.stdout + done.stderr).strip().splitlines()
        detail = (lines or [f"exit {done.returncode}"])[-1]
        if done.returncode not in (0, 1) or not report.exists():
            return "ERROR", detail
        root = ET.parse(report).getroot()  # noqa: S314 - local test runner output in a private directory
    failures = root.findall(".//failure")
    if (
        root.find(".//testcase") is None
        or root.find(".//error") is not None
        or root.find(".//skipped") is not None
    ):
        return "ERROR", detail
    # Vitest reports a failed suite load as a synthetic test named after its file.
    if mutation.web and any(
        case.get("name") == suite.get("name") and case.find("failure") is not None
        for suite in root.iter("testsuite")
        for case in suite.findall("testcase")
    ):
        return "ERROR", detail
    if failures:
        return "red", f"{len(failures)} test failure(s)"
    if done.returncode == 0:
        return "SURVIVED", detail
    return "ERROR", detail


def run(mutation: Mutation) -> dict[str, object]:
    path = ROOT / mutation.file
    result = {**asdict(mutation), "result": "ERROR"}
    try:
        original = path.read_text(encoding="utf-8")
        count = original.count(mutation.old)
        if count != 1:
            return {**result, "detail": f"pattern found {count} times"}
        status, detail = _check(mutation)
        if status != "SURVIVED":
            return {**result, "detail": f"baseline: {detail}"}
        try:
            path.write_text(original.replace(mutation.old, mutation.new), encoding="utf-8")
            status, detail = _check(mutation)
        finally:
            path.write_text(original, encoding="utf-8")
        return {**result, "result": status, "detail": detail}
    except (OSError, subprocess.TimeoutExpired, ET.ParseError) as error:
        return {**result, "detail": str(error)}


def main(argv: list[str]) -> int:
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))  # `finally` must restore the source
    chosen = [m for m in MUTATIONS if not argv or any(a in m.name for a in argv)]
    results = []
    for m in chosen:
        r = run(m)
        results.append(r)
        print(f"{r['result']:9} {m.name}  [{r['detail']}]", flush=True)
    if not argv:
        REPORT.mkdir(parents=True, exist_ok=True)
        (REPORT / "oracle-mutations.json").write_text(
            json.dumps({"date": date.today().isoformat(), "results": results}, indent=2) + "\n",
            encoding="utf-8",
        )
        lines = [
            "# Oracle bites: each rule switched off, its tests must fail\n",
            f"Generated by `tools/mutation_proof.py` on {date.today().isoformat()}.\n",
            "| Rule switched off | Result | Last line of the test run |",
            "|---|---|---|",
        ]
        lines += [f"| {r['name']} | {r['result']} | `{r['detail']}` |" for r in results]
        (REPORT / "oracle-mutations.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return 0 if results and all(r["result"] == "red" for r in results) else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
