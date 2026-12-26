# Show Me Change 20 人日常 QA 分工与证据验收矩阵（QA-01 ～ QA-20）

本矩阵面向 **Linear App 统一单壳 Reviews 工作台**（单文件 `assets/index.html`，已移除 `assets/hub.html` 与 `Approve ▾` 按钮）的日常真实使用场景，将验证职责拆分为 20 位独立 QA 角色。本仓库内验证技能为 `.agents/skills/verify-show-me-change/SKILL.md`；面向用户的 `show-me-change` 工作流技能位于独立的 `skills` 仓库。

**全局铁律**：
- 写入类场景与 GitHub PR 操作栏场景（`Squash & Merge` / `Merge commit` / `Rebase & Merge` / `Close PR` / `Reopen PR`）一律在隔离临时仓库 + `--port 0` + mock `gh` 下执行；线上 `http://127.0.0.1:42739/` 仅限严格 GET/HEAD-only 只读巡检（统一由 `scripts/verify-live.py` / `run-verify.sh --live` 在 Playwright context 层拦截中止一切非 `GET`/`HEAD` 请求并记为致命失败），严禁修改真实 GitHub PR 或重启系统服务。
- 所有角色默认采集统一基线：`pageerror = 0`、`console.error = 0`、非预期 `HTTP >= 400 = 0`、`document.documentElement.scrollWidth <= window.innerWidth`、全站英文 UI Chrome 无旧中文控件残留、无已移除的 `#prReviewBtn`（`Approve ▾`）；所有截图均须肉眼核对。

---

## QA-01：桌面端单壳 `Reviews` 边栏、零刷新切 PR 与协作信号
1. **负责模块与日常场景**：单壳桌面端打开 `/` 自动加载左侧 `Reviews` 边栏（`#hubSidebar`）与第一条 `Open` PR、点击其他 PR **零整页刷新**（`pushState`）切换工作区、`Open` / `Merged` / `Closed` 分组、搜索与仓库胶囊筛选、协作信号（`Needs review` / `N comments` / `Reviewed X/Y` / `✓ Reviewed` / `Archived`）与 `⤢` 边栏折叠。
2. **具体怎么测**：视口 `1440×900`；隔离 Hub（≥2 仓库，含 `OPEN`/`MERGED` 与归档 PR）及 `run-verify.sh --live-only http://127.0.0.1:42739`；打开 `/` → 核对自动选中首条 Open PR 与 `0` 个 `Local` 卡片 → 注入页面标记后点另一条 PR 验证零刷新切换与 `go_back()` 还原 → 测 `⤢` 折叠恢复、仓库胶囊精确筛选、`#hubSearchInput` + `Esc`、`Open`/`Merged`/`Closed` 分组与 HTTP/1.1 + `gzip` + ETag `304`。
3. **怎么抓证据**：校验 `window.__shellToken` 切换前后不变、`/api/pulls?scope=open&slim=1` 为 HTTP/1.1 + `gzip` + `ETag` 与二次 `304`；截图 `1440x900.png`、`evidence/live/hub-1440x900.png`。
4. **合格证据标准**：
   - **PASS**：首屏自动加载首条 Open PR、零刷新切 PR、仅展示 GitHub PR（0 `Local` 卡片、0 归档 PR 混入 `Open`）、hover 未初始化 PR 不落盘 `.sqlite3`、全站英文 Chrome 零报错零溢出。
   - **FAIL 红线**：切 PR 发生整页重载；首页残留 `Local` 卡片或旧中文「进行中」「历史」；未打开 PR 因 hover 生成 `.sqlite3`。

