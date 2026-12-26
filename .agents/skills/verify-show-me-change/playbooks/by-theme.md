# Show Me Change 分主题实战验证手册（By-Theme Playbook）

本手册按 7 大主题沉淀历史实测与线上漏测教训，供开发者（写完改代码前自检）与独立验证者（PR 验收与日常巡检）按改动面路由使用。所有写入类测试一律在隔离临时仓 + `--port 0` 执行；线上 `http://127.0.0.1:42739/` 仅限只读抽样（Playwright 必须拦截非 `GET` 请求）。

---

## 主题 1：首页 Hub、多仓库同步与返回刷新

### 历史漏测教训
1. **后退命中旧 SSR 缓存导致批注角标消失**：进入 PR 写批注后点击浏览器后退，命中 `GET /` 的历史/SSR 旧状态，刚新增的批注数不更新。
2. **冷开 PR 与 30s TTL 同步 `gh pr view` 阻塞**：`Review.state()` 与 `active_range()` 在 30s 过期后同步调 `gh pr view`，导致冷开 PR（甚至已合并 PR）首屏卡顿 0.85–1.81s，阅读满 30s 切文件突发 ~650ms 延迟。
3. **无尾斜杠路由 404 与不存在 slug 首页 200**：访问 `/r/OWNER/REPO/local/KEY` 缺 `/` 直接 404；访问不存在的 `/r/OWNER/REPO/local/NONEXISTENT/` 首页仍返 200 HTML，直到请求 `/api/state` 才暴露 404。
4. **手机端同步失败浮层 `#syncPop` 点击穿透**：浮层无全屏遮罩，点外部空白关闭时直接穿透误触底部 PR 卡片或仓库胶囊。
5. **Hover 预热副作用**：仅悬停未打开的 PR 卡片就在磁盘创建了 `pr-<N>.sqlite3`。

### 验证手法
- 启动隔离 `hub.py --port 0 --root <tmp> --cache <tmp>/cache`（含 mock `gh`，至少 2 个仓库、含 `OPEN`/`MERGED` PR 与同名本地审阅）。
- 核对首屏 SSR 注入、`/api/pulls?scope=open&slim=1` ETag + `If-None-Match` 返回 `304`、`历史` Tab 懒加载、跨仓库搜索（如 `alpha #12`）。
- 实测「首页 → 进 PR 留批注 → 点击返回箭头 & 浏览器 `go_back()` → 检查首页批注角标是否实时刷新」。
- 实测带/不带尾斜杠 URL、不存在的 local/PR slug，以及手机 `390×844` 下点击 `#syncBtn` 浮层外侧是否穿透触发底部导航。

### 真实证据要求
- 截图：`hub-1440.png`、`hub-390.png`、`hub-sync-pop-390.png`（确认无溢出且无误跳转）。
- 指标：首屏与 `304` 命中状态码、`go_back()` 后首页批注计数与磁盘 SQLite 一致、`pageerror=0`、`console.error=0`、非预期 HTTP `>=400 = 0`。

---

## 主题 2：文件树、代码 Diff、长文件与 Markdown 全文渲染

### 历史漏测教训
1. **`README.md` 相对链接崩溃（线上漏测 `72e2e9d`）**：新版阅读器重构 DOM 后，未在真实含相对链接的 Markdown 上验证，`markdown.js` 找不到旧选择器导致整篇全文无法渲染。
2. **Markdown 表格挤成“单字竖条”**：`.md-body` 全局 `overflow-wrap: anywhere` + `table { display: block }`，导致 10 列表在桌面与手机全被压成单字竖排且无法自然横向滚动。
3. **文档内所有链接完全“隐身”**：全局 `a { color: inherit; text-decoration: none; }` 覆盖了 `.md-body`，手机端无 hover 完全看不出链接可点。
4. **锚点遮挡与跨文件 `#锚点` 丢失**：目录锚点跳完被吸顶栏（桌面 97px / 手机 86px）盖住；点击 `other.md#section` 切文件后丢弃 `#section`。
5. **Frontmatter 截断与长文件退化**：展开 YAML frontmatter 时长 `description` 单行横滚 4.8–7.2×；`>1500` 行源码切「全文」后行号彻底消失；桌面切文件不重置 `scrollY`；长行横滚时短行背景与 hunk 栏截断；`j`/`k` 连切 52 文件侧栏高亮滚出视野；全文模式预取仍拉 `/api/range`。

