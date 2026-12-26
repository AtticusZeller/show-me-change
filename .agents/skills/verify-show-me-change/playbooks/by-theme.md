# Show Me Change 分主题实战验证手册（By-Theme Playbook）

本手册按 7 大主题沉淀历史实测与线上漏测教训，覆盖 **Linear App 统一单壳 Reviews 架构**（单文件 `assets/index.html`，已移除废弃双页 `assets/hub.html` 与 `Approve ▾` 按钮），供开发者与独立验证者按改动面路由使用。面向用户的 `show-me-change` 工作流技能位于独立的 `skills` 仓库，本仓库内技能为 `.agents/skills/verify-show-me-change/SKILL.md`。

**全局安全边界**：
- 所有写入类测试与 GitHub PR 操作栏测试（`Squash & Merge` / `Merge commit` / `Rebase & Merge` / `Close PR` / `Reopen PR`）一律在隔离临时仓 + `--port 0` + mock `gh` 环境下执行，严禁对真实 GitHub PR 发起写请求。
- 线上 `http://127.0.0.1:42739/` 仅限严格 GET/HEAD-only 只读巡检（统一使用 `scripts/verify-live.py` 或 `run-verify.sh --live [URL]` / `--live-only [URL]`，在 Playwright context 层拦截并中止任何非 `GET`/`HEAD` 请求并记为致命失败），禁止重启系统服务。

---

## 主题 1：单壳 `Reviews` 边栏、纯 PR Hub、多仓库同步与 SWR 传输层

### 历史漏测教训
1. **双页跳转与后退状态脱节**：旧版 `assets/hub.html` + `assets/index.html` 双页跳转导致切换 PR 整页刷新、后退命中旧 SSR 缓存；现已统一为单壳 `assets/index.html`（SSR `<!--HUB_BOOT-->` 注入 `<script id="hubBoot">`），左侧常驻 `Reviews` 边栏（`#hubSidebar`）支持 `pushState` **零整页刷新**切换 PR 与 `popstate` 前进/后退。
2. **同步失败浮层 `#hubSyncPop` 被 `#hubPopBackdrop` 堆叠遮挡**：`#hubSidebar` 设 `position: sticky; z-index: 35` 形成独立堆叠上下文，将内部 `#hubSyncPop`（`z-index: 60`）困在 `35` 层，被外部兄弟 `#hubPopBackdrop`（`z-index: 58`）盖住导致 `#hubRetrySyncBtn` 无法点击；且二次点击 `#hubSyncBtn` 时不得误发 `POST /api/sync`，点击外侧不可穿透切 PR。
3. **冷开 PR 与 30s TTL 同步 `gh pr view` 阻塞**：升级为 HTTP/1.1 Keep-Alive + `gzip` + SWR `/api/state` 后，暖态 `/api/state` 必须维持 `< 150ms`。
4. **旧版 Hub 混入 `Local` 条目与归档 PR 混入 `Open`**：Hub 已收敛为**纯 GitHub PR Hub**（仅 `/r/OWNER/REPO/pr/N/`，访问 `/r/OWNER/REPO/pr/N` 缺 `/` 需 `301` 补斜杠，访问 `/r/OWNER/REPO/local/...` 必须返回 `404`）；归档仓库 PR 仅归入 `Closed` 分组并标示 `Archived`，不得混入 `Open`。
5. **Hover 预热副作用**：悬停未打开的 PR 卡片不得在磁盘创建 `pr-<N>.sqlite3`（`/api/state?prefetch=1` 必须返 `204` 且零落盘）。

