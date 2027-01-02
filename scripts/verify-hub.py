#!/usr/bin/env python3
import json
import os
import re
import subprocess as sp
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from tempfile import TemporaryDirectory, mkdtemp

from playwright.sync_api import expect, sync_playwright
from verify_inventory import write_inventory

APP = Path(__file__).resolve().parents[1]


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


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


def main():
    out = Path(mkdtemp(prefix="show-me-change-hub-"))
    print(out, flush=True)
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        root = Path(tmp)
        dev = root / "dev"
        private = root / "private"
        dev.mkdir()
        private.mkdir()
        env = dict(
            os.environ,
            PATH=f"{root}:{os.environ['PATH']}",
            GIT_CONFIG_GLOBAL=os.devnull,
            GIT_CONFIG_NOSYSTEM="1",
            GIT_ALLOW_PROTOCOL="file",
            GIT_CONFIG_COUNT="1",
            GIT_CONFIG_KEY_0=f"url.{(root / 'beta').as_uri()}.insteadOf",
            GIT_CONFIG_VALUE_0="https://github.com/team/remote.git",
            HOME=str(root),
        )
        write_inventory(root, "demo/alpha", "demo/beta")
        gh = root / "gh"
        gh.write_text("""#!/usr/bin/env python3
import json, sys
from pathlib import Path

args = sys.argv[1:]
if args[:2] == ["api", "graphql"]:
    if not any(v.startswith("name=") for v in args):
        root = Path(__file__).parent
        inventory = json.loads((root / "inventory.json").read_text())
        if "errors" in inventory:
            print(json.dumps(inventory))
            sys.exit(0)
        for node in inventory["data"]["viewer"]["repositories"]["nodes"]:
            name = node["nameWithOwner"].split("/")[1]
            if name == "remote":
                continue
            rows = json.loads((root / name / "prs.json").read_text())
            opened = [p for p in rows if p["state"] == "OPEN"]
            node["open"] = {"nodes": opened, "totalCount": len(opened)}
            node["isArchived"] = False
            node["pullRequests"] = {"totalCount": len(rows), "nodes": [{"updatedAt": max(p["updatedAt"] for p in rows)}]}
        print(json.dumps(inventory))
        sys.exit(0)
    name = next(v[5:] for v in args if v.startswith("name="))
    if (Path(__file__).parent / f"fail_{name}").exists():
        sys.stderr.write("simulated sync failure\\n")
        sys.exit(1)
    if name == "remote" and (Path(__file__).parent / "delay").exists():
        import time
        time.sleep(1.5)
    rows = json.loads((Path(__file__).parent / name / "prs.json").read_text())
    print(
        json.dumps(
            {
                "data": {
                    "repository": {
                        "isArchived": False,
                        "pullRequests": {
                            "nodes": rows,
                            "pageInfo": {"hasNextPage": False, "endCursor": None},
                        },
                    }
                }
            }
        )
    )
elif args[:2] == ["pr", "view"]:
    if args[2] == "81":
        pr = next(row for row in json.loads(Path("prs.json").read_text()) if row["number"] == 81)
        pr["author"]["is_bot"] = True
        print(json.dumps(pr))
    elif "team/remote" in args:
        print((Path(__file__).parent / "remote/pr.json").read_text())
    else:
        print(Path("pr.json").read_text())
elif args[:2] == ["repo", "view"]:
    print(json.dumps({"isArchived": False, "viewerPermission": "ADMIN"}))
elif args[:2] in (["pr", "close"], ["pr", "reopen"], ["pr", "merge"]):
    new_state = {"close": "CLOSED", "reopen": "OPEN", "merge": "MERGED"}[args[1]]
    pr_num = int(args[2])
    pr_file = Path("pr.json")
    pr = json.loads(pr_file.read_text())
    pr["state"] = new_state
    pr_file.write_text(json.dumps(pr))
    prs_file = Path("prs.json")
    if prs_file.exists():
        rows = json.loads(prs_file.read_text())
        for row in rows:
            if row.get("number") == pr_num:
                row["state"] = new_state
        prs_file.write_text(json.dumps(rows))
else:
    sys.exit(1)
""")
        gh.chmod(0o755)

        def cmd(repo, *args):
            return sp.check_output(args, cwd=repo, env=env, text=True).strip()

        def cli(repo, *args):
            return json.loads(
                cmd(repo, sys.executable, APP / "scripts/review.py", "--review", "pr-12", *args)
            )

        def hub_cli(command, *args):
            return json.loads(
                cmd(
                    root,
                    sys.executable,
                    APP / "scripts/hub.py",
                    "--root",
                    dev,
                    "--data",
                    root / "data",
                    "--cache",
                    root / "cache",
                    command,
                    "--root",
                    private,
                    *args,
                )
            )

        beta_base = beta_head = None
        for key in ("alpha", "beta"):
            repo = root / key
            repo.mkdir()
            directory = dev if key == "alpha" else private
            (directory / key).symlink_to(repo, target_is_directory=True)

            def git(*args, repo=repo):
                return cmd(repo, "git", *args)

            git("init", "-q", "-b", "main")
            git("config", "user.name", "Test")
            git("config", "user.email", "demo@example.invalid")
            git("remote", "add", "origin", f"https://github.com/demo/{key}.git")
            git("commit", "-qm", "base", "--allow-empty")
            base = git("rev-parse", "HEAD")
            git("switch", "-qc", "topic")
            (repo / "old.txt").write_text("removed in next commit")
            git("add", "old.txt")
            git("commit", "-qm", "临时改动")
            (repo / "old.txt").unlink()
            (repo / "doc.md").write_text(
                f"---\nname: {key}\ndescription: <strong>示例</strong>\n---\n# {key} 改后的全文\n"
            )
            git("add", "-A")
            git("commit", "-qm", "更新说明")
            head = git("rev-parse", "HEAD")
            if key == "beta":
                beta_base, beta_head = base, head
            title = "alpha 示例改动" if key == "alpha" else "beta 关联 alpha 示例改动"
            updated_at = "2026-01-01T01:00:00Z" if key == "alpha" else "2026-01-01T00:00:00Z"
            pr = {
                "number": 12,
                "state": "OPEN",
                "isDraft": False,
                "title": title,
                "url": f"https://github.com/demo/{key}/pull/12",
                "headRefOid": head,
                "baseRefOid": base,
                "baseRefName": "main",
                "headRefName": "topic",
                "author": {"login": "demo", "__typename": "User"},
                "updatedAt": updated_at,
                "additions": 1,
                "deletions": 0,
                "changedFiles": 1,
            }
            merged = dict(
                pr,
                number=10,
                state="MERGED",
                title=key + " 历史合并",
                updatedAt="2025-12-01T00:00:00Z",
            )
            (repo / "pr.json").write_text(json.dumps(pr))
            rows = [pr, merged]
            if key == "alpha":
                for number, state in enumerate(("OPEN", "OPEN", "MERGED", "CLOSED"), 81):
                    rows.append(dict(
                        pr, number=number, title=f"Automation {number}", state=state,
                        url=f"https://github.com/demo/alpha/pull/{number}",
                        author={"__typename": "Bot", "login": "auto-maintainer"},
                        headRefName=f"dependency-{number}", updatedAt="2026-05-01T00:00:00Z",
                        mergeStateStatus="CLEAN" if number == 81 else "UNKNOWN",
                    ))
            (repo / "prs.json").write_text(json.dumps(rows))
            if key == "alpha":
                cli(repo, "init", "--pr", "12")
                (repo / "items.json").write_text(
                    json.dumps(
                        {
                            "head": head,
                            "items": [
                                {
                                    "id": "topic",
                                    "group": "打开文档就能看到示例。",
                                    "section": "新手入门",
                                    "text": "首页增加一段例子。",
                                    "commits": [head],
                                    "files": ["doc.md"],
                                }
                            ],
                        }
                    )
                )
                cli(repo, "update", "items.json")
            else:
                # Non-PR local review on disk must NOT appear in pure PR Hub
                cli(repo, "init", "--base", "main", "--head", "topic", "--title", "同名本地记录")

        duplicate = private / "second-alpha"
        cmd(private, "git", "init", "-q", duplicate)
        cmd(duplicate, "git", "remote", "add", "origin", "git@github.com:Demo/alpha.git")
        listed = hub_cli("list")
        assert [(r["repo"], Path(r["repo_path"])) for r in listed] == [
            ("demo/alpha", root / "alpha"),
            ("demo/beta", root / "beta"),
        ], listed

        with sp.Popen(
            [
                sys.executable,
                APP / "scripts/hub.py",
                "--root",
                dev,
                "--root",
                private,
                "--data",
                root / "data",
                "--cache",
                root / "cache",
                "--port",
                "0",
            ],
            env=env,
            stdout=sp.PIPE,
            text=True,
        ) as server:
            try:
                url = server.stdout.readline().strip()
                snapshot = wait_hub_ready(url, {"demo/alpha", "demo/beta"})
                assert [r["name"] for r in snapshot["repositories"]] == ["demo/alpha", "demo/beta"]
                b = pw.chromium.launch()
                errors = []

                def open_mobile_hub(width, height=844):
                    page = b.new_page(
                        viewport={"width": width, "height": height},
                        is_mobile=width < 780,
                        has_touch=width < 780,
                    )
                    page.set_default_timeout(6000)
                    page.on("pageerror", lambda e: errors.append(str(e)))
                    page.on("response", lambda r: errors.append([r.status, r.url]) if r.status >= 400 else None)
                    page.goto(url)
                    expect(page.locator("#hubSidebar")).to_be_visible()
                    expect(page.locator("body")).to_have_class(re.compile(r"\bhub-list-only\b"))
                    expect(page.locator("#hubList .hub-pr-item").first).to_be_visible()
                    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                    page.screenshot(path=out / f"{width}x{height}.png")
                    return page

                # 1. Desktop '/' auto-loads left Reviews sidebar + first Open PR (demo/alpha#12), 0 Local cards
                desktop = b.new_page(viewport={"width": 1440, "height": 900})
                desktop.set_default_timeout(6000)
                desktop.on("pageerror", lambda e: errors.append(str(e)))
                desktop.on("response", lambda r: errors.append([r.status, r.url]) if r.status >= 400 else None)
                state_requests = []
                desktop.on("request", lambda r: state_requests.append(r.url) if "/api/state" in r.url else None)
                resp_home = desktop.goto(url)
                assert "no-store" in (resp_home.headers.get("cache-control") or ""), resp_home.headers
                expect(desktop.locator("#hubSidebar")).to_be_visible()
                expect(desktop.locator('[data-hub-group="open"] .hub-pr-item')).to_have_count(2)
                expect(desktop.locator('[data-hub-group="merged"] .hub-pr-item')).to_have_count(2)
                expect(desktop.locator('[data-hub-group="closed"]')).to_have_class(re.compile(r"\bis-collapsed\b"))
                expect(desktop.locator("#prTitle")).to_have_text("alpha 示例改动")
                assert "/r/demo/alpha/pr/12/" in desktop.url, desktop.url
                expect(
                    desktop.locator('[data-hub-group="open"] .hub-pr-item[data-hub-repo="demo/alpha"][data-hub-pr="12"]')
                ).to_have_class(re.compile(r"\bis-active\b"))
                expect(desktop.locator("#hubSyncBtn")).not_to_have_class(re.compile(r"\bspin\b"))
                expect(desktop.locator("#prActions button", has_text="Approve")).to_have_count(0)
                expect(desktop.locator("#prGhBtn")).to_have_attribute("href", "https://github.com/demo/alpha/pull/12")
                expect(desktop.locator('a[href*="/local/"]')).to_have_count(0)
                expect(desktop.locator("#hubList")).not_to_contain_text("同名本地记录")
                assert desktop.evaluate("document.documentElement.scrollWidth <= innerWidth")
                desktop.screenshot(path=out / "1440x900.png")
                assert not any("/pr/8" in req for req in state_requests), state_requests
                verify_bot_filter(desktop, out, hub_cli, url)

                # PR pill dropdown menu opens & closes cleanly via Escape
                desktop.locator("#prGhBtn").click()
                expect(desktop.locator("#prPillMenu")).to_be_visible()
                expect(desktop.locator("#prPillMenu")).to_contain_text("Open in GitHub")
                expect(desktop.locator("#prPillMenu")).to_contain_text("Copy checkout command")
                desktop.keyboard.press("Escape")
                expect(desktop.locator("#prPillMenu")).to_have_count(0)

                # Focus toggle (⤢) collapses sidebar & expands workspace (>=95% width), then restores ~260px
                before_sb = desktop.locator("#hubSidebar").bounding_box()
                assert before_sb and 250 <= before_sb["width"] <= 270, before_sb
                desktop.locator("#focusToggleBtn").click()
                expect(desktop.locator("#hubSidebar")).to_be_hidden()
                collapsed_ws = desktop.locator("#workspacePane").bounding_box()
                assert collapsed_ws and collapsed_ws["width"] >= 1440 * 0.95, collapsed_ws
                desktop.locator("#focusToggleBtn").click()
                expect(desktop.locator("#hubSidebar")).to_be_visible()
                restored_sb = desktop.locator("#hubSidebar").bounding_box()
                assert restored_sb and 250 <= restored_sb["width"] <= 270, restored_sb

                # 2. ?prefetch=1 on uninitialized beta#12 returns 204 and does NOT create sqlite on disk
                beta_store = root / "beta/.git/show-me-change"
                assert sorted(p.name for p in beta_store.iterdir()) == ["pr-12.sqlite3"]
                pf = desktop.request.get(url + "/r/demo/beta/pr/12/api/state?prefetch=1")
                assert pf.status == 204, pf.status
                desktop.locator('.hub-pr-item[data-hub-repo="demo/beta"][data-hub-pr="12"]').hover()
                desktop.wait_for_timeout(320)
                assert sorted(p.name for p in beta_store.iterdir()) == ["pr-12.sqlite3"]

                # 3. Clicking another PR switches workspace with ZERO full-page reload (pushState + popstate)
                desktop.evaluate("() => { window.__hubShellToken = 'same-doc' }")
                desktop.locator('.hub-pr-item[data-hub-repo="demo/beta"][data-hub-pr="12"]').click()
                expect(desktop.locator("#prTitle")).to_have_text("beta 关联 alpha 示例改动")
                assert "/r/demo/beta/pr/12/" in desktop.url, desktop.url
                expect(
                    desktop.locator('.hub-pr-item[data-hub-repo="demo/beta"][data-hub-pr="12"]')
                ).to_have_class(re.compile(r"\bis-active\b"))
                assert desktop.evaluate("() => window.__hubShellToken") == "same-doc"

                desktop.go_back()
                expect(desktop.locator("#prTitle")).to_have_text("alpha 示例改动")
                assert "/r/demo/alpha/pr/12/" in desktop.url, desktop.url
                assert desktop.evaluate("() => window.__hubShellToken") == "same-doc"

                # Rapid 0ms consecutive PR switches settle cleanly without getting stuck on Loading...
                beta_item = desktop.locator('.hub-pr-item[data-hub-repo="demo/beta"][data-hub-pr="12"]')
                alpha_item = desktop.locator('.hub-pr-item[data-hub-repo="demo/alpha"][data-hub-pr="12"]')
                beta_item.click()
                alpha_item.click()
                beta_item.click()
                alpha_item.click()
                expect(desktop.locator("#prTitle")).to_have_text("alpha 示例改动")
                expect(desktop.locator(".overview-layout")).to_be_visible()
                expect(desktop.locator("#root")).not_to_contain_text("Loading...")
                assert "/r/demo/alpha/pr/12/" in desktop.url, desktop.url
                assert desktop.evaluate("() => window.__hubShellToken") == "same-doc"

                # 4. Routing robustness: missing trailing slash -> 301, ALL /local/ routes -> 404 (English)
                opener = urllib.request.build_opener(NoRedirect)
                try:
                    opener.open(url + "/r/demo/alpha/pr/12?view=outline")
                    raise AssertionError("expected 301 redirect")
                except urllib.error.HTTPError as exc:
                    assert exc.code == 301, exc.code
                    assert exc.headers.get("Location") == "/r/demo/alpha/pr/12/?view=outline", exc.headers
                for bad_url in (
                    "/r/demo/alpha/local/not-a-real-review/",
                    "/r/demo/beta/local/pr-12/",
                    "/r/demo/beta/local/pr-12",
                    "/r/demo/missing/pr/1/",
                    "/r/demo/alpha/pr/99999/api/state",
                ):
                    try:
                        opener.open(url + bad_url)
                        raise AssertionError(f"expected 404 for {bad_url}")
                    except urllib.error.HTTPError as exc:
                        assert exc.code == 404, (bad_url, exc.code)
                        err_body = exc.read().decode("utf-8")
                        assert not re.search(r"[\u4e00-\u9fff]", err_body), (bad_url, err_body)

                # 5. ETag 304 on /api/pulls?scope=open&slim=1 (no non-PR entries in local, counts present)
                r1 = desktop.request.get(url + "/api/pulls?scope=open&slim=1")
                assert r1.ok and r1.headers.get("etag")
                j1 = r1.json()
                assert all(p["state"] == "OPEN" for repo in j1["repositories"] for p in repo["prs"])
                assert all("headRefOid" not in p for repo in j1["repositories"] for p in repo["prs"])
                assert all(
                    "mergedCount" in repo and "closedCount" in repo and "historyCount" in repo
                    for repo in j1["repositories"]
                ), j1
                assert all(
                    info.get("pr") is not None
                    for repo in j1["repositories"]
                    for info in repo["local"].values()
                ), j1
                r2 = desktop.request.get(
                    url + "/api/pulls?scope=open&slim=1",
                    headers={"If-None-Match": r1.headers["etag"]},
                )
                assert r2.status == 304

                # 6. Open / Merged / Closed groups + exact repo capsule filter + search/Esc
                expect(desktop.locator('[data-hub-group="merged"]')).to_contain_text("alpha 历史合并")
                desktop.locator('[data-hub-toggle-group="closed"]').click()
                expect(desktop.locator('[data-hub-group="closed"]')).not_to_have_class(re.compile(r"\bis-collapsed\b"))
                desktop.locator('[data-hub-toggle-group="closed"]').click()
                expect(desktop.locator('[data-hub-group="closed"]')).to_have_class(re.compile(r"\bis-collapsed\b"))

                desktop.locator('.hub-repo-pill[data-hub-repo-filter="demo/alpha"]').first.click()
                expect(desktop.locator("#hubFilterBar")).to_be_visible()
                expect(desktop.locator("#hubFilterBar")).to_contain_text("demo/alpha")
                expect(desktop.locator('[data-hub-group="open"] .hub-pr-item')).to_have_count(1)
                expect(desktop.locator('[data-hub-group="open"] .hub-pr-item')).to_contain_text("alpha 示例改动")
                desktop.locator("#hubClearRepo").click()
                expect(desktop.locator("#hubFilterBar")).to_be_hidden()
                expect(desktop.locator('[data-hub-group="open"] .hub-pr-item')).to_have_count(2)

                search = desktop.locator("#hubSearchInput")
                search.fill("alpha #12")
                expect(desktop.locator('[data-hub-group="open"] .hub-pr-item')).to_have_count(2)
                search.press("Escape")
                expect(search).to_have_value("")
                expect(desktop.locator('[data-hub-group="open"] .hub-pr-item')).to_have_count(2)

                # 7. Sync failure popover: 2nd click on Sync does NOT misfire sync, outside click does not click-through
                (root / "fail_beta").write_text("1")
                desktop.locator("#hubSyncBtn").click()
                expect(desktop.locator("#hubFailDot")).to_be_visible()
                expect(desktop.locator("#hubSyncBtn")).not_to_have_class(re.compile(r"\bspin\b"))

                sync_posts = []
                desktop.on(
                    "request",
                    lambda r: sync_posts.append(r.url)
                    if r.method == "POST" and r.url.endswith("/api/sync")
                    else None,
                )
                # 1st click opens failure popover dynamically anchored inside sidebar without triggering sync
                desktop.locator("#hubSyncBtn").click()
                expect(desktop.locator("#hubSyncPop")).to_be_visible()
                expect(desktop.locator("#hubSyncPop")).to_contain_text("demo/beta")
                sb_box = desktop.locator("#hubSidebar").bounding_box()
                pop_box = desktop.locator("#hubSyncPop").bounding_box()
                assert sb_box and pop_box and pop_box["x"] + pop_box["width"] <= sb_box["x"] + sb_box["width"] + 4, (
                    sb_box,
                    pop_box,
                )
                assert len(sync_posts) == 0, sync_posts

                # 2nd click on Sync coordinates while popover is open closes popover and must NOT fire /api/sync
                sync_box = desktop.locator("#hubSyncBtn").bounding_box()
                desktop.mouse.click(sync_box["x"] + sync_box["width"] / 2, sync_box["y"] + sync_box["height"] / 2)
                expect(desktop.locator("#hubSyncPop")).to_be_hidden()
                desktop.wait_for_timeout(150)
                assert len(sync_posts) == 0, f"Second click on Sync misfired /api/sync: {sync_posts}"

                # Keyboard 2nd Enter on focused #hubSyncBtn closes #hubSyncPop with 0 POST /api/sync
                desktop.locator("#hubSyncBtn").focus()
                desktop.keyboard.press("Enter")
                expect(desktop.locator("#hubSyncPop")).to_be_visible()
                desktop.keyboard.press("Enter")
                expect(desktop.locator("#hubSyncPop")).to_be_hidden()
                desktop.wait_for_timeout(150)
                assert len(sync_posts) == 0, f"Keyboard 2nd Enter on Sync misfired /api/sync: {sync_posts}"

                # Outside click over another PR row closes popover without switching PR
                desktop.locator("#hubSyncBtn").click()
                expect(desktop.locator("#hubSyncPop")).to_be_visible()
                beta_box = desktop.locator('.hub-pr-item[data-hub-repo="demo/beta"][data-hub-pr="12"]').bounding_box()
                desktop.mouse.click(beta_box["x"] + beta_box["width"] / 2, beta_box["y"] + beta_box["height"] / 2)
                expect(desktop.locator("#hubSyncPop")).to_be_hidden()
                assert "/r/demo/alpha/pr/12/" in desktop.url, desktop.url
                assert len(sync_posts) == 0, sync_posts

                # Remove failure, click Retry sync inside popover -> succeeds and clears fail dot
                (root / "fail_beta").unlink()
                desktop.locator("#hubSyncBtn").click()
                expect(desktop.locator("#hubSyncPop")).to_be_visible()
                desktop.locator("#hubRetrySyncBtn").click()
                expect(desktop.locator("#hubFailDot")).to_be_hidden()
                expect(desktop.locator("#hubSyncBtn")).not_to_have_class(re.compile(r"\bspin\b"))
                assert len(sync_posts) == 1, sync_posts

                # 8. Hover-only Markdown diff preview toggle + left-gutter 💬 Draft comment + Reviewed + CLI regression
                desktop.locator('#viewSwitch button[data-view="files"]').click()
                doc_card = desktop.locator('.file-card[data-file="doc.md"]')
                expect(doc_card.locator(".file-body")).to_contain_text("alpha 改后的全文")
                desktop.mouse.move(10, 10)
                desktop.wait_for_timeout(200)
                hub_float_off = doc_card.locator(".card-float-tools").evaluate(
                    "el => ({ opacity: getComputedStyle(el).opacity, pe: getComputedStyle(el).pointerEvents })"
                )
                assert hub_float_off == {"opacity": "0", "pe": "none"}, hub_float_off
                doc_card.hover()
                desktop.wait_for_timeout(180)
                expect(
                    doc_card.locator('.float-mode-pill[data-card-mode="doc.md"] button[data-set-mode="diff"]')
                ).to_have_attribute("data-tip", "Show source diff")
                expect(
                    doc_card.locator('.float-mode-pill[data-card-mode="doc.md"] button[data-set-mode="preview"]')
                ).to_have_attribute("data-tip", "Show Markdown preview")
                doc_card.locator('.float-mode-pill[data-card-mode="doc.md"] button[data-set-mode="preview"]').click()
                expect(doc_card.locator(".md-body.is-md-preview h1")).to_have_text("alpha 改后的全文")
                doc_card.hover()
                doc_card.locator('.float-mode-pill[data-card-mode="doc.md"] button[data-set-mode="diff"]').click()
                expect(doc_card.locator(".diff-body")).to_contain_text("alpha 改后的全文")
                expect(doc_card.locator('[data-card-read="doc.md"]')).to_contain_text("Reviewed")
                # Clicking diff code text must NOT open Draft composer; left gutter hover 💬 triggers Draft card
                doc_card.locator(".diff-body .dline .code").first.click()
                expect(doc_card.locator(".composer")).to_have_count(0)
                first_dline = doc_card.locator(".diff-body .dline").first
                first_dline.hover()
                expect(first_dline.locator(".line-comment-btn")).to_be_visible()
                first_dline.locator(".lno").click()
                expect(doc_card.locator(".composer")).to_be_visible()
                expect(doc_card.locator(".composer .composer-mode-pill")).to_contain_text("Comment")
                expect(doc_card.locator('.composer [type="submit"]')).to_be_disabled()
                doc_card.locator(".composer textarea").fill("请补一个金额示例。")
                expect(doc_card.locator('.composer [type="submit"]')).to_be_enabled()
                doc_card.locator('.composer [type="submit"]').click()
                expect(doc_card.locator(".inline-thread")).to_contain_text("请补一个金额示例。")
                doc_card.locator('[data-card-read="doc.md"]').click()
                expect(doc_card.locator('[data-card-read="doc.md"]')).to_have_attribute("aria-pressed", "true")
                expect(doc_card).to_have_class(re.compile(r"\bis-collapsed\b"))
                expect(doc_card.locator(".card-float-tools")).to_be_hidden()
                desktop.locator('#viewSwitch button[data-view="outline"]').click()
                expect(desktop.locator(".topic-card")).to_have_count(1)
                expect(desktop.locator(".topic-card")).to_contain_text("首页增加一段例子。")

                inbox_agent = hub_cli("inbox", "--awaiting", "agent")
                assert (
                    len(inbox_agent) == 1
                    and inbox_agent[0]["slug"] == "pr-12"
                    and inbox_agent[0]["awaiting_agent"] == 1
                ), inbox_agent
                assert inbox_agent[0]["title"] == "alpha 示例改动", inbox_agent
                assert inbox_agent[0]["state"] == "OPEN" and inbox_agent[0]["repoArchived"] is False, inbox_agent
                assert hub_cli("inbox", "--awaiting", "human") == []

                anchored = cli(root / "alpha", "comments")[0]
                assert anchored["base"] and anchored["head"] == anchored["commit"]
                cli(root / "alpha", "reply", str(anchored["id"]), "--body", "已补充金额示例，请复核。")

                inbox_human = hub_cli("inbox", "--awaiting", "human")
                assert (
                    len(inbox_human) == 1
                    and inbox_human[0]["awaiting_human"] == 1
                    and inbox_human[0]["reviewed_files"] == 1
                ), inbox_human
                assert inbox_human[0]["title"] == "alpha 示例改动", inbox_human
                assert inbox_human[0]["state"] == "OPEN" and inbox_human[0]["repoArchived"] is False, inbox_human
                assert hub_cli("inbox", "--awaiting", "agent") == []

                listed = hub_cli("list")
                assert {r["repo"] for r in listed} == {"demo/alpha", "demo/beta"}, listed
                assert all("local" not in r for r in listed), listed
                alpha_entry = next(r for r in listed if r["repo"] == "demo/alpha")
                assert alpha_entry["prs"][0]["state"] == "OPEN", alpha_entry
                assert alpha_entry["prs"][0]["awaiting_human"] == 1 and alpha_entry["prs"][0]["reviewed_files"] == 1
                assert alpha_entry["prs"][0]["total_files"] == 1

                # Ephemeral file old.txt must be excluded consistently across status --summary, review list, and Hub
                alpha_sum = cli(root / "alpha", "status", "--summary")
                assert alpha_sum["files"] == {"total": 1, "read": ["doc.md"], "unread": [], "stale": []}, alpha_sum
                assert alpha_sum["pr"] == 12 and alpha_sum["pr_meta"]["state"] == "OPEN", alpha_sum
                assert alpha_sum["pr_meta"]["isArchived"] is False, alpha_sum
                alpha_rev_list = json.loads(cmd(root / "alpha", sys.executable, APP / "scripts/review.py", "list"))
                assert alpha_rev_list[0]["reviewed_files"] == 1 and alpha_rev_list[0]["total_files"] == 1, alpha_rev_list

                desktop.reload()
                alpha_row = desktop.locator('[data-hub-group="open"] .hub-pr-item[data-hub-repo="demo/alpha"][data-hub-pr="12"]')
                expect(alpha_row.locator(".hub-sig.is-review")).to_have_text("Needs review")
                expect(alpha_row).to_contain_text("1 comment")
                expect(alpha_row).to_contain_text("✓ Reviewed")

                # Verify ready=true after resolve & merged PR excluded from hub list
                cli(root / "alpha", "resolve", str(anchored["id"]))
                alpha_ready = cli(root / "alpha", "status", "--summary")
                assert alpha_ready["ready"] is True and alpha_ready["files"]["unread"] == [], alpha_ready

                merged_pr_json = json.loads((root / "alpha/prs.json").read_text())[1]
                (root / "alpha/pr.json").write_text(json.dumps(merged_pr_json))
                cmd(root / "alpha", sys.executable, APP / "scripts/review.py", "--review", "pr-10", "init", "--pr", "10")
                listed_after_merged = hub_cli("list")
                alpha_prs_after = next(r for r in listed_after_merged if r["repo"] == "demo/alpha")["prs"]
                assert [p["number"] for p in alpha_prs_after] == [12], alpha_prs_after
                alpha_pr12 = json.loads((root / "alpha/prs.json").read_text())[0]
                (root / "alpha/pr.json").write_text(json.dumps(alpha_pr12))

                # 9. Close / Reopen / Merge immediately move PR across left Reviews sidebar groups (NO manual reload!)
                desktop.evaluate("() => { window.__hubNoReload = 'yes' }")
                desktop.locator("#prMergeMenuBtn").click()
                expect(desktop.locator("#prMergePop")).to_be_visible()
                desktop.locator("#prCloseMenuBtn").click()
                expect(desktop.locator("#prCloseConfirmPop")).to_be_visible()
                desktop.locator("#prCloseConfirmBtn").click()
                expect(desktop.locator("#ovStatusValue")).to_contain_text("Closed")
                expect(desktop.locator("#prReopenBtn")).to_be_visible()
                expect(
                    desktop.locator('[data-hub-group="open"] .hub-pr-item[data-hub-repo="demo/alpha"][data-hub-pr="12"]')
                ).to_have_count(0)
                desktop.locator('[data-hub-toggle-group="closed"]').click()
                expect(
                    desktop.locator('[data-hub-group="closed"] .hub-pr-item[data-hub-repo="demo/alpha"][data-hub-pr="12"]')
                ).to_be_visible()
                assert desktop.evaluate("() => window.__hubNoReload") == "yes"

                desktop.locator("#prReopenBtn").click()
                expect(desktop.locator("#ovStatusValue")).to_contain_text("Open")
                expect(desktop.locator("#prMergeTrigger")).to_be_visible()
                expect(
                    desktop.locator('[data-hub-group="open"] .hub-pr-item[data-hub-repo="demo/alpha"][data-hub-pr="12"]')
                ).to_be_visible()
                expect(
                    desktop.locator('[data-hub-group="closed"] .hub-pr-item[data-hub-repo="demo/alpha"][data-hub-pr="12"]')
                ).to_have_count(0)
                assert desktop.evaluate("() => window.__hubNoReload") == "yes"

                desktop.locator("#prMergeTrigger").click()
                expect(desktop.locator("#prMergeConfirmPop")).to_be_visible()
                desktop.locator("#prMergeConfirmBtn").click()
                expect(desktop.locator("#ovStatusValue")).to_contain_text("Merged")
                expect(
                    desktop.locator('[data-hub-group="open"] .hub-pr-item[data-hub-repo="demo/alpha"][data-hub-pr="12"]')
                ).to_have_count(0)
                expect(
                    desktop.locator('[data-hub-group="merged"] .hub-pr-item[data-hub-repo="demo/alpha"][data-hub-pr="12"]')
                ).to_be_visible()
                expect(desktop.locator("#hubSyncBtn")).not_to_have_class(re.compile(r"\bspin\b"))
                assert desktop.evaluate("() => window.__hubNoReload") == "yes"

                # Manifest asset is linked, served with desktop PWA fields, and localhost loopback works
                expect(desktop.locator('head link[rel="manifest"]')).to_have_attribute("href", "/manifest.webmanifest")
                man_resp = desktop.request.get(url + "/manifest.webmanifest")
                assert man_resp.status == 200
                assert "application/manifest+json" in man_resp.headers.get("content-type", "")
                man_json = man_resp.json()
                assert man_json["display"] == "standalone"
                assert "focus-existing" in man_json.get("launch_handler", {}).get("client_mode", [])
                localhost_url = url.replace("http://127.0.0.1:", "http://localhost:")
                assert desktop.request.get(localhost_url + "/").status == 200
                assert desktop.request.get(localhost_url + "/manifest.webmanifest").status == 200

                # Desktop PWA in-app quick-install button lifecycle in Hub sidebar header
                install_btn = desktop.locator("#hubHead #installAppBtn")
                expect(install_btn).to_be_hidden()
                desktop.evaluate(
                    """() => {
                        window.__pwaPromptCalls = 0
                        const ev = new Event('beforeinstallprompt', { cancelable: true })
                        ev.prompt = () => {
                            window.__pwaPromptCalls += 1
                            return Promise.resolve()
                        }
                        ev.userChoice = Promise.resolve({ outcome: 'accepted', platform: 'web' })
                        window.dispatchEvent(ev)
                    }"""
                )
                expect(install_btn).to_be_visible()
                assert desktop.evaluate("document.documentElement.scrollWidth <= innerWidth")
                desktop.screenshot(path=out / "1440x900-install-ready.png")
                install_btn.click()
                assert desktop.evaluate("() => window.__pwaPromptCalls === 1")
                expect(install_btn).to_be_hidden()
                desktop.evaluate("() => window.dispatchEvent(new Event('appinstalled'))")
                expect(desktop.locator("#toast")).to_contain_text("App installed")

                # 10. Mobile 390 / 320 / 844x390 drawer, frontmatter XSS, and zero overflow
                phone = open_mobile_hub(390, 844)
                phone.get_by_label("Show bots").tap()
                expect(phone.locator('[data-hub-pr="81"]')).to_be_visible()
                phone.get_by_label("Show bots").tap()
                expect(phone.locator('[data-hub-pr="81"]')).to_have_count(0)
                phone.locator('.hub-pr-item[data-hub-repo="demo/beta"][data-hub-pr="12"]').tap()
                expect(phone.locator("body")).not_to_have_class(re.compile(r"\bhub-list-only\b"))
                expect(phone.locator('#viewSwitch button[data-view="outline"]')).to_have_attribute("aria-pressed", "true")
                expect(phone.locator("#prTitle")).to_have_text("beta 关联 alpha 示例改动")
                expect(phone.locator("#prTitle")).to_be_hidden()
                expect(phone.locator("#hubMenuBtn")).to_be_visible()
                assert phone.evaluate("document.documentElement.scrollWidth <= innerWidth")

                # Open & close mobile Reviews drawer
                phone.locator("#hubMenuBtn").tap()
                expect(phone.locator("body")).to_have_class(re.compile(r"\bhub-drawer-open\b"))
                expect(phone.locator("#hubSidebar")).to_be_visible()
                expect(phone.locator("#hubBackdrop")).to_be_visible()
                assert phone.evaluate("document.documentElement.scrollWidth <= innerWidth")
                phone.screenshot(path=out / "390x844-drawer.png")
                phone.locator("#hubBackdrop").tap(position={"x": 360, "y": 400})
                expect(phone.locator("body")).not_to_have_class(re.compile(r"\bhub-drawer-open\b"))

                # Diff -> Markdown Preview + YAML frontmatter XSS escaping on mobile
                phone.locator('#viewSwitch button[data-view="files"]').tap()
                p_card = phone.locator('.file-card[data-file="doc.md"]')
                expect(p_card.locator(".file-body")).to_contain_text("beta 改后的全文")
                assert phone.evaluate("document.documentElement.scrollWidth <= innerWidth")
                expect(phone.locator("#mMode")).to_have_text("Source")
                expect(phone.locator("#mMode")).to_have_attribute("aria-pressed", "false")
                phone.locator("#mMode").tap()
                expect(phone.locator("#mMode")).to_have_text("Preview")
                expect(phone.locator("#mMode")).to_have_attribute("aria-pressed", "true")
                expect(p_card.locator(".md-body h1")).to_have_text("beta 改后的全文")
                details = p_card.locator(".frontmatter")
                expect(details.locator("pre")).not_to_be_visible()
                details.locator("summary").tap()
                expect(details.locator("pre")).to_contain_text("<strong>示例</strong>")
                expect(details.locator("strong")).to_have_count(0)
                phone.close()

                compact = open_mobile_hub(320, 568)
                compact.close()

                land = open_mobile_hub(844, 390)
                land.locator('.hub-pr-item[data-hub-repo="demo/beta"][data-hub-pr="12"]').click()
                expect(land.locator("#prTitle")).to_have_text("beta 关联 alpha 示例改动")
                land.locator('#viewSwitch button[data-view="files"]').click()
                expect(land.locator('.file-card[data-file="doc.md"] .file-body')).to_contain_text("beta 改后的全文")
                expect(land.locator(".m-bar")).to_be_visible()
                assert land.evaluate("document.documentElement.scrollWidth <= innerWidth")
                land.locator("#hubMenuBtn").click()
                expect(land.locator("body")).to_have_class(re.compile(r"\bhub-drawer-open\b"))
                land.keyboard.press("Escape")
                expect(land.locator("body")).not_to_have_class(re.compile(r"\bhub-drawer-open\b"))
                land.close()

                # 11. SSR <!--HUB_BOOT--> escapes '<' to '\u003c' for PR titles containing '<!-- <script>'
                xss_title = "安全标题 <!-- <script>alert(1)</script>"
                beta_prs = json.loads((root / "beta/prs.json").read_text())
                beta_prs.append(
                    {
                        "number": 13,
                        "state": "OPEN",
                        "isDraft": False,
                        "title": xss_title,
                        "url": "https://github.com/demo/beta/pull/13",
                        "headRefOid": beta_head,
                        "baseRefOid": beta_base,
                        "author": {"login": "demo"},
                        "updatedAt": "2026-01-02T00:00:00Z",
                        "additions": 1,
                        "deletions": 0,
                        "changedFiles": 1,
                    }
                )
                (root / "beta/prs.json").write_text(json.dumps(beta_prs))
                desktop.locator("#hubSyncBtn").click()
                expect(desktop.locator("#hubList")).to_contain_text(xss_title)
                raw_home = desktop.request.get(url + "/").text()
                boot_prefix = '<script id="hubBoot" type="application/json">'
                b_start = raw_home.index(boot_prefix) + len(boot_prefix)
                b_end = raw_home.index("</script>", b_start)
                boot_raw = raw_home[b_start:b_end]
                assert "<" not in boot_raw, boot_raw
                assert r"\u003c!-- \u003cscript>alert(1)\u003c/script>" in boot_raw, boot_raw

                # 12. Real Hub sync -> SSR #hubBoot -> PR stack in Ready to merge vs conflicting PR in Open
                beta_prs.extend(
                    [
                        {
                            "number": 20,
                            "state": "OPEN",
                            "isDraft": False,
                            "title": "feat(stack): root PR ready",
                            "url": "https://github.com/demo/beta/pull/20",
                            "headRefOid": beta_head,
                            "baseRefOid": beta_base,
                            "baseRefName": "main",
                            "headRefName": "stack-base",
                            "mergeable": "MERGEABLE",
                            "mergeStateStatus": "CLEAN",
                            "reviewDecision": None,
                            "author": {"login": "demo"},
                            "updatedAt": "2026-01-03T00:00:00Z",
                            "additions": 3,
                            "deletions": 0,
                            "changedFiles": 1,
                        },
                        {
                            "number": 21,
                            "state": "OPEN",
                            "isDraft": False,
                            "title": "feat(stack): child PR stacked on root",
                            "url": "https://github.com/demo/beta/pull/21",
                            "headRefOid": beta_head,
                            "baseRefOid": beta_base,
                            "baseRefName": "stack-base",
                            "headRefName": "stack-child",
                            "mergeable": "MERGEABLE",
                            "mergeStateStatus": "CLEAN",
                            "reviewDecision": None,
                            "author": {"login": "demo"},
                            "updatedAt": "2026-01-03T01:00:00Z",
                            "additions": 2,
                            "deletions": 1,
                            "changedFiles": 1,
                        },
                        {
                            "number": 22,
                            "state": "OPEN",
                            "isDraft": False,
                            "title": "fix(conflict): dirty PR stays in Open",
                            "url": "https://github.com/demo/beta/pull/22",
                            "headRefOid": beta_head,
                            "baseRefOid": beta_base,
                            "baseRefName": "main",
                            "headRefName": "dirty-branch",
                            "mergeable": "CONFLICTING",
                            "mergeStateStatus": "DIRTY",
                            "reviewDecision": None,
                            "author": {"login": "demo"},
                            "updatedAt": "2026-01-03T02:00:00Z",
                            "additions": 1,
                            "deletions": 1,
                            "changedFiles": 1,
                        },
                    ]
                )
                (root / "beta/prs.json").write_text(json.dumps(beta_prs))
                desktop.locator("#hubSyncBtn").click()
                ready_stack = desktop.locator(
                    '[data-hub-group="ready"] .hub-stack[data-hub-stack="demo/beta#stack:20"]'
                )
                expect(ready_stack).to_be_visible()
                expect(ready_stack.locator(".hub-stack-node .hub-pr-item")).to_have_count(2)
                expect(
                    desktop.locator('[data-hub-group="open"] .hub-pr-item[data-hub-pr="22"] [data-pr-blocker="conflict"]')
                ).to_be_visible()
                ssr_home = desktop.request.get(url + "/").text()
                assert '"mergeStateStatus":"CLEAN"' in ssr_home and '"baseRefName":"stack-base"' in ssr_home

                _verify_min_font_sync_hit_and_popover(pw, url, root)
                desktop.close()
                assert not errors, errors
                client = pw.request.new_context(base_url=url)
                try:
                    verify_remote_review(client, root, url, hub_cli, b.new_page(), cmd)
                finally:
                    client.dispose()
                    b.close()
                print("hub ok")
            finally:
                server.terminate()
                server.wait(timeout=10)


