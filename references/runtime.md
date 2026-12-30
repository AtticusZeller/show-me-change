# Offline Browser Bundles & Licenses

The UI runs without a runtime CDN or JavaScript build step; all browser bundles are checked in under `assets/`:

- `assets/review-tools.js` embeds exports from [Plannotator v0.29.54](https://github.com/backnotprop/plannotator/tree/a89feee6f4041d7ec2cc3b4cd470d71f163b04d0) (MIT) and `jsdiff` 8.0.4 (BSD-3-Clause). Rebuild via `bash scripts/build-review-tools.sh /path/to/plannotator` (Bun + npm; verifies SHA-512).
- `assets/markdown-it.js` is the MIT-licensed ESM build of `markdown-it` 15.0.3. Rebuild via `bash scripts/build-markdown.sh` (verifies SHA-512 before extraction).
- `assets/mermaid.js` is the MIT-licensed browser bundle of Mermaid 11.17.2. Rebuild via `bash scripts/build-mermaid.sh` (verifies SHA-512 before extraction). Only fenced `mermaid` blocks load it, in a sandboxed frame. `assets/diagram.js` handles styling and layout inside the frame. The host displays the result as an image.

After rebuilding any bundle, run the verification gate documented in [.agents/skills/verify-show-me-change/SKILL.md](../.agents/skills/verify-show-me-change/SKILL.md) and inspect fresh Chromium screenshots before restarting any long-running server.
