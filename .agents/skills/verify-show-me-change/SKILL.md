---
name: verify-show-me-change
description: Run isolated runtime verification, strictly read-only live inspection, theme-based playbooks, and 20-role QA checks for show-me-change before shipping or reviewing changes. Use when verifying edits to review.py, hub.py, github_sync.py, assets/, or verification docs/skills, or when turning an escaped bug into permanent regression coverage.
---

# Verify Show Me Change

Run repeatable 7-in-1 runtime verification against the active checkout with inspectable Chromium evidence and zero write side effects on live services.

This skill is repository-local (`.agents/skills/verify-show-me-change/SKILL.md`, symlinked at `.claude/skills/verify-show-me-change`). The user-facing `show-me-change` workflow skill lives in the separate `AtticusZeller/skills` repository.

## 1. Environment & Contracts

- **Requirements**: Python 3.10+, Git, Bash, and `uv` with offline Playwright Chromium (`uv run --no-project --offline --with playwright==1.66.1`). Install once if missing: `uv run --no-project --with playwright==1.66.1 playwright install chromium`.
- **Staged checkout**: Execute `./scripts/review.py` and `./scripts/hub.py` inside the target checkout (never `~/.local/bin/show-me-change`); verify `review.__file__` resolves inside the checkout.
- **Active architecture contracts**:
  - **Single-shell Linear Reviews UI (`assets/index.html`)**: Persistent left `Reviews` sidebar (`#hubSidebar`, `Ready to merge` / `Open` / `Merged` / `Closed` groups with collapsible branch-linked PR stacks and blocker badges, zero-reload `pushState` PR switch resilient to rapid clicks, search, repo filter, Sync failure popover with keyboard `Enter` toggle guard, `#focusToggleBtn` collapse expanding `#workspacePane` to full width, mobile `#hubMenuBtn` drawer); topbar `[repo#N]` PR pill dropdown (`#prPillMenu`), 2-step `Merge` / `Close PR` actions, and direct `Reopen PR` (zero `Approve` action).
  - **Overview**: Dual-column layout with right metadata rail (`Status`, `Reviewed X / Y files`, deduplicated `Files changed` tree without `(root)`), illustrated scenes (`Outdated scene` blocks new scene comments/chips/topic review while keeping the old diagram and mutable existing threads) or frameless topic summaries (`Mark all reviewed` + `Undo`, resolved item jump, zero native `title` tooltips on commentable rows), collapsible `PR Description` (native `<details>`/`<summary>`, on-demand sandboxed Mermaid diagrams with clip-boundary protection and `#sceneViewer` zoom, PR ref pills, and desktop/mobile paragraph commenting via `[data-description-line]` saved only to local `Comments`: server checks original quoted lines (`400`/`description_changed` on mismatch; same-paragraph continuation lines stay `200` and non-outdated), UI mounts inline only on whole-paragraph match and keeps other visible threads in `#descThreads` while resolved threads stay hidden until jumped, plus archived `400` guard), `#ovCommentForm`, and `Activity`.
  - **Diff & Comments**: Sub-toolbar (`Files N`, 2-line `Commits N`, desktop/mobile `Wrap` toggle on by default), `Filter files...`, `0px` vertical `.diff-body` padding, expandable `↕ N unchanged lines`, tri-state `diff`/`preview`/`full` modes: `.card-float-tools` inside `.file-head-actions` (never overlaying code; hover/focus-only on hover-capable non-compact viewports, visible on wide `@media (hover: none)` screens, hidden in compact viewports where `#mMode` handles mode display/switching) with `.float-mode-pill` only on Markdown (`isMd` per `AGENTS.md`, plus offline Mermaid in `preview`/`full`), hidden on non-Markdown cards in `diff` mode, file comments via `⋯ -> Add file comment` or expanded context line number, `full` via `⋯ -> View full file` + header `Back to diff`. Single-line gutter click and single-hunk forward/backward multi-line gutter drag (desktop/touch, multi-finger cancel, per-scope/range draft isolation, late-response guard), bottom scroll-spy, `☐ Reviewed` auto-collapse, `Modified after review`, and Linear threads (`Edit...`, Web direct `Delete` vs CLI resolved-only). Detailed selectors and assertions live in [playbooks/by-theme.md](playbooks/by-theme.md).
  - **Pure GitHub PR Hub & Transport**: Serves the single-shell home at `/` and PR detail routes under `/r/<owner>/<repo>/pr/<N>/` only (`/local/` returns `404`; missing trailing slash returns `301`); archived repos stay in `Closed` with `Archived` pill (`POST /api/pr/*` and `description_line` `POST /api/comments` return `400`; local general comments and reviewed state stay writable). HTTP/1.1 Keep-Alive + gzip (`>= 1024 B`, `>= 3x`), un-gzipped immutable `<pr-base>/api/scene-images/<sha256>` (route prefix & PNG limits per `AGENTS.md`), shared `/manifest.webmanifest`, loopback `localhost` and non-TLS loopback `tailscale serve` proxy fallback rules (per `AGENTS.md`), desktop PWA install UI (details in [playbooks/by-theme.md](playbooks/by-theme.md)), on-demand `/mermaid.js` & `/diagram.js`, SWR `/api/state` (warm `< 150 ms`), and single-RTT batch `/api/diffs` (`diffs=1`, `range=0`). Full English UI chrome throughout.
