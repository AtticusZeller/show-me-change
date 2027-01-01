# Show Me Change 分主题实战验证手册（By-Theme Playbook）

环境要求、7 合一门禁命令、隔离边界与 `42739` 只读铁律统一见 [SKILL.md](../SKILL.md)。本手册按 7 大主题沉淀现役回归契约与历史漏测教训，供按改动面路由使用。

---

## Runtime Playbook

下表是验收标准。**门禁**列出 `scripts/verify-ui.py` 已执行的检查；**专项**需另行复测，不计入七套件的 `passed`。写入、延迟响应和触控提交只在隔离仓内执行，线上只读。下表截图路径相对 `<out>/evidence/ui/`。

| 场景 | 验收标准 | 门禁证据与专项补充 |
|---|---|---|
| 长代码 | Wrap 默认开启，连续 300 个字符不产生横向滚动 | QA-03：`1366/code-wrap.png`；检查 `.diff-body` 自身的 `scrollWidth <= clientWidth`。关闭后可横滚，重开恢复。 |
| 代码遮挡 | 悬停后无浮动文件评论按钮，正文右侧可点击 | QA-03：`1366/w12-code-card-hover.png`，验证首行右侧能接收点击；`⋯ → Add file comment` 仍可提交。Markdown 模式按钮见 QA-05。 |
| Diff 间距 | 首尾代码行上下留白均为 0px | QA-03：门禁测量新增文件首尾行与 Diff 容器的距离；专项用整文件删除再测，保留标题分隔线。`Full`、预览和差异块分隔条不套用此规则。 |
| Overview 重叠 | 悬停背景不越界，无原生评论提示遮挡正文 | QA-08：普通条目与场景均无整行 `title`；`1366/scene-1366.png`、`1366/scene-360.png` 核对场景悬停背景在卡片内且左右等距。专项复测两种条目的点击、键盘评论和双击选字。 |
| 多行评论 | 正反向拖选、长行与空行、草稿隔离、保存后 CLI 读回及回跳正确 | QA-09、QA-12：`1366/diff-range-comment.png`。在 `scripts/app.py` 从第 4 行反拖到第 2 行，输入后 `Esc`；单击第 2 行应为空，再正拖至第 4 行应恢复，换行长串只算一行。提交后 `comments` 核对 `source_line=2`、`source_end=4`、`side=new` 和完整 `quote`，`Comments` 显示 `Lines 2–4` 并跳到末行。跨提交范围隔离见 QA-11。 |
| 非法选区 | 跨文件、跨差异块不创建评论 | QA-09：跨界松手后无输入框，不退化为单行。展开补充的上下文行不属于原始补丁选区。 |
| 手机触控 | 行号拖选可提交多行评论，提交按钮位于视口内 | QA-04：`390/diff-range-comment.png`。从文件抽屉选 `example.txt`，触控拖选第 1–2 行，填入正文后立即轻触提交，CLI 读回两行。正文滑动另做专项复测。 |

### 门禁：评论与遮挡回归

- **QA-14，迟到响应**：让第一条评论在服务端保存，暂扣成功响应。在另一选区起草第二条；另测 `Esc` 后重开原选区并输入新内容。放行旧响应，第一条只保存一次。新框仍紧跟所选末行、保持焦点，关闭并刷新后重选仍有新稿。
- **QA-11，跨范围串稿**：准备两个提交，使 `All commits` 和末次提交的同一文件、同一 `line` / `end_line` 对应不同原文。完整范围写稿后 `Esc`，切到单提交再拖选应为空；提交独立正文后切回并刷新，原稿应保留。CLI 读回分别核对 `quote` 和提交范围。
- **QA-04，双指误选**：一指按行号、另一指按正文，双指滑动；另测拖选中途加入第二指。两种操作均取消选区，不残留高亮或弹出草稿，下一次单指拖选仍可用。
- **QA-05，Markdown 遮挡**：新增 `.md`，首行放连续 300 字符，打开 Wrap 并悬停。`Source/Preview` 在文件标题栏内，第二个视觉行右侧可点击。对照 `1366/markdown-source-781.png` 和 `1366/markdown-source-1440.png`；专项补测 `780×700` 紧凑工具栏与断点切换。

### 专项：交互稳定性与流畅度

