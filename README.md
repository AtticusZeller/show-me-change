# Show Me Change

一个本地多仓库代码审阅中心。电脑和手机打开同一个服务，即可审阅多个仓库的 GitHub PR 与本地审阅，并与 Agent 协同完成多轮批注与复审。

## 启动

需要 Python 3.10 以上、Git 和已登录的 GitHub CLI（`gh`）。运行时仅依赖 Python 标准库。

```bash
python3 scripts/hub.py --root ~/dev --port 42739
```

打开 [审阅中心](http://127.0.0.1:42739/)。启动时会扫描指定目录下一层带 `github.com` `origin` 的 Git 仓库；新增仓库后重启服务。

手机访问时在命令末尾加 `--host 0.0.0.0`，用电脑的虚拟专网 IPv4 替换 `127.0.0.1`。服务沿用本机与虚拟专网 IPv4 来源限制，没有账号和设备配对；可访问服务的设备可读代码并修改本地批注与已阅进度。需要 HTTPS 时，可在单独端口指定证书与私钥，例如 `--port 42740 --cert fullchain.pem --key privkey.pem`（不会自动申请证书）。手机端如需快捷入口，可直接从浏览器菜单添加到主屏幕。

## 日常使用

### Hub 首页

- **「`Open` / `History`」双栏**：默认进入 `Open`，聚合全部未关闭的 GitHub PR（含 `Draft`）与本地审阅；切换到 `History` 时按需懒加载已合并与已关闭 PR。
- **搜索与仓库胶囊精确筛选**：支持按仓库、标题、编号与作者组合搜索，也可点击仓库胶囊精确筛选单个仓库。
- **协作信号**：列表行直接展示 `Needs review N`、未解决批注数（`1 comment` / `N comments`）、`Reviewed X/Y` 进度（含 `✓ Reviewed` 完成标记）、`Local` 标记以及归档仓库的 `Archived` 只读标签，一眼识别需要人介入的审阅。
- **同步与后退自动校准**：首页通过 `ETag` 自动同步并按需刷新；从审阅页返回或浏览器后退时自动校准最新的批注与已阅计数。单个仓库同步失败时保留上次缓存，并可通过同步浮层重试。

### 审阅页

- **`Overview`（概览）**：展示中文主题说明卡片与可折叠 `PR Description` 面板；支持在主题卡上一键 `Mark all reviewed`（`✓ Reviewed`）并与文件已阅状态联动；直接点击文本块即可展开内联批注（拖选复制文本不误触）。
- **`Files`（文件视图）**：采用 Linear 风格多文件纵向 Diff 流，配合侧栏文件树与 `j` / `k` 快捷键定位；点击 `Mark reviewed`（变为 `✓ Reviewed`）后自动折叠收起（随时可点击展开，后续提交改到该文件时自动解除已阅并展开）；过期或基线变动批注收敛在对应文件卡片内的 `.stale-banner`（`Outdated comments (N)`）；支持 `Diff` / `Full` 切换（Markdown 全文支持目录锚点、宽表格横向滚动与折叠 YAML frontmatter）、单次提交筛选（在 `All changes` 与单提交间切换），以及直接点击 Diff 行展开内联批注。
- **`Comments`（批注收件箱）**：集中查看 `Unresolved` 与 `Resolved` 批注线程，置顶标示 `Agent replied` 待复核条目；支持行内 `Reply`、`Resolve`、`Reopen`、`Delete`（仅允许删除已解决线程）以及点 `↗` 跳回对应文件行或概览条目。
- **Linear 风格 GitHub PR 操作栏**：在 GitHub PR 审阅页提供 `Approve`、`Request changes`、`Squash & Merge` / `Merge commit` / `Rebase & Merge`（带二次确认防误点）、`Close PR`（带二次确认）、`Reopen PR` 及 `GitHub ↗` 原页直达；归档仓库自动进入 `Archived` 只读态（隐藏全部写操作按钮，仅保留 `GitHub ↗`）。

### 数据与存储

- 打开详情时按需拉取 Git 对象，详情页按路径计算净变化（重命名计为删旧增新）。
- 审阅业务数据保存在各仓库 Git 公共目录的 `show-me-change/` 下，Hub 列表缓存在 `~/.cache/show-me-change/`，多设备共享已保存的进度与讨论。

## 给 Agent 使用

在本仓库执行 `bash scripts/install.sh`，将 `show-me-change` 与 `show-me-change-hub` 链接到 `~/.local/bin`（请保留本仓库目录）。运行 `show-me-change --help` 与 `show-me-change-hub --help` 查看完整参数。

```bash
# 跨仓库只读汇总（未解决批注 / 进行中 PR 与本地审阅）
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

面向用户的 `show-me-change` 技能位于独立的 `skills` 仓库，用于为 PR 或本地分支生成/更新中文概览并协同处理批注；未生成概览的 PR 同样可直接审阅代码与批注。

## 验证

所有自动化回归与隔离浏览器验证统一通过仓内脚本执行（不触碰线上 `42739` 端口）：

```bash
bash .agents/skills/verify-show-me-change/scripts/run-verify.sh --doctor
bash .agents/skills/verify-show-me-change/scripts/run-verify.sh --out /tmp/smc-verify-run
```

该脚本依次在隔离临时环境中运行 `unittest`、`scripts/test-review.sh`、`scripts/verify-hub.py` 与 `scripts/verify-ui.py`，并把日志、截图与 `summary.json` 汇总到 `--out` 目录。

更多分主题验证手册、20 人 QA 矩阵索引以及 Plannotator、`jsdiff`、`markdown-it` 的离线构建与许可证信息见 [运行时验证与离线组件说明](references/runtime.md)；Playwright Chromium 离线安装方式见 [verify-show-me-change 技能](.agents/skills/verify-show-me-change/SKILL.md)。
