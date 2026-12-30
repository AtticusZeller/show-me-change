# Show Me Change

一个本地多仓库 GitHub PR 代码审阅中心。电脑和手机访问同一个服务，即可在 Linear 风格的统一单壳工作台中审阅多个仓库的 GitHub PR，并与 Agent 协同完成多轮批注与复审。

## 启动

需要 Python 3.10+、Git 与已登录的 GitHub CLI（`gh`）。运行时仅依赖 Python 标准库，内置 HTTP/1.1 Keep-Alive、`gzip` 压缩、SWR 后台刷新 `/api/state` 与单次批量 `/api/diffs`。

```bash
python3 scripts/hub.py --root ~/dev --port 42739
```

打开 [审阅中心](http://127.0.0.1:42739/)（同样支持 `http://localhost:42739/`）。启动时扫描指定目录下一层含 `github.com` `origin` 的 Git 仓库；新增仓库后重启服务。

在桌面端 Chrome 访问 `127.0.0.1`、`localhost`、HTTPS 端口或本机回环 `tailscale serve` 反代（`https://<node>.ts.net/`）时，可直接通过地址栏安装图标或页面内的 `Install app` 按钮作为独立桌面应用（PWA）安装，重复启动自动聚焦已有窗口。手机访问时追加 `--host 0.0.0.0`，用电脑的虚拟专网 IPv4 替换 `127.0.0.1`。服务沿用本机与虚拟专网 IPv4 来源限制，无账号配对；可访问服务的设备可读代码并修改本地批注与已阅进度。如需 HTTPS，可在单独端口指定证书与私钥，例如 `--port 42740 --cert fullchain.pem --key privkey.pem`（不自动申请证书）。手机端可从浏览器菜单添加到主屏幕。

## 日常使用

全站采用统一单壳 `Reviews` 工作台，交互控件统一为英文工程术语。

### 左侧常驻 `Reviews` 边栏

- **零刷新切换与聚焦模式**：桌面端打开 `/` 自动加载左侧 `Reviews` 边栏与首条活跃 PR（优先 `Ready to merge`，其次 `Open`）；点击任意 PR 通过 `history.pushState` 零刷新切换右侧工作区，顶栏 `⤢`（或快捷键 `[`）一键折叠/展开边栏并铺满主工作区。手机端（`≤ 900px`）在 `/` 展示全屏列表，进入 PR 后通过左上角菜单抽屉切换 PR。
- **`Ready to merge` / `Open` / `Merged` / `Closed` 分组与 PR Stack**：仅列出 GitHub PR（路由统一为 `/r/<owner>/<repo>/pr/<N>/`）；按同仓库 `baseRefName`/`headRefName` 链默认展开、可点击折叠展示 PR Stack（排除跨仓 Fork 误挂），可合并 PR 及根 PR 可合并的 Stack 归入 `Ready to merge`，草稿、冲突与受阻 PR 归入 `Open`（草稿以独立图标区分，冲突/受阻附状态徽标），归档仓库 PR 归入 `Closed` 并标示 `Archived`。执行 `Merge` / `Close` / `Reopen` 后左侧分组即时迁移。
- **搜索、筛选与同步**：支持按仓库、标题、分支名、编号和作者搜索（`/` 聚焦、`Esc` 清空），点击 `repo#N` 胶囊精确筛选单仓；列表展示 `Needs review`、`N comments`、`Reviewed X/Y` / `✓ Reviewed` 与 `Archived` 信号。单仓同步失败时保留缓存，点击同步图标在浮层重试。

### 审阅工作区

- **顶栏 PR 胶囊与操作**：点击 `[repo#N]` 打开快捷下拉菜单（GitHub 原页、复制 GitHub URL / 分支名 / checkout 命令 / PR 编号等）；支持 `Squash & Merge` / `Merge commit` / `Rebase & Merge`（二次确认）、`Close PR`（二次确认）与 `Reopen PR`。归档仓库标示 `Archived` 并禁用顶栏 GitHub PR 写操作及 PR 描述段落批注（本地通用批注与已阅进度仍可记录），只读权限仓库显示 `Read-only`。
- **`Overview`（双栏概览）**：左侧展示标题、作者/分支、场景图审阅（见[场景审阅设计指南](references/scene-review-spec.md)：点图上标注切换说明、跳转代码/测试或新建批注，点图预览原图并切换 `Actual size` / `Fit to screen`；PR `HEAD` 变更且未更新场景时显示 `Outdated scene`，保留旧图并禁用新建场景批注、文件跳转与整组标已阅，原有线程仍可回复与编辑）或无边框中文主题摘要（支持 `Mark all reviewed` / `✓ Reviewed` 联级提示与 `Undo` 撤销、点击条目展开内联批注）、可折叠 `PR Description`（支持原生折叠区、离线 Mermaid 图表按需渲染与点击放大、PR 内链胶囊悬停预览/零刷新跳转，以及桌面/手机端直接点按标题、段落或列表项在段下添加本地批注；段落不再完整匹配时未解决线程保留在描述底部，已解决线程默认隐藏并在回跳时显示）、`Activity` 时间线及底部 `Leave a comment...` 通用批注框；右侧吸顶元信息栏展示 `Status`、`Reviewed X / Y files` 进度条与按主题去重或语义分组的 `Files changed` 缩进树。
- **`Diff`（多文件代码流）**：子工具栏提供 `Files N` 文件树折叠、双行 `Commits N` 提交筛选弹层（含悬停详情卡）与 `Wrap` 自动换行开关（默认在卡片内折行，桌面与手机端均可切回单行横滚并保留草稿，行号与批注入口对齐首行），侧栏支持 `Filter files...` 过滤与 `j` / `k` / `r` 快捷键；多块差异提供 `↕ N unchanged lines` 上下文展开。文件阅读支持 `diff` / `preview` / `full` 三态：非紧凑布局下仅 Markdown 卡片在文件标题栏展示 `[</>|doc]` 切换（支持悬停的设备悬停或聚焦显现，无悬停宽屏触控常显），不遮挡代码正文（`preview` 支持增删改高亮、未改块与表格行折叠、修改表格琥珀色左边框、目录锚点、宽表格横滚、折叠 YAML frontmatter 及离线 Mermaid 图表渲染）；非 Markdown 源码卡片在 `diff` 模式下卡片标题栏无模式切换胶囊（紧凑工具栏仍提供 `Diff`/`Full`）。单击左侧行号可批注单行，在同一差异块内沿行号正反拖选（桌面与手机触控）可批注多行并隔离不同提交范围草稿（代码正文可自由拖选复制）；文件级批注经卡片 `⋯` 菜单 `Add file comment` 或点击已展开未改行的行号打开，完整全文经 `⋯` 菜单 `View full file` 进入（标题栏提供 `Back to diff`）。勾选 `☐ Reviewed` 自动折叠卡片；后续提交修改已阅文件时自动解除已阅并展示橙色 `Modified after review` 胶囊（重勾后消退并折叠），过期批注收敛在卡片内 `Outdated comments (N)` 横幅。
- **`Comments`（批注收件箱与线程卡片）**：集中查看 `Unresolved` / `Resolved` 线程并置顶 `Agent replied`；线程卡片底部常驻 `Leave a reply...` 回复框，悬停展示 `Resolve` 与 `⋯` 菜单（支持 `Edit...`、`Resolve` / `Reopen`、复制以及在 Web 端直接 `Delete` 任意批注），点 `↗` 跳回对应位置：文件可用时，有效且未解决的行批注跳回单行或多行末行，已解决或过期的文件批注跳至卡片顶部线程；PR 描述段落与概览条目可跳回对应线程（含已解决线程）。

### 数据与存储

- 打开详情时按需拉取 Git 对象，按路径计算净变化（重命名计为删旧增新）。
- 审阅数据（含本地场景图 PNG，不上传 GitHub）保存在各仓库 Git 公共目录的 `show-me-change/` SQLite 库中，Hub 列表缓存在 `~/.cache/show-me-change/`。

## 给 Agent 使用

执行 `bash scripts/install.sh` 将 `show-me-change` 与 `show-me-change-hub` 软链到 `~/.local/bin`（保留本仓库目录）。运行 `--help` 查看完整参数。

```bash
show-me-change-hub inbox --awaiting agent
show-me-change-hub list
show-me-change --repo ~/dev/skills --pr 144 status --summary
show-me-change --repo ~/dev/skills --pr 144 comments --needs-reply
show-me-change --repo ~/dev/skills --pr 144 reply 3 --body-file - --resolve
show-me-change --repo ~/dev/skills --pr 144 resolve 1 2
show-me-change --repo ~/dev/skills --pr 144 delete 1 2        # CLI 仅删除已解决线程
show-me-change --repo ~/dev/skills --pr 144 batch ops.json
show-me-change --repo ~/dev/skills --pr 144 update scene.json --replace --image flow.png
show-me-change --repo ~/dev/skills --pr 144 update outline.json --replace --expected-head <sha>
```

面向用户的 `show-me-change` 技能位于独立的 `skills` 仓库；未生成概览的 PR 同样可直接审阅代码与批注。

## 验证与离线组件

完整 7 合一门禁契约、Playwright Chromium 离线安装、分主题验证手册与 20 人 QA 矩阵见 [verify-show-me-change](.agents/skills/verify-show-me-change/SKILL.md)；浏览器离线依赖构建与许可证见 [references/runtime.md](references/runtime.md)。