- **QA-14**：双窗口交替提交时保留另一窗口的草稿。插入新行改变 `head` 后，旧范围只发一次提交，预期 `400` 且保留原文，不静默重发。另在同页做 200 轮“拖选 → 输入 → Esc → 反向重开 → 丢弃”，核对恢复内容、残留选区、误提交和前后延迟。
- **QA-17**：独占浏览器运行 4,000 行 Diff（其中 1,000 行各 334 字符）。分别采样末次移动到高亮、松手到聚焦、键入、滚动与 Wrap 切换；记录样本数、p50、p95、最大值和超过 50ms 的主线程长任务。报告浏览器、视口、计时起止与失败样本。交互测量独立于首屏 SLA，不把整段手势时长当作响应延迟。
- **QA-18**：区分 Chromium 触控模拟和真机。正文上滑应滚动页面，不得弹出评论框。长按、双击选字或拖动后极快点按提交若失败，记录 `pointerup`、`click`、`submit` 和网络请求，使用纯 HTML 对照；两边都失败时标记待真机确认，不算通过。

---

## 主题 1：单壳 `Reviews` 边栏、纯 PR Hub、同步浮层与 SWR 传输层

### 回归防线与教训
1. **单壳零刷新切换与聚焦铺满**：`assets/index.html` 通过 SSR `<script id="hubBoot">` 注入首屏数据，左侧 `#hubSidebar` 支持 `pushState` 零整页刷新切换 PR 与 `popstate` 前进/后退，连续 0ms 快切多条 PR 必须稳定落定最终 PR（不得卡死在 `Loading...`）；点击 `#focusToggleBtn`（`⤢` / `[`）折叠边栏时 `#workspacePane` 必须展开至 `>= 95%` 视口宽度，不得被 CSS Grid 挤压。
2. **同步失败浮层 `#hubSyncPop` 防遮挡与防穿透**：`#hubSyncPop` 必须位于 `#hubPopBackdrop` 之上确保 `#hubRetrySyncBtn` 可点；二次点击或聚焦 `#hubSyncBtn` 二次按 `Enter` 仅关闭浮层不发 `POST /api/sync`，点击外侧 PR 行不可穿透切换 PR。
3. **纯 GitHub PR 路由、四分组与 PR Stack**：仅展示 GitHub PR（`/r/OWNER/REPO/pr/N/`；缺尾斜杠 `301` 补全，`/local/` 路由返 `404` 英文错误体）；按同仓 `baseRefName`/`headRefName` 串联可折叠 PR Stack（跨仓 `isCrossRepository` 与 `baseRefName === headRefName` 不得入栈父索引），可合并 PR 与根 PR 可合并的 Stack 归入 `Ready to merge`，冲突/草稿/受阻 PR 归入 `Open` 并标示阻塞徽标，归档仓库 PR 归入 `Closed` 并标示 `Archived`，不得混入 `Ready to merge` 或 `Open`。
4. **Hover 预热零副作用与暖态 SLA**：悬停未打开 PR 触发 `/api/state?prefetch=1` 须返 `204` 且零磁盘 `.sqlite3` 落盘；HTTP/1.1 Keep-Alive + `gzip` + SWR 暖态 `/api/state < 150ms`。
5. **外部合并与元数据优先级**：详情或列表确认 PR 已合并后，顶栏和侧栏应同步显示 `Merged`，迟到的 `Open` 响应不得让其回到 `Ready to merge` 或 `Open`；`#hubSyncBtn` 与 `/api/state` 按最新到达顺序更新活跃 PR 元数据（含草稿转正与 `reviewDecision` 清空为 `null`）。
6. **桌面 PWA 安装、回环反代与单测隔离**：
   - **清单与安装按钮**：核对 Hub 与单 PR 均提供 `/manifest.webmanifest`（`application/manifest+json`、ETag `304`、`display: standalone`、`display_override`、`launch_handler.client_mode` 含 `focus-existing`、`192x192`/`512x512` 图标）。`#installAppBtn` 在 Hub 位于 `#hubHead`（窄屏随侧栏/抽屉保留，不受 `<= 780px` `.chrome-right` 隐藏规则影响），在单 PR 位于 `.chrome-right` 且在 `<= 780px` 隐藏；合成 `beforeinstallprompt` 后显现、点击触发单次 `prompt()` 后隐藏、`appinstalled` 弹 `App installed` Toast，已安装独立应用态（`standalone`/`minimal-ui`/`window-controls-overlay`/`navigator.standalone`）保持隐藏。
   - **回环与反代验证**：按 `AGENTS.md` 的规则，在隔离测试中核对 `127.0.0.1` 和 `localhost` 的回环访问、`tailscale serve` 反代访问，以及转发头不生效时的常规 `Host` / `Origin` 校验。
   - **单测隔离**：隔离 `hub.Hub` 单测须禁用后台同步（`next_sync` + stub `refresh`），并以隔离 spy `gh` 或调用记录确认 0 次真实 `gh` 调用。

