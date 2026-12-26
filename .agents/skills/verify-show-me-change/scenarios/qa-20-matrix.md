# Show Me Change 20 人日常 QA 分工与证据验收矩阵（QA-01 ～ QA-20）

本矩阵面向日常真实使用场景（不做冷门边角），将验证职责拆分为 20 位独立 QA 角色。本仓库内验证技能为 `.agents/skills/verify-show-me-change/SKILL.md`；面向用户的 `show-me-change` 工作流技能位于独立的 `skills` 仓库。

**全局铁律**：
- 写入类场景与 GitHub PR 操作栏场景（`Approve`/`Request changes`/`Merge`/`Close`）一律在隔离临时仓库 + `--port 0` + mock `gh` 下执行；线上 `http://127.0.0.1:42739/` 仅限严格 GET/HEAD-only 只读巡检（统一由 `scripts/verify-live.py` / `run-verify.sh --live` 在 Playwright context 层拦截中止一切非 `GET`/`HEAD` 请求并记为致命失败），严禁修改真实 GitHub PR 或重启系统服务。
- 所有角色默认采集统一基线：`pageerror = 0`、`console.error = 0`、非预期 `HTTP >= 400 = 0`、`document.documentElement.scrollWidth <= window.innerWidth`、全站英文 UI Chrome 无旧中文控件残留；所有截图均须肉眼核对。

---

## QA-01：桌面端纯 GitHub PR Hub 首页巡检与协作信号
1. **负责模块与日常场景**：纯 GitHub PR Hub 首页（`/`）`Open` / `History` 双栏、搜索与仓库胶囊精确筛选、协作信号（`Needs review N` / `N comments` / `Reviewed X/Y` / `✓ Reviewed` / `N topics` / `Archived`）与 HTTP/1.1 + `gzip` + ETag 同步状态。
2. **具体怎么测**：视口 `1440×900`；使用隔离 Hub（≥2 仓库，含 `OPEN`/`MERGED` 与归档 PR）及 `run-verify.sh --live-only http://127.0.0.1:42739` 只读抽样；依次执行：打开 `/` → 核对协作信号与 `0` 个 `Local` 卡片 → 点击仓库胶囊精确筛选 → 切换 `History` 再切回 `Open` → 搜索 `repo #number` 与清空 → 隔离环境下点击 `#syncBtn` 观察刷新与失败浮层。
3. **怎么抓证据**：Playwright 监听 `pageerror`/`console`/`response`；校验 `/api/pulls?scope=open&slim=1` 为 HTTP/1.1 + `gzip` + `ETag` 与二次请求 `304`；截图 `qa01-hub-open-1440.png`、`qa01-hub-history-1440.png`（及 `evidence/live/hub-1440x900.png`）；采指标 `firstLoadMs`、`rowCount`、`localCardCount=0`、`etag304`、`scrollWidth`。
4. **合格证据标准**：
   - **PASS**：首屏完整渲染、仅展示 GitHub PR（0 `Local` 卡片）、协作信号与实际数据一致、仓库胶囊与搜索命中精确、HTTP/1.1 + `gzip` + ETag `304` 正常、全站英文 UI Chrome 无旧中文残留、零报错零溢出。
   - **FAIL 红线**：任意静态资源/API 返回 `>=400`；首页残留 `Local` 卡片或旧中文「进行中」「历史」；搜索或仓库胶囊筛选错乱；未打开的 PR 因 hover 在磁盘生成 `.sqlite3`。

## QA-02：手机端 Hub 首页巡检与浮层防穿透
1. **负责模块与日常场景**：手机触屏打开 Hub 首页浏览列表、搜索与处理同步失败提示浮层。
2. **具体怎么测**：视口 `390×844`（`is_mobile=True, has_touch=True`）；隔离 Hub 模拟至少 1 个仓库同步失败（并结合 `--live-only` 核验线上 390 首页）；依次 `tap` 切换 `Open` / `History`、仓库胶囊、搜索、点 `#syncBtn` 打开 `#syncPop`，再点浮层外侧压在底部 PR 卡片上的坐标关闭浮层。
3. **怎么抓证据**：监听点击后的 `location.href` 变化与误触发导航；截图 `qa02-hub-390.png`、`qa02-syncpop-390.png`（及 `evidence/live/hub-390x844.png`）；采指标 `scrollWidth`、`popRect`、`navigatedOnOutsideTap`。
4. **合格证据标准**：
   - **PASS**：双 Tab、仓库胶囊与搜索在 390px 下无挤压溢出、0 `Local` 卡片；点 `#syncPop` 外部仅关闭浮层，不触发底部 PR 跳转或搜索过滤。
   - **FAIL 红线**：关浮层发生点击穿透误入 PR/胶囊；浮层超出左右视口；任意整页横向溢出。

