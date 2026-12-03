# Contributing

## Workflow

* `main` is always green. All work lands through pull requests.
* One branch per area of work, named `feat/<area>`, `fix/<area>`, `docs/<area>`, or
  `chore/<area>`.
* A pull request is ready when its checks pass locally and its description says what
  changed, how it was verified, and what is deliberately left out.
* Stay inside the directories your branch owns (see the module map in
  [ARCHITECTURE.md](ARCHITECTURE.md)). If you need a change elsewhere, list it in the pull
  request under "Follow-ups" instead of making it.
* `backend/app/contracts/` and `contracts/` are frozen. Contract changes get their own
  pull request.

## Commits

* [Conventional Commits](https://www.conventionalcommits.org): `feat(rag): add hybrid
  retrieval`, `fix(llm): honour retry-after`, `test(tools): cover refund gating`.
* Imperative mood, one logical change per commit, body explains why when it is not obvious.
* No trailers.

## Checks

Backend, from `backend/`:

```
uv sync
uv run ruff check .
uv run ruff format --check .
uv run pytest
```

Frontend, from `frontend/`:

```
npm ci
npm run lint
npm run typecheck
npm test
npm run build
```

## Conventions

* Python 3.11+, full type hints, `ruff` clean, line length 100.
* TypeScript strict mode, no `any` without a comment that justifies it.
* Tests run offline and fast by default: no network, no API keys, no model downloads.
  Mark tests that need the real embedding model `slow` and tests that call a real API
  `live`. Both are excluded from the default run.
* Tests live in `backend/tests/<module>/` and next to components in the frontend.
* Comments explain why, not what. No commented-out code.
* Plain ASCII punctuation in prose, comments, UI strings, and commit messages: use a
  comma, colon, period, or hyphen. No em dashes or en dashes.
* Never commit secrets. Configuration goes through environment variables documented in
  `.env.example`.