### 验证手法
- 启动隔离 `hub.py --port 0 --root <tmp> --cache <tmp>/cache`（含 mock `gh`，至少 2 个仓库、含 `OPEN`/`MERGED` 与归档仓库 PR）。
- 验证桌面打开 `/` 自动加载左侧 `Reviews` 边栏与第一条 `Open` PR、点击另一条 PR **零整页刷新**切换工作区（`window.__token` 保持不变）、顶栏 `⤢`（`#focusToggleBtn`）折叠/恢复边栏、`Open` / `Merged` / `Closed` 三分组展开收起、精确仓库胶囊筛选与 `#hubSearchInput` 搜索/`Esc` 清空。
- 验证 Sync 失败浮层：首次点 `#hubSyncBtn` 弹出 `#hubSyncPop` 且 0 次 `/api/sync` → 二次点 `#hubSyncBtn` 关闭浮层且仍 0 次 `/api/sync` → 点外侧 PR 行不穿透切 PR → 点 `#hubRetrySyncBtn` 触发重试并清除红点。
- 验证 PR 内执行 `Close PR` / `Reopen PR` / `Squash & Merge` 后，左侧 `Reviews` 边栏**无需手动刷新**即刻将 PR 迁移至 `Closed` / `Open` / `Merged` 分组且 `#hubSyncBtn` 停止旋转。
- 验证 `/r/OWNER/REPO/pr/N` `301`、所有 `/local/` 路由 `404`、`hub.py list/inbox` 与手机 `390×844` / `320×568` / `844×390` 全屏列表及 `#hubMenuBtn` 抽屉开关零溢出。
- 对真实线上执行 `run-verify.sh --live-only http://127.0.0.1:42739`：在 4 视口核对 0 `Local` 卡片、0 `Approve` 按钮、0 归档 PR 混入 `Open`、桌面零刷新切 PR 与 0 旧中文控件残留。

### 真实证据要求
- 截图：`hub-1440x900.png`、`hub-390x844.png`、`hub-360x740.png`、`hub-844x390.png`、`390x844-drawer.png`。
- 指标：HTTP/1.1 + `gzip`、`304` 命中、暖态 `/api/state < 150ms`、`0` 个 `Local` 卡片、`/local/` 返回 `404`、零刷新切 PR 标记保持、`Merge`/`Close`/`Reopen` 左侧即时迁移、`pageerror=0`、`console.error=0`、非预期 `HTTP >= 400 = 0`。

---

## 主题 2：Linear 多文件 `Diff` 流、`Filter files...`、`Modified after review` 与 Markdown 全文

### 历史漏测教训
1. **`README.md` 相对链接崩溃（线上漏测 `72e2e9d`）**：重构 DOM 后未在真实含相对链接的 Markdown 上验证，导致全文无法渲染。
2. **Markdown 表格挤成“单字竖条”与链接隐身**：`.md-body` 全局 `overflow-wrap: anywhere` + `table { display: block }` 及无下划线样式会破坏宽表与链接可发现性。
3. **锚点遮挡与跨文件 `#锚点` 丢失**：目录锚点跳完被双行吸顶栏 + 文件头盖住；点击 `other.md#section` 切文件后丢弃 `#section`。
4. **逐文件 N+1 Diff 请求与术语混用**：现统一收敛为单次批量 `GET /api/diffs`（`diffs=1, range=0`）；全站统一英文 UI Chrome（`Diff` / `Full`、`Reviewed`、`Modified after review`、`Files N`、`Filter files...`）。
5. **大文件 `>3000` 行分块行号错位**：`.raw-chunk-row` 的 `.rn` 与 `.rc` 必须保持一致 `20px` 行高，防止底部行号漂移。

### 验证手法
- **多文件纵向 Diff 流、子工具栏与单 RTT `/api/diffs`**：构造 ≥7–10 个改动文件（含多级目录、增/删/改、>3000 行大文件与 >200 字符超长行），验证单次 `GET /api/diffs` 填充缓存；验证 `Files N`（`#filesTreeToggle`）折叠/恢复文件树、`Filter files...`（`#fileFilterInput`）实时筛选与 `Esc` 恢复、侧栏与 `j`/`k`/`r` 快捷键定位，以及 >5 文件懒加载跳转后目标行稳停视口内。
- **`☐ Reviewed` 自动折叠与橙色 `Modified after review` 胶囊**：勾选 `Reviewed`（`aria-pressed="true"`）自动折叠卡片并持久化；后续新提交修改该已阅文件后，刷新自动解除已阅并展开，文件头显示橙色 `.stale-pill`（`Modified after review`）且侧栏显示橙点 `.stale-dot`；重新勾选 `Reviewed` 后 `.stale-pill` 消失并再次自动折叠。
- **复杂 Markdown 夹具**：同时含 YAML frontmatter（含超长 `description` 与 `<strong>` 防 XSS）、同文件目录 `#锚点`、PR 内跨文件相对链接（带 `#锚点`）、外链、8+ 列宽表格、行内代码与代码块。

### 真实证据要求
- 截图：`desktop-multi-file-stream.png`、`desktop-collapsed.png`、`stream-md.png`、`pr-*-md-full-1440x900.png`。
- 指标：单次 `/api/diffs`（`diffs=1, range=0`）；`Modified after review` 出现与重勾消失；>5 文件跳转目标行在视口内且侧栏 `aria-current="true"` 锁定；全站英文 UI 术语 0 残留；锚点 `rect.top >= headBottom`；XSS 严格转义（`<strong>` 为 0）。

