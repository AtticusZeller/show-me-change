# Show Me Change

一个本地审阅中心。电脑和手机打开同一个服务，就能看多个仓库的 GitHub PR，也可以接着看之前的本地审阅。

## 启动

需要 Python 3.10 以上、Git 和已经登录的 GitHub CLI。运行时只用 Python 标准库。

```bash
python3 scripts/hub.py --root ~/dev --port 42739
```

打开 [审阅中心](http://127.0.0.1:42739/)。启动时会检查指定目录下一层的 Git 仓库，读取指向 github.com 的 `origin`。添加新仓库后重启服务。

手机访问时，在启动命令末尾加 `--host 0.0.0.0`。用电脑已有的虚拟专网地址替换链接中的 `127.0.0.1`。沿用原审阅页的本机和虚拟专网 IPv4 来源限制，没有账号和设备配对。能访问服务的设备可以读代码和修改本地批注、进度。

## 添加到手机主屏幕

在手机浏览器打开审阅中心，点右上角“安装”。iPhone 或 iPad 在 Safari 里点分享，选择“添加到主屏幕”。Android Chrome 在支持安装时会弹出系统提示。用普通 HTTP 访问电脑的专网地址时，请从浏览器菜单添加主屏幕快捷方式。访问审阅内容需要连到电脑。

如果已有手机信任、与访问地址匹配的证书，可以在单独端口启动 HTTPS 实例，例如在启动命令中指定 `--port 42740 --cert fullchain.pem --key privkey.pem`。应用不会申请证书或更改网络设置。

## 日常使用

- “进行中”包含草稿。“已关闭”只列出未合并就关闭的 PR。“本地”保留用分支或提交创建的审阅。用仓库下拉框和标题、编号、作者搜索缩小范围。
- 打开首页时自动同步。页面保持打开时，默认每 3 分钟增量查询一次。点“同步”会重新拉取全部分页。单个仓库失败时保留上次的列表，并标出失败的仓库。
- 打开 PR 默认看整个 PR 的净差异。点“概览”读中文说明。本地审阅有说明时优先打开概览。用左上角的返回箭头回到原列表。读完一组的所有相关文件，说明会跟着打勾。仅筛选部分提交时，勾选只记录所选内容。
- 在“文件”里点文件名打开目录，点箭头或用 `j`、`k` 切换文件。点“原文”读所选范围内最后一次修改后的文件。Markdown 还可以点“预览”。选中文字后点“转到差异批注”，可定位到唯一匹配的新增行。其他情况请在差异中点行号或选择同一段的多行。未发送的草稿可以从批注收件箱找回。
- 首页的行数来自 GitHub。详情使用 Git 按路径计算净变化，重命名计为删除旧文件再新增。打开“⋯ → 提交范围”，默认全选。只勾部分提交再点“应用”，同一文件的差异按提交顺序分段显示，行数逐次合计。点“已选”可重新选择。
- GitHub 同步只读。打开详情时会按需拉取 Git 对象。审阅业务数据保存在各仓库 Git 公共目录的 `show-me-change/` 下，列表缓存在 `~/.cache/show-me-change/`。设备共用已保存的进度和讨论。未提交的草稿留在当前标签页。

## 给 Agent 使用

在应用仓库执行 `bash scripts/install.sh`，将命令链接到 `~/.local/bin`。保留应用目录。`show-me-change --help` 可查看单份审阅的命令。使用 `show-me-change-hub` 启动中心。

```bash
show-me-change --repo ~/dev/skills --review pr-144 status
show-me-change --repo ~/dev/skills --review pr-144 comments --open
```

在 Pi 里手动调用 `/skill:show-me-change` 生成或更新中文说明。PR 的审阅名用 `pr-编号`，例如 `pr-144`。列表和代码无需 Agent，生成中文说明需要活动的 Agent。

## 验证

```bash
uv run python -m unittest discover -s scripts
bash scripts/test-review.sh
uv run --with playwright==1.66.1 python scripts/verify-hub.py
uv run --with playwright==1.66.1 python scripts/verify-ui.py
```

[浏览器验证和离线组件来源](references/runtime.md)包含 Chromium 安装方式以及 Plannotator 和 jsdiff 的许可证信息。
