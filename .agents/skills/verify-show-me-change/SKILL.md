---
name: verify-show-me-change
description: Run isolated runtime verification, strictly read-only live inspection, theme-based playbooks, and 20-role QA checks for show-me-change before shipping or reviewing changes. Use when verifying edits to review.py, hub.py, github_sync.py, assets/, or verification docs/skills, or when turning an escaped bug into permanent regression coverage.
---

# Verify Show Me Change

Run repeatable runtime verification against the staged checkout so `ship-issue`, `verify-pr`, and local agents verify real behavior with inspectable evidence and zero write side effects on live services.

This skill is repository-local (`.agents/skills/verify-show-me-change/SKILL.md`). The user-facing `show-me-change` workflow skill lives in the separate `skills` repository.

## 1. Environment & Boundaries

- **Requirements**: Python 3.10+, Git, Bash, and `uv` with offline Playwright Chromium (`uv run --no-project --offline --with playwright==1.66.1`). Install Chromium once if missing: `uv run --no-project --with playwright==1.66.1 playwright install chromium`.
- **Staged-code check**: Run from the target checkout and invoke `./scripts/review.py` / `./scripts/hub.py` directly (never `~/.local/bin/show-me-change`). Confirm `review.__file__` and `assets/index.html` resolve inside the active checkout.
- **Architecture contracts under test**:
  - **Linear App single-shell Reviews UI**: Single `assets/index.html` shell (`assets/hub.html` and `Approve ▾` button removed). Persistent left `Reviews` sidebar (`#hubSidebar`, `Open` / `Merged` / `Closed` groups, zero-reload `pushState` PR switching, search, repo filter, Sync failure popover, mobile `#hubMenuBtn` drawer); dual-column `Overview` with right metadata rail and `Activity`; `Diff` sub-toolbar (`Files N`, 2-line `Commits N` popover + hover card), `Filter files...`, `☐ Reviewed` auto-collapse, and orange `Modified after review` capsule (`.stale-pill`).
  - **Pure GitHub PR Hub**: Lists GitHub PRs only (`/r/<owner>/<repo>/pr/<N>/`); `Local` cards and `/local/` Hub routes return `404`; archived repo PRs stay in `Closed` with `Archived` read-only pill (zero write buttons, direct POST returns `400`).
  - **Transport & latency**: HTTP/1.1 Keep-Alive + gzip (`>= 1024 B`, `>= 3x`), SWR `/api/state` (warm `< 150 ms`), and single-RTT batch `/api/diffs` (`diffs=1`, `range=0`).
  - **Full English UI chrome**: `Reviews`, `Open` / `Merged` / `Closed`, `Overview` / `Diff` / `Comments`, `Files`, `Filter files...`, `Commits`, `Diff` / `Full`, `Reviewed`, `Modified after review`, `Mark all reviewed` / `✓ Reviewed`, `Archived`, `Read-only` (zero legacy Chinese UI labels).
- **Isolation & write boundary**: Launch ephemeral servers in temporary Git repos with `--port 0` and mock `gh` for all write/PR-action tests. Any check against live `http://127.0.0.1:42739/` is strictly **GET/HEAD-only** (Playwright context route aborts any non-GET/HEAD request as fatal); never seed comments, restart services, or call real GitHub PR write actions.

## 2. Doctor

Run read-only preflight before any suite and after any unexpected failure:

```bash
bash .agents/skills/verify-show-me-change/scripts/run-verify.sh --doctor
```

Checks Python/Git/uv, staged files and imports, `verify-e2e.py`/`verify-perf.py` availability, offline Chromium launch, and read-only port `42739` status.

## 3. 7-in-1 Runtime Verification & Playbook Routing

`run-verify.sh` orchestrates 6 isolated suites (`unittest`, `test-review`, `verify-hub`, `verify-ui`, `verify-e2e`, `verify-perf`) and 1 strictly GET-only live gate (`scripts/verify-live.py`):

```bash
# Mandatory pre-delivery full gate (6 isolated suites + GET-only live check)
bash .agents/skills/verify-show-me-change/scripts/run-verify.sh --live http://127.0.0.1:42739 --out /tmp/smc-verify-run

# Isolated suites only (when no live Hub is running)
bash .agents/skills/verify-show-me-change/scripts/run-verify.sh --out /tmp/smc-verify-run

# Read-only live inspection only (4 viewports + up to --max-prs Open PRs)
bash .agents/skills/verify-show-me-change/scripts/run-verify.sh --live-only http://127.0.0.1:42739 --out /tmp/smc-verify-live
```

- **Route deeper checks by changed surface**:
  - Consult [playbooks/by-theme.md](playbooks/by-theme.md) (7 themes: Single-shell Reviews Hub & SWR/Transport, Diff Stream / `Filter files...` / `Modified after review` / Markdown, Dual-column Overview & PR Actions / Archived, 2-line `Commits` Scope, Multi-round Comments / `.stale-banner` / `expected_item_version`, V3 CLI Contract, Responsive/Perf).
  - Select matching checks from [scenarios/qa-20-matrix.md](scenarios/qa-20-matrix.md) (`QA-01`–`QA-20`).
  - **Mandatory real-world fixtures**: Markdown with relative links, YAML frontmatter, and wide tables; multi-commit/multi-file PRs (>1500 lines, >5-file lazy jump, `Modified after review` stale pill, `Archived` read-only, mock `gh` Merge/Close/Reopen); viewports `1440×900`, `390×844`, `360×740`, `844×390`.

## 4. Pre-Delivery Evidence Loop & Cleanup

- **Inspect before declaring PASS**:
  1. Run `run-verify.sh --live http://127.0.0.1:42739 --out <dir>` and confirm exit code `0`, `leaked_pids = 0`, `write_attempts = 0`, and warm `/api/state < 150 ms` in `<out>/summary.json`.
  2. Visually open captured desktop & mobile screenshots under `<out>/evidence/` (including `evidence/live/`) to verify single-shell layout, zero overflow (`scrollWidth <= innerWidth`), zero `Local` cards, zero `Approve` button, English UI chrome, Markdown `Full` rendering, and `Archived` read-only controls.
  3. Confirm `pageerror = 0`, `console.error = 0`, unexpected `HTTP >= 400 = 0`, and read back persisted CLI/API state after isolated writes.
- **Escaped-bug closed loop**: Reproduce with a minimal fixture → record in [playbooks/by-theme.md](playbooks/by-theme.md) and [scenarios/qa-20-matrix.md](scenarios/qa-20-matrix.md) → add permanent assertion to `test-review.sh`, `verify-ui.py`, `verify-hub.py`, `verify-e2e.py`, `verify-perf.py`, `verify-live.py`, or `test_*.py` → re-run `run-verify.sh --live` and inspect fresh screenshots.
- **Cleanup**: Terminate only child PIDs spawned by this run (`kill "$pid"` / `Popen.terminate()` + `wait`). Never run `pkill python`, `killall`, or touch the live `42739` service. Verify zero leaked processes and delete temporary Git fixtures while keeping `<out>` evidence intact for review.