### 验证手法与证据
- `verify-hub.py` 账号清单样例：仓库来自 GitHub，`--root` 只匹配本地检出；无检出的私仓首次打开时才拉取 Git 对象，撤权后旧链接返回 `404`。
- 隔离 Hub（含 mock `gh`、≥2 仓库、`OPEN`/`MERGED`、PR Stack、跨仓 Fork PR、阻塞 PR 与归档 PR）+ `verify-live.py` 4 视口只读巡检：核对零刷新切 PR 与 0ms 连续快切（`window.__hubShellToken` 不变）、`#focusToggleBtn` 折叠/恢复宽度、四分组展开与 PR Stack 折叠/搜索、仓库胶囊精确筛选、`#hubSearchInput`/`Esc`、Sync 失败浮层（含键盘二次 `Enter`）、手机 `#hubMenuBtn` 抽屉，以及 `verify-hub.py`/`verify-ui.py` 的合成事件桌面 PWA 按钮回归与 `test_speed.py` 回环/反代边界单测。
- 证据：`1440x900-install-ready.png`（`verify-hub.py` 合成 `beforeinstallprompt` 截图）、`verify-ui.py` 单 PR 合成事件与 `standalone` 隐藏断言、`test_speed.py` 回环/反代边界单测（配隔离 spy `gh` 记录 0 次调用）、`hub-1440x900.png`、`hub-stacks-1440.png`、`hub-stacks-390.png`、`hub-390x844.png`、`hub-360x740.png`、`hub-844x390.png`、`390x844-drawer.png`；HTTP/1.1 + `gzip` + ETag `304`、`max_warm_state_ms < 150`、`/local/ -> 404`、`pageerror=0`。（现有自动化仅用合成事件与本机回环，未覆盖：真实桌面 Chrome 安装交互、OS 快捷方式与二次启动 `focus-existing` 聚焦，真实 `tailscale serve` 守护进程端到端 `https://*.ts.net/`，以及真实跨机非回环套接字 `403`。）

---

## 主题 2：多文件 `Diff` 流、悬停 Markdown 预览折叠、上下文展开与三态阅读

