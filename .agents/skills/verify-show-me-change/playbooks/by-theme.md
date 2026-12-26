# Show Me Change 分主题实战验证手册（By-Theme Playbook）

本手册按 7 大主题沉淀历史实测与线上漏测教训，供开发者（改完代码自检）与独立验证者（PR 验收与日常巡检）按改动面路由使用。面向用户的 `show-me-change` 工作流技能位于独立的 `skills` 仓库，本仓库内技能为 `.agents/skills/verify-show-me-change/SKILL.md`。

**全局安全边界**：
- 所有写入类测试与 GitHub PR 操作栏测试（`Approve` / `Request changes` / `Merge` / `Close`）一律在隔离临时仓 + `--port 0` + mock `gh` 环境下执行，严禁对真实 GitHub PR 发起写请求。
- 线上 `http://127.0.0.1:42739/` 仅限严格 GET/HEAD-only 只读巡检（统一使用 `scripts/verify-live.py` 或 `run-verify.sh --live [URL]` / `--live-only [URL]`，在 Playwright context 层拦截并中止任何非 `GET`/`HEAD` 请求并记为致命失败），禁止重启系统服务。

---

## 主题 1：纯 GitHub PR Hub、协作信号、多仓库同步与 SWR 传输层

### 历史漏测教训
1. **后退命中旧 SSR 缓存导致批注角标消失**：进入 PR 写批注后点击浏览器后退，命中 `GET /` 的历史/SSR 旧状态，刚新增的批注数不更新。
2. **冷开 PR 与 30s TTL 同步 `gh pr view` 阻塞**：`Review.state()` 与 `active_range()` 曾同步阻塞调 `gh pr view`，导致首屏卡顿 0.85–1.81s、阅读满 30s 突发 ~650ms 延迟；升级为 HTTP/1.1 Keep-Alive + `gzip` + SWR `/api/state` 后，暖态 `/api/state` 必须维持 `< 150ms`。
3. **旧版 Hub 混入 `Local` 条目与无尾斜杠路由 404**：Hub 已收敛为**纯 GitHub PR Hub**（仅 `/r/OWNER/REPO/pr/N/`，已移除 Hub 中的 `Local` 卡片与 `/local/` 路由）；访问 `/r/OWNER/REPO/pr/N` 缺 `/` 需 `301` 补斜杠，访问 `/r/OWNER/REPO/local/...` 或不存在的 PR slug 必须明确返回 `404`。
4. **手机端同步失败浮层 `#syncPop` 点击穿透**：浮层无全屏遮罩，点外部空白关闭时直接穿透误触底部 PR 卡片或仓库胶囊。
5. **Hover 预热副作用**：仅悬停未打开的 PR 卡片就在磁盘创建了 `pr-<N>.sqlite3`（`/api/state?prefetch=1` 对未打开过的 PR 必须返 `204` 且零落盘）。

### 验证手法
- 启动隔离 `hub.py --port 0 --root <tmp> --cache <tmp>/cache`（含 mock `gh`，至少 2 个仓库、含 `OPEN`/`MERGED` 与归档仓库 PR）。
- 核对首屏 SSR 注入、HTTP/1.1 Keep-Alive + `gzip`、`/api/pulls?scope=open&slim=1` ETag + `If-None-Match` 返回 `304`、`Open` / `History` 双栏懒加载、搜索与仓库胶囊精确筛选、列表行协作信号（`Needs review N` / `N comments` / `Reviewed X/Y` / `✓ Reviewed` / `N topics` / `Archived`），并断言 `0` 个 `Local` 卡片与 `/local/` 路由返回 `404`。
- 实测「首页 → 进 PR 留批注并标已阅 → 点击返回箭头 & 浏览器 `go_back()` → 检查首页协作信号与批注角标是否自动校准」。
- 实测带/不带尾斜杠 `/r/OWNER/REPO/pr/N` 301 重定向、不存在 PR slug 返回 `404`、手机 `390×844` 下点击 `#syncBtn` 浮层外侧防穿透，以及只读命令 `hub.py inbox [--awaiting agent|human]` 和 `hub.py list`。
- 对真实线上服务执行 `run-verify.sh --live-only http://127.0.0.1:42739`：在 `1440×900`、`390×844`、`360×740`、`844×390` 核对 0 `Local` 卡片、0 旧中文控件残留与 `Open` / `History` 切换正常。

