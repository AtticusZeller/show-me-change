#!/usr/bin/env python3
import argparse
import json
import os
import socket
import subprocess as sp
import sys
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory, mkdtemp
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

SKILL = Path(__file__).resolve().parents[1]


def write(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


@contextmanager
def fixture(root):
    env = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")

    def run(*args):
        return sp.check_output(args, cwd=root, text=True, env=env).strip()

    def git(*args):
        return run("git", *args)

    git("init", "-q", "-b", "main")
    git("config", "core.autocrlf", "false")
    git("config", "user.name", "Reader")
    git("config", "user.email", "reader@example.invalid")
    git("commit", "--allow-empty", "-qm", "base")
    git("switch", "-qc", "topic")
    path = "docs/使用说明.md"
    (root / "docs").mkdir()
    (root / "skills/alpha").mkdir(parents=True)
    (root / "skills/beta").mkdir(parents=True)
    (root / path).write_text(
        "# 使用说明\n\n"
        "请先阅读 [示例文件](../example.txt) 或访问 [官方文档](https://example.com)。\n\n"
        "| 列一 | 列二 | 列三 |\n"
        "|---|---|---|\n"
        "| `a_long_code_token_example` | 内容说明 | 参数校验与返回值 |\n\n"
        + "".join(f"- 第 {i} 行的说明\n" for i in range(45)),
        encoding="utf-8",
    )
    (root / "skills/alpha/SKILL.md").write_text("# Alpha Skill\n", encoding="utf-8")
    (root / "skills/beta/SKILL.md").write_text("# Beta Skill\n", encoding="utf-8")
    git("add", ".")
    git("commit", "-qm", "补充使用说明")
    first = git("rev-parse", "HEAD")
    (root / "example.txt").write_bytes(
        ("示例内容 " + "x" * 180 + "\r\n第二行\r\n").encode()
    )
    git("add", ".")
    git("commit", "-qm", "添加示例")
    last = git("rev-parse", "HEAD")
    cli = [sys.executable, SKILL / "scripts/review.py", "--review", "ui"]
    run(*cli, "init", "--base", "main", "--head", "topic", "--title", "审阅使用说明")
    common = {"group": "快速入门", "section": "阅读和使用"}
    items = [
        dict(
            common,
            id="guide",
            text="阅读使用说明和示例，注意 `a_very_long_inline_code_identifier_that_should_wrap_cleanly_on_mobile`。",
            commits=[first, last],
            files=[path, "example.txt"],
        ),
        dict(
            common,
            id="example",
            text="运行示例并核对技能文档。",
            commits=[first, last],
            files=["example.txt", "skills/alpha/SKILL.md", "skills/beta/SKILL.md"],
        ),
    ]
    write(root / "summary.json", {"head": last, "items": items})
    run(*cli, "update", "summary.json")
    with sp.Popen([*cli, "serve", "--port", "0"], cwd=root, env=env, stdout=sp.PIPE, text=True) as server:
        try:
            url = server.stdout.readline().strip()
            assert urlsplit(url).hostname == "127.0.0.1"
            yield url, lambda *args: json.loads(run(*cli, *(args or ("comments",)))), first, last, git, root
        finally:
            server.terminate()
            server.wait(timeout=10)
    with socket.socket() as sock:
        assert sock.connect_ex(("127.0.0.1", urlsplit(url).port)) != 0


def exercise(page, url, cli, first, last, git, root, folder, mobile):
    def act(loc):
        if mobile:
            loc.tap()
        else:
            loc.click()

    page.goto(url)
    # Local review with topics defaults to outline (expanded by default, zero embedded diffs)
    expect(page.locator(".topic-card")).to_have_count(1)
    expect(page.locator(".topic-card")).to_contain_text("阅读使用说明和示例")
    expect(page.locator("#more")).to_have_count(0)
    expect(page.locator("#toolbar")).to_have_count(0)
    expect(page.locator(".topic-card .patch")).to_have_count(0)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")

    # Same-basename file chips are disambiguated with parent prefix
    expect(page.locator('.file-chip[data-jump-file="skills/alpha/SKILL.md"]')).to_contain_text("alpha/SKILL.md")
    expect(page.locator('.file-chip[data-jump-file="skills/beta/SKILL.md"]')).to_contain_text("beta/SKILL.md")

    # Topic card one-click "全已阅" toggle (mark all read -> then unmark)
    topic_read_btn = page.locator('.topic-card [data-topic-read="0"]')
    expect(topic_read_btn).to_have_text("全已阅")
    with page.expect_response("**/api/reviewed") as resp:
        act(topic_read_btn)
    assert resp.value.ok
    expect(topic_read_btn).to_have_attribute("aria-pressed", "true")
    expect(topic_read_btn).to_have_text("✓ 已阅")
    expect(page.locator("#heroMeta")).to_contain_text("4/4 已阅")
    expect(page.locator('.file-chip[data-jump-file="docs/使用说明.md"] .chk')).to_have_text("✓")
    with page.expect_response("**/api/reviewed") as resp:
        act(topic_read_btn)
    assert resp.value.ok
    expect(topic_read_btn).to_have_attribute("aria-pressed", "false")
    expect(page.locator("#heroMeta")).to_contain_text("0/4 已阅")

    # Add outline item comment via keyboard Enter on desktop or tap on mobile
    if not mobile:
        page.locator('[data-comment-item="guide"]').focus()
        page.keyboard.press("Enter")
    else:
        act(page.locator('[data-comment-item="guide"]'))
    expect(page.locator(".composer select")).to_have_count(0)
    page.locator(".composer textarea").fill("说明很清楚。")
    act(page.locator('.composer [type="submit"]'))
    expect(page.locator(".inline-thread")).to_contain_text("说明很清楚。")
    assert len(cli()) == 1

    # Click file chip to jump straight to files view
    act(page.locator('.file-chip[data-jump-file="docs/使用说明.md"]'))
    expect(page.locator("#diffBody")).to_contain_text("第 44 行的说明")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.screenshot(path=folder / "diff.png")

    # Desktop: scroll down, switch file -> scroll resets to 0; double-click code does not leave composer
    if not mobile:
        page.evaluate("window.scrollTo(0, 420)")
        assert page.evaluate("window.scrollY > 100")
        act(page.locator('#sidebar .tree-file[data-open-file="example.txt"]'))
        expect(page.locator("#diffBody")).to_contain_text("示例内容")
        assert page.evaluate("window.scrollY === 0")
        page.locator("#diffBody .dline.add .code").first.dblclick()
        expect(page.locator(".composer")).to_have_count(0)
        # Reload deep-link /?file=example.txt must stay in files view on example.txt!
        page.reload()
        expect(page.locator("#filePath")).to_have_text("example.txt")
        # Return to docs/使用说明.md for markdown test
        act(page.locator('#sidebar .tree-file[data-open-file="docs/使用说明.md"]'))
        expect(page.locator("#diffBody")).to_contain_text("第 44 行的说明")

    # Toggle 全文 (Markdown renders cleanly with styled links, wrapped table, and clickable relative link)
    if mobile:
        act(page.locator("#mMode"))
    else:
        act(page.locator('#modeSeg button[data-mode="full"]'))
    expect(page.locator("#mdBody h1")).to_have_text("使用说明")
    expect(page.locator("#mdBody .table-wrap table")).to_have_count(1)
    link_deco = page.locator('#mdBody a[href^="https://"]').evaluate("el => getComputedStyle(el).textDecorationLine")
    assert "underline" in link_deco
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.screenshot(path=folder / "md.png")

    # Click relative link [示例文件](../example.txt) -> switches to example.txt
    act(page.locator("#mdBody a", has_text="示例文件"))
    expect(page.locator("#readerContent")).to_contain_text("示例内容")
    # Switch back to diff mode on example.txt and add a line comment (will become stale in c3)
    if mobile:
        act(page.locator("#mMode"))
    else:
        act(page.locator('#modeSeg button[data-mode="diff"]'))
    expect(page.locator("#diffBody")).to_contain_text("示例内容")
    act(page.locator(".lno").first)
    page.locator(".composer textarea").fill("示例行需要补充边界说明。")
    act(page.locator('.composer [type="submit"]'))
    expect(page.locator("#diffBody .inline-thread")).to_contain_text("示例行需要补充边界说明。")

    # Switch back to docs/使用说明.md, add line comment, mark read
    if mobile:
        # Mobile drawer anti-penetration + commit scope switch inside drawer
        act(page.locator("#mPick"))
        expect(page.locator("#mDrawer .m-drawer-title")).to_have_text("审阅使用说明")
        # Tap outside drawer onto diff line -> drawer closes and NO composer opens!
        box = page.locator("#diffBody .dline").last.bounding_box()
        page.touchscreen.tap(box["x"] + box["width"] / 2, max(box["y"] + box["height"] / 2, 760))
        expect(page.locator("#mDrawer")).to_be_hidden()
        expect(page.locator(".composer")).to_have_count(0)

        # Open drawer -> switch to single commit `last` -> verify m-bar scope pill -> clear
        act(page.locator("#mPick"))
        act(page.locator("#mDrawer .m-commits summary"))
        act(page.locator(f'#mDrawer [data-pick-commit="{last}"]'))
        expect(page.locator("#mScopeClear")).to_be_visible()
        expect(page.locator("#diffBody")).to_contain_text("示例内容")
        act(page.locator("#mScopeClear"))
        expect(page.locator("#mScopeClear")).to_be_hidden()

        # Select docs/使用说明.md from drawer
        act(page.locator("#mPick"))
        act(page.locator('#mDrawer .tree-file[data-open-file="docs/使用说明.md"]'))
    else:
        act(page.locator('#sidebar .tree-file[data-open-file="docs/使用说明.md"]'))

    expect(page.locator("#diffBody")).to_contain_text("使用说明")
    act(page.locator(".lno").first)
    page.locator(".composer textarea").fill("行内意见。")
    act(page.locator('.composer [type="submit"]'))
    expect(page.locator("#diffBody .inline-thread")).to_contain_text("行内意见。")

    # Mark docs/使用说明.md read
    read_btn = page.locator("#mRead" if mobile else "#readBtn")
    with page.expect_response("**/api/reviewed") as resp:
        act(read_btn)
    assert resp.value.ok
    expect(read_btn).to_have_attribute("aria-pressed", "true")

    # Desktop: single-select commit scope + r shortcut
    if not mobile:
        act(page.locator("#scopeToggle"))
        expect(page.locator("#scopePop .scope-opt")).to_have_count(3)
        act(page.locator(f'#scopePop [data-pick-commit="{last}"]'))
        expect(page.locator("#diffBody")).to_contain_text("示例内容")
        act(page.locator("#scopeClear"))
        expect(page.locator("#scopeToggle")).to_contain_text("2 次提交")

        # Press `r` on example.txt -> marks read and advances to next unread file
        act(page.locator('#sidebar .tree-file[data-open-file="example.txt"]'))
        expect(page.locator("#filePath")).to_have_text("example.txt")
        with page.expect_response("**/api/reviewed") as resp:
            page.keyboard.press("r")
        assert resp.value.ok
        expect(page.locator("#filePath")).not_to_have_text("example.txt")

    # Cross-round P0 check: commit c3 modifying ONLY example.txt; refresh via #refreshBtn
    (root / "example.txt").write_bytes("第一行新前缀\r\n示例内容修订版\r\n第二行\r\n".encode())
    git("add", "example.txt")
    git("commit", "-qm", "修订示例内容")
    cli("reply", "2", "--body", "已修订示例内容。")
    act(page.locator("#refreshBtn"))
    # Untouched docs/使用说明.md comment #3 stays inline!
    if mobile:
        act(page.locator("#mPick"))
        act(page.locator('#mDrawer .tree-file[data-open-file="docs/使用说明.md"]'))
    else:
        act(page.locator('#sidebar .tree-file[data-open-file="docs/使用说明.md"]'))
    expect(page.locator("#diffBody .inline-thread")).to_contain_text("行内意见。")
    # Modified example.txt shows pending outdated comment #2 in stale banner!
    if mobile:
        act(page.locator("#mPick"))
        act(page.locator('#mDrawer .tree-file[data-open-file="example.txt"]'))
    else:
        act(page.locator('#sidebar .tree-file[data-open-file="example.txt"]'))
    expect(page.locator("#staleBanner")).to_contain_text("代码已更新 · 待确认批注 (1)")

    # Inbox: Esc in reply composer must NOT leave inbox; resolve + undo; delete
    act(page.locator("#inboxBtn"))
    expect(page.locator(".inbox-card")).to_have_count(3)
    expect(page.locator('.inbox-card[data-cid="2"]')).to_contain_text("Agent 已回复")
    expect(page.locator('.inbox-card[data-cid="2"]')).to_contain_text("代码已更新")
    act(page.locator('.inbox-card[data-cid="1"] [data-reply="1"]'))
    expect(page.locator(".composer textarea")).to_be_focused()
    page.keyboard.press("Escape")
    expect(page.locator(".composer")).to_have_count(0)
    expect(page.locator("#inboxBtn")).to_have_attribute("aria-pressed", "true")
    expect(page.locator(".inbox-card")).to_have_count(3)

    # Resolve comment 1 -> click Undo in toast -> reopens -> resolve again -> delete
    act(page.locator('.inbox-card [data-resolve="1"]'))
    expect(page.locator(".inbox-card")).to_have_count(2)
    expect(page.locator("#toast .toast-act")).to_have_text("撤销")
    act(page.locator("#toast .toast-act"))
    expect(page.locator(".inbox-card")).to_have_count(3)
    act(page.locator('.inbox-card [data-resolve="1"]'))
    expect(page.locator(".inbox-card")).to_have_count(2)
    act(page.locator('#inboxSeg button[data-inbox="resolved"]'))
    expect(page.locator(".inbox-card")).to_have_count(1)
    act(page.locator('.inbox-card [data-delete="1"]'))
    expect(page.locator(".inbox-card")).to_have_count(0)


def exercise_pr_desc(browser, url):
    long_body = (
        "## Summary\n\n"
        "Implements PR description rendering and [docs](https://example.com).\n\n"
        + "".join(f"- Change detail item {i} with extra explanation text.\n" for i in range(18))
    )

    # Case 1: PR with no topics (`items: []`) + long `pr_body` -> viewSwitch visible, outline shows PR desc with collapse/expand
    page = browser.new_page(viewport={"width": 1366, "height": 844})
    page.set_default_timeout(6000)

    def inject_pr_desc(route):
        resp = route.fetch()
        data = resp.json()
        data["pr"] = 42
        data["items"] = []
        data["pr_body"] = long_body
        data["pr_meta"] = {
            "state": "OPEN",
            "isDraft": False,
            "author": "octocat",
            "url": "https://github.com/org/repo/pull/42",
        }
        route.fulfill(response=resp, json=data)

    page.route("**/api/state*", inject_pr_desc)
    page.goto(url)
    expect(page.locator("#viewSwitch")).to_be_visible()
    page.locator('#viewSwitch button[data-view="outline"]').click()
    expect(page.locator("#prDescCard")).to_be_visible()
    expect(page.locator(".pr-state-pill")).to_have_text("OPEN")
    expect(page.locator(".pr-desc-author")).to_have_text("@octocat")
    expect(page.locator(".pr-gh-link")).to_have_attribute("href", "https://github.com/org/repo/pull/42")
    expect(page.locator("#prDescClip")).to_have_class("pr-desc-clip is-collapsed")
    expect(page.locator("#prDescToggle")).to_have_text("展开完整描述")
    page.locator("#prDescToggle").click()
    expect(page.locator("#prDescToggle")).to_have_text("收起")
    page.close()

    # Case 2: Topic-less PR without pr_body -> #inboxBtn stays right-aligned (no left drift!)
    page2 = browser.new_page(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True)
    page2.set_default_timeout(6000)

    def inject_no_outline(route):
        resp = route.fetch()
        data = resp.json()
        data["pr"] = 43
        data["items"] = []
        route.fulfill(response=resp, json=data)

    page2.route("**/api/state*", inject_no_outline)
    page2.goto(url)
    expect(page2.locator("#viewSwitch")).to_be_hidden()
    box = page2.locator("#inboxBtn").bounding_box()
    assert box and box["x"] > 280, f"inboxBtn drifted left: {box}"
    page2.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--doctor", action="store_true")
    args = parser.parse_args()
    out = Path(mkdtemp(prefix="show-me-change-ui-"))
    print(out, flush=True)
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        try:
            for width, height in ((390, 844), (1366, 844)):
                folder = out / str(width)
                folder.mkdir()
                errors = []
                with TemporaryDirectory() as tmp, fixture(Path(tmp)) as (url, cli, first, last, git, root):
                    page = browser.new_page(
                        viewport={"width": width, "height": height},
                        is_mobile=width < 780,
                        has_touch=width < 780,
                    )
                    page.set_default_timeout(6000)
                    page.on("pageerror", lambda e: errors.append(str(e)))
                    page.on("response", lambda r: errors.append([r.status, r.url]) if r.status >= 400 else None)
                    if args.doctor:
                        page.goto(url)
                        expect(page.locator("#prTitle")).to_have_text("审阅使用说明")
                        return
                    exercise(page, url, cli, first, last, git, root, folder, width < 780)
                    page.close()
                    if width == 1366:
                        exercise_pr_desc(browser, url)
                    assert not errors, errors
                print(width, "OK")
        finally:
            browser.close()


if __name__ == "__main__":
    main()
