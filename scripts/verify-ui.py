#!/usr/bin/env python3
import argparse
import copy
import json
import os
import re
import socket
import subprocess as sp
import sys
import urllib.parse
import urllib.request
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory, mkdtemp
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright

SKILL = Path(__file__).resolve().parents[1]


def write(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def card_loc(page, path):
    return page.locator(f'#fileStream .file-card[data-file="{path}"]')


def _is_unexpected_http_error(resp):
    if resp.status < 400:
        return False
    return not (resp.status == 404 and urlsplit(resp.url).path.endswith("/api/diffs"))


FORBIDDEN_CHROME = (
    "差异",
    "标为已阅",
    "全已阅",
    "未解决",
    "已解决",
    "展开完整描述",
    "代码已更新",
    "全部净改动",
    "待确认批注",
)


def assert_english_chrome(page):
    text = page.evaluate("document.body.innerText")
    found = [w for w in FORBIDDEN_CHROME if w in text]
    assert not found, f"Found unexpected legacy Chinese chrome {found} in UI text: {text}"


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
        "目录：[跳转参数章节](#参数说明) · [Alpha 详情](../skills/alpha/SKILL.md#details) · "
        "[示例文件](../example.txt) · [官方文档](https://example.com)。\n\n"
        "| 列一 | 列二 | 列三 |\n"
        "|---|---|---|\n"
        "| `a_long_code_token_example` | 内容说明 | 参数校验与返回值 |\n\n"
        + "".join(f"- 第 {i} 行的说明\n" for i in range(45))
        + "\n## 参数说明\n\n这里是参数说明章节内容，用于验证目录锚点不被吸顶栏遮挡。\n\n"
        + "".join(f"- 补充说明 {i}\n" for i in range(25)),
        encoding="utf-8",
    )
    (root / "skills/alpha/SKILL.md").write_text(
        "# Alpha Skill\n\n"
        + "".join(f"Alpha 介绍段落 {i}。\n\n" for i in range(28))
        + "## details\n\n这里是 Alpha 的详细章节内容。\n\n"
        + "".join(f"- Detail line {i}\n" for i in range(20)),
        encoding="utf-8",
    )
    (root / "skills/beta/SKILL.md").write_text("# Beta Skill\n\nBeta 内容。\n", encoding="utf-8")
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
            yield url, lambda *args: json.loads(run(*cli, *(args or ("comments",)))), last, git, root
        finally:
            server.terminate()
            server.wait(timeout=10)
    with socket.socket() as sock:
        assert sock.connect_ex(("127.0.0.1", urlsplit(url).port)) != 0


def drag_touch_gutter(page, card, second_finger=None):
    card.scroll_into_view_if_needed()
    gutter = card.locator(".dline.add .lno")
    start, end = gutter.first.bounding_box(), gutter.last.bounding_box()
    assert start and end
    session = page.context.new_cdp_session(page)
    try:
        for step in range(9):
            y = start["y"] + (end["y"] - start["y"]) * step / 8 + 10
            points = [{"id": 1, "x": start["x"] + start["width"] / 2, "y": y}]
            if second_finger is not None and step >= second_finger:
                points.append({"id": 2, "x": start["x"] + 120, "y": y})
            event = "touchStart" if step == 0 or step == second_finger else "touchMove"
            session.send("Input.dispatchTouchEvent", {"type": event, "touchPoints": points})
        session.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
    finally:
        session.detach()


def exercise(page, url, cli, last, git, root, folder, mobile):
    def act(loc):
        if mobile:
            loc.tap()
        else:
            loc.click()

    page.goto(url)
    # Local review with topics defaults to outline, zero embedded diffs, zero PR action bar
    expect(page.locator(".topic-card")).to_have_count(1)
    expect(page.locator(".topic-card")).to_contain_text("阅读使用说明和示例")
    expect(page.locator("#prActions")).to_be_hidden()
    expect(page.locator(".topic-card .patch")).to_have_count(0)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert_english_chrome(page)

    # Same-basename file chips are disambiguated with parent prefix
    expect(page.locator('.file-chip[data-jump-file="skills/alpha/SKILL.md"]')).to_contain_text("alpha/SKILL.md")
    expect(page.locator('.file-chip[data-jump-file="skills/beta/SKILL.md"]')).to_contain_text("beta/SKILL.md")

    # Topic card one-click "Mark all reviewed" toggle
    topic_read_btn = page.locator('.topic-card [data-topic-read="0"]')
    expect(topic_read_btn).to_have_text("Mark all reviewed")
    with page.expect_response("**/api/reviewed") as resp:
        act(topic_read_btn)
    assert resp.value.ok
    expect(topic_read_btn).to_have_attribute("aria-pressed", "true")
    expect(topic_read_btn).to_have_text("✓ Reviewed")
    expect(page.locator("#ovReviewedText")).to_contain_text("4 / 4 files")
    with page.expect_response("**/api/reviewed") as resp:
        act(topic_read_btn)
    assert resp.value.ok
    expect(topic_read_btn).to_have_attribute("aria-pressed", "false")
    expect(page.locator("#ovReviewedText")).to_contain_text("0 / 4 files")

    # Overview dual-column metadata rail, View tabs (Overview | Diff), and Copy Link button
    expect(page.locator('#viewSwitch button[data-view="outline"]')).to_have_text("Overview")
    expect(page.locator('#viewSwitch button[data-view="files"]')).to_have_text("Diff")
    expect(page.locator("#prActions button", has_text="Approve")).to_have_count(0)
    expect(page.locator("#ovStatusValue")).to_contain_text("Local review")
    expect(page.locator(".ov-activity")).to_contain_text("补充使用说明")
    act(page.locator("#copyLinkBtn"))
    expect(page.locator("#toast")).to_contain_text("Link copied")
    page.screenshot(path=folder / "overview.png")

    # Double-click inline code word in Overview must NOT flash-open composer or eat selection
    if not mobile:
        page.locator('[data-comment-item="guide"] .item-text code').dblclick()
        page.wait_for_timeout(260)
        expect(page.locator(".composer")).to_have_count(0)
        sel_text = page.evaluate("() => (getSelection()?.toString() || '').trim()")
        assert len(sel_text) > 0, f"Expected non-empty selection after double-click, got {sel_text!r}"
        page.evaluate("() => getSelection()?.removeAllRanges()")

    expect(page.locator("[data-comment-item][title]")).to_have_count(0)
    # Add outline item comment
    if not mobile:
        page.locator('[data-comment-item="guide"]').focus()
        page.keyboard.press("Enter")
    else:
        act(page.locator('[data-comment-item="guide"]'))
    page.locator(".composer textarea").fill("说明很清楚。")
    act(page.locator('.composer [type="submit"]'))
    expect(page.locator(".inline-thread")).to_contain_text("说明很清楚。")
    assert len(cli()) == 1

    # Jump to files view: Linear-style multi-file vertical Diff stream renders ALL 4 files at once!
    act(page.locator('.file-chip[data-jump-file="docs/使用说明.md"]'))
    expect(page.locator("#fileStream .file-card")).to_have_count(4)
    doc_card = card_loc(page, "docs/使用说明.md")
    ex_card = card_loc(page, "example.txt")
    alpha_card = card_loc(page, "skills/alpha/SKILL.md")
    expect(doc_card.locator(".diff-body")).to_contain_text("第 44 行的说明")
    expect(ex_card.locator(".diff-body")).to_contain_text("示例内容")
    expect(alpha_card.locator(".diff-body")).to_contain_text("Alpha Skill")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert_english_chrome(page)
    page.screenshot(path=folder / "stream-diff.png")
    wrap = page.get_by_role("button", name="Wrap lines")
    expect(wrap).to_have_attribute("aria-pressed", "true")
    diff = ex_card.locator(".diff-body")
    gaps = diff.evaluate(
        """el => {
            const body = el.getBoundingClientRect()
            const rows = el.querySelectorAll('.dline.add')
            return [rows[0].getBoundingClientRect().top - body.top,
                    body.bottom - rows[rows.length - 1].getBoundingClientRect().bottom]
        }"""
    )
    assert gaps == [0, 0], f"Unexpected space above and below added lines: {gaps}"
    assert diff.evaluate("el => el.scrollWidth <= el.clientWidth")
    act(wrap)
    expect(wrap).to_have_attribute("aria-pressed", "false")
    assert diff.evaluate("el => el.scrollWidth > el.clientWidth")
    act(wrap)
    assert diff.evaluate("el => el.scrollWidth <= el.clientWidth")

    # Mobile mode button label must match aria-pressed and .file-head is static (no 3-layer sticky stack)
    if mobile:
        mmode = page.locator("#mMode")
        expect(mmode).to_have_text("Source")
        expect(mmode).to_have_attribute("aria-pressed", "false")
        head_pos = doc_card.locator(".file-head").evaluate("el => getComputedStyle(el).position")
        assert head_pos == "static", f"Expected static .file-head on mobile, got {head_pos}"

    # Clicking or double-clicking diff code body must NEVER open composer (only gutter 💬 button triggers comments)
    if not mobile:
        ex_card.locator(".diff-body .dline.add .code").first.click()
        expect(page.locator(".composer")).to_have_count(0)
        ex_card.locator(".diff-body .dline.add .code").first.dblclick()
        expect(page.locator(".composer")).to_have_count(0)

    # Toggle Preview on docs/使用说明.md via hover-only Markdown preview toggle (or mobile #mMode)
    if mobile:
        act(page.locator("#mMode"))
        expect(page.locator("#mMode")).to_have_text("Preview")
        expect(page.locator("#mMode")).to_have_attribute("aria-pressed", "true")
    else:
        # Non-Markdown cards must NOT render .float-mode-pill; .md tools are hidden until hover
        expect(ex_card.locator(".float-mode-pill")).to_have_count(0)
        page.mouse.move(10, 10)
        page.wait_for_timeout(200)
        default_float = doc_card.locator(".card-float-tools").evaluate(
            "el => ({ opacity: getComputedStyle(el).opacity, pe: getComputedStyle(el).pointerEvents })"
        )
        assert default_float == {"opacity": "0", "pe": "none"}, default_float
        doc_card.hover()
        page.wait_for_timeout(200)
        hover_float = doc_card.locator(".card-float-tools").evaluate(
            "el => ({ opacity: getComputedStyle(el).opacity, pe: getComputedStyle(el).pointerEvents })"
        )
        assert hover_float == {"opacity": "1", "pe": "auto"}, hover_float
        act(doc_card.locator('.float-mode-pill button[data-set-mode="preview"]'))
    expect(doc_card.locator(".md-body h1")).to_have_text("使用说明")
    expect(doc_card.locator(".md-body .table-wrap table")).to_have_count(1)
    table_style = doc_card.locator(".md-body td:first-child code").first.evaluate(
        "el => { const cs = getComputedStyle(el); const wrap = el.closest('.table-wrap'); return { whiteSpace: cs.whiteSpace, overflowWrap: cs.overflowWrap, wordBreak: cs.wordBreak, wrapOverflowX: wrap ? getComputedStyle(wrap).overflowX : '' } }"
    )
    assert table_style["whiteSpace"] == "normal", f"Expected normal white-space on td code, got {table_style}"
    assert table_style["overflowWrap"] == "normal", f"Expected normal overflow-wrap on td code, got {table_style}"
    assert table_style["wrapOverflowX"] == "auto", f"Expected auto overflow-x on .table-wrap, got {table_style}"
    link_deco = doc_card.locator('.md-body a[href^="https://"]').evaluate(
        "el => getComputedStyle(el).textDecorationLine"
    )
    assert "underline" in link_deco
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.screenshot(path=folder / "stream-md.png")

    # Internal #anchor click must NOT be obscured by sticky topbar + sticky .file-head!
    act(doc_card.locator(".md-body a", has_text="跳转参数章节"))
    page.wait_for_timeout(350)
    anchor_check = doc_card.evaluate(
        """card => {
          const h2 = [...card.querySelectorAll('.md-body h2')].find(el => el.textContent.includes('参数说明'))
          const head = card.querySelector('.file-head')
          return {
            h2Top: h2 ? h2.getBoundingClientRect().top : -1,
            headBottom: head ? head.getBoundingClientRect().bottom : 0,
          }
        }"""
    )
    assert anchor_check["h2Top"] >= anchor_check["headBottom"] - 1, f"Heading obscured by sticky head: {anchor_check}"

    # Cross-file Markdown link with #anchor -> navigates to skills/alpha/SKILL.md in full mode & scrolls to #details!
    act(doc_card.locator(".md-body a", has_text="Alpha 详情"))
    expect(alpha_card.locator(".md-body h2")).to_have_text("details")
    page.wait_for_timeout(350)
    cross_anchor = alpha_card.evaluate(
        """card => {
          const h2 = card.querySelector('.md-body h2')
          const head = card.querySelector('.file-head')
          return {
            h2Top: h2 ? h2.getBoundingClientRect().top : -1,
            headBottom: head ? head.getBoundingClientRect().bottom : 0,
            inView: h2 ? h2.getBoundingClientRect().top < window.innerHeight : false,
          }
        }"""
    )
    assert cross_anchor["inView"] and cross_anchor["h2Top"] >= cross_anchor["headBottom"] - 1, cross_anchor

    # Switch docs/使用说明.md back to Source mode
    if mobile:
        act(page.locator("#mPick"))
        act(page.locator('#mDrawer .tree-file[data-open-file="docs/使用说明.md"]'))
        act(page.locator("#mMode"))
        expect(page.locator("#mMode")).to_have_text("Source")
    else:
        doc_card.hover()
        act(doc_card.locator('.float-mode-pill button[data-set-mode="diff"]'))
    expect(doc_card.locator(".diff-body")).to_contain_text("使用说明")

    # Add line comment on example.txt (range mode -> c.base set; will become stale in c3)
    if mobile:
        act(page.locator("#mPick"))
        act(page.locator('#mDrawer .tree-file[data-open-file="example.txt"]'))
        for second_finger in (0, 5):
            drag_touch_gutter(page, ex_card, second_finger)
            expect(page.locator(".composer, .draft-range, .in-range")).to_have_count(0)
        drag_touch_gutter(page, ex_card)
        expect(ex_card.locator(".composer")).to_contain_text("2 lines")
        expect(ex_card.locator('.composer [type="submit"]')).to_be_in_viewport()
        page.screenshot(path=folder / "diff-range-comment.png")
    else:
        act(ex_card.locator(".lno").first)
    # IME composing Escape must NOT close the composer
    ex_card.locator(".composer textarea").evaluate(
        "el => el.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', isComposing: true, bubbles: true, cancelable: true }))"
    )
    expect(ex_card.locator(".composer")).to_have_count(1)
    ex_card.locator(".composer textarea").fill("示例行需要补充边界说明。")
    act(ex_card.locator('.composer [type="submit"]'))
    expect(ex_card.locator(".diff-body .inline-thread")).to_contain_text("示例行需要补充边界说明。")
    if mobile:
        note = next(c for c in cli() if c["body"] == "示例行需要补充边界说明。")
        assert (note["source_line"], note["source_end"]) == (1, 2), note
        # Mobile persistent bottom Leave a reply... bar must NOT overflow .inline-thread boundaries
        reply_bar = ex_card.locator(".diff-body .inline-thread .c-reply-bar").first
        expect(reply_bar).to_be_visible()
        reply_bounds = ex_card.locator(".diff-body .inline-thread").first.evaluate(
            """thread => {
              const bar = thread.querySelector('.c-reply-bar')
              const tr = thread.getBoundingClientRect()
              const br = bar ? bar.getBoundingClientRect() : null
              return { threadRight: tr.right, threadLeft: tr.left, barRight: br ? br.right : 9999, barLeft: br ? br.left : -9999 }
            }"""
        )
        assert reply_bounds["barRight"] <= reply_bounds["threadRight"] + 0.5, f"Mobile reply bar overflows thread: {reply_bounds}"
        assert reply_bounds["barLeft"] >= reply_bounds["threadLeft"] - 0.5, f"Mobile reply bar clips left: {reply_bounds}"

    # Add line comment on docs/使用说明.md (untouched in c3 -> stays inline)
    act(doc_card.locator(".lno").first)
    doc_card.locator(".composer textarea").fill("行内意见。")
    act(doc_card.locator('.composer [type="submit"]'))
    expect(doc_card.locator(".diff-body .inline-thread")).to_contain_text("行内意见。")

    # Mark docs/使用说明.md read -> auto-collapses to compact single-line header!
    with page.expect_response("**/api/reviewed") as resp:
        act(doc_card.locator('[data-card-read="docs/使用说明.md"]'))
    assert resp.value.ok
    expect(doc_card).to_have_class(re.compile(r"\bis-collapsed\b"))
    expect(doc_card.locator(".file-body")).to_be_hidden()
    expect(doc_card.locator(".card-float-tools")).to_be_hidden()
    page.screenshot(path=folder / "stream-collapsed.png")

    # Clicking collapsed header re-expands it cleanly
    act(doc_card.locator('[data-toggle-card="docs/使用说明.md"]'))
    expect(doc_card).not_to_have_class(re.compile(r"\bis-collapsed\b"))
    expect(doc_card.locator(".diff-body")).to_be_visible()

    # Reload without ?file= on docs/使用说明.md -> read file defaults to collapsed AND sends 0 range requests for it!
    range_reqs = []
    page.on("request", lambda r: range_reqs.append(r.url) if "/api/range?" in r.url else None)
    page.goto(url + "?view=files")
    expect(card_loc(page, "docs/使用说明.md")).to_have_class(re.compile(r"\bis-collapsed\b"))
    expect(card_loc(page, "example.txt")).not_to_have_class(re.compile(r"\bis-collapsed\b"))
    expect(card_loc(page, "example.txt").locator(".diff-body")).to_contain_text("示例内容")
    assert not any("%E4%BD%BF%E7%94%A8%E8%AF%B4%E6%98%8E" in u for u in range_reqs), range_reqs

    # Clicking collapsed read file in sidebar (or mobile drawer) auto-expands, loads, and highlights it!
    if mobile:
        act(page.locator("#mPick"))
        expect(page.locator("#mDrawer .m-drawer-title")).to_have_text("审阅使用说明")
        # Tap outside drawer -> closes drawer without opening composer
        page.touchscreen.tap(360, 790)
        expect(page.locator("#mDrawer")).to_be_hidden()
        expect(page.locator(".composer")).to_have_count(0)

        act(page.locator("#mPick"))
        act(page.locator('#mDrawer .tree-file[data-open-file="docs/使用说明.md"]'))
    else:
        act(page.locator('#sidebar .tree-file[data-open-file="docs/使用说明.md"]'))
        expect(page.locator('#sidebar .tree-file[data-open-file="docs/使用说明.md"]')).to_have_attribute("aria-current", "true")
    expect(card_loc(page, "docs/使用说明.md")).not_to_have_class(re.compile(r"\bis-collapsed\b"))
    expect(card_loc(page, "docs/使用说明.md").locator(".diff-body")).to_contain_text("行内意见。")
    assert "file=docs" in page.url

    # Deep-link reload with ?file=docs/使用说明.md stays expanded even though read!
    page.reload()
    expect(card_loc(page, "docs/使用说明.md")).not_to_have_class(re.compile(r"\bis-collapsed\b"))
    expect(card_loc(page, "docs/使用说明.md").locator(".diff-body")).to_contain_text("行内意见。")

    # Desktop: Files N collapse toggle + Filter files... + 2-line Commits popover & hover card + single-commit comment + r shortcut
    if not mobile:
        # Files N button collapses and restores file tree sidebar
        expect(page.locator("#filesTreeToggle")).to_contain_text("Files")
        expect(page.locator("#filesTreeToggle")).to_contain_text("4")
        act(page.locator("#filesTreeToggle"))
        expect(page.locator("#sidebar")).to_be_hidden()
        act(page.locator("#filesTreeToggle"))
        expect(page.locator("#sidebar")).to_be_visible()

        # Filter files... filters sidebar tree in real time and clears on Escape
        filter_inp = page.locator("#fileFilterInput")
        filter_inp.fill("alpha")
        expect(page.locator("#sidebarTree .tree-file")).to_have_count(1)
        expect(page.locator("#sidebarTree .tree-file").first).to_contain_text("SKILL.md")
        filter_inp.press("Escape")
        expect(page.locator("#sidebarTree .tree-file")).to_have_count(4)

        # Linear 2-line Commits popover + hover detail card
        act(page.locator("#scopeToggle"))
        expect(page.locator("#scopePop .scope-opt")).to_have_count(3)
        expect(page.locator("#scopePop .scope-all")).to_contain_text("All commits")
        expect(page.locator("#scopePop .scope-commit")).to_have_count(2)
        last_opt = page.locator(f'#scopePop [data-pick-commit="{last}"]')
        last_opt.hover()
        expect(page.locator("#commitHoverCard")).to_be_visible()
        expect(page.locator("#commitHoverCard")).to_contain_text(last[:7])
        expect(page.locator("#commitHoverCard")).to_contain_text("添加示例")
        page.screenshot(path=folder / "commits-popover.png")
        act(last_opt)
        expect(page.locator("#fileStream .file-card")).to_have_count(1)
        expect(card_loc(page, "example.txt").locator(".diff-body")).to_contain_text("示例内容")
        # Add a single-commit comment (!c.base) on example.txt
        act(card_loc(page, "example.txt").locator(".lno").nth(1))
        card_loc(page, "example.txt").locator(".composer textarea").fill("单提交批注内容。")
        act(card_loc(page, "example.txt").locator('.composer [type="submit"]'))
        expect(card_loc(page, "example.txt").locator(".diff-body .inline-thread")).to_contain_text("单提交批注内容。")

        # Clear single-commit scope -> merged range diff must NOT mount single-commit comment inline,
        # but surfaces it in .stale-banner with Commit <sha> so there is no ghost blue dot!
        act(page.locator("#scopeClear"))
        expect(page.locator("#scopeToggle")).to_contain_text("Commits")
        expect(page.locator("#scopeToggle")).to_contain_text("2")
        expect(card_loc(page, "example.txt").locator(".diff-body")).to_contain_text("示例行需要补充边界说明。")
        expect(card_loc(page, "example.txt").locator(".diff-body")).not_to_contain_text("单提交批注内容。")
        expect(card_loc(page, "example.txt").locator(".stale-banner")).to_contain_text("Commit comments (1)")
        act(card_loc(page, "example.txt").locator(".stale-banner summary"))
        expect(card_loc(page, "example.txt").locator(".stale-banner")).to_contain_text(f"Commit {last[:7]}")
        expect(card_loc(page, "example.txt").locator(".stale-banner")).to_contain_text("单提交批注内容。")

        # Inbox click on single-commit comment automatically switches to selectedCommit = last!
        act(page.locator("#inboxBtn"))
        single_card = page.locator(".inbox-card", has_text="单提交批注内容。")
        expect(single_card).to_have_count(1)
        act(single_card.locator(".inbox-loc"))
        expect(page.locator("#scopeToggle")).to_contain_text(last[:7])
        expect(card_loc(page, "example.txt").locator(".diff-body .inline-thread")).to_contain_text("单提交批注内容。")
        act(page.locator("#scopeClear"))

        # Press `r` on example.txt -> marks read, auto-collapses example.txt, and advances to next unread!
        act(page.locator('#sidebar .tree-file[data-open-file="example.txt"]'))
        with page.expect_response("**/api/reviewed") as resp:
            page.keyboard.press("r")
        assert resp.value.ok
        expect(card_loc(page, "example.txt")).to_have_class(re.compile(r"\bis-collapsed\b"))
        expect(page.locator('#sidebar .tree-file[aria-current="true"]')).not_to_have_attribute("data-open-file", "example.txt")
    else:
        # Mobile commit scope switch inside drawer
        act(page.locator("#mPick"))
        act(page.locator("#mDrawer .m-commits summary"))
        act(page.locator(f'#mDrawer [data-pick-commit="{last}"]'))
        expect(page.locator("#mScopeClear")).to_be_visible()
        expect(page.locator("#fileStream .file-card")).to_have_count(1)
        act(page.locator("#mScopeClear"))
        expect(page.locator("#mScopeClear")).to_be_hidden()

    # Cross-round check: commit c3 modifying ONLY example.txt; refresh via #refreshBtn
    (root / "example.txt").write_bytes("第一行新前缀\r\n示例内容修订版\r\n第二行\r\n".encode())
    git("add", "example.txt")
    git("commit", "-qm", "修订示例内容")
    cli("reply", "2", "--body", "已修订示例内容。")
    act(page.locator("#refreshBtn"))

    # Untouched docs/使用说明.md comment stays inline; modified example.txt moves outdated comment #2 into stale banner!
    if mobile:
        act(page.locator("#mPick"))
        act(page.locator('#mDrawer .tree-file[data-open-file="docs/使用说明.md"]'))
    else:
        act(page.locator('#sidebar .tree-file[data-open-file="docs/使用说明.md"]'))
    expect(card_loc(page, "docs/使用说明.md").locator(".diff-body .inline-thread")).to_contain_text("行内意见。")
    expect(card_loc(page, "example.txt").locator(".stale-banner")).to_contain_text("Outdated comments (1)")
    if not mobile:
        # example.txt was marked reviewed before c3 modified it -> shows Linear orange "Modified after review" pill & sidebar orange dot!
        expect(card_loc(page, "example.txt").locator(".stale-pill")).to_have_text("Modified after review")
        expect(page.locator('#sidebar .tree-file[data-open-file="example.txt"] .stale-dot')).to_be_visible()
        page.screenshot(path=folder / "modified-after-review.png")
        # Re-checking ☐ Reviewed clears "Modified after review" pill & orange dot and auto-collapses card
        with page.expect_response("**/api/reviewed") as rev_resp:
            act(card_loc(page, "example.txt").locator('[data-card-read="example.txt"]'))
        assert rev_resp.value.ok
        expect(card_loc(page, "example.txt")).to_have_class(re.compile(r"\bis-collapsed\b"))
        expect(card_loc(page, "example.txt").locator(".stale-pill")).to_have_count(0)
        expect(page.locator('#sidebar .tree-file[data-open-file="example.txt"] .stale-dot')).to_have_count(0)
    assert_english_chrome(page)

    # Switching from mid-Files to Comments must scroll to top (scrollY === 0)
    page.evaluate("() => window.scrollTo(0, 500)")
    assert page.evaluate("() => window.scrollY") >= 200
    # Inbox: Esc in reply composer stays in inbox; resolve + undo; delete
    act(page.locator("#inboxBtn"))
    assert page.evaluate("() => window.scrollY") == 0, "Expected scrollY === 0 after switching to Comments"
    assert_english_chrome(page)
    expected_open = 4 if not mobile else 3
    expect(page.locator(".inbox-card")).to_have_count(expected_open)
    expect(page.locator('.inbox-card[data-cid="2"]')).to_contain_text("Agent replied")
    expect(page.locator('.inbox-card[data-cid="2"]')).to_contain_text("Outdated")
    reply_inp = page.locator('.inbox-card[data-cid="1"] .c-reply-input')
    act(reply_inp)
    expect(reply_inp).to_be_focused()
    page.keyboard.press("Escape")
    expect(reply_inp).not_to_be_focused()
    expect(page.locator("#inboxBtn")).to_have_attribute("aria-pressed", "true")
    expect(page.locator(".inbox-card")).to_have_count(expected_open)

    card1 = page.locator('.inbox-card[data-cid="1"]')
    if not mobile:
        card1.hover()
    act(card1.locator('[data-resolve="1"]'))
    expect(page.locator(".inbox-card")).to_have_count(expected_open - 1)
    expect(page.locator("#toast .toast-act")).to_have_text("Undo")
    act(page.locator("#toast .toast-act"))
    expect(page.locator(".inbox-card")).to_have_count(expected_open)
    if not mobile:
        card1.hover()
    act(card1.locator('[data-resolve="1"]'))
    expect(page.locator(".inbox-card")).to_have_count(expected_open - 1)
    act(page.locator('#inboxSeg button[data-inbox="resolved"]'))
    expect(page.locator(".inbox-card")).to_have_count(1)
    res_card = page.locator('.inbox-card[data-cid="1"]')
    if not mobile:
        res_card.hover()
    act(res_card.locator('[data-thread-menu="1"]'))
    expect(page.locator("#floatingMenu")).to_be_visible()
    act(page.locator('#floatingMenu [data-delete="1"]'))
    expect(page.locator(".inbox-card")).to_have_count(0)