- **Isolation & write boundary**: Run write and PR-action tests only in ephemeral temp repos with `--port 0` and mock `gh`; isolated `hub.Hub` unit tests must disable background sync (`next_sync` + stub `refresh`) and confirm zero real `gh` calls via spy/call log. Live `http://127.0.0.1:42739/` inspection is strictly **GET/HEAD-only** (Playwright context aborts any non-GET/HEAD request as fatal); never seed comments, call real GitHub writes, or restart the live service.

## 2. Commands

```bash
# Read-only environment preflight (toolchain, all 7 staged scripts, Chromium, port 42739)
bash .agents/skills/verify-show-me-change/scripts/run-verify.sh --doctor

# Mandatory pre-delivery full gate (6 isolated suites + strictly GET-only live check)
bash .agents/skills/verify-show-me-change/scripts/run-verify.sh --live http://127.0.0.1:42739 --out /tmp/smc-verify-run

# Isolated 6 suites only, or GET-only live inspection only
bash .agents/skills/verify-show-me-change/scripts/run-verify.sh --out /tmp/smc-verify-run
bash .agents/skills/verify-show-me-change/scripts/run-verify.sh --live-only http://127.0.0.1:42739 --out /tmp/smc-verify-live
```

By default, `run-verify.sh` executes all 6 isolated suites (`unittest`, `test-review`, `verify-hub`, `verify-ui`, `verify-e2e`, `verify-perf`), and with `--live` adds the 7th GET-only live suite (`verify-live`); `--live-only` runs only `verify-live`, while `--doctor` runs read-only preflight checks and exits without running suites.

- **Deeper routing**: Consult [playbooks/by-theme.md](playbooks/by-theme.md) (7 themes & regression lessons, [Runtime Playbook](playbooks/by-theme.md#runtime-playbook)) and [scenarios/qa-20-matrix.md](scenarios/qa-20-matrix.md) (`QA-01`–`QA-20`).
- **Mandatory fixtures**: Markdown (relative links, YAML frontmatter, wide tables, folded diff preview, sandboxed Mermaid diagrams in `PR Description`/`preview`/`full`); illustrated scene PNG (`update --replace --image`, corrupted PNG rejection, same-HEAD swap conflict, amended HEAD `Outdated scene`); `PR Description` paragraph comments (`verify-e2e.py` scenario 6, duplicate-paragraph draft isolation, quoted-line `400`/`description_changed` vs `#descThreads` whole-paragraph fallback, archived `400`); multi-hunk/multi-commit PRs (>1500 lines, 300-char continuous line for default wrap + `Wrap`, single-hunk multi-line gutter drag + multi-finger cancel + late-response/per-scope draft isolation, >5-file lazy jump, `Modified after review`, `Archived` (GitHub actions & `description_line` `400`), mock `gh` Merge/Close/Reopen); desktop PWA synthetic install & loopback/proxy boundaries (`test_speed.py`, `verify-hub.py`, `verify-ui.py`); viewports `1440×900`, `390×844`, `360×740`, `844×390`.

## 3. Evidence Loop & Cleanup

1. Run `uv run --no-project ruff check scripts` (0 errors) and `run-verify.sh --live http://127.0.0.1:42739 --out <dir>`.
2. Confirm exit code `0` and inspect top-level fields in `<out>/summary.json`: `passed = true`, all 7 `suites` passed, `leaked_pids = []`, `write_attempts = []`, and `max_warm_state_ms < 150`.
3. Visually inspect desktop & mobile screenshots under `<out>/evidence/` (including `evidence/live/`) for single-shell layout, zero horizontal overflow (`scrollWidth <= innerWidth`), English chrome, hover-only (on hover-capable non-compact viewports) Markdown diff preview toggle & folding, and `Archived` GitHub-action-free controls.
4. Confirm `pageerror = 0`, `console.error = 0`, unexpected `HTTP >= 400 = 0`, and persisted CLI/API read-back after isolated writes.
5. **Escaped-bug loop**: Reproduce minimally → document in [playbooks/by-theme.md](playbooks/by-theme.md) & [scenarios/qa-20-matrix.md](scenarios/qa-20-matrix.md) → add permanent assertion to the matching suite → re-run `run-verify.sh --live` and inspect fresh screenshots.
6. **Cleanup**: Terminate only child PIDs spawned by this run (`kill "$pid"` / `Popen.terminate()` + `wait`). Never run `pkill python`, `killall`, or touch the live `42739` process. Delete temporary test output directories after review.
