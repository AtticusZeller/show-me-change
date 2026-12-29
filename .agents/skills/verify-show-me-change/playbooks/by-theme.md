# Show Me Change 分主题实战验证手册（By-Theme Playbook）

环境要求、7 合一门禁命令、隔离边界与 `42739` 只读铁律统一见 [SKILL.md](../SKILL.md)。本手册按 7 大主题沉淀现役回归契约与历史漏测教训，供按改动面路由使用。

---

## 主题 1：单壳 `Reviews` 边栏、纯 PR Hub、同步浮层与 SWR 传输层

### 回归防线与教训
1. **单壳零刷新切换与聚焦铺满**：`assets/index.html` 通过 SSR `<script id="hubBoot">` 注入首屏数据，左侧 `#hubSidebar` 支持 `pushState` 零整页刷新切换 PR 与 `popstate` 前进/后退，连续 0ms 快切多条 PR 必须稳定落定最终 PR（不得卡死在 `Loading...`）；点击 `#focusToggleBtn`（`⤢` / `[`）折叠边栏时 `#workspacePane` 必须展开至 `>= 95%` 视口宽度，不得被 CSS Grid 挤压。
2. **同步失败浮层 `#hubSyncPop` 防遮挡与防穿透**：`#hubSyncPop` 必须位于 `#hubPopBackdrop` 之上确保 `#hubRetrySyncBtn` 可点；二次点击或聚焦 `#hubSyncBtn` 二次按 `Enter` 仅关闭浮层不发 `POST /api/sync`，点击外侧 PR 行不可穿透切换 PR。
3. **纯 GitHub PR 路由与归档分组**：仅展示 GitHub PR（`/r/OWNER/REPO/pr/N/`；缺尾斜杠 `301` 补全，`/local/` 路由返 `404` 英文错误体）；归档仓库 PR 归入 `Closed` 并标示 `Archived`，不得混入 `Open`。
4. **Hover 预热零副作用与暖态 SLA**：悬停未打开 PR 触发 `/api/state?prefetch=1` 须返 `204` 且零磁盘 `.sqlite3` 落盘；HTTP/1.1 Keep-Alive + `gzip` + SWR 暖态 `/api/state < 150ms`。
5. **外部合并**：详情或列表确认 PR 已合并后，顶栏和侧栏应同步显示 `Merged`。迟到的 `Open` 响应不得让它回到 `Open` 分组。

### 验证手法与证据
- 隔离 Hub（含 mock `gh`、≥2 仓库、`OPEN`/`MERGED` 与归档 PR）+ `verify-live.py` 4 视口只读巡检：核对零刷新切 PR 与 0ms 连续快切（`window.__hubShellToken` 不变）、`#focusToggleBtn` 折叠/恢复宽度、三分组展开、仓库胶囊精确筛选、`#hubSearchInput`/`Esc`、Sync 失败浮层（含键盘二次 `Enter`）与手机 `#hubMenuBtn` 抽屉。
- 证据：`hub-1440x900.png`、`hub-390x844.png`、`hub-360x740.png`、`hub-844x390.png`、`390x844-drawer.png`；HTTP/1.1 + `gzip` + ETag `304`、`max_warm_state_ms < 150`、`/local/ -> 404`、`pageerror=0`。

---

## 主题 2：多文件 `Diff` 流、悬停 Markdown 预览折叠、上下文展开与三态阅读