### 真实证据要求
- 截图：`hub-1440x900.png`、`hub-390x844.png`、`hub-360x740.png`、`hub-844x390.png`、`hub-sync-pop-390.png`（确认无溢出且无误跳转）。
- 指标：HTTP/1.1 + `gzip`、`304` 命中、暖态 `/api/state < 150ms`、`0` 个 `Local` 卡片、`/local/` 返回 `404`、`go_back()` 后首页计数与 SQLite 一致、`pageerror=0`、`console.error=0`、非预期 `HTTP >= 400 = 0`。

---

## 主题 2：Linear 多文件纵向 Diff 流、批量 `/api/diffs`、已阅自动折叠与 Markdown 全文

### 历史漏测教训
1. **`README.md` 相对链接崩溃（线上漏测 `72e2e9d`）**：新版阅读器重构 DOM 后，未在真实含相对链接的 Markdown 上验证，`markdown.js` 找不到旧选择器导致整篇全文无法渲染。
2. **Markdown 表格挤成“单字竖条”**：`.md-body` 全局 `overflow-wrap: anywhere` + `table { display: block }`，导致宽表格在桌面与手机被压成单字竖排且无法自然横向滚动。
3. **文档内所有链接完全“隐身”**：全局 `a { color: inherit; text-decoration: none; }` 覆盖了 `.md-body`，手机端无 hover 完全看不出链接可点。
4. **锚点遮挡与跨文件 `#锚点` 丢失**：目录锚点跳完被吸顶栏盖住；点击 `other.md#section` 切文件后丢弃 `#section`。
5. **逐文件 N+1 Diff 请求与术语混用**：早期每个文件单独发起 `/api/range` 导致多文件 PR 瀑布阻塞，现已收敛为单次批量 `GET /api/diffs`；旧版界面混用「差异」「标为已阅」「全已阅」「原文」「预览」「未解决」，现全站统一英文工程术语。

### 验证手法
- **Linear 多文件纵向 Diff 流、单 RTT 批量 `/api/diffs` 与已阅自动折叠**：构造 ≥7 个改动文件（含多级目录、增/删/改、>1500 行大文件与 >200 字符超长行），验证打开 PR 时通过单次 `GET /api/diffs?base=...&head=...`（HTTP/1.1 + `gzip`）一次性填充 Diff 缓存，`Files` 按纵向流式平铺展示，侧栏目录与 `j`/`k` 定位同步；点击 `Mark reviewed`（变为 `✓ Reviewed`）后自动折叠为紧凑单行头部，可重新展开且刷新持久化；新提交改到该文件时自动解除已阅并展开；从 `Comments` 收件箱跳至第 6+ 个懒加载文件时目标行稳停视口内且侧栏高亮不被抢走。
- **全站英文 UI Chrome 检查**：核对全站控件统一为 `Open` / `History`、`Files`、`Overview`、`Comments`、`Diff` / `Full`、`Mark reviewed` / `✓ Reviewed`、`Mark all reviewed`、`Archived`，无旧版「进行中」「历史」「差异」「标为已阅」「全已阅」「未解决」「原文」「预览」残留，且移动端 `#mMode` 激活态 `aria-pressed` 与 `Diff` / `Full` 语义一致。
- **必用真实复杂度 Markdown 夹具**：同时包含 YAML frontmatter（含超长 `description` 和 HTML 字符防 XSS）、同文件目录 `#锚点`、PR 内跨文件相对链接（带 `#锚点`）、PR 外仓库相对链接、外链、8+ 列宽表格、行内 `` `code` `` 与代码块。

### 真实证据要求
- 截图：`diff-stream-1440.png`、`diff-collapsed-read-1440.png`、`diff-longline-1440.png`、`md-full-1440.png`、`md-table-390.png`、`raw-large-1440.png` 及线上实拍 `pr-*-md-full-1440x900.png`。
- 指标：单次 `/api/diffs` 返回 `200`（HTTP/1.1 + `gzip`）；已阅自动折叠可展开且刷新持久化；>5 文件懒加载跳转后目标行在视口内且侧栏 `aria-current="true"` 正确；全站英文 UI 术语检查 0 残留；`.md-body a[href]` 与正文显著区分；表格列宽未单字竖排；锚点跳转后 `rect.top >= headerBottom`；XSS 严格转义（`<strong>` 节点数为 0）。