## QA-02：手机端 `Reviews` 列表/抽屉与 Sync 失败浮层防穿透
1. **负责模块与日常场景**：手机端打开 `/` 浏览全屏 `Reviews` 列表（`body.hub-list-only`）、进入 PR 后通过 `#hubMenuBtn` 拉出抽屉切换 PR，以及处理同步失败提示浮层（`#hubSyncPop`）。
2. **具体怎么测**：视口 `390×844` / `320×568` / `844×390`；隔离 Hub 模拟至少 1 个仓库同步失败（并结合 `--live-only` 核验线上首页与抽屉）：核对 Sync 失败后首次点 `#hubSyncBtn` 弹浮层不触发同步 → 二次点 `#hubSyncBtn` 关闭浮层不误发 `/api/sync` → 点外侧 PR 行关闭浮层不穿透跳转 → 恢复后点 `#hubRetrySyncBtn` 真正触发重试并清红点；在手机端验证进 PR → 开 `#hubMenuBtn` 抽屉 → 点 `#hubBackdrop` / `Esc` 关闭。
3. **怎么抓证据**：监听 `POST /api/sync` 次数与 `location.href`；截图 `390x844.png`、`390x844-drawer.png`、`evidence/live/hub-390x844.png`。
4. **合格证据标准**：
   - **PASS**：`#hubSyncPop` 位于 `#hubPopBackdrop` 之上，`#hubRetrySyncBtn` 可直接点击生效；二次点 Sync 或点外侧均零误触发与零穿透；抽屉开关流畅零溢出。
   - **FAIL 红线**：`#hubPopBackdrop` 遮挡 `#hubRetrySyncBtn` 导致无法重试；二次点 Sync 误发同步请求；关浮层发生点击穿透误切 PR。

## QA-03：桌面端 `Diff` 多文件流、`Files N`、`Filter files...` 与批量 `/api/diffs`
1. **负责模块与日常场景**：`Diff` 视图子工具栏（`Files N` 折叠文件树）、侧栏 `Filter files...` 实时路径过滤、Linear 多文件纵向 Diff 流、单次批量 `/api/diffs`（`diffs=1, range=0`）、词级高亮与超长行横滚。
2. **具体怎么测**：视口 `1440×900`；夹具含 ≥10 个多级目录文件（增/删/改）与 ≥200 字符超长行；验证单次 `GET /api/diffs`（HTTP/1.1 + `gzip`）加载全部 Diff；测试 `#filesTreeToggle` 折叠/展开侧栏、`#fileFilterInput` 输入关键字筛选与 `Esc` 清空还原、纵向滚动文件头吸顶与侧栏高亮联动、`j`/`k` 定位与英文 Chrome 检查。
3. **怎么抓证据**：记录 `/api/diffs` 与 `/api/range` 请求次数、协议、gzip 与耗时；截图 `desktop-multi-file-stream.png`、`evidence/live/pr-*-1440x900.png`。
4. **合格证据标准**：
   - **PASS**：`diffs=1, range=0`；`Files N` 与 `Filter files...` 实时响应且 `Esc` 复原；英文术语统一无旧中文残留；超长行横滚红绿底色铺满不截断。
   - **FAIL 红线**：退化回逐文件 `/api/range` 瀑布；`Filter files...` 无法清空恢复；界面残留「差异」「标为已阅」「原文」「预览」。

## QA-04：手机端代码 `Diff` 触屏阅读与 `#mDrawer` 文件抽屉交互
1. **负责模块与日常场景**：手机紧凑顶栏 `.m-bar` 定位文件、`#mPick` 打开 `#mDrawer` 选文件与筛选、`Diff / Full` 切换及触屏横滑看代码。
2. **具体怎么测**：视口 `390×844`（触屏）；测试 `#mPick` 开 `#mDrawer`、使用 `#mFileFilterInput` 筛选、用 `#mPrev`/`#mNext` 切文件、核对 `#mMode` 在 `Diff`/`Full` 态文案与 `aria-pressed`、点外部遮罩或 `Esc` 关闭不误弹批注框、长代码行横滑。
3. **怎么抓证据**：记录关抽屉/滑动后 `.composer` 数量、`#mMode` 状态与 `.file-head` `position === 'static'`；截图 `evidence/live/pr-*-390x844.png`。
4. **合格证据标准**：
   - **PASS**：抽屉开关不穿透误弹批注框；微滑代码不误弹批注框；`.file-head` 移动端为 `static` 无三层吸顶挤压；`#mMode` 与 `Diff / Full` 语义一致。
   - **FAIL 红线**：关抽屉或滑屏误弹行批注框；手机吸顶重叠；整页横向溢出。