def verify_bot_filter(page, out, hub_cli, url):
    toggle = page.get_by_role("checkbox", name="Show bots")
    expect(toggle).not_to_be_checked()
    requests = []
    def record_request(request):
        if "/api/pulls" in request.url:
            requests.append(request.url)

    page.on("request", record_request)
    expect(page.locator('[data-hub-group="ready"]')).to_have_count(0)
    expect(page.locator("#hubList")).not_to_contain_text("Automation")
    toggle.check()
    for group, count in (("ready", 1), ("open", 3), ("merged", 3), ("closed", 1)):
        section = page.locator(f'[data-hub-group="{group}"]')
        expect(section.locator(".hub-group-cnt")).to_have_text(str(count))
        expect(section.locator(".hub-pr-item")).to_have_count(count)
    page.screenshot(path=out / "show-bots.png")
    search = page.locator("#hubSearchInput")
    search.fill("auto-maintainer")
    expect(page.locator("#hubList .hub-pr-item")).to_have_count(4)
    toggle.uncheck()
    expect(page.locator("#hubList")).to_have_text("No matching PRs")
    search.fill("")
    expect(page.locator("#hubList .hub-group-cnt")).to_have_text(["2", "2", "0"])
    page.remove_listener("request", record_request)
    assert not requests, requests
    expect(page.locator("#prTitle")).to_have_text("alpha 示例改动")
    api = url + "/r/demo/alpha/pr/81/api"
    state = page.request.get(api + "/state").json()
    assert state["pr_meta"]["isBot"]
    note = {"item": "", "commit": state["head"], "body": "Automation review"}
    assert page.request.post(api + "/comments", data=note).ok
    assert hub_cli("inbox", "--all") == []
    assert [row["pr"] for row in hub_cli("inbox", "--include-bots")] == [81]
    assert [pr["number"] for pr in hub_cli("list")[0]["prs"]] == [12]
    assert {pr["number"] for pr in hub_cli("list", "--include-bots")[0]["prs"]} == {12, 81, 82}