## QA-03：桌面端 Linear 多文件纵向 Diff 流、批量 `/api/diffs` 与英文术语核对
1. **负责模块与日常场景**：桌面文件树与 Linear 风格多文件纵向 Diff 流连续滚动浏览、单次批量 `/api/diffs` 加载、词级高亮、超长代码行横滚与全站英文工程术语一致性。
2. **具体怎么测**：视口 `1440×900`；夹具含 ≥5 个多级目录文件（增/删/改）、≥300 行长文件及 ≥200 字符超长行；监听网络确认通过单次批量 `GET /api/diffs`（HTTP/1.1 + `gzip`）取回范围 Diff；依次展开/收起目录、在多文件 Diff 流中纵向滚动核对文件头吸顶与侧栏高亮联动、点侧栏或按 `j`/`k` 定位、核对按钮文案统一为 `Diff` / `Full` 与 `Mark reviewed` / `✓ Reviewed`、在超长行区域横向滚动到底。
3. **怎么抓证据**：记录 `/api/diffs` 请求次数、协议、gzip 与耗时；检查界面不包含旧版「进行中」「历史」「差异」「标为已阅」「全已阅」「未解决」「原文」「预览」；截图 `qa03-diff-stream-1440.png`、`qa03-diff-longline-1440.png`；采指标 `batchDiffsCount`、`switchMs`、`hunkFullWidth`、`modeLabels`。
4. **合格证据标准**：
   - **PASS**：单次 `/api/diffs` 渲染多文件纵向 Diff 流无 N+1 瀑布，侧栏点击与 `j`/`k` 准确定位；按钮文案统一英文；词级 `<mark>` 高亮准确、增删背景与 hunk 栏随横滚铺满不留白断层。
   - **FAIL 红线**：多文件流丢失文件或退化回逐文件串行拉取；界面残留旧中文控件文案；横滚后短行红绿底色截断或白屏。

## QA-04：手机端代码 Diff 触屏阅读与文件抽屉交互
1. **负责模块与日常场景**：手机紧凑顶栏定位文件、抽屉选文件、`Diff / Full` 切换与触屏上下/左右滑动看代码。
2. **具体怎么测**：视口 `390×844`（触屏）；含多文件与长代码行；依次点 `#mPick` 开 `#mDrawer` 选文件、用 `#mPrev`/`#mNext` 切前后文件、核对 `#mMode` 在 `Diff` 与 `Full` 态的文案与 `aria-pressed`、再次打开 `#mDrawer` 点外部遮罩或按 `Escape` 关闭、在长代码区做横向滑动手势。
3. **怎么抓证据**：记录滑动/关抽屉后 `.composer` 数量与 `.diff-body` `scrollLeft`；记录 `#mMode` 文本与 `aria-pressed`；截图 `qa04-diff-390.png`、`qa04-drawer-390.png`；采指标 `composerOpenedByMistake`、`drawerClickBleed`。
4. **合格证据标准**：
   - **PASS**：抽屉打开/选文件/关闭干净利落，不穿透误弹底层批注框；微滑代码不误弹批注框且不强行弹回 `scrollLeft=0`；`#mMode` 使用清晰一致的 `Diff` / `Full` 标识。
   - **FAIL 红线**：关抽屉或滑屏误触发行批注框；文件抽屉无法关闭或遮挡后页面卡死；手机按钮高亮状态与 `Diff / Full` 文案反向误导；整页横向溢出。