## QA-05：Markdown `Full` 阅读（相对链接、Frontmatter、宽表格、锚点）
1. **负责模块与日常场景**：审阅 `README.md`、`AGENTS.md`、RFC/Spec 等复杂 Markdown 文档的 `Full` 视图。
2. **具体怎么测**：视口 `1440×900` + `390×844`；隔离夹具 + 线上真实含 `.md` PR：包含 YAML frontmatter（含超长 `description` 与 `<strong>` 防 XSS）、同文件目录 `#锚点`、PR 内跨文件相对链接含 `#锚点`、外链、宽表格；切 `Full` 验证渲染、frontmatter 折叠/转义、目录锚点不被吸顶栏遮挡与跨文件 `#锚点` 跳转。
3. **怎么抓证据**：测量 `.md-body a[href]` 样式、`.table-wrap` `overflow-x: auto`、标题 `rect.top >= headBottom`、frontmatter 内 `strong` 节点数为 `0`；截图 `stream-md.png`、`evidence/live/pr-*-md-full-1440x900.png`。
4. **合格证据标准**：
   - **PASS**：相对链接零崩溃；链接清晰带下划线；宽表格容器内自然横滚；锚点不被遮挡；XSS 严格转义。
   - **FAIL 红线**：相对链接崩溃；表格挤成单字竖条；锚点被吸顶遮挡；HTML 标签未转义。

## QA-06：源码 `Full` 阅读与 `>3000` 行大文件分块行号对齐
1. **负责模块与日常场景**：非 Markdown 源码/空文件/已删/二进制文件在 `Diff` 与 `Full` 间切换，含 `>3000` 行大文件。
2. **具体怎么测**：视口 `1440×900` + `390×844`；验证普通源码、空/删/二进制提示及 3500 行大文件 `Full` 模式分块渲染（`.raw-chunk-row`）。
3. **怎么抓证据**：检查首尾 `.raw-chunk-row` 的 `.rn` 与 `.rc` 计算 `lineHeight === '20px'` 且高度差 `< 1px`。
4. **合格证据标准**：
   - **PASS**：内容准确，状态提示明确，`>3000` 行分块首尾行号与代码零错位。
   - **FAIL 红线**：大文件底部行号错位或主线程卡死；按钮残留「原文」「预览」。

## QA-07：双栏 `Overview`、右侧元信息栏、`Mark all reviewed` 与 `PR Description`
1. **负责模块与日常场景**：单壳默认落入双栏 `Overview`，查看中文主题摘要、一键 `Mark all reviewed`（`✓ Reviewed`）、可折叠 `PR Description`、`Activity` 时间线与右侧吸顶元信息栏（`Status` / `Reviewed X / Y files` 进度条 / `Files changed` 分组），以及通过文件胶囊往返 `Diff`。
2. **具体怎么测**：视口 `1440×900` + `390×844`；测试 `PR Description` 折叠/展开（`Show more` / `Collapse`）、主题卡 `Mark all reviewed` 联动 `#ovReviewedText` 与 `#ovReviewedBar` 及刷新持久化、从概览中下部点 `.file-chip` 跳 `Diff` 再切回 `Overview` 验证 `outlineScrollY` 恢复、点 `#copyLinkBtn` 验证 `Link copied` 提示。
3. **怎么抓证据**：记录 `POST /api/reviewed` 响应、进度条数值、切回 `Overview` 后的 `scrollY`；截图 `overview.png`、`evidence/live/pr-*-overview-1440x900.png`。
4. **合格证据标准**：
   - **PASS**：双栏布局与右侧元信息栏清晰对齐，主题一键已阅实时联动进度条并持久化，往返 `Overview` 保留滚动位置，窄屏下元信息栏自然折行至底部且零溢出。
   - **FAIL 红线**：右侧栏在窄屏溢出；主题一键已阅不同步进度条或刷新丢失；长 PR 描述无法折叠。

