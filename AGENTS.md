# Show Me Change · Agent Guide

Local multi-repo GitHub PR review hub with a Linear-style single-shell UI and Agent CLI. See [README.md](README.md) for human setup, daily usage, CLI examples, and storage paths.

## Boundaries

- **Zero external runtime dependencies**: `scripts/hub.py`, `scripts/review.py`, and `scripts/github_sync.py` use Python 3.10+ stdlib only; checked-in offline browser bundles are documented in [references/runtime.md](references/runtime.md).
- **Pure GitHub PR single-shell Hub**: `assets/index.html` serves `/` and `/r/<owner>/<repo>/pr/<N>/`; `/local/` routes return `404`; archived repos stay in `Closed` with read-only `Archived` status (`POST /api/pr/*` returns `400`).
- **Delete & edit contract**: CLI `delete` removes resolved threads only; Web `⋯` thread menus support inline `Edit...` and direct `Delete` (`force: true`) on any comment, including unresolved threads.
- **Live isolation**: `http://127.0.0.1:42739` is strictly GET/HEAD-only. Run write and PR-action tests only in isolated temp repos with `--port 0` and mock `gh`. Never run `pkill python` or restart the live service.
- **Worktree-safe storage & checkout invocation**: Review DBs resolve via `git rev-parse --git-common-dir` (`<git-common-dir>/show-me-change/`), shared across worktrees. During verification, invoke `./scripts/review.py` and `./scripts/hub.py` from the active checkout (never `~/.local/bin/show-me-change`).

## Module Map

| Path | Owns / Interfaces |
|---|---|
| `scripts/hub.py` | Multi-repo Hub HTTP server (SSR `#hubBoot` pre-compressed shell, ETag `/api/pulls`, background sync cache), `list`/`inbox` CLI |
| `scripts/review.py` | Single-PR review state, SQLite store, `gh` single-PR metadata & `merge`/`close`/`reopen` actions, HTTP API, V3 Agent CLI |
| `scripts/github_sync.py` | `gh api graphql` paginated/incremental repository PR list sync (`sync`) |
| `assets/` | Single-shell `index.html`, `markdown.js`, offline `review-tools.js` & `markdown-it.js`, icons/manifest |
| `scripts/verify-*.py`, `scripts/test*` | Automated unit, CLI, Hub, UI, E2E, Perf, and GET-only live suites |
| `.agents/skills/verify-show-me-change/` | 7-in-1 verification runner (`run-verify.sh`), playbooks, and 20-role QA matrix |

## Gate Commands

| Check | Command |
|---|---|
| Lint | `uv run --no-project ruff check scripts` |
| Verify preflight | `bash .agents/skills/verify-show-me-change/scripts/run-verify.sh --doctor` |
| Full 7-in-1 gate | `bash .agents/skills/verify-show-me-change/scripts/run-verify.sh --live http://127.0.0.1:42739 --out /tmp/smc-verify-run` |

## Workflow Hooks

- Load [.agents/skills/verify-show-me-change/SKILL.md](.agents/skills/verify-show-me-change/SKILL.md) (symlinked at `.claude/skills/verify-show-me-change`) before shipping or reviewing changes to `scripts/`, `assets/`, or verification docs.
- User-facing `show-me-change` workflow skill lives in the separate `AtticusZeller/skills` repository.
- Offline browser bundle rebuild commands and licenses live in [references/runtime.md](references/runtime.md).

## Enforcement

| Rule | Enforced by |
|---|---|
| Python lint rules (`pyproject.toml`) | `uv run --no-project ruff check scripts` |
| Staged checkout imports, pure PR routes, UI/E2E/Perf SLAs, GET-only live guard, zero leaked PIDs | `bash .agents/skills/verify-show-me-change/scripts/run-verify.sh --live http://127.0.0.1:42739` |
| `.claude/skills/verify-show-me-change` symlink targets `../../.agents/skills/verify-show-me-change` | Code review |
| `README.md` (`<= 150` lines) & `AGENTS.md` (`<= 100` lines), zero doc drift | Code review / `repo-docs` `check-docs.sh` |