## QA-05：Markdown 全文阅读（相对链接、Frontmatter、宽表格、锚点）
1. **负责模块与日常场景**：审阅 `README.md`、`AGENTS.md`、RFC/Spec 等复杂 Markdown 文档的 `Full` 视图。
2. **具体怎么测**：视口 `1440×900` + `390×844`；**必含真实复杂文档**（隔离夹具 + 线上真实含 `.md` PR）：YAML frontmatter（含超长 `description` 与 `<strong>` 文本）、目录 `#锚点`、PR 内跨文件相对链接含 `#锚点`、PR 外仓内相对链接、外链、8+ 列宽表格、代码块；依次切 `Full` → 展开/收起 frontmatter → 点目录锚点 → 点跨文件带锚点链接 → 查链接样式与表格。
3. **怎么抓证据**：测量 `.md-body a[href]` 计算颜色与下划线、表格列宽与 `.table-wrap` 滚动、锚点跳转后目标标题 `rect.top`、frontmatter 内 `strong` 节点数；截图 `qa05-md-1440.png`、`qa05-md-table-390.png`、`qa05-md-frontmatter-390.png`（及 `evidence/live/pr-*-md-full-1440x900.png`）。
4. **合格证据标准**：
   - **PASS**：含相对链接的 Markdown 零崩溃渲染；链接视觉清晰可辨；宽表容器内自然横滚不裂成单字竖条；锚点不被吸顶栏遮挡；跨文件链接保留 `#锚点`；HTML 文本严格转义防 XSS。
   - **FAIL 红线**：相对链接导致整篇全文崩溃或报错（如 `72e2e9d` 复发）；链接与正文同色无下划线导致隐身；表格挤成单字竖条；XSS 标签被执行渲染。

## QA-06：源码全文阅读与大文件 `Diff / Full` 切换
1. **负责模块与日常场景**：非 Markdown 源码/二进制/已删文件在 `Diff` 与 `Full` 间切换，含 >1500 行大文件。
2. **具体怎么测**：视口 `1440×900` + `390×844`；夹具含普通源码、空文件、已删除文件、二进制文件与 ≥1800 行长源码；逐一切至 `Full` 再切回 `Diff`，在全文模式下连续切换相邻文件。
3. **怎么抓证据**：记录切换耗时、行号 DOM 存在性、`Diff / Full` 按钮文案与 `aria-pressed`、网络预取 URL；截图 `qa06-raw-large-1440.png`、`qa06-raw-390.png`。
4. **合格证据标准**：
   - **PASS**：源码内容与 `git show <sha>:<path>` 一致，`Empty file` / `File deleted` / `Binary file` 提示明确；大文件全文流畅不卡顿且行号或降级提示清晰；双端按钮统一使用 `Diff` / `Full` 且激活态无误导。
   - **FAIL 红线**：大文件渲染崩溃或主线程卡死；按钮出现旧版「原文」「预览」「差异」或高亮状态自相矛盾；非文本文件吐乱码。

## QA-07：`Overview` 卡片、主题一键 `Mark all reviewed`、`PR Description` 面板与文件胶囊往返
1. **负责模块与日常场景**：审阅含多主题卡片与长 PR 描述的 `Overview` 页，使用主题一键 `Mark all reviewed`（`✓ Reviewed`）并高频通过文件胶囊在 `Overview` ↔ `Files` 间往返。
2. **具体怎么测**：视口 `1440×900` + `390×844`；夹具含 ≥4 个主题卡（跨文件条目）与超过折叠高度的长 PR 描述正文；依次验证：`PR Description` 面板默认折叠与 `Show more` / `Collapse` 切换 → 主题卡一键 `Mark all reviewed` 及文件已阅联动 → 刷新核对持久化 → 滚动至概览中下部点文件胶囊跳 Diff 流再切回 `Overview` 检查滚动位置。
3. **怎么抓证据**：记录胶囊覆盖率、跳转前后 `location.href`、切回 `Overview` 后的 `scrollY`、点击 `Mark all reviewed` 后的 `POST /api/reviewed` 响应与 CLI `status --summary`；截图 `qa07-outline-1440.png`、`qa07-pr-desc-1440.png`、`qa07-outline-390.png`。
4. **合格证据标准**：
   - **PASS**：`PR Description` 面板折叠/展开流畅不遮挡主题卡；主题一键 `Mark all reviewed` 同步更新对应文件已阅与折叠状态并持久化；所有净改动文件胶囊精准跳转且返回 `Overview` 保留阅读滚动位置。
   - **FAIL 红线**：主题一键 `Mark all reviewed` 刷新后丢失或与文件已阅不同步；长 PR 描述撑爆首屏无法折叠；文件胶囊跳错文件或手机端溢出屏幕。