---

## 主题 3：`Overview`、主题一键 `Mark all reviewed`、`PR Description` 面板与 GitHub PR 操作栏

### 历史漏测教训
1. **外部技能文档与 UI 契约脱节**：`review.py:update()` 曾强校验过时字段，而概览未渲染或未联动主题已阅状态，导致人类看不出一眼进度、冷启动 Agent 写死无用字段。
2. **概览往返跳文件丢滚动位置**：从概览中下部点击文件胶囊跳到文件 Diff 流，再切回概览直接回到顶部（`outlineScrollY` 丢失）。
3. **手机端隐藏 `.hero` 致上下文失明**：无主题 PR 或切到文件视图时，手机 `390px` 隐藏 PR 标题、总改动 `+增/-删`、已阅计数 `k/n` 与提交切换器，同名文件无法辨认完整路径。
4. **长行内代码撑宽手机概览**：概览文本含较长 `` `identifier` `` 时在 `390px` 撑宽溢出。
5. **高危 PR 操作缺防误点保护与归档仓写按钮残留**：`Merge` / `Close PR` 若单击即发请求极易误操作；归档仓库若仍暴露 `Approve`/`Merge`/`Close`/`Reopen` 会触发 400 或误导用户。

### 验证手法
- **`Overview` 与 `PR Description`**：构造多主题（含跨文件条目、长 `` `code` `` 词条）、长 PR 正文以及 0 主题纯代码 PR 三类样本；验证主题卡一键 `Mark all reviewed`（`✓ Reviewed`）与文件已阅/自动折叠联动、刷新持久化、可折叠 `PR Description` 面板（`Show more` / `Collapse`）、概览点击文件胶囊往返滚动位置恢复。
- **Linear 风格 GitHub PR 操作栏（仅隔离仓 + mock `gh`）**：
  - 验证操作栏提供 `Approve`、`Request changes`、`Squash & Merge` / `Merge commit` / `Rebase & Merge`、`Close PR`、`Reopen PR` 及 `GitHub ↗` 外链。
  - **二次确认防误点**：首次点击 `Merge` 与 `Close PR` 仅进入二次确认态，mock `gh` 调用次数必须为 `0`；取消确认不发请求；明确二次确认后才触发后端接口，核对 mock `gh` 收到的精确 `-R` 与操作参数及 UI 状态刷新。
  - **归档只读态与权限边界**：核对 `pr_meta.isArchived = true` 时 Hero 与操作区显示 `Archived` 胶囊且隐藏 `Approve`/`Merge`/`Close PR`/`Reopen PR`（仅保留 `GitHub ↗`），并在真实线上归档 PR 上通过 `verify-live.py` 复核；核对 `viewerPermission` 为 `READ`/`TRIAGE` 时隐藏 Merge/Close/Reopen，以及 `/api/pr/*` 收到 400 归档错误时关闭弹窗、刷新切入 `Archived` 只读态并弹 Toast；独立 `review.py serve` 无 PR 元数据时隐藏 PR 操作栏。

### 真实证据要求
- 截图：`outline-1440.png`、`outline-390.png`、`pr-desc-toggle-1440.png`、`pr-actions-confirm-1440.png`、`notopic-pr-390.png` 与线上归档 PR 实拍截图。
- 指标：主题一键 `Mark all reviewed` 后刷新与 CLI `status --summary` 一致；mock `gh` 日志证明首次点击 `Merge`/`Close PR` 零调用、二次确认后参数完全匹配；归档 PR 写按钮数量为 `0` 且保留 `GitHub ↗`；双视口 `scrollWidth <= innerWidth`；零主题无正文 PR 时 `#viewSwitch` 正确隐藏。

---

## 主题 4：单次提交筛选、净差异语义与底基变更