## QA-08：`Overview` 条目内联批注、长代码换行与 `expected_item_version` 400 防护
1. **负责模块与日常场景**：在 `Overview` 直接点击条目文本展开内联批注框、留存草稿、双击选中代码不误弹，以及条目更新时的 `expected_item_version` 并发冲突保护。
2. **具体怎么测**：视口 `1440×900` + `390×844`；双击长 `` `code` `` 确认选区保留且不弹框 → 单击打开批注框验证草稿留存与提交 → 后台更新条目后再提交验证仅发出 1 次 `POST /api/comments`（400）且保留草稿提示刷新。
3. **怎么抓证据**：抓包统计冲突时 `POST /api/comments` 次数 === 1；检查 390px 下长标识符 `scrollWidth <= 390`。
4. **合格证据标准**：
   - **PASS**：双击/拖选不误弹；草稿不丢；400 版本冲突绝不静默重发；手机零溢出。
   - **FAIL 红线**：长行内代码撑宽手机页；遇 400 冲突私自去掉版本号二次重发。

## QA-09：代码 `Diff` 行内批注与长行横滚稳定性
1. **负责模块与日常场景**：在 `Diff` 流中直接点击行号或代码行发表内联批注（含删行/增行/超长横滚行与移动端嵌套回复框）。
2. **具体怎么测**：视口 `1440×900` + `390×844`；在删行、增行与右滚后的超长行发表批注，核对 CLI 返回的 `side`/`source_line`/`quote`；验证 IME 组合态 `Escape` 不误关输入框及手机端嵌套 `.composer.bare` 不超出 `.inline-thread` 边界。
3. **怎么抓证据**：比对 CLI JSON 锚点与源码行号；测量手机嵌套回复框左右边界。
4. **合格证据标准**：
   - **PASS**：行号与引用精准；双击/拖选代码不误弹；横滚行批注框 sticky 可见；移动端回复框无溢出。
   - **FAIL 红线**：源码行号算错；IME `Escape` 误关输入框；移动端回复框冲出线程气泡。

## QA-10：`☐ Reviewed` 自动折叠与橙色 `Modified after review` 胶囊闭环
1. **负责模块与日常场景**：在 `Diff` 流勾选 `☐ Reviewed` 自动折叠、展开复看、取消已阅，以及后续提交修改已阅文件时触发橙色 `Modified after review` 胶囊与重新勾选消除闭环。
2. **具体怎么测**：视口 `1440×900` + `390×844`；勾选 `f01` `Reviewed` → 确认 `aria-pressed="true"` 且自动折叠 → 后台推新提交仅改 `f01` → 刷新确认 `f01` 自动解除已阅并展开、文件头显示橙色 `.stale-pill`（`Modified after review`）、侧栏显示 `.stale-dot` → 重新勾选 `Reviewed` → 确认 `.stale-pill` 消失（count=0）且再次自动折叠；同步校验未改文件 `f03` 维持已阅折叠。
3. **怎么抓证据**：拦截 `POST /api/reviewed`、检查 `.stale-pill` 出现与消失 DOM 状态、对比 CLI `status --summary` 的 `stale`/`read`；截图 `desktop-collapsed.png`。
4. **合格证据标准**：
   - **PASS**：已阅自动折叠持久化；新提交改到已阅文件精准触发 `Modified after review` 与自动展开；重新勾选后胶囊消失并折叠；接口失败时回滚不误导。
   - **FAIL 红线**：标已阅不折叠；修改已阅文件不显示 `Modified after review` 或未解除已阅；重勾后橙色胶囊残留。

## QA-11：双行 `Commits N` 弹层、悬停详情卡与单提交净差异
1. **负责模块与日常场景**：多提交 PR 中通过 `Diff` 子工具栏 `Commits N`（`#scopeToggle`）打开双行提交弹层筛选单次提交，再通过 `#scopeClear` / `#mScopeClear` 回到 `All commits`。
2. **具体怎么测**：视口 `1440×900` + `390×844` + `360×740` + `844×390`；验证桌面 `#scopePop` 的 `All commits` 与双行 `.scope-commit`（`.scope-subj` + `.scope-meta`）、悬停 `#commitHoverCard` 展示完整提交信息、单提交切换与批量 `/api/diffs?commit=...`、临时增删抵消文件净改动排除，以及移动端 `#mDrawer .m-commits` 边界与 `Esc` 关闭。
3. **怎么抓证据**：测量 `#scopePop` / `#mDrawer` 左右边界；截图 `commits-popover.png`。
4. **合格证据标准**：
   - **PASS**：双行结构完整，悬停详情卡定位准确不溢屏；单提交与净改动统计与 Git 100% 吻合；多视口弹层无溢出且 `Esc` 关闭。
   - **FAIL 红线**：弹层溢出视口；切单提交统计错乱；移动端找不到清除单提交入口。

