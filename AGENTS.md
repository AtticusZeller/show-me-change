# Show Me Change · Agent Guide

Local multi-repo GitHub PR review hub with a Linear-style single-shell UI and Agent CLI. See [README.md](README.md) for human setup and daily usage.

## Boundaries

- **Zero external runtime dependencies**: `scripts/hub.py`, `scripts/review.py`, and `scripts/github_sync.py` use Python 3.10+ stdlib only; checked-in offline browser bundles are documented in [references/runtime.md](references/runtime.md).
- **Pure GitHub PR single-shell Hub**: `assets/index.html` serves all routes under `/r/<owner>/<repo>/pr/<N>/`; `/local/` routes return `404`; archived repositories stay in `Closed` with read-only `Archived` status (`POST /api/pr/*` returns `400`).
- **Delete & edit contract**: CLI `delete` removes resolved threads only; Web `⋯` thread menus support inline `Edit...` and direct `Delete` (`force: true`) on any comment, including unresolved threads.
- **Live isolation**: `http://127.0.0.1:42739` is strictly GET/HEAD-only. Run write and PR-action tests only in isolated temp repos with `--port 0` and mock `gh`. Never run `pkill python` or restart the live service.
- **Skill locations**: Repository-local verification lives in [.agents/skills/verify-show-me-change/SKILL.md](.agents/skills/verify-show-me-change/SKILL.md) (symlinked at `.claude/skills/verify-show-me-change`). The user-facing `show-me-change` workflow skill lives in the separate `AtticusZeller/skills` repository.

## Module Map

| Path | Responsibility |
|---|---|
| `scripts/hub.py` | Multi-repo Hub HTTP server, SSE/sync cache, `list`/`inbox` CLI |
| `scripts/review.py` | Single-PR review state, SQLite store, HTTP API, V3 Agent CLI |
| `scripts/github_sync.py` | `gh` CLI wrappers for PR metadata, GraphQL listing, PR actions |
| `assets/` | Single-shell `index.html`, `markdown.js`, offline `review-tools.js` & `markdown-it.js`, icons/manifest |
| `scripts/verify-*.py`, `scripts/test*` | Automated unit, CLI, Hub, UI, E2E, Perf, and GET-only live suites |
| `.agents/skills/verify-show-me-change/` | Authoritative 7-in-1 verification runner, playbooks, and 20-role QA matrix |

## Commands

```bash
python3 scripts/hub.py --root ~/dev --port 42739
uv run --no-project ruff check scripts
bash .agents/skills/verify-show-me-change/scripts/run-verify.sh --doctor
bash .agents/skills/verify-show-me-change/scripts/run-verify.sh --live http://127.0.0.1:42739 --out /tmp/smc-verify-run
```

## Directory Conventions

- Invoke `./scripts/review.py` and `./scripts/hub.py` from the active checkout during verification (never `~/.local/bin/show-me-change`).
- Keep `.claude/skills/verify-show-me-change` symlinked to `../../.agents/skills/verify-show-me-change`.
- Review state persists under `<repo>/.git/show-me-change/`; Hub metadata caches under `~/.cache/show-me-change/`.
