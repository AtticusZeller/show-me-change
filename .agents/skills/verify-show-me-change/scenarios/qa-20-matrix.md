# Show Me Change 20 人日常 QA 分工与证据验收矩阵（QA-01 ～ QA-20）

环境要求、7 合一门禁命令、隔离与 `42739` 只读铁律及统一基线（`pageerror=0`、`console.error=0`、非预期 `HTTP >= 400 = 0`、`scrollWidth <= innerWidth`、全站英文 UI Chrome、肉眼核对截图）统一见 [SKILL.md](../SKILL.md)。

---

## QA-01：桌面端单壳 `Reviews` 边栏、PR Stack、聚焦折叠与零刷新切 PR
1. **场景**：桌面 `1440×900` 打开 `/` 自动加载左侧 `#hubSidebar` 与首条活跃 PR（优先 `Ready to merge`，其次 `Open`）、点击其他 PR 或栈内子 PR 零刷新切换（含 0ms 连续快切与 `pushState`/`popstate`）、`Ready to merge`/`Open`/`Merged`/`Closed` 四分组、同仓分支链可折叠 PR Stack（线性与多分支、排除跨仓 Fork 误挂）、冲突/受阻徽标、标题与分支名搜索、仓库胶囊筛选、`⤢`（`[`）折叠/恢复边栏。
2. **验证与证据**：核对 `window.__hubShellToken` 切换前后不变、0ms 连续快切不卡 `Loading...`；折叠后 `#workspacePane` 宽度 `>= 95%` 视口且恢复后边栏宽 `250–270px`；`/api/pulls?scope=open&slim=1` 为 HTTP/1.1 + `gzip` + ETag `304`；hover 未打开 PR 返回 `204` 且零 `.sqlite3` 落盘；验证 `#hubSyncBtn` 与 `/api/state` 元数据同步（含草稿转正与 `reviewDecision` 清空）；按[主题 1](../playbooks/by-theme.md)核对合成事件桌面 PWA 按钮与 `localhost` 回环；截图 `1440x900.png`、`1440x900-install-ready.png`、`hub-collapsed-1440.png`、`hub-stacks-1440.png`、`hub-stacks-390.png`、`evidence/live/hub-1440x900.png`（未覆盖真实 Chrome 安装与二次启动聚焦）。
3. **FAIL 红线**：切 PR 触发整页重载或快切卡死 `Loading...`；折叠边栏挤压主区；hover 生成 `.sqlite3`；归档 PR 混入 `Ready to merge` 或 `Open`；跨仓 Fork PR 劫持同仓 PR Stack；元数据同步冲突导致就绪 PR 卡在 `Open`；Hub 合成安装流程或 `/manifest.webmanifest` 回归失败。
4. **多目录样例**：`verify-hub.py` 的 Hub、`list` 与 `inbox` 使用同一组目录，`demo/alpha` 与 `Demo/alpha` 只保留首个检出及其批注。
5. **外部合并回归**：用 mock `gh` 模拟外部合并，分别让详情和列表先更新，再返回旧列表。无需刷新页面，检查顶栏与侧栏图标一致、同一 PR 只出现一次、`Open` 和 `Merged` 计数正确。

## QA-02：手机端 `Reviews` 列表/抽屉与 Sync 失败浮层防穿透
1. **场景**：手机 `390×844` / `320×568` / `844×390` 全屏列表（`body.hub-list-only`）、PR 内 `#hubMenuBtn` 抽屉与同步失败浮层 `#hubSyncPop`。
2. **验证与证据**：模拟单仓同步失败，验证首次点 `#hubSyncBtn` 弹浮层（0 次 `/api/sync`）→ 二次点 `#hubSyncBtn` 或聚焦按二次 `Enter` 关闭（0 次 `/api/sync`）→ 点外侧 PR 行不穿透跳转 → 点 `#hubRetrySyncBtn` 重试并清红点；截图 `390x844.png`、`390x844-drawer.png`、`evidence/live/hub-390x844.png`。
3. **FAIL 红线**：`#hubPopBackdrop` 遮挡 `#hubRetrySyncBtn`；二次点击或键盘二次 `Enter` 误发同步；点击外侧穿透切 PR。