## QA-12：`Comments` 收件箱管理待办与 >5 文件懒加载精准跳转
1. **负责模块与日常场景**：在 `Comments` 收件箱过滤 `Unresolved` / `Resolved`、`Reply`、`Resolve`（含 `Undo` Toast）、`Reopen`、`Delete`（仅已解决）及 `↗` 跳回第 6–10 个懒加载文件。
2. **具体怎么测**：视口 `1440×900` + `390×844`；冷上下文进入 `?panel=comments` → 点第 9 个文件批注的 `↗` → 等上方第 8 个文件懒加载完成后再等 1 秒，校验目标行仍在视口内且侧栏 `aria-current="true"` 锁定在第 9 个文件；校验切回 `Comments` 时 `window.scrollY === 0` 及手机长路径不裁切 `↗`。
3. **怎么抓证据**：测量目标行 `rect.top`/`rect.bottom` 与侧栏 `activeFile`、`e2e-report.json` 中 `f9_jump_check`；截图 `lazy-jump-f07.png`。
4. **合格证据标准**：
   - **PASS**：`↗` 在懒加载完成后目标行不漂移、侧栏高亮不被抢；未解决线程禁止删除；角标计数实时准确。
   - **FAIL 红线**：懒加载把目标行顶出视口或抢走侧栏高亮；未解决线程被删；长路径裁掉 `↗`。

## QA-13：URL 深链直达、F5 刷新、`/local/` 404 与单壳前进/后退
1. **负责模块与日常场景**：分享/刷新单壳深链，以及在 `Reviews` 边栏切换 PR 与视图后的浏览器前进/后退。
2. **具体怎么测**：视口 `1440×900`；依次访问并 `reload()`：`/r/OWNER/REPO/pr/N/`、`?view=outline`、`?view=files`、`?file=<path>`、`?file=<path>&mode=full`、`?panel=comments`、`?commit=<sha>&file=<path>`；验证 `/r/OWNER/REPO/pr/N` 缺尾斜杠 `301`、所有 `/r/OWNER/REPO/local/...` 返回 `404`（英文错误体）；验证单壳切 PR 后 `go_back()` 零刷新返回原 PR。
3. **怎么抓证据**：记录每次导航状态码、`location.href`、激活视图与 `window.__token`。
4. **合格证据标准**：
   - **PASS**：所有深链刷新后保持原视图与文件（已阅深链文件保持展开）；`/local/` 严格 404；单壳前进/后退零刷新还原。
   - **FAIL 红线**：刷新 `?file=...` 被踢回 Overview；`/local/` 仍返回 200；英文错误体混入中文。

## QA-14：回前台同步、编写中防冲突与 `pendingRender` 防 304 吞更新
1. **负责模块与日常场景**：切标签页回前台或点 `#refreshBtn` 同步 Agent 新回复/新提交，编写中保留草稿并缓冲更新。
2. **具体怎么测**：视口 `1440×900`；编写批注期间后台返回新评论 `200` 后后续轮询返回 `304` → 按 `Esc` 关输入框立刻渲染缓冲的新评论；另测 `head` 变更弹出 `#syncBanner`（保留草稿）与 `base` 变更提交行批注返回 `400` 不静默重试。
3. **怎么抓证据**：记录 `/api/state` 与 `POST /api/comments` 次数及状态码。
4. **合格证据标准**：
   - **PASS**：编写中不丢草稿，关闭输入框立即冲刷 `pendingRender`；基线变动绝不静默重试。
   - **FAIL 红线**：后续 304 吞掉编写期间的新回复；编写冲突清空草稿。