## QA-08：概览页直接点击文本块发表批注、长标识符换行与版本冲突防护
1. **负责模块与日常场景**：人类在概览页直接点击某条说明展开内联批注框、留存草稿、提交批注，并检验长 `` `code` `` 断行与条目版本并发保护。
2. **具体怎么测**：视口 `1440×900` + `390×844`；说明文本包含 50+ 字符长行内代码 `` `very_long_config_identifier_name_example` ``；拖选文本确认不误弹框 → 单击文本块打开内联批注框 → 写草稿关框重开验证草稿留存 → 正常提交并调用 CLI `comments --item <id>` 复核；另测打开批注框后后台更新条目文案，再提交核对 `expected_item_version` 400 报错且不静默重发。
3. **怎么抓证据**：比对 UI 渲染与 CLI `comments` JSON 锚点（`item`/`commit`/`body`）；抓包确认版本冲突时仅发出 1 次 `POST /api/comments`（400）；截图 `qa08-outline-compose-1440.png`、`qa08-outline-longcode-390.png`；采指标 `scrollWidth`、`draftRestored`、`conflictPostCount`。
4. **合格证据标准**：
   - **PASS**：选中复制文本不误弹批注框；单击稳定弹出极简内联输入框；草稿不丢；保存后 CLI 立即读到；版本冲突返回 400 时明确提示并保留草稿、绝不静默重发；手机 390 零横向溢出。
   - **FAIL 红线**：长行内 `` `code` `` 撑宽手机页面（`scrollWidth > 390`）；批注保存后 CLI 读不到或锚错 item；遇 `expected_item_version` 400 后前端私自去掉版本号二次重发。

## QA-09：代码 Diff 行内直接点选批注与长行横滚稳定性
1. **负责模块与日常场景**：在代码 Diff 流中直接点击行号或代码行发表内联批注，覆盖新增/删除/上下文行及超长代码行。
2. **具体怎么测**：视口 `1440×900` + `390×844`；分别在删除行（`-`）、新增行（`+`）和超长横滚行（先右滚 400px）点击发表批注；验证保存、取消与 CLI `comments --file <path>` 返回的 `side`/`source_line`/`quote`。
3. **怎么抓证据**：采集 `source_line`/`side`/`quote` 与实际源码行号比对；记录长行横滚后批注框可见区域占比；截图 `qa09-line-comment-1440.png`、`qa09-longline-compose-1440.png`。
4. **合格证据标准**：
   - **PASS**：行批注精确落到对应 `side` 与 `source_line`；拖选复制代码不误弹批注框；横滚长行时批注框与已有气泡可读不被裁切。
   - **FAIL 红线**：源码行号算错；引用 `quote` 与该行内容不符；点击长行瞬间把批注框甩出视野或保存失败。

## QA-10：`Mark reviewed` 自动折叠、展开复看、撤销与进度联动
1. **负责模块与日常场景**：在多文件纵向 Diff 流中逐个文件（或通过主题一键）点击 `Mark reviewed`（变为 `✓ Reviewed`），观察自动折叠收起、重新展开、取消已阅与顶部 `X/Y reviewed` 进度联动。
2. **具体怎么测**：视口 `1440×900` + `390×844`；标文件 1 已阅 → 核对文件 1 在 Diff 流中自动折叠收起 → 点击折叠头重新展开复看 → 刷新页面验证已阅与折叠状态持久化 → 撤销已阅恢复展开 → 全部标已阅 → 推送修改文件 1 的新提交核对自动解除已阅并重新展开；同步运行 CLI `status --summary` 核对 `reviewed` 与 `stale`。
3. **怎么抓证据**：拦截并记录每次 `POST /api/reviewed` 状态码与返回体；记录文件区块折叠/展开态 DOM；截图 `qa10-read-collapsed-1440.png`、`qa10-read-390.png`；采指标 `readStatText`、`collapsedAfterRead`、`persistedAfterReload`。
4. **合格证据标准**：
   - **PASS**：`POST /api/reviewed` 返回 200，已阅文件自动折叠且随时可展开，刷新后与顶栏计数、侧栏 `✓` 完全一致；撤销仅影响目标文件；新提交改到该文件后自动解除已阅并展开。
   - **FAIL 红线**：标已阅后不自动折叠或折叠后无法再展开；刷新后已阅态回退丢失；顶栏计数与侧栏 `✓` 不一致；失败后 UI 停留在错误乐观状态。

