# Show Me Change 分主题实战验证手册（By-Theme Playbook）

环境要求、7 合一门禁命令、隔离边界与 `42739` 只读铁律统一见 [SKILL.md](../SKILL.md)。本手册按 7 大主题沉淀现役回归契约与历史漏测教训，供按改动面路由使用。

---

## 主题 1：单壳 `Reviews` 边栏、纯 PR Hub、同步浮层与 SWR 传输层

### 回归防线与教训
1. **单壳零刷新切换与聚焦铺满**：`assets/index.html` 通过 SSR `<script id="hubBoot">` 注入首屏数据，左侧 `#hubSidebar` 支持 `pushState` 零整页刷新切换 PR 与 `popstate` 前进/后退；点击 `#focusToggleBtn`（`⤢` / `[`）折叠边栏时 `#workspacePane` 必须展开至 `>= 95%` 视口宽度，不得被 CSS Grid 挤压。
2. **同步失败浮层 `#hubSyncPop` 防遮挡与防穿透**：`#hubSyncPop` 必须位于 `#hubPopBackdrop` 之上确保 `#hubRetrySyncBtn` 可点；二次点击 `#hubSyncBtn` 仅关闭浮层不发 `POST /api/sync`，点击外侧 PR 行不可穿透切换 PR。
3. **纯 GitHub PR 路由与归档分组**：仅展示 GitHub PR（`/r/OWNER/REPO/pr/N/`；缺尾斜杠 `301` 补全，`/local/` 路由返 `404` 英文错误体）；归档仓库 PR 归入 `Closed` 并标示 `Archived`，不得混入 `Open`。
4. **Hover 预热零副作用与暖态 SLA**：悬停未打开 PR 触发 `/api/state?prefetch=1` 须返 `204` 且零磁盘 `.sqlite3` 落盘；HTTP/1.1 Keep-Alive + `gzip` + SWR 暖态 `/api/state < 150ms`。

### 验证手法与证据
- 隔离 Hub（含 mock `gh`、≥2 仓库、`OPEN`/`MERGED` 与归档 PR）+ `verify-live.py` 4 视口只读巡检：核对零刷新切 PR（`window.__hubShellToken` 不变）、`#focusToggleBtn` 折叠/恢复宽度、三分组展开、仓库胶囊精确筛选、`#hubSearchInput`/`Esc`、Sync 失败浮层与手机 `#hubMenuBtn` 抽屉。
- 证据：`hub-1440x900.png`、`hub-390x844.png`、`hub-360x740.png`、`hub-844x390.png`、`390x844-drawer.png`；HTTP/1.1 + `gzip` + ETag `304`、`max_warm_state_ms < 150`、`/local/ -> 404`、`pageerror=0`。

---

## 主题 2：多文件 `Diff` 流、悬浮 `Source/Preview`、上下文展开与 Markdown

### 回归防线与教训
1. **悬浮模式切换取代静态头按钮**：`.file-head` 内不得出现静态 `.file-mode`；卡片悬浮工具栏 `.card-float-tools` 按文件类型提供 `[Source | Preview]`（Markdown，含 `.md-diff-add`/`.md-diff-del` 可视化差异高亮）或 `[Diff | Full]`（源码）及圆形文件批注按钮 `.float-comment-btn`。
2. **复杂 Markdown 渲染边界**：真实含相对链接、YAML frontmatter（超长字段 + HTML 转义防 XSS）、同文件/跨文件 `#锚点`（`rect.top >= headBottom`）与 8+ 列宽表格（`.table-wrap` 容器横滚、首列代码不竖折）的 `.md` 必须零崩溃。
3. **单 RTT `/api/diffs` 与 `↕ N unchanged lines` 展开**：初始 Diff 流收敛为单次 `GET /api/diffs`（`diffs=1, range=0`）；多块差异点击 `.hunk-expand-pill` 通过 `/api/file` 展开 `.dline.ctx-expanded` 上下文。
4. **`>3000` 行大文件行号对齐**：`.raw-chunk-row` 的 `.rn` 与 `.rc` 保持一致 `20px` 行高，防止底部行号漂移。

### 验证手法与证据
- 验证 ≥10 文件多级目录 PR（含多 hunk 源码、复杂 `.md`、>3000 行大文件与 >200 字符长行）：核对单次 `/api/diffs`、`Files N` 折叠、`Filter files...` + `Esc`、悬浮 `Source/Preview` 差异高亮、`↕ N unchanged lines` 展开、`☐ Reviewed` 自动折叠与橙色 `.stale-pill`（`Modified after review`）闭环。
- 证据：`desktop-multi-file-stream.png`、`desktop-collapsed.png`、`w9c-md-preview.png`、`pr-*-md-full-1440x900.png`；`diffs=1, range=0`、XSS `<strong>` 为 `0`、锚点无遮挡。

---

## 主题 3：双栏 `Overview`、PR 胶囊菜单、通用批注与归档只读态

### 回归防线与教训
1. **双栏布局与语义 `Files changed` 树**：默认落入 `.overview-layout`，左侧呈现无边框中文主题摘要（`Mark all reviewed` / `✓ Reviewed`）、可折叠 `PR Description`（内链 PR 自动渲染 `.pr-ref-pill`，支持 `#prHoverCard` 悬停预览与零刷新跳转）、底部 `#ovCommentForm`（`Leave a comment...` 创建 `#ovGeneralThreads` 通用批注）与 `Activity`；右侧 `.ov-rail` 展示语义缩进树（`Implementation` / `Documentation` / `Tests` 等），严禁出现 `(root)`。
2. **PR 胶囊下拉菜单与高危二次确认**：点击 `#prGhBtn` 弹出 `#prPillMenu`（`Open in GitHub`、`Copy GitHub URL`、`Copy branch name`、`Copy checkout command`、`Copy pull request number` 等，`Esc` 关闭）；`Merge` 与 `Close PR` 必须二次确认（确认前 0 次 `gh` 调用），操作后左侧边栏即时迁组。
3. **归档与只读边界**：归档 PR 仅显示唯一一枚 `.pr-state-pill.archived`（`#heroArchivedPill`）与 `#prGhBtn`，0 写操作按钮，直接 `POST /api/pr/*` 返回 HTTP `400` 英文友好提示（不泄露 GraphQL/堆栈）；`READ`/`TRIAGE` 权限显示 `Read-only`。