---

## 主题 3：双栏 `Overview`、右侧元信息栏、PR 操作栏（无 `Approve`）与归档只读态

### 历史漏测教训
1. **双栏 `Overview` 信息层级与滚动记忆**：单壳默认落入 `Overview`，左侧呈现标题、作者/分支、无边框中文主题摘要、可折叠 `PR Description` 与 `Activity` 时间线，右侧吸顶栏展示 `Status`、`Reviewed X / Y files` 进度条与 `Files changed` 分组；从概览点文件胶囊往返必须保留 `outlineScrollY`。
2. **移除 `Approve ▾` 后的 PR 操作栏边界**：单壳刻意移除 `Approve ▾` / `Request changes` 按钮（`#prReviewBtn` 必须为 `0`），顶栏仅保留 `[repo#N]` 胶囊、复制链接、`⤢`、`Comments`、刷新以及 `Squash & Merge` / `Merge commit` / `Rebase & Merge`（下拉含 `Close PR...`）与 `Reopen PR`。
3. **高危操作防误点与归档只读态**：`Merge` 与 `Close PR` 必须二次确认（首次点击与外部点击取消均 0 次 mock `gh` 调用）；归档仓库仅在操作区显示唯一一枚 `Archived` 胶囊（`#heroArchivedPill`）与 `[repo#N]` 链接，0 写操作按钮，直接 POST `/api/pr/*` 返回 HTTP `400` 且不泄露 GraphQL/堆栈；`READ`/`TRIAGE` 权限显示 `Read-only`。

### 验证手法
- 验证双栏 `Overview`：`.overview-layout`、`.ov-rail`、`#ovStatusValue`、`#ovReviewedText`、主题卡 `Mark all reviewed` / `✓ Reviewed` 与进度条联动、可折叠 `PR Description`（`Show more` / `Collapse`）、`Activity` 提交链接点击跳转与 `#copyLinkBtn` 复制链接提示。
- 验证 PR 操作栏（仅隔离仓 + mock `gh`）：断言 `#prReviewBtn` 数量为 `0`；依次验证 `Squash & Merge` 二次确认（确认前 0 次调用、外部点击关闭不导航、确认后校验 `-R` 参数）、`Close PR` 二次确认、`Reopen PR` 以及左侧 `Reviews` 边栏即时迁移分组。
- 验证归档 PR：左侧 `Closed` 分组显示 `Archived`（不出现在 `Open`），点开后仅 1 枚可见 `.pr-state-pill.archived` 与 `#prGhBtn`，0 个写按钮，直接 POST 返回 `400` 英文友好提示；独立 `review.py serve` 无 `pr_meta` 时隐藏 `#prActions`。

### 真实证据要求
- 截图：`overview.png`、`archived-readonly.png`、`pr-*-overview-1440x900.png`。
- 指标：`#prReviewBtn` 计数严格为 `0`；mock `gh` 日志证明确认前 0 调用、确认后带精确 `-R` 且 0 次 `gh pr review`；归档 PR 可见 `Archived` 胶囊 `=== 1`、写按钮 `=== 0`、直调 POST 返回 `400`。

---

## 主题 4：双行 `Commits N` 弹层、悬停详情卡与单提交净差异

### 历史漏测教训
1. **单行提交菜单信息不足且手机端溢出**：新单壳升级为 `Diff` 子工具栏双行 `Commits N` 弹层（`#scopeToggle` / `#scopePop`），首行展示提交主题（最多 2 行截断）、次行展示短 SHA / 相对时间 / 改动文件数，桌面悬停右侧显示完整信息卡（`#commitHoverCard`）；移动端收敛在 `#mDrawer .m-commits` 内，严禁横向溢出视口。
2. **手机端切单提交后找不到退出入口**：移动端 `.m-bar` 展示 `#mScopeClear` 胶囊（`<sha> ✕`），点击即可一键回到 `All commits`。
3. **净差异与单次提交统计混淆**：中间提交新增又被后续提交删除的临时文件（净改动为 0）在 `All commits` 下排除、在对应单提交下可见，与 `git diff --no-renames --numstat` / `git show --diff-merges=first-parent` 100% 吻合。