### 回归防线与教训
1. **三态模式（`diff` / `preview` / `full`）与仅 `.md` 悬停切换**：`.card-float-tools` 默认隐藏（`opacity: 0; pointer-events: none`），仅卡片悬停或 `:focus-visible` 显现（点击离开即隐藏）；纯图标 `[</>|doc]` `.float-mode-pill` **仅渲染在 `.md` 卡片**（`diff` / `preview` 切换，tooltip `Show source diff` / `Show Markdown preview`），非 `.md` 源码卡片 0 个 `.float-mode-pill`（仅保留悬停 `.float-comment-btn`）；所有文件的 `full` 完整阅读统一由卡片 `⋯` 菜单 `View full file` 进入，并配悬停 `.float-back-diff` 返回 `diff`。
2. **Markdown `preview` 折叠与差异高亮边界**：`preview` 复用 `assets/markdown.js` `renderMarkdownDiffPreview`，未改块与未改表格行折叠为 `.md-preview-fold`（点击展开），单行替换段落标记 `.md-diff-mod`，修改表格带琥珀色左边框 `.table-wrap.md-diff-table-mod` 与 `thead` 差异底色；真实含相对链接、YAML frontmatter（HTML 转义防 XSS）、同文件/跨文件 `#锚点`（`rect.top >= headBottom`）与 8+ 列宽表格（`.table-wrap` 横滚）零崩溃。
3. **单 RTT `/api/diffs`、`↕ N unchanged lines` 展开与底部 Scroll-Spy**：初始 Diff 流收敛为单次 `GET /api/diffs`（`diffs=1, range=0`）；多块差异点击 `.hunk-expand-pill` 通过 `/api/file` 展开 `.dline.ctx-expanded`；滚到底部后侧栏必须锁定最后一个文件，不得被 `spyObserver` 回跳至倒数第二个文件。
4. **折叠未加载卡片评论与 `>3000` 行大文件对齐**：对已折叠且尚未加载的卡片执行 `⋯ -> Add file comment` 后，异步展开加载完成时 `.file-comments-slot .composer` 必须保持打开不丢失；`.raw-chunk-row` 的 `.rn` 与 `.rc` 保持一致 `20px` 行高防行号漂移。

### 验证手法与证据
- 验证 ≥10 文件多级目录 PR（含多 hunk 源码、复杂 `.md`、>3000 行大文件与 >200 字符长行）：核对单次 `/api/diffs`、`Files N` 折叠、`Filter files...` + `Esc`、仅 `.md` 悬停切换与 `.md-preview-fold`/`.md-diff-mod`、源码 `⋯ -> View full file` + `Back to diff`、`↕ N unchanged lines` 展开、底部 Scroll-Spy、折叠卡片 `Add file comment`、`☐ Reviewed` 自动折叠与橙色 `.stale-pill` 闭环。
- 证据：`desktop-multi-file-stream.png`、`desktop-collapsed.png`、`w9c-md-preview.png`、`w12-code-card-hover.png`、`pr-*-md-preview-1440x900.png`；`diffs=1, range=0`、XSS `<strong>` 为 `0`、锚点无遮挡。

---

## 主题 3：双栏 `Overview`、PR 胶囊菜单、通用批注与归档只读态

### 回归防线与教训
1. **双栏布局、去重文件树与共享主题 `Undo`**：默认落入 `.overview-layout`，左侧呈现无边框中文主题摘要（点击 `Mark all reviewed` 若联级影响共享文件主题，Toast 提示影响主题数并提供 `Undo` 按钮一键还原）、可折叠 `PR Description`（内链 PR 自动渲染 `.pr-ref-pill`，支持 `#prHoverCard` 悬停预览与零刷新跳转）、底部 `#ovCommentForm`（`Leave a comment...` 创建 `#ovGeneralThreads` 通用批注）与 `Activity`；右侧 `.ov-rail` 展示按主题去重或语义分组缩进树，严禁出现 `(root)` 或同一共享文件重复项。
2. **PR 胶囊下拉菜单与高危二次确认**：点击 `#prGhBtn` 弹出 `#prPillMenu`（`Open in GitHub`、`Copy GitHub URL`、`Copy branch name`、`Copy checkout command`、`Copy pull request number` 等，`Esc` 关闭）；`Merge` 与 `Close PR` 必须二次确认（确认前 0 次 `gh` 调用，全站无 `Approve` 按钮），操作后左侧边栏即时迁组。
3. **归档与只读边界**：归档 PR 仅显示唯一一枚 `.pr-state-pill.archived`（`#heroArchivedPill`）与 `#prGhBtn`，0 写操作按钮，直接 `POST /api/pr/*` 返回 HTTP `400` 英文友好提示（不泄露 GraphQL/堆栈）；`READ`/`TRIAGE` 权限显示 `Read-only`。
4. **PR 描述中的折叠区**：`<details>` 与 `<summary>` 同行或分行时都应生成可独立开合的折叠区。正文按 Markdown 渲染，代码示例和其他原始 HTML 仍按文本显示。