### 验证手法与证据
- 隔离仓 + mock `gh` 核对语义树无 `(root)`、PR 内链胶囊跳转与 `go_back()`、底部通用批注创建/回复/编辑/直接删除、PR 胶囊菜单、二次确认（确认前 0 调用、确认后带 `-R`）、左侧分组即时迁移及归档直调 POST `400`。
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
2. **Web 编辑/直接删除 vs CLI 仅删已解决**：线程卡片底部常驻 `.c-reply-bar`（`Leave a reply...`），悬停展示 `Resolve` 与 `⋯`（`[data-thread-menu]`）弹出 `#floatingMenu`：Web 端支持 `Edit...`（保存显示 `(edited)`）与直接 `Delete` 任意批注（含未解决，`force: true`）；CLI `delete` 仍严格仅允许删除已解决线程。
3. **跨提交未改保留与已改双信号**：仅改文件 A 推新 commit 时，未改文件 B 保持内联批注与已阅折叠；已改文件 A 自动解除已阅展开、展示橙色 `.stale-pill`（`Modified after review`）与侧栏 `.stale-dot`，旧批注收敛至 `.stale-banner`（`Outdated comments (N)`），重勾 `Reviewed` 后胶囊消失并折叠。
4. **冲突防护与 `pendingRender`**：`expected_item_version` 或 `base` 变更返回 `400` 时仅发 1 次 `POST /api/comments` 并保留草稿；编写中后台新回复缓冲在 `pendingRender`，关闭输入框立即冲刷不丢。

### 验证手法与证据
- 由 `verify-e2e.py` 与 `verify-ui.py` 固化 3 轮跨提交闭环、左槽 Draft 提交、编辑/直接删除、冲突单次 POST 与 >5 文件懒加载 `↗` 跳转（目标行稳停视口内、侧栏 `aria-current="true"` 不被抢），收口后 `status --summary` 返回 `ready: true`。
- 证据：`w9c-draft-composer.png`、`w9c-thread-menu.png`、`e2e-report.json`（含 Wave 9C 标志位与 `f9_jump_check`）。

---

## 主题 6：V3 Agent CLI 契约与深链持久化

### 回归防线与教训
1. **纯 PR 输出契约**：`hub.py list` 与 `hub.py inbox` 仅输出 GitHub PR（URL 统一 `/r/OWNER/REPO/pr/N/`），排除未绑定 PR 的本地记录与非活跃 PR（除非 `--all`）。
2. **V3 CLI 与深链稳定**：`--pr <N>`、`status --summary`、`comments` 过滤、`reply --body-file - --resolve`、多 ID `resolve`/`reopen`/`delete`（仅已解决）、`batch` 原子回滚与 `update --replace --expected-head <sha>` 必须稳定；`?view=outline`、`?view=files`、`?file=...`、`?mode=full`、`?panel=comments`、`?commit=...` 在 `reload()` 与前进/后退下不漂移。

### 验证手法与证据
- `unittest`、`scripts/test-review.sh`、`verify-hub.py`、`verify-e2e.py` 全绿；`hub.py list/inbox` 零 `local` 键或 `/local/` 链接。

---

## 主题 7：多视口响应式与性能 SLA 预算

### 回归防线与教训
1. **响应式断点**：`≤ 900px`（`390×844`、`360×740`、`320×568`、`844×390`）下 `/` 显示全屏列表（`body.hub-list-only`），进入 PR 后左侧边栏收敛为 `#hubMenuBtn` 抽屉；`≤ 780px` 或 `max-height: 500px` 启用紧凑 `.m-bar` 与 `#mDrawer`。
2. **5 项隔离性能 SLA（`verify-perf.py`，30 文件 5 提交）**：Keep-Alive 6 请求复用同一 socket fd；`gzip >= 3.0×`；700ms 慢 `gh` 下 SWR `/api/state < 100ms`（vs `?refresh=1 >= 650ms`）；30 文件批量 `/api/diffs < 150ms`；Playwright 30 文件首屏 `< 1500ms` 且 `diffs=1, range=0`。

### 验证手法与证据
- `run-verify.sh --live` 汇总 `perf-report.json` 与 `live-report.json` 至 `summary.json`，核对 5 项 SLA 全绿、`max_warm_state_ms < 150` 与 4 视口零横向溢出。

---

## 漏测闭环 SOP

发现新缺陷时禁止“只修代码不补验证”，按 4 步闭环：
1. **最小复现**：在隔离仓 `--port 0`（或 `--live-only` 只读抽样）复现并留存证据。
2. **沉淀契约**：补入本手册对应主题与 [qa-20-matrix.md](../scenarios/qa-20-matrix.md) 对应角色。
3. **固化断言**：将确定性回归写入 `test-review.sh`、`verify-*.py` 或 `test_*.py`。
4. **全量验收**：按 [SKILL.md](../SKILL.md) 执行 `uv run ruff check scripts` 与 `run-verify.sh --live`，核对 `summary.json` 并肉眼检查 `<out>/evidence/` 截图。