### 历史漏测教训
1. **手机端提交弹层 `#scopePop` 向右严重溢出**：在 `390×844` 与 `360×740` 点开 `N commits` 弹层，弹层 `right` 溢出视口触发整页缩放。
2. **手机端切单次提交后失去退出入口**：进入文件视图后若曾选中单次提交，用户既看不到当前处于单提交筛选态，也找不到清除按钮。
3. **净差异与单次提交统计混淆**：中间提交新增又被后续提交删除的文件（净改动为 0）在 `All changes` 与单次提交下文件列表、增删行数必须严格对齐 `git diff --no-renames --numstat` 与 `git show --diff-merges=first-parent`。

### 验证手法
- 使用至少 3 个提交的夹具（包含：提交 A 新增临时文件、提交 B 删除该文件、提交 C 修改核心文件）。
- 桌面 `1440` 与手机 `390`/`360` 均打开提交下拉菜单（`#scopePop` 与手机 `Files` 下的 `#mDrawer .m-commits`），测量弹层 `getBoundingClientRect().left >= 0` 且 `right <= innerWidth`，并验证 `Escape` 可干净关闭；切换单次提交核对多文件 Diff 流、批量 `/api/diffs?commit=...`、增删计数与概览过滤；点击 `Back to all changes` 清除恢复 `All changes`。
- 结合变基或更新 `base` 场景，核对切换回 `All changes` 时的统计刷新与文件卡片内 `.stale-banner`（`Outdated comments (N)`）展示。

### 真实证据要求
- 截图：`scope-pop-1440.png`、`scope-pop-390.png`、`scope-pop-360.png`。
- 指标：弹层左右边界完全在 `[0, innerWidth]` 内、`Escape` 正常关闭、整页 `scrollWidth === innerWidth`、单提交与净差异统计与 `git` 原生输出 100% 吻合。

---

## 主题 5：多轮人机批注、未改文件保留、文件卡片内 `.stale-banner` 与 `expected_item_version` 冲突

### 历史漏测教训
1. **任意新提交导致未改文件批注集体 `outdated` 并从 Diff 蒸发**：Agent 仅修改文件 A 推新 commit，未改动的文件 B 的批注曾因绑定全局 `head` 全部变 `outdated: true`，侧栏红点与行内卡片消失，收件箱 `↗` 跳过去找不到气泡。
2. **`base` 变基/切换无感知**：PR 目标分支或 `base` 变动后，审阅者若未获醒目提醒，容易在陈旧基线上继续沿用旧已阅进度或旧行锚点。
3. **`expected_item_version` 400 冲突被静默重试覆盖**：当概览条目在后台被 Agent 更新后，客户端携旧 `expected_item_version` 提交批注触发 HTTP `400`；若前端静默剥离版本字段重发，会把人类基于旧文案写的批注错误挂到新条目上。
4. **多轮同步断层与 `Esc` 穿透**：正在写批注切回前台未提示更新或丢失草稿；在收件箱点 `Reply` 后按一次 `Esc` 穿透关闭收件箱；手机端微滑 Diff 或关 `#mDrawer` 误弹批注框；手机 `390px` 收件箱长路径裁切 `↗`。

### 验证手法
- **3 轮跨提交闭环**（同步纳入 `verify-e2e.py` 与隔离回归）：文件 A + 文件 B + 概览条目留批注 → 标文件 A 与 B 已阅 → Agent 用 CLI `comments --needs-reply` 读取、仅修改文件 A 推新 commit、执行 `update --expected-head` 与 `reply --body-file -` → 人类刷新/回前台核对：
  - 未改文件 B：已阅状态保持，批注保持 `outdated: false` 且内联可见；
  - 已改文件 A：进入 `stale_files` 自动解除已阅并展开复审，旧批注收敛到文件卡片内 `.stale-banner`（`Outdated comments (N)`）并标注 `Outdated`；
  - 收件箱过滤、回复、`↗` 跳转、解决→重开→删除（未解决拦截）全链路畅通。
- **文件卡片内 `.stale-banner`（`Outdated comments (N)`）验证**：在隔离夹具中推进或变更 `base`（或注入 `outdated_reason: "base_changed"` 批注），核对旧批注不错误内联挂载到新 Diff 行，而是收纳在对应文件卡片内的 `.stale-banner`（`Outdated comments (N)`）中，点击可展开查看旧行定位与引用，桌面 `1440` 与手机 `390` 无遮挡、无横向溢出。
- **`expected_item_version` 400 不静默重发验证**：在概览页打开条目批注框输入草稿后，后台用 CLI `update` 修改该条目文案使 `item_version` 变更；点击提交并监听网络请求：
  - 验证前端仅发出 **1 次** `POST /api/comments`（携带原 `expected_item_version`），服务端返回 `400`；
  - 验证前端**不发起**第 2 次去掉版本字段的重试请求；
  - 验证页面明确弹出冲突提示、**保留人类已输入的草稿文本**并引导刷新后核对。

