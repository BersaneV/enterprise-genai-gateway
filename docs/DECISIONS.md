# Decisions behind the compliance example

## When should agents delegate?

Strands exposes the research, analysis and writing roles as tools. A supervisor can choose the next specialist after reading a result. A predefined graph is easier to trace when the transitions are known. This implementation also supports graph and swarm modes. Their time limits apply between nodes. The [runtime](../src/genai_platform/infrastructure/strands_runtime.py) documents the execution choices.

## Why two MCP servers?

Searching a document and creating a ticket have different consequences. Separating search from enterprise operations makes each tool set independently testable. Ticket creation requires an explicit human decision on the proposed arguments. [Protocol documentation](mcp-servers.md) describes both servers.

## Why pgvector locally?

The sample keeps relational metadata and vectors in Postgres and can run with Compose. Changing the retrieval backend is an adapter decision. A hosted search service would add deployment and operating requirements. The local experiment does not establish a performance advantage over a managed index.

## How does routing work?

First filter by role, sample count and error budget. Only then compare cost, latency or reliability. A fast model with frequent errors can look good on successful requests alone. See the [router](../src/genai_platform/application/routing.py) and [benchmark](../evals/reports/slice-05a/bench.md).

## Why is caching separate work?

Similar wording alone cannot establish that two callers may see the same documents. A candidate cache must preserve the visibility of the underlying records and the version of the corpus. See the [development milestone](../ROADMAP.md#in-development).