### 验证手法与证据
- 隔离仓 + mock `gh` 核对去重文件树无 `(root)`、共享主题 `Mark all reviewed` 联级 Toast + `Undo`、PR 内链胶囊跳转与 `go_back()`、底部通用批注创建/回复/编辑/直接删除、PR 胶囊菜单、二次确认（确认前 0 调用、确认后带 `-R`）、左侧分组即时迁移及归档直调 POST `400`。
- 证据：`overview.png`、`w9c-pr-pill-menu-1440.png`、`w9c-pr-hover-card.png`、`w9c-overview-comment.png`、`archived-readonly.png`。

---

## 主题 4：双行 `Commits N` 弹层、悬停详情卡与单提交净差异

### 回归防线与教训
1. **双行结构与视口边界**：`Diff` 子工具栏 `#scopeToggle` 打开 `#scopePop`，每条 `.scope-commit` 含 `.scope-subj` + `.scope-meta`，桌面悬停触发 `#commitHoverCard`；移动端收敛在 `#mDrawer .m-commits` 并通过 `#mScopeClear` 一键返回 `All commits`。
2. **净差异口径一致**：中间提交增删抵消的临时文件在 `All commits` 下排除、在对应单提交下可见，与 `git diff --no-renames --numstat` / `git show --diff-merges=first-parent` 完全一致。

### 验证手法与证据
- 桌面 `1440` 与移动 `390` / `360` / `844×390` 核对弹层边界在 `[0, innerWidth]` 内、`Esc` 关闭、单提交 `/api/diffs?commit=...` 与净差异统计吻合。
- 证据：`commits-popover.png` 与 `verify-live.py` 多视口报告。

---

## 主题 5：左槽 `💬` Draft 批注、线程编辑/直接删除与多轮并发冲突

### 回归防线与教训
1. **左槽 `💬` 独占触发与正文自由选区**：点击或双击 Diff 正文 `.code` 严禁打开 `.composer`；仅左槽悬浮 `.line-comment-btn` / `.lno` 打开 Draft 批注卡（空输入禁用提交，输入后启用 `Comment` 提交）。
2. **Web 编辑/直接删除、已解决条目跳转与 `Esc` 聚焦**：线程卡片底部常驻 `.c-reply-bar`（`Leave a reply...`），悬停展示 `Resolve` 与 `⋯`（`[data-thread-menu]`）弹出 `#floatingMenu`：Web 端支持 `Edit...`（在 Inbox `.c-edit-form` 中即使焦点位于 `Save` 按钮，按 `Escape` 仍须关闭编辑表单且不退出 Inbox）与直接 `Delete` 任意批注（含未解决，`force: true`）；从 Inbox 点击已解决的 Overview 条目批注 `↗`，必须在 Overview 渲染对应 `.inline-thread[data-cid]`；CLI `delete` 仍严格仅允许删除已解决线程。
3. **跨提交未改保留与已改双信号**：仅改文件 A 推新 commit 时，未改文件 B 保持内联批注与已阅折叠；已改文件 A 自动解除已阅展开、展示橙色 `.stale-pill`（`Modified after review`）与侧栏 `.stale-dot`，旧批注收敛至 `.stale-banner`（`Outdated comments (N)`），重勾 `Reviewed` 后胶囊消失并折叠。
4. **冲突防护与 `pendingRender`**：`expected_item_version` 或 `base` 变更返回 `400` 时仅发 1 次 `POST /api/comments` 并保留草稿；编写中后台新回复缓冲在 `pendingRender`，关闭输入框立即冲刷不丢。
5. 场景换图冲突后，先重绘整图并恢复草稿，再由用户确认提交；提交改写后保留只读旧图。损坏的 PNG 不得覆盖有效场景。