## QA-11：单次提交范围切换与净差异核对
1. **负责模块与日常场景**：多提交 PR 中通过 `N commits` 切换器单选某次提交审阅，再点 `Back to all changes` 恢复 `All changes`。
2. **具体怎么测**：视口 `1440×900` + `390×844` + `360×740`；夹具含 ≥3 次提交（含一次新增后被下次删除的临时文件），并结合线上多提交 PR 只读抽检；依次打开 `#scopeToggle`（及手机 `#mDrawer .m-commits`）→ 核对边界与 `Escape` 关闭 → 选不同单提交 → 核对多文件 Diff 流、文件树、增删统计与概览条目过滤 → 点清除恢复净改动。
3. **怎么抓证据**：测量 `#scopePop` 与 `#mDrawer` `getBoundingClientRect()` 左右边界；对比 UI 增删统计与 `git show --numstat` / `git diff --numstat`；截图 `qa11-scope-1440.png`、`qa11-scope-390.png`。
4. **合格证据标准**：
   - **PASS**：单提交仅展示该提交改动的真实文件与 first-parent diff；净改动排除抵消文件；多视口弹层均不溢出视口、`Escape` 正常关闭且清晰展示清除入口。
   - **FAIL 红线**：手机弹层向右溢出屏外；切单提交后统计数字或文件列表与 Git 不一致；无法清除返回全部净改动。

## QA-12：`Comments` 收件箱管理待办（过滤、回复、解决/重开/删除、>5 文件懒加载跳转）
1. **负责模块与日常场景**：在 `Comments` 收件箱集中查看 `Unresolved` / `Resolved` 待办、`Reply`、`Resolve`、`Reopen`、`Delete` 及 `↗` 跳回上下文（含 >5 文件懒加载防偏移）。
2. **具体怎么测**：视口 `1440×900` + `390×844`；预置含超长路径文件批注、>5 文件末尾文件批注、概览批注与 `Agent replied` 批注；依次验证：`Agent replied` 置顶与标签 → `Reply` → `Resolve`（角标减 1 + Toast `Undo`）→ 切 `Resolved` `Reopen`/`Delete` → 点 `↗` 跳回第 6+ 懒加载文件目标行与概览条目。
3. **怎么抓证据**：检查手机 390 下长路径卡片内 `↗` 按钮 `rect.right <= card.right`；检查 >5 文件跳转后上方卡片水合完成时目标行仍在视口内且侧栏 `aria-current="true"` 未漂移；截图 `qa12-inbox-1440.png`、`qa12-inbox-longpath-390.png`；采指标 `badgeCount`、`jumpHitRow`。
4. **合格证据标准**：
   - **PASS**：`Unresolved` / `Resolved` 计数与角标实时同步；`Agent replied` 清晰标示；未解决线程禁止删除、已解决线程可删；`↗` 在折叠与 >5 文件懒加载场景下均精准稳停且不抢侧栏高亮；手机长路径不挤掉 `↗`。
   - **FAIL 红线**：手机长路径把 `↗` 裁出卡片；解决后角标不同步；未解决批注被误删；`↗` 跳到第 6+ 文件后被上方懒加载卡片顶出视口或抢走侧栏高亮。

## QA-13：URL 深链直达、F5 刷新、`/local/` 下线校验与浏览器前进/后退
1. **负责模块与日常场景**：复制地址栏链接分享/打开新标签页、刷新页面、在纯 PR Hub 与审阅页间前进/后退。
2. **具体怎么测**：视口 `1440×900`；依次直接访问并 `reload()`：`/?view=outline`、`/?file=<path>`、`/?file=<path>&mode=full`、`/?panel=comments`、`/?commit=<sha>&file=<path>`，以及 Hub 下的 `/r/OWNER/REPO/pr/N/`（含缺尾斜杠 `/r/OWNER/REPO/pr/N` 301 重定向、已下线 `/r/OWNER/REPO/local/KEY/` 返回 `404`）与「进 PR 写批注 → 浏览器 `go_back()` 回首页」。
3. **怎么抓证据**：记录每次 `goto`/`reload`/`go_back` 前后的 `location.href`、状态码、激活视图、当前文件与 Hub 批注角标；截图 `qa13-deeplink-reload.png`、`qa13-hub-goback.png`。
4. **合格证据标准**：
   - **PASS**：前端 `syncUrl()` 生成的任意深链经 F5 刷新后仍保持原视图与原文件；`go_back()` 回 Hub 首页自动校准显示最新批注与已阅角标；缺尾斜杠 PR 路径 301 补斜杠，已下线 `/local/` 明确返回 `404`。
   - **FAIL 红线**：刷新 `/?file=...` 被劫持跳回 `?view=outline` 并丢失文件参数；`go_back()` 回首页命中旧缓存丢失刚写的批注数；`/local/` 仍返回 200。