def verify_remote_review(client, root, url, hub_cli, page, cmd):
    remote = root / "remote"
    remote.mkdir()
    pr = json.loads((root / "beta/pr.json").read_text())
    pr.update(number=42, title="Private PR", state="OPEN", url="https://github.com/team/remote/pull/42")
    (remote / "pr.json").write_text(json.dumps(pr))
    (remote / "prs.json").write_text(json.dumps([pr]))
    base = "/r/team/remote/pr/42/api"

    def refresh(*names, viewer="viewer"):
        write_inventory(root, *names, viewer=viewer)
        assert client.post("/api/sync", data={}).ok
        result = wait_hub_ready(url, set(names))
        assert {r["name"] for r in result["repositories"]} == set(names), result
        return result

    initial = refresh("team/remote")
    first_scope = initial["repositories"][0]["reviewScope"]
    assert client.get("/r/demo/alpha/pr/12/api/state").status == 404
    listed = hub_cli("list")
    assert len(listed) == 1 and listed[0]["repo_path"] is None and listed[0]["prs"][0]["number"] == 42
    closed = dict(pr, state="CLOSED", updatedAt="2026-04-01T00:00:00Z")
    (remote / "prs.json").write_text(json.dumps([closed]))
    assert hub_cli("list")[0]["prs"] == []
    (remote / "prs.json").write_text(json.dumps([pr]))
    assert client.get(f"{base}/state?prefetch=1").status == 204
    assert client.get("/r/team/remote/pr/43/api/state").status == 404
    assert not (root / "data").exists()
    state = client.get(f"{base}/state").json()
    assert state["title"] == "Private PR" and state["head"] == pr["headRefOid"], state
    diff = client.get(f"{base}/diff", params={"commit": state["head"], "file": "doc.md"}).json()
    assert "beta 改后的全文" in diff["diff"], diff
    note = {"item": "", "commit": state["head"], "body": "Check this private change"}
    assert client.post(f"{base}/comments", data=note).ok
    inbox = hub_cli("inbox")
    assert len(inbox) == 1 and inbox[0]["repo"] == "team/remote" and inbox[0]["notes"] == 1, inbox
    assert Path(inbox[0]["repo_path"]).is_relative_to(root / "data")
    refresh("demo/alpha")
    assert client.get(f"{base}/state").status == 404
    refresh("team/remote", viewer="another-viewer")
    assert client.get(f"{base}/state?prefetch=1").status == 204
    stale = client.post(f"{base}/comments", data=note, headers={"X-Review-Scope": first_scope})
    assert stale.status == 409 and hub_cli("inbox") == []
    refresh("team/remote")
    assert client.get(f"{base}/state").json()["comments"][0]["body"] == note["body"]
    (root / "inventory.json").write_text('{"errors":[{"message":"access denied"}]}')
    assert client.post("/api/sync", data={}).ok
    failed = wait_hub_ready(url, set())
    assert failed["discoveryFailed"] and not failed["repositories"]
    assert client.get(f"{base}/state").status == 404
    refresh("team/remote")

    def line_draft():
        page.locator('#viewSwitch button[data-view="files"]').click()
        page.locator(".diff-body .dline.add .lno").first.click()
        return page.locator(".composer textarea")

    link = url + "/r/team/remote/pr/42/"
    page.set_default_timeout(8000)
    page.goto(link)
    line_draft().fill("First account only")
    page.wait_for_function("Object.values(sessionStorage).some(v => v.includes('First account only'))")
    write_inventory(root, "team/remote", viewer="another-viewer")
    with page.expect_navigation(wait_until="domcontentloaded"):
        page.locator("#hubSyncBtn").click()
    expect(line_draft()).to_have_value("")
    page.reload()
    expect(line_draft()).to_have_value("")
    page.close()

    for viewer in ("cold-viewer", "warm-viewer"):
        if viewer == "warm-viewer":
            (remote / "prs.json").write_text(json.dumps([dict(pr, number=40)]))
            refresh("team/remote", viewer=viewer)
            refresh("demo/alpha")
            (remote / "prs.json").write_text(json.dumps([pr]))
        write_inventory(root, "team/remote", viewer=viewer)
        (root / "delay").touch()
        assert client.post("/api/sync", data={}).ok
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            snapshot = client.get("/api/pulls").json()
            entry = snapshot["repositories"][0]
            if snapshot["syncing"] and entry["name"] == "team/remote" and not any(
                row["number"] == 42 for row in entry["prs"]
            ):
                break
            time.sleep(0.02)
        else:
            raise AssertionError("PR catalog did not start loading")
        assert client.get(f"{base}/state").json()["title"] == "Private PR"
        (root / "delay").unlink()
    extra = dict(pr, number=43, title="New PR", url="https://github.com/team/remote/pull/43")
    (remote / "pr.json").write_text(json.dumps(extra))
    (remote / "prs.json").write_text(json.dumps([extra, pr]))
    (root / "delay").touch()
    assert client.post("/api/sync", data={}).ok
    next_page = client.get("/api/pulls").json()
    assert next_page["syncing"] and all(row["number"] != 43 for row in next_page["repositories"][0]["prs"])
    assert client.get("/r/team/remote/pr/43/api/state").json()["title"] == "New PR"
    (root / "delay").unlink()
    (remote / "pr.json").write_text(json.dumps(pr))
    (remote / "prs.json").write_text(json.dumps([pr]))
    refresh("team/remote")
    checkout = root / "dev/remote"
    cmd(root, "git", "init", "-q", checkout)
    cmd(checkout, "git", "remote", "add", "origin", "git@github.com:team/remote.git")
    assert hub_cli("inbox") == inbox