def _exercise_pr_bar_viewport(browser, url, folder, long_body, width, height, mobile):
    page = browser.new_page(viewport={"width": width, "height": height}, is_mobile=mobile, has_touch=mobile)
    page.set_default_timeout(6000)
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))

    pr_state = {
        "state": "OPEN",
        "isDraft": False,
        "author": "octocat",
        "url": "https://github.com/AtticusZeller/skills/pull/42",
        "baseRefName": "main",
        "headRefName": "feat/w8-ui",
        "mergeable": "MERGEABLE",
        "mergeStateStatus": "CLEAN",
        "reviewDecision": "REVIEW_REQUIRED",
    }
    merge_calls = []
    close_calls = []
    reopen_calls = []

    def build_state(orig):
        data = dict(orig)
        data["pr"] = 42
        data["items"] = []
        data["pr_body"] = long_body
        data["pr_meta"] = dict(pr_state)
        return data

    def handle_state(route):
        resp = route.fetch()
        if resp.status == 304:
            route.fulfill(response=resp)
            return
        route.fulfill(response=resp, json=build_state(resp.json()))

    merge_fail_once = {"done": mobile}

    def handle_merge(route):
        if not merge_fail_once["done"]:
            merge_fail_once["done"] = True
            route.fulfill(status=400, json={"error": "Merge blocked:\nCI checks pending"})
            return
        payload = route.request.post_data_json
        merge_calls.append(payload)
        pr_state["state"] = "MERGED"
        resp = page.request.get(url + "/api/state")
        route.fulfill(status=200, json=build_state(resp.json()))

    def handle_close(route):
        close_calls.append(route.request.post_data_json)
        pr_state["state"] = "CLOSED"
        resp = page.request.get(url + "/api/state")
        route.fulfill(status=200, json=build_state(resp.json()))

    def handle_reopen(route):
        reopen_calls.append(route.request.post_data_json)
        pr_state["state"] = "OPEN"
        resp = page.request.get(url + "/api/state")
        route.fulfill(status=200, json=build_state(resp.json()))

    page.route("**/api/state*", handle_state)
    page.route("**/api/pr/merge", handle_merge)
    page.route("**/api/pr/close", handle_close)
    page.route("**/api/pr/reopen", handle_reopen)

    page.goto(url)
    expect(page.locator("#prActions")).to_be_visible()
    expect(page.locator("#prActions button", has_text="Approve")).to_have_count(0)
    expect(page.locator("#prMergeTrigger")).to_have_text("Squash & Merge")
    expect(page.locator("#prGhBtn")).to_have_attribute("href", "https://github.com/AtticusZeller/skills/pull/42")
    assert page.locator("#prGhBtn").get_attribute("title") is None, "Redundant native title on #prGhBtn should be removed"
    expect(page.locator("#prGhBtn")).to_have_attribute("aria-label", "AtticusZeller/skills#42")
    expect(page.locator("#prPillWrap .pr-pill-tip")).to_have_text("AtticusZeller/skills#42")
    expect(page.locator("#prGhBtn")).to_contain_text("#42")
    if not mobile:
        expect(page.locator("#prGhBtn")).to_contain_text("skills#42")
        expect(page.locator("#ovStatusValue")).to_contain_text("Open")
        expect(page.locator(".ov-branch")).to_contain_text("main")
        expect(page.locator(".ov-branch")).to_contain_text("feat/w8-ui")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert_english_chrome(page)
    page.screenshot(path=folder / f"pr-bar-{width}.png")

    # PR pill click opens Linear dropdown menu (Open in GitHub, Copy branch name, Copy checkout command, Copy PR number...)
    page.locator("#prGhBtn").click()
    expect(page.locator("#prPillMenu")).to_be_visible()
    expect(page.locator("#prPillMenu")).to_contain_text("Open in GitHub")
    expect(page.locator("#prPillMenu")).to_contain_text("Copy GitHub URL")
    expect(page.locator("#prPillMenu")).to_contain_text("Copy branch name")
    expect(page.locator("#prPillMenu")).to_contain_text("Copy checkout command")
    expect(page.locator("#prPillMenu")).to_contain_text("Copy pull request number")
    expect(page.locator("#prPillMenu .m-arrow")).to_have_text("◂")
    expect(page.locator('#prPillMenu [data-pr-pill-act="copy-pr-repo-num"]')).to_contain_text("skills#42")
    if mobile:
        expect(page.locator('#prPillMenu [data-pr-pill-act="copy-pr-repo-num"]')).to_be_visible()
    else:
        page.screenshot(path=folder / f"w9c-pr-pill-menu-{width}.png")
    page.locator('#prPillMenu [data-pr-pill-act="copy-checkout"]').click()
    expect(page.locator("#prPillMenu")).to_have_count(0)
    expect(page.locator("#toast")).to_contain_text("Checkout command copied")
    # Reopen and verify Escape closes cleanly
    page.locator("#prGhBtn").click()
    expect(page.locator("#prPillMenu")).to_be_visible()
    page.keyboard.press("Escape")
    expect(page.locator("#prPillMenu")).to_have_count(0)

    # Overview PR description frameless block + expanded scroll restore + relative link jump with #anchor
    expect(page.locator("#prDescCard")).to_be_visible()
    expect(page.locator("#prDescClip")).to_have_class("pr-desc-clip is-collapsed")
    expect(page.locator("#prDescToggle")).to_have_text("Show more")
    page.locator("#prDescToggle").click()
    expect(page.locator("#prDescToggle")).to_have_text("Collapse")
    sections = page.locator("#prDescBody details")
    expect(sections).to_have_count(2)
    expect(page.locator("#prDescBody > p > code")).to_contain_text("<summary>例子</summary>")
    expect(page.locator("#prDescBody img, #prDescBody [onerror], #prDescBody [ontoggle]")).to_have_count(0)
    first, second = sections.first, sections.last
    expect(first.locator("summary")).to_have_text("方法和版本")
    expect(second.locator("summary")).to_have_text("结果")
    expect(first.locator("strong")).to_be_hidden()
    expect(second.locator("code")).to_be_hidden()
    first.locator("summary").click()
    expect(first.locator("strong")).to_be_visible()
    expect(first.locator("strong")).to_have_text("独立验证")
    expect(first.locator("pre code")).to_contain_text("<summary>示例</summary>")
    expect(second.locator("code")).to_be_hidden()
    page.screenshot(path=folder / f"pr-details-{width}.png")
    second.locator("summary").click()
    expect(second.locator("li code")).to_have_text("<details>")
    expect(first.locator("strong")).to_be_visible()
    first.locator("summary").click()
    expect(first.locator("strong")).to_be_hidden()
    expect(second.locator("code")).to_be_visible()
    second.locator("summary").click()
    expect(second.locator("code")).to_be_hidden()
    page.evaluate("() => window.scrollTo(0, 220)")
    saved_outline_y = page.evaluate("() => window.scrollY")
    if saved_outline_y >= 100:
        page.locator('#viewSwitch button[data-view="files"]').click()
        expect(page.locator("#fileStream .file-card").first).to_be_visible()
        page.locator('#viewSwitch button[data-view="outline"]').click()
        expect(page.locator("#prDescBody")).to_contain_text("Change detail item 17")
        page.wait_for_timeout(120)
        restored_y = page.evaluate("() => window.scrollY")
        assert abs(restored_y - saved_outline_y) <= 24, f"Expanded PR desc scroll jump: saved={saved_outline_y}, restored={restored_y}"
    # Click relative link inside PR description -> switches to Diff view & scrolls to #参数说明
    page.locator("#prDescBody a", has_text="参数说明").click()
    doc_card = card_loc(page, "docs/使用说明.md")
    expect(doc_card.locator(".md-body h2")).to_have_text("参数说明")

    # Close PR -> Closed -> Reopen PR -> Open (with outside-click dismissal without click-through)
    page.locator("#prMergeMenuBtn").click()
    expect(page.locator("#prMergePop")).to_be_visible()
    page.locator("#prCloseMenuBtn").click()
    expect(page.locator("#prCloseConfirmPop")).to_be_visible()
    assert len(close_calls) == 0
    page.locator("#prCloseConfirmBtn").click()
    expect(page.locator("#prReopenBtn")).to_be_visible()
    assert len(close_calls) == 1
    page.locator("#prReopenBtn").click()
    expect(page.locator("#prMergeTrigger")).to_be_visible()
    assert len(reopen_calls) == 1

    # Merge flow with mandatory 2-step confirmation
    page.locator("#prMergeMenuBtn").click()
    page.locator('[data-merge-method="rebase"]').click()
    page.locator('#prMergePop [data-delete-branch]').check()
    assert len(merge_calls) == 0
    page.locator("#prMergeNextBtn").click()
    expect(page.locator("#prMergeConfirmPop")).to_be_visible()
    expect(page.locator("#prMergeConfirmPop")).to_contain_text("Rebase & Merge")
    assert len(merge_calls) == 0
    page.screenshot(path=folder / f"pr-merge-confirm-{width}.png")
    if not mobile:
        # First merge attempt fails; error must persist across background focus/poll re-render
        page.locator("#prMergeConfirmBtn").click()
        expect(page.locator("#prMergeErr")).to_contain_text("CI checks pending")
        page.evaluate("() => window.dispatchEvent(new Event('focus'))")
        page.wait_for_timeout(150)
        expect(page.locator("#prMergeErr")).to_contain_text("CI checks pending")
    page.locator("#prMergeConfirmBtn").click()
    expect(page.locator("#prMergeTrigger")).to_have_count(0)
    expect(page.locator("#prActions button", has_text="Approve")).to_have_count(0)
    assert merge_calls == [{"method": "rebase", "delete_branch": True}]
    page.locator('#viewSwitch button[data-view="outline"]').click()
    expect(page.locator("#ovStatusValue")).to_contain_text("Merged")
    assert not errors, errors
    page.close()


def _exercise_archived_pr_viewport(browser, url, folder, width, height, mobile):
    page_arch = browser.new_page(viewport={"width": width, "height": height}, is_mobile=mobile, has_touch=mobile)
    page_arch.set_default_timeout(6000)
    arch_errors = []
    page_arch.on("pageerror", lambda e: arch_errors.append(str(e)))

    def inject_archived(route):
        resp = route.fetch()
        if resp.status == 304:
            route.fulfill(response=resp)
            return
        data = resp.json()
        data["pr"] = 44
        data["items"] = []
        data["pr_meta"] = {
            "state": "OPEN",
            "isDraft": False,
            "isArchived": True,
            "author": "octocat",
            "url": "https://github.com/org/archived-repo/pull/44",
            "baseRefName": "main",
            "headRefName": "feat/frozen",
        }
        route.fulfill(response=resp, json=data)

    page_arch.route("**/api/state*", inject_archived)
    page_arch.goto(url)
    expect(page_arch.locator("#prActions")).to_be_visible()
    expect(page_arch.locator("#heroArchivedPill")).to_be_visible()
    expect(page_arch.locator("#heroArchivedPill")).to_have_text("Archived")
    expect(page_arch.locator("#heroArchivedPill")).to_have_attribute("title", "Repository is archived (read-only)")
    archived_pill_count = page_arch.evaluate(
        "() => [...document.querySelectorAll('.pr-state-pill.archived')].filter(el => el.getBoundingClientRect().width > 0).length"
    )
    assert archived_pill_count == 1, f"Expected exactly 1 visible Archived pill, got {archived_pill_count}"
    expect(page_arch.locator("#prActions button", has_text="Approve")).to_have_count(0)
    expect(page_arch.locator("#prMergeTrigger")).to_have_count(0)
    expect(page_arch.locator("#prMergeMenuBtn")).to_have_count(0)
    expect(page_arch.locator("#prReopenBtn")).to_have_count(0)
    expect(page_arch.locator("#prGhBtn")).to_have_attribute("href", "https://github.com/org/archived-repo/pull/44")
    assert page_arch.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert_english_chrome(page_arch)
    page_arch.screenshot(path=folder / f"pr-archived-{width}.png")
    assert not arch_errors, arch_errors
    page_arch.close()