## QA-14：切标签页回前台同步、编写中防冲突与 `expected_item_version` 400 保护
1. **负责模块与日常场景**：人类切到终端/其他标签页，期间 Agent 在后台回复批注、更新概览条目或推新提交，人类切回浏览器继续审阅与提交。
2. **具体怎么测**：视口 `1440×900`；场景 A（空闲态）：后台 Agent 执行 `reply` 与 `update`，前端触发 `visibilitychange`（或点 `#refreshBtn`）；场景 B（编写中）：人类打开批注框输入草稿未提交，期间后台更新内容并切回前台；场景 C（条目版本冲突）：概览条目草稿携旧 `expected_item_version` 提交触发后端 HTTP `400`，监听网络请求确认绝不静默重发。
3. **怎么抓证据**：抓包记录 `/api/state`（`200`/`304`）与 `POST /api/comments` 请求次数/状态码、横幅文案、草稿保留状态；截图 `qa14-sync-idle.png`、`qa14-sync-while-composing.png`、`qa14-item-version-400.png`。
4. **合格证据标准**：
   - **PASS**：空闲态回前台或刷新后立刻呈现 Agent 新回复与最新改动；编写中不粗暴清空人类草稿且有同步提示条；`expected_item_version` 400 冲突仅发送 1 次请求、明确报错、保留草稿并引导刷新，绝不静默重试覆盖。
   - **FAIL 红线**：回前台无更新且无任何刷新手段；编写冲突清空草稿或取消后页面永久陈旧；遇到 `expected_item_version` 400 后前端静默去掉版本字段重新提交。

## QA-15：桌面键盘快捷键与焦点流
1. **负责模块与日常场景**：桌面高频键盘操作：`j`/`k` 在多文件 Diff 流中定位切换文件、`Esc` 逐层关闭浮层/二次确认框/输入框/收件箱、组合键提交批注。
2. **具体怎么测**：视口 `1440×900`；在文件视图连续按 `j`/`k` 定位文件（含多文件滚动侧栏）→ 在输入框内打 `j`/`k` 确认不误切文件 → 用 `Ctrl/Cmd+Enter` 提交批注 → 在收件箱打开回复框后按第 1 次 `Esc` 再按第 2 次 `Esc`。
3. **怎么抓证据**：记录每次按键前后的 `selectedFile`、`activeElement`、`activeComposer` 与当前 `view`；截图 `qa15-keyboard-focus.png`。
4. **合格证据标准**：
   - **PASS**：`j`/`k` 仅在非输入态生效且侧栏高亮跟随可见；第 1 次 `Esc` 仅关闭回复框仍停留在收件箱，第 2 次 `Esc` 才退出收件箱；组合键稳定提交。
   - **FAIL 红线**：打字输入 `j`/`k` 误切文件；收件箱回复框按一次 `Esc` 穿透两层直接踢出收件箱。

## QA-16：无主题 PR 审阅、Linear 风格 GitHub PR 操作栏与归档只读态（mock + 线上只读双检）
1. **负责模块与日常场景**：审阅无中文概览的原生 GitHub PR，以及通过 Linear 风格 PR 操作栏执行 `Approve`、`Request changes`、`Merge`、`Close PR`、`Reopen PR` 与 `GitHub ↗` 跳转。
2. **具体怎么测**：视口 `1440×900` + `390×844`；**写操作全程在隔离临时仓 + mock `gh` 执行**（严禁请求真实 GitHub）：
   - 无主题 PR：打开 0 条目 PR（含同名不同目录文件 `a/index.js`、`b/index.js`），检查 `#viewSwitch` 隐藏逻辑、访问 `?view=outline` 回退与双端路径辨识。
   - PR 操作栏与归档只读态：依次测试 `Approve`、`Request changes`、`Squash & Merge` / `Merge commit` / `Rebase & Merge` + **首次点击仅弹二次确认不发请求** + 取消不发请求 + 确认后 mock `gh` 记录参数、`Close PR` 二次确认、`Reopen PR`、`GitHub ↗` 链接目标；另测 mock `gh` 失败报错、无 `pr_meta` 时隐藏操作栏、已合并/已关闭 PR 按钮切换、`pr_meta.isArchived = true` 时显示 `Archived` 只读胶囊并隐藏全部写按钮（仅保留 `GitHub ↗`），以及 `/api/pr/*` 收到 400 归档错误时关闭弹窗并切入 `Archived` 只读态；并通过 `verify-live.py` 在真实线上归档 PR 复核写按钮数为 `0`。