def _verify_min_font_sync_hit_and_popover(pw, url: str, root: Path) -> None:
    with TemporaryDirectory() as prof_dir:
        pref_dir = Path(prof_dir) / "Default"
        pref_dir.mkdir(parents=True)
        (pref_dir / "Preferences").write_text(
            json.dumps({"webkit": {"webprefs": {"minimum_font_size": 24}}})
        )
        ctx = pw.chromium.launch_persistent_context(
            prof_dir,
            channel="chromium",
            headless=True,
            viewport={"width": 1366, "height": 844},
        )
        fail_flag = root / "fail_beta"
        try:
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            page.set_default_timeout(8000)
            page_errors = []
            sync_posts = []
            page.on("pageerror", lambda e: page_errors.append(str(e)))
            page.on("console", lambda m: page_errors.append(m.text) if m.type == "error" else None)
            page.on("response", lambda r: page_errors.append([r.status, r.url]) if r.status >= 400 else None)
            page.on(
                "request",
                lambda r: sync_posts.append(r.url)
                if r.method == "POST" and r.url.endswith("/api/sync")
                else None,
            )
            page.route("**/manifest.webmanifest", lambda route: route.fulfill(status=200, content_type="application/manifest+json", body='{"name":"Show Me Change","display":"browser"}'))
            page.goto(url + "/")
            expect(page.locator("#hubHead")).to_be_visible()
            expect(page.locator(".hub-pr-item").first).to_be_visible()
            expect(page.locator("#hubSyncBtn")).not_to_have_class(re.compile(r"\bspin\b"))
            expect(page.locator("#installAppBtn")).to_be_hidden()
            assert page.evaluate("getComputedStyle(document.body).fontSize") == "24px"
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")

            btn_box = page.locator("#hubSyncBtn").bounding_box()
            assert btn_box
            baseline_delta = page.evaluate(
                """() => {
                    const mark = document.createElement('span')
                    mark.style.cssText = 'display:inline-block;width:0;height:0;vertical-align:baseline'
                    document.querySelector('.hub-title').append(mark)
                    try {
                        const baseline = mark.getBoundingClientRect().top
                        return document.querySelector('#hubSyncBtn svg').getBoundingClientRect().bottom - baseline
                    } finally {
                        mark.remove()
                    }
                }"""
            )
            assert abs(baseline_delta) < 0.25, f"Sync icon shifted off text baseline: delta={baseline_delta}"
            with page.expect_request(lambda r: r.method == "POST" and r.url.endswith("/api/sync")):
                page.mouse.click(btn_box["x"] + btn_box["width"] / 2, btn_box["y"] + btn_box["height"] - 2)
            expect(page.locator("#hubSyncBtn")).not_to_have_class(re.compile(r"\bspin\b"))
            assert len(sync_posts) == 1, sync_posts

            fail_flag.write_text("1")
            page.locator("#hubSyncBtn").click()
            expect(page.locator("#hubFailDot")).to_be_visible()
            expect(page.locator("#hubSyncBtn")).not_to_have_class(re.compile(r"\bspin\b"))
            assert len(sync_posts) == 2, sync_posts

            page.locator("#hubSyncBtn").click()
            expect(page.locator("#hubSyncPop")).to_be_visible()
            assert len(sync_posts) == 2, sync_posts

            btn_box = page.locator("#hubSyncBtn").bounding_box()
            dot_box = page.locator("#hubFailDot").bounding_box()
            pop_box = page.locator("#hubSyncPop").bounding_box()
            assert btn_box and dot_box and pop_box
            assert (
                btn_box["x"] <= dot_box["x"]
                and dot_box["x"] + dot_box["width"] <= btn_box["x"] + btn_box["width"]
                and btn_box["y"] <= dot_box["y"]
                and dot_box["y"] + dot_box["height"] <= btn_box["y"] + btn_box["height"]
            ), (btn_box, dot_box)
            expected_pop_top = round(btn_box["y"] + btn_box["height"] + 6)
            assert abs(pop_box["y"] - expected_pop_top) <= 1, (expected_pop_top, pop_box, btn_box)
            assert pop_box["y"] + pop_box["height"] <= 844, pop_box

            fail_flag.unlink()
            page.locator("#hubRetrySyncBtn").click()
            expect(page.locator("#hubFailDot")).to_be_hidden()
            expect(page.locator("#hubSyncBtn")).not_to_have_class(re.compile(r"\bspin\b"))
            assert len(sync_posts) == 3, sync_posts
            assert not page_errors, page_errors
        finally:
            if fail_flag.exists():
                fail_flag.unlink()
            ctx.close()


if __name__ == "__main__":
    main()