### 验证手法
- **必用真实复杂度 Markdown 夹具**：同时包含 YAML frontmatter（含超长 `description` 和 HTML 字符防 XSS）、同文件目录 `#锚点`、PR 内跨文件相对链接（带 `#锚点`）、PR 外仓库相对链接、外链、宽 8+ 列 Markdown 表格、行内 `` `code` `` 与代码块。
- 核对文件树目录折叠/展开、多目录合并展示、差异 ↔ 全文切换、单文件 >1500 行源码全文、超长单行（>160 字符）横滚以及 `j`/`k` 连续切文件。

### 真实证据要求
- 截图：`diff-1440.png`、`diff-longline-1440.png`、`md-full-1440.png`、`md-table-390.png`、`raw-large-1440.png`。
- 指标：计算样式验证 `.md-body a[href]` 与正文颜色/下划线有显著区分；表格列宽未发生异常单字折行；锚点点击后目标标题 `getBoundingClientRect().top >= headerBottom`；XSS 注入字符串按纯文本转义（`<strong>` 节点数为 0）；切文件后滚动回顶。

---

## 主题 3：概览、主题一键全已阅与 PR 描述面板

### 历史漏测教训
1. **`SKILL.md` 与 V2 UI 契约脱节**：`review.py:update()` 强校验必传 `section` 且维护 `reviewed.items`，但 V2 概览既不渲染 `section` 也不展示条目/主题已阅状态，导致人类看不出一眼进度、冷启动 Agent 写死无用字段。
2. **概览往返跳文件丢滚动位置**：从概览中下部点击文件胶囊跳到 Diff，再切回概览直接回到顶部（`outlineScrollY` 丢失）。
3. **手机端隐藏 `.hero` 致上下文失明**：无主题 PR 或切到「文件」视图时，手机 `390px` 隐藏 PR 标题、总改动 `+增/-删`、已阅计数 `k/n` 与提交切换器，同名文件无法辨认完整路径。
4. **长行内代码撑宽手机概览**：概览文本含较长 `` `identifier` `` 时在 `390px` 撑宽至 `454px`。
5. **本地与 PR 默认落点/PR 描述缺失**：PR 有主题时默认视图行为与本地审阅不一致；需要确认 PR 描述面板（若存在）与主题概览的切换顺畅无遮挡。

### 验证手法
- 构造包含多主题（1 主题多条目 + 跨文件）、长 `` `code` `` 词条、以及 0 主题纯代码 PR 两类样本。
- 实测：概览展示与主题一键标已阅/文件已阅联动 → 刷新核对持久化 → 概览点文件胶囊跳 Diff 再返回概览检查滚动位置 → 检查 PR 描述/元信息面板可见性与统计一致性。

### 真实证据要求
- 截图：`outline-1440.png`、`outline-390.png`、`notopic-pr-390.png`。
- 指标：概览文件胶囊覆盖率 100%、主题/文件已阅状态在刷新后与 CLI `status` 一致、双视口 `scrollWidth <= innerWidth`、零主题 PR 时 `#viewSwitch` 正确隐藏。

---

## 主题 4：提交范围单选与净差异语义

### 历史漏测教训
1. **手机端提交弹层 `#scopePop` 向右严重溢出**：在 `390×844` 与 `360×740` 概览页点开「N 次提交」弹层，弹层 `right` 达 `502–532px`（溢出 142px），直接撑爆移动端视口触发整页缩放。
2. **手机端切单次提交后失去退出入口**：进入文件视图后 `.hero` 隐藏，若之前选了单次提交，用户既看不到当前处于单提交筛选态，也找不到清除按钮。
3. **净差异与单次提交统计混淆**：中间提交新增又被后续提交删除的文件（净改动为 0）在「全部净改动」与单次提交下文件列表、增删行数必须严格对齐 `git diff --no-renames --numstat` 与 `git show --diff-merges=first-parent`。

