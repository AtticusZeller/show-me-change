# Show Me Change · Agent Guide

Local multi-repo GitHub PR review hub with a Linear-style single-shell UI and Agent CLI. See [README.md](README.md) for human setup, daily usage, CLI examples, and storage paths.

## Boundaries

- **Zero external runtime dependencies**: `scripts/hub.py`, `scripts/review.py`, and `scripts/github_sync.py` use Python 3.10+ stdlib only; checked-in offline browser bundles are documented in [references/runtime.md](references/runtime.md).
- **Pure GitHub PR single-shell Hub**: `assets/index.html` serves `/` and `/r/<owner>/<repo>/pr/<N>/`; `/local/` routes return `404`; archived repos stay in `Closed` with `Archived` status (`POST /api/pr/*` and `description_line` `POST /api/comments` return `400`; local general comments and reviewed state stay writable).
- **Delete & edit contract**: CLI `delete` removes resolved threads only; Web `⋯` thread menus support inline `Edit...` and direct `Delete` (`force: true`) on any comment, including unresolved threads.
- **Live isolation**: `http://127.0.0.1:42739` is strictly GET/HEAD-only. Run write and PR-action tests only in isolated temp repos with `--port 0` and mock `gh`; isolated `hub.Hub` unit tests must disable background sync (`next_sync` far future + stub `refresh`) so `GET /` never spawns real `gh` calls. Never run `pkill python` or restart the live service.
- **Worktree-safe storage & checkout invocation**: Review DBs (incl. local `scene_images` PNG blobs, never uploaded to GitHub) resolve via `git rev-parse --git-common-dir` (`<git-common-dir>/show-me-change/`), shared across worktrees. During verification, invoke `./scripts/review.py` and `./scripts/hub.py` from the active checkout (never `~/.local/bin/show-me-change`).
- **Scene & description invariants**: `update --replace --image <png>` validates PNGs (`<= 5 MiB`, `1..16,000,000` pixels, strict zlib scanlines) and serves them un-gzipped/immutable at `<pr-base>/api/scene-images/<sha256>` (Hub `/r/<owner>/<repo>/pr/<N>/api/...`, standalone `/api/...`); stale `scene.head != head` blocks new scene comments, file chips, and topic review while existing threads stay mutable. PR description comments (`description_line` + `quote`) stay local-only: server checks only the original quoted lines at `description_line` (mismatch -> `400` / `outdated_reason="description_changed"`; same-paragraph continuation lines stay `200` and non-outdated), while UI mounts visible threads inline only on whole-paragraph match and keeps others in `#descThreads` (resolved threads are hidden by default and shown when navigated to).
- **Diff & diagram invariants**: Markdown detection (`isMd`: `.md`/`.mdown`/`.markdown`/`.mkd`/`.mdx`) gates `.float-mode-pill`; `.card-float-tools` lives in `.file-head-actions` (never overlaying code; hidden on non-Markdown cards in `diff` mode and in compact viewports where `#mMode` takes over; hover/focus-only on hover-capable devices, visible without hover on wide `@media (hover: none)` screens), with `.diff-body` vertical padding `0px` and `.raw-body` `6px 0 12px`. Fenced `mermaid` blocks render on demand in a sandboxed iframe (`/mermaid.js`, `/diagram.js`) as static SVG `<img>` elements.
- **Host, proxy & manifest boundary**: `scripts/review.py` `PUBLIC_ASSETS` owns `/manifest.webmanifest` for both Hub and standalone servers; `allowed_host()` permits `localhost:<port>` for loopback peers only; `forwarded_ts_origin()` applies only on non-TLS loopback connections with single `X-Forwarded-Proto: https` and `<host>.ts.net[:port]` `X-Forwarded-Host` (direct TLS, non-loopback peers, or invalid/duplicate headers ignore `X-Forwarded-*` and fall back to normal `Host`/`Origin` checks).

## Module Map

| Path | Owns / Interfaces |
|---|---|
| `scripts/hub.py` | Multi-repo Hub HTTP server (SSR `#hubBoot` pre-compressed shell, ETag `/api/pulls`, background sync cache), `list`/`inbox` CLI |
| `scripts/review.py` | Single-PR review state, SQLite store (incl. `scene_images`), `gh` single-PR metadata & `merge`/`close`/`reopen` actions, HTTP API (public assets & host/proxy guards), V3 Agent CLI |
| `scripts/github_sync.py` | `gh api graphql` paginated/incremental repository PR list sync (`sync`) |
| `assets/` | Single-shell `index.html`, `markdown.js`, `diagram.js`, offline `review-tools.js`, `markdown-it.js` & `mermaid.js`, icons/manifest |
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
- Scene overview structure lives in [references/scene-review-spec.md](references/scene-review-spec.md); offline browser bundle rebuild commands and licenses live in [references/runtime.md](references/runtime.md).

## Enforcement

| Rule | Enforced by |
|---|---|
| Python lint rules (`pyproject.toml`) | `Lint` gate |
| Staged checkout imports, pure PR routes, UI/E2E/Perf SLAs, GET-only live guard, zero leaked PIDs | `Full 7-in-1 gate` |
| `.claude/skills/verify-show-me-change` symlink targets `../../.agents/skills/verify-show-me-change` | Code review |
| `README.md` (`<= 150` lines) & `AGENTS.md` (`<= 100` lines), zero doc drift | Code review / `repo-docs` `check-docs.sh` |
