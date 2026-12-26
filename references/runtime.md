# Show Me Change Runtime Verification

Runtime verification, theme playbooks, and the 20-role daily QA matrix live in the repository-local skill [verify-show-me-change](../.agents/skills/verify-show-me-change/SKILL.md) (also symlinked at `.claude/skills/verify-show-me-change`).

> Note on skill locations: the user-facing `show-me-change` workflow skill lives in the separate `skills` repository (`AtticusZeller/skills`), not at this repository's root. This repository's local skill is `.agents/skills/verify-show-me-change/SKILL.md`.

- **Repository-local verification skill**: [`.agents/skills/verify-show-me-change/SKILL.md`](../.agents/skills/verify-show-me-change/SKILL.md) (includes Playwright Chromium offline installation command and isolation rules)
- **One-command runner**:
  ```bash
  bash .agents/skills/verify-show-me-change/scripts/run-verify.sh --doctor
  bash .agents/skills/verify-show-me-change/scripts/run-verify.sh --out /tmp/smc-verify-run
  ```
- **Theme playbooks (7 themes & escaped-bug lessons)**: [`.agents/skills/verify-show-me-change/playbooks/by-theme.md`](../.agents/skills/verify-show-me-change/playbooks/by-theme.md)
- **20-role daily QA matrix (`QA-01`–`QA-20`)**: [`.agents/skills/verify-show-me-change/scenarios/qa-20-matrix.md`](../.agents/skills/verify-show-me-change/scenarios/qa-20-matrix.md)

## Offline browser bundle

The UI uses no runtime CDN or JavaScript build step; all browser bundles are checked in under `assets/`:

- `assets/review-tools.js` embeds exports from [Plannotator v0.29.54](https://github.com/backnotprop/plannotator/tree/a89feee6f4041d7ec2cc3b4cd470d71f163b04d0) (MIT) and `jsdiff` 8.0.4 (BSD-3-Clause). Rebuild via `bash scripts/build-review-tools.sh /path/to/plannotator` (Bun 1.3.12 + npm).
- `assets/markdown-it.js` is the MIT-licensed ESM build of `markdown-it` 15.0.3. Rebuild via `bash scripts/build-markdown.sh` (verifies SHA-512 before extraction).
- After rebuilding any asset, re-run `bash .agents/skills/verify-show-me-change/scripts/run-verify.sh` and inspect fresh Chromium screenshots before restarting any long-running server.