3. **怎么抓证据**：保存 mock `gh` 调用审计日志（验证确认前 0 次调用、确认后参数精确）；检查 `#viewSwitch` 隐藏态、`Archived` 只读态与操作栏交互态；截图 `qa16-notopic-390.png`、`qa16-pr-actions-1440.png`、`qa16-pr-merge-confirm-1440.png`、`qa16-pr-archived-1440.png`（及线上归档 PR 实拍图）。
4. **合格证据标准**：
   - **PASS**：无主题无正文 PR 自动落入 `Files` 视图且无空概览死入口；`Merge` / `Close PR` 必须经二次确认才触发 mock `gh`；`Approve`/`Request changes` 参数与反馈正确；归档 PR 隐藏全部写按钮仅保留 `Archived` + `GitHub ↗`；失败时清晰报错；无 `pr_meta` 时不显示 PR 操作栏。
   - **FAIL 红线**：无主题 PR 停在空白概览；单次点击 `Merge` 或 `Close PR` 无二次确认直接发写请求；归档 PR 仍暴露写操作按钮；mock 失败后 UI 假装成功。

## QA-17：HTTP/1.1 Keep-Alive、SWR 暖态延迟、批量 `/api/diffs` 与大 PR 帧率验收
1. **负责模块与日常场景**：验证传输提速与大 PR（20–50+ 文件、千行级单文件 Diff、多张表格 Markdown）下的加载延迟与流畅滚动。
2. **具体怎么测**：视口 `1440×900`；隔离运行 `scripts/verify-perf.py`（通过 `run-verify.sh`）并配合 `scripts/verify-live.py` 对真实线上 PR 做 GET-only 测量；依次采集 HTTP 协议版本（`HTTP/1.1`）、`gzip` 压缩（`>= 1024 B`）、暖态 `/api/state` 延迟、单次批量 `/api/diffs` 延迟、大文件全文渲染耗时与 60 帧连续滚动帧时。
3. **怎么抓证据**：聚合 `<out>/evidence/perf/perf-report.json` 与 `<out>/evidence/live/live-report.json` 到 `<out>/summary.json`；截图 `qa17-large-pr-diff.png`、`qa17-large-pr-md.png`；采指标 `warm_state_ms`、`warm_diffs_ms`、`http_version`、`gzip`、`avgFrameMs`、`jankFramesOver33ms`。
4. **合格证据标准**：
   - **PASS**：HTTP/1.1 Keep-Alive + `gzip` 生效；暖态 `/api/state < 150ms`（防 SWR 退化回 1200ms 阻塞）；单次批量 `/api/diffs` 正常返回；热开与定位切换 `< 100ms`；60 帧滚动 `avgFrameMs <= 20ms`、`jankFramesOver33ms = 0`；全程零报错零溢出。
   - **FAIL 红线**：暖态 `/api/state >= 150ms`；退化为 HTTP/1.0 或丢失 `gzip`；页面假死/白屏或连续严重掉帧；切文件触发未预期的全仓重刷或阻塞 > 1s。

## QA-18：安卓窄屏与手机横屏日常阅读
1. **负责模块与日常场景**：小屏安卓手机（`360×740`）与手机横屏（`844×390`）下的全链路日常阅读。
2. **具体怎么测**：分别以 `360×740`（触屏）与 `844×390` 遍历：Hub 首页（含 `verify-live.py` 线上实测）→ 同步浮层 → PR 多文件 Diff 流（含已阅折叠与文件卡片内 `.stale-banner`）→ Markdown `Full` 视图 → `Overview`（含 `PR Description` 与 PR 操作栏 / `Archived` 只读态）→ 提交范围下拉框（`#scopePop` / `#mDrawer`）→ `Comments` 收件箱。
3. **怎么抓证据**：全视图记录 `scrollWidth <= innerWidth`、顶栏按钮高度/是否换行重叠、横屏 `.m-bar` 可见性；截图 `qa18-360x740-scope.png`、`qa18-844x390-files.png`（及 `evidence/live/hub-360x740.png`、`hub-844x390.png`）。
4. **合格证据标准**：
   - **PASS**：双视口全路径零横向溢出、顶栏与紧凑栏无按钮重叠挤压、提交弹层与 PR 操作栏完整落在视口内、正文可视区充足。
   - **FAIL 红线**：360px 下任何弹层、横幅或卡片撑破视口；横屏 `844×390` 下吸顶栏占满屏幕或遮盖代码首行。