### 验证手法与证据
- 由 `verify-e2e.py` 与 `verify-ui.py` 固化 3 轮跨提交闭环、左槽 Draft 提交、编辑/`Escape` 关闭/直接删除、已解决条目跳转、冲突单次 POST 与 >5 文件懒加载 `↗` 跳转（目标行稳停视口内、侧栏 `aria-current="true"` 不被抢），收口后 `status --summary` 返回 `ready: true`。
- 证据：`w9c-draft-composer.png`、`w9c-thread-menu.png`、`e2e-report.json`（含全链路标志位与 `f9_jump_check`）。

---

## 主题 6：V3 Agent CLI 契约与深链持久化

### 回归防线与教训
1. **纯 PR 输出契约**：`hub.py list` 与 `hub.py inbox` 仅输出 GitHub PR（URL 统一 `/r/OWNER/REPO/pr/N/`），排除未绑定 PR 的本地记录与非活跃 PR（除非 `--all`）。
2. **V3 CLI 与深链稳定**：`--pr <N>`、`status --summary`、`comments` 过滤、`reply --body-file - --resolve`、多 ID `resolve`/`reopen`/`delete`（仅已解决）、`batch` 原子回滚与 `update --replace --expected-head <sha>` 必须稳定；`?view=outline`、`?view=files`、`?file=...`、`?mode=preview`、`?mode=full`、`?panel=comments`、`?commit=...` 在 `reload()` 与前进/后退下不漂移。

### 验证手法与证据
- `unittest`、`scripts/test-review.sh`、`verify-hub.py`、`verify-e2e.py` 全绿；`hub.py list/inbox` 零 `local` 键或 `/local/` 链接。

---

## 主题 7：多视口响应式与性能 SLA 预算

### 回归防线与教训
1. **响应式断点与窄屏防重叠**：`≤ 900px`（`390×844`、`360×740`、`320×568`、`844×390`）下 `/` 显示全屏列表（`body.hub-list-only`），进入 PR 后左侧边栏收敛为 `#hubMenuBtn` 抽屉；`≤ 780px` 或 `max-height: 500px` 启用紧凑 `.m-bar` 与 `#mDrawer`，且带 PR 胶囊时 `#chromeStatusIcon` 隐藏避免与 `#prGhBtn` 重叠。
2. **5 项隔离性能 SLA（`verify-perf.py`，30 文件 5 提交）**：Keep-Alive 6 请求复用同一 socket fd；`gzip >= 3.0×`；700ms 慢 `gh` 下 SWR `/api/state < 100ms`（vs `?refresh=1 >= 650ms`）；30 文件批量 `/api/diffs < 150ms`；Playwright 30 文件首屏 `< 1500ms` 且 `diffs=1, range=0`。

### 验证手法与证据
- `run-verify.sh --live` 汇总 `perf-report.json` 与 `live-report.json` 至 `summary.json`，核对 5 项 SLA 全绿、`max_warm_state_ms < 150` 与 4 视口零横向溢出。

---

## 漏测闭环 SOP

发现新缺陷时禁止“只修代码不补验证”，按 4 步闭环：
1. **最小复现**：在隔离仓 `--port 0`（或 `--live-only` 只读抽样）复现并留存证据。
2. **沉淀契约**：补入本手册对应主题与 [qa-20-matrix.md](../scenarios/qa-20-matrix.md) 对应角色。
3. **固化断言**：将确定性回归写入 `test-review.sh`、`verify-*.py` 或 `test_*.py`。
4. **全量验收**：按 [SKILL.md](../SKILL.md) 执行 `uv run --no-project ruff check scripts` 与 `run-verify.sh --live`，核对 `summary.json` 并肉眼检查 `<out>/evidence/` 截图。