### 真实证据要求
- 截图：`comment-inline-1440.png`、`after-new-commit-untouched-file.png`、`base-changed-banner-1440.png`、`base-changed-banner-390.png`、`item-version-400-conflict.png`、`inbox-longpath-390.png`。
- 指标：未改文件 B 批注在新提交后内联数量与 `outdated=false` 保持不变；`POST /api/comments` 在 `expected_item_version` 冲突时请求数严格等于 `1`、返回 `400` 且草稿保留；`Esc` 逐层关闭；未解决线程调用 `delete` 必返错误。

---

## 主题 6：V3 Agent CLI 全命令清单与外部技能契约一致性

### 历史漏测教训
1. **废弃链接参数与深链刷新劫持**：早期外部 `skills` 仓库文档曾残留旧版分栏/分组 URL 参数或已下线的 Hub `/local/` 路由，被新版 UI 静默剥离或返回 404；前端写入的 `/?file=path` 刷新时曾被 `fetchState()` 漏判踢回 `?view=outline`。
2. **CLI 能力与批量协作缺口**：缺少 `--pr <N>` 目标定位、`status --summary` 紧凑摘要、`comments` 按回复状态/文件/条目过滤、`reply --body-file --resolve`、多 ID 批量 `resolve/reopen/delete`、`batch` 原子操作、`update --replace --expected-head` 以及纯 PR 跨仓库 `hub inbox|list`。

### 验证手法
- **按冷启动 Agent 视角逐条跑通 V3 CLI 全命令清单**（在隔离临时仓直接调用 `./scripts/review.py` 与 `./scripts/hub.py`）：
  1. `review.py list`（列出仓内全部审阅）
  2. `review.py init`（`--pr <N>` 或独立本地 `--base`/`--head`/`--title`）
  3. `--pr <N>` 全局参数定位目标审阅（无需手拼 `--review pr-<N>`）
  4. `review.py status` 与 `review.py status --summary`（校验 `stale`、`unread`、`open`、`needs_reply`、`awaiting_human`、`ready` 字段）
  5. `review.py update <file|->`（含 `--replace`、`--expected-head <sha>`、旧 `head` 拒绝保护与缺字段报错）
  6. `review.py comments`（覆盖全量、`--open`、`--commit`、`--outdated`、`--needs-reply`、`--awaiting-human`、`--file <path>`、`--item <id>`）
  7. `review.py reply <id>`（覆盖 `--body`、`--body-file <path|->`、`--resolve` 一步回复并解决）
  8. 多 ID 批量操作：`resolve <id1> <id2>`、`reopen <id1> <id2>`、`delete <id1> <id2>`（验证未解决线程必被拒绝、已解决线程可删）
  9. `review.py batch <file|->`（验证多动作原子执行与遇到非法操作时整体回滚）
  10. `review.py serve --port 0`
  11. `hub.py inbox [--awaiting agent|human]` 与 `hub.py list`（仅汇总 GitHub PR，URL 统一 `/r/OWNER/REPO/pr/N/`，无 `/local/` 条目）
- **深链与外部技能契约复核**：对照独立 `skills` 仓库中 `show-me-change` 技能约定的链接格式与前端 `syncUrl()` 输出（默认根路径、`?view=outline`、`?file=...`、`?mode=full`、`?panel=comments`、`?commit=...`、Hub `/r/OWNER/REPO/pr/N/`），逐一执行 `page.reload()` 与前进/后退，核对视图不跑偏且 `/r/OWNER/REPO/local/...` 明确返回 `404`。

### 真实证据要求
- 命令输出日志：每条 V3 CLI 命令的真实 exit code 与 JSON stdout/stderr（存至 `--out` 日志）。
- 深链复核记录：刷新前后 `location.href`、当前激活视图与目标文件一致，无非预期跳转回概览。