def exercise_pr_and_regressions(browser, url, folder):
    long_body = (
        "## Summary\n\n"
        "Implements Linear-style PR actions, [docs](https://example.com), "
        "and relative link to [参数说明](docs/使用说明.md#参数说明).\n\n"
        "<details>\n<summary>方法和版本</summary>\n\n"
        "**独立验证**\n\n```html\n<details>\n<summary>示例</summary>\n</details>\n```\n\n</details>\n\n"
        "<details> <summary>结果</summary>\n\n"
        "<details ontoggle=alert(1)><summary>原始标签</summary>\n\n</details>\n\n"
        "- 检查 `<details>` 和 <img src=x onerror=alert(1)>\n</details>\n\n"
        "示例：`\n<details><summary>例子</summary>\n示例正文\n</details>\n`\n\n"
        + "".join(f"- Change detail item {i} with extra explanation text.\n" for i in range(18))
    )

    # 1. Linear PR Action Bar (Merge 2-step confirm, Close/Reopen, zero Approve) + PR desc relative link + 1440 & 390 zero overflow
    for width, height, mobile in ((1440, 900, False), (390, 844, True)):
        _exercise_pr_bar_viewport(browser, url, folder, long_body, width, height, mobile)

    # 2. base_changed outdated comment with matching file commit must NOT mount inline!
    page_b2 = browser.new_page(viewport={"width": 1366, "height": 844})
    page_b2.set_default_timeout(6000)

    def inject_base_changed(route):
        resp = route.fetch()
        if resp.status == 304:
            route.fulfill(response=resp)
            return
        data = resp.json()
        data["reviewed"] = {"items": {}, "files": {}}
        file_ver = data["versions"]["files"]["docs/使用说明.md"]
        data["comments"] = [
            {
                "id": 99,
                "commit": file_ver,
                "base": "oldbase0000",
                "head": data["head"],
                "file": "docs/使用说明.md",
                "line": 5,
                "end_line": 5,
                "source_line": 1,
                "quote": "# 使用说明",
                "body": "基线变化后的过时批注",
                "created": "2026-01-01T00:00:00Z",
                "resolved": False,
                "replies": [],
                "outdated": True,
                "outdated_reason": "base_changed",
                "last_author": "user",
            }
        ]
        route.fulfill(response=resp, json=data)

    page_b2.route("**/api/state*", inject_base_changed)
    page_b2.goto(url + "?view=files")
    doc_card = card_loc(page_b2, "docs/使用说明.md")
    expect(doc_card.locator(".diff-body")).to_contain_text("使用说明")
    expect(doc_card.locator(".diff-body .inline-thread")).to_have_count(0)
    expect(doc_card.locator(".stale-banner")).to_contain_text("Outdated comments (1)")
    doc_card.locator(".stale-banner summary").click()
    expect(doc_card.locator(".stale-banner")).to_contain_text("基线变化后的过时批注")
    page_b2.close()

    # 3. HTTP 400 expected_item_version conflict MUST NOT silently retry!
    page_b3 = browser.new_page(viewport={"width": 1366, "height": 844})
    page_b3.set_default_timeout(6000)
    state_rev = {"n": 0}
    post_payloads = []

    def handle_conflict_state(route):
        resp = route.fetch()
        if resp.status == 304:
            route.fulfill(response=resp)
            return
        data = resp.json()
        data["pr_body"] = "## Summary\n\n发布前核对配置。"
        if state_rev["n"] >= 1:
            for it in data["items"]:
                if it["id"] == "guide":
                    it["text"] = "更新后的最新说明文案（需要用户先核对）。"
            data["versions"]["items"]["guide"] = "v2-updated-hash"
        route.fulfill(response=resp, json=data)

    def handle_conflict_post(route):
        payload = route.request.post_data_json
        post_payloads.append(payload)
        if "description_line" in payload:
            route.fulfill(status=400, json={"error": "This commit is no longer in the review."})
        elif len(post_payloads) == 1:
            state_rev["n"] = 1
            route.fulfill(status=400, json={"error": "item version mismatch"})
        else:
            route.fulfill(
                status=200,
                json={
                    "id": 201,
                    "item": payload["item"],
                    "commit": payload["commit"],
                    "file": "",
                    "body": payload["body"],
                    "created": "2026-01-01T00:00:00Z",
                    "resolved": False,
                    "replies": [],
                    "outdated": False,
                    "outdated_reason": None,
                    "last_author": "user",
                },
            )

    page_b3.route("**/api/state*", handle_conflict_state)
    page_b3.route("**/api/comments", handle_conflict_post)
    page_b3.goto(url)
    page_b3.locator('[data-comment-item="guide"]').click()
    page_b3.locator(".composer textarea").fill("我的核对反馈")
    page_b3.locator('.composer [type="submit"]').click()
    expect(page_b3.locator(".composer-err")).to_contain_text("Item updated above")
    expect(page_b3.locator('[data-item-id="guide"] .item-text')).to_contain_text("更新后的最新说明文案")
    assert len(post_payloads) == 1, f"Expected NO silent retry, got {len(post_payloads)} posts"
    expect(page_b3.locator(".composer textarea")).to_have_value("我的核对反馈")
    # Explicit second Save by user succeeds with refreshed expected_item_version
    page_b3.locator('.composer [type="submit"]').click()
    expect(page_b3.locator(".composer")).to_have_count(0)
    assert len(post_payloads) == 2 and post_payloads[1]["expected_item_version"] == "v2-updated-hash", post_payloads
    page_b3.locator("#prDescBody p").press("Space")
    page_b3.locator(".composer textarea").fill("提交失效时保留正文草稿")
    page_b3.locator('.composer [type="submit"]').click()
    expect(page_b3.locator(".composer-err")).to_have_text("This commit is no longer in the review.")
    expect(page_b3.locator(".composer textarea")).to_have_value("提交失效时保留正文草稿")
    assert len(post_payloads) == 3
    page_b3.close()

    # 4. pendingRender flushes on composer close even when subsequent polls return 304!
    page_pr = browser.new_page(viewport={"width": 1366, "height": 844})
    page_pr.set_default_timeout(6000)
    poll_stage = {"n": 0}

    def handle_pending_state(route):
        if poll_stage["n"] >= 2:
            route.fulfill(status=304)
            return
        resp = route.fetch()
        if resp.status == 304:
            route.fulfill(response=resp)
            return
        data = resp.json()
        if poll_stage["n"] == 0:
            route.fulfill(status=200, headers={"ETag": '"etag-1"'}, json=data)
        elif poll_stage["n"] == 1:
            poll_stage["n"] = 2
            data["comments"].append(
                {
                    "id": 303,
                    "item": "guide",
                    "commit": data["head"],
                    "file": "",
                    "body": "后台推送的新批注（防304吞掉）",
                    "created": "2026-01-01T00:00:00Z",
                    "resolved": False,
                    "replies": [],
                    "outdated": False,
                    "outdated_reason": None,
                    "last_author": "user",
                }
            )
            route.fulfill(status=200, headers={"ETag": '"etag-2"'}, json=data)
        else:
            route.fulfill(status=304)

    page_pr.route("**/api/state*", handle_pending_state)
    page_pr.goto(url)
    page_pr.locator('[data-comment-item="guide"]').click()
    expect(page_pr.locator(".composer")).to_have_count(1)
    poll_stage["n"] = 1
    page_pr.locator("#refreshBtn").click()
    # Composer stays open while background update is buffered
    expect(page_pr.locator(".composer")).to_have_count(1)
    # Close composer -> pendingRender immediately flushes the new comment without needing another 200!
    page_pr.keyboard.press("Escape")
    expect(page_pr.locator(".composer")).to_have_count(0)
    expect(page_pr.locator(".inline-thread")).to_contain_text("后台推送的新批注（防304吞掉）")
    page_pr.close()

    # 4b. Range diff comment HTTP 400 when data.base changed MUST NOT silently retry!
    page_rb = browser.new_page(viewport={"width": 1366, "height": 844})
    page_rb.set_default_timeout(6000)
    rb_stage = {"n": 0}
    rb_posts = []

    def handle_rb_state(route):
        resp = route.fetch()
        if resp.status == 304:
            route.fulfill(response=resp)
            return
        data = resp.json()
        data["reviewed"] = {"items": {}, "files": {}}
        if rb_stage["n"] >= 1:
            data["base"] = "newbase999999"
        route.fulfill(response=resp, json=data)

    def handle_rb_post(route):
        rb_posts.append(route.request.post_data_json)
        rb_stage["n"] = 1
        route.fulfill(status=400, json={"error": "base mismatch"})

    page_rb.route("**/api/state*", handle_rb_state)
    page_rb.route("**/api/comments", handle_rb_post)
    page_rb.goto(url + "?view=files")
    doc_c = card_loc(page_rb, "docs/使用说明.md")
    expect(doc_c.locator(".diff-body")).to_contain_text("使用说明")
    doc_c.locator(".lno").first.click()
    doc_c.locator(".composer textarea").fill("范围批注测试")
    doc_c.locator('.composer [type="submit"]').click()
    expect(doc_c.locator(".composer-err")).to_contain_text("Code base or file has changed")
    assert len(rb_posts) == 1, f"Expected NO silent retry on base change, got {len(rb_posts)}"
    page_rb.close()

    # 5. markReadAndNext (`r`) must NOT collapse/advance or toast 'All files reviewed' when /api/reviewed fails!
    page_rf = browser.new_page(viewport={"width": 1366, "height": 844})
    page_rf.set_default_timeout(6000)

    def clear_reviewed_state(route):
        resp = route.fetch()
        if resp.status == 304:
            route.fulfill(response=resp)
            return
        data = resp.json()
        data["reviewed"] = {"items": {}, "files": {}}
        route.fulfill(response=resp, json=data)

    page_rf.route("**/api/state*", clear_reviewed_state)
    page_rf.route("**/api/reviewed", lambda route: route.fulfill(status=500, json={"error": "disk full"}))
    page_rf.goto(url + "?view=files")
    first_file = page_rf.locator("#fileStream .file-card").first.get_attribute("data-file")
    page_rf.keyboard.press("r")
    expect(page_rf.locator("#toast")).to_contain_text("Failed to save review state")
    expect(page_rf.locator("#toast")).not_to_contain_text("All files reviewed")
    expect(card_loc(page_rf, first_file)).not_to_have_class(re.compile(r"\bis-collapsed\b"))
    page_rf.unroute_all(behavior="ignoreErrors")
    page_rf.close()

    # 6. Topic-less PR without pr_body on mobile -> #inboxBtn stays right-aligned, Overview/Diff tabs remain accessible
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
    expect(page2.locator("#viewSwitch")).to_be_visible()
    box = page2.locator("#inboxBtn").bounding_box()
    assert box and box["x"] > 260, f"inboxBtn drifted left: {box}"
    assert page2.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page2.close()

    # 7. Archived repository read-only PR UI (desktop & mobile) + READ permission + 400 archived recovery
    for width, height, mobile in ((1440, 900, False), (390, 844, True)):
        _exercise_archived_pr_viewport(browser, url, folder, width, height, mobile)

    # 7b. viewerPermission READ hides Merge/Close/Reopen and shows single Read-only pill;
    #     WRITE PR hitting 400 archived error on merge closes popover, refreshes into Archived UI, and shows toast
    page_perm = browser.new_page(viewport={"width": 1366, "height": 844})
    page_perm.set_default_timeout(6000)
    perm_state = {"archived": False, "perm": "READ"}

    def handle_perm_state(route):
        resp = route.fetch()
        if resp.status == 304:
            route.fulfill(response=resp)
            return
        data = resp.json()
        data["pr"] = 45
        data["items"] = []
        data["pr_meta"] = {
            "state": "OPEN",
            "isDraft": False,
            "isArchived": perm_state["archived"],
            "viewerPermission": perm_state["perm"],
            "author": "octocat",
            "url": "https://github.com/org/readonly-repo/pull/45",
            "baseRefName": "main",
            "headRefName": "feat/read",
        }
        route.fulfill(response=resp, json=data)

    def handle_archived_merge_err(route):
        perm_state["archived"] = True
        route.fulfill(status=400, json={"error": "Repository is archived and read-only"})

    page_perm.route("**/api/state*", handle_perm_state)
    page_perm.route("**/api/pr/merge", handle_archived_merge_err)
    page_perm.goto(url)
    expect(page_perm.locator("#prActions button", has_text="Approve")).to_have_count(0)
    expect(page_perm.locator("#prMergeTrigger")).to_have_count(0)
    expect(page_perm.locator("#heroReadonlyPill")).to_be_visible()
    expect(page_perm.locator("#heroReadonlyPill")).to_have_text("Read-only")
    expect(page_perm.locator("#prGhBtn")).to_be_visible()

    # Flip to WRITE, refresh, attempt merge -> 400 archived -> transitions cleanly to single Archived pill
    perm_state["perm"] = "WRITE"
    page_perm.locator("#refreshBtn").click()
    expect(page_perm.locator("#prMergeTrigger")).to_be_visible()
    page_perm.locator("#prMergeTrigger").click()
    expect(page_perm.locator("#prMergeConfirmPop")).to_be_visible()
    page_perm.locator("#prMergeConfirmBtn").click()
    expect(page_perm.locator("#prMergeConfirmPop")).to_have_count(0)
    expect(page_perm.locator("#heroArchivedPill")).to_have_text("Archived")
    expect(page_perm.locator("#heroReadonlyPill")).to_have_count(0)
    expect(page_perm.locator("#prMergeTrigger")).to_have_count(0)
    expect(page_perm.locator("#toast")).to_contain_text("archived")
    page_perm.close()

    # 8. >3000-line Full mode: .raw-chunk-row .rn and .rc share identical 20px line-height (zero drift)
    page_big = browser.new_page(viewport={"width": 1366, "height": 844})
    page_big.set_default_timeout(6000)
    big_content = "\n".join(f"line {i:04d}: payload content for 3500-line full mode alignment" for i in range(1, 3501))

    def handle_big_file(route):
        route.fulfill(status=200, json={"content": big_content, "binary": False, "deleted": False})

    page_big.route("**/api/file*", handle_big_file)
    page_big.goto(url + "?file=example.txt")
    ex_big = card_loc(page_big, "example.txt")
    expect(ex_big.locator(".diff-body")).to_contain_text("示例内容")
    expect(ex_big.locator(".float-mode-pill")).to_have_count(0)
    ex_big.locator("[data-file-menu]").click()
    page_big.locator('#floatingMenu [data-fmenu-mode="full"]').click()
    expect(ex_big.locator(".raw-chunk-row")).to_have_count(14)
    chunk_check = ex_big.evaluate(
        """card => {
          const rows = [...card.querySelectorAll('.raw-chunk-row')]
          const inspect = (row) => {
            const rn = row.querySelector('.rn')
            const rc = row.querySelector('.rc')
            return {
              rnLh: getComputedStyle(rn).lineHeight,
              rcLh: getComputedStyle(rc).lineHeight,
              rnH: rn.getBoundingClientRect().height,
              rcH: rc.getBoundingClientRect().height,
            }
          }
          return { first: inspect(rows[0]), last: inspect(rows[rows.length - 1]) }
        }"""
    )
    for k in ("first", "last"):
        c = chunk_check[k]
        assert c["rnLh"] == "20px" and c["rcLh"] == "20px", f"Line-height mismatch in {k} chunk: {chunk_check}"
        assert abs(c["rnH"] - c["rcH"]) < 1.0, f"Height drift in {k} chunk: {chunk_check}"
    page_big.close()


def exercise_lazy_inbox_jump(browser, folder):
    """Regression: >5 files (7 tall files) lazyObserver hydration must NOT shift target row out of viewport or steal sidebar highlight."""
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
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
        for idx in range(1, 8):
            lines = "".join(f"file {idx:02d} line {n:02d}: payload content for lazy scroll test\n" for n in range(1, 65))
            (root / f"f{idx:02d}.txt").write_text(lines, encoding="utf-8")
        git("add", ".")
        git("commit", "-qm", "add 7 tall files")

        cli = [sys.executable, SKILL / "scripts/review.py", "--review", "lazy"]
        run(*cli, "init", "--base", "main", "--head", "topic", "--title", "Lazy 7-file PR")
        with sp.Popen([*cli, "serve", "--port", "0"], cwd=root, env=env, stdout=sp.PIPE, text=True) as server:
            try:
                url = server.stdout.readline().strip()
                page = browser.new_page(viewport={"width": 1366, "height": 844})
                page.set_default_timeout(6000)
                errors = []
                page.on("pageerror", lambda e: errors.append(str(e)))
                page.on(
                    "response",
                    lambda r: errors.append([r.status, r.url]) if _is_unexpected_http_error(r) else None,
                )

                # Create a real line comment on f07.txt (line ~30) via UI
                page.goto(url + "?file=f07.txt")
                f7 = card_loc(page, "f07.txt")
                expect(f7.locator(".diff-body")).to_contain_text("file 07 line 30")
                target_lno = f7.locator('.dline[data-num="30"] .lno')
                target_lno.click()
                f7.locator(".composer textarea").fill("Verify lazy jump lands cleanly on f07 line 30.")
                f7.locator('.composer [type="submit"]').click()
                expect(f7.locator(".diff-body .inline-thread")).to_contain_text("Verify lazy jump lands cleanly on f07 line 30.")

                page.close()

                # Fresh browser context directly into Comments inbox (zero HTTP cache for f01..f07!)
                ctx = browser.new_context(viewport={"width": 1366, "height": 844})
                page = ctx.new_page()
                page.set_default_timeout(6000)
                page.on("pageerror", lambda e: errors.append(str(e)))
                page.on(
                    "response",
                    lambda r: errors.append([r.status, r.url]) if _is_unexpected_http_error(r) else None,
                )
                range_reqs = []
                batch_reqs = []
                batch_ok = []
                page.on("request", lambda r: range_reqs.append(r.url) if "/api/range?" in r.url else None)
                page.on("request", lambda r: batch_reqs.append(r.url) if "/api/diffs?" in r.url else None)
                page.on(
                    "response",
                    lambda r: batch_ok.append(r.url) if "/api/diffs?" in r.url and r.status == 200 else None,
                )

                page.goto(url + "?panel=comments")
                expect(page.locator(".inbox-card")).to_have_count(1)
                expect(page.locator(".inbox-card")).to_contain_text("f07.txt")
                assert not range_reqs and not batch_reqs, (range_reqs, batch_reqs)

                # Jump from inbox to f07.txt -> f06.txt lazy-hydrates above f07.txt; activeJumpPin keeps target row in view & sidebar locked
                page.locator(".inbox-card .inbox-loc").click()
                expect(card_loc(page, "f07.txt").locator(".diff-body .inline-thread")).to_be_visible()
                expect(card_loc(page, "f06.txt").locator(".diff-body")).to_contain_text("file 06 line 60")
                if batch_ok:
                    assert len(batch_ok) == 1 and not range_reqs, (batch_ok, range_reqs)
                else:
                    assert any("file=f06.txt" in u for u in range_reqs), f"Expected lazy fetch for f06.txt: {range_reqs}"
                    assert any("file=f07.txt" in u for u in range_reqs), f"Expected fetch for f07.txt: {range_reqs}"
                page.wait_for_timeout(1050)

                check = page.evaluate(
                    """() => {
                      const f7 = document.querySelector('#fileStream .file-card[data-file="f07.txt"]')
                      const row = f7?.querySelector('.dline[data-num="30"]')
                      const rect = row ? row.getBoundingClientRect() : null
                      const activeBtn = document.querySelector('#sidebar .tree-file[aria-current="true"]')
                      return {
                        top: rect ? rect.top : -9999,
                        bottom: rect ? rect.bottom : -9999,
                        innerHeight: window.innerHeight,
                        activeFile: activeBtn ? activeBtn.dataset.openFile : '',
                        overflow: document.documentElement.scrollWidth > window.innerWidth,
                        contentVisibility: f7 ? getComputedStyle(f7).contentVisibility : '',
                      }
                    }"""
                )
                assert 48 <= check["top"] and check["bottom"] <= check["innerHeight"], f"Target row shifted out of viewport: {check}"
                assert check["activeFile"] == "f07.txt", f"Sidebar highlight stolen after lazy load: {check}"
                assert check["contentVisibility"] == "auto", check
                assert not check["overflow"], check
                assert_english_chrome(page)
                page.screenshot(path=folder / "lazy-jump-f07.png")
                assert not errors, errors
                ctx.close()

                # Exercise mocked /api/diffs batch hydration, 0-network lazy scroll, and partial-omission fallback on 7-file PR
                _exercise_batch_diffs_seven_files(browser, url)

                # Verify pressing `r` 5 times consecutively on tall files never overshoots target card above header
                r_ctx = browser.new_context(viewport={"width": 1366, "height": 844})
                r_page = r_ctx.new_page()
                r_page.set_default_timeout(6000)
                r_errors = []
                r_page.on("pageerror", lambda e: r_errors.append(str(e)))
                r_page.goto(url + "?view=files")
                expect(card_loc(r_page, "f01.txt").locator(".diff-body")).to_contain_text("file 01 line 01")
                for idx in range(1, 6):
                    cur_name = f"f{idx:02d}.txt"
                    nxt_name = f"f{idx + 1:02d}.txt"
                    with r_page.expect_response("**/api/reviewed") as rev_resp:
                        r_page.keyboard.press("r")
                    assert rev_resp.value.ok
                    expect(card_loc(r_page, cur_name)).to_have_class(re.compile(r"\bis-collapsed\b"))
                    expect(card_loc(r_page, nxt_name).locator(".diff-body")).to_contain_text(f"file {idx + 1:02d} line 01")
                    r_page.wait_for_timeout(120)
                    r_pos = r_page.evaluate(
                        """name => {
                          const card = document.querySelector(`#fileStream .file-card[data-file="${name}"]`)
                          const rect = card ? card.getBoundingClientRect() : null
                          const active = document.querySelector('#sidebar .tree-file[aria-current="true"]')
                          return {
                            top: rect ? rect.top : -9999,
                            bottom: rect ? rect.bottom : -9999,
                            innerHeight: window.innerHeight,
                            activeFile: active ? active.dataset.openFile : '',
                            cardActive: card ? card.classList.contains('is-active') : false,
                          }
                        }""",
                        nxt_name,
                    )
                    assert 80 <= r_pos["top"] <= 116 and r_pos["top"] < r_pos["innerHeight"], (
                        f"Pressing r on {cur_name} overshot {nxt_name}: {r_pos}"
                    )
                    assert r_pos["activeFile"] == nxt_name and r_pos["cardActive"], (
                        f"Expected active focus on {nxt_name} after r: {r_pos}"
                    )
                assert not r_errors, r_errors
                r_ctx.close()
            finally:
                server.terminate()
                server.wait(timeout=10)


