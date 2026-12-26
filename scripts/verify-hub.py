#!/usr/bin/env python3
import json
import os
import re
import subprocess as sp
import sys
import urllib.error
import urllib.request
from pathlib import Path
from tempfile import TemporaryDirectory, mkdtemp

from playwright.sync_api import expect, sync_playwright

APP = Path(__file__).resolve().parents[1]


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def main():
    out = Path(mkdtemp(prefix="show-me-change-hub-"))
    print(out, flush=True)
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        root = Path(tmp)
        env = dict(
            os.environ,
            PATH=f"{root}:{os.environ['PATH']}",
            GIT_CONFIG_GLOBAL=os.devnull,
            GIT_CONFIG_NOSYSTEM="1",
        )
        gh = root / "gh"
        gh.write_text("""#!/usr/bin/env python3
import json, sys
from pathlib import Path

args = sys.argv[1:]
if args[:2] == ["api", "graphql"]:
    name = next(v[5:] for v in args if v.startswith("name="))
    if (Path(__file__).parent / f"fail_{name}").exists():
        sys.stderr.write("simulated sync failure\\n")
        sys.exit(1)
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

        def hub_cli(*args):
            return json.loads(
                cmd(
                    root,
                    sys.executable,
                    APP / "scripts/hub.py",
                    "--root",
                    str(root),
                    "--cache",
                    str(root / "cache"),
                    *args,
                )
            )

        beta_base = beta_head = None
        for key in ("alpha", "beta"):
            repo = root / key
            repo.mkdir()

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
            pr = {
                "number": 12,
                "state": "OPEN",
                "isDraft": False,
                "title": title,
                "url": f"https://github.com/demo/{key}/pull/12",
                "headRefOid": head,
                "baseRefOid": base,
                "author": {"login": "demo"},
                "updatedAt": "2026-01-01T00:00:00Z",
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
            (repo / "prs.json").write_text(json.dumps([pr, merged]))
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

        with sp.Popen(
            [
                sys.executable,
                APP / "scripts/hub.py",
                "--root",
                root,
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
                b = pw.chromium.launch()
                errors = []

                def open_page(width, height=844):
                    page = b.new_page(
                        viewport={"width": width, "height": height},
                        is_mobile=width < 780,
                        has_touch=width < 780,
                    )
                    page.set_default_timeout(6000)
                    page.on("pageerror", lambda e: errors.append(str(e)))
                    page.on("response", lambda r: errors.append([r.status, r.url]) if r.status >= 400 else None)
                    page.goto(url)
                    expect(page.locator("#list .row")).to_have_count(2)
                    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                    page.screenshot(path=out / f"{width}x{height}.png")
                    return page

                # 1. Verify English tabs, boot.syncing auto-stop, and pure PR Hub (0 Local cards)
                desktop = b.new_page(viewport={"width": 1440, "height": 900})
                desktop.set_default_timeout(6000)
                desktop.on("pageerror", lambda e: errors.append(str(e)))
                desktop.on("response", lambda r: errors.append([r.status, r.url]) if r.status >= 400 else None)
                resp_home = desktop.goto(url)
                assert "no-store" in (resp_home.headers.get("cache-control") or ""), resp_home.headers
                expect(desktop.locator('.tabs button[data-tab="open"]')).to_contain_text("Open")
                expect(desktop.locator('.tabs button[data-tab="history"]')).to_contain_text("History")
                expect(desktop.locator("#list .row")).to_have_count(2)
                expect(desktop.locator("#syncBtn")).not_to_have_class("spin")
                assert desktop.evaluate("document.documentElement.scrollWidth <= innerWidth")
                expect(desktop.locator(".local-pill")).to_have_count(0)
                expect(desktop.locator("#list")).not_to_contain_text("同名本地记录")

                # 2. Verify ?prefetch=1 on uninitialized PR returns 204 and does NOT create sqlite on disk
                beta_store = root / "beta/.git/show-me-change"
                assert sorted(p.name for p in beta_store.iterdir()) == ["pr-12.sqlite3"]
                pf = desktop.request.get(url + "/r/demo/beta/pr/12/api/state?prefetch=1")
                assert pf.status == 204, pf.status
                desktop.locator('#list .row[href="/r/demo/beta/pr/12/"]').hover()
                desktop.wait_for_timeout(320)
                assert sorted(p.name for p in beta_store.iterdir()) == ["pr-12.sqlite3"]

                # 3. Verify routing robustness: missing trailing slash -> 301, ALL /local/ routes -> 404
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

                # 4. Verify SSR boot & ETag 304 on /api/pulls?scope=open (no non-PR entries in local)
                r1 = desktop.request.get(url + "/api/pulls?scope=open&slim=1")
                assert r1.ok and r1.headers.get("etag")
                j1 = r1.json()
                assert all(p["state"] == "OPEN" for repo in j1["repositories"] for p in repo["prs"])
                assert all("headRefOid" not in p for repo in j1["repositories"] for p in repo["prs"])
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

                # 5. Verify history lazy load
                desktop.locator('.tabs button[data-tab="history"]').click()
                expect(desktop.locator("#list .row")).to_have_count(2)
                expect(desktop.locator("#list")).to_contain_text("alpha 历史合并")
                desktop.locator('.tabs button[data-tab="open"]').click()
                expect(desktop.locator("#list .row")).to_have_count(2)

                # 6. Verify exact repo capsule filter (must NOT match beta PR whose title mentions 'alpha')
                desktop.locator('#list .row[href="/r/demo/alpha/pr/12/"] .repo-tag').click()
                expect(desktop.locator("#filterBar")).to_be_visible()
                expect(desktop.locator("#filterBar")).to_contain_text("demo/alpha")
                expect(desktop.locator("#list .row")).to_have_count(1)
                expect(desktop.locator("#list .row")).to_contain_text("alpha 示例改动")
                desktop.locator('#list .row[href="/r/demo/alpha/pr/12/"] .repo-tag').click()
                expect(desktop.locator("#filterBar")).to_be_hidden()
                expect(desktop.locator("#list .row")).to_have_count(2)

                # 7. Verify search + Esc clears ghost filter
                search = desktop.get_by_role("searchbox")
                search.fill("alpha #12")
                expect(desktop.locator("#list .row")).to_have_count(2)
                search.press("Escape")
                expect(search).to_have_value("")
                expect(desktop.locator("#list .row")).to_have_count(2)

                # 8. Verify sync failure popover does NOT click-through onto PR rows
                (root / "fail_beta").write_text("1")
                desktop.locator("#syncBtn").click()
                expect(desktop.locator("#failDot")).to_be_visible()
                expect(desktop.locator("#syncBtn")).not_to_have_class("spin")
                desktop.locator("#syncBtn").click()
                expect(desktop.locator("#syncPop")).to_be_visible()
                row_box = desktop.locator('#list .row[href="/r/demo/alpha/pr/12/"]').bounding_box()
                desktop.mouse.click(row_box["x"] + row_box["width"] / 2, row_box["y"] + row_box["height"] / 2)
                expect(desktop.locator("#syncPop")).to_be_hidden()
                assert desktop.url.rstrip("/") == url.rstrip("/"), desktop.url
                (root / "fail_beta").unlink()
                desktop.locator("#syncBtn").click()
                desktop.locator("#retrySync").click()
                expect(desktop.locator("#failDot")).to_be_hidden()

                # 9. Verify PR open -> Diff/Full/Mark reviewed + comment -> browser Back updates Hub badges immediately
                desktop.locator('#list .row[href="/r/demo/alpha/pr/12/"]').click()
                doc_card = desktop.locator('.file-card[data-file="doc.md"]')
                expect(doc_card.locator(".file-body")).to_contain_text("alpha 改后的全文")
                expect(doc_card.locator('[data-card-mode="doc.md"] button[data-set-mode="diff"]')).to_have_text("Diff")
                expect(doc_card.locator('[data-card-mode="doc.md"] button[data-set-mode="full"]')).to_have_text("Full")
                expect(doc_card.locator('[data-card-read="doc.md"]')).to_have_text("Mark reviewed")
                expect(desktop.locator("#more")).to_have_count(0)
                doc_card.locator(".lno").first.click()
                doc_card.locator(".composer textarea").fill("请补一个金额示例。")
                doc_card.locator('.composer [type="submit"]').click()
                expect(doc_card.locator(".inline-thread")).to_contain_text("请补一个金额示例。")
                doc_card.locator('[data-card-read="doc.md"]').click()
                expect(doc_card.locator('[data-card-read="doc.md"]')).to_have_attribute("aria-pressed", "true")
                expect(doc_card.locator('[data-card-read="doc.md"]')).to_have_text("✓ Reviewed")
                expect(doc_card).to_have_class(re.compile(r"\bis-collapsed\b"))
                desktop.locator('#viewSwitch button[data-view="outline"]').click()
                expect(desktop.locator(".topic-card")).to_have_count(1)
                expect(desktop.locator(".topic-card")).to_contain_text("首页增加一段例子。")

                # First go_back returns from outline -> files, second returns to Hub
                desktop.go_back()
                expect(desktop.locator('.file-card[data-file="doc.md"]')).to_be_visible()
                desktop.go_back()
                alpha_row = desktop.locator('#list .row[href="/r/demo/alpha/pr/12/"]')
                expect(alpha_row).to_contain_text("1 comment")
                expect(alpha_row).to_contain_text("✓ Reviewed")

                # 10. Verify Agent reply surfaces Needs review 1 badge & hub CLI inbox/list subcommands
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
                alpha_row = desktop.locator('#list .row[href="/r/demo/alpha/pr/12/"]')
                expect(alpha_row.locator(".signal-review")).to_have_text("Needs review 1")
                expect(alpha_row).to_contain_text("1 comment")
                expect(alpha_row).to_contain_text("✓ Reviewed")

                # 11. Mobile 390 + 320 + landscape 844x390 checks
                phone = open_page(390, 844)
                bar_box = phone.locator(".bar").bounding_box()
                list_box = phone.locator("#list").bounding_box()
                assert abs(bar_box["x"] - list_box["x"]) <= 1.0, (bar_box, list_box)
                assert abs((bar_box["x"] + bar_box["width"]) - (list_box["x"] + list_box["width"])) <= 1.0, (
                    bar_box,
                    list_box,
                )
                q_font = phone.locator("#q").evaluate("el => getComputedStyle(el).fontSize")
                assert q_font == "16px", q_font

                phone.get_by_text("alpha 示例改动", exact=True).tap()
                p_card = phone.locator('.file-card[data-file="doc.md"]')
                expect(p_card).to_have_class(re.compile(r"\bis-collapsed\b"))
                p_card.locator('[data-toggle-card="doc.md"]').tap()
                expect(p_card.locator(".file-body")).to_contain_text("alpha 改后的全文")
                assert phone.evaluate("document.documentElement.scrollWidth <= innerWidth")
                p_card.locator('[data-card-mode="doc.md"] button[data-set-mode="full"]').tap()
                expect(p_card.locator(".md-body h1")).to_have_text("alpha 改后的全文")
                details = p_card.locator(".frontmatter")
                expect(details.locator("pre")).not_to_be_visible()
                details.locator("summary").tap()
                expect(details.locator("pre")).to_contain_text("<strong>示例</strong>")
                expect(details.locator("strong")).to_have_count(0)

                compact = open_page(320, 568)
                compact.close()
                land = open_page(844, 390)
                land.get_by_text("alpha 示例改动", exact=True).click()
                l_card = land.locator('.file-card[data-file="doc.md"]')
                expect(l_card).to_be_visible()
                l_card.locator('[data-toggle-card="doc.md"]').click()
                expect(l_card.locator(".file-body")).to_contain_text("alpha 改后的全文")
                expect(land.locator(".m-bar")).to_be_visible()
                assert land.evaluate("document.documentElement.scrollWidth <= innerWidth")
                land.close()

                # 12. Verify ready=true after resolve & merged PR excluded from hub list
                cli(root / "alpha", "resolve", str(anchored["id"]))
                alpha_ready = cli(root / "alpha", "status", "--summary")
                assert alpha_ready["ready"] is True and alpha_ready["files"]["unread"] == [], alpha_ready

                merged_pr_json = json.loads((root / "alpha/prs.json").read_text())[1]
                (root / "alpha/pr.json").write_text(json.dumps(merged_pr_json))
                cmd(root / "alpha", sys.executable, APP / "scripts/review.py", "--review", "pr-10", "init", "--pr", "10")
                listed_after_merged = hub_cli("list")
                alpha_prs_after = next(r for r in listed_after_merged if r["repo"] == "demo/alpha")["prs"]
                assert [p["number"] for p in alpha_prs_after] == [12], alpha_prs_after
                # Restore alpha pr.json to PR #12 for PR action tests
                alpha_pr12 = json.loads((root / "alpha/prs.json").read_text())[0]
                (root / "alpha/pr.json").write_text(json.dumps(alpha_pr12))

                # 13. Verify Hub /api/pr/close, /reopen, /merge immediately update homepage Open/History state
                def post_pr_action(endpoint, payload):
                    res = desktop.request.post(
                        url + endpoint,
                        data=json.dumps(payload),
                        headers={"Content-Type": "application/json", "Sec-Fetch-Site": "same-origin"},
                    )
                    assert res.ok, (endpoint, res.status, res.text())
                    return res.json()

                closed = post_pr_action("/r/demo/alpha/pr/12/api/pr/close", {})
                assert closed["pr_meta"]["state"] == "CLOSED", closed["pr_meta"]
                desktop.reload()
                expect(desktop.locator("#openCount")).to_have_text("1")
                expect(desktop.locator("#histCount")).to_have_text("3")
                expect(desktop.locator("#list .row")).to_have_count(1)
                desktop.locator('.tabs button[data-tab="history"]').click()
                expect(desktop.locator('#list .row[href="/r/demo/alpha/pr/12/"] .st.closed')).to_be_visible()

                reopened = post_pr_action("/r/demo/alpha/pr/12/api/pr/reopen", {})
                assert reopened["pr_meta"]["state"] == "OPEN", reopened["pr_meta"]
                desktop.locator('.tabs button[data-tab="open"]').click()
                desktop.reload()
                expect(desktop.locator("#openCount")).to_have_text("2")
                expect(desktop.locator("#histCount")).to_have_text("2")
                expect(desktop.locator('#list .row[href="/r/demo/alpha/pr/12/"]')).to_be_visible()

                merged_res = post_pr_action(
                    "/r/demo/alpha/pr/12/api/pr/merge",
                    {"method": "squash", "delete_branch": False},
                )
                assert merged_res["pr_meta"]["state"] == "MERGED", merged_res["pr_meta"]
                desktop.reload()
                expect(desktop.locator("#openCount")).to_have_text("1")
                expect(desktop.locator("#histCount")).to_have_text("3")
                desktop.locator('.tabs button[data-tab="history"]').click()
                expect(desktop.locator('#list .row[href="/r/demo/alpha/pr/12/"] .st.merged')).to_be_visible()

                # 14. SSR <!--BOOT--> escapes '<' to '\u003c' for PR titles containing '<!-- <script>'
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
                desktop.locator('.tabs button[data-tab="open"]').click()
                desktop.locator("#syncBtn").click()
                expect(desktop.locator("#list")).to_contain_text(xss_title)
                raw_home = desktop.request.get(url + "/").text()
                boot_prefix = '<script id="boot" type="application/json">'
                b_start = raw_home.index(boot_prefix) + len(boot_prefix)
                b_end = raw_home.index("</script>", b_start)
                boot_raw = raw_home[b_start:b_end]
                assert "<" not in boot_raw, boot_raw
                assert r"\u003c!-- \u003cscript>alert(1)\u003c/script>" in boot_raw, boot_raw

                desktop.close()
                phone.close()
                b.close()
                assert not errors, errors
                print("hub ok")
            finally:
                server.terminate()
                server.wait(timeout=10)


if __name__ == "__main__":
    main()