### 验证手法
- 桌面 `1440` 在 `Diff` 视图点 `#scopeToggle` 打开 `#scopePop`，核对 `All commits` 与每条 `.scope-commit` 均具备 `.scope-subj` + `.scope-meta`、悬停触发 `#commitHoverCard`、弹层边界在 `[0, innerWidth]` 内且 `Esc` 可关闭；选中单提交核对文件列表、批量 `/api/diffs?commit=...`、单提交批注与清除按钮 `#scopeClear`。
- 手机 `390×844` / `360×740` / `844×390` 在 `Diff` 视图点 `#mPick` 打开 `#mDrawer` 并展开 `.m-commits > summary`，核对边界在 `[0, innerWidth]` 内且 `Esc` 干净关闭。

### 真实证据要求
- 截图：`commits-popover.png` 与 `verify-live.py` 实拍多视口截图。
- 指标：`.scope-commit` 与 `.scope-subj`/`.scope-meta` 数量一致；弹层左右边界在 `[0, innerWidth]` 内、`Esc` 正常关闭、单提交与净差异统计与 `git` 输出一致。

---

## 主题 5：多轮人机批注、未改文件保留、`.stale-banner` 与 `expected_item_version` 冲突

### 历史漏测教训
1. **任意新提交导致未改文件批注集体 `outdated`**：Agent 仅修改文件 A 推新 commit 时，未改文件 B 的批注必须保持 `outdated: false` 且内联可见，已阅状态保持折叠。
2. **已改文件的双信号闭环**：之前已阅的文件 A 被新提交修改后，既要自动解除已阅展开并在文件头挂橙色 `Modified after review` 胶囊，又要将其过期旧批注收纳进卡片内 `.stale-banner`（`Outdated comments (N)`）。
3. **`expected_item_version` 400 与 `base` 变更禁止静默重发**：后台更新概览条目或代码基线变化触发 `POST /api/comments` 返回 `400` 时，前端必须仅发 **1 次**请求、明确报错并保留人类草稿，绝不静默重试覆盖。
4. **编写中后台同步与 `Esc` 逐层关闭**：编写批注时后台新回复缓冲在 `pendingRender`，关闭输入框立即刷新不丢；`Esc` 逐层关闭浮层/确认框/输入框/抽屉/收件箱。

### 验证手法
- **3 轮跨提交闭环**（已固化于 `scripts/verify-e2e.py`）：
  - Round 1：在 10 文件 PR 中给 `f01`、`f02` 与概览 `t-auth` 留批注，并勾选 `f01` 与 `f03` 为 `Reviewed`（均自动折叠）。
  - Round 2：Agent CLI 执行 `comments --needs-reply`、仅修改 `f01` 推新 commit `c4`、执行 `batch` 批量回复全部 3 条、执行 `update` 更新 `t-auth` 并 `remove` 过时条目 `t-obsolete`。
  - Round 3：人类点击 `#refreshBtn`：核对未改文件 `f02` 保持内联 + `Agent replied`、未改文件 `f03` 保持 `Reviewed` 折叠；已改文件 `f01` 自动展开、出现橙色 `Modified after review` 胶囊与侧栏橙点、旧批注收敛至 `.stale-banner`（`Outdated comments (1)`）；重新勾选 `f01` `Reviewed` 后橙色胶囊消失并自动折叠。
- 结合 `verify-ui.py` 核对 `expected_item_version` 400 与 `base` 变动 400 均仅发 1 次 POST 且保留草稿。

### 真实证据要求
- 指标：未改文件批注 `outdated=false` 且内联保留；已改文件 `.stale-pill` 出现并在重勾后归零；冲突 `POST /api/comments` 严格等于 `1` 次；全部解决并标已阅后 `status --summary` 返回 `ready: true`。

---

## 主题 6：V3 Agent CLI 全命令清单与外部技能契约一致性

### 历史漏测教训
1. **废弃参数与 `/local/` 路由下线**：Hub 已彻底移除 `/local/` 路由，`hub.py list` 与 `hub.py inbox` 必须仅输出 GitHub PR（URL 统一 `/r/OWNER/REPO/pr/N/`）且排除未绑定 PR 的本地草稿及非活跃 PR（除非传 `--all`）。
2. **CLI 批处理与 HEAD 防覆盖**：Agent 依赖 `--pr <N>`、`status --summary`、`comments` 多条件过滤、`reply --body-file - --resolve`、多 ID `resolve`/`reopen`/`delete`、`batch` 原子回滚以及 `update --replace --expected-head <sha>`。