### 回归防线与教训
1. **三态模式（`diff` / `preview` / `full`）、标题栏切换与 `0px` 留白**：`.card-float-tools` 位于文件标题栏 `.file-head-actions` 内（不覆盖代码正文）；在支持悬停的非紧凑视口默认隐藏（`opacity: 0; pointer-events: none`）且仅卡片悬停或 `:focus-visible` 显现（点击离开即隐藏），无悬停宽屏触控（`@media (hover: none)`）常显，紧凑视口隐藏并改由 `#mMode` 处理；纯图标 `[</>|doc]` `.float-mode-pill` **仅渲染在 Markdown 卡片**（`isMd` 后缀集见 `AGENTS.md`，`diff` / `preview` 切换，tooltip `Show source diff` / `Show Markdown preview`）；非 Markdown 源码卡片在 `diff` 模式下 `.float-mode-pill` 数为 `0` 且隐藏 `.card-float-tools`（紧凑工具栏 `#mMode` 仍提供 `Diff`/`Full`，已移除右上悬浮文件评论按钮），文件级批注经卡片 `⋯` 菜单 `Add file comment` 或点击已展开未改行行号（`.lno[data-ctx-line]`）打开；`full` 由卡片 `⋯` 菜单 `View full file` 进入并配标题栏 `.float-back-diff` 返回 `diff`。`.diff-body` 上下留白为 `0px`（保留 `.file-head` `1px` 分隔线，`.raw-body` 维持 `6px 0 12px`）。
2. **Markdown `preview` 折叠与差异高亮边界**：`preview` 复用 `assets/markdown.js` `renderMarkdownDiffPreview`，未改块与未改表格行折叠为 `.md-preview-fold`（点击展开），单行替换段落标记 `.md-diff-mod`，修改表格带琥珀色左边框 `.table-wrap.md-diff-table-mod` 与 `thead` 差异底色；真实含相对链接、YAML frontmatter（HTML 转义防 XSS）、同文件/跨文件 `#锚点`（`rect.top >= headBottom`）与 8+ 列宽表格（`.table-wrap` 横滚）零崩溃。
3. **单 RTT `/api/diffs`、`↕ N unchanged lines` 展开与底部 Scroll-Spy**：初始 Diff 流收敛为单次 `GET /api/diffs`（`diffs=1, range=0`）；多块差异点击 `.hunk-expand-pill` 通过 `/api/file` 展开 `.dline.ctx-expanded`；滚到底部后侧栏必须锁定最后一个文件，不得被 `spyObserver` 回跳至倒数第二个文件。
4. **折叠未加载卡片评论与 `>3000` 行大文件对齐**：对已折叠且尚未加载的卡片执行 `⋯ -> Add file comment` 后，异步展开加载完成时 `.file-comments-slot .composer` 必须保持打开不丢失；`.raw-chunk-row` 的 `.rn` 与 `.rc` 保持一致 `20px` 行高防行号漂移。
5. **默认长行折行与 `Wrap` 开关**：Diff 默认开启 `#fileStream.wrap-lines` 在卡片内折行（连续长字符亦不横向溢出），桌面子工具栏与手机 `.m-bar` 的 `[data-wrap-lines]`（默认 `aria-pressed="true"`）可切换单行横滚并保留批注草稿；行号 `.lno` 与 `.line-comment-btn` 顶齐首行，`.raw-body` 与 `.md-body` 保持原样。

### 验证手法与证据
- 验证 ≥10 文件多级目录 PR（含多 hunk 源码、复杂 Markdown、>3000 行大文件与 >200 字符长行）：核对单次 `/api/diffs`、`Files N` 折叠、`Filter files...` + `Esc`、仅 Markdown 悬停切换与 `.md-preview-fold`/`.md-diff-mod`、源码 `⋯ -> View full file` + `Back to diff`、`↕ N unchanged lines` 展开、底部 Scroll-Spy、折叠卡片 `Add file comment`、`☐ Reviewed` 自动折叠与橙色 `.stale-pill` 闭环。
- 证据：`desktop-multi-file-stream.png`、`desktop-collapsed.png`、`w9c-md-preview.png`、`w12-code-card-hover.png`、桌面 `1366/code-wrap.png`（1440×900）、`1366/markdown-source-781.png`、`1366/markdown-source-1440.png`、`pr-*-md-preview-1440x900.png`；`diffs=1, range=0`、`.diff-body` 上下间距 `[0, 0]`、首行右侧可点击、XSS `<strong>` 为 `0`、锚点无遮挡。

---

## 主题 3：双栏 `Overview`、PR 胶囊菜单、通用批注与归档只读态