## QA-03：桌面端 `Diff` 多文件流、`Wrap` 折行、三态切换与无遮挡留白
1. **场景**：`Diff` 视图 `Files N`、`Filter files...`、默认折行与 `Wrap` 开关、单次批量 `/api/diffs`（`diffs=1, range=0`）、仅 Markdown 在文件标题栏 `.file-head-actions` 悬停展示 `.float-mode-pill`（不覆盖代码正文）、非 Markdown 卡片在 `diff` 模式下隐藏 `.card-float-tools`、文件批注经 `⋯ -> Add file comment` 或已展开未改行行号、`full` 经 `⋯ -> View full file` + 标题栏 `Back to diff`、`.diff-body` `0px` 上下留白、`↕ N unchanged lines` 展开与底部 Scroll-Spy（具体选择器与 Markdown 后缀见 [by-theme.md](../playbooks/by-theme.md) 主题 2 与 `AGENTS.md`）。
2. **验证与证据**：断言 `Wrap lines` 默认开启且 300 字符连续长行自动折行（切换恢复横滚再切回并保留草稿）；断言 `.diff-body` 首尾增行间距 `[0, 0]`；断言非 Markdown 卡片 `.float-mode-pill` 与悬停可见悬浮按钮均为 `0`、首行右侧可点、`#fileStream` 内无悬浮 `Add file comment` 按钮；核对单次 `/api/diffs`、上下文展开、底部锁定与折叠卡片 `⋯ -> Add file comment` 保留 `.composer`；截图 `desktop-multi-file-stream.png`、`w12-code-card-hover.png`、桌面 `1366/code-wrap.png`（1440×900）、`evidence/live/pr-*-1440x900.png`。
3. **FAIL 红线**：退化回逐文件 `/api/range`；默认不折行或切换 `Wrap` 丢草稿；非 Markdown 卡片在 `diff` 模式出现可见悬浮控件或按钮遮挡代码；`.diff-body` 残留上下留白；`↕ N unchanged lines` 展开失败；滚到底部回跳倒数第二文件；异步加载冲掉 `.composer`。
4. [Runtime Playbook](../playbooks/by-theme.md#runtime-playbook)：Wrap 长行、正文右侧命中、首尾 0px 间距。

## QA-04：手机端代码 `Diff` 折行阅读与 `#mDrawer` 文件抽屉
1. **场景**：手机 `390×844` / `360×740` 紧凑顶栏 `.m-bar`、`#mPick` 打开 `#mDrawer`、筛选 `#mFileFilterInput`、`Wrap` 折行开关（默认开启，可切回横滚）、`#mMode` 显示与切换（Markdown 可显 `Source`/`Preview`/`Full`，点击在 `Source`/`Preview` 间切换，菜单进 `Full` 后再点回 `Preview`；源码在 `Diff`/`Full` 间切换）及关闭 Wrap 后的触屏横滑。
2. **验证与证据**：验证 `Wrap lines` 默认 `aria-pressed="true"` 且 `.diff-body` 上下间距 `[0, 0]`；验证关抽屉或滑屏后 `.composer` 为 `0`、`.file-head` `position === 'static'`、`#mMode` 文案与 `aria-pressed` 一致；自动化截图 `390/stream-diff.png`、`390/diff-range-comment.png`、`evidence/live/pr-*-390x844.png`（手机 300 字符连续代码长行需手工或独立探针补拍，不以桌面 `1366/code-wrap.png` 替代）。
3. **FAIL 红线**：关抽屉或滑屏误弹批注框；手机吸顶重叠；默认折行态下横向溢出。
4. [Runtime Playbook](../playbooks/by-theme.md#runtime-playbook)：单指拖选与提交、正文滑动、双指误选。

## QA-05：Markdown `Preview` 折叠差异高亮、相对链接、Frontmatter 与宽表格
1. **场景**：通过仅 Markdown（`isMd`）文件标题栏纯图标 `[</>|doc]`（支持悬停的非紧凑视口悬停/聚焦显现、无悬停宽屏触控常显、紧凑视口用 `#mMode`）审阅含相对链接、YAML frontmatter、8+ 列宽表格、目录 `#锚点`、单行替换段落、离线 Mermaid 图表与差异改动的 Markdown 文件，并经卡片 `⋯ -> View full file` 区分 `preview` 与 `full`。
2. **验证与证据**：核对 `.md-body.is-md-preview` 内 `.md-preview-fold` 折叠未改块/表格行、`.md-diff-add`/`.md-diff-del`/`.md-diff-mod` 高亮与 `.table-wrap.md-diff-table-mod` 琥珀色左边框、`.table-wrap` 横滚、锚点 `rect.top >= headBottom`、frontmatter 内 `strong` 节点为 `0`；截图 `w9c-md-preview.png`、`evidence/live/pr-*-md-preview-1440x900.png`。
3. **FAIL 红线**：相对链接崩溃；单行替换未标 `.md-diff-mod`；宽表格挤成单字竖条；锚点被吸顶遮挡；HTML 标签未转义；支持悬停的非紧凑桌面移开鼠标后标题栏切换器仍常驻。
4. [Runtime Playbook](../playbooks/by-theme.md#runtime-playbook)：Markdown 源码换行时的模式按钮遮挡。

## QA-06：源码 `Full` 阅读与 `>3000` 行大文件分块行号对齐
1. **场景**：源码/空/删/二进制文件通过卡片 `⋯` 菜单 `View full file`（及标题栏 `Back to diff`）切换阅读，含 3500 行大文件分块渲染（`.raw-chunk-row`）。
2. **验证与证据**：检查首尾 `.raw-chunk-row` 的 `.rn` 与 `.rc` `lineHeight === '20px'` 且高度差 `< 1px`。
3. **FAIL 红线**：大文件底部行号错位或主线程卡死。

## QA-07：双栏 `Overview`、去重 `Files changed` 树、共享主题 `Undo` 与通用批注
1. **场景**：`Overview` 主题摘要与 `Mark all reviewed`（含跨主题共享文件联级提示 + `Undo`）、可折叠 `PR Description` 与 `.pr-ref-pill` 内链胶囊、底部 `#ovCommentForm`（`Leave a comment...`）创建 PR 通用批注、右侧 `.ov-rail` 去重缩进树。
2. **验证与证据**：断言 `.ov-rail` 不含 `(root)` 且共享文件仅出现 1 次；点击共享主题 `Mark all reviewed` 弹出含 `Undo` 的 Toast 且点 `Undo` 还原所有受影响主题；悬停 `.pr-ref-pill` 显示 `#prHoverCard`、点击零刷新跳转目标 PR 并可 `go_back()`；底部提交生成 `#ovGeneralThreads .inline-thread`；往返 `Diff` 保留 `outlineScrollY`；截图 `overview.png`、`w9c-pr-hover-card.png`、`w9c-overview-comment.png`。
3. **FAIL 红线**：右侧栏出现 `(root)` 或重复共享文件；`Undo` 未还原联级状态；PR 内链胶囊触发整页刷新；底部通用批注无法提交。
4. **折叠区回归**：展开 `PR Description`，逐个点击两个折叠区的标题，检查正文显隐互不影响、加粗和代码块渲染正确，且事件属性未进入 DOM。
5. **Mermaid**：按[主题 3](../playbooks/by-theme.md)验证桌面和手机端 Summary、折叠区、无效图回退及离线放大；源码 Diff 不应加载图表脚本。
6. **正文批注**：按[主题 3](../playbooks/by-theme.md)核对 `e2e/summary-draft-390.png`、`e2e/summary-thread-390.png` 和 `e2e/summary-thread-1440.png`；确认点击第二个同文段落时只在该段下展开，刷新后折叠区内的批注不被裁切、倒序或混入通用线程。

## QA-08：`Overview` 条目内联批注、长代码换行与 `expected_item_version` 400 防护
1. **场景**：点击概览条目文本展开内联批注、双击选中长 `` `code` `` 不误弹，以及条目更新时的并发版本冲突保护。
2. **验证与证据**：双击代码保留选区不弹框；后台更新条目后提交仅发 1 次 `POST /api/comments`（400）并保留草稿；`390px` 下长标识符零溢出。
3. **FAIL 红线**：长行内代码撑宽手机页；遇 400 冲突静默去掉版本号重发。
4. 场景图与冲突回归：桌面 `1366` 与手机 `360` 切换标注、核对 `<pr-base>/api/scene-images/<sha256>`（路由与 PNG 校验见 `AGENTS.md`）不经 `gzip` 的 `immutable` PNG 与 ETag `304`、打开原图预览验证 `Actual size`/`Fit to screen` 与 `Esc` 聚焦恢复、点文件胶囊跳 Diff；同一 HEAD 换图并移动标注，核对 `400` 冲突仅 1 次 POST 且刷新图片/坐标并保留草稿；改写提交后检查 `Outdated scene` 保留旧图、禁用新建场景批注/文件胶囊/标已阅而原有线程仍可回复与编辑；导入 CRC 正确但无法解压的图片后核对原图仍可读；截图 `scene-1366.png`、`scene-360.png`、`scene-preview-1366.png`、`scene-conflict.png`、`scene-rewritten.png`。
5. [Runtime Playbook](../playbooks/by-theme.md#runtime-playbook)：普通条目与场景卡片的悬停背景和原生提示。

## QA-09：单行与多行批注、线程编辑与直接删除
1. **场景**：`Diff` 流中单击行号评一行，沿行号正反拖选同一差异块内的多行，正文可自由拖选复制；已保存线程支持底部常驻 `Leave a reply...`、悬停 `⋯` `Edit...` 与直接 `Delete` 任意批注（含未解决）。
2. **验证与证据**：点击/双击 `.code` 后 `.composer` 为 `0`；悬停 `.dline` 显示 `.line-comment-btn` → 点 `.lno` 打开 Draft 卡（空输入禁用提交）→ 提交生成 `.inline-thread` → 悬停 `⋯` 验证 `Edit...`（含 `(edited)`）与直接 `Delete` 未解决线程；验证 IME `Escape` 与手机 `.c-reply-bar` 边界不溢出；截图 `w9c-draft-composer.png`、`w9c-thread-menu.png`。
3. **FAIL 红线**：点代码正文误弹批注框；Web 端无法编辑或直接删除未解决批注；移动端回复栏超出线程气泡。
4. [Runtime Playbook](../playbooks/by-theme.md#runtime-playbook)：正反向多行拖选、单行草稿隔离、跨文件与跨差异块取消。

## QA-10：`☐ Reviewed` 自动折叠与橙色 `Modified after review` 胶囊闭环
1. **场景**：勾选 `☐ Reviewed` 自动折叠并隐藏悬浮工具栏；后续提交修改已阅文件触发解除已阅、自动展开与橙色 `.stale-pill`（`Modified after review`）+ 侧栏 `.stale-dot`，重勾后消退并折叠。
2. **验证与证据**：核对 `POST /api/reviewed`、`.stale-pill` 出现与重勾后归零、未改文件维持已阅折叠、接口失败回滚；截图 `desktop-collapsed.png`。
3. **FAIL 红线**：标已阅不折叠；改已阅文件不显示 `Modified after review`；重勾后橙色胶囊残留。

## QA-11：双行 `Commits N` 弹层、悬停详情卡与单提交净差异
1. **场景**：多提交 PR 在 `Diff` 子工具栏点 `#scopeToggle` 打开双行 `#scopePop`（`.scope-subj` + `.scope-meta`）与 `#commitHoverCard`，切单提交后用 `#scopeClear` / `#mScopeClear` 回到 `All commits`。
2. **验证与证据**：在 `1440` / `390` / `360` / `844×390` 核对弹层边界在 `[0, innerWidth]` 内、`Esc` 关闭、单提交 `/api/diffs?commit=...` 与 Git 净差异 100% 吻合；截图 `commits-popover.png`。
3. **FAIL 红线**：弹层溢出视口；切单提交统计错乱；移动端缺少清除入口。
4. [Runtime Playbook](../playbooks/by-theme.md#runtime-playbook)：完整范围与单次提交的草稿隔离。

## QA-12：`Comments` 收件箱线程操作、已解决条目跳转与 >5 文件懒加载跳转
1. **场景**：`Comments` 收件箱切换 `Unresolved`/`Resolved`、底部常驻 `Leave a reply...`、悬停 `Resolve`（含 `Undo` Toast）与 `⋯` 菜单（`Edit...` 且焦点在 Save 按钮按 `Escape` 关闭、`Reopen`、直接 `Delete`），以及 `↗` 跳回第 6–10 个懒加载文件或已解决 Overview 条目。
2. **验证与证据**：冷上下文 `?panel=comments` 点第 9 个文件批注的 `↗`，待第 8 个文件懒加载完成并静置 1 秒，校验目标行仍在视口内且侧栏 `aria-current="true"` 锁定在第 9 个文件；点已解决 Overview 条目批注 `↗` 后 Overview 渲染 `.inline-thread[data-cid]`；编辑表单聚焦 Save 按 `Escape` 仅关闭 `.c-edit-form`；切回 `Comments` 时 `window.scrollY === 0`；CLI `delete` 仍拒绝删除未解决线程；核对 `e2e-report.json` 中 `f9_jump_check`。
3. **FAIL 红线**：懒加载顶偏目标行或抢走侧栏高亮；已解决条目跳转不展示线程；Save 焦点按 `Escape` 无响应或踢出 Inbox；CLI `delete` 越权删除未解决线程。
4. [Runtime Playbook](../playbooks/by-theme.md#runtime-playbook)：多行引用、行号范围与有效未解决末行回跳（文件可用时已解决或过期文件批注跳至卡片顶部线程）。

## QA-13：URL 深链直达、刷新、`/local/` 404 与单壳前进/后退
1. **场景**：直达并 `reload()` `/r/OWNER/REPO/pr/N/`、`?view=outline`、`?view=files`、`?file=<path>`、`?file=<path>&mode=preview`、`?file=<path>&mode=full`、`?panel=comments`、`?commit=<sha>&file=<path>`；缺尾斜杠 `301`、`/local/` 严格 `404`；单壳切 PR 后 `go_back()` 零刷新还原。
2. **验证与证据**：记录状态码、`location.href`、激活视图与 `window.__hubShellToken`；按[主题 1](../playbooks/by-theme.md)核对 Hub/单 PR `/manifest.webmanifest`（`200`/`304`）、回环 `localhost` 与 `tailscale serve` 反代/回退校验边界（未覆盖真实 `tailscale serve` 守护进程与跨机非回环套接字）。
3. **FAIL 红线**：刷新 `?file=...` 被踢回 Overview；`?mode=preview` 与 `?mode=full` 混淆；`/local/` 返回 200；英文错误体混入中文。

## QA-14：回前台同步、编写中防冲突与 `pendingRender`
1. **场景**：编写批注期间后台新评论 `200` 后继轮询 `304`，关闭输入框立即冲刷 `pendingRender`；`head` 变更弹 `#syncBanner` 且保留草稿；`base` 变更提交行批注返回 `400` 仅发 1 次 POST。
2. **验证与证据**：统计 `/api/state` 与 `POST /api/comments` 次数和草稿内容。
3. **FAIL 红线**：304 吞掉编写期间的新回复；冲突清空草稿或静默重发。
4. [Runtime Playbook](../playbooks/by-theme.md#runtime-playbook)：迟到响应、新草稿保留、双窗口与连续操作。

## QA-15：桌面键盘快捷键与焦点流
1. **场景**：`/` 聚焦边栏搜索、`[` 折叠/恢复左侧 `Reviews` 边栏、`j`/`k` 切文件、`r` 标已阅并跳下一未阅文件、`Esc` 逐层关闭菜单/浮层/编辑表单/输入框/抽屉/收件箱、`Ctrl/Cmd+Enter` 提交批注。
2. **验证与证据**：连续按 `r` 5 次目标文件卡片顶沿保持在 `80–116px`；输入态零误触；收件箱回复框聚焦后 2 次 `Esc` 逐层退出。
3. **FAIL 红线**：连续 `r` 过冲；输入框打字误触发快捷键；单次 `Esc` 穿透两层。

## QA-16：PR 胶囊下拉菜单、PR 操作栏即时迁组与归档只读态
1. **场景**：点击 `#prGhBtn` 打开 `#prPillMenu`（GitHub 链接与多格式复制）；隔离仓 + mock `gh` 执行 `Squash & Merge` / `Close PR` / `Reopen PR` 并观察左侧边栏零刷新迁组；核验归档仓库与只读权限边界。
2. **验证与证据**：审计 `gh_calls.jsonl`（确认前 0 调用、确认后带 `-R`，无 `Approve` 按钮或 `gh pr review` 调用）；归档 PR 顶栏仅 1 枚可见 `#heroArchivedPill` + `#prGhBtn`、0 个 GitHub PR 写按钮、直调 `POST /api/pr/*` 及带 `description_line` 的 `POST /api/comments` 返回 `400` 英文友好提示（本地通用批注与已阅仍可写）；`READ` 权限显示 `Read-only`；截图 `w9c-pr-pill-menu-1440.png`、`archived-readonly.png`。
3. **FAIL 红线**：PR 胶囊菜单缺项或溢屏；单击误合并；操作后左侧边栏未迁组；归档 PR 暴露 GitHub PR 写按钮或泄露堆栈。

## QA-17：HTTP/1.1 Keep-Alive、Gzip、SWR 暖态与 30 文件首屏 SLA
1. **场景**：隔离运行 `scripts/verify-perf.py`（30 文件 5 提交 + 700ms 慢 mock `gh`）与线上只读 `scripts/verify-live.py`。
2. **验证与证据**：核对 Keep-Alive 6 请求同 socket fd、`gzip >= 3.0×`、SWR `/api/state < 100ms`（vs `?refresh=1 >= 650ms`）、批量 `/api/diffs < 150ms`、30 文件首屏 `< 1500ms`（`diffs=1, range=0`）及线上 `max_warm_state_ms < 150`；查看 `summary.json` 汇总的 `perf_metrics` 与 `max_warm_state_ms`。
3. **FAIL 红线**：任意 SLA 超预算、退化 HTTP/1.0、丢失 `gzip` 或触发 `/api/range` 回退。
4. [Runtime Playbook](../playbooks/by-theme.md#runtime-playbook)：大文件交互延迟与长任务，独立于首屏 SLA。

## QA-18：安卓窄屏（`360×740` / `320×568`）与手机横屏（`844×390`）
1. **场景**：在 `360×740`、`320×568`、`844×390` 遍历 `/` → PR `Overview` → `#hubMenuBtn` 抽屉 → `Diff`（`.m-bar` + `#mDrawer` + `.m-commits`）→ `Comments`。
2. **验证与证据**：全视图 `scrollWidth <= innerWidth`；360px 视口下 `#chromeStatusIcon` 隐藏且与 `#prGhBtn` 零重叠，`<= 780px` 单 PR 顶栏隐藏安装按钮而 Hub 侧栏/抽屉内按钮不受该规则影响；截图 `mobile-360-hub.png`、`mobile-360-pr.png`、`evidence/live/hub-360x740.png`、`evidence/live/hub-844x390.png`。
3. **FAIL 红线**：任意视口横向溢出、顶栏图标与 `#prGhBtn` 重叠或抽屉/弹层超出视口。
4. [Runtime Playbook](../playbooks/by-theme.md#runtime-playbook)：触控模拟、纯 HTML 对照与真机复核。

## QA-19：10 文件多轮人机协作闭环（未改保留、`Modified after review` 与 V3 CLI）
1. **场景**：`verify-e2e.py` 场景 1 全流程——Overview 语义树/PR 内链胶囊/通用批注、Diff 悬停 Markdown 预览与差异高亮、`↕ N unchanged lines`、左槽 `💬` Draft 批注、编辑与直接删除、Round 2 仅改 `f01` + `batch`/`update`、Round 3 未改保留与 `Modified after review` 闭环、`f09` 懒加载跳转及 `ready: true` 收口。
2. **验证与证据**：`<out>/evidence/e2e/e2e-report.json` 及截图，最终 `ready=true, read=10, stale=[], open=0`。
3. **FAIL 红线**：未改文件批注误标 `outdated`；`Modified after review` 闭环失效；`batch`/`update` 数据不一致。

## QA-20：代码静态检查与 7 合一门禁交付闭环
1. **场景**：交付前执行 `uv run --no-project ruff check scripts` 与 `run-verify.sh --live http://127.0.0.1:42739` 全量 7 套件（均为必跑，不可跳过）并肉眼核对截图。
2. **验证与证据**：`ruff` 0 错误；`<out>/summary.json` 顶层字段 `passed=true`、全部 7 套 `suites` 为 `passed`、`leaked_pids=[]`、`write_attempts=[]`、`max_warm_state_ms < 150`；用隔离 spy `gh` 或调用记录确认 `unittest` 0 次真实 `gh` 调用（不以日志无 `Sync failed` 替代）；肉眼检查 `<out>/evidence/` 全套桌面与手机截图。
3. **FAIL 红线**：任意套件失败或跳过；线上触发非 `GET`/`HEAD` 请求；存在泄漏进程或未核对截图。
