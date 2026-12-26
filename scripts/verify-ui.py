#!/usr/bin/env python3
import argparse
import hashlib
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
    (root / path).write_text(
        "# 使用说明\n\n| 列一 | 列二 |\n|---|---|\n| `a_long_code_token_example` | 内容 |\n\n"
        + "".join(f"- 第 {i} 行的说明\n" for i in range(40))
    )
    git("add", ".")
    git("commit", "-qm", "补充使用说明")
    first = git("rev-parse", "HEAD")
    (root / "example.txt").write_bytes("示例内容\r\n第二行\r\n".encode())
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
            text="阅读使用说明和示例。",
            commits=[first, last],
            files=[path, "example.txt"],
        ),
        dict(
            common,
            id="example",
            text="运行示例。",
            commits=[last],
            files=["example.txt"],
        ),
    ]
    write(root / "summary.json", {"head": last, "items": items})
    run(*cli, "update", "summary.json")
    with sp.Popen([*cli, "serve", "--port", "0"], cwd=root, env=env, stdout=sp.PIPE, text=True) as server:
        try:
            url = server.stdout.readline().strip()
            assert urlsplit(url).hostname == "127.0.0.1"
            yield url, lambda *args: json.loads(run(*cli, *(args or ("comments",)))), first, last, git
        finally:
            server.terminate()
            server.wait(timeout=10)
    with socket.socket() as sock:
        assert sock.connect_ex(("127.0.0.1", urlsplit(url).port)) != 0


def exercise(page, url, cli, first, last, folder, mobile):
    def act(loc):
        if mobile:
            loc.tap()
        else:
            loc.click()

    page.goto(url)
    # Local review with topics defaults to outline (expanded by default, zero checkboxes/embedded diffs)
    expect(page.locator(".topic-card")).to_have_count(1)
    expect(page.locator(".topic-card")).to_contain_text("阅读使用说明和示例。")
    expect(page.locator("#more")).to_have_count(0)
    expect(page.locator("#toolbar")).to_have_count(0)
    expect(page.locator(".topic-card .patch")).to_have_count(0)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")

    # Add outline item comment (no commit select!)
    act(page.locator('[data-comment-item="guide"]'))
    expect(page.locator(".composer select")).to_have_count(0)
    page.locator(".composer textarea").fill("说明很清楚。")
    act(page.locator('.composer [type="submit"]'))
    expect(page.locator(".inline-thread")).to_contain_text("说明很清楚。")
    assert len(cli()) == 1

    # Click file chip to jump straight to files view
    act(page.locator('.file-chip[data-jump-file="docs/使用说明.md"]'))
    expect(page.locator("#diffBody")).to_contain_text("第 39 行的说明")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.screenshot(path=folder / "diff.png")

    # Toggle 全文 (Markdown renders cleanly with no horizontal table clip)
    if mobile:
        act(page.locator("#mMode"))
    else:
        act(page.locator('#modeSeg button[data-mode="full"]'))
    expect(page.locator("#mdBody h1")).to_have_text("使用说明")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.screenshot(path=folder / "md.png")

    # Back to diff, add line comment, mark file read
    if mobile:
        act(page.locator("#mMode"))
    else:
        act(page.locator('#modeSeg button[data-mode="diff"]'))
    expect(page.locator("#diffBody")).to_contain_text("使用说明")
    act(page.locator(".lno").first)
    page.locator(".composer textarea").fill("行内意见。")
    act(page.locator('.composer [type="submit"]'))
    expect(page.locator("#diffBody .inline-thread")).to_contain_text("行内意见。")

    # Mark file read
    read_btn = page.locator("#mRead" if mobile else "#readBtn")
    with page.expect_response("**/api/reviewed") as resp:
        act(read_btn)
    assert resp.value.ok
    expect(read_btn).to_have_attribute("aria-pressed", "true")

    # Single-select commit scope in-place (on desktop or outline)
    if not mobile:
        act(page.locator("#scopeToggle"))
        expect(page.locator("#scopePop .scope-opt")).to_have_count(3)
        act(page.locator(f'#scopePop [data-pick-commit="{last}"]'))
        expect(page.locator("#diffBody")).to_contain_text("示例内容")
        act(page.locator("#scopeClear"))
        expect(page.locator("#scopeToggle")).to_contain_text("2 次提交")

    # Inbox: resolve, filter, reply, delete
    act(page.locator("#inboxBtn"))
    expect(page.locator(".inbox-card")).to_have_count(2)
    cli("reply", "1", "--body", "已收到。")
    page.reload()
    expect(page.locator(".inbox-card").first).to_contain_text("Agent 已回复")
    act(page.locator('.inbox-card [data-resolve="1"]'))
    expect(page.locator(".inbox-card")).to_have_count(1)
    act(page.locator('#inboxSeg button[data-inbox="resolved"]'))
    expect(page.locator(".inbox-card")).to_have_count(1)
    act(page.locator('.inbox-card [data-delete="1"]'))
    expect(page.locator(".inbox-card")).to_have_count(0)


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
                with TemporaryDirectory() as tmp, fixture(Path(tmp)) as (url, cli, first, last, _git):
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
                    exercise(page, url, cli, first, last, folder, width < 780)
                    page.close()
                    assert not errors, errors
                print(width, "OK")
        finally:
            browser.close()


if __name__ == "__main__":
    main()