## QA-15：桌面键盘快捷键与焦点流
1. **负责模块与日常场景**：`/` 聚焦边栏搜索、`[` 折叠/恢复左侧 `Reviews` 边栏、`j`/`k` 切文件、`r` 标已阅并跳下一未阅文件、`Esc` 逐层关闭浮层/输入框/收件箱、`Ctrl/Cmd+Enter` 提交批注。
2. **具体怎么测**：视口 `1440×900`；验证连续按 `r` 5 次在长文件流中不把下一文件顶过吸顶栏（`80 <= top <= 116`）；验证输入框打字不触发 `/`、`[`、`j`/`k`/`r`；验证收件箱打开回复框后 2 次 `Esc` 逐层退出。
3. **怎么抓证据**：记录每次按键后的 `selectedFile`、卡片 `top` 与 `view`。
4. **合格证据标准**：
   - **PASS**：连续 `r` 精准停在下一未阅文件顶沿；输入态零误触；`Esc` 严格逐层关闭。
   - **FAIL 红线**：按 `r` 过冲把目标文件顶出视野；输入法打字误切文件；一次 `Esc` 穿透两层。

## QA-16：单壳 PR 操作栏（无 `Approve`）、左侧分组即时迁移与归档只读态
1. **负责模块与日常场景**：在单壳顶栏执行 `Squash & Merge` / `Close PR` / `Reopen PR`（观察左侧 `Reviews` 边栏即时迁组），以及验证归档仓库与只读权限边界。
2. **具体怎么测**：视口 `1440×900` + `390×844`（隔离仓 + mock `gh`，配合 `verify-live.py` 线上只读复核）：
   - 断言 `#prReviewBtn`（旧 `Approve ▾`）为 `0`；
   - `Squash & Merge` 首次点击仅开 `#prMergeConfirmPop`（外部点击关闭不导航、0 次 `gh` 调用），二次确认后带 `-R` 执行合并，左侧边栏无需刷新即刻从 `Open` 移至 `Merged`；
   - `Close PR` 二次确认后左侧即时移至 `Closed`，`Reopen PR` 后左侧即时迁回 `Open`；
   - 归档 PR 仅在左侧 `Closed` 组带 `Archived` 出现，打开后仅 1 枚可见 `Archived` 胶囊 + `#prGhBtn`，0 写按钮，直接 POST 返回 `400` 英文提示（无 GraphQL/堆栈）；`READ` 权限显示 `Read-only`，写入遭遇 400 归档错误平滑切入 `Archived` 态。
3. **怎么抓证据**：审计 `gh_calls.jsonl`（含 `-R`、0 次 `pr review`、确认前 0 次调用）；截图 `archived-readonly.png`。
4. **合格证据标准**：
   - **PASS**：无 `Approve` 按钮；高危操作严格二次确认；左侧分组零刷新即时迁移；归档态仅唯一 `Archived` 胶囊且 0 写按钮、直调 POST 返 `400`。
   - **FAIL 红线**：残留 `Approve` 按钮；单击误合并；操作后左侧边栏不更新；归档 PR 暴露写按钮或泄露原始 GraphQL 堆栈。

## QA-17：HTTP/1.1 Keep-Alive、Gzip、SWR 暖态与 30 文件首屏性能 SLA
1. **负责模块与日常场景**：验证 5 项硬性能 SLA 及线上真实 PR 暖态响应速度。
2. **具体怎么测**：隔离运行 `scripts/verify-perf.py`（30 文件 5 提交 + 700ms 慢 mock `gh`）+ 线上只读运行 `scripts/verify-live.py`：核对 Keep-Alive 6 请求复用同一 socket fd、gzip `>= 3.0×`、SWR `/api/state < 100ms`（vs `?refresh=1 >= 650ms`）、30 文件批量 `/api/diffs < 150ms`、Playwright 30 文件 `Diff` 首屏 `< 1500ms` 且 `diffs=1, range=0`，线上暖态 `/api/state < 150ms`。
3. **怎么抓证据**：`<out>/evidence/perf/perf-report.json` 与 `<out>/evidence/live/live-report.json` 汇总至 `<out>/summary.json`。
4. **合格证据标准**：
   - **PASS**：5 项 SLA 全绿，线上暖态 `/api/state < 150ms`（HTTP/1.1 + `gzip`），零报错零溢出。
   - **FAIL 红线**：任意 SLA 超预算、退化为 HTTP/1.0、丢失 `gzip` 或触发 `/api/range` 回退。