### 验证手法
- 使用至少 3 个提交的夹具（包含：提交 A 新增临时文件、提交 B 删除该文件、提交 C 修改核心文件）。
- 桌面 `1440` 与手机 `390`/`360` 均打开提交下拉菜单，测量弹层 `getBoundingClientRect().right <= innerWidth`；切换单次提交核对文件树、增删计数、Diff 与概览过滤；点击清除按钮恢复「全部净改动」。

### 真实证据要求
- 截图：`scope-pop-1440.png`、`scope-pop-390.png`、`scope-pop-360.png`。
- 指标：弹层左右边界完全在 `[0, innerWidth]` 内、整页 `scrollWidth === innerWidth`、单提交与净差异统计与 `git` 原生输出 100% 吻合。

---

## 主题 5：多轮人机批注、Agent 回复、过期与跳转闭环

### 历史漏测教训
1. **任意新提交导致未改文件批注集体 `outdated` 并从 Diff 蒸发**：Agent 仅修改文件 A 推新 commit，未改动的文件 B 的默认范围批注因绑定全局 `head` 全部变 `outdated: true`，侧栏红点与行内卡片消失，收件箱 `↗` 跳过去只闪一行找不到气泡，且收件箱无「已过时」提示。
2. **多轮同步断层与编写冲突**：面板无轮询与手动刷新键（仅 `visibilitychange` 触发）；正在写批注切回前台会跳过同步且不补拉，提交易 400 报错；取消后页面停留在陈旧 head。
3. **收件箱按 `Esc` 双层穿透**：在收件箱点「回复」打开输入框后按一次 `Esc`，直接关闭输入框并顺带退出收件箱。
4. **交互与移动端布局痛点**：长行横滚后批注框滚出视野并猛拽回最左；手机轻触/微滑 Diff 误弹批注框并重置横滚；关闭 `#mDrawer` 点击穿透误弹底层批注框；手机 `390px` 下收件箱长文件路径裁切掉右侧 `↗` 箭头。

### 验证手法
- 跑完整 3 轮闭环（文件 A + 文件 B + 概览条目同时留批注 → Agent 用 CLI `comments` 读出并 `reply` → 仅修改文件 A 提交新 `head` 并更新摘要 → 触发前台同步/刷新 → 核对文件 A/B 的内联卡片、过时标识、收件箱过滤与 `↗` 跳转、解决→重开→删除）。
- 桌面端实测在收件箱回复框按 `Esc`（应仅关输入框，停留在收件箱）；手机端实测滑屏阅读 Diff 与点击 `#mDrawer` 外部关闭是否误触批注框。

### 真实证据要求
- 截图：`comment-inline-1440.png`、`inbox-replied-1440.png`、`inbox-longpath-390.png`、`after-new-commit-untouched-file.png`。
- 指标：未改文件批注在新提交后保留内联可见或清晰标注状态；`Esc` 层级正确；点击收件箱 `↗` 跳转后目标行/气泡可见；未解决线程调用 `delete` 必被拒绝（HTTP 400 / CLI 非零退出），已解决线程可删。

---

## 主题 6：Agent CLI 接口与 SKILL 契约一致性

### 历史漏测教训
1. **废弃链接参数与深链刷新劫持**：`SKILL.md` 曾推荐 `?view=split&by=file&mode=full`，V2 UI 静默剥离 `view=split&by=file` 并落入不可行内批注的全文视图；前端自己写入的 `/?file=path` 刷新时因 `fetchState()` 漏判 `file`/`mode` 被强踢回 `?view=outline`。
2. **CLI 能力与契约缺口**：`update` 遇旧 `head` 需报错拦截、仅 upsert 无法删旧条目、强要求 `section`；`serve` 的 `SHOW_ME_CHANGE_HEAD` 仅被动在 `/api/state` 被请求时吐出；`status`/`comments` 在多轮批量处理中缺摘要与过滤辅助。