---

## 主题 7：多视口响应式（1440 / 390 / 360 / 844×390）与性能预算

### 历史漏测教训
1. **多视口断点错位**：`360×740` 窄安卓与 `390×844` 下弹层/长路径/长代码/操作栏撑破；`844×390` 横屏触发 `@media (max-height: 500px)` 紧凑栏 `.m-bar` 时需防吸顶重叠与按钮挤压；移动端模式切换按钮文案与高亮态需统一为 `Diff` / `Full`。
2. **大 PR 多文件 Diff 流与 SWR 性能退化隐患**：若 SWR 退化为同步阻塞 `gh`（1200ms+）或失去单次批量 `/api/diffs` 合并与 HTTP/1.1 Keep-Alive + `gzip`，大 PR 首屏与暖态加载都会显著恶化。

### 验证手法
- 在 4 个必测视口（`1440×900`、`390×844`、`360×740`、`844×390`）遍历 Hub、多文件纵向 Diff 流（含已阅折叠态与文件卡片内 `.stale-banner`）、Markdown `Full` 视图、`Overview`（含 `PR Description` 与 PR 操作栏 / `Archived` 只读态）、提交弹层与 `Comments` 收件箱。
- 通过 `scripts/verify-perf.py`（隔离大 PR 基准）与 `scripts/verify-live.py`（真实线上只读测量）双轨采集：HTTP/1.1 Keep-Alive 与 `gzip` 状态、暖态 `/api/state` 延迟、单次批量 `/api/diffs` 耗时、首屏渲染耗时、切文件定位耗时与 60 帧滚动帧时，汇总到 `<out>/summary.json`。

### 真实证据要求
- 截图：每个视口至少保留首页/文件/概览/弹层关键截图（含 `<out>/evidence/live/hub-*.png` 与 `pr-*.png`）。
- 性能预算参考：
  - 整页横向溢出 `scrollWidth <= innerWidth`（4 视口全视图 0 例外）；
  - 暖态 `/api/state` 延迟 `< 150ms`（HTTP/1.1 + `gzip`），防 SWR 退化回阻塞调用；
  - 批量 `/api/diffs` 单次请求完成范围加载（HTTP/1.1 + `gzip`）；
  - 热开与定位切换 `< 100ms`；
  - 60 帧滚动平均帧时 `<= 20ms`，严重掉帧（`> 33ms`）`= 0`。

---

## 验证闭环升级 SOP（7 合一 Runtime Verification）

7 合一验证门禁由 **6 套隔离套件**（`unittest`、`test-review`、`verify-hub`、`verify-ui`、`verify-e2e`、`verify-perf`）与 **1 套严格 GET-only 真实线上巡检**（`scripts/verify-live.py`）组成，由 `run-verify.sh` 一键串联。

任何一次在真实使用、线上巡检或独立 QA 中发现的新缺陷，禁止“只修代码不补验证”，必须按以下 4 步闭环：
1. **先复现再修码**：用隔离临时仓 + `--port 0`（或 `--live-only` 严格只读抽样）写出最小复现步骤并截下失败前截图/HTTP/CLI 证据。
2. **沉淀到 Playbook 与 QA 矩阵**：将缺陷归类写入本手册对应主题的「历史漏测教训」，并在 `scenarios/qa-20-matrix.md` 对应角色下补写必测项与一票否决红线。
3. **固化为自动化断言**：把确定性回归补进 `scripts/test-review.sh`、`scripts/verify-ui.py`、`scripts/verify-hub.py`、`scripts/verify-e2e.py`、`scripts/verify-perf.py`、`scripts/verify-live.py` 或 `scripts/test_*.py`。
4. **交付前必跑全量门禁 + 肉眼看图验收**：合并或交付前执行：
   ```bash
   bash .agents/skills/verify-show-me-change/scripts/run-verify.sh --live http://127.0.0.1:42739 --out /tmp/smc-verify-final
   ```
   确认退出码为 `0`、`summary.json` 中全部套件通过、`write_attempts = 0`、`leaked_pids = 0`、暖态 `/api/state < 150ms`，并**逐一肉眼检查 `<out>/evidence/`（含 `evidence/live/`）中的桌面与手机实拍截图**后方可交付。
