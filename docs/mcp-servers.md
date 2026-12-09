# MCP servers and where they run

Two MCP servers (`mcp` 2.3, `MCPServer`) expose platform use cases to agents. Both speak streamable HTTP and
keep **no state between requests** (`stateless_http=True`; the 2026-07-28 protocol has no sessions either), so
any replica can answer any call. The agent consumes them through Strands' `MCPClient`.

| Server | Tools | Target | Why there |
|---|---|---|---|
| `docs-search` | `search_documents` (hybrid search, RBAC by role, guardrails on query and passages) | Lambda | read-only, stateless, short calls, scales to zero |
| `enterprise-tools` | `query_compliance_db` (text-to-SQL as a read-only role), `create_ticket` (legacy system, needs an approval token) | ECS (Fargate) | holds a database connection pool and talks to a slow, flaky legacy system; calls can outlive a Lambda budget |

Run locally: `make mcp-docs` (port 8101) and `make mcp-tools` (port 8102), with `make legacy-mock` (port 8200).
The composition root builds the ASGI app (`composition/agents.py`); on Lambda the same app runs behind the AWS
Lambda Web Adapter (`uvicorn` as the handler process), which is why nothing in the server depends on a local
session. The CDK constructs for both targets arrive in slice 9; until then this is verified by the protocol
tests (`tests/oracle/test_mcp_protocol.py`), including a call answered by a second, independent instance.

## Trust boundaries

* The caller's role reaches both servers in the `x-gateway-role` header and defaults to the least privileged
  role; `policies/access.yaml` lists which document domains each role may read and which domain each
  text-to-SQL table belongs to, so `query_compliance_db` refuses (and audits) a table the role may not read.
  The agent runtime sends the roles of the caller of the review (a comma list, `ReviewTask.roles`) to both; the
  service-level `AGENT_ROLE` is only the fallback when there is no identity. On the HTTP API the roles come from the
  verified JWT; on these two servers the header remains a stand-in for an identity claim, because the agents
  reach them from inside the platform.
* `create_ticket` runs only with an `approval_token` the platform issues after a human approves, an HMAC over
  the tool name and the exact arguments (`domain/agents.py`). A changed argument, a forged token or a missing
  one is refused by the server itself, so a prompt-injected agent cannot skip the approval step. The token's
  approval id is also the legacy system's idempotency key, so retries after a timeout never create two tickets.
* Every tool call of every agent passes the guardrails and is audited (`application/agents.py: ToolGate`).
  Delegation between agents (`research`, `analyze`, `write_report`, swarm handoffs) is audited and trailed but
  not screened again: what crosses it was screened where it entered (the request and the tool results).