## QA-19：多轮人机协作闭环（未改文件批注保留、文件卡片内 `.stale-banner` 与 V3 CLI 批处理）
1. **负责模块与日常场景**：最核心的完整多轮人机协作——人类留批注并点 `Mark reviewed`，Agent 用 V3 CLI 读批注改代码回复，人类复审未改文件保留与过期批注收纳。
2. **具体怎么测**：视口 `1440×900` + `390×844`（并由 `scripts/verify-e2e.py` 自动化固化）；隔离仓 2 文件（A、B）：
   - Round 1：人类给概览条目、文件 A 行、文件 B 行各留批注并点 `Mark reviewed`（均自动折叠为 `✓ Reviewed`）。
   - Round 2：Agent 用 V3 CLI 执行 `status --summary`、`comments --needs-reply`、仅修改文件 A 推新 commit、执行 `update --replace --expected-head <sha>` 与 `reply --body-file -`（并验证旧 `head` 必拒）。
   - Round 3：人类刷新/回前台验收：确认未改文件 B 批注保持内联可见且 `outdated=false`、已阅折叠保持；改过的文件 A 自动解除已阅展开复审并将旧批注收纳进文件卡片内 `.stale-banner`（`Outdated comments (N)`）；另测推进/变更 PR `base` 后旧批注同样收纳在对应文件卡片内 `.stale-banner`（`Outdated comments (N)`）而不错误内联挂载；最后通过 `Comments` 收件箱与 CLI `batch` / 多 ID `resolve` / `delete` 清理闭环。
3. **怎么抓证据**：保存每轮 CLI JSON 输出 + `e2e-report.json` + 浏览器状态；截图 `qa19-round1-comment.png`、`qa19-round3-untouched-file.png`、`qa19-stale-banner.png`、`qa19-round3-inbox.png`；采指标 `untouchedFileInlineCount`、`untouchedFileOutdated`、`staleBannerVisible`、`staleHeadRejected`。
4. **合格证据标准**：
   - **PASS**：旧 `head` 调 `update` 必报错保护；改过的文件 A 自动清除已阅需复审；未改文件 B 批注完整保留内联可见且不误判 `outdated`；`file_changed` / `base_changed` 过期批注收纳在文件卡片内 `.stale-banner`（`Outdated comments (N)`）且无溢出；`Agent replied` 可见，解决→删除闭环零丢数据。
   - **FAIL 红线**：未改文件 B 批注因文件 A 新提交从 Diff 蒸发或被标 `outdated`；`base_changed` 过期批注错误内联挂载到新 Diff 行或无 `.stale-banner` 提示；旧 `head` 覆盖写坏审阅数据；Agent 回复刷新后仍不可见。

## QA-20：V3 CLI 全命令契约、7 合一门禁交付闭环与线上只读巡检
1. **负责模块与日常场景**：冷启动 Agent 严格按 V3 CLI 全命令清单读写批注、交付纯 PR Hub 链接，并在交付前执行 7 合一 Runtime Verification（6 套隔离门禁 + `--live` 严格只读线上巡检）与肉眼截图核验。
2. **具体怎么测**：视口 `1440×900` + `390×844`；隔离环境下逐条执行 V3 CLI 全命令（`review.py list`、`--pr <N>`、`init`、`status --summary`、`comments --needs-reply|--awaiting-human|--file|--item|--open|--commit|--outdated`、`reply --body-file --resolve`、多 ID `resolve`/`reopen`/`delete`、`batch`、`update --replace --expected-head`、`hub.py inbox [--awaiting agent|human]`、`hub.py list`），再执行 `run-verify.sh --doctor` 与 `run-verify.sh --live http://127.0.0.1:42739 --out /tmp/smc-verify-final`。
3. **怎么抓证据**：记录每条 V3 CLI 命令的 exit code 与 JSON 输出（确认 `hub.py inbox/list` 仅输出 GitHub PR 与 `/r/OWNER/REPO/pr/N/`），检查 `<out>/summary.json`（含 `head_sha`、`suites`、`perf_metrics`、`e2e_report`、`live_report`、`leaked_pids=[]`、`write_attempts=[]`、`screenshots`）并逐一肉眼核查 `<out>/evidence/` 中桌面与手机截图。
4. **合格证据标准**：
   - **PASS**：全部 V3 CLI 命令行为与独立 `skills` 仓库 `show-me-change` 技能契约一致；`run-verify.sh --live` 全绿通过、0 写请求、0 泄漏进程、实拍截图肉眼核验无视觉异常。
   - **FAIL 红线**：任意 V3 CLI 子命令或标志与契约不符；`hub.py` 泄露已下线的 `/local/` 路由或 `Local` 卡片；线上巡检触发非 `GET`/`HEAD` 请求；跳过 `--live` 或未肉眼核对实拍截图即宣称通过。