def _fetch_real_range_diffs(page, url):
    state = page.request.get(url + "/api/state").json()
    base = state["base"]
    head = state["head"]
    diffs = {}
    for path in state["stats"]:
        resp = page.request.get(f"{url}/api/range", params={"base": base, "head": head, "file": path})
        assert resp.ok, resp.status
        diffs[path] = resp.json()["diff"]
    return state, diffs


def _exercise_batch_diffs_seven_files(browser, url):
    # A. Full batch hit: 1 /api/diffs request warms all 7 files; lazy cards hydrate with 0 /api/range requests
    ctx = browser.new_context(viewport={"width": 1366, "height": 844})
    page = ctx.new_page()
    page.set_default_timeout(6000)
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    state, real_diffs = _fetch_real_range_diffs(page, url)

    batch_reqs = []
    range_reqs = []
    page.on("request", lambda r: range_reqs.append(r.url) if "/api/range?" in r.url else None)

    def handle_full_batch(route):
        batch_reqs.append(route.request.url)
        route.fulfill(
            status=200,
            json={"base": state["base"], "head": state["head"], "diffs": real_diffs},
        )

    page.route("**/api/diffs*", handle_full_batch)
    page.goto(url + "?view=files")
    for idx in range(1, 6):
        expect(card_loc(page, f"f{idx:02d}.txt").locator(".diff-body")).to_contain_text(f"file {idx:02d} line 01")
    assert len(batch_reqs) == 1, f"Expected exactly 1 batch /api/diffs request, got {batch_reqs}"
    assert not range_reqs, f"Expected 0 single-file /api/range requests on batch hit, got {range_reqs}"
    cv = card_loc(page, "f01.txt").evaluate("el => getComputedStyle(el).contentVisibility")
    assert cv == "auto", f"Expected content-visibility: auto, got {cv}"

    # Scroll / jump to lazy cards f06.txt and f07.txt -> 0 network requests, instant diffCache hit
    page.locator('#sidebar .tree-file[data-open-file="f06.txt"]').click()
    expect(card_loc(page, "f06.txt").locator(".diff-body")).to_contain_text("file 06 line 60")
    page.locator('#sidebar .tree-file[data-open-file="f07.txt"]').click()
    expect(card_loc(page, "f07.txt").locator(".diff-body")).to_contain_text("file 07 line 60")
    assert len(batch_reqs) == 1, batch_reqs
    assert not range_reqs, f"Expected 0 fallback /api/range requests after lazy scroll, got {range_reqs}"
    assert not errors, errors
    ctx.close()

    # B. Partial batch (oversized files omitted or null) -> eager hits use cache, omitted files fall back to /api/range
    ctx = browser.new_context(viewport={"width": 1366, "height": 844})
    page = ctx.new_page()
    page.set_default_timeout(6000)
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    partial_diffs = {f"f{idx:02d}.txt": real_diffs[f"f{idx:02d}.txt"] for idx in range(1, 6)}
    partial_diffs["f06.txt"] = None

    batch_reqs = []
    range_reqs = []
    page.on("request", lambda r: range_reqs.append(r.url) if "/api/range?" in r.url else None)

    def handle_partial_batch(route):
        batch_reqs.append(route.request.url)
        route.fulfill(
            status=200,
            json={"base": state["base"], "head": state["head"], "diffs": partial_diffs},
        )

    page.route("**/api/diffs*", handle_partial_batch)
    page.goto(url + "?view=files")
    expect(card_loc(page, "f05.txt").locator(".diff-body")).to_contain_text("file 05 line 01")
    assert len(batch_reqs) == 1, batch_reqs
    assert not range_reqs, range_reqs

    page.locator('#sidebar .tree-file[data-open-file="f06.txt"]').click()
    expect(card_loc(page, "f06.txt").locator(".diff-body")).to_contain_text("file 06 line 60")
    page.locator('#sidebar .tree-file[data-open-file="f07.txt"]').click()
    expect(card_loc(page, "f07.txt").locator(".diff-body")).to_contain_text("file 07 line 60")
    assert len(batch_reqs) == 1, f"Should not re-fetch /api/diffs on omitted files: {batch_reqs}"
    assert any("file=f06.txt" in u for u in range_reqs), range_reqs
    assert any("file=f07.txt" in u for u in range_reqs), range_reqs
    assert not any("file=f01.txt" in u for u in range_reqs), range_reqs
    assert not errors, errors
    ctx.close()


def exercise_batch_diffs_commit_and_fallback(browser, url, last):
    # C. Range + single-commit batch /api/diffs?commit=<sha>, plus zero-refetch when returning to cached range
    ctx = browser.new_context(viewport={"width": 1366, "height": 844})
    page = ctx.new_page()
    page.set_default_timeout(6000)
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    state, range_diffs = _fetch_real_range_diffs(page, url)
    commit_entry = next(c for c in state["commits"] if c["sha"] == last)
    commit_diffs = {}
    for path in commit_entry["files"]:
        resp = page.request.get(f"{url}/api/diff", params={"commit": last, "file": path})
        assert resp.ok, resp.status
        commit_diffs[path] = resp.json()["diff"]

    batch_reqs = []
    single_reqs = []
    page.on(
        "request",
        lambda r: single_reqs.append(r.url) if ("/api/range?" in r.url or "/api/diff?" in r.url) else None,
    )

    def handle_state_unread(route):
        resp = route.fetch()
        if resp.status == 304:
            route.fulfill(response=resp)
            return
        data = resp.json()
        data["reviewed"] = {"items": {}, "files": {}}
        route.fulfill(response=resp, json=data)

    def handle_batch(route):
        batch_reqs.append(route.request.url)
        qs = parse_qs(urlsplit(route.request.url).query)
        if "commit" in qs:
            route.fulfill(status=200, json={"commit": qs["commit"][0], "diffs": commit_diffs})
        else:
            route.fulfill(
                status=200,
                json={"base": state["base"], "head": state["head"], "diffs": range_diffs},
            )

    page.route("**/api/state*", handle_state_unread)
    page.route("**/api/diffs*", handle_batch)
    page.goto(url + "?view=files")
    expect(card_loc(page, "example.txt").locator(".diff-body")).to_contain_text("示例内容")
    assert len(batch_reqs) == 1 and "base=" in batch_reqs[0], batch_reqs
    assert not single_reqs, single_reqs

    page.locator("#scopeToggle").click()
    page.locator(f'#scopePop [data-pick-commit="{last}"]').click()
    expect(card_loc(page, "example.txt").locator(".diff-body")).to_contain_text("示例内容")
    assert len(batch_reqs) == 2 and f"commit={last}" in batch_reqs[1], batch_reqs
    assert not single_reqs, single_reqs

    # Back to All changes -> range diffCache is already warm (0 extra requests!)
    page.locator("#scopeClear").click()
    expect(card_loc(page, "docs/使用说明.md").locator(".diff-body")).to_contain_text("使用说明")
    assert len(batch_reqs) == 2, f"Expected cached range without re-fetching /api/diffs: {batch_reqs}"
    assert not single_reqs, single_reqs
    assert not errors, errors
    ctx.close()

    # D. 404 fallback: probes /api/diffs once, falls back cleanly to /api/range and /api/diff without retrying 404
    ctx = browser.new_context(viewport={"width": 1366, "height": 844})
    page = ctx.new_page()
    page.set_default_timeout(6000)
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    batch_reqs = []
    range_reqs = []
    diff_reqs = []
    page.on("request", lambda r: range_reqs.append(r.url) if "/api/range?" in r.url else None)
    page.on("request", lambda r: diff_reqs.append(r.url) if "/api/diff?" in r.url else None)

    def handle_state_unread_404(route):
        resp = route.fetch()
        if resp.status == 304:
            route.fulfill(response=resp)
            return
        data = resp.json()
        data["reviewed"] = {"items": {}, "files": {}}
        route.fulfill(response=resp, json=data)

    def handle_404(route):
        batch_reqs.append(route.request.url)
        route.fulfill(status=404, json={"error": "Not Found"})

    page.route("**/api/state*", handle_state_unread_404)
    page.route("**/api/diffs*", handle_404)
    page.goto(url + "?view=files")
    expect(card_loc(page, "example.txt").locator(".diff-body")).to_contain_text("示例内容")
    assert len(batch_reqs) == 1, batch_reqs
    assert any("file=example.txt" in u for u in range_reqs), range_reqs

    page.locator("#scopeToggle").click()
    page.locator(f'#scopePop [data-pick-commit="{last}"]').click()
    expect(card_loc(page, "example.txt").locator(".diff-body")).to_contain_text("示例内容")
    assert len(batch_reqs) == 1, f"Should not retry /api/diffs after 404: {batch_reqs}"
    assert any(f"commit={last}" in u for u in diff_reqs), diff_reqs
    assert not errors, errors
    ctx.close()




def exercise_hub_single_shell(browser, url, folder):
    """Verify Hub single-shell mode (#hubBoot): persistent left Reviews sidebar, zero-reload pushState PR switch, history lazy load, [ / focus toggle, search, popstate, and mobile list/drawer."""
    ctx = browser.new_context(viewport={"width": 1440, "height": 900})
    page = ctx.new_page()
    page.set_default_timeout(6000)
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))

    real_state, real_diffs = _fetch_real_range_diffs(page, url)
    open_snapshot = {
        "repositories": [
            {
                "name": "AtticusZeller/skills",
                "failed": False,
                "historyCount": 2,
                "local": {
                    "pr-144": {
                        "title": "feat(ui): Linear Reviews single-shell",
                        "pr": 144,
                        "topics": 1,
                        "notes": 2,
                        "awaiting_human": 1,
                        "awaiting_agent": 0,
                        "reviewed_files": 1,
                        "total_files": 4,
                        "updated_at": "2026-12-26T00:00:00Z",
                    }
                },
                "prs": [
                    {
                        "number": 144,
                        "title": "feat(ui): Linear Reviews single-shell",
                        "state": "OPEN",
                        "isDraft": False,
                        "updatedAt": "2026-12-26T04:00:00Z",
                        "additions": 53,
                        "deletions": 26,
                        "author": "AtticusZeller",
                    },
                    {
                        "number": 145,
                        "title": "fix(reader): pin jump alignment",
                        "state": "OPEN",
                        "isDraft": False,
                        "updatedAt": "2026-12-26T03:00:00Z",
                        "additions": 12,
                        "deletions": 4,
                        "author": "AtticusZeller",
                    },
                ],
            }
        ],
        "syncing": False,
        "scope": "open",
    }
    history_snapshot = {
        "repositories": [
            {
                "name": "AtticusZeller/skills",
                "failed": False,
                "historyCount": 2,
                "local": {},
                "prs": [
                    {
                        "number": 143,
                        "title": "docs(repo): align docs allowlist",
                        "state": "MERGED",
                        "isDraft": False,
                        "updatedAt": "2026-12-25T20:00:00Z",
                        "additions": 11,
                        "deletions": 2,
                        "changedFiles": 7,
                        "author": "AtticusZeller",
                    },
                    {
                        "number": 141,
                        "title": "fix(hub): cold merged status",
                        "state": "MERGED",
                        "isDraft": False,
                        "updatedAt": "2026-12-24T12:00:00Z",
                        "additions": 5,
                        "deletions": 2,
                        "changedFiles": 2,
                        "author": "AtticusZeller",
                    },
                    {
                        "number": 120,
                        "title": "chore(old): archived experiment",
                        "state": "CLOSED",
                        "isDraft": False,
                        "repoArchived": True,
                        "updatedAt": "2026-12-20T10:00:00Z",
                        "additions": 3,
                        "deletions": 1,
                        "author": "AtticusZeller",
                    },
                ],
            }
        ],
        "syncing": False,
        "scope": "history",
    }
    boot_payload = {"hub": True, "open": open_snapshot, "active": None}
    html_src = (SKILL / "assets/index.html").read_text(encoding="utf-8")
    assert "<!--HUB_BOOT-->" in html_src, "Missing <!--HUB_BOOT--> marker in assets/index.html"
    hub_html = html_src.replace(
        "<!--HUB_BOOT-->",
        f'<script id="hubBoot" type="application/json">{json.dumps(boot_payload, separators=(",", ":"))}</script>',
        1,
    )

    pr_titles = {
        144: "feat(ui): Linear Reviews single-shell",
        145: "fix(reader): pin jump alignment",
        143: "docs(repo): align docs allowlist",
        141: "fix(hub): cold merged status",
    }
    api_hits = []

    def make_pr_state(num):
        st = json.loads(json.dumps(real_state))
        st["pr"] = num
        st["title"] = pr_titles.get(num, f"PR #{num}")
        st["pr_body"] = (
            f"## Summary\n\nDetails for PR #{num}. Builds on skills#143 for docs alignment."
            if num == 144
            else f"## Summary\n\nDetails for PR #{num}."
        )
        st["pr_meta"] = {
            "state": None if num == 141 else ("MERGED" if num == 143 else "OPEN"),
            "isDraft": False,
            "author": "AtticusZeller",
            "url": f"https://github.com/AtticusZeller/skills/pull/{num}",
            "baseRefName": "main",
            "headRefName": f"feat/pr-{num}",
        }
        if num == 145:
            st["reviewed"] = {"items": {}, "files": {}}
            st["stale_files"] = {"docs/使用说明.md": st["commits"][0]["sha"]}
        return st

    def route_hub(route):
        u = urlsplit(route.request.url)
        if u.path == "/":
            route.fulfill(status=200, content_type="text/html; charset=utf-8", body=hub_html)
            return
        if u.path == "/api/pulls":
            qs = parse_qs(u.query)
            sc = qs.get("scope", ["open"])[0]
            route.fulfill(status=200, json=history_snapshot if sc == "history" else open_snapshot)
            return
        m = re.fullmatch(r"/r/AtticusZeller/skills/pr/(\d+)/api/(state|diffs)", u.path)
        if m:
            num, ep = int(m.group(1)), m.group(2)
            api_hits.append((num, ep))
            if ep == "state":
                route.fulfill(status=200, json=make_pr_state(num))
            else:
                route.fulfill(status=200, json={"base": real_state["base"], "head": real_state["head"], "diffs": real_diffs})
            return
        route.continue_()

    page.route("**/*", route_hub)
    page.goto(url + "/")

    # Desktop auto-selects first Open PR (#144), shows left Reviews sidebar with Open / Merged / collapsed Closed
    expect(page.locator("#hubSidebar")).to_be_visible()
    expect(page.locator("#prTitle")).to_have_text("feat(ui): Linear Reviews single-shell")
    expect(page.locator("#prGhBtn")).to_contain_text("skills#144")
    assert "/r/AtticusZeller/skills/pr/144/" in page.url
    expect(page.locator('head link[rel="manifest"]')).to_have_attribute("href", "/manifest.webmanifest")
    expect(page.locator('[data-hub-group="open"] .hub-pr-item')).to_have_count(2)
    expect(page.locator('[data-hub-group="merged"] .hub-pr-item')).to_have_count(2)
    expect(page.locator('[data-hub-group="closed"]')).to_have_class(re.compile(r"\bis-collapsed\b"))
    page.screenshot(path=folder / "hub-overview-1440.png")

    # Mark JS sentinel on window to prove PR switching performs ZERO full-page reloads!
    page.evaluate("() => { window.__hubNoReload = true }")

    # Click PR #145 in left sidebar -> instant pushState switch, no reload, fetches /r/.../pr/145/api/state + diffs!
    page.locator('.hub-pr-item[data-hub-pr="145"]').click()
    expect(page.locator("#prTitle")).to_have_text("fix(reader): pin jump alignment")
    expect(page.locator("#prGhBtn")).to_contain_text("skills#145")
    assert "/r/AtticusZeller/skills/pr/145/" in page.url
    assert page.evaluate("() => window.__hubNoReload === true"), "Switching PR triggered full page reload!"
    assert any(num == 145 and ep == "state" for num, ep in api_hits), api_hits
    assert any(num == 145 and ep == "diffs" for num, ep in api_hits), api_hits

    # Switch to Diff view on #145 -> verify stale_files Modified after review pill + orange dot & screenshot!
    page.locator('#viewSwitch button[data-view="files"]').click()
    expect(card_loc(page, "docs/使用说明.md").locator(".stale-pill")).to_have_text("Modified after review")
    expect(page.locator('#sidebar .tree-file[data-open-file="docs/使用说明.md"] .stale-dot')).to_be_visible()
    page.screenshot(path=folder / "hub-diff-1440.png")

    # Verify sleek hidden scrollbars on #hubSidebar and #sidebar (zero thick gray track)
    sb_scroll = page.evaluate(
        "() => ({ hub: getComputedStyle(document.querySelector('#hubSidebar')).scrollbarWidth, tree: getComputedStyle(document.querySelector('#sidebar')).scrollbarWidth })"
    )
    assert sb_scroll["hub"] == "none" and sb_scroll["tree"] == "none", sb_scroll

    # P0 Fix: Toggle full-width focus via ⤢ button expands #workspacePane to >= 95% viewport width; `[` restores 260px sidebar!
    before_sb = page.locator("#hubSidebar").bounding_box()
    before_ws = page.locator("#workspacePane").bounding_box()
    assert before_sb and 250 <= before_sb["width"] <= 270, f"Unexpected sidebar width before toggle: {before_sb}"
    assert before_ws and before_ws["width"] <= 1200, f"Unexpected workspace width before toggle: {before_ws}"
    page.locator("#focusToggleBtn").click()
    expect(page.locator("#hubSidebar")).to_be_hidden()
    collapsed_ws = page.locator("#workspacePane").bounding_box()
    assert collapsed_ws and collapsed_ws["width"] >= 1440 * 0.95, f"P0 grid collapse bug: workspace squished to {collapsed_ws}"
    page.screenshot(path=folder / "hub-collapsed-1440.png")
    page.keyboard.press("[")
    expect(page.locator("#hubSidebar")).to_be_visible()
    restored_sb = page.locator("#hubSidebar").bounding_box()
    assert restored_sb and 250 <= restored_sb["width"] <= 270, f"Sidebar failed to restore 260px: {restored_sb}"

    # Hub search via `/` shortcut filters across groups (including Closed/Archived) and clears via Esc
    page.keyboard.press("/")
    expect(page.locator("#hubSearchInput")).to_be_focused()
    page.locator("#hubSearchInput").fill("archived")
    expect(page.locator('[data-hub-group="closed"] .hub-pr-item')).to_have_count(1)
    expect(page.locator('[data-hub-group="closed"]')).to_contain_text("Archived")
    page.keyboard.press("Escape")
    expect(page.locator("#hubSearchInput")).to_have_value("")

    # popstate back returns from Diff -> Overview on #145, then back to #144, all with ZERO reload!
    page.go_back()
    expect(page.locator('#viewSwitch button[data-view="outline"]')).to_have_attribute("aria-pressed", "true")
    page.go_back()
    expect(page.locator("#prTitle")).to_have_text("feat(ui): Linear Reviews single-shell")
    assert "/r/AtticusZeller/skills/pr/144/" in page.url
    assert page.evaluate("() => window.__hubNoReload === true"), "popstate triggered full page reload!"

    # Overview PR ref pill for skills#143 + hover preview card + in-app zero-reload jump!
    pr_pill = page.locator('#prDescBody .pr-ref-pill[data-pr-num="143"]')
    expect(pr_pill).to_be_visible()
    expect(pr_pill).to_contain_text("docs(repo): align docs allowlist")
    pr_pill.hover()
    expect(page.locator("#prHoverCard")).to_be_visible()
    expect(page.locator("#prHoverCard")).to_contain_text("skills#143")
    expect(page.locator("#prHoverCard")).to_contain_text("Merged")
    expect(page.locator("#prHoverCard")).to_contain_text("7 files")
    page.screenshot(path=folder / "w9c-pr-hover-card.png")
    pr_pill.click()
    expect(page.locator("#prTitle")).to_have_text("docs(repo): align docs allowlist")
    assert "/r/AtticusZeller/skills/pr/143/" in page.url
    assert page.evaluate("() => window.__hubNoReload === true"), "PR ref pill click triggered full page reload!"

    # Cold-clicking uncached merged PR #141 (pr_meta.state == null) must show Merged via Hub catalog & hide #prActions
    page.locator('.hub-pr-item[data-hub-pr="141"]').click()
    expect(page.locator("#prTitle")).to_have_text("fix(hub): cold merged status")
    expect(page.locator("#ovStatusValue")).to_contain_text("Merged")
    expect(page.locator("#prActions")).to_be_hidden()
    expect(page.locator("#prMergeTrigger")).to_have_count(0)
    expect(page.locator("#heroReadonlyPill")).to_have_count(0)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert_english_chrome(page)
    assert not errors, errors
    ctx.close()

    # Mobile Hub mode (390x844): `/` shows full-screen Reviews list; tapping PR opens workspace; #hubMenuBtn opens drawer
    mctx = browser.new_context(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True)
    mpage = mctx.new_page()
    mpage.set_default_timeout(6000)
    merrors = []
    mpage.on("pageerror", lambda e: merrors.append(str(e)))
    mpage.route("**/*", route_hub)
    mpage.goto(url + "/")
    expect(mpage.locator("#hubSidebar")).to_be_visible()
    expect(mpage.locator("#workspacePane")).to_be_hidden()
    mpage.locator('.hub-pr-item[data-hub-pr="144"]').tap()
    expect(mpage.locator("#workspacePane")).to_be_visible()
    expect(mpage.locator('#viewSwitch button[data-view="outline"]')).to_have_attribute("aria-pressed", "true")
    expect(mpage.locator("#prTitle")).to_have_text("feat(ui): Linear Reviews single-shell")
    expect(mpage.locator("#prTitle")).to_be_hidden()
    expect(mpage.locator("#hubSidebar")).to_be_hidden()
    mpage.locator("#hubMenuBtn").tap()
    expect(mpage.locator("#hubSidebar")).to_be_visible()
    assert mpage.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert not merrors, merrors
    mctx.close()