### 验证手法
- 按冷启动 Agent 视角逐条执行 `SKILL.md` 中的命令：`init`（本地与 PR）、`status`、`update`（正常、缺字段、旧 `head`）、`comments`（全量/`--open`/`--commit`/`--outdated`）、`reply`、`resolve`、`reopen`、`delete`（未解决拦截 + 已解决删除）、`serve --port 0`。
- 用 Playwright 打开 `SKILL.md` 和前端 `syncUrl()` 生成的每一类 URL（默认根路径、`?view=outline`、`?file=...`、`?mode=full`、`?panel=comments`、Hub `/r/OWNER/REPO/local/KEY/`），并执行 `page.reload()` 与前进/后退核对视图不跑偏。

### 真实证据要求
- 命令输出日志：每条 CLI 命令的真实 exit code 与 JSON stdout/stderr（存至 `--out` 日志）。
- 深链复核记录：刷新前后 `location.href`、当前激活视图与目标文件一致，无非预期跳转回概览。

---

## 主题 7：多视口响应式（1440 / 390 / 360 / 844×390）与性能预算

### 历史漏测教训
1. **多视口断点错位**：`360×740` 窄安卓与 `390×844` 下弹层/长路径/长代码撑破；`844×390` 横屏触发 `@media (max-height: 500px)` 紧凑栏 `.m-bar` 时需防吸顶重叠与按钮挤压；手机单按钮 `#mMode` 在全文态显示蓝底高亮「差异」文案反向误导。
2. **桌面吸顶微重叠与大 PR 性能隐患**：`header` 含 1px 底边框高 49px 与 `.reader-bar` `top: 48px` 重叠 1px；冷开 PR 同步 `gh` 卡顿 >1s；>1500 行全文丢行号；52 文件大 PR 需监控 DOM 规模与 60 FPS 滚动。

### 验证手法
- 在 4 个必测视口（`1440×900`、`390×844`、`360×740`、`844×390`）遍历 Hub、Diff、Markdown 全文、概览、提交弹层、收件箱。
- 对真实大 PR（>= 20 文件或单文件 >= 1000 行）采集首屏加载耗时、命中预取切文件耗时、Markdown/源码全文渲染耗时、60 帧滚动平均帧时与卡顿帧（`>33ms`）数。

### 真实证据要求
- 截图：每个视口至少保留首页/文件/概览/弹层关键截图（如 `360x740-scope.png`、`844x390-files.png`）。
- 性能预算参考：
  - 整页横向溢出 `scrollWidth <= innerWidth`（4 视口全视图 0 例外）；
  - 热开与命中预取切文件 `< 100ms`；
  - 60 帧滚动平均帧时 `<= 20ms`，严重掉帧（`> 33ms`）`= 0`；
  - 冷开大 PR 不应出现无响应白屏或超过 2s 的未提示卡死。

---

## 验证闭环升级 SOP（把每一次漏测变成永久防线）

任何一次在真实使用或独立 QA 中发现的新缺陷，禁止“只修代码不补验证”，必须按以下 4 步闭环：
1. **先复现再修码**：用隔离临时仓 + `--port 0`（或真实只读 PR 样本）写出最小复现步骤并截下失败前截图/HTTP/CLI 证据。
2. **沉淀到 Playbook 与 QA 矩阵**：将缺陷归类写入本手册对应主题的「历史漏测教训」，并在 `scenarios/qa-20-matrix.md` 对应角色下补写必测项与一票否决红线。
3. **固化为自动化断言**：把确定性回归补进 `scripts/test-review.sh`、`scripts/verify-ui.py`、`scripts/verify-hub.py` 或 `scripts/test_*.py`（例如含相对链接的 Markdown 必测夹具）。
4. **全量复跑与看图验收**：合并前运行 `bash .agents/skills/verify-show-me-change/scripts/run-verify.sh --out /tmp/smc-verify-final`，肉眼检查新截图与 `summary.json` 零报错、零残留进程后方可交付。
