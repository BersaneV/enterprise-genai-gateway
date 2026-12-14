# Contributing

Start with the [local setup](DEVELOPMENT.md#quick-start). Use fictional documents and a local ticket mock. Keep experiments reproducible without a cloud account. Never commit credentials, local settings, real documents or personal data.

- Use Python 3.12 and uv. Run `make install`, `make up` and `make migrate` against a dedicated local database.
- Check Python changes with `make lint typecheck arch test coverage`. Put domain rules in the domain layer, model-independent orchestration in application and vendor-specific code in adapters.
- For the browser client, run `make web-check`. Include a screenshot for visible changes and label simulated services.
- For infrastructure, review `make infra` and the [CI configuration](.github/workflows/ci.yml). Do not deploy as part of verification.

For a retrieval change, record the input corpus, model version and relevant passage. For agent changes, show approval and denial, including the resulting ticket count. For routing, include a fallback case and separate measured timing from estimated cost. Record failures and skipped tests alongside successes.

Explain the decision and alternatives in your pull request. Update [the implementation map](ROADMAP.md) when the implementation is on main.