def exercise_hub_pr_stacks_and_ready_group(browser, url, folder):
    """Verify Linear-style Ready to merge vs Open split, PR stacks (linear + branching + blocked),
    collapse/expand, search inside stacks, blocker badges, zero-reload child switch, and mobile layout."""
    ctx = browser.new_context(viewport={"width": 1440, "height": 900})
    page = ctx.new_page()
    page.set_default_timeout(6000)
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)

    raw_html = urllib.request.urlopen(url + "/").read().decode("utf-8")
    real_state = json.loads(urllib.request.urlopen(url + "/api/state").read().decode("utf-8"))
    real_diffs = json.loads(
        urllib.request.urlopen(
            f"{url}/api/diffs?base={urllib.parse.quote(real_state['base'])}&head={urllib.parse.quote(real_state['head'])}"
        )
        .read()
        .decode("utf-8")
    )["diffs"]

    open_payload = {
        "syncing": False,
        "scope": "open",
        "repositories": [
            {
                "name": "demo/skills",
                "failed": False,
                "historyCount": 0,
                "mergedCount": 0,
                "closedCount": 0,
                "local": {},
                "prs": [
                    {
                        "number": 10,
                        "title": "feat(ship-issue): standalone ready PR",
                        "state": "OPEN",
                        "isDraft": False,
                        "updatedAt": "2026-12-29T20:00:00Z",
                        "additions": 12,
                        "deletions": 2,
                        "changedFiles": 1,
                        "author": "alice",
                        "baseRefName": "main",
                        "headRefName": "feat/ship-issue",
                        "mergeable": "MERGEABLE",
                        "mergeStateStatus": "CLEAN",
                        "reviewDecision": None,
                    },
                    {
                        "number": 301,
                        "title": "docs(repo): conflicting PR in Open",
                        "state": "OPEN",
                        "isDraft": False,
                        "updatedAt": "2026-12-29T18:00:00Z",
                        "additions": 4,
                        "deletions": 1,
                        "changedFiles": 1,
                        "author": "alice",
                        "baseRefName": "main",
                        "headRefName": "docs/conflict",
                        "mergeable": "CONFLICTING",
                        "mergeStateStatus": "DIRTY",
                        "reviewDecision": None,
                    },
                    {
                        "number": 11,
                        "title": "feat(hooks): HAS_HOOKS ready PR",
                        "state": "OPEN",
                        "isDraft": False,
                        "updatedAt": "2026-12-29T19:45:00Z",
                        "additions": 6,
                        "deletions": 1,
                        "changedFiles": 1,
                        "author": "alice",
                        "baseRefName": "main",
                        "headRefName": "feat/hooks",
                        "isCrossRepository": False,
                        "mergeable": "MERGEABLE",
                        "mergeStateStatus": "HAS_HOOKS",
                        "reviewDecision": None,
                    },
                    {
                        "number": 302,
                        "title": "wip(core): standalone draft PR",
                        "state": "OPEN",
                        "isDraft": True,
                        "updatedAt": "2026-12-29T17:00:00Z",
                        "additions": 8,
                        "deletions": 0,
                        "changedFiles": 2,
                        "author": "alice",
                        "baseRefName": "main",
                        "headRefName": "wip/draft",
                        "isCrossRepository": False,
                        "mergeable": "MERGEABLE",
                        "mergeStateStatus": "DRAFT",
                        "reviewDecision": "CHANGES_REQUESTED",
                    },
                    {
                        "number": 303,
                        "title": "contrib(fork): main to main fork PR must not hijack",
                        "state": "OPEN",
                        "isDraft": True,
                        "updatedAt": "2026-12-29T20:10:00Z",
                        "additions": 3,
                        "deletions": 0,
                        "changedFiles": 1,
                        "author": "ext-fork",
                        "baseRefName": "main",
                        "headRefName": "main",
                        "isCrossRepository": True,
                        "mergeable": "MERGEABLE",
                        "mergeStateStatus": "DRAFT",
                        "reviewDecision": None,
                    },
                    {
                        "number": 304,
                        "title": "fix(ci): checks failing PR",
                        "state": "OPEN",
                        "isDraft": False,
                        "updatedAt": "2026-12-29T16:50:00Z",
                        "additions": 2,
                        "deletions": 1,
                        "changedFiles": 1,
                        "author": "alice",
                        "baseRefName": "main",
                        "headRefName": "fix/ci-unstable",
                        "isCrossRepository": False,
                        "mergeable": "MERGEABLE",
                        "mergeStateStatus": "UNSTABLE",
                        "reviewDecision": None,
                    },
                    {
                        "number": 305,
                        "title": "feat(review): review required PR",
                        "state": "OPEN",
                        "isDraft": False,
                        "updatedAt": "2026-12-29T16:40:00Z",
                        "additions": 2,
                        "deletions": 1,
                        "changedFiles": 1,
                        "author": "alice",
                        "baseRefName": "main",
                        "headRefName": "feat/needs-review",
                        "isCrossRepository": False,
                        "mergeable": "MERGEABLE",
                        "mergeStateStatus": "BLOCKED",
                        "reviewDecision": "REVIEW_REQUIRED",
                    },
                ],
            },
            {
                "name": "demo/rua",
                "failed": False,
                "historyCount": 0,
                "mergedCount": 0,
                "closedCount": 0,
                "local": {
                    "pr-202": {
                        "title": "feat(bench): middle stack PR",
                        "pr": 202,
                        "topics": 1,
                        "notes": 1,
                        "awaiting_human": 1,
                        "awaiting_agent": 0,
                        "reviewed_files": 0,
                        "total_files": 2,
                        "updated_at": 1700000000,
                    }
                },
                "prs": [
                    # Linear 3-PR stack whose root (#201) is CLEAN and top (#203) is Draft -> Ready to merge
                    {
                        "number": 203,
                        "title": "refactor(runner): top draft on ready stack",
                        "state": "OPEN",
                        "isDraft": True,
                        "updatedAt": "2026-12-29T19:30:00Z",
                        "additions": 20,
                        "deletions": 5,
                        "changedFiles": 2,
                        "author": "bob",
                        "baseRefName": "feat/bench",
                        "headRefName": "refactor/runner-top",
                        "mergeable": "MERGEABLE",
                        "mergeStateStatus": "CLEAN",
                        "reviewDecision": None,
                    },
                    {
                        "number": 202,
                        "title": "feat(bench): middle stack PR",
                        "state": "OPEN",
                        "isDraft": False,
                        "updatedAt": "2026-12-29T19:00:00Z",
                        "additions": 30,
                        "deletions": 4,
                        "changedFiles": 2,
                        "author": "bob",
                        "baseRefName": "feat/stage-c1",
                        "headRefName": "feat/bench",
                        "mergeable": "MERGEABLE",
                        "mergeStateStatus": "CLEAN",
                        "reviewDecision": None,
                    },
                    {
                        "number": 201,
                        "title": "Stage C1-C2 contact foundation",
                        "state": "OPEN",
                        "isDraft": False,
                        "updatedAt": "2026-12-28T10:00:00Z",
                        "additions": 50,
                        "deletions": 10,
                        "changedFiles": 4,
                        "author": "bob",
                        "baseRefName": "v3-stage-b",
                        "headRefName": "feat/stage-c1",
                        "mergeable": "MERGEABLE",
                        "mergeStateStatus": "CLEAN",
                        "reviewDecision": None,
                    },
                    # Branching 3-PR stack (#101 root <- #102 and #103 both target issue-101) -> Ready to merge
                    {
                        "number": 103,
                        "title": "feat(runner): sibling B on stage B",
                        "state": "OPEN",
                        "isDraft": False,
                        "updatedAt": "2026-12-28T15:00:00Z",
                        "additions": 15,
                        "deletions": 2,
                        "changedFiles": 1,
                        "author": "bob",
                        "baseRefName": "issue-101",
                        "headRefName": "issue-103",
                        "mergeable": "MERGEABLE",
                        "mergeStateStatus": "CLEAN",
                        "reviewDecision": None,
                    },
                    {
                        "number": 102,
                        "title": "feat(host): sibling A on stage B",
                        "state": "OPEN",
                        "isDraft": False,
                        "updatedAt": "2026-12-28T14:00:00Z",
                        "additions": 14,
                        "deletions": 1,
                        "changedFiles": 1,
                        "author": "bob",
                        "baseRefName": "issue-101",
                        "headRefName": "issue-102",
                        "mergeable": "MERGEABLE",
                        "mergeStateStatus": "CLEAN",
                        "reviewDecision": None,
                    },
                    {
                        "number": 101,
                        "title": "Stage B contact core",
                        "state": "OPEN",
                        "isDraft": False,
                        "updatedAt": "2026-12-28T12:00:00Z",
                        "additions": 40,
                        "deletions": 5,
                        "changedFiles": 3,
                        "author": "bob",
                        "baseRefName": "main",
                        "headRefName": "issue-101",
                        "mergeable": "MERGEABLE",
                        "mergeStateStatus": "CLEAN",
                        "reviewDecision": None,
                    },
                    # Blocked stack (#401 root has conflict -> whole stack in Open)
                    {
                        "number": 402,
                        "title": "feat(follow): child on conflicting root",
                        "state": "OPEN",
                        "isDraft": False,
                        "updatedAt": "2026-12-29T16:30:00Z",
                        "additions": 9,
                        "deletions": 1,
                        "changedFiles": 1,
                        "author": "bob",
                        "baseRefName": "feat/blocked-root",
                        "headRefName": "feat/blocked-child",
                        "mergeable": "MERGEABLE",
                        "mergeStateStatus": "CLEAN",
                        "reviewDecision": None,
                    },
                    {
                        "number": 401,
                        "title": "fix(base): conflicting stack root",
                        "state": "OPEN",
                        "isDraft": False,
                        "updatedAt": "2026-12-29T16:00:00Z",
                        "additions": 11,
                        "deletions": 3,
                        "changedFiles": 2,
                        "author": "bob",
                        "baseRefName": "main",
                        "headRefName": "feat/blocked-root",
                        "isCrossRepository": False,
                        "mergeable": "CONFLICTING",
                        "mergeStateStatus": "DIRTY",
                        "reviewDecision": None,
                    },
                    # Cross-repo fork PR sharing headRefName with stack #201 root must NOT hijack #202
                    {
                        "number": 209,
                        "title": "fork(collide): cross-repo headRefName collision",
                        "state": "OPEN",
                        "isDraft": True,
                        "updatedAt": "2026-12-29T20:05:00Z",
                        "additions": 1,
                        "deletions": 0,
                        "changedFiles": 1,
                        "author": "ext-fork",
                        "baseRefName": "main",
                        "headRefName": "feat/stage-c1",
                        "isCrossRepository": True,
                        "mergeable": "MERGEABLE",
                        "mergeStateStatus": "DRAFT",
                        "reviewDecision": None,
                    },
                    # Cyclic branches (#501 <-> #502) must stay safely in Open without hanging
                    {
                        "number": 502,
                        "title": "chore(cycle): branch B targeting A",
                        "state": "OPEN",
                        "isDraft": False,
                        "updatedAt": "2026-12-29T15:30:00Z",
                        "additions": 1,
                        "deletions": 0,
                        "changedFiles": 1,
                        "author": "bob",
                        "baseRefName": "cycle-a",
                        "headRefName": "cycle-b",
                        "isCrossRepository": False,
                        "mergeable": "MERGEABLE",
                        "mergeStateStatus": "CLEAN",
                        "reviewDecision": None,
                    },
                    {
                        "number": 501,
                        "title": "chore(cycle): branch A targeting B",
                        "state": "OPEN",
                        "isDraft": False,
                        "updatedAt": "2026-12-29T15:00:00Z",
                        "additions": 1,
                        "deletions": 0,
                        "changedFiles": 1,
                        "author": "bob",
                        "baseRefName": "cycle-b",
                        "headRefName": "cycle-a",
                        "isCrossRepository": False,
                        "mergeable": "MERGEABLE",
                        "mergeStateStatus": "CLEAN",
                        "reviewDecision": None,
                    },
                ],
            },
        ],
    }
    history_payload = {
        "syncing": False,
        "scope": "history",
        "repositories": [
            {"name": r["name"], "failed": False, "historyCount": 0, "mergedCount": 0, "closedCount": 0, "local": {}, "prs": []}
            for r in open_payload["repositories"]
        ],
    }
    prs_by_key = {
        (repo["name"], pr["number"]): pr
        for repo in open_payload["repositories"]
        for pr in repo["prs"]
    }

    def shell_html(active=None):
        boot = json.dumps({"hub": True, "open": open_payload, "active": active}, separators=(",", ":")).replace(
            "<", "\u003c"
        )
        return raw_html.replace("<!--HUB_BOOT-->", f'<script id="hubBoot" type="application/json">{boot}</script>', 1)

    state_overrides = {}
    open_pulls_304 = {"enabled": False}

    def make_state(repo_name, num):
        pr = {**prs_by_key[(repo_name, num)], **state_overrides.get((repo_name, num), {})}
        st = copy.deepcopy(real_state)
        st["title"] = pr["title"]
        st["pr"] = num
        st["github"] = repo_name
        st["pr_meta"] = {
            "state": pr["state"],
            "isDraft": pr["isDraft"],
            "url": f"https://github.com/{repo_name}/pull/{num}",
            "author": pr["author"],
            "baseRefName": pr["baseRefName"],
            "headRefName": pr["headRefName"],
            "isCrossRepository": pr.get("isCrossRepository", False),
            "mergeable": pr["mergeable"],
            "mergeStateStatus": pr["mergeStateStatus"],
            "reviewDecision": pr["reviewDecision"],
            "isArchived": False,
            "viewerPermission": "ADMIN",
        }
        return st

    def route_stacks(route):
        parsed = urllib.parse.urlparse(route.request.url)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)
        if path == "/":
            route.fulfill(status=200, content_type="text/html; charset=utf-8", body=shell_html())
            return
        if path == "/api/sync" and route.request.method == "POST":
            route.fulfill(status=200, json={"syncing": False})
            return
        if path == "/api/pulls":
            if qs.get("scope") != ["history"] and open_pulls_304["enabled"]:
                route.fulfill(status=304, body="")
                return
            body = history_payload if qs.get("scope") == ["history"] else open_payload
            route.fulfill(status=200, headers={"ETag": '"v1"'}, json=body)
            return
        m = re.fullmatch(r"/r/([\w.-]+/[\w.-]+)/pr/(\d+)/api/(state|diffs)", path)
        if m:
            repo_name, num, ep = m.group(1), int(m.group(2)), m.group(3)
            if ep == "state":
                route.fulfill(status=200, json=make_state(repo_name, num))
            else:
                route.fulfill(status=200, json={"base": real_state["base"], "head": real_state["head"], "diffs": real_diffs})
            return
        route.continue_()

    page.route("**/*", route_stacks)
    page.goto(url + "/")

    # 1. Ready to merge (4 top-level items: #10, #11 HAS_HOOKS + 2 stacks)
    #    Open (8 top-level items: #301, #302, fork #303, #304 failing, #305 review, fork #209 + blocked stack + cycle stack)
    ready_grp = page.locator('[data-hub-group="ready"]')
    open_grp = page.locator('[data-hub-group="open"]')
    expect(ready_grp).to_be_visible()
    expect(open_grp).to_be_visible()
    expect(ready_grp.locator(".hub-group-hdr")).to_contain_text("Ready to merge")
    expect(ready_grp.locator(".hub-group-cnt")).to_have_text("4")
    expect(open_grp.locator(".hub-group-cnt")).to_have_text("8")
    expect(ready_grp.locator('.hub-pr-item[data-hub-pr="11"]')).to_be_visible()

    # Auto-selects first Ready to merge PR (#10)
    expect(page.locator("#prTitle")).to_have_text("feat(ship-issue): standalone ready PR")
    assert "/r/demo/skills/pr/10/" in page.url

    # 2. Linear stack (#201) sits in Ready to merge, ordered top-to-bottom [#203, #202, #201]
    c_stack = ready_grp.locator('.hub-stack[data-hub-stack="demo/rua#stack:201"]')
    expect(c_stack).to_be_visible()
    expect(c_stack.locator(".hub-stack-meta")).to_contain_text("3")
    expect(c_stack.locator(".hub-pr-ico.is-stack-ready")).to_be_visible()
    c_nums = c_stack.locator(".hub-stack-node .hub-pr-item").evaluate_all(
        "els => els.map(e => Number(e.dataset.hubPr))"
    )
    assert c_nums == [203, 202, 201], c_nums

    # 3. Branching stack (#101) sits in Ready to merge, ordered [#103, #102, #101]
    b_stack = ready_grp.locator('.hub-stack[data-hub-stack="demo/rua#stack:101"]')
    expect(b_stack).to_be_visible()
    b_nums = b_stack.locator(".hub-stack-node .hub-pr-item").evaluate_all(
        "els => els.map(e => Number(e.dataset.hubPr))"
    )
    assert b_nums == [103, 102, 101], b_nums

    # 4. Open group holds conflicting standalone PR (#301 with red x badge), draft PR (#302 without blocker badge),
    # and blocked stack (#401 with neutral stack icon + conflict badge on #401)
    expect(open_grp.locator('.hub-pr-item[data-hub-pr="301"] [data-pr-blocker="conflict"]')).to_be_visible()
    expect(open_grp.locator('.hub-pr-item[data-hub-pr="302"]')).to_be_visible()
    expect(open_grp.locator('.hub-pr-item[data-hub-pr="302"] [data-pr-blocker]')).to_have_count(0)
    expect(open_grp.locator('.hub-pr-item[data-hub-pr="304"] [data-pr-blocker="failing"]')).to_be_visible()
    expect(open_grp.locator('.hub-pr-item[data-hub-pr="305"] [data-pr-blocker="review"]')).to_be_visible()
    # Fork PRs #303 (main->main) and #209 (cross-repo headRefName collision) remain standalone and never hijack stacks
    expect(open_grp.locator('> .hub-group-body > .hub-pr-item[data-hub-pr="303"]')).to_be_visible()
    expect(open_grp.locator('> .hub-group-body > .hub-pr-item[data-hub-pr="209"]')).to_be_visible()
    # Cyclic branch pair (#501 <-> #502) stays safely in Open
    expect(open_grp.locator('.hub-stack[data-hub-stack="demo/rua#stack:501"] .hub-pr-item')).to_have_count(2)
    blk_stack = open_grp.locator('.hub-stack[data-hub-stack="demo/rua#stack:401"]')
    expect(blk_stack).to_be_visible()
    expect(blk_stack.locator(".hub-pr-ico.is-stack-open")).to_be_visible()
    expect(blk_stack.locator('.hub-pr-item[data-hub-pr="401"] [data-pr-blocker="conflict"]')).to_be_visible()
    blk_nums = blk_stack.locator(".hub-stack-node .hub-pr-item").evaluate_all(
        "els => els.map(e => Number(e.dataset.hubPr))"
    )
    assert blk_nums == [402, 401], blk_nums

    page.screenshot(path=folder / "hub-stacks-1440.png")

    # 5. Click child PR #202 inside stack -> zero-reload switch; collapse stack -> shows .has-active & collapsed review dot
    page.evaluate("() => { window.__stackNoReload = true }")
    c_stack.locator('.hub-pr-item[data-hub-pr="202"]').click()
    expect(page.locator("#prTitle")).to_have_text("feat(bench): middle stack PR")
    assert "/r/demo/rua/pr/202/" in page.url
    assert page.evaluate("() => window.__stackNoReload === true")
    expect(c_stack).to_have_class(re.compile(r"\bhas-active\b"))
    expect(c_stack.locator(".hub-stack-dot")).to_be_hidden()

    c_stack.locator('[data-hub-toggle-stack="demo/rua#stack:201"]').click()
    expect(c_stack).to_have_class(re.compile(r"\bis-collapsed\b"))
    expect(c_stack.locator(".hub-stack-body")).to_be_hidden()
    expect(c_stack.locator(".hub-stack-dot")).to_be_visible()

    # 6. Search inside collapsed stack auto-expands & first click collapses immediately without clobbering pre-search state
    page.locator("#hubSearchInput").fill("middle")
    expect(c_stack).not_to_have_class(re.compile(r"\bis-collapsed\b"))
    expect(c_stack.locator(".hub-stack-meta")).to_contain_text("1/3")
    expect(c_stack.locator(".hub-stack-node .hub-pr-item")).to_have_count(1)
    c_stack.locator('[data-hub-toggle-stack="demo/rua#stack:201"]').click()
    expect(c_stack).to_have_class(re.compile(r"\bis-collapsed\b"))
    page.locator("#hubSearchInput").fill("issue-101")
    expect(ready_grp.locator('.hub-stack[data-hub-stack="demo/rua#stack:101"] .hub-pr-item')).to_have_count(3)
    page.locator("#hubSearchInput").fill("")
    expect(c_stack).to_have_class(re.compile(r"\bis-collapsed\b"))
    c_stack.locator('[data-hub-toggle-stack="demo/rua#stack:201"]').click()
    expect(c_stack).not_to_have_class(re.compile(r"\bis-collapsed\b"))

    # 6b. Metadata precedence & nullable reviewDecision clearing:
    #     - Open Draft+CHANGES_REQUESTED PR #302 -> click #hubSyncBtn with fresh CLEAN/null in hubOpenData (stale /api/state) -> moves to Ready to merge
    #     - Open REVIEW_REQUIRED PR #305 -> click #refreshBtn with fresh CLEAN/null in /api/state (stale hubOpenData) -> moves to Ready to merge
    open_grp.locator('.hub-pr-item[data-hub-pr="302"]').click()
    expect(page.locator("#prTitle")).to_have_text("wip(core): standalone draft PR")
    state_overrides[("demo/skills", 302)] = {"isDraft": True, "mergeStateStatus": "DRAFT", "reviewDecision": "CHANGES_REQUESTED"}
    prs_by_key[("demo/skills", 302)].update({"isDraft": False, "mergeStateStatus": "CLEAN", "reviewDecision": None})
    page.locator("#hubSyncBtn").click()
    expect(ready_grp.locator('.hub-pr-item[data-hub-pr="302"]')).to_be_visible()
    expect(open_grp.locator('.hub-pr-item[data-hub-pr="302"]')).to_have_count(0)

    open_grp.locator('.hub-pr-item[data-hub-pr="305"]').click()
    expect(page.locator("#prTitle")).to_have_text("feat(review): review required PR")
    state_overrides[("demo/skills", 305)] = {"isDraft": False, "mergeStateStatus": "CLEAN", "reviewDecision": None}
    page.locator("#refreshBtn").click()
    expect(ready_grp.locator('.hub-pr-item[data-hub-pr="305"]')).to_be_visible()
    expect(open_grp.locator('.hub-pr-item[data-hub-pr="305"]')).to_have_count(0)

    # 6c. Opposite-scope history 200 (while open returns 304) must NOT revert active OPEN PR #305 to stale hubOpenData
    open_pulls_304["enabled"] = True
    page.locator("#hubSyncBtn").click()
    page.wait_for_timeout(900)
    open_pulls_304["enabled"] = False
    expect(ready_grp.locator('.hub-pr-item[data-hub-pr="305"]')).to_be_visible()
    expect(open_grp.locator('.hub-pr-item[data-hub-pr="305"]')).to_have_count(0)

    # 6d. #hubSyncBtn detecting conflict & changing baseRefName on a Draft PR updates .ov-subtitle in sync
    open_grp.locator('.hub-pr-item[data-hub-pr="303"]').click()
    expect(page.locator("#prTitle")).to_have_text("contrib(fork): main to main fork PR must not hijack")
    expect(page.locator(".ov-warn-pill")).to_have_text(["Draft"])
    state_overrides[("demo/skills", 303)] = {
        "isDraft": True,
        "mergeable": "MERGEABLE",
        "mergeStateStatus": "DRAFT",
        "baseRefName": "main",
    }
    prs_by_key[("demo/skills", 303)].update(
        {"isDraft": True, "mergeable": "CONFLICTING", "mergeStateStatus": "DIRTY", "baseRefName": "release-v2"}
    )
    page.locator("#hubSyncBtn").click()
    expect(page.locator(".ov-warn-pill")).to_have_text(["Draft", "Merge conflicts"])
    expect(page.locator(".ov-branch")).to_contain_text("release-v2")

    prs_by_key[("demo/skills", 302)].update({"isDraft": True, "mergeStateStatus": "DRAFT", "reviewDecision": "CHANGES_REQUESTED"})
    prs_by_key[("demo/skills", 303)].update(
        {"isDraft": True, "mergeable": "MERGEABLE", "mergeStateStatus": "DRAFT", "baseRefName": "main"}
    )
    state_overrides.clear()

    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert_english_chrome(page)
    assert not errors, errors
    ctx.close()

    # 7. Mobile viewport (390x844): stacks & Ready to merge render with zero horizontal overflow
    mctx = browser.new_context(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True)
    mpage = mctx.new_page()
    mpage.set_default_timeout(6000)
    merrors = []
    mpage.on("pageerror", lambda e: merrors.append(str(e)))
    mpage.route("**/*", route_stacks)
    mpage.goto(url + "/")
    expect(mpage.locator('[data-hub-group="ready"] .hub-stack')).to_have_count(2)
    expect(mpage.locator('[data-hub-group="open"] .hub-stack')).to_have_count(2)
    assert mpage.evaluate("document.documentElement.scrollWidth <= innerWidth")
    mpage.screenshot(path=folder / "hub-stacks-390.png")
    assert not merrors, merrors
    mctx.close()