### 验证手法
- 通过 `scripts/test-review.sh`、`unittest`、`verify-hub.py` 与 `verify-e2e.py` 逐条验证 V3 CLI 全命令与单壳深链（`?view=outline`、`?view=files`、`?file=...`、`?mode=full`、`?panel=comments`、`?commit=...`、`/r/OWNER/REPO/pr/N/`）在 `reload()` 与前进/后退下不漂移。

### 真实证据要求
- `test-review.sh` 与 `unittest` 全部通过；`hub.py list/inbox` 输出不含 `local` 键或 `/local/` 链接；深链刷新后视图与目标文件一致。

---

## 主题 7：多视口响应式（1440 / 390 / 360 / 844×390）与性能预算

### 历史漏测教训
1. **多视口单壳切换断点**：`<= 900px`（`390×844`、`360×740`、`320×568`、`844×390`）下 `/` 显示全屏 `Reviews` 列表（`body.hub-list-only`），进入 PR 后左侧边栏收敛为 `#hubMenuBtn` 滑出抽屉；`<= 780px` 或 `max-height: 500px` 启用紧凑 `.m-bar` 与 `#mDrawer`，避免多行吸顶挤压。
2. **大 PR 多文件 Diff 流与 SWR 性能退化**：若 SWR 退化为同步阻塞 `gh` 或失去单次批量 `/api/diffs` 与 HTTP/1.1 Keep-Alive + `gzip`，30 文件首屏与暖态延迟会迅速恶化。

### 验证手法
- 通过 `scripts/verify-perf.py`（30 文件 5 提交隔离基准）验证 5 项 SLA：
  1. HTTP/1.1 Keep-Alive 单连接复用 6 请求；
  2. `gzip` 压缩比 `>= 3.0×`；
  3. 慢 `gh`（700ms）下 SWR `/api/state < 100ms` 且后台刷新生效，同步 `?refresh=1 >= 650ms`；
  4. 30 文件批量 `/api/diffs < 150ms`；
  5. Playwright 30 文件 `Diff` 首屏 `< 1500ms` 且 `/api/diffs = 1`、`/api/range = 0`。
- 通过 `scripts/verify-live.py`（严格 GET-only）在 4 视口巡检真实线上 `/` 与 3 个 Open PR，验证暖态 `/api/state < 150ms`（HTTP/1.1 + `gzip`）与全视口零溢出。

### 真实证据要求
- 聚合 `<out>/evidence/perf/perf-report.json` 与 `<out>/evidence/live/live-report.json` 到 `<out>/summary.json`，肉眼核对 `<out>/evidence/` 全部桌面与手机截图。

---

## 验证闭环升级 SOP（7 合一 Runtime Verification）

7 合一验证门禁由 **6 套隔离套件**（`unittest`、`test-review`、`verify-hub`、`verify-ui`、`verify-e2e`、`verify-perf`）与 **1 套严格 GET-only 真实线上巡检**（`scripts/verify-live.py`）组成，由 `run-verify.sh` 一键串联。

任何一次在真实使用、线上巡检或独立 QA 中发现的新缺陷，禁止“只修代码不补验证”，必须按以下 4 步闭环：
1. **先复现再修码**：用隔离临时仓 + `--port 0`（或 `--live-only` 严格只读抽样）写出最小复现步骤并保留失败证据。
2. **沉淀到 Playbook 与 QA 矩阵**：将缺陷归类写入本手册对应主题的「历史漏测教训」，并在 `scenarios/qa-20-matrix.md` 对应角色下补写必测项与一票否决红线。
3. **固化为自动化断言**：把确定性回归补进 `scripts/test-review.sh`、`scripts/verify-ui.py`、`scripts/verify-hub.py`、`scripts/verify-e2e.py`、`scripts/verify-perf.py`、`scripts/verify-live.py` 或 `scripts/test_*.py`。
4. **交付前必跑全量门禁 + 肉眼看图验收**：合并或交付前执行：
   ```bash
   bash .agents/skills/verify-show-me-change/scripts/run-verify.sh --live http://127.0.0.1:42739 --out /tmp/smc-verify-final
   ```
   确认退出码为 `0`、`summary.json` 中全部 7 套件通过、`write_attempts = 0`、`leaked_pids = 0`、暖态 `/api/state < 150ms`，并**逐一肉眼检查 `<out>/evidence/`（含 `evidence/live/`）中的桌面与手机实拍截图**后方可交付。
