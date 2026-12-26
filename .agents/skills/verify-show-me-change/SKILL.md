---
name: verify-show-me-change
description: Run isolated runtime verification, theme-based playbooks, and 20-role QA checks for show-me-change before shipping or reviewing changes. Use when verifying edits to review.py, hub.py, github_sync.py, assets/, or SKILL.md, or when turning an escaped bug into permanent regression coverage.
---

# Verify Show Me Change

Run repeatable, isolated runtime verification against the staged checkout so `ship-issue`, `verify-pr`, and local agents verify real behavior with inspectable evidence and zero side effects on live services.

## 1. Environment & Launch

- **Requirements**: Python 3.10+, Git, Bash, and `uv` with offline Playwright Chromium (`uv run --no-project --offline --with playwright==1.66.1`). If Chromium is not cached yet, install once with `uv run --no-project --with playwright==1.66.1 playwright install chromium`.
- **Staged-code check**: Always run from the target checkout and invoke `./scripts/review.py` / `./scripts/hub.py` directly (never `~/.local/bin/show-me-change`, which may point to another worktree). Confirm `review.__file__` and `assets/` resolve inside the active checkout before testing.
- **Isolation boundary**: Launch ephemeral servers in temporary Git repos using `--port 0` (`review.py serve --port 0`, `hub.py --port 0 --root <tmp> --cache <tmp>/cache`). Wait for the printed `http://127.0.0.1:<port>` ready line and verify `GET /api/state` or `GET /api/pulls` returns HTTP 200 before driving UI flows.
- **Live hub boundary**: `http://127.0.0.1:42739/` is strictly **read-only** (intercept/block non-GET requests in Playwright when sampling real PRs). Never seed comments, write reviews, or restart system services on live ports.

## 2. Doctor

Run the read-only preflight before executing any suite and immediately after any unexpected failure:

```bash
bash .agents/skills/verify-show-me-change/scripts/run-verify.sh --doctor
```

Doctor checks Python/Git/uv versions, staged script and asset paths, staged Python module resolution, Playwright Chromium launch (`scripts/verify-ui.py --doctor`), and read-only port `42739` status without mutating the repo or restarting services.

## 3. Scenarios & Playbook Routing

- **Author regression suite (mandatory before every PR)**:
  ```bash
  bash .agents/skills/verify-show-me-change/scripts/run-verify.sh --out /tmp/smc-verify-run
  ```
  Runs `unittest` (`scripts/test_*.py`), `scripts/test-review.sh`, `scripts/verify-hub.py`, and `scripts/verify-ui.py`, collecting `head_sha`, logs, and screenshots into the `--out` directory.
- **Verifier & real-world suite (route by changed surface)**:
  - Consult [playbooks/by-theme.md](playbooks/by-theme.md) (7 themes covering Hub, File/Diff/Markdown, Outline/Read, Commit Scope, Multi-round Comments, CLI/SKILL Contract, and Responsive/Perf).
  - Select matching daily checks from [scenarios/qa-20-matrix.md](scenarios/qa-20-matrix.md) (`QA-01`–`QA-20`).
  - **Mandatory real-world fixtures** (never rely on toy 3-line diffs alone):
    1. Markdown files containing relative links (same-file `#anchor`, cross-file `path.md#anchor`, non-PR links), YAML frontmatter, and wide multi-column tables (preventing regressions like `72e2e9d`).
    2. Multi-commit / multi-file PRs (including >1500-line files and untouched-file comment persistence across new commits).
    3. Viewports: `1440×900` (desktop), `390×844` (touch phone), `360×740` (narrow Android), and `844×390` (landscape compact bar).

## 4. Evidence & Verification Loop

- Keep raw logs, `summary.json` (tagged with `head_sha` and scenario→artifact paths), and screenshots in one external/git-ignored directory (`--out <dir>` or `/tmp/smc-verify-*`) that survives cleanup.
- **Inspect before claiming PASS**: Open every captured screenshot visually; verify `pageerror = 0`, `console.error = 0`, unexpected `HTTP >= 400 = 0`, unwanted horizontal overflow (`scrollWidth <= innerWidth`) `= 0`, and read back persisted CLI/API state after writes.
- **Closed-loop upgrade rule (turn every escaped bug into a permanent gate)**:
  1. When a bug escapes into live usage (e.g., `README.md` relative-link render crash, untouched-file comments disappearing after a new commit, mobile `#scopePop` overflow, back-button stale Hub SSR cache), reproduce it with a minimal fixture first.
  2. Record the failure pattern and red-line check in [playbooks/by-theme.md](playbooks/by-theme.md) and [scenarios/qa-20-matrix.md](scenarios/qa-20-matrix.md).
  3. Add an automated assertion to the relevant script (`test-review.sh`, `verify-ui.py`, `verify-hub.py`, or `test_*.py`) before merging the fix, then re-run `run-verify.sh` and inspect fresh evidence.

## 5. Cleanup

- Terminate **only** child PIDs started by this verification run (`kill "$pid"` / `Popen.terminate()` + `wait`). **Never** run `pkill python`, `killall`, or touch pre-existing live services on port `42739`.
- Verify zero leftover processes or listening ephemeral ports spawned by this run, delete temporary Git fixtures, and leave the `--out` evidence directory intact for review.