def exercise_linear_w9c_features(browser, folder):
    """Verify Linear UI features on a real multi-hunk git repo:
    - Right-rail semantic Files changed grouping (Implementation / Documentation / Tests, zero '(root)', indented tree)
    - Overview bottom 'Leave a comment...' composer + PR-level general comment card (reply/edit/delete)
    - Diff expandable '↕ N unchanged lines' context expander via real /api/file
    - Hover-only Markdown Preview (.md-diff-add / .md-diff-del / .md-diff-mod + block folding), non-MD zero .float-mode-pill
    - Left gutter hover 💬 bubble Draft card + saved thread card (inline Leave a reply..., Edit..., direct Delete unresolved)
    - File comments via file-head ⋯ menu + green added filename & comment count pill in file tree
    """
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        env = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")

        def run(*args):
            return sp.check_output(args, cwd=root, text=True, env=env).strip()

        def git(*args):
            return run("git", *args)

        git("init", "-q", "-b", "main")
        git("config", "core.autocrlf", "false")
        git("config", "user.name", "Linear Tester")
        git("config", "user.email", "tester@example.invalid")

        (root / "scripts").mkdir()
        (root / "tests").mkdir()
        (root / "README.md").write_text("# Root Guide\n\nBase root doc.\n", encoding="utf-8")
        stable_section = ["", "<details><summary>Stable</summary>", "", "Unchanged.", "", "</details>"]
        md_lines = [
            "# Architecture Guide",
            "",
            "| Path | Purpose |",
            "|---|---|",
            "| `scripts/` | Core helpers |",
            "| `legacy/` | Old deprecated folder |",
            "",
        ]
        md_lines += [
            "Context paragraph immediately below the table.",
            "",
            "Unchanged paragraph 1 explaining steady system invariants.",
            "",
            "Unchanged paragraph 2 covering deterministic validation rules.",
            "",
            "Unchanged paragraph 3 describing offline bundle hygiene.",
            "",
            "Unchanged paragraph 4 documenting release checklists.",
            "",
            "## Footer",
            "",
            "<details><summary>Previous release</summary>",
            "",
            "Original footer note.",
            "",
            "</details>",
            "",
            "<details>",
            "<summary>Old checks</summary>",
            "",
            "Run the test suite.",
            "",
            "</details>",
            "",
            "<details><summary>Obsolete</summary>",
            "Old instructions.",
            "</details>",
            *stable_section,
        ]
        (root / "AGENTS.md").write_text("\n".join(md_lines) + "\n", encoding="utf-8")

        py_lines = ["def alpha():", "    return 1", ""]
        py_lines += [f"CONST_{i} = {i}" for i in range(1, 25)]
        py_lines += ["", "def omega():", "    return 2"]
        (root / "scripts/app.py").write_text("\n".join(py_lines) + "\n", encoding="utf-8")
        offset_lines = [f"HEADER_{i} = {i}" for i in range(1, 20)] + ["VALUE = 'old'"]
        (root / "scripts/offset_hunk.py").write_text("\n".join(offset_lines) + "\n", encoding="utf-8")
        (root / "tests/test_app.py").write_text("def test_alpha():\n    assert True\n", encoding="utf-8")
        git("add", ".")
        git("commit", "-qm", "base")

        git("switch", "-qc", "feat/linear-w9c")
        (root / "README.md").write_text("# Root Guide\n\nUpdated root doc.\n", encoding="utf-8")
        md_lines_new = [
            "# Architecture Guide",
            "",
            "| Path | Role |",
            "|---|---|",
            "| `scripts/` | Core helpers |",
            "| `docs/` | Allowlisted repository docs |",
            "",
        ]
        md_lines_new += [
            "Context paragraph immediately below the table.",
            "",
            "Unchanged paragraph 1 explaining steady system invariants.",
            "",
            "Unchanged paragraph 2 covering deterministic validation rules.",
            "",
            "Unchanged paragraph 3 describing offline bundle hygiene.",
            "",
            "Unchanged paragraph 4 documenting release checklists.",
            "",
            "## Footer",
            "",
            "<details><summary>Release notes</summary>",
            "",
            "Updated footer note with Linear diff highlight.",
            "",
            "</details>",
            "",
            "<details><summary>Checks</summary>",
            "",
            "Run the test suite.",
            "",
            "</details>",
            *stable_section,
            "",
            "<details><summary>Next steps</summary>",
            "",
            "New instructions.",
            "",
            "</details>",
        ]
        (root / "AGENTS.md").write_text("\n".join(md_lines_new) + "\n", encoding="utf-8")

        long_line = '    payload = "' + "x" * 300 + '"'
        py_lines_new = ["def alpha():", long_line, "    return 10", ""]
        py_lines_new += [f"CONST_{i} = {i}" for i in range(1, 25)]
        py_lines_new += ["", "def omega():", "    return 20"]
        (root / "scripts/app.py").write_text("\n".join(py_lines_new) + "\n", encoding="utf-8")
        offset_lines_new = [f"HEADER_{i} = {i}" for i in range(1, 20)] + ["VALUE = 'new'"]
        (root / "scripts/offset_hunk.py").write_text("\n".join(offset_lines_new) + "\n", encoding="utf-8")
        (root / "tests/test_app.py").write_text("def test_alpha():\n    assert 10 == 10\n", encoding="utf-8")
        (root / "scripts/new_helper.py").write_text("def helper():\n    return 'fresh'\n", encoding="utf-8")
        git("add", ".")
        git("commit", "-qm", "feat: multi-hunk edits and new helper")

        cli = [sys.executable, SKILL / "scripts/review.py", "--review", "w9c"]
        run(*cli, "init", "--base", "main", "--head", "feat/linear-w9c", "--title", "Linear W9C Verification")

        with sp.Popen([*cli, "serve", "--port", "0"], cwd=root, env=env, stdout=sp.PIPE, text=True) as server:
            try:
                url = server.stdout.readline().strip()
                ctx = browser.new_context(viewport={"width": 1440, "height": 900})
                page = ctx.new_page()
                page.set_default_timeout(6000)
                errors = []
                page.on("pageerror", lambda e: errors.append(str(e)))
                page.on(
                    "response",
                    lambda r: errors.append([r.status, r.url]) if _is_unexpected_http_error(r) else None,
                )

                # 0. Static typography gate: zero non-standard font-weights (450/520/550/560/580/620/650) in assets/index.html
                index_html = (SKILL / "assets/index.html").read_text(encoding="utf-8")
                bad_weights = re.findall(r"font-weight:\s*(450|480|520|540|550|560|580|620|650)\b", index_html)
                assert not bad_weights, f"Found non-standard font-weight values in assets/index.html: {bad_weights}"

                # 1. Overview: semantic Files changed groups (Implementation / Documentation / Tests), ZERO '(root)'!
                page.goto(url + "?view=outline")
                # File count <= 12 -> all rail groups open by default and .rg-name has title tooltip
                expect(page.locator(".rail-group[open]")).to_have_count(3)
                expect(page.locator('.rail-group .rg-name[title="Tests"]')).to_have_count(1)
                rail_text = page.locator(".ov-rail").inner_text()
                assert "(root)" not in rail_text, f"Ugly (root) still present in rail: {rail_text}"
                expect(page.locator(".rail-group .rg-name", has_text="Implementation")).to_have_count(1)
                expect(page.locator(".rail-group .rg-name", has_text="Documentation")).to_have_count(1)
                expect(page.locator(".rail-group .rg-name", has_text="Tests")).to_have_count(1)
                # Root README.md shows basename only with no dir span
                readme_row = page.locator('.rail-file[data-jump-file="README.md"]')
                expect(readme_row.locator(".rf-base")).to_have_text("README.md")
                expect(readme_row.locator(".rf-dir")).to_have_count(0)

                # 2. Overview bottom REAL Linear 'Leave a comment...' composer + general PR comment card
                expect(page.locator("#ovCommentForm")).to_be_visible()
                expect(page.locator("#ovCommentSubmit")).to_be_disabled()
                page.locator("#ovCommentInput").fill("Overall architecture looks super clean.")
                expect(page.locator("#ovCommentSubmit")).to_be_enabled()
                page.locator("#ovCommentSubmit").click()
                gen_thread = page.locator("#ovGeneralThreads .inline-thread").first
                expect(gen_thread).to_contain_text("Overall architecture looks super clean.")
                expect(gen_thread.locator(".c-reply-input")).to_be_visible()
                page.screenshot(path=folder / "w9c-overview-comment.png")

                # Inline reply directly inside general comment card
                gen_thread.locator(".c-reply-input").fill("Confirmed via automated check.")
                gen_thread.locator(".c-reply-send").click()
                expect(gen_thread).to_contain_text("Confirmed via automated check.")

                # 3. Switch to Diff view -> verify borderless pills, file icons, green added file, expandable unchanged lines
                page.locator('#viewSwitch button[data-view="files"]').click()
                py_card = card_loc(page, "scripts/app.py")
                md_card = card_loc(page, "AGENTS.md")
                expect(py_card.locator(".diff-body")).to_contain_text("return 10")
                expect(md_card.locator(".diff-body")).to_contain_text("Allowlisted repository docs")
                expect(page.locator('#sidebar .tree-file[data-open-file="scripts/new_helper.py"]')).to_have_class(
                    re.compile(r"\bis-added\b")
                )

                code = py_card.locator(".dline.add .code", has_text=long_line.strip())
                expect(code).to_be_visible()
                assert py_card.locator(".diff-body").evaluate("el => el.scrollWidth <= el.clientWidth")
                assert code.evaluate("el => el.clientHeight > 20")
                py_card.scroll_into_view_if_needed()
                page.screenshot(path=folder / "code-wrap.png")

                # Diff ligatures disabled to avoid -> turning into arrow glyph
                lig = py_card.locator(".diff-body").evaluate("el => getComputedStyle(el).fontVariantLigatures")
                assert lig == "none", f"Expected font-variant-ligatures: none on .diff-body, got {lig}"

                # Commit hover card hides immediately when hovering All commits inside #scopePop
                page.locator("#scopeToggle").click()
                expect(page.locator("#scopePop")).to_be_visible()
                page.locator("#scopePop .scope-commit").first.hover()
                expect(page.locator("#commitHoverCard")).to_be_visible()
                page.locator("#scopePop .scope-all").hover()
                expect(page.locator("#commitHoverCard")).to_be_hidden()
                page.locator("#scopeToggle").click()

                offset_card = card_loc(page, "scripts/offset_hunk.py")
                expect(offset_card.locator(".diff-body")).to_contain_text("VALUE = 'new'")
                offset_card.scroll_into_view_if_needed()
                offset_card.hover()
                first_pill = offset_card.locator(".diff-inner > .hunk-sep:first-child .hunk-expand-pill")
                first_pill.click(trial=True)

                # Expandable '↕ N unchanged lines' separator in scripts/app.py
                hunk_pill = py_card.locator(".hunk-expand-pill", has_text="unchanged lines").first
                expect(hunk_pill).to_be_visible()
                hunk_pill.click()
                expect(py_card.locator(".diff-body .dline.ctx-expanded")).to_contain_text(["CONST_12 = 12"])

                # 4. Floating icon-only [</>|doc] pill ONLY exists on .md (NOT code files), hidden until hover,
                #    and Preview uses native markdown.js diff folding + amber table accent (separate from Full file)
                expect(py_card.locator(".float-mode-pill")).to_have_count(0)
                expect(offset_card.locator(".float-mode-pill")).to_have_count(0)
                py_card.scroll_into_view_if_needed()
                py_card.hover()
                page.wait_for_timeout(180)
                first_code = py_card.locator(".diff-body .code").first
                width = first_code.evaluate("el => el.clientWidth")
                first_code.click(position={"x": width - 28, "y": 18}, trial=True)
                expect(page.locator("#fileStream").get_by_role("button", name="Add file comment", include_hidden=True)).to_have_count(0)
                page.screenshot(path=folder / "w12-code-card-hover.png")

                md_card.scroll_into_view_if_needed()
                expect(md_card.locator(".float-mode-pill")).to_have_count(1)
                page.mouse.move(10, 10)
                page.wait_for_timeout(220)
                md_float_off = md_card.locator(".card-float-tools").evaluate(
                    "el => ({ opacity: getComputedStyle(el).opacity, pe: getComputedStyle(el).pointerEvents })"
                )
                assert md_float_off == {"opacity": "0", "pe": "none"}, md_float_off

                md_card.hover()
                page.wait_for_timeout(200)
                md_float_on = md_card.locator(".card-float-tools").evaluate(
                    "el => ({ opacity: getComputedStyle(el).opacity, pe: getComputedStyle(el).pointerEvents })"
                )
                assert md_float_on == {"opacity": "1", "pe": "auto"}, md_float_on
                src_btn = md_card.locator('.float-mode-pill button[data-set-mode="diff"]')
                prev_btn = md_card.locator('.float-mode-pill button[data-set-mode="preview"]')
                expect(src_btn).to_have_attribute("data-tip", "Show source diff")
                expect(prev_btn).to_have_attribute("data-tip", "Show Markdown preview")
                prev_btn.click()
                expect(md_card.locator(".md-body.is-md-preview")).to_be_visible()
                assert "mode=preview" in page.url, page.url
                expect(md_card.locator(".md-body .md-diff-add").first).to_be_visible()
                expect(md_card.locator(".md-body .md-diff-del").first).to_be_visible()
                expect(md_card.locator("details summary.md-diff-mod")).to_have_text(["Release notes", "Checks"])
                expect(md_card.locator("details:not([open]) summary")).to_have_text("Stable")
                expect(md_card.locator("details[open] summary.md-diff-add")).to_have_text("Next steps")
                # Single-line replaced Markdown paragraph classifies as .md-diff-mod (not add-only)
                expect(
                    md_card.locator(".md-body details .md-diff-mod", has_text="Updated footer note with Linear diff highlight.")
                ).to_be_visible()
                # Modified Markdown table has warm amber left accent bar and thead diff red/green styling
                table_styles = md_card.locator(".md-body").evaluate(
                    """el => {
                        const tw = el.querySelector('.table-wrap.md-diff-table-mod');
                        const addTh = el.querySelector('thead tr.md-diff-add th');
                        const delTh = el.querySelector('thead tr.md-diff-del th');
                        return {
                            hasModWrap: Boolean(tw),
                            wrapBorderLeft: tw ? getComputedStyle(tw).borderLeftColor : null,
                            addBg: addTh ? getComputedStyle(addTh).backgroundColor : null,
                            delBg: delTh ? getComputedStyle(delTh).backgroundColor : null,
                            delDeco: delTh ? getComputedStyle(delTh).textDecorationLine : null,
                        };
                    }"""
                )
                assert table_styles["hasModWrap"], table_styles
                assert table_styles["wrapBorderLeft"] == "rgb(234, 179, 8)", table_styles
                assert table_styles["addBg"] == "rgb(236, 253, 243)", table_styles
                assert table_styles["delBg"] == "rgb(254, 242, 242)", table_styles
                assert "line-through" in (table_styles["delDeco"] or ""), table_styles

                # Native markdown.js block folding hides unchanged middle blocks and expands on click
                fold_btn = md_card.locator(".md-body .md-preview-fold").first
                expect(fold_btn).to_be_visible()
                expect(fold_btn).to_contain_text("unchanged line")
                expect(md_card.locator(".md-body [data-md-fold-group]").first).to_be_hidden()

                # Moving mouse away in preview mode MUST hide .card-float-tools (never stuck visible!)
                page.mouse.move(10, 10)
                page.wait_for_timeout(220)
                md_prev_float_off = md_card.locator(".card-float-tools").evaluate(
                    "el => ({ opacity: getComputedStyle(el).opacity, pe: getComputedStyle(el).pointerEvents })"
                )
                assert md_prev_float_off == {"opacity": "0", "pe": "none"}, md_prev_float_off

                # Hover over preview pill to capture clean tooltip + folded diff preview screenshot
                md_card.hover()
                prev_btn.hover()
                page.wait_for_timeout(180)
                page.screenshot(path=folder / "w9c-md-preview.png")

                # Expand folded unchanged blocks on click
                fold_btn.click()
                expect(md_card.locator(".md-body")).to_contain_text("Unchanged paragraph 2 covering deterministic validation rules.")

                # Card ⋯ menu -> View full file enters Full Markdown mode (distinct from diff preview)
                md_card.locator("[data-file-menu]").click()
                expect(page.locator('#floatingMenu [data-fmenu-mode="diff"]')).to_have_count(1)
                expect(page.locator('#floatingMenu [data-fmenu-mode="full"]')).to_have_count(1)
                expect(page.locator('#floatingMenu [data-fmenu-mode="preview"]')).to_have_count(0)
                page.locator('#floatingMenu [data-fmenu-mode="full"]').click()
                expect(md_card).to_have_class(re.compile(r"\bis-full-mode\b"))
                assert "mode=full" in page.url, page.url
                expect(md_card.locator(".md-body.is-md-preview")).to_have_count(0)
                expect(md_card.locator(".md-body .md-preview-fold")).to_have_count(0)
                expect(md_card.locator(".md-body .md-diff-add")).to_have_count(0)
                expect(md_card.locator(".md-body")).to_contain_text("Unchanged paragraph 3 describing offline bundle hygiene.")
                expect(md_card.locator(".md-body details summary")).to_have_text(
                    ["Release notes", "Checks", "Stable", "Next steps"]
                )
                expect(md_card.locator(".md-body details[open]")).to_have_count(0)
                # In full mode, ⋯ menu shows exactly Show Markdown preview + Show source diff (no duplicate diff item)
                md_card.locator("[data-file-menu]").click()
                expect(page.locator('#floatingMenu [data-fmenu-mode="preview"]')).to_have_count(1)
                expect(page.locator('#floatingMenu [data-fmenu-mode="diff"]')).to_have_count(1)
                expect(page.locator('#floatingMenu [data-fmenu-mode="full"]')).to_have_count(0)
                page.keyboard.press("Escape")
                # Back to diff chip works on hover in full mode
                md_card.hover()
                expect(md_card.locator(".float-back-diff")).to_be_visible()
                md_card.locator(".float-back-diff").click()
                expect(md_card.locator(".diff-body")).to_contain_text("Allowlisted repository docs")

                # URL ?mode=preview vs ?mode=full parse cleanly into their respective modes
                page.goto(url + "?file=AGENTS.md&mode=preview")
                md_card = card_loc(page, "AGENTS.md")
                expect(md_card.locator(".md-body.is-md-preview .md-preview-fold").first).to_be_visible()
                page.goto(url + "?file=AGENTS.md&mode=full")
                md_card = card_loc(page, "AGENTS.md")
                expect(md_card.locator(".md-body")).to_be_visible()
                expect(md_card.locator(".md-body .md-preview-fold")).to_have_count(0)
                expect(md_card.locator(".md-body .md-diff-add")).to_have_count(0)

                md_card.hover()
                md_card.locator('.float-mode-pill button[data-set-mode="preview"]').click()
                expect(md_card.locator(".md-body.is-md-preview")).to_be_visible()
                md_card.get_by_role("button", name="File actions").click()
                page.get_by_role("menuitem", name="Add file comment").click()
                expect(md_card.locator(".file-comments-slot .composer")).to_be_visible()
                md_card.locator(".file-comments-slot .composer textarea").fill("File-level note on AGENTS.md")
                md_card.locator('.file-comments-slot .composer [type="submit"]').click()
                expect(md_card.locator(".file-comments-slot .inline-thread")).to_contain_text("File-level note on AGENTS.md")
                expect(page.locator('#sidebar .tree-file[data-open-file="AGENTS.md"] .tree-cnt-pill')).to_have_text("1")

                # 5. Linear Inline Comment Draft -> Full-width right alignment -> Discard X -> Saved Thread -> Edit... -> Direct Delete!
                py_card.scroll_into_view_if_needed()
                py_card.locator(".diff-body .dline.add .code").first.click()
                expect(page.locator(".composer")).to_have_count(0)
                py_card.locator(".diff-body .dline.add .lno").first.click()
                expect(py_card.locator(".composer")).to_be_visible()
                card_box = py_card.bounding_box()
                composer_box = py_card.locator(".diff-body .composer").bounding_box()
                assert card_box and composer_box, (card_box, composer_box)
                assert composer_box["width"] >= card_box["width"] - 36, (
                    f"Inline composer not aligned to file-card right edge: composer={composer_box}, card={card_box}"
                )
                expect(py_card.locator('.composer [type="submit"]')).to_be_disabled()
                # Clicking × (Discard draft) must truly clear draft so reopening starts empty
                py_card.locator(".composer textarea").fill("Draft to discard immediately")
                py_card.locator(".composer [data-cancel-compose]").click()
                expect(py_card.locator(".composer")).to_have_count(0)
                py_card.locator(".diff-body .dline.add .lno").first.click()
                expect(py_card.locator(".composer textarea")).to_have_value("")

                py_card.locator(".composer textarea").fill("Initial draft comment")
                expect(py_card.locator('.composer [type="submit"]')).to_be_enabled()
                page.screenshot(path=folder / "w9c-draft-composer.png")
                py_card.locator('.composer [type="submit"]').click()
                thread = py_card.locator(".diff-body .inline-thread").first
                expect(thread).to_contain_text("Initial draft comment")
                expect(thread.locator(".c-reply-input")).to_be_visible()
                thread_box = thread.bounding_box()
                assert thread_box and thread_box["width"] >= card_box["width"] - 36, (
                    f"Inline thread not aligned to file-card right edge: thread={thread_box}, card={card_box}"
                )

                # Open ⋯ menu -> Edit... (empty/whitespace disables Save)
                thread.hover()
                thread.locator("[data-thread-menu]").click()
                expect(page.locator("#floatingMenu")).to_be_visible()
                page.screenshot(path=folder / "w9c-thread-menu.png")
                page.locator("#floatingMenu [data-edit-comment]").click()
                expect(thread.locator(".c-edit-input")).to_be_visible()
                thread.locator(".c-edit-input").fill("   ")
                expect(thread.locator('.c-edit-form [type="submit"]')).to_be_disabled()
                thread.locator(".c-edit-input").fill("Edited comment body")
                expect(thread.locator('.c-edit-form [type="submit"]')).to_be_enabled()
                thread.locator('.c-edit-form [type="submit"]').click()
                expect(thread).to_contain_text("Edited comment body")
                expect(thread).to_contain_text("(edited)")

                # Open ⋯ menu -> Direct Delete on UNRESOLVED comment (no Resolve step required!)
                thread.hover()
                thread.locator("[data-thread-menu]").click()
                page.locator("#floatingMenu [data-delete]").click()
                expect(py_card.locator(".diff-body .inline-thread")).to_have_count(0)

                # File-head ⋯ menu -> Copy file path
                py_card.locator('[data-file-menu="scripts/app.py"]').click()
                expect(page.locator("#floatingMenu")).to_contain_text("Copy file path")
                page.locator('#floatingMenu [data-fmenu-copy="scripts/app.py"]').click()
                expect(page.locator("#toast")).to_contain_text("File path copied")

                # 6. Resolved PR-level comment in Overview Activity jumps to Comments Inbox -> Resolved tab
                page.locator('#viewSwitch button[data-view="outline"]').click()
                gen_thread = page.locator("#ovGeneralThreads .inline-thread").first
                expect(gen_thread).to_be_visible()
                gen_thread.hover()
                gen_thread.locator("[data-thread-menu]").click()
                page.locator("#floatingMenu [data-resolve]").click()
                expect(page.locator("#ovGeneralThreads")).to_have_count(0)
                act_resolved_link = page.locator(".act-row button[data-jump-cid]", has_text="overview").first
                expect(act_resolved_link).to_be_visible()
                act_resolved_link.click()
                expect(page.locator('#inboxSeg button[data-inbox="resolved"]')).to_have_attribute("aria-pressed", "true")
                expect(page.locator(".inbox-card")).to_contain_text("Overall architecture looks super clean.")

                page.goto(url + "?file=scripts/app.py")
                expect(py_card.locator(".diff-body")).to_contain_text("return 10")
                py_card.scroll_into_view_if_needed()
                start = py_card.locator('.dline.add[data-num="2"] .lno')
                end = py_card.locator('.dline[data-num="4"] .lno')
                draft = py_card.locator(".composer textarea")
                start.drag_to(py_card.locator('.dline.add .lno').last)
                expect(page.locator(".composer")).to_have_count(0)
                start.drag_to(card_loc(page, "scripts/new_helper.py").locator(".lno").first)
                expect(page.locator(".composer")).to_have_count(0)
                end.drag_to(start)
                expect(draft).to_be_visible()
                draft.fill("Review this range")
                draft.press("Escape")
                start.click()
                expect(draft).to_have_value("")
                draft.press("Escape")
                start.drag_to(end)
                expect(draft).to_have_value("Review this range")
                expect(py_card.locator(".composer")).to_contain_text("3 lines")
                page.screenshot(path=folder / "diff-range-comment.png")
                py_card.locator('.composer [type="submit"]').click()
                expect(thread).to_contain_text("Review this range")
                saved = next(c for c in json.loads(run(*cli, "comments")) if c["body"] == "Review this range")
                assert (saved["source_line"], saved["source_end"], saved["side"]) == (2, 4, "new"), saved
                assert saved["quote"] == f"+{long_line}\n+    return 10\n ", saved
                page.locator("#inboxBtn").click()
                jump = page.locator(f'[data-jump-cid="{saved["id"]}"]')
                expect(jump).to_contain_text("Lines 2–4")
                jump.click()
                expect(py_card.locator('.dline[data-num="4"] + .inline-thread')).to_contain_text("Review this range")

                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                assert_english_chrome(page)
                assert not errors, errors
                ctx.close()
            finally:
                server.terminate()
                server.wait(timeout=10)




