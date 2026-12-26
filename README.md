# Show Me Change

一个本地多仓库 GitHub PR 代码审阅中心。电脑和手机打开同一个服务，即可在 Linear App 风格的统一单壳工作台中审阅多个仓库的 GitHub PR，并与 Agent 协同完成多轮批注与复审。

## 启动

需要 Python 3.10 以上、Git 和已登录的 GitHub CLI（`gh`）。运行时仅依赖 Python 标准库，内置 HTTP/1.1 Keep-Alive、`gzip` 压缩、SWR 后台刷新 `/api/state` 与单次请求批量 `/api/diffs` 加速。

```bash
python3 scripts/hub.py --root ~/dev --port 42739
```

打开 [审阅中心](http://127.0.0.1:42739/)。启动时会扫描指定目录下一层带 `github.com` `origin` 的 Git 仓库；新增仓库后重启服务。

手机访问时在命令末尾加 `--host 0.0.0.0`，用电脑的虚拟专网 IPv4 替换 `127.0.0.1`。服务沿用本机与虚拟专网 IPv4 来源限制，没有账号和设备配对；可访问服务的设备可读代码并修改本地批注与已阅进度。需要 HTTPS 时，可在单独端口指定证书与私钥，例如 `--port 42740 --cert fullchain.pem --key privkey.pem`（不会自动申请证书）。手机端如需快捷入口，可直接从浏览器菜单添加到主屏幕。

## 日常使用

全站采用 **Linear App 统一单壳 Reviews 架构**（已移除旧版双页 `assets/hub.html` 与 `Approve ▾` 按钮），交互控件采用统一英文工程术语（`Reviews`、`Open` / `Merged` / `Closed`、`Overview` / `Diff` / `Comments`、`Files N`、`Filter files...`、`Commits N`、`Diff` / `Full`、`Reviewed`、`Modified after review`、`Mark all reviewed` / `✓ Reviewed`、`Archived`）。

### 左侧常驻 `Reviews` 边栏（纯 GitHub PR Hub）

- **单壳零刷新切换**：桌面端打开 `/` 自动加载左侧 `Reviews` 边栏与第一条 `Open` PR；点击任意 PR 通过 `history.pushState` **零整页刷新**切换右侧审阅工作区，支持顶栏 `⤢`（或快捷键 `[`）一键折叠/展开边栏。手机端（`≤ 900px`）打开 `/` 展示全屏 PR 列表，进入 PR 后可通过左上角菜单按钮随时拉出抽屉切换 PR。
- **`Open` / `Merged` / `Closed` 三分组**：仅展示 GitHub PR（路由统一为 `/r/<owner>/<repo>/pr/<N>/`，已移除 Hub 中的 `Local` 条目与 `/local/` 路由）；归档仓库 PR 自动归入 `Closed` 分组并标示 `Archived`，不混入 `Open`。在 PR 内执行 `Merge` / `Close` / `Reopen` 后，左侧分组无需手动刷新即可即时迁移。
- **搜索、仓库胶囊与同步浮层**：支持按仓库、标题、编号与作者组合搜索（`/` 聚焦、`Esc` 清空），点击 `repo#N` 胶囊精确筛选单个仓库；列表行展示 `Needs review`、未解决批注数（`1 comment` / `N comments`）、`Reviewed X/Y` / `✓ Reviewed` 与 `Archived` 信号。单仓同步失败时保留上次缓存，点击同步图标弹出失败浮层重试（再次点击不会误触发同步）。

### 审阅工作区

- **极速加载链路**：服务端启用 HTTP/1.1 Keep-Alive 与 `gzip`；`/api/state` 采用 SWR（Stale-While-Revalidate）即时返回缓存并在后台异步刷新 GitHub 元数据（暖态响应 `< 150ms`）；`Diff` 视图通过单次批量 `/api/diffs` 请求一次取回范围内全部 Diff，减少往返延迟。
- **`Overview`（双栏概览）**：左侧展示标题、作者与分支信息、无边框中文主题摘要（支持一键 `Mark all reviewed` / `✓ Reviewed` 与直接点击文本块展开内联批注，拖选复制不误触）、可折叠 `PR Description`（`Show more` / `Collapse`）与 `Activity` 提交/批注时间线；右侧吸顶元信息栏展示 `Status`、`Reviewed X / Y files` 进度条与可展开 `Files changed` 分组。
- **`Diff`（多文件代码流）**：顶部子工具栏提供 `Files N` 文件树折叠按钮与双行 `Commits N` 提交筛选弹层（展示提交主题、短 SHA / 时间 / 文件数及悬停详情卡）；侧栏内置 `Filter files...` 实时路径过滤与 `j` / `k` / `r` 快捷键定位。勾选 `☐ Reviewed` 后文件卡片自动折叠收起（随时可展开）；若后续提交改到已阅文件，自动解除已阅并展开，同时在文件头展示橙色 `Modified after review` 胶囊（侧栏同步橙点，重新勾选 `Reviewed` 后自动消失并折叠）。过期或基线变动批注收敛在对应文件卡片内的 `.stale-banner`（`Outdated comments (N)`）；支持 `Diff` / `Full` 切换（Markdown 全文支持目录锚点、宽表格横向滚动与折叠 YAML frontmatter）以及直接点击 Diff 行展开内联批注。
- **`Comments`（批注收件箱）**：集中查看 `Unresolved` 与 `Resolved` 批注线程，置顶标示 `Agent replied` 待复核条目；支持行内 `Reply`、`Resolve`、`Reopen`、`Delete`（仅允许删除已解决线程）以及点 `↗` 跳回对应文件行或概览条目。
- **顶栏 PR 快捷操作**：提供 `[repo#N]` GitHub 原页胶囊（悬停展示完整 `owner/repo#N`）、复制链接按钮、`Squash & Merge` / `Merge commit` / `Rebase & Merge`（带二次确认防误点）、`Close PR`（带二次确认）与 `Reopen PR`；归档仓库自动进入唯一 `Archived` 只读态（隐藏全部写操作按钮，直接 POST 写接口返回 HTTP `400`），只读权限仓库显示 `Read-only`。

### 数据与存储

- 打开详情时按需拉取 Git 对象，详情页按路径计算净变化（重命名计为删旧增新）。
- 审阅业务数据保存在各仓库 Git 公共目录的 `show-me-change/` 下，Hub 列表缓存在 `~/.cache/show-me-change/`，多设备共享已保存的进度与讨论。

## 给 Agent 使用

在本仓库执行 `bash scripts/install.sh`，将 `show-me-change` 与 `show-me-change-hub` 链接到 `~/.local/bin`（请保留本仓库目录）。运行 `show-me-change --help` 与 `show-me-change-hub --help` 查看完整参数。

```bash
# 跨仓库只读汇总（未解决批注 / 进行中 GitHub PR）
show-me-change-hub inbox --awaiting agent
show-me-change-hub list

# 单仓库定位审阅（支持 --pr <N> 免手拼 pr-<N>）与紧凑状态摘要
show-me-change --repo ~/dev/skills list
show-me-change --repo ~/dev/skills --pr 144 status --summary

# 过滤查询批注、回复（支持文件/stdin 与一步解决）、多 ID 批量操作与原子 batch
show-me-change --repo ~/dev/skills --pr 144 comments --needs-reply
show-me-change --repo ~/dev/skills --pr 144 comments --awaiting-human --file README.md --item topic-1
show-me-change --repo ~/dev/skills --pr 144 reply 3 --body-file - --resolve
show-me-change --repo ~/dev/skills --pr 144 resolve 1 2
show-me-change --repo ~/dev/skills --pr 144 reopen 1 2
show-me-change --repo ~/dev/skills --pr 144 delete 1 2
show-me-change --repo ~/dev/skills --pr 144 batch ops.json

# 更新中文概览（支持全量替换与 HEAD 防覆盖校验）
show-me-change --repo ~/dev/skills --pr 144 update outline.json --replace --expected-head <sha>
```

面向用户的 `show-me-change` 技能位于独立的 `skills` 仓库，用于为 PR 生成/更新中文概览并协同处理批注；未生成概览的 PR 同样可直接审阅代码与批注。

## 验证（7 合一 Runtime Verification）

所有自动化回归、端到端/性能隔离门禁与严格只读线上巡检统一通过仓内脚本执行：

```bash
# 1. 只读环境体检（工具链、暂存导入、离线 Chromium、42739 状态）
bash .agents/skills/verify-show-me-change/scripts/run-verify.sh --doctor

# 2. 交付前必跑全量门禁（6 套隔离套件 + 严格 GET-only 真实线上巡检）
bash .agents/skills/verify-show-me-change/scripts/run-verify.sh --live http://127.0.0.1:42739 --out /tmp/smc-verify-run

# 3. 仅跑隔离套件（不访问线上）或仅跑只读线上巡检
bash .agents/skills/verify-show-me-change/scripts/run-verify.sh --out /tmp/smc-verify-run
bash .agents/skills/verify-show-me-change/scripts/run-verify.sh --live-only http://127.0.0.1:42739 --out /tmp/smc-verify-live
```

7 合一验证体系由 6 套隔离门禁（`unittest`、`scripts/test-review.sh`、`scripts/verify-hub.py`、`scripts/verify-ui.py`、`scripts/verify-e2e.py`、`scripts/verify-perf.py`）与 1 套严格 GET-only 线上巡检（`scripts/verify-live.py`，在 Playwright context 层拦截并中止任何非 `GET`/`HEAD` 请求，零写入）组成。脚本会将所有实拍截图收集至 `<out>/evidence/`，并将各套件耗时、性能指标、线上巡检报告与进程泄漏检测汇总到 `<out>/summary.json`。交付前务必执行 `--live http://127.0.0.1:42739` 并肉眼检查 `<out>/evidence/` 中的桌面与手机实拍截图。

更多分主题验证手册、20 人 QA 矩阵索引以及 Plannotator、`jsdiff`、`markdown-it` 的离线构建与许可证信息见 [运行时验证与离线组件说明](references/runtime.md)；Playwright Chromium 离线安装方式与 Agent 验证闭环见 [verify-show-me-change 技能](.agents/skills/verify-show-me-change/SKILL.md)。
