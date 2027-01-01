#!/usr/bin/env python3
import argparse
import json
import os
import re
import socket
import subprocess as sp
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from tempfile import TemporaryDirectory, mkdtemp
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright
from verify_inventory import write_inventory

APP = Path(__file__).resolve().parents[1]
REVIEW_PY = APP / "scripts/review.py"
HUB_PY = APP / "scripts/hub.py"

FORBIDDEN_CHROME = (
    "标为已阅",
    "全已阅",
    "进行中",
    "未解决",
    "已解决",
    "差异",
    "展开完整描述",
    "代码已更新",
    "全部净改动",
    "待确认批注",
    "本地审阅",
    "仅看本地",
)

VIEWPORTS = (
    (1440, 900, False),
    (844, 390, False),
    (390, 844, True),
    (360, 740, True),
)

PR101_FILES = [
    "src/f01_auth.py",
    "src/f02_billing.py",
    "src/f03_cache.py",
    "src/f04_config.py",
    "src/f05_db.py",
    "src/f06_events.py",
    "src/f07_metrics.py",
    "src/f08_queue.py",
    "src/f09_worker.py",
    "src/f10_guide.md",
]


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def make_mock_gh(root: Path, log_path: Path) -> Path:
    write_inventory(root, "demo/webapp", "demo/legacy")
    gh = root / "gh"
    gh.write_text(
        f"""#!/usr/bin/env python3
import json
import os
import sys
from pathlib import Path

ROOT = Path({str(root)!r})
LOG = Path({str(log_path)!r})
args = sys.argv[1:]

with LOG.open("a", encoding="utf-8") as fh:
    fh.write(json.dumps({{"argv": args, "cwd": os.getcwd()}}) + "\\n")


def repo_dir_from_args(argv):
    for i, token in enumerate(argv):
        if token in ("-R", "--repo") and i + 1 < len(argv):
            slug = argv[i + 1]
            return ROOT / slug.split("/")[-1]
    if argv[:2] == ["repo", "view"] and len(argv) >= 3 and not argv[2].startswith("-"):
        return ROOT / argv[2].split("/")[-1]
    return Path.cwd()


def load_prs(rdir):
    return json.loads((rdir / "prs.json").read_text(encoding="utf-8"))


def save_prs(rdir, rows):
    (rdir / "prs.json").write_text(json.dumps(rows), encoding="utf-8")


def load_meta(rdir):
    meta_path = rdir / "repo_meta.json"
    if meta_path.exists():
        return json.loads(meta_path.read_text(encoding="utf-8"))
    return {{"isArchived": False, "viewerPermission": "ADMIN"}}


if args[:2] == ["api", "graphql"]:
    if not any(v.startswith("name=") for v in args):
        print((Path(__file__).parent / "inventory.json").read_text())
        sys.exit(0)
    name = next(v[5:] for v in args if v.startswith("name="))
    rdir = ROOT / name
    meta = load_meta(rdir)
    rows = load_prs(rdir)
    print(
        json.dumps(
            {{
                "data": {{
                    "repository": {{
                        "isArchived": bool(meta.get("isArchived")),
                        "pullRequests": {{
                            "nodes": rows,
                            "pageInfo": {{"hasNextPage": False, "endCursor": None}},
                        }},
                    }}
                }}
            }}
        )
    )
elif args[:2] == ["repo", "view"]:
    rdir = repo_dir_from_args(args)
    print(json.dumps(load_meta(rdir)))
elif args[:2] == ["pr", "view"]:
    pr_num = int(args[2])
    rdir = repo_dir_from_args(args)
    rows = load_prs(rdir)
    match = next((p for p in rows if p.get("number") == pr_num), None)
    if match is None:
        sys.stderr.write(f"PR #{{pr_num}} not found\\n")
        sys.exit(1)
    print(json.dumps(match))
elif args[:2] in (["pr", "merge"], ["pr", "close"], ["pr", "reopen"]):
    pr_num = int(args[2])
    rdir = repo_dir_from_args(args)
    if load_meta(rdir).get("isArchived"):
        sys.stderr.write("GraphQL: Pull request is in an archived repository\\n  at graphql.mutation\\n")
        sys.exit(1)
    new_state = {{"merge": "MERGED", "close": "CLOSED", "reopen": "OPEN"}}[args[1]]
    rows = load_prs(rdir)
    for row in rows:
        if row.get("number") == pr_num:
            row["state"] = new_state
    save_prs(rdir, rows)
    print(new_state)
else:
    sys.stderr.write(f"unsupported gh command: {{args}}\\n")
    sys.exit(1)
""",
        encoding="utf-8",
    )
    gh.chmod(0o755)
    return gh


def file_payload(idx: int, path: str, revision: int = 1) -> str:
    if path.endswith(".md"):
        body = [f"# 模块指南 {idx:02d} (v{revision})", ""]
        for line_no in range(1, 56):
            body.append(f"- 步骤 {line_no:02d}: 说明第 {idx:02d} 个组件在版本 {revision} 的行为。")
        return "\n".join(body) + "\n"
    if idx == 2:
        body = [
            f'"""Module 02 billing revision {revision}."""',
            "",
            "def billing_top(amount: int) -> int:",
            f"    return amount + {200 + revision}",
            "",
            "def billing_fee(amount: int) -> int:",
            f"    return amount + {210 + revision}",
            "",
        ]
        for k in range(1, 23):
            body.append(f"BILLING_CONST_{k:02d} = {k}")
        body.extend(
            [
                "",
                "def billing_bottom(amount: int) -> int:",
                f"    return amount + {290 + revision}",
            ]
        )
        return "\n".join(body) + "\n"
    body = [f'"""Module {idx:02d} revision {revision}."""', ""]
    for line_no in range(1, 58):
        body.append(f"def handler_{idx:02d}_{line_no:02d}(value: int) -> int:")
        body.append(f"    return value + {idx * 100 + line_no + revision}")
    return "\n".join(body) + "\n"


def card_loc(page, path: str):
    return page.locator(f'#fileStream .file-card[data-file="{path}"]')


def assert_english_chrome(page, label: str):
    visible_controls = page.evaluate(
        """() => {
          const selectors = [
            'button', '#hubHead', '.hub-group-hdr', '.hub-sig', '.view-tabs', '.seg',
            '.pr-state-pill', '.stale-pill', '.stale-banner > summary', '.file-head-actions',
            '.diff-subbar', '.m-bar', '.inbox-bar', '[role="dialog"]', '#hubFilterBar', '.rail-sec-title'
          ]
          const texts = []
          for (const el of document.querySelectorAll(selectors.join(','))) {
            const st = getComputedStyle(el)
            if (st.display === 'none' || st.visibility === 'hidden' || el.hidden) continue
            const rect = el.getBoundingClientRect()
            if (rect.width === 0 && rect.height === 0) continue
            const txt = (el.innerText || '').trim()
            if (txt) texts.push(txt)
          }
          return { controls: texts.join(' | '), body: document.body.innerText }
        }"""
    )
    bad_ctrl = [w for w in FORBIDDEN_CHROME if w in visible_controls["controls"]]
    bad_body = [w for w in FORBIDDEN_CHROME if w in visible_controls["body"]]
    assert not bad_ctrl, f"[{label}] Legacy Chinese UI chrome in controls: {bad_ctrl}"
    assert not bad_body, f"[{label}] Legacy Chinese UI chrome in page text: {bad_body}"


def assert_no_overflow(page, label: str):
    dims = page.evaluate(
        "() => ({scrollWidth: document.documentElement.scrollWidth, innerWidth: window.innerWidth})"
    )
    assert dims["scrollWidth"] <= dims["innerWidth"], f"[{label}] Horizontal overflow: {dims}"
    return dims


def attach_monitors(page, bucket: dict):
    page.on("pageerror", lambda exc: bucket["pageerrors"].append(str(exc)))
    page.on(
        "console",
        lambda msg: bucket["console_errors"].append(msg.text) if msg.type == "error" else None,
    )
    page.on(
        "response",
        lambda r: bucket["http_errors"].append({"status": r.status, "url": r.url}) if r.status >= 400 else None,
    )