def exercise_draft_boundaries(browser, folder):
    with TemporaryDirectory() as tmp, fixture(Path(tmp)) as (url, cli, _, git, root):
        path = "example.txt"
        (root / path).write_text("first\nsecond\nthird\nfourth\n", encoding="utf-8")
        (root / "long.md").write_text("X" * 300 + "\n", encoding="utf-8")
        git("add", path, "long.md")
        git("commit", "-qm", "change the same patch offsets")
        last = git("rev-parse", "HEAD")
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        page.set_default_timeout(5000)
        page.goto(url + "?file=long.md")
        md = card_loc(page, "long.md")
        code = md.locator(".code").first
        for width in (781, 1440):
            page.set_viewport_size({"width": width, "height": 900})
            code.hover()
            modes = md.get_by_role("button", name="Show Markdown preview")
            expect(modes).to_be_visible()
            bounds, text = modes.bounding_box(), code.bounding_box()
            assert bounds and text and bounds["y"] + bounds["height"] <= text["y"], (bounds, text)
            code.click(position={"x": text["width"] - 32, "y": 30}, trial=True)
            page.screenshot(path=folder / f"markdown-source-{width}.png")

        page.goto(url + "?file=" + path)
        card = card_loc(page, path)
        added = card.locator(".dline.add .lno")
        draft = card.locator(".composer textarea")
        submit = card.get_by_role("button", name="Submit comment")
        added.first.drag_to(added.nth(1))
        draft.fill("Full diff only")
        draft.press("Escape")
        page.locator("#scopeToggle").click()
        page.locator(f'#scopePop [data-pick-commit="{last}"]').click()
        card.locator(".dline.del .lno").last.drag_to(added.first)
        expect(draft).to_have_value("")
        draft.fill("Commit only")
        submit.click()
        expect(card.locator(".inline-thread")).to_contain_text("Commit only")
        page.locator("#scopeClear").click()
        page.reload()
        added.first.drag_to(added.nth(1))
        expect(draft).to_have_value("Full diff only")
        draft.press("Escape")

        for same_range in (False, True):
            held = []
            page.route("**/api/comments", held.append, times=1)
            added.first.drag_to(added.nth(1))
            body = f"First request {same_range}"
            draft.fill(body)
            with page.expect_request("**/api/comments"):
                submit.click()
            expect(draft).to_be_disabled()
            (route,) = held
            response = route.fetch()
            assert response.ok
            if same_range:
                page.keyboard.press("Escape")
            start = 0 if same_range else 2
            added.nth(start).drag_to(added.nth(start + 1))
            draft.fill("Keep writing")
            route.fulfill(response=response)
            expect(card.locator(".inline-thread", has_text=body)).to_have_count(1)
            expect(draft).to_be_focused()
            expect(card.locator(f'.dline.add[data-num="{start + 2}"] + .composer textarea')).to_have_value("Keep writing")
            draft.press("Escape")
            page.reload()
            added.nth(start).drag_to(added.nth(start + 1))
            expect(draft).to_have_value("Keep writing")
            draft.press("Escape")
        notes = cli()
        assert len(notes) == 3
        commit, *full = notes
        assert "base" not in commit and commit["quote"] == "-第二行\n+first", commit
        assert all((n["line"], n["end_line"]) == (commit["line"], commit["end_line"]) for n in full)
        assert all(n["head"] == last and n["quote"] == "+first\n+second" for n in full)
        page.close()


def exercise_qa20_regressions(browser):
    """Lock Stage 2 QA20 regressions on an isolated temp repo (--port 0):
    - Shared-file topic Mark all reviewed ripple toast + Undo restore & right-rail dedup
    - Clicking resolved topic-item comment jumps to Overview and renders .inline-thread[data-cid]
    - Bottom scroll locks last short file in sidebar without spyObserver reverting to second-to-last
    - Collapsed unloaded card ⋯ -> Add file comment keeps .composer open after async load
    - Inbox .c-edit-form closes cleanly on Escape when focus is on Save button
    - 360px viewport hides #chromeStatusIcon with zero overlap against #prGhBtn
    """
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        env = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")

        def run(*args):
            return sp.check_output(args, cwd=root, text=True, env=env).strip()

        def git(*args):
            return run("git", *args)

        git("init", "-q", "-b", "main")
        git("config", "core.autocrlf", "false")
        git("config", "user.name", "QA Tester")
        git("config", "user.email", "qa@example.invalid")
        git("commit", "--allow-empty", "-qm", "base")
        git("switch", "-qc", "feat/qa20")

        (root / "shared.py").write_text("SHARED = 1\n", encoding="utf-8")
        (root / "only_a.py").write_text("ONLY_A = 1\n", encoding="utf-8")
        for idx in range(1, 5):
            lines = "".join(f"tall_{idx}_{n} = {n}\n" for n in range(1, 75))
            (root / f"tall_{idx}.py").write_text(lines, encoding="utf-8")
        (root / "z_last.py").write_text("LAST = True\n", encoding="utf-8")
        git("add", ".")
        git("commit", "-qm", "feat: qa20 fixture")
        head = git("rev-parse", "HEAD")

        cli = [sys.executable, SKILL / "scripts/review.py", "--review", "qa20"]
        run(*cli, "init", "--base", "main", "--head", "feat/qa20", "--title", "QA20 Regression Suite")
        write(
            root / "outline.json",
            {
                "head": head,
                "items": [
                    {
                        "id": "t-shared",
                        "group": "共享核心模块",
                        "section": "主流程",
                        "text": "更新共享工具与模块 A。",
                        "commits": [head],
                        "files": ["shared.py", "only_a.py"],
                    },
                    {
                        "id": "t-ext",
                        "group": "扩展接入模块",
                        "section": "依赖",
                        "text": "复用共享工具模块。",
                        "commits": [head],
                        "files": ["shared.py"],
                    },
                ],
            },
        )
        run(*cli, "update", "outline.json")

        with sp.Popen([*cli, "serve", "--port", "0"], cwd=root, env=env, stdout=sp.PIPE, text=True) as server:
            try:
                url = server.stdout.readline().strip()
                ctx = browser.new_context(viewport={"width": 1440, "height": 900})
                page = ctx.new_page()
                page.set_default_timeout(6000)
                errors = []
                page.on("pageerror", lambda e: errors.append(str(e)))
                page.on(
                    "response",
                    lambda r: errors.append([r.status, r.url]) if _is_unexpected_http_error(r) else None,
                )

                # 1. Right-rail deduplicates shared.py across topics; Mark all reviewed shows ripple toast + Undo
                page.goto(url + "?view=outline")
                expect(page.locator('.ov-rail .rail-file[data-jump-file="shared.py"]')).to_have_count(1)
                t0_btn = page.locator('.topic-card [data-topic-read="0"]')
                t1_btn = page.locator('.topic-card [data-topic-read="1"]')
                expect(t0_btn).to_have_attribute("aria-pressed", "false")
                expect(t1_btn).to_have_attribute("aria-pressed", "false")
                with page.expect_response("**/api/reviewed") as rev_mark:
                    t0_btn.click()
                assert rev_mark.value.ok
                expect(t0_btn).to_have_attribute("aria-pressed", "true")
                expect(t1_btn).to_have_attribute("aria-pressed", "true")
                expect(page.locator("#toast")).to_contain_text("also completed 1 shared topic")
                expect(page.locator("#toast .toast-act")).to_have_text("Undo")
                with page.expect_response("**/api/reviewed") as rev_undo:
                    page.locator("#toast .toast-act").click()
                assert rev_undo.value.ok
                expect(t0_btn).to_have_attribute("aria-pressed", "false")
                expect(t1_btn).to_have_attribute("aria-pressed", "false")
                expect(page.locator("#ovReviewedText")).to_contain_text("0 / 7 files")
                expect(page.locator("#toast")).to_contain_text("Undone")

                # 2. Topic-item comment -> Inbox .c-edit-form Escape from Save button -> Resolved jump renders .inline-thread[data-cid]
                page.locator('[data-comment-item="t-shared"]').click()
                page.locator(".composer textarea").fill("共享模块批注用于验证已解决跳转与编辑退出。")
                page.locator('.composer [type="submit"]').click()
                expect(page.locator('.topic-item[data-item-id="t-shared"] .inline-thread')).to_contain_text(
                    "共享模块批注用于验证已解决跳转与编辑退出。"
                )

                page.locator("#inboxBtn").click()
                inbox_card = page.locator(".inbox-card").first
                expect(inbox_card).to_be_visible()
                cid = inbox_card.get_attribute("data-cid")
                assert cid, "Expected data-cid on .inbox-card"
                inbox_card.hover()
                inbox_card.locator("[data-thread-menu]").click()
                page.locator("#floatingMenu [data-edit-comment]").click()
                expect(inbox_card.locator(".c-edit-form")).to_be_visible()
                save_btn = inbox_card.locator('.c-edit-form [type="submit"]')
                save_btn.focus()
                expect(save_btn).to_be_focused()
                page.keyboard.press("Escape")
                expect(inbox_card.locator(".c-edit-form")).to_have_count(0)
                expect(page.locator("#inboxBtn")).to_have_attribute("aria-pressed", "true")

                inbox_card.hover()
                inbox_card.locator("[data-resolve]").click()
                expect(page.locator(".inbox-card")).to_have_count(0)
                page.locator('#inboxSeg button[data-inbox="resolved"]').click()
                res_card = page.locator(f'.inbox-card[data-cid="{cid}"]')
                expect(res_card).to_be_visible()
                res_card.locator(".inbox-loc").click()
                expect(page.locator('#viewSwitch button[data-view="outline"]')).to_have_attribute("aria-pressed", "true")
                jumped_thread = page.locator(f'.topic-item[data-item-id="t-shared"] .inline-thread[data-cid="{cid}"]')
                expect(jumped_thread).to_be_visible()
                expect(jumped_thread).to_contain_text("共享模块批注用于验证已解决跳转与编辑退出。")

                # 3. Bottom scroll keeps last short file (z_last.py) highlighted without spyObserver reverting
                page.locator('#viewSwitch button[data-view="files"]').click()
                expect(card_loc(page, "shared.py").locator(".diff-body .dline").first).to_be_visible()
                page.evaluate("() => window.scrollTo(0, document.documentElement.scrollHeight)")
                page.wait_for_timeout(350)
                expect(page.locator('#sidebar .tree-file[aria-current="true"]')).to_have_attribute(
                    "data-open-file", "z_last.py"
                )
                page.wait_for_timeout(400)
                expect(page.locator('#sidebar .tree-file[aria-current="true"]')).to_have_attribute(
                    "data-open-file", "z_last.py"
                )

                # 4. Collapsed unloaded card ⋯ -> Add file comment keeps .composer open after async load
                with page.expect_response("**/api/reviewed") as rev_only_a:
                    card_loc(page, "only_a.py").locator('[data-card-read="only_a.py"]').click()
                assert rev_only_a.value.ok
                expect(card_loc(page, "only_a.py")).to_have_class(re.compile(r"\bis-collapsed\b"))

                delay_ctx = browser.new_context(viewport={"width": 1440, "height": 900})
                dpage = delay_ctx.new_page()
                dpage.set_default_timeout(6000)
                dpage.on("pageerror", lambda e: errors.append(str(e)))
                dpage.on(
                    "response",
                    lambda r: errors.append([r.status, r.url]) if _is_unexpected_http_error(r) else None,
                )

                def delay_only_a_diff(route):
                    if "file=only_a.py" in route.request.url:
                        dpage.wait_for_timeout(150)
                    route.continue_()

                dpage.route("**/api/range*", delay_only_a_diff)
                dpage.route("**/api/diffs*", lambda route: route.fulfill(status=404, json={"error": "Not Found"}))
                dpage.goto(url + "?view=files")
                only_a_card = card_loc(dpage, "only_a.py")
                expect(only_a_card).to_have_class(re.compile(r"\bis-collapsed\b"))
                assert not (only_a_card.get_attribute("data-loaded-key") or ""), "only_a.py should start unloaded"
                only_a_card.locator('[data-file-menu="only_a.py"]').click()
                dpage.locator('#floatingMenu [data-fmenu-comment="only_a.py"]').click()
                expect(only_a_card).not_to_have_class(re.compile(r"\bis-collapsed\b"))
                expect(only_a_card.locator(".diff-body .dline").first).to_be_visible()
                expect(only_a_card.locator(".file-comments-slot .composer")).to_be_visible()
                only_a_card.locator(".file-comments-slot .composer textarea").fill("折叠未加载卡片评论保留测试")
                expect(only_a_card.locator(".file-comments-slot .composer textarea")).to_have_value(
                    "折叠未加载卡片评论保留测试"
                )
                dpage.close()
                delay_ctx.close()

                # 5. 360px mobile viewport hides #chromeStatusIcon with zero overlap against #prGhBtn
                m360_ctx = browser.new_context(
                    viewport={"width": 360, "height": 740}, is_mobile=True, has_touch=True
                )
                m360 = m360_ctx.new_page()
                m360.set_default_timeout(6000)
                m360.on("pageerror", lambda e: errors.append(str(e)))

                def inject_pr_360(route):
                    resp = route.fetch()
                    if resp.status == 304:
                        route.fulfill(response=resp)
                        return
                    data = resp.json()
                    data["pr"] = 42
                    data["pr_meta"] = {
                        "state": "OPEN",
                        "isDraft": False,
                        "author": "octocat",
                        "url": "https://github.com/org/repo/pull/42",
                        "baseRefName": "main",
                        "headRefName": "feat/qa20",
                        "mergeable": "MERGEABLE",
                        "mergeStateStatus": "CLEAN",
                    }
                    route.fulfill(response=resp, json=data)

                m360.route("**/api/state*", inject_pr_360)
                m360.goto(url)
                expect(m360.locator("#prGhBtn")).to_be_visible()
                expect(m360.locator("#chromeStatusIcon")).to_be_hidden()
                assert m360.evaluate("document.documentElement.scrollWidth <= innerWidth")
                pill_box = m360.locator("#prGhBtn").bounding_box()
                actions_box = m360.locator("#prActions").bounding_box()
                assert pill_box and actions_box, (pill_box, actions_box)
                assert pill_box["x"] + pill_box["width"] <= actions_box["x"] + 1, (pill_box, actions_box)
                m360.close()
                m360_ctx.close()

                assert not errors, errors
                ctx.close()
            finally:
                server.terminate()
                server.wait(timeout=10)