### 回归防线与教训
1. **双栏布局、去重文件树与共享主题 `Undo`**：默认落入 `.overview-layout`，左侧呈现无边框中文主题摘要（点击 `Mark all reviewed` 若联级影响共享文件主题，Toast 提示影响主题数并提供 `Undo` 按钮一键还原）、可折叠 `PR Description`（内链 PR 自动渲染 `.pr-ref-pill`，支持 `#prHoverCard` 悬停预览与零刷新跳转）、底部 `#ovCommentForm`（`Leave a comment...` 创建 `#ovGeneralThreads` 通用批注）与 `Activity`；右侧 `.ov-rail` 展示按主题去重或语义分组缩进树，严禁出现 `(root)` 或同一共享文件重复项。
2. **PR 胶囊下拉菜单与高危二次确认**：点击 `#prGhBtn` 弹出 `#prPillMenu`（`Open in GitHub`、`Copy GitHub URL`、`Copy branch name`、`Copy checkout command`、`Copy pull request number` 等，`Esc` 关闭）；`Merge` 与 `Close PR` 必须二次确认（确认前 0 次 `gh` 调用，全站无 `Approve` 按钮），操作后左侧边栏即时迁组。
3. **归档与只读边界**：归档 PR 顶栏仅显示唯一一枚 `.pr-state-pill.archived`（`#heroArchivedPill`）与 `#prGhBtn`（0 个 GitHub PR 写操作按钮），直接 `POST /api/pr/*` 或带 `description_line` 的 `POST /api/comments` 返回 HTTP `400` 英文友好提示（不泄露 GraphQL/堆栈），本地通用批注与已阅进度仍可写入；`READ`/`TRIAGE` 权限显示 `Read-only`。
4. **PR 描述中的折叠区**：`<details>` 与 `<summary>` 同行或分行时都应生成可独立开合的折叠区。正文按 Markdown 渲染，代码示例和其他原始 HTML 仍按文本显示。
5. **Summary 中的 Mermaid 图**：`mermaid` 围栏按需加载本地渲染器。独立分组按源码顺序等宽排列，`LR` 箭头向右；核对中文标题、独立节点、虚线和后续标题。跨组连线保持原布局与节点自定义颜色。折叠边界不截断首图，点击可放大。普通代码和错误图保留源码，错误图不影响后续图；图表链接不在宿主页执行。检查 `1366/summary-mermaid-1440.png` 和 `1366/summary-mermaid-390.png`，同时验证 Markdown `Preview` 与 `Full`。
6. **Summary 段落批注**：手机轻点换行后的正文，桌面悬停整段浅色高亮，单击或按 `Enter` / `Space` 在段下输入；无常驻图标或右侧占位。双击选字、点链接、折叠或放大图表不触发批注。重复段落分别保存草稿，CLI 回读整段原文与起始行，仅写入内部 `Comments`。刷新后整段仍匹配的未解决线程按时间顺序内联可见，整段不再匹配时可见线程保留在 `#descThreads`（同段末尾续行仍可能未标服务端过期），已解决线程默认隐藏且回跳时显示。原位置引用行不再匹配（`400`/`description_changed`）和失效提交均拒绝保存，错误原因须区分，草稿保留。
7. **场景图概览与过期边界**：`.scene-map` 渲染本地 PNG 与百分比 `.scene-pin`，点图打开 `<dialog id="sceneViewer">` 支持 `Actual size`/`Fit to screen` 与 `Esc` 聚焦恢复，点 `.scene-focus` 文件胶囊直跳 Diff；`scene.head !== data.head` 时展示 `Outdated scene`，保留旧图并禁用新建场景批注、文件胶囊与整组标已阅，原有线程仍可回复、编辑、解决或删除。

### 验证手法与证据
- 隔离仓 + mock `gh` 核对去重文件树无 `(root)`、共享主题 `Mark all reviewed` 联级 Toast + `Undo`、PR 内链胶囊跳转与 `go_back()`、底部通用批注创建/回复/编辑/直接删除、PR 胶囊菜单、二次确认（确认前 0 调用、确认后带 `-R`）、左侧分组即时迁移及归档直调 POST `400`。
- 证据：`overview.png`、`w9c-pr-pill-menu-1440.png`、`w9c-pr-hover-card.png`、`w9c-overview-comment.png`、`archived-readonly.png`、`scene-1366.png`、`scene-360.png`、`scene-preview-1366.png`、`scene-conflict.png`、`scene-rewritten.png`、`summary-mermaid-1440.png`、`summary-mermaid-390.png`、`e2e/summary-draft-390.png`、`e2e/summary-thread-390.png`、`e2e/summary-thread-1440.png`。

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
1. **左槽 `💬` 独占触发与正文自由选区**：点击或双击 Diff 正文 `.code` 严禁打开 `.composer`；单击左侧行号评一行，也可在同一差异块内沿行号正向或反向拖选多行，松开在选区末行下方打开 Draft 批注卡（空输入禁用提交，输入后启用 `Comment` 提交）。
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
2. **V3 CLI 与深链稳定**：`--pr <N>`、`status --summary`、`comments` 过滤、`reply --body-file - --resolve`、多 ID `resolve`/`reopen`/`delete`（仅已解决）、`batch` 原子回滚、`update --replace --expected-head <sha>` 与场景快照 `update --replace --image <png>`（PNG 校验与 `<pr-base>/api/scene-images/<sha256>` 传输契约见 `AGENTS.md`）必须稳定；`?view=outline`、`?view=files`、`?file=...`、`?mode=preview`、`?mode=full`、`?panel=comments`、`?commit=...` 在 `reload()` 与前进/后退下不漂移。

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