def wait_hub_ready(base_url: str, expected_repos: set[str], timeout: float = 10.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(f"{base_url}/api/pulls?scope=all", timeout=3) as resp:
                data = json.loads(resp.read())
            repos = {r["name"]: r for r in data.get("repositories", [])}
            if (
                not data.get("syncing")
                and expected_repos <= set(repos)
                and all(repos[name].get("prs") for name in expected_repos)
            ):
                return data
        except (urllib.error.URLError, OSError, json.JSONDecodeError):
            pass
        time.sleep(0.05)
    raise AssertionError("Hub did not finish initial sync in time")


def read_gh_log(log_path: Path) -> list[dict]:
    if not log_path.exists():
        return []
    return [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines() if line.strip()]


def build_fixtures(root: Path, env: dict):
    def run_cmd(cwd: Path, *args, stdin_text: str | None = None) -> str:
        return sp.check_output(args, cwd=cwd, env=env, text=True, input=stdin_text).strip()

    def git(repo: Path, *args) -> str:
        return run_cmd(repo, "git", *args)

    def review_cli(repo: Path, *args, stdin_text: str | None = None):
        return json.loads(run_cmd(repo, sys.executable, str(REVIEW_PY), *args, stdin_text=stdin_text))

    webapp = root / "webapp"
    webapp.mkdir()
    git(webapp, "init", "-q", "-b", "main")
    git(webapp, "config", "core.autocrlf", "false")
    git(webapp, "config", "user.name", "Reviewer")
    git(webapp, "config", "user.email", "reviewer@example.invalid")
    git(webapp, "remote", "add", "origin", "https://github.com/demo/webapp.git")
    (webapp / "src").mkdir()
    for idx, rel in enumerate(PR101_FILES, start=1):
        (webapp / rel).write_text(file_payload(idx, rel, revision=0), encoding="utf-8")
    (webapp / "app_actions.py").write_text("STATUS = 'init'\n", encoding="utf-8")
    (webapp / "toggle.py").write_text("ENABLED = False\n", encoding="utf-8")
    git(webapp, "add", ".")
    git(webapp, "commit", "-qm", "base")
    web_base = git(webapp, "rev-parse", "HEAD")

    git(webapp, "switch", "-qc", "feat/pr-101")
    for idx in range(1, 5):
        rel = PR101_FILES[idx - 1]
        (webapp / rel).write_text(file_payload(idx, rel, revision=1), encoding="utf-8")
    git(webapp, "add", ".")
    git(webapp, "commit", "-qm", "c1: auth, billing, cache, config")
    c1 = git(webapp, "rev-parse", "HEAD")

    for idx in range(5, 8):
        rel = PR101_FILES[idx - 1]
        (webapp / rel).write_text(file_payload(idx, rel, revision=1), encoding="utf-8")
    git(webapp, "add", ".")
    git(webapp, "commit", "-qm", "c2: db, events, metrics")
    c2 = git(webapp, "rev-parse", "HEAD")

    for idx in range(8, 11):
        rel = PR101_FILES[idx - 1]
        (webapp / rel).write_text(file_payload(idx, rel, revision=1), encoding="utf-8")
    git(webapp, "add", ".")
    git(webapp, "commit", "-qm", "c3: queue, worker, guide")
    c3 = git(webapp, "rev-parse", "HEAD")

    git(webapp, "switch", "-qc", "feat/pr-102", web_base)
    (webapp / "app_actions.py").write_text("STATUS = 'merged-via-single-shell'\n", encoding="utf-8")
    git(webapp, "add", ".")
    git(webapp, "commit", "-qm", "update app_actions for PR 102")
    head_102 = git(webapp, "rev-parse", "HEAD")

    git(webapp, "switch", "-qc", "feat/pr-103", web_base)
    (webapp / "toggle.py").write_text("ENABLED = True\n", encoding="utf-8")
    git(webapp, "add", ".")
    git(webapp, "commit", "-qm", "update toggle for PR 103")
    head_103 = git(webapp, "rev-parse", "HEAD")

    git(webapp, "switch", "-q", "feat/pr-101")

    webapp_prs = [
        {
            "number": 101,
            "state": "OPEN",
            "isDraft": False,
            "title": "重构核心管线与工作队列",
            "url": "https://github.com/demo/webapp/pull/101",
            "body": "## Overview\n\n重构 10 个核心模块，支持多轮审阅与懒加载定位。关联 webapp#102 发布动作流。",
            "headRefOid": c3,
            "baseRefOid": web_base,
            "baseRefName": "main",
            "headRefName": "feat/pr-101",
            "mergeable": "MERGEABLE",
            "mergeStateStatus": "CLEAN",
            "reviewDecision": "REVIEW_REQUIRED",
            "author": {"login": "agent-bot"},
            "updatedAt": "2026-03-01T12:00:00Z",
            "additions": 600,
            "deletions": 600,
            "changedFiles": 10,
        },
        {
            "number": 102,
            "state": "OPEN",
            "isDraft": False,
            "title": "发布动作流合并验证",
            "url": "https://github.com/demo/webapp/pull/102",
            "body": "验证 Squash & Merge 二次确认与左侧 Reviews 分组即时同步。",
            "headRefOid": head_102,
            "baseRefOid": web_base,
            "baseRefName": "main",
            "headRefName": "feat/pr-102",
            "mergeable": "MERGEABLE",
            "mergeStateStatus": "CLEAN",
            "reviewDecision": "REVIEW_REQUIRED",
            "author": {"login": "alice"},
            "updatedAt": "2026-03-01T11:00:00Z",
            "additions": 1,
            "deletions": 1,
            "changedFiles": 1,
        },
        {
            "number": 103,
            "state": "OPEN",
            "isDraft": False,
            "title": "特性开关关闭与重开",
            "url": "https://github.com/demo/webapp/pull/103",
            "body": "验证 Close PR 与 Reopen PR 即时同步到左侧 Reviews 边栏。",
            "headRefOid": head_103,
            "baseRefOid": web_base,
            "baseRefName": "main",
            "headRefName": "feat/pr-103",
            "mergeable": "MERGEABLE",
            "mergeStateStatus": "CLEAN",
            "reviewDecision": "REVIEW_REQUIRED",
            "author": {"login": "bob"},
            "updatedAt": "2026-03-01T10:00:00Z",
            "additions": 1,
            "deletions": 1,
            "changedFiles": 1,
        },
    ]
    (webapp / "prs.json").write_text(json.dumps(webapp_prs), encoding="utf-8")
    (webapp / "repo_meta.json").write_text(
        json.dumps({"isArchived": False, "viewerPermission": "ADMIN"}), encoding="utf-8"
    )

    review_cli(
        webapp,
        "--review",
        "local-only",
        "init",
        "--base",
        "main",
        "--head",
        "feat/pr-101",
        "--title",
        "未绑定PR的本地草稿",
    )
    local_db = webapp / ".git/show-me-change/local-only.sqlite3"
    assert local_db.is_file(), f"Missing {local_db}"
    sys.path.insert(0, str(APP / "scripts"))
    import review as review_mod

    local_rev = review_mod.Review(str(webapp), "local-only")
    with local_rev.state(write=True, local=True) as st:
        review_mod.add_comment(
            local_rev.repo, st, {"item": "", "commit": c3, "body": "本地草稿的未处理批注"}
        )

    legacy = root / "legacy"
    legacy.mkdir()
    git(legacy, "init", "-q", "-b", "main")
    git(legacy, "config", "core.autocrlf", "false")
    git(legacy, "config", "user.name", "Maintainer")
    git(legacy, "config", "user.email", "maint@example.invalid")
    git(legacy, "remote", "add", "origin", "https://github.com/demo/legacy.git")
    (legacy / "legacy.py").write_text("OLD = 1\n", encoding="utf-8")
    git(legacy, "add", ".")
    git(legacy, "commit", "-qm", "legacy base")
    leg_base = git(legacy, "rev-parse", "HEAD")
    git(legacy, "switch", "-qc", "feat/frozen")
    (legacy / "legacy.py").write_text("OLD = 2\n", encoding="utf-8")
    git(legacy, "add", ".")
    git(legacy, "commit", "-qm", "frozen update")
    leg_head = git(legacy, "rev-parse", "HEAD")
    legacy_prs = [
        {
            "number": 201,
            "state": "OPEN",
            "isDraft": False,
            "title": "归档仓库历史补丁",
            "url": "https://github.com/demo/legacy/pull/201",
            "body": "该仓库已归档，仅支持只读查看。",
            "headRefOid": leg_head,
            "baseRefOid": leg_base,
            "baseRefName": "main",
            "headRefName": "feat/frozen",
            "mergeable": "MERGEABLE",
            "mergeStateStatus": "CLEAN",
            "reviewDecision": None,
            "author": {"login": "archivist"},
            "updatedAt": "2026-02-15T08:00:00Z",
            "additions": 1,
            "deletions": 1,
            "changedFiles": 1,
        }
    ]
    (legacy / "prs.json").write_text(json.dumps(legacy_prs), encoding="utf-8")
    (legacy / "repo_meta.json").write_text(
        json.dumps({"isArchived": True, "viewerPermission": "ADMIN"}), encoding="utf-8"
    )

    return {
        "webapp": webapp,
        "legacy": legacy,
        "c1": c1,
        "c2": c2,
        "c3": c3,
        "web_base": web_base,
    }


def run_scenario_1_multi_round_loop(browser, url, info, env, out: Path, errors: dict) -> dict:
    t0 = time.perf_counter()
    webapp = info["webapp"]
    c1, c2, c3 = info["c1"], info["c2"], info["c3"]

    def run_cmd(*args, stdin_text: str | None = None) -> str:
        return sp.check_output(args, cwd=webapp, env=env, text=True, input=stdin_text).strip()

    def review_cli(*args, stdin_text: str | None = None):
        return json.loads(run_cmd(sys.executable, str(REVIEW_PY), *args, stdin_text=stdin_text))

    init_state = review_cli("--pr", "101", "init")
    assert init_state["head"] == c3 and len(init_state["commits"]) == 3, init_state["head"]
    initial_topics = {
        "head": c3,
        "items": [
            {
                "id": "t-auth",
                "group": "认证与计费管线",
                "section": "入口校验",
                "text": "重构认证与计费处理逻辑，统一参数校验与返回值结构。",
                "commits": [c1],
                "files": ["src/f01_auth.py", "src/f02_billing.py"],
            },
            {
                "id": "t-core",
                "group": "缓存与存储层",
                "section": "基础服务",
                "text": "调整缓存、配置、数据库、事件与指标采集模块。",
                "commits": [c1, c2],
                "files": [
                    "src/f03_cache.py",
                    "src/f04_config.py",
                    "src/f05_db.py",
                    "src/f06_events.py",
                    "src/f07_metrics.py",
                ],
            },
            {
                "id": "t-tail",
                "group": "异步队列与文档",
                "section": "后台执行",
                "text": "补充任务队列、工作线程与模块指南文档。",
                "commits": [c3],
                "files": ["src/f08_queue.py", "src/f09_worker.py", "src/f10_guide.md"],
            },
            {
                "id": "t-obsolete",
                "group": "待清理临时方案",
                "section": "过渡说明",
                "text": "第一轮过渡条目，将在第二轮通过 remove 字段移除。",
                "commits": [c1],
                "files": ["src/f01_auth.py"],
            },
        ],
    }
    upd1 = review_cli("--pr", "101", "update", "-", stdin_text=json.dumps(initial_topics, ensure_ascii=False))
    assert upd1 == {"head": c3, "updated": 4, "removed": 0}, upd1

    page = browser.new_page(viewport={"width": 1440, "height": 900})
    page.set_default_timeout(8000)
    attach_monitors(page, errors)
    page.goto(f"{url}/r/demo/webapp/pr/101/")

    # Single-shell defaults to Overview with dual-column rail and zero Approve button
    expect(page.locator('#viewSwitch button[data-view="outline"]')).to_have_text("Overview")
    expect(page.locator('#viewSwitch button[data-view="outline"]')).to_have_attribute("aria-pressed", "true")
    expect(page.locator('#viewSwitch button[data-view="files"]')).to_have_text("Diff")
    expect(page.locator("#inboxBtn .lbl")).to_have_text("Comments")
    expect(page.locator("#prActions button", has_text="Approve")).to_have_count(0)
    expect(page.locator(".overview-layout")).to_be_visible()
    expect(page.locator(".ov-rail")).to_be_visible()
    expect(page.locator(".topic-card")).to_have_count(4)

    # Right-rail Files changed grouping with ZERO '(root)' (topic-grouped when outline exists)
    rail_text = page.locator(".ov-rail").inner_text()
    assert "(root)" not in rail_text, f"Unexpected (root) in right rail: {rail_text}"
    expect(page.locator(".rail-group .rg-name", has_text="认证与计费管线")).to_have_count(1)

    # Overview PR inline reference pill (webapp#102) -> hover card -> zero-reload jump & back
    page.evaluate("() => { window.__e2ePrRefToken = 'same-doc' }")
    pr_ref_pill = page.locator('#prDescBody .pr-ref-pill[data-pr-num="102"]')
    expect(pr_ref_pill).to_be_visible()
    expect(pr_ref_pill).to_contain_text("发布动作流合并验证")
    pr_ref_pill.hover()
    expect(page.locator("#prHoverCard")).to_be_visible()
    expect(page.locator("#prHoverCard")).to_contain_text("webapp#102")
    expect(page.locator("#prHoverCard")).to_contain_text("Open")
    pr_ref_pill.click()
    expect(page.locator("#prTitle")).to_have_text("发布动作流合并验证")
    assert "/r/demo/webapp/pr/102/" in page.url, page.url
    assert page.evaluate("() => window.__e2ePrRefToken") == "same-doc"
    assert "(root)" not in page.locator(".ov-rail").inner_text(), "Root file PR #102 leaked (root)"
    expect(page.locator(".rail-group .rg-name", has_text="Implementation")).to_have_count(1)
    page.go_back()
    expect(page.locator("#prTitle")).to_have_text("重构核心管线与工作队列")
    assert "/r/demo/webapp/pr/101/" in page.url, page.url
    assert page.evaluate("() => window.__e2ePrRefToken") == "same-doc"

    # Overview bottom 'Leave a comment...' composer -> general thread -> hover ⋯ Edit... -> direct Delete
    expect(page.locator("#ovCommentForm")).to_be_visible()
    expect(page.locator("#ovCommentSubmit")).to_be_disabled()
    page.locator("#ovCommentInput").fill("整体架构划分清晰，待补充细节验证。")
    expect(page.locator("#ovCommentSubmit")).to_be_enabled()
    page.locator("#ovCommentSubmit").click()
    gen_thread = page.locator("#ovGeneralThreads .inline-thread").first
    expect(gen_thread).to_contain_text("整体架构划分清晰，待补充细节验证。")
    expect(gen_thread.locator(".c-reply-input")).to_be_visible()
    gen_thread.hover()
    gen_thread.locator("[data-thread-menu]").click()
    expect(page.locator("#floatingMenu")).to_be_visible()
    page.locator("#floatingMenu [data-edit-comment]").click()
    expect(gen_thread.locator(".c-edit-input")).to_be_visible()
    gen_thread.locator(".c-edit-input").fill("整体架构划分清晰（已编辑复核）。")
    gen_thread.locator('.c-edit-form [type="submit"]').click()
    expect(gen_thread).to_contain_text("整体架构划分清晰（已编辑复核）。")
    expect(gen_thread).to_contain_text("(edited)")
    gen_thread.hover()
    gen_thread.locator("[data-thread-menu]").click()
    page.locator("#floatingMenu [data-delete]").click()
    expect(page.locator("#ovGeneralThreads .inline-thread")).to_have_count(0)

    # Switch to Diff view -> 10 files, Files 10 toggle, Filter files..., Commits 3 two-line popover
    page.locator('#viewSwitch button[data-view="files"]').click()
    expect(page.locator("#fileStream .file-card")).to_have_count(10)
    expect(page.locator("#filesTreeToggle")).to_contain_text("Files")
    expect(page.locator("#filesTreeToggle")).to_contain_text("10")
    expect(page.locator("#scopeToggle")).to_contain_text("Commits")
    expect(page.locator("#scopeToggle")).to_contain_text("3")

    # Filter files... filters sidebar tree & Escape restores all 10
    filter_inp = page.locator("#fileFilterInput")
    filter_inp.fill("f09")
    expect(page.locator("#sidebarTree .tree-file")).to_have_count(1)
    expect(page.locator("#sidebarTree .tree-file").first).to_contain_text("f09_worker.py")
    filter_inp.press("Escape")
    expect(page.locator("#sidebarTree .tree-file")).to_have_count(10)

    # Commits N 2-line popover + hover detail card
    page.locator("#scopeToggle").click()
    expect(page.locator("#scopePop")).to_be_visible()
    expect(page.locator("#scopePop .scope-all")).to_contain_text("All commits")
    expect(page.locator("#scopePop .scope-commit")).to_have_count(3)
    expect(page.locator("#scopePop .scope-commit .scope-subj")).to_have_count(3)
    expect(page.locator("#scopePop .scope-commit .scope-meta")).to_have_count(3)
    page.locator(f'#scopePop .scope-commit[data-pick-commit="{c3}"]').hover()
    expect(page.locator("#commitHoverCard")).to_be_visible()
    expect(page.locator("#commitHoverCard")).to_contain_text(c3[:7])
    page.keyboard.press("Escape")
    expect(page.locator("#scopePop")).to_be_hidden()

    f1 = card_loc(page, "src/f01_auth.py")
    f2 = card_loc(page, "src/f02_billing.py")
    f3 = card_loc(page, "src/f03_cache.py")
    expect(f1.locator(".diff-body .dline").first).to_be_visible()
    expect(f2.locator(".diff-body .dline").first).to_be_visible()
    assert_english_chrome(page, "s1-desktop-files")
    assert_no_overflow(page, "s1-desktop-files")
    page.screenshot(path=out / "desktop-multi-file-stream.png")

    # Non-Markdown cards NEVER render .float-mode-pill (Full via ⋯ menu + Back to diff)
    expect(f1.locator(".float-mode-pill")).to_have_count(0)
    f1.locator("[data-file-menu]").click()
    page.locator('#floatingMenu [data-fmenu-mode="full"]').click()
    expect(f1.locator(".file-body")).to_contain_text("Module 01 revision 1")
    f1.hover()
    expect(f1.locator(".float-back-diff")).to_be_visible()
    f1.locator(".float-back-diff").click()
    expect(f1.locator(".diff-body .dline").first).to_be_visible()

    # Hover-only compact icon [</>|doc] pill on Markdown file f10_guide.md with visual diff highlighting
    page.locator('#sidebar .tree-file[data-open-file="src/f10_guide.md"]').click()
    f10 = card_loc(page, "src/f10_guide.md")
    expect(f10.locator(".diff-body .dline").first).to_be_visible()
    page.mouse.move(10, 10)
    page.wait_for_timeout(200)
    f10_float_off = f10.locator(".card-float-tools").evaluate(
        "el => ({ opacity: getComputedStyle(el).opacity, pe: getComputedStyle(el).pointerEvents })"
    )
    assert f10_float_off == {"opacity": "0", "pe": "none"}, f10_float_off
    f10.hover()
    expect(
        f10.locator('.float-mode-pill[data-card-mode="src/f10_guide.md"] button[data-set-mode="diff"]')
    ).to_have_attribute("data-tip", "Show source diff")
    expect(
        f10.locator('.float-mode-pill[data-card-mode="src/f10_guide.md"] button[data-set-mode="preview"]')
    ).to_have_attribute("data-tip", "Show Markdown preview")
    f10.locator('.float-mode-pill[data-card-mode="src/f10_guide.md"] button[data-set-mode="preview"]').click()
    expect(f10.locator(".md-body.is-md-preview")).to_be_visible()
    expect(f10.locator(".md-body .md-diff-add").first).to_be_visible()
    expect(f10.locator(".md-body .md-diff-del").first).to_be_visible()
    f10.hover()
    f10.locator('.float-mode-pill[data-card-mode="src/f10_guide.md"] button[data-set-mode="diff"]').click()
    expect(f10.locator(".diff-body .dline").first).to_be_visible()
    page.locator('#sidebar .tree-file[data-open-file="src/f01_auth.py"]').click()

    # Left gutter hover 💬 opens Draft -> Comment card; clicking diff code never opens composer
    f1.locator(".diff-body .dline.add .code").first.click()
    expect(page.locator(".composer")).to_have_count(0)
    f1_first_add = f1.locator(".diff-body .dline.add").first
    f1_first_add.hover()
    expect(f1_first_add.locator(".line-comment-btn")).to_be_visible()
    f1_first_add.locator(".lno").click()
    expect(f1.locator(".composer")).to_be_visible()
    expect(f1.locator(".composer .composer-mode-pill")).to_contain_text("Comment")
    expect(f1.locator('.composer [type="submit"]')).to_be_disabled()
    f1.locator(".composer textarea").fill("文件一的认证边界需要补齐校验。")
    expect(f1.locator('.composer [type="submit"]')).to_be_enabled()
    f1.locator('.composer [type="submit"]').click()
    expect(f1.locator(".diff-body .inline-thread")).to_contain_text("文件一的认证边界需要补齐校验。")

    f1_read = f1.locator('[data-card-read="src/f01_auth.py"]')
    expect(f1_read).to_contain_text("Reviewed")
    with page.expect_response("**/api/reviewed") as f1_rev_resp:
        f1_read.click()
    assert f1_rev_resp.value.ok
    expect(f1_read).to_have_attribute("aria-pressed", "true")
    expect(f1).to_have_class(re.compile(r"\bis-collapsed\b"))

    # Expand '↕ N unchanged lines' context separator on multi-hunk f02_billing.py via /api/file
    hunk_pill = f2.locator(".hunk-expand-pill", has_text="unchanged lines").first
    expect(hunk_pill).to_be_visible()
    hunk_pill.click()
    expect(f2.locator(".diff-body .dline.ctx-expanded")).to_contain_text(["BILLING_CONST_10 = 10"])

    # Inline comment on f02 -> hover ⋯ Edit... -> direct Delete on second unresolved comment
    f2.locator(".diff-body .dline.add .lno").first.click()
    f2.locator(".composer textarea").fill("文件二的计费精度初稿。")
    f2.locator('.composer [type="submit"]').click()
    f2_thread = f2.locator(".diff-body .inline-thread").first
    expect(f2_thread).to_contain_text("文件二的计费精度初稿。")
    f2_thread.hover()
    f2_thread.locator("[data-thread-menu]").click()
    page.locator("#floatingMenu [data-edit-comment]").click()
    f2_thread.locator(".c-edit-input").fill("文件二的计费精度请保留两位小数。")
    f2_thread.locator('.c-edit-form [type="submit"]').click()
    expect(f2_thread).to_contain_text("文件二的计费精度请保留两位小数。")
    expect(f2_thread).to_contain_text("(edited)")

    f2.locator(".diff-body .dline.add .lno").nth(1).click()
    f2.locator(".composer textarea").fill("待直接删除的未解决批注。")
    f2.locator('.composer [type="submit"]').click()
    expect(f2.locator(".diff-body .inline-thread")).to_have_count(2)
    f2_temp = f2.locator(".diff-body .inline-thread", has_text="待直接删除的未解决批注。")
    f2_temp.hover()
    f2_temp.locator("[data-thread-menu]").click()
    page.locator("#floatingMenu [data-delete]").click()
    expect(f2.locator(".diff-body .inline-thread")).to_have_count(1)

    f3_read = f3.locator('[data-card-read="src/f03_cache.py"]')
    expect(f3_read).to_contain_text("Reviewed")
    with page.expect_response("**/api/reviewed") as rev_resp:
        f3_read.click()
    assert rev_resp.value.ok
    expect(f3_read).to_have_attribute("aria-pressed", "true")
    expect(f3).to_have_class(re.compile(r"\bis-collapsed\b"))
    expect(f3.locator(".file-body")).to_be_hidden()
    page.screenshot(path=out / "desktop-collapsed.png")

    page.locator('#viewSwitch button[data-view="outline"]').click()
    expect(page.locator(".topic-card")).to_have_count(4)
    page.locator('[data-comment-item="t-auth"]').click()
    page.locator(".composer textarea").fill("概览条目说明请补充错误码约定。")
    page.locator('.composer [type="submit"]').click()
    expect(page.locator(".inline-thread")).to_contain_text("概览条目说明请补充错误码约定。")

    needs_reply = review_cli("--pr", "101", "comments", "--needs-reply")
    assert len(needs_reply) == 3, f"Expected exactly 3 comments needing reply, got {needs_reply}"
    c_f1 = next(c for c in needs_reply if c.get("file") == "src/f01_auth.py")
    c_f2 = next(c for c in needs_reply if c.get("file") == "src/f02_billing.py")
    c_item = next(c for c in needs_reply if c.get("item") == "t-auth" and not c.get("file"))

    # Round 2: new commit c4 modifies ONLY f01 -> f01 must surface orange "Modified after review" pill & auto-expand!
    (webapp / "src/f01_auth.py").write_text(file_payload(1, "src/f01_auth.py", revision=2), encoding="utf-8")
    run_cmd("git", "add", "src/f01_auth.py")
    run_cmd("git", "commit", "-qm", "c4: refine auth validation in f01 only")
    c4 = run_cmd("git", "rev-parse", "HEAD")

    prs = json.loads((webapp / "prs.json").read_text(encoding="utf-8"))
    for pr in prs:
        if pr["number"] == 101:
            pr["headRefOid"] = c4
            pr["updatedAt"] = "2026-03-01T12:15:00Z"
    (webapp / "prs.json").write_text(json.dumps(prs), encoding="utf-8")

    batch_payload = {
        "replies": [
            {"id": c_f1["id"], "body": "已在新提交中补齐认证边界校验。"},
            {"id": c_f2["id"], "body": "已核对计费精度逻辑，保持两位小数。"},
            {"id": c_item["id"], "body": "已在概览说明中补充错误码约定。"},
        ]
    }
    batch_res = review_cli("--pr", "101", "batch", "-", stdin_text=json.dumps(batch_payload, ensure_ascii=False))
    assert len(batch_res["replied"]) == 3 and batch_res["updated"] == 3, batch_res

    upd2_payload = {
        "head": c4,
        "remove": ["t-obsolete"],
        "items": [
            {
                "id": "t-auth",
                "group": "认证与计费管线",
                "section": "入口校验",
                "text": "重构认证与计费处理逻辑，统一参数校验、错误码约定与返回值结构。",
                "commits": [c1, c4],
                "files": ["src/f01_auth.py", "src/f02_billing.py"],
            }
        ],
    }
    upd2 = review_cli("--pr", "101", "update", "-", stdin_text=json.dumps(upd2_payload, ensure_ascii=False))
    assert upd2 == {"head": c4, "updated": 1, "removed": 1}, upd2

    page.locator('#viewSwitch button[data-view="files"]').click()
    page.locator("#refreshBtn").click()

    # Untouched f02 retains inline comment + Agent replied; untouched f03 stays Reviewed & collapsed
    expect(f2.locator(".diff-body .inline-thread")).to_contain_text("文件二的计费精度请保留两位小数。")
    expect(f2.locator(".diff-body .inline-thread")).to_contain_text("Agent replied")
    expect(f2.locator(".diff-body .inline-thread")).to_contain_text("已核对计费精度逻辑，保持两位小数。")
    expect(f3).to_have_class(re.compile(r"\bis-collapsed\b"))
    expect(f3.locator(".stale-pill")).to_have_count(0)

    # Modified f01 auto-expands, shows orange "Modified after review" pill & sidebar dot, and moves old comment into .stale-banner
    expect(f1).not_to_have_class(re.compile(r"\bis-collapsed\b"))
    expect(f1.locator(".stale-pill")).to_be_visible()
    expect(f1.locator(".stale-pill")).to_have_text("Modified after review")
    expect(page.locator('#sidebar .tree-file[data-open-file="src/f01_auth.py"] .stale-dot')).to_be_visible()
    expect(f1.locator(".diff-body .inline-thread")).to_have_count(0)
    expect(f1.locator(".stale-banner")).to_contain_text("Outdated comments (1)")
    expect(f1.locator(".stale-banner")).to_contain_text("Agent replied")
    f1.locator(".stale-banner summary").click()
    expect(f1.locator(".stale-banner")).to_contain_text("文件一的认证边界需要补齐校验。")

    # Re-checking Reviewed on f01 removes "Modified after review" pill and auto-collapses f01
    with page.expect_response("**/api/reviewed") as f1_recheck:
        f1.locator('[data-card-read="src/f01_auth.py"]').click()
    assert f1_recheck.value.ok
    expect(f1.locator(".stale-pill")).to_have_count(0)
    expect(f1.locator('[data-card-read="src/f01_auth.py"]')).to_have_attribute("aria-pressed", "true")
    expect(f1).to_have_class(re.compile(r"\bis-collapsed\b"))

    page.locator('#viewSwitch button[data-view="outline"]').click()
    expect(page.locator(".topic-card")).to_have_count(3)
    expect(page.locator("#root")).not_to_contain_text("待清理临时方案")
    expect(page.locator("#root")).to_contain_text("错误码约定与返回值结构")
    page.locator('#viewSwitch button[data-view="files"]').click()

    page.locator('#sidebar .tree-file[data-open-file="src/f09_worker.py"]').click()
    f9 = card_loc(page, "src/f09_worker.py")
    expect(f9.locator('.diff-body .dline[data-num="30"]')).to_be_visible()
    f9.locator('.diff-body .dline[data-num="30"] .lno').click()
    f9.locator(".composer textarea").fill("第 9 个文件工作线程第 30 行定位验证。")
    f9.locator('.composer [type="submit"]').click()
    expect(f9.locator(".diff-body .inline-thread")).to_contain_text("第 9 个文件工作线程第 30 行定位验证。")
    page.close()

    cold_ctx = browser.new_context(viewport={"width": 1440, "height": 900})
    cold_page = cold_ctx.new_page()
    cold_page.set_default_timeout(8000)
    attach_monitors(cold_page, errors)
    cold_page.goto(f"{url}/r/demo/webapp/pr/101/?panel=comments")
    expect(cold_page.locator(".inbox-card")).to_have_count(4)
    f9_inbox = cold_page.locator(".inbox-card", has_text="第 9 个文件工作线程第 30 行定位验证。")
    expect(f9_inbox).to_have_count(1)
    f9_inbox.locator(".inbox-loc").click()

    expect(card_loc(cold_page, "src/f09_worker.py").locator(".diff-body .inline-thread")).to_be_visible()
    expect(card_loc(cold_page, "src/f08_queue.py").locator(".diff-body .dline").first).to_be_visible()
    cold_page.wait_for_timeout(1050)

    jump_check = cold_page.evaluate(
        """() => {
          const card = document.querySelector('#fileStream .file-card[data-file="src/f09_worker.py"]')
          const row = card?.querySelector('.dline[data-num="30"]')
          const rect = row ? row.getBoundingClientRect() : null
          const active = document.querySelector('#sidebar .tree-file[aria-current="true"]')
          return {
            top: rect ? rect.top : -9999,
            bottom: rect ? rect.bottom : -9999,
            innerHeight: window.innerHeight,
            activeFile: active ? active.dataset.openFile : '',
          }
        }"""
    )
    assert 48 <= jump_check["top"] and jump_check["bottom"] <= jump_check["innerHeight"], (
        f"File #9 target line shifted out of viewport: {jump_check}"
    )
    assert jump_check["activeFile"] == "src/f09_worker.py", (
        f"Sidebar highlight incorrect after file #9 jump: {jump_check}"
    )

    # Cold sidebar jump to 9th file (f09) in 10-file PR -> precise landing & highlight stays locked
    cold_jump_ctx = browser.new_context(viewport={"width": 1440, "height": 900})
    cj_page = cold_jump_ctx.new_page()
    cj_page.set_default_timeout(8000)
    attach_monitors(cj_page, errors)
    cj_page.goto(f"{url}/r/demo/webapp/pr/101/?view=files")
    expect(card_loc(cj_page, "src/f02_billing.py").locator(".diff-body .dline").first).to_be_visible()
    cj_page.locator('#sidebar .tree-file[data-open-file="src/f09_worker.py"]').click()
    expect(card_loc(cj_page, "src/f09_worker.py").locator(".diff-body .dline").first).to_be_visible()
    expect(card_loc(cj_page, "src/f08_queue.py").locator(".diff-body .dline").first).to_be_visible()
    cj_page.wait_for_timeout(1250)
    sidebar_jump = cj_page.evaluate(
        """() => {
          const card = document.querySelector('#fileStream .file-card[data-file="src/f09_worker.py"]')
          const active = document.querySelector('#sidebar .tree-file[aria-current="true"]')
          return {
            cardTop: card ? card.getBoundingClientRect().top : -9999,
            activeFile: active ? active.dataset.openFile : '',
          }
        }"""
    )
    assert 0 <= sidebar_jump["cardTop"] <= 180, f"Sidebar jump to f09 drifted: {sidebar_jump}"
    assert sidebar_jump["activeFile"] == "src/f09_worker.py", f"Sidebar highlight bounced: {sidebar_jump}"

    # Overview file chip jump to 9th file (f09) -> precise landing & highlight stays locked
    cj_page.locator('#viewSwitch button[data-view="outline"]').click()
    expect(cj_page.locator('.file-chip[data-jump-file="src/f09_worker.py"]')).to_be_visible()
    cj_page.locator('.file-chip[data-jump-file="src/f09_worker.py"]').click()
    expect(card_loc(cj_page, "src/f09_worker.py").locator(".diff-body .dline").first).to_be_visible()
    cj_page.wait_for_timeout(1250)
    chip_jump = cj_page.evaluate(
        """() => {
          const card = document.querySelector('#fileStream .file-card[data-file="src/f09_worker.py"]')
          const active = document.querySelector('#sidebar .tree-file[aria-current="true"]')
          return {
            cardTop: card ? card.getBoundingClientRect().top : -9999,
            activeFile: active ? active.dataset.openFile : '',
          }
        }"""
    )
    assert 0 <= chip_jump["cardTop"] <= 180, f"Overview chip jump to f09 drifted: {chip_jump}"
    assert chip_jump["activeFile"] == "src/f09_worker.py", f"Overview chip jump highlight bounced: {chip_jump}"

    # Scroll to bottom -> scroll-spy selects last file (src/f10_guide.md)
    cj_page.evaluate("() => window.scrollTo(0, document.documentElement.scrollHeight)")
    cj_page.wait_for_timeout(150)
    expect(cj_page.locator('#sidebar .tree-file[aria-current="true"]')).to_have_attribute(
        "data-open-file", "src/f10_guide.md"
    )
    cj_page.close()
    cold_jump_ctx.close()

    cold_page.locator("#inboxBtn").click()
    assert cold_page.evaluate("() => window.scrollY") == 0, "Expected scrollY === 0 when switching to Comments"
    for remaining in (4, 3, 2, 1):
        expect(cold_page.locator(".inbox-card")).to_have_count(remaining)
        first_card = cold_page.locator(".inbox-card").first
        first_card.hover()
        first_card.locator("[data-resolve]").click()
    expect(cold_page.locator(".inbox-card")).to_have_count(0)

    cold_page.locator("#inboxBtn").click()
    expect(cold_page.locator("#fileStream .file-card")).to_have_count(10)
    for rel in PR101_FILES:
        btn = card_loc(cold_page, rel).locator(f'[data-card-read="{rel}"]')
        if btn.get_attribute("aria-pressed") != "true":
            with cold_page.expect_response("**/api/reviewed") as r_mark:
                btn.click()
            assert r_mark.value.ok
            expect(btn).to_have_attribute("aria-pressed", "true")

    cold_page.close()
    cold_ctx.close()

    summary = review_cli("--pr", "101", "status", "--summary")
    assert summary["ready"] is True, summary
    assert summary["files"]["total"] == 10 and len(summary["files"]["read"]) == 10, summary
    assert summary["files"]["unread"] == [] and summary["files"]["stale"] == [], summary
    assert summary["comments"]["open"] == 0, summary

    return {
        "passed": True,
        "duration_ms": round((time.perf_counter() - t0) * 1000, 1),
        "needs_reply_round1": len(needs_reply),
        "batch_replied": len(batch_res["replied"]),
        "topic_removed": upd2["removed"],
        "stale_pill_verified": True,
        "gutter_draft_comment_verified": True,
        "edit_and_direct_delete_verified": True,
        "overview_general_comment_verified": True,
        "md_preview_diff_verified": True,
        "unchanged_lines_expanded": True,
        "rail_no_root_verified": True,
        "pr_ref_pill_verified": True,
        "f9_jump_check": jump_check,
        "final_ready": summary["ready"],
        "final_files_read": len(summary["files"]["read"]),
    }


def verify_external_merge(browser, url, webapp: Path, out: Path, errors: dict):
    pr_url = f"{url}/r/demo/webapp/pr/103/"
    detail_first = browser.new_page(viewport={"width": 1440, "height": 900})
    list_first = browser.new_page(viewport={"width": 1440, "height": 900})
    api = detail_first.request
    wait_hub_ready(url, {"demo/webapp", "demo/legacy"})
    old_open = api.get(f"{url}/api/pulls?scope=open&slim=1").json()
    old_history = api.get(f"{url}/api/pulls?scope=history&slim=1").json()
    old_state = api.get(pr_url + "api/state").json()
    github_url = "https://github.com/Demo/WebApp/pull/103"
    old_state["pr_meta"].update(url=github_url, isDraft=True, mergeable="CONFLICTING")
    delayed = []
    list_first.route("**/api/state*", lambda route: route.fulfill(json=old_state))
    list_first.route("**/api/pulls?scope=history*", delayed.append, times=1)
    for page in (detail_first, list_first):
        page.set_default_timeout(5000)
        attach_monitors(page, errors)
        page.goto(pr_url)
        expect(page.locator("#ovStatusValue")).to_have_text("Draft" if page == list_first else "Open")
        expect(page.locator('[data-hub-group="open"] .hub-group-cnt')).to_have_text("2")
        page.evaluate("window.__initialUrl = location.href")
    expect(detail_first.locator('[data-hub-group="merged"] .hub-group-cnt')).to_have_text("1")

    expect(list_first.locator(".ov-warn-pill")).to_have_text(["Draft", "Merge conflicts"])

    def assert_merged(page):
        expect(page.locator("#ovStatusValue")).to_have_text("Merged")
        expect(page.locator(".ov-warn-pill")).to_have_count(0)
        expect(page.locator("#prMergeTrigger")).to_have_count(0)
        expect(page.locator('[data-hub-group="open"] .hub-group-cnt')).to_have_text("1")
        expect(page.locator('[data-hub-group="merged"] .hub-group-cnt')).to_have_text("2")
        expect(page.locator('[data-hub-pr="103"]')).to_have_count(1)
        row = page.locator('[data-hub-group="merged"] [data-hub-pr="103"].is-active')
        expect(row).to_be_visible()
        icon = page.locator("#ovStatusValue svg").evaluate("el => el.outerHTML")
        assert row.locator(".hub-pr-ico svg").evaluate("el => el.outerHTML") == icon
        assert page.locator("#chromeStatusIcon svg").evaluate("el => el.outerHTML") == icon
        assert page.evaluate("window.__initialUrl") == page.url

    prs = webapp / "prs.json"
    rows = json.loads(prs.read_text())
    merged_title = "Feature toggle merged"
    next(pr for pr in rows if pr["number"] == 103).update(state="MERGED", title=merged_title)
    prs.write_text(json.dumps(rows))
    assert api.get(pr_url + "api/state?refresh=1").json()["pr_meta"]["state"] == "MERGED"
    detail_first.evaluate("window.dispatchEvent(new Event('focus'))")
    expect(detail_first.locator("#ovStatusValue")).to_have_text("Merged")
    assert_merged(detail_first)
    detail_first.screenshot(path=out / "external-merge-detail-first.png")

    assert api.post(f"{url}/api/sync", data={}).ok
    wait_hub_ready(url, {"demo/webapp", "demo/legacy"})
    delayed.pop().continue_()
    assert_merged(list_first)
    expect(list_first.locator("#prGhBtn")).to_have_attribute("href", github_url)
    list_first.locator('[data-hub-pr="101"] .hub-repo-pill').click()
    active = list_first.locator('[data-hub-pr="103"].is-active')
    expect(active).to_have_attribute("href", "/r/demo/webapp/pr/103/")
    assert api.get(url + active.get_attribute("href")).ok
    list_first.locator("#hubClearRepo").click()
    list_first.screenshot(path=out / "external-merge-list-first.png")

    history = next(repo["prs"] for repo in old_history["repositories"] if repo["name"] == "demo/webapp")
    next(pr for pr in history if pr["number"] == 102)["title"] = "Earlier history snapshot"
    for page in (detail_first, list_first):
        page.route("**/api/pulls?scope=open*", lambda route: route.fulfill(json=old_open))
        page.route("**/api/pulls?scope=history*", lambda route: route.fulfill(json=old_history))
        page.locator("#hubSyncBtn").click()
        expect(page.locator('[data-hub-pr="102"] .hub-pr-title')).to_have_text("Earlier history snapshot")
        assert_merged(page)
        expect(page.locator('[data-hub-pr="103"] .hub-pr-title')).to_have_text(merged_title)

    archived = api.get(f"{url}/api/pulls?scope=history&slim=1").json()
    for repo in archived["repositories"]:
        for pr in repo["prs"]:
            pr["repoArchived"] = True
    list_first.route("**/api/pulls?scope=history*", lambda r: r.fulfill(json=archived), times=1)
    list_first.locator("#hubSyncBtn").click()
    expect(list_first.locator("#ovStatusValue")).to_have_text("Archived")
    expect(list_first.locator("#heroArchivedPill")).to_be_visible()
    list_first.locator('[data-hub-toggle-group="closed"]').click()
    expect(list_first.locator('[data-hub-group="closed"] [data-hub-pr="103"].is-active')).to_be_visible()
    expect(list_first.locator('[data-hub-group="merged"] .hub-group-cnt')).to_have_text("0")
    list_first.screenshot(path=out / "external-merge-archived.png")
    list_first.close()
    detail_first.close()


def run_scenario_2_pr_actions_hub_sync(browser, url, gh_log: Path, webapp: Path, out: Path, errors: dict) -> dict:
    t0 = time.perf_counter()
    page = browser.new_page(viewport={"width": 1440, "height": 900})
    page.set_default_timeout(8000)
    attach_monitors(page, errors)

    # Open '/' -> single-shell auto-opens PR #101 with left Reviews sidebar visible
    page.goto(url)
    expect(page.locator("#hubSidebar")).to_be_visible()
    expect(page.locator('[data-hub-group="open"] .hub-pr-item[data-hub-repo="demo/webapp"][data-hub-pr="102"]')).to_be_visible()
    expect(page.locator('[data-hub-group="open"] .hub-pr-item[data-hub-repo="demo/webapp"][data-hub-pr="103"]')).to_be_visible()

    gh_log.write_text("", encoding="utf-8")
    page.evaluate("() => { window.__e2eShellToken = 'same-doc' }")

    # Zero-reload switch to PR #102 from left Reviews sidebar
    page.locator('[data-hub-group="open"] .hub-pr-item[data-hub-repo="demo/webapp"][data-hub-pr="102"]').click()
    expect(page.locator("#prTitle")).to_have_text("发布动作流合并验证")
    expect(page.locator("#prActions")).to_be_visible()
    expect(page.locator("#prActions button", has_text="Approve")).to_have_count(0)
    expect(page.locator("#ovStatusValue")).to_contain_text("Open")
    assert page.evaluate("() => window.__e2eShellToken") == "same-doc"

    # Outside click while Merge confirm popover is open closes popover without navigating or firing gh pr merge
    pr_102_url = page.url
    page.locator("#prMergeTrigger").click()
    expect(page.locator("#prMergeConfirmPop")).to_be_visible()
    page.locator(".hub-title").click()
    expect(page.locator("#prMergeConfirmPop")).to_have_count(0)
    page.wait_for_timeout(120)
    assert page.url == pr_102_url, f"Outside click navigated unexpectedly: {page.url}"
    before_confirm = [entry["argv"] for entry in read_gh_log(gh_log) if entry["argv"][:2] == ["pr", "merge"]]
    assert not before_confirm, f"Merge fired before 2-step confirmation: {before_confirm}"

    # Squash & Merge 2-step confirm -> left Reviews sidebar immediately moves #102 from Open to Merged
    page.locator("#prMergeTrigger").click()
    expect(page.locator("#prMergeConfirmPop")).to_be_visible()
    page.locator("#prMergeConfirmBtn").click()
    expect(page.locator("#ovStatusValue")).to_contain_text("Merged")
    expect(page.locator("#prMergeTrigger")).to_have_count(0)
    expect(
        page.locator('[data-hub-group="open"] .hub-pr-item[data-hub-repo="demo/webapp"][data-hub-pr="102"]')
    ).to_have_count(0)
    expect(
        page.locator('[data-hub-group="merged"] .hub-pr-item[data-hub-repo="demo/webapp"][data-hub-pr="102"]')
    ).to_be_visible()
    assert page.evaluate("() => window.__e2eShellToken") == "same-doc"

    # Zero-reload switch to PR #103 -> Close PR -> moves immediately from Open to Closed
    page.locator('[data-hub-group="open"] .hub-pr-item[data-hub-repo="demo/webapp"][data-hub-pr="103"]').click()
    expect(page.locator("#prTitle")).to_have_text("特性开关关闭与重开")
    expect(page.locator("#ovStatusValue")).to_contain_text("Open")
    page.locator("#prMergeMenuBtn").click()
    expect(page.locator("#prMergePop")).to_be_visible()
    page.locator("#prCloseMenuBtn").click()
    expect(page.locator("#prCloseConfirmPop")).to_be_visible()
    page.locator("#prCloseConfirmBtn").click()
    expect(page.locator("#ovStatusValue")).to_contain_text("Closed")
    expect(page.locator("#prReopenBtn")).to_be_visible()
    expect(
        page.locator('[data-hub-group="open"] .hub-pr-item[data-hub-repo="demo/webapp"][data-hub-pr="103"]')
    ).to_have_count(0)
    page.locator('[data-hub-toggle-group="closed"]').click()
    expect(
        page.locator('[data-hub-group="closed"] .hub-pr-item[data-hub-repo="demo/webapp"][data-hub-pr="103"]')
    ).to_be_visible()

    # Reopen PR -> moves immediately from Closed back to Open (zero reload)
    page.locator("#prReopenBtn").click()
    expect(page.locator("#ovStatusValue")).to_contain_text("Open")
    expect(page.locator("#prMergeTrigger")).to_be_visible()
    expect(
        page.locator('[data-hub-group="open"] .hub-pr-item[data-hub-repo="demo/webapp"][data-hub-pr="103"]')
    ).to_be_visible()
    expect(
        page.locator('[data-hub-group="closed"] .hub-pr-item[data-hub-repo="demo/webapp"][data-hub-pr="103"]')
    ).to_have_count(0)
    assert page.evaluate("() => window.__e2eShellToken") == "same-doc"
    page.close()

    gh_entries = [entry["argv"] for entry in read_gh_log(gh_log)]
    review_calls = [argv for argv in gh_entries if argv[:2] == ["pr", "review"]]
    assert not review_calls, f"Unexpected gh pr review calls: {review_calls}"
    action_calls = {}
    for action, pr_num in (("merge", "102"), ("close", "103"), ("reopen", "103")):
        matched = [argv for argv in gh_entries if argv[:3] == ["pr", action, pr_num]]
        assert matched, f"Missing gh pr {action} {pr_num} call in {gh_entries}"
        argv = matched[-1]
        assert "-R" in argv and argv[argv.index("-R") + 1] == "demo/webapp", (
            f"Expected -R demo/webapp in gh pr {action} args, got {argv}"
        )
        action_calls[action] = argv

    verify_external_merge(browser, url, webapp, out, errors)
    return {
        "passed": True,
        "duration_ms": round((time.perf_counter() - t0) * 1000, 1),
        "zero_reload_verified": True,
        "gh_action_calls": action_calls,
        "external_merge_verified": True,
    }


def run_scenario_3_archived_readonly(browser, url, out: Path, errors: dict) -> dict:
    t0 = time.perf_counter()
    page = browser.new_page(viewport={"width": 1440, "height": 900})
    page.set_default_timeout(8000)
    attach_monitors(page, errors)

    page.goto(url)
    expect(page.locator("#hubSidebar")).to_be_visible()
    # Archived repo PR must NOT appear in Open group
    expect(
        page.locator('[data-hub-group="open"] .hub-pr-item[data-hub-repo="demo/legacy"][data-hub-pr="201"]')
    ).to_have_count(0)
    # Expand Closed group -> archived PR appears with Archived label
    page.locator('[data-hub-toggle-group="closed"]').click()
    arch_row = page.locator('[data-hub-group="closed"] .hub-pr-item[data-hub-repo="demo/legacy"][data-hub-pr="201"]')
    expect(arch_row).to_be_visible()
    expect(arch_row.locator(".hub-sig.is-archived")).to_have_text("Archived")

    arch_row.click()
    expect(page.locator("#prTitle")).to_have_text("归档仓库历史补丁")
    expect(page.locator("#prActions")).to_be_visible()
    expect(page.locator("#heroArchivedPill")).to_be_visible()
    expect(page.locator("#heroArchivedPill")).to_have_text("Archived")
    archived_pills = page.evaluate(
        "() => [...document.querySelectorAll('.pr-state-pill.archived')].filter(el => el.getBoundingClientRect().width > 0).length"
    )
    assert archived_pills == 1, f"Expected exactly 1 Archived badge on archived PR page, got {archived_pills}"
    expect(page.locator("#prActions button", has_text="Approve")).to_have_count(0)
    expect(page.locator("#prMergeTrigger")).to_have_count(0)
    expect(page.locator("#prMergeMenuBtn")).to_have_count(0)
    expect(page.locator("#prReopenBtn")).to_have_count(0)
    expect(page.locator("#prCloseMenuBtn")).to_have_count(0)
    expect(page.locator("#prGhBtn")).to_be_visible()
    expect(page.locator("#prGhBtn")).to_have_attribute("href", "https://github.com/demo/legacy/pull/201")
    desc = page.locator("#prDescBody p").first
    expect(desc).to_be_visible()
    assert desc.evaluate("el => el.tabIndex") == -1
    archived_api = f"{url}/r/demo/legacy/pr/201/api"
    state = page.request.get(archived_api + "/state").json()
    response = page.request.post(archived_api + "/comments", data={
        "commit": state["head"], "item": "", "description_line": 1, "quote": state["pr_body"], "body": "只读检查"
    })
    assert response.status == 400 and "archived" in response.json()["error"].lower()
    assert_english_chrome(page, "s3-archived-pr")
    assert_no_overflow(page, "s3-archived-pr")
    page.screenshot(path=out / "archived-readonly.png")
    page.close()

    req = urllib.request.Request(
        f"{url}/r/demo/legacy/pr/201/api/pr/close",
        data=b"{}",
        headers={"Content-Type": "application/json", "Sec-Fetch-Site": "same-origin"},
        method="POST",
    )
    try:
        urllib.request.urlopen(req, timeout=5)
        raise AssertionError("Expected HTTP 400 on archived repo /api/pr/close")
    except urllib.error.HTTPError as exc:
        status = exc.code
        body_text = exc.read().decode("utf-8", errors="replace")
        exc.close()
    assert status == 400, (status, body_text)
    err_payload = json.loads(body_text)
    err_msg = err_payload.get("error", "")
    assert "archived" in err_msg.lower(), err_payload
    for forbidden in ("graphql", "traceback", "mutation", "query(", "at graphql", "gh pr"):
        assert forbidden not in err_msg.lower(), f"Raw stack/GraphQL leaked in error: {err_msg}"

    return {
        "passed": True,
        "duration_ms": round((time.perf_counter() - t0) * 1000, 1),
        "direct_close_status": status,
        "direct_close_error": err_msg,
    }


def run_scenario_4_pure_pr_hub_invariant(browser, url, root: Path, env: dict, errors: dict) -> dict:
    t0 = time.perf_counter()
    page = browser.new_page(viewport={"width": 1440, "height": 900})
    page.set_default_timeout(8000)
    attach_monitors(page, errors)

    page.goto(url)
    expect(page.locator("#hubList .hub-pr-item").first).to_be_visible()
    expect(page.locator('a[href*="/local/"]')).to_have_count(0)
    expect(page.locator("#hubList")).not_to_contain_text("未绑定PR的本地草稿")
    expect(page.locator("#hubList")).not_to_contain_text("local-only")
    page.close()

    with urllib.request.urlopen(f"{url}/api/pulls?scope=all", timeout=5) as resp:
        pulls = json.loads(resp.read())
    for repo in pulls["repositories"]:
        for slug, info in repo.get("local", {}).items():
            assert slug != "local-only" and info.get("pr") is not None, (repo["name"], slug, info)

    opener = urllib.request.build_opener(NoRedirect)
    local_statuses = {}
    for local_path in ("/r/demo/webapp/local/local-only/", "/r/demo/webapp/local/local-only"):
        try:
            opener.open(url + local_path, timeout=5)
            raise AssertionError(f"Expected 404 for {local_path}")
        except urllib.error.HTTPError as exc:
            local_statuses[local_path] = exc.code
            exc.close()
        assert local_statuses[local_path] == 404, (local_path, local_statuses[local_path])

    def hub_cli(*args):
        raw = sp.check_output(
            [sys.executable, str(HUB_PY), "--root", str(root), "--cache", str(root / "cache"), *args],
            cwd=root,
            env=env,
            text=True,
        )
        return json.loads(raw)

    listed = hub_cli("list")
    assert all("local" not in r for r in listed), listed
    for repo_row in listed:
        for pr_row in repo_row["prs"]:
            assert pr_row.get("slug") != "local-only" and pr_row.get("title") != "未绑定PR的本地草稿", pr_row

    inbox = hub_cli("inbox")
    assert all(item.get("slug") != "local-only" and item.get("pr") is not None for item in inbox), inbox

    return {
        "passed": True,
        "duration_ms": round((time.perf_counter() - t0) * 1000, 1),
        "local_route_statuses": local_statuses,
        "hub_list_repos": [r["repo"] for r in listed],
        "hub_inbox_count": len(inbox),
    }


def verify_summary_comments(browser, url, webapp, env, out, errors):
    pr_url = f"{url}/r/demo/webapp/pr/103/"
    prs = webapp / "prs.json"
    rows = json.loads(prs.read_text())
    pr = next(row for row in rows if row["number"] == 103)
    quote = "- **Idea**：保留原始设置。切换到其他页面再回来时，继续显示上次选择的审阅范围和文件。"
    pr["body"] = "\r\n".join([
        "---", "label: review", "---", "## Summary", "", "重开后继续审阅。", "", quote, quote, "",
        "<details><summary>验证</summary>", "", "关闭后重开。", "确认设置不变。", "", "</details>",
        *(f"\n补充说明 {i}" for i in range(15)),
    ])
    prs.write_text(json.dumps(rows))
    page = browser.new_page(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True)
    page.set_default_timeout(5000)
    attach_monitors(page, errors)
    assert page.request.get(pr_url + "api/state?refresh=1").json()["items"] == []
    page.goto(pr_url)
    body = page.locator("#prDescBody")
    editor = body.get_by_role("textbox", name="Comment body")
    heading = body.get_by_role("heading", name="Summary")
    expect(body.get_by_role("button")).to_have_count(0)
    heading.tap()
    expect(editor).to_be_focused()
    expect(page.locator("#prDescToggle")).to_have_text("Collapse")
    editor.fill("标题草稿")
    first, second = body.locator("li").all()
    paragraph = second.locator("p")
    assert paragraph.evaluate("p => getComputedStyle(p).paddingRight === '0px' && p.clientHeight > 40")
    paragraph.tap(position={"x": 30, "y": 36})
    expect(editor).to_be_focused()
    expect(editor).to_have_value("")
    editor.fill("请解释这里的设置范围。")
    expect(editor).to_be_in_viewport()
    assert_no_overflow(page, "summary-draft")
    page.screenshot(path=out / "summary-draft-390.png")
    second.get_by_role("button", name="Submit comment").tap()
    expect(second.locator(".inline-thread")).to_contain_text("请解释这里的设置范围。")
    expect(first.locator(".inline-thread")).to_have_count(0)
    expect(page.locator("#ovGeneralThreads")).to_have_count(0)
    heading.tap()
    expect(editor).to_have_value("标题草稿")
    page.reload()
    expect(second.locator(".inline-thread")).to_be_in_viewport(ratio=0.99)
    expect(page.locator("#prDescToggle")).to_have_text("Collapse")
    page.locator("#inboxBtn").tap()
    expect(page.locator(".inbox-quote")).to_have_text(quote)
    page.locator(".inbox-loc").tap()
    expect(second.locator(".inline-thread")).to_be_in_viewport()
    assert_no_overflow(page, "summary-thread")
    page.screenshot(path=out / "summary-thread-390.png")
    page.close()

    page = browser.new_page(viewport={"width": 1440, "height": 900})
    page.set_default_timeout(5000)
    attach_monitors(page, errors)
    page.goto(pr_url + "?panel=comments")
    card = page.locator(".inbox-card")
    card.hover()
    card.locator("[data-resolve]").click()
    expect(card).to_have_count(0)
    page.locator('[data-inbox="resolved"]').click()
    card.locator(".inbox-loc").click()
    body = page.locator("#prDescBody")
    expect(body.locator("li").last.locator(".c-resolved-tag")).to_be_in_viewport()
    text = body.get_by_text("重开后继续审阅。", exact=True)
    background = text.evaluate("p => getComputedStyle(p).backgroundColor")
    text.hover()
    page.wait_for_function(
        "bg => getComputedStyle(document.querySelector('#prDescBody > p')).backgroundColor !== bg",
        arg=background,
    )
    text.dblclick()
    page.wait_for_timeout(350)
    assert page.evaluate("getSelection().toString().length > 0")
    expect(body.locator(".composer")).to_have_count(0)
    page.evaluate("getSelection().removeAllRanges()")
    text.click()
    body.locator("details:not(.frontmatter) summary").click()
    page.wait_for_timeout(350)
    expect(body.locator(".composer")).to_have_count(0)
    target = body.get_by_text("关闭后重开。", exact=False)
    messages = ["验证重开路径。", "补充一下设置的默认值。"]
    for index, message in enumerate(messages):
        if index == 0:
            target.click()
        else:
            target.press("Enter")
        body.locator(".composer textarea").fill(message)
        body.locator('.composer [type="submit"]').click()
        expect(body.locator("details .inline-thread .c-body")).to_have_text(messages[:index + 1])
    page.reload()
    expect(body.locator("details .inline-thread .c-body")).to_have_text(messages)
    expect(body.locator("details .inline-thread").last).to_be_in_viewport(ratio=0.99)
    page.screenshot(path=out / "summary-thread-1440.png")
    raw = sp.check_output(
        [sys.executable, REVIEW_PY, "--pr", "103", "comments", "--needs-reply"], cwd=webapp, env=env
    )
    note, followup = json.loads(raw)
    assert [note["body"], followup["body"]] == messages
    assert note["description_line"] == 13 and note["quote"] == "关闭后重开。\n确认设置不变。", note
    stale = {k: note[k] for k in ("item", "body", "commit", "description_line", "quote")}
    response = page.request.post(pr_url + "api/comments", data={**stale, "commit": pr["baseRefOid"]})
    assert response.status == 400 and "commit" in response.json()["error"].lower()
    pr["body"] = pr["body"].replace("确认设置不变。", "已更新设置。")
    prs.write_text(json.dumps(rows))
    state = page.request.get(pr_url + "api/state?refresh=1").json()
    assert state["comments"][-1]["outdated_reason"] == "description_changed"
    response = page.request.post(pr_url + "api/comments", data=stale)
    assert response.status == 400 and "description changed" in response.json()["error"]
    assert len(page.request.get(pr_url + "api/state").json()["comments"]) == 3
    page.reload()
    expect(page.locator("#descThreads .inbox-quote")).to_have_text([note["quote"], followup["quote"]])
    expect(page.locator("#descThreads .c-body")).to_have_text(messages)
    expect(body.locator(".inline-thread")).to_have_count(0)
    page.close()


def run_scenario_5_viewports_and_chrome(browser, url, out: Path, errors: dict) -> dict:
    t0 = time.perf_counter()
    results = []
    for width, height, mobile in VIEWPORTS:
        ctx = browser.new_context(
            viewport={"width": width, "height": height},
            is_mobile=mobile,
            has_touch=mobile,
        )
        page = ctx.new_page()
        page.set_default_timeout(8000)
        attach_monitors(page, errors)

        page.goto(url)
        expect(page.locator("#hubList .hub-pr-item").first).to_be_visible()
        expect(page.locator("#hubSyncBtn")).not_to_have_class(re.compile(r"\bspin\b"))
        if width > 900:
            expect(page.locator(".overview-layout")).to_be_visible()
        else:
            expect(page.locator("body")).to_have_class(re.compile(r"\bhub-list-only\b"))
        hub_dims = assert_no_overflow(page, f"hub-{width}x{height}")
        assert_english_chrome(page, f"hub-{width}x{height}")
        if width == 360:
            page.screenshot(path=out / "mobile-360-hub.png")

        page.goto(f"{url}/r/demo/webapp/pr/101/?file=src/f01_auth.py")
        f1 = card_loc(page, "src/f01_auth.py")
        expect(f1.locator(".diff-body .dline").first).to_be_visible()
        pr_files_dims = assert_no_overflow(page, f"pr-files-{width}x{height}")
        assert_english_chrome(page, f"pr-files-{width}x{height}")
        if width == 360:
            page.screenshot(path=out / "mobile-360-pr.png")

        page.locator('#viewSwitch button[data-view="outline"]').click()
        expect(page.locator(".topic-card").first).to_be_visible()
        pr_overview_dims = assert_no_overflow(page, f"pr-overview-{width}x{height}")
        assert_english_chrome(page, f"pr-overview-{width}x{height}")

        page.locator("#inboxBtn").click()
        expect(page.locator("#inboxSeg")).to_be_visible()
        pr_comments_dims = assert_no_overflow(page, f"pr-comments-{width}x{height}")
        assert_english_chrome(page, f"pr-comments-{width}x{height}")

        results.append(
            {
                "viewport": f"{width}x{height}",
                "mobile": mobile,
                "hub": hub_dims,
                "pr_files": pr_files_dims,
                "pr_overview": pr_overview_dims,
                "pr_comments": pr_comments_dims,
            }
        )
        page.close()
        ctx.close()

    return {
        "passed": True,
        "duration_ms": round((time.perf_counter() - t0) * 1000, 1),
        "viewports": results,
    }


def main():
    parser = argparse.ArgumentParser(description="Full-chain E2E runtime verification for show-me-change.")
    parser.add_argument("--out", type=Path, help="Output directory for screenshots and e2e-report.json")
    args = parser.parse_args()

    if args.out:
        out = args.out.resolve()
        out.mkdir(parents=True, exist_ok=True)
    else:
        out = Path(mkdtemp(prefix="show-me-change-e2e-"))
    print(out, flush=True)

    errors = {"pageerrors": [], "console_errors": [], "http_errors": []}
    server = None
    port = None
    t_total = time.perf_counter()

    with TemporaryDirectory(prefix="smc-e2e-work-") as tmp:
        root = Path(tmp)
        gh_log = root / "gh_calls.jsonl"
        make_mock_gh(root, gh_log)
        env = dict(
            os.environ,
            PATH=f"{root}:{os.environ['PATH']}",
            GIT_CONFIG_GLOBAL=os.devnull,
            GIT_CONFIG_NOSYSTEM="1",
        )
        info = build_fixtures(root, env)

        try:
            server = sp.Popen(
                [
                    sys.executable,
                    str(HUB_PY),
                    "--root",
                    str(root),
                    "--cache",
                    str(root / "cache"),
                    "--port",
                    "0",
                ],
                env=env,
                stdout=sp.PIPE,
                stderr=sp.PIPE,
                text=True,
            )
            url = server.stdout.readline().strip()
            assert url.startswith("http://127.0.0.1:"), f"Failed to start hub server: {url!r}"
            port = urlsplit(url).port
            wait_hub_ready(url, {"demo/webapp", "demo/legacy"})

            with sync_playwright() as pw:
                browser = pw.chromium.launch()
                try:
                    s1 = run_scenario_1_multi_round_loop(browser, url, info, env, out, errors)
                    s2 = run_scenario_2_pr_actions_hub_sync(browser, url, gh_log, info["webapp"], out, errors)
                    s3 = run_scenario_3_archived_readonly(browser, url, out, errors)
                    s4 = run_scenario_4_pure_pr_hub_invariant(browser, url, root, env, errors)
                    s5 = run_scenario_5_viewports_and_chrome(browser, url, out, errors)
                    verify_summary_comments(browser, url, info["webapp"], env, out, errors)
                finally:
                    browser.close()
        finally:
            if server is not None:
                server.terminate()
                try:
                    server.wait(timeout=10)
                except sp.TimeoutExpired:
                    server.kill()
                    server.wait(timeout=5)
                if server.stdout:
                    server.stdout.close()
                if server.stderr:
                    server.stderr.close()

    if port is not None:
        with socket.socket() as sock:
            assert sock.connect_ex(("127.0.0.1", port)) != 0, f"Hub port {port} still listening after cleanup"

    assert not errors["pageerrors"], f"Unexpected pageerrors: {errors['pageerrors']}"
    assert not errors["console_errors"], f"Unexpected console.errors: {errors['console_errors']}"
    assert not errors["http_errors"], f"Unexpected HTTP >= 400 responses: {errors['http_errors']}"

    screenshots = sorted(p.name for p in out.glob("*.png"))
    report = {
        "ok": True,
        "out_dir": str(out),
        "total_duration_ms": round((time.perf_counter() - t_total) * 1000, 1),
        "scenarios": {
            "1_multi_round_loop": s1,
            "2_pr_actions_hub_sync": s2,
            "3_archived_readonly": s3,
            "4_pure_pr_hub_invariant": s4,
            "5_viewports_and_chrome": s5,
            "6_summary_comments": {"passed": True},
        },
        "screenshots": screenshots,
        "errors": errors,
    }
    report_path = out / "e2e-report.json"
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(
        f"E2E PASS ({report['total_duration_ms']} ms): 6 scenarios, "
        f"{len(screenshots)} screenshots -> {report_path}",
        flush=True,
    )


if __name__ == "__main__":
    main()