def exercise_mermaid(browser, folder):
    summary = '''## Summary

```mermaid
flowchart LR
  subgraph Before["改前：规则分散"]
    A["各处模板"]
    B["发布规则"] -.->|"规则冲突"| A
  end
  subgraph After["改后：统一规则"]
    C["公共规则"] --> D["聊天汇报"]
    C --> E["PR 模板"]
    C --> F["Issue 模板"]
    G["独立检查"]
  end
```

### 1. 统一聊天汇报、PR 与 Issue

```text
flowchart LR
```

```mermaid
not a valid diagram
```

<details><summary>更多</summary>

```mermaid
flowchart TD
  subgraph Input["输入"]
    A["安全"] --> B["检查"]
  end
  subgraph Output["输出"]
    C["汇总"] --> D["完成"]
  end
  B --> C
  style D fill:#abf3de
  click A "https://example.invalid/diagram"
```

</details>
'''
    with TemporaryDirectory() as tmp, fixture(Path(tmp)) as (url, _, _, git, root):
        (root / "diagram.md").write_text(summary, encoding="utf-8")
        git("add", "diagram.md")
        git("commit", "-qm", "add diagram")
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        page.set_default_timeout(6000)
        errors, bundles = [], []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)

        def route_assets(route):
            parsed = urlsplit(route.request.url)
            if parsed.netloc != urlsplit(url).netloc:
                errors.append(parsed.netloc)
                route.abort()
            elif parsed.path == "/api/state":
                response = route.fetch()
                if response.status == 304:
                    route.fulfill(response=response)
                else:
                    route.fulfill(response=response, json={**response.json(), "pr_body": summary, "items": []})
            else:
                if parsed.path == "/mermaid.js":
                    bundles.append(route.request.url)
                route.continue_()

        page.route("**/*", route_assets)
        page.goto(url + "?file=diagram.md")
        card = card_loc(page, "diagram.md")
        expect(card.locator(".diff-body")).to_contain_text("flowchart LR")
        assert not bundles
        page.locator('#viewSwitch [data-view="outline"]').click()
        desc = page.locator("#prDescBody")
        diagram = desc.locator("img").first
        expect(diagram).to_be_visible()
        graph = diagram.evaluate('''img => {
            const svg = new DOMParser().parseFromString(decodeURIComponent(img.src.split(',')[1]), 'image/svg+xml')
            const panels = [...svg.querySelectorAll('.cluster')].map(cluster => {
                const box = cluster.querySelector('rect')
                const offset = cluster.closest('.root').transform.baseVal.getItem(0).matrix
                return {top: offset.f + box.y.baseVal.value, width: box.width.baseVal.value, label: cluster.textContent}
            }).sort((a,b) => a.top - b.top)
            const x = label => [...svg.querySelectorAll('.node')].find(n => n.textContent.includes(label))
                .transform.baseVal.getItem(0).matrix.e
            return {panels, labels: svg.documentElement.textContent, edges: svg.querySelectorAll('.flowchart-link').length,
                    dotted: svg.querySelectorAll('.edge-pattern-dotted').length, forward: x('公共规则') < x('聊天汇报')}
        }''')
        assert graph["edges"] == 4 and graph["dotted"] == 1 and graph["forward"], graph
        before, after = graph["panels"]
        assert "改前" in before["label"] and "改后" in after["label"] and before["top"] < after["top"], graph
        assert abs(before["width"] - after["width"]) < 1, graph
        assert all(label in graph["labels"] for label in ("改前", "改后", "规则冲突", "独立检查"))
        unsafe = desc.locator("svg, script, [onclick]")
        expect(unsafe).to_have_count(0)
        desktop_width = diagram.evaluate("img => img.naturalWidth")
        for width in (1440, 390):
            page.set_viewport_size({"width": width, "height": 900})
            if width == 390:
                page.locator('#viewSwitch [data-view="files"]').click()
                page.locator('#viewSwitch [data-view="outline"]').click()
                expect(diagram).to_be_visible()
                assert diagram.evaluate("img => img.naturalWidth") < desktop_width
            expect(diagram).to_be_in_viewport(ratio=0.99)
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            page.screenshot(path=folder / f"summary-mermaid-{width}.png")
            diagram.click()
            preview = page.locator("#sceneViewer img")
            expect(preview).to_be_visible()
            page.get_by_role("button", name="Actual size").click()
            assert preview.evaluate("img => img.width === img.naturalWidth")
            page.keyboard.press("Escape")
        page.locator("#prDescToggle").click()
        expect(desc.locator("h3")).to_have_text("1. 统一聊天汇报、PR 与 Issue")
        expect(desc.locator("pre code")).to_have_text(["flowchart LR", "not a valid diagram"])
        desc.locator("summary").click()
        linked = desc.locator("details img")
        expect(linked).to_be_visible()
        assert linked.evaluate('''img => {
            const svg = new DOMParser().parseFromString(decodeURIComponent(img.src.split(',')[1]), 'image/svg+xml')
            return svg.querySelectorAll('.flowchart-link').length === 3 && svg.querySelectorAll('.cluster').length === 2
                && [...svg.querySelectorAll('.node rect')].some(rect => rect.style.fill === 'rgb(171, 243, 222)')
        }''')
        expect(unsafe).to_have_count(0)
        expect(desc.locator(".composer")).to_have_count(0)
        assert len(bundles) == 1
        for mode in ("preview", "full"):
            page.goto(url + f"?file=diagram.md&mode={mode}")
            expect(card.locator(".md-body img")).to_have_count(2)
            expect(card.locator(".md-body code.language-mermaid")).to_have_text("not a valid diagram")
        assert not errors, errors
        page.close()


def exercise_scene(browser, folder):
    with TemporaryDirectory() as tmp, fixture(Path(tmp)) as (url, cli, last, git, root):
        page = browser.new_page(viewport={"width": 1366, "height": 844})
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.set_default_timeout(5000)
        image = root / "path.png"
        page.set_content('<div style="width:600px;height:240px;background:#edf2fe">输入 → 处理 → 输出</div>')
        page.locator("div").screenshot(path=image)
        pins = [
            {
                "id": "input",
                "label": "输入",
                "x": 20,
                "y": 45,
                "text": "先读文档。",
                "commits": [last],
                "files": ["example.txt"],
            },
            {
                "id": "output",
                "label": "输出",
                "x": 80,
                "y": 45,
                "text": "核对结果。确认每一项输入都有对应的输出，检查处理前后的数值是否与示例一致，并记录需要进一步核实的差异。",
                "commits": [last],
                "files": ["example.txt"],
            },
        ]
        scene = {
            "id": "check",
            "title": "如何核对示例？",
            "context": "给定输入 <script>。",
            "visual": {"image": image.name, "alt": "从输入到输出"},
            "annotations": pins,
            "outcome": "结果应与示例一致。",
        }
        payload = root / "scene.json"
        write(payload, {"head": last, "scenes": [scene]})
        cli("update", payload, "--replace", "--image", image)
        page.goto(url)
        expect(page.locator(".scene-context")).to_contain_text("<script>")
        expect(page.locator(".scene-outcome")).to_contain_text(scene["outcome"])
        expect(page.locator(".topic-items")).to_have_count(0)
        picture = page.locator(".scene-map").get_by_alt_text("从输入到输出")
        viewer = page.get_by_role("dialog", name="Scene preview")
        expect(picture).to_have_js_property("naturalWidth", 600)
        source = picture.evaluate("img => img.src")
        response = page.request.get(source, headers={"Accept-Encoding": "gzip"})
        assert response.body() == image.read_bytes()
        assert "content-encoding" not in response.headers
        assert "immutable" in response.headers["cache-control"]
        tag = response.headers["etag"]
        assert tag == f'"{source.rsplit("/", 1)[1]}"'
        assert page.request.get(source, headers={"If-None-Match": tag}).status == 304
        for width in (1366, 360):
            page.set_viewport_size({"width": width, "height": 844})
            page.get_by_role("button", name="输入", exact=True).click()
            expect(page.locator(".scene-focus:visible")).to_contain_text("先读文档。")
            pin = page.get_by_role("button", name="输出", exact=True)
            pin.click()
            focus = page.locator(".scene-focus:visible")
            expect(focus).to_contain_text(pins[1]["text"])
            row = focus.locator("[data-comment-item]")
            row.hover()
            gaps = row.evaluate(
                """el => {
                    const card = el.closest('.scene-focus').getBoundingClientRect()
                    const row = el.getBoundingClientRect()
                    return [row.left - card.left, card.right - row.right]
                }"""
            )
            assert min(gaps) >= 0 and abs(gaps[0] - gaps[1]) < 1, gaps
            assert not row.get_attribute("title")
            bounds, target = picture.bounding_box(), pin.bounding_box()
            assert abs(target["x"] + target["width"] / 2 - bounds["x"] - bounds["width"] * 0.8) < 2
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            page.screenshot(path=folder / f"scene-{width}.png")
            scroll, before = page.evaluate("scrollY"), page.url
            picture.click()
            expect(viewer).to_be_visible()
            assert len(page.context.pages) == 1 and page.url == before
            expect(viewer.get_by_alt_text("从输入到输出")).to_have_js_property("naturalWidth", 600)
            assert width - 30 <= viewer.locator("img").bounding_box()["width"] <= width
            viewer.get_by_role("button", name="Actual size").click()
            assert viewer.locator("img").bounding_box()["width"] == 600
            viewer.get_by_role("button", name="Fit to screen").click()
            page.screenshot(path=folder / f"scene-preview-{width}.png")
            viewer.click(position={"x": 5, "y": 90})
            expect(viewer).to_be_hidden()
            expect(pin).to_have_attribute("aria-pressed", "true")
            assert page.evaluate("scrollY") == scroll
        posts = []
        page.on("request", lambda req: posts.append(req) if req.url.endswith("/api/comments") else None)
        page.locator('[data-comment-item="output"]').click()
        page.locator(".composer textarea").fill("预期是什么？")
        picture.click()
        expect(viewer).to_be_visible()
        page.keyboard.press("Escape")
        expect(viewer).to_be_hidden()
        expect(page.locator(".composer textarea")).to_have_value("预期是什么？")
        page.locator(".scene-open").press("Enter")
        viewer.get_by_role("button", name="Close preview").click()
        expect(viewer).to_be_hidden()
        expect(page.locator(".scene-open")).to_be_focused()
        updated = browser.new_page()
        updated.set_content('<div style="width:600px;height:240px;background:#dbf4ee">输入 → 校验 → 输出</div>')
        updated.locator("div").screenshot(path=image)
        updated.close()
        pins[1]["x"] = 65
        scene["annotations"] = [pins[1]]
        write(payload, {"head": last, "scenes": [scene]})
        cli("update", payload, "--replace", "--image", image)
        with page.expect_response(lambda r: r.url.endswith("/api/comments")) as response:
            page.locator('.composer [type="submit"]').click()
        assert response.value.status == 400
        expect(page.locator(".composer-err")).to_contain_text("Scene updated")
        expect(page.locator(".composer textarea")).to_have_value("预期是什么？")
        expect(page.locator(".scene-pin")).to_have_count(1)
        expect(picture).not_to_have_attribute("src", re.compile(".*" + tag.strip('"')))
        assert page.request.get(picture.evaluate("img => img.src")).body() == image.read_bytes()
        assert page.request.get(source, headers={"If-None-Match": tag}).status == 404
        bounds, target = picture.bounding_box(), pin.bounding_box()
        assert abs(target["x"] + target["width"] / 2 - bounds["x"] - bounds["width"] * 0.65) < 2
        assert not cli() and len(posts) == 1
        page.screenshot(path=folder / "scene-conflict.png")
        page.locator('.composer [type="submit"]').click()
        expect(page.locator(".scene-focus:visible .inline-thread")).to_contain_text("预期是什么？")
        assert len(posts) == 2 and not cli()[0]["outdated"]
        page.locator(".scene-focus:visible .file-chip").click()
        expect(card_loc(page, "example.txt")).to_be_visible()
        pins[1]["x"] = 75
        write(payload, {"head": last, "scenes": [scene]})
        cli("update", payload, "--replace", "--image", image)
        assert cli()[0]["outdated_reason"] == "item_changed"
        git("commit", "--amend", "-qm", "replace the only linked commit")
        page.goto(url)
        expect(page.locator(".scene-context")).to_contain_text("Outdated scene")
        expect(picture).to_be_visible()
        expect(page.locator(".topic-card [data-comment-item], .topic-read-btn, .topic-card .file-chip")).to_have_count(0)
        expect(page.locator(".scene-focus .inline-thread")).to_contain_text("预期是什么？")
        page.screenshot(path=folder / "scene-rewritten.png")
        assert not errors, errors
        page.close()


def exercise_desktop_pwa_install(browser, url):
    page = browser.new_page(viewport={"width": 1366, "height": 844})
    page.set_default_timeout(6000)
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on("response", lambda r: errors.append([r.status, r.url]) if _is_unexpected_http_error(r) else None)
    try:
        page.goto(url)
        expect(page.locator("#prTitle")).to_have_text("审阅使用说明")
        expect(page.locator('head link[rel="manifest"]')).to_have_attribute("href", "/manifest.webmanifest")
        expect(page.locator('head meta[name="application-name"]')).to_have_attribute("content", "Show Me Change")
        expect(page.locator('head meta[name="mobile-web-app-capable"]')).to_have_attribute("content", "yes")
        expect(page.locator('head meta[name="apple-mobile-web-app-capable"]')).to_have_attribute("content", "yes")
        man_resp = page.request.get(url + "/manifest.webmanifest")
        assert man_resp.status == 200
        assert "application/manifest+json" in man_resp.headers.get("content-type", "")

        install_btn = page.locator(".chrome-right #installAppBtn")
        expect(install_btn).to_be_hidden()
        page.evaluate(
            """() => {
                window.__pwaPromptCalls = 0
                const ev = new Event('beforeinstallprompt', { cancelable: true })
                ev.prompt = () => {
                    window.__pwaPromptCalls += 1
                    return Promise.resolve()
                }
                ev.userChoice = Promise.resolve({ outcome: 'dismissed', platform: 'web' })
                window.dispatchEvent(ev)
            }"""
        )
        expect(install_btn).to_be_visible()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        install_btn.click()
        assert page.evaluate("() => window.__pwaPromptCalls === 1")
        expect(install_btn).to_be_hidden()
        assert not errors, errors
    finally:
        page.close()

    standalone_page = browser.new_page(viewport={"width": 1366, "height": 844})
    standalone_page.set_default_timeout(6000)
    standalone_errors = []
    standalone_page.on("pageerror", lambda e: standalone_errors.append(str(e)))
    standalone_page.add_init_script(
        """(() => {
            const orig = window.matchMedia.bind(window)
            window.matchMedia = (q) => {
                if (q === '(display-mode: standalone)') {
                    return { matches: true, media: q, addEventListener() {}, removeEventListener() {} }
                }
                return orig(q)
            }
        })()"""
    )
    try:
        standalone_page.goto(url)
        expect(standalone_page.locator("body")).to_have_class(re.compile(r"\bis-standalone\b"))
        standalone_page.evaluate(
            """() => {
                const ev = new Event('beforeinstallprompt', { cancelable: true })
                ev.prompt = () => Promise.resolve()
                ev.userChoice = Promise.resolve({ outcome: 'accepted', platform: 'web' })
                window.dispatchEvent(ev)
            }"""
        )
        expect(standalone_page.locator("#installAppBtn")).to_be_hidden()
        assert not standalone_errors, standalone_errors
    finally:
        standalone_page.close()


def _run_viewport_suite(browser, out, width, height, *, doctor=False):
    folder = out / str(width)
    folder.mkdir()
    errors = []
    with TemporaryDirectory() as tmp, fixture(Path(tmp)) as (url, cli, last, git, root):
        page = browser.new_page(
            viewport={"width": width, "height": height},
            is_mobile=width < 780,
            has_touch=width < 780,
        )
        page.set_default_timeout(6000)
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on(
            "response",
            lambda r: errors.append([r.status, r.url]) if _is_unexpected_http_error(r) else None,
        )
        if doctor:
            page.goto(url)
            expect(page.locator("#prTitle")).to_have_text("审阅使用说明")
            return True
        exercise(page, url, cli, last, git, root, folder, width < 780)
        page.close()
        if width == 1366:
            exercise_pr_and_regressions(browser, url, folder)
            exercise_batch_diffs_commit_and_fallback(browser, url, last)
            exercise_lazy_inbox_jump(browser, folder)
            exercise_hub_single_shell(browser, url, folder)
            exercise_hub_pr_stacks_and_ready_group(browser, url, folder)
            exercise_linear_w9c_features(browser, folder)
            exercise_draft_boundaries(browser, folder)
            exercise_qa20_regressions(browser)
            exercise_scene(browser, folder)
            exercise_mermaid(browser, folder)
            exercise_desktop_pwa_install(browser, url)
        assert not errors, errors
    print(width, "OK")
    return False


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--doctor", action="store_true")
    args = parser.parse_args()
    out = Path(mkdtemp(prefix="show-me-change-ui-"))
    print(out, flush=True)
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        try:
            for width, height in ((390, 844), (1366, 844), (1440, 900)):
                if _run_viewport_suite(browser, out, width, height, doctor=args.doctor):
                    return
        finally:
            browser.close()


if __name__ == "__main__":
    main()
