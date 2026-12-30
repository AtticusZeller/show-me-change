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
  - **Overview**: Dual-column layout with right metadata rail (`Status`, `Reviewed X / Y files`, deduplicated topic or semantic indented `Files changed` tree with zero `(root)`), frameless topic summaries (`Mark all reviewed` shared-file cascade toast + `Undo`, resolved topic-item jump renders `.inline-thread[data-cid]`), collapsible `PR Description` with inline PR ref pills (`.pr-ref-pill`, `#prHoverCard`, zero-reload jump), bottom `Leave a comment...` general composer (`#ovCommentForm`), and `Activity` timeline.
  - **Diff & Comments**: Sub-toolbar (`Files N`, 2-line `Commits N` popover + `#commitHoverCard`), `Filter files...`, expandable `↕ N unchanged lines` via `/api/file`, tri-state `diff` / `preview` / `full` file modes (`?mode=preview` and `?mode=full`): hover/focus-visible icon-only `.float-mode-pill` (`[</>|doc]`, hidden by default `opacity: 0; pointer-events: none`) exclusively on `.md` cards (`preview` folds unchanged blocks/table rows via `.md-preview-fold` and highlights `.md-diff-add`/`.md-diff-del`/`.md-diff-mod` + `.table-wrap.md-diff-table-mod`); non-`.md` code cards render zero `.float-mode-pill`; `full` mode entered via card `⋯` menu `View full file` (with hover `.float-back-diff`); mobile `#mMode` displays `Source`/`Preview`/`Full` (`.md`) or `Diff`/`Full` (code). Left-gutter hover `💬` Draft comment card (code text freely selectable), collapsed card `⋯ -> Add file comment` preserving `.composer` across async load, bottom scroll-spy locking last file, `☐ Reviewed` auto-collapse, orange `Modified after review` pill (`.stale-pill`) + `.stale-banner`, and Linear thread cards with persistent `Leave a reply...` plus hover `Resolve` / `⋯` menu (`Edit...` with `Escape` closing from Save button, and direct `Delete` on any comment in Web UI; CLI `delete` remains resolved-only).
  - **Pure GitHub PR Hub & Transport**: Serves the single-shell home at `/` and PR detail routes under `/r/<owner>/<repo>/pr/<N>/` only (`/local/` returns `404`; missing trailing slash returns `301`); archived repos stay in `Closed` with `Archived` read-only pill (`POST /api/pr/*` returns `400`). HTTP/1.1 Keep-Alive + gzip (`>= 1024 B`, `>= 3x`), SWR `/api/state` (warm `< 150 ms`), and single-RTT batch `/api/diffs` (`diffs=1`, `range=0`). Full English UI chrome throughout.
- **Isolation & write boundary**: Run write and PR-action tests only in ephemeral temp repos with `--port 0` and mock `gh`. Live `http://127.0.0.1:42739/` inspection is strictly **GET/HEAD-only** (Playwright context aborts any non-GET/HEAD request as fatal); never seed comments, call real GitHub writes, or restart the live service.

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
- **Mandatory fixtures**: Markdown with relative links, YAML frontmatter, wide tables, and folded diff preview highlights (`.md-diff-add`/`.md-diff-del`/`.md-diff-mod`); multi-hunk/multi-commit PRs (>1500 lines, >5-file lazy jump, `Modified after review`, `Archived` read-only, mock `gh` Merge/Close/Reopen); viewports `1440×900`, `390×844`, `360×740`, `844×390`.

## 3. Evidence Loop & Cleanup

1. Run `uv run --no-project ruff check scripts` (0 errors) and `run-verify.sh --live http://127.0.0.1:42739 --out <dir>`.
2. Confirm exit code `0` and inspect top-level fields in `<out>/summary.json`: `passed = true`, all 7 `suites` passed, `leaked_pids = []`, `write_attempts = []`, and `max_warm_state_ms < 150`.
3. Visually inspect desktop & mobile screenshots under `<out>/evidence/` (including `evidence/live/`) for single-shell layout, zero horizontal overflow (`scrollWidth <= innerWidth`), English chrome, hover-only Markdown diff preview toggle & folding, and `Archived` read-only controls.
4. Confirm `pageerror = 0`, `console.error = 0`, unexpected `HTTP >= 400 = 0`, and persisted CLI/API read-back after isolated writes.
5. **Escaped-bug loop**: Reproduce minimally → document in [playbooks/by-theme.md](playbooks/by-theme.md) & [scenarios/qa-20-matrix.md](scenarios/qa-20-matrix.md) → add permanent assertion to the matching suite → re-run `run-verify.sh --live` and inspect fresh screenshots.
6. **Cleanup**: Terminate only child PIDs spawned by this run (`kill "$pid"` / `Popen.terminate()` + `wait`). Never run `pkill python`, `killall`, or touch the live `42739` process. Delete temporary test output directories after review.