## QA-18：安卓窄屏（`360×740` / `320×568`）与手机横屏（`844×390`）日常阅读
1. **负责模块与日常场景**：窄安卓与手机横屏下的单壳全路径日常阅读。
2. **具体怎么测**：在 `360×740`、`320×568`、`844×390` 遍历 `/`（`body.hub-list-only`）→ 进 PR `Overview` → 开 `#hubMenuBtn` 抽屉 → 切 `Diff`（核对 `.m-bar` 与 `#mDrawer` + `.m-commits`）→ 切 `Comments` 收件箱；并结合 `verify-live.py` 线上实测。
3. **怎么抓证据**：全视图记录 `scrollWidth <= innerWidth`；截图 `mobile-360-hub.png`、`mobile-360-pr.png`、`evidence/live/hub-360x740.png`、`evidence/live/hub-844x390.png`。
4. **合格证据标准**：
   - **PASS**：全路径零横向溢出、顶栏与 `.m-bar` 无挤压重叠、抽屉与弹层完整落在视口内。
   - **FAIL 红线**：任意视口出现 `scrollWidth > innerWidth` 或抽屉/弹层超出视口。

## QA-19：10 文件多轮人机协作闭环（未改保留、`Modified after review` 与 V3 CLI 批处理）
1. **负责模块与日常场景**：完整多轮人机协同——10 文件 PR 留批注并标已阅，Agent 用 V3 CLI 读批注仅改 `f01` 推新提交并批量回复与更新概览，人类复审验证未改保留、橙色 `Modified after review` 胶囊与 `.stale-banner` 并完成收口。
2. **具体怎么测**：由 `scripts/verify-e2e.py` 场景 1 自动化固化：Round 1（`Overview`/`Diff` 切换、`Filter files...`、双行 `Commits 3` 弹层、批注 `f01`/`f02`/`t-auth`、标 `f01`/`f03` 已阅）→ Round 2（仅改 `f01` 提交 `c4`、`batch` 回复 3 条、`update` 更新 `t-auth` 并删 `t-obsolete`）→ Round 3（`f02` 保持内联 + `Agent replied`、`f03` 保持已阅折叠、`f01` 自动展开显示橙色 `Modified after review` 与 `.stale-banner`、重勾 `Reviewed` 胶囊消失并折叠、`f09` 懒加载跳转、全解决全已阅后 `status --summary` 返回 `ready: true`）。
3. **怎么抓证据**：`<out>/evidence/e2e/e2e-report.json` 及截图。
4. **合格证据标准**：
   - **PASS**：未改文件批注与已阅完整保留；已改文件精准展示 `Modified after review` 与 `.stale-banner` 并在重勾后消退；最终 `ready=true, read=10, stale=[], open=0`。
   - **FAIL 红线**：未改文件批注误标 `outdated`；`Modified after review` 未出现或重勾不消失；`batch`/`update` 数据不一致。

## QA-20：V3 CLI 契约、7 合一门禁交付闭环与线上严格只读巡检
1. **负责模块与日常场景**：冷启动 Agent 按 V3 CLI 契约协作，并在交付前执行 `uv run ruff check scripts` 与 7 合一 Runtime Verification（`run-verify.sh --live http://127.0.0.1:42739`）+ 肉眼截图核验。
2. **具体怎么测**：执行 `run-verify.sh --doctor` → `uv run ruff check scripts` → `run-verify.sh --live http://127.0.0.1:42739 --out /tmp/smc-verify-final`，检查 7 套门禁（`unittest`、`test-review`、`verify-hub`、`verify-ui`、`verify-e2e`、`verify-perf`、`verify-live`）全部 `passed`，校验 `<out>/summary.json` 中 `leaked_pids=[]`、`write_attempts=[]`、`max_warm_state_ms < 150`，并肉眼核对 `<out>/evidence/` 截图。
3. **怎么抓证据**：`ruff` 输出、`<out>/summary.json`、`<out>/evidence/` 全套桌面与手机实拍截图。
4. **合格证据标准**：
   - **PASS**：`ruff` 0 错误、7 套门禁全绿、0 写请求、0 泄漏进程、截图肉眼核验无视觉缺陷。
   - **FAIL 红线**：任意门禁失败或跳过；线上巡检触发非 `GET`/`HEAD` 请求；存在泄漏进程或未核对截图即宣称通过。
