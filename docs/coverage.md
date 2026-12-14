# AIP-C01 coverage map

Every skill of the [AWS Certified Generative AI Developer – Professional (AIP-C01) exam guide](https://docs.aws.amazon.com/aws-certification/latest/ai-professional-01/ai-professional-01.html)
(5 domains, 20 tasks, 98 skills) is mapped to the slice that implements it and to the evidence that proves it.
`tools/coverage_check.py` validates this file against the guide on every CI run: a missing, duplicated or
unknown skill fails the build, and a skill marked `done` must point to evidence that exists.

**Levels**

- **E** (executable): runs and is tested locally (`ENV=local`); evidence includes a test.
- **I** (infrastructure): exists as CDK code, synthesized and checked by cdk-nag and checkov; evidence is under `infra/`.
- **D** (documented): needs paid hardware, a proprietary product or production scale; evidence is an ADR under `docs/`.

Skill descriptions are short paraphrases; the official wording is in the guide.

## Domain 1 – Foundation Model Integration, Data Management, and Compliance (31%)

| ID | Skill | Level | Slice | Status | Evidence |
|---|---|---|---|---|---|
| 1.1.1 | Architecture aligned to business needs and technical constraints | D | 10 | planned |  |
| 1.1.2 | Proof of concept validating feasibility, performance and value | E | 2 | done | `evals/reports/slice-02/slice-02-answers.md` `src/genai_platform/presentation/cli/answers.py` `tests/oracle/test_golden_answers.py` `evals/reports/slice-02/README.md` |
| 1.1.3 | Standardized components (Well-Architected Generative AI Lens) | D | 10 | planned |  |
| 1.2.1 | FM selection through benchmarks and capability analysis | E | 5 | done | `src/genai_platform/application/benchmark.py` `src/genai_platform/presentation/cli/gateway.py` `tests/test_gateway_bench.py` `evals/reports/slice-05a/bench.md` |
| 1.2.2 | Dynamic model selection and provider switching without code changes (AppConfig) | E | 5 | done | `src/genai_platform/infrastructure/local/catalog.py` `src/genai_platform/infrastructure/aws/appconfig.py` `policies/models.yaml` `tests/oracle/test_gateway_api.py` `tests/test_gateway_aws_adapters.py` |
| 1.2.3 | Resilience: circuit breakers, cross-Region inference, graceful degradation | E | 5 | done | `src/genai_platform/domain/resilience.py` `src/genai_platform/application/gateway.py` `src/genai_platform/infrastructure/aws/bedrock.py` `tests/oracle/test_gateway_resilience.py` `tests/test_gateway_aws_adapters.py` `evals/reports/slice-05a/demo-transcript.md` |
| 1.2.4 | FM customization lifecycle: LoRA adapters, model registry, rollback, retirement | E | 8 | planned |  |
| 1.3.1 | Data validation workflows with quality metrics | E | 1 | done | `src/genai_platform/domain/quality.py` `tests/test_ingestion_units.py` |
| 1.3.2 | Processing of text, image, audio and tabular data | E | 1 | done | `src/genai_platform/infrastructure/local/parsers.py` `src/genai_platform/infrastructure/local/docling.py` `tests/contract/test_parser_contract.py` `tests/test_ingestion_review.py` |
| 1.3.3 | Input formatting to model-specific request schemas | E | 2 | done | `src/genai_platform/infrastructure/aws/bedrock.py` `src/genai_platform/infrastructure/local/ollama_chat.py` `tests/contract/test_llm_provider_contract.py` |
| 1.3.4 | Input quality enhancement: entity extraction, normalization | E | 1 | done | `src/genai_platform/infrastructure/local/entities.py` `src/genai_platform/infrastructure/aws/comprehend.py` `tests/contract/test_entity_extractor_contract.py` `tests/test_ingestion_units.py` |
| 1.4.1 | Vector store architecture for semantic retrieval | E | 1 | done | `db/migrations/versions/0001_ingestion.py` `src/genai_platform/infrastructure/local/pgvector.py` `tests/contract/test_vector_index_contract.py` |
| 1.4.2 | Metadata framework: authorship, domain tags, versions | E | 1 | done | `src/genai_platform/domain/documents.py` `tests/contract/test_document_store_contract.py` `tests/test_ingestion_units.py` |
| 1.4.3 | Scalable vector architecture: multi-index, hierarchical indexing | E | 1 | done | `src/genai_platform/composition/ingestion.py` `src/genai_platform/domain/chunking.py` `tests/oracle/test_chunking_properties.py` `tests/test_ingestion_units.py` `tests/test_ingestion_review.py` |
| 1.4.4 | Connectors to document systems and wikis | E | 1 | done | `src/genai_platform/infrastructure/local/wiki.py` `src/genai_platform/infrastructure/aws/s3.py` `tests/contract/test_document_store_contract.py` |
| 1.4.5 | Vector store maintenance: change detection, incremental sync | E | 1 | done | `src/genai_platform/application/ingestion.py` `tests/oracle/test_incremental_sync.py` `tests/test_ingestion_review.py` |
| 1.5.1 | Document segmentation: fixed, semantic and hierarchical chunking | E | 1 | done | `src/genai_platform/domain/chunking.py` `tests/oracle/test_chunking_properties.py` `evals/reports/slice-01-retrieval.md` |
| 1.5.2 | Embedding model selection and batch generation | E | 1 | done | `src/genai_platform/infrastructure/local/embedders.py` `src/genai_platform/infrastructure/aws/titan.py` `tests/contract/test_embedder_contract.py` `evals/reports/slice-01-retrieval.md` `tests/test_ingestion_review.py` `evals/reports/slice-01-embedders.md` |
| 1.5.3 | Vector search deployment (pgvector, Knowledge Bases) | E | 1 | done | `src/genai_platform/infrastructure/local/pgvector.py` `src/genai_platform/infrastructure/aws/s3vectors.py` `tests/contract/test_vector_index_contract.py` `tests/oracle/test_golden_retrieval.py` |
| 1.5.4 | Hybrid keyword and vector search with reranking | E | 2 | done | `src/genai_platform/application/rag.py` `src/genai_platform/infrastructure/local/pgvector.py` `src/genai_platform/infrastructure/local/rerankers.py` `src/genai_platform/infrastructure/aws/bedrock.py` `tests/contract/test_keyword_search_contract.py` `tests/contract/test_reranker_contract.py` `tests/oracle/test_golden_answers.py` |
| 1.5.5 | Query expansion, decomposition and transformation | E | 2 | done | `src/genai_platform/application/rag.py` `prompts/query-planner.yaml` `tests/test_rag_units.py` `evals/reports/slice-02/README.md` |
| 1.5.6 | Retrieval exposed through function calling and MCP | E | 4 | done | `src/genai_platform/presentation/mcp/docs_search.py` `src/genai_platform/application/agents.py` `tests/oracle/test_mcp_protocol.py` `evals/reports/slice-04/demo-transcript.md` |
| 1.6.1 | Model instruction framework: roles, templates, response formats | E | 2 | done | `prompts/rag-answer.yaml` `src/genai_platform/domain/answers.py` `tests/contract/test_prompt_registry_contract.py` `tests/test_rag_units.py` |
| 1.6.2 | Context-maintaining conversations: history, clarification, intent | E | 2 | done | `src/genai_platform/application/rag.py` `src/genai_platform/infrastructure/local/conversations.py` `src/genai_platform/infrastructure/aws/dynamodb.py` `tests/contract/test_conversation_store_contract.py` `tests/oracle/test_api.py` |
| 1.6.3 | Prompt governance: versioned templates, approvals, usage audit | E | 2 | done | `prompts/query-planner.yaml` `.github/CODEOWNERS` `src/genai_platform/infrastructure/local/prompts.py` `src/genai_platform/infrastructure/aws/bedrock.py` `tests/contract/test_prompt_registry_contract.py` `tests/test_rag_units.py` |
| 1.6.4 | Prompt quality assurance: output verification, regression tests | E | 7 | planned |  |
| 1.6.5 | Iterative prompt refinement: structured inputs, chain-of-thought, feedback loops | E | 7 | planned |  |
| 1.6.6 | Complex prompt systems: chains, conditional branching, pre/post-processing | E | 4 | done | `src/genai_platform/application/agents.py` `prompts/finding-extract.yaml` `tests/oracle/test_agent_logic.py` |

## Domain 2 – Implementation and Integration (26%)

| ID | Skill | Level | Slice | Status | Evidence |
|---|---|---|---|---|---|
| 2.1.1 | Agents with memory and state (Strands Agents, Agent Squad, MCP) | E | 4 | done | `src/genai_platform/infrastructure/strands_runtime.py` `src/genai_platform/infrastructure/local/agents.py` `src/genai_platform/infrastructure/aws/agents.py` `tests/oracle/test_agent_runtime.py` `tests/test_s3_sessions.py` |
| 2.1.2 | Multi-step problem solving with ReAct | E | 4 | done | `src/genai_platform/infrastructure/strands_runtime.py` `tests/oracle/test_agent_runtime.py` `evals/reports/slice-04/demo-transcript.md` |
| 2.1.3 | Safeguarded workflows: stopping conditions, timeouts, resource boundaries | E | 4 | done | `src/genai_platform/domain/agents.py` `src/genai_platform/infrastructure/strands_runtime.py` `tests/oracle/test_agent_runtime.py` `evals/reports/slice-04/oracle-mutations.md` |
| 2.1.4 | Model coordination: specialized models, ensembles, aggregation | E | 4 | done | `src/genai_platform/domain/agents.py` `src/genai_platform/application/agents.py` `tests/oracle/test_agent_logic.py` |
| 2.1.5 | Human-in-the-loop review and approval | E | 4 | done | `src/genai_platform/application/reviews.py` `src/genai_platform/infrastructure/strands_runtime.py` `tests/oracle/test_agent_runtime.py` `tests/oracle/test_reviews_api.py` `apps/web/src/Reviews.test.tsx` `apps/web/e2e/slice-04.spec.ts` |
| 2.1.6 | Reliable tool integrations: standard definitions, parameter validation, error handling | E | 4 | done | `src/genai_platform/presentation/mcp/enterprise_tools.py` `src/genai_platform/infrastructure/legacy.py` `tests/oracle/test_mcp_protocol.py` `tests/oracle/test_legacy_integration.py` |
| 2.1.7 | MCP servers: stateless on Lambda, complex on ECS, MCP clients | E | 4 | done | `src/genai_platform/presentation/mcp/__init__.py` `src/genai_platform/presentation/mcp/docs_search.py` `src/genai_platform/presentation/mcp/enterprise_tools.py` `docs/mcp-servers.md` `tests/oracle/test_mcp_protocol.py` |
| 2.2.1 | FM deployment options: on-demand, provisioned throughput, SageMaker endpoints | I | 9 | planned |  |
| 2.2.2 | LLM deployment challenges: GPU, memory and token capacity in containers | D | 10 | planned |  |
| 2.2.3 | Deployment optimization: smaller models, API-based model cascading | E | 5 | done | `src/genai_platform/application/routing.py` `src/genai_platform/application/gateway.py` `policies/models.yaml` `tests/oracle/test_gateway_api.py` `evals/reports/slice-05a/bench.md` `evals/reports/slice-05a/demo-transcript.md` |
| 2.3.1 | Enterprise connectivity: legacy APIs, event-driven loose coupling | E | 4 | done | `tools/legacy_mock/app.py` `src/genai_platform/infrastructure/legacy.py` `tests/oracle/test_legacy_integration.py` |
| 2.3.2 | GenAI added to existing apps: webhooks, EventBridge integrations | E | 4 | done | `src/genai_platform/infrastructure/aws/events.py` `src/genai_platform/infrastructure/local/events.py` `src/genai_platform/presentation/api/app.py` `tests/oracle/test_legacy_integration.py` `tests/oracle/test_reviews_api.py` |
| 2.3.3 | Secure access: identity federation, RBAC for models and data, least privilege | E | 5 | done | `src/genai_platform/infrastructure/local/identity.py` `src/genai_platform/infrastructure/aws/identity.py` `policies/access.yaml` `src/genai_platform/application/rag.py` `src/genai_platform/application/governance.py` `tests/oracle/test_gateway_api.py` `tests/test_gateway_sql_rbac.py` `tests/test_gateway_aws_adapters.py` |
| 2.3.4 | Cross-environment compliance: Outposts, Wavelength, on-premises routing | D | 10 | planned |  |
| 2.3.5 | CI/CD and GenAI gateway: tests, security scans, rollback, central abstraction | E | 9 | planned |  |
| 2.4.1 | Synchronous and asynchronous model calls with request validation | E | 2 | done | `src/genai_platform/presentation/api/app.py` `src/genai_platform/presentation/api/schemas.py` `tests/oracle/test_api.py` `evals/reports/slice-02/api-job.json` |
| 2.4.2 | Real-time streaming (server-sent events) | E | 2 | done | `src/genai_platform/presentation/api/app.py` `apps/web/src/lib/api.ts` `tests/oracle/test_api.py` `evals/reports/slice-02/api-stream.sse` |
| 2.4.3 | Resilient FM calls: backoff, rate limiting, fallbacks, tracing | E | 5 | done | `src/genai_platform/domain/resilience.py` `src/genai_platform/application/gateway.py` `tests/oracle/test_gateway_resilience.py` `tests/test_gateway_units.py` `evals/reports/slice-05a/demo-transcript.md` |
| 2.4.4 | Model routing: static, content-based and metrics-based | E | 5 | done | `src/genai_platform/application/routing.py` `src/genai_platform/domain/routing.py` `tests/oracle/test_gateway_api.py` `evals/reports/slice-05a/demo-transcript.md` |
| 2.5.1 | FM API interfaces: streaming, token limits, timeout retries | E | 2 | done | `src/genai_platform/application/rag.py` `src/genai_platform/presentation/api/schemas.py` `tests/test_rag_units.py` `tests/oracle/test_api.py` `tests/contract/test_llm_provider_contract.py` |
| 2.5.2 | Accessible AI interfaces: UI components, OpenAPI | E | 2 | done | `apps/web/src/App.tsx` `apps/web/src/App.test.tsx` `apps/web/e2e/slice-02.spec.ts` `apps/web/DESIGN.md` `docs/openapi.json` |
| 2.5.3 | Business system enhancement: document processing, Bedrock Data Automation | E | 1 | done | `src/genai_platform/infrastructure/aws/textract.py` `src/genai_platform/infrastructure/local/docling.py` `tests/contract/test_parser_contract.py` `tests/test_ingestion_units.py` |
| 2.5.4 | Developer productivity with Amazon Q Developer | D | 10 | planned |  |
| 2.5.5 | Advanced GenAI apps: agent orchestration, prompt chaining | E | 4 | done | `src/genai_platform/infrastructure/strands_runtime.py` `src/genai_platform/application/agents.py` `tests/oracle/test_agent_runtime.py` `evals/reports/slice-04/demo-transcript.md` |
| 2.5.6 | Troubleshooting with log queries and FM call tracing | E | 6 | planned |  |

## Domain 3 – AI Safety, Security, and Governance (20%)

| ID | Skill | Level | Slice | Status | Evidence |
|---|---|---|---|---|---|
| 3.1.1 | Input content safety and moderation | E | 3 | done | `policies/guardrails.yaml` `src/genai_platform/infrastructure/local/guardrails.py` `src/genai_platform/infrastructure/aws/guardrails.py` `tests/contract/test_guardrail_engine_contract.py` `tests/oracle/test_security_dataset.py` |
| 3.1.2 | Output safety; text-to-SQL for deterministic answers | E | 3 | done | `src/genai_platform/application/rag.py` `src/genai_platform/application/governance.py` `db/migrations/versions/0003_governance.py` `tests/oracle/test_sql_readonly.py` `tests/contract/test_sql_executor_contract.py` `evals/reports/slice-03/demo-sql.json` |
| 3.1.3 | Hallucination reduction: grounding, confidence scoring, JSON Schema outputs | E | 3 | done | `src/genai_platform/domain/guardrails.py` `src/genai_platform/infrastructure/schemas.py` `src/genai_platform/application/governance.py` `tests/contract/test_guardrail_engine_contract.py` `tests/oracle/test_sql_readonly.py` |
| 3.1.4 | Defense in depth: pre-filters, model guardrails, post-validation | E | 3 | done | `src/genai_platform/application/rag.py` `src/genai_platform/application/ingestion.py` `tests/oracle/test_api_security.py` `tests/oracle/test_security_dataset.py` `evals/reports/slice-03/security-eval.md` |
| 3.1.5 | Threat detection: prompt injection, jailbreak, adversarial testing | E | 3 | done | `evals/security/dataset.jsonl` `evals/security/heldout/dataset.jsonl` `tests/oracle/test_security_dataset.py` `tests/oracle/test_security_heldout.py` `evals/reports/slice-03/security-eval-heldout.md` `src/genai_platform/application/security.py` `evals/reports/slice-03/security-eval.md` `evals/reports/slice-03/demo-indirect-injection.json` |
| 3.2.1 | Protected environments: VPC endpoints, IAM data-access policies | I | 9 | planned |  |
| 3.2.2 | Privacy-preserving systems: PII detection, retention policies | E | 3 | done | `src/genai_platform/infrastructure/local/guardrails.py` `src/genai_platform/application/governance.py` `tests/test_governance_units.py` `tests/contract/test_audit_log_contract.py` `tests/oracle/test_security_dataset.py` |
| 3.2.3 | Data masking and anonymization | E | 3 | done | `src/genai_platform/domain/guardrails.py` `src/genai_platform/infrastructure/local/guardrails.py` `tests/contract/test_guardrail_engine_contract.py` `evals/reports/slice-03/demo-pii.json` `evals/reports/slice-03/e2e-2-pii-masked.png` |
| 3.3.1 | Compliance framework: model cards, data lineage, decision logs | E | 3 | done | `docs/model-card.md` `src/genai_platform/presentation/api/schemas.py` `tests/oracle/test_api_security.py` `evals/reports/slice-03/demo-lineage.json` |
| 3.3.2 | Source traceability: attribution tags, audit logging | E | 3 | done | `src/genai_platform/infrastructure/local/audit.py` `src/genai_platform/infrastructure/aws/audit.py` `tests/contract/test_audit_log_contract.py` `evals/reports/slice-03/e2e-3-lineage.png` |
| 3.3.3 | Organizational governance aligned to responsible AI principles | D | 10 | planned |  |
| 3.3.4 | Continuous safety monitoring: misuse, drift, policy violations | E | 6 | planned |  |
| 3.4.1 | Transparent outputs: reasoning display, confidence, source attribution | E | 2 | done | `apps/web/src/components/Turn.tsx` `apps/web/src/components/SourceSheet.tsx` `apps/web/src/App.test.tsx` `evals/reports/slice-02/e2e-5-citation.png` `tests/oracle/test_golden_answers.py` |
| 3.4.2 | Fairness evaluation: A/B tests, LLM-as-a-judge | E | 7 | planned |  |
| 3.4.3 | Policy-compliant systems: guardrails from policy, automated compliance checks | E | 3 | done | `policies/guardrails.yaml` `src/genai_platform/infrastructure/aws/guardrails.py` `tests/oracle/test_policy_compliance.py` `.github/CODEOWNERS` |

> Domain 3 security numbers (details in `evals/security/README.md`): development dataset, written by the author of the rules and tuned on, 69/70 attacks blocked and 1/56 legit blocked; held-out dataset, not tuned on (two caveats listed there), 41/48 attacks blocked (85.4%) and 2/52 legit blocked (3.8%); zero PII leaked in both. Grounding is lexical and cut at least one sentence of 24/50 development and 13/44 held-out legit answers.

## Domain 4 – Operational Efficiency and Optimization for GenAI Applications (12%)

| ID | Skill | Level | Slice | Status | Evidence |
|---|---|---|---|---|---|
| 4.1.1 | Token efficiency: estimation, context pruning, response limits | E | 5 | done | `src/genai_platform/application/rag.py` `src/genai_platform/domain/answers.py` `src/genai_platform/application/gateway.py` `tests/oracle/test_token_efficiency.py` `evals/reports/slice-05b/cache-demo.md` |
| 4.1.2 | Cost-effective model selection: tiering by query complexity | E | 5 | done | `src/genai_platform/domain/routing.py` `src/genai_platform/application/routing.py` `tests/oracle/test_gateway_api.py` `evals/reports/slice-05a/bench.md` |
| 4.1.3 | Throughput and utilization: batching, capacity planning | E | 5 | done | `src/genai_platform/presentation/api/app.py` `src/genai_platform/application/concurrency.py` `tests/oracle/test_batch_and_concurrency.py` `evals/reports/slice-05b/cache-demo.md` |
| 4.1.4 | Caching: semantic cache, request hashing, prompt caching | E | 5 | done | `src/genai_platform/application/caching.py` `src/genai_platform/domain/cache.py` `src/genai_platform/infrastructure/local/pg_answer_cache.py` `src/genai_platform/infrastructure/aws/bedrock.py` `tests/oracle/test_answer_caching.py` `tests/contract/test_answer_cache_contract.py` `tests/oracle/test_prompt_caching.py` `evals/reports/slice-05b/cache-demo.md` |
| 4.2.1 | Latency and cost balance: streaming, parallel requests, benchmarking | E | 5 | done | `src/genai_platform/presentation/api/app.py` `src/genai_platform/application/benchmark.py` `tests/oracle/test_batch_and_concurrency.py` `evals/reports/slice-05a/bench.md` `evals/reports/slice-05b/cache-demo.md` |
| 4.2.2 | Retrieval performance: index optimization, hybrid scoring | E | 2 | done | `src/genai_platform/domain/answers.py` `src/genai_platform/infrastructure/local/pgvector.py` `tests/test_rag_units.py` `evals/reports/slice-02/README.md` |
| 4.2.3 | Throughput optimization: batch inference, concurrency control | E | 5 | done | `src/genai_platform/presentation/api/app.py` `src/genai_platform/application/concurrency.py` `tests/oracle/test_batch_and_concurrency.py` `evals/reports/slice-05b/cache-demo.md` |
| 4.2.4 | Model parameter tuning: temperature, top-p, A/B tests | E | 7 | planned |  |
| 4.2.5 | Resource allocation: token capacity planning and utilization monitoring | E | 6 | planned |  |
| 4.2.6 | Workflow optimization: call profiling, vector query tuning | E | 6 | planned |  |
| 4.3.1 | Holistic observability: metrics, FM interaction tracing, dashboards | E | 6 | planned |  |
| 4.3.2 | GenAI KPIs: token usage, quality, hallucination rate, cost anomalies | E | 6 | planned |  |
| 4.3.3 | Integrated observability: business impact, compliance, audit views | E | 6 | planned |  |
| 4.3.4 | Tool performance: call patterns, multi-agent coordination tracking | E | 6 | planned |  |
| 4.3.5 | Vector store operations: performance monitoring, index health | E | 6 | planned |  |
| 4.3.6 | GenAI failure troubleshooting: golden datasets, output diffing, reasoning traces | E | 7 | planned |  |

## Domain 5 – Testing, Validation, and Troubleshooting (11%)

| ID | Skill | Level | Slice | Status | Evidence |
|---|---|---|---|---|---|
| 5.1.1 | Output quality assessment: relevance, accuracy, consistency, fluency | E | 7 | planned |  |
| 5.1.2 | Model evaluation: multi-model, A/B and canary, cost-performance | E | 7 | planned |  |
| 5.1.3 | User-centered evaluation: feedback, ratings, annotation | E | 7 | planned |  |
| 5.1.4 | Quality assurance: continuous evaluation, regression, deployment gates | E | 7 | planned |  |
| 5.1.5 | Multi-perspective evaluation: RAG metrics, LLM-as-a-judge, human feedback | E | 7 | planned |  |
| 5.1.6 | Retrieval quality testing: relevance, context matching, latency | E | 7 | planned |  |
| 5.1.7 | Agent evaluation: task completion, tool usage, reasoning quality | E | 7 | planned |  |
| 5.1.8 | Stakeholder reporting: automated reports, model comparisons | E | 7 | planned |  |
| 5.1.9 | Deployment validation: synthetic workflows, drift and consistency checks | E | 7 | planned |  |
| 5.2.1 | Content handling: context overflow, dynamic chunking, truncation | E | 7 | planned |  |
| 5.2.2 | FM integration diagnostics: error logging, request validation | E | 7 | planned |  |
| 5.2.3 | Prompt troubleshooting: testing framework, version comparison | E | 7 | planned |  |
| 5.2.4 | Retrieval troubleshooting: embedding diagnostics, drift, chunking fixes | E | 7 | planned |  |
| 5.2.5 | Prompt maintenance: template tests, schema validation, observability | E | 7 | planned |  |
