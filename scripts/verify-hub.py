#!/usr/bin/env python3
import json
import os
import subprocess as sp
import sys
from pathlib import Path
from tempfile import TemporaryDirectory, mkdtemp

from playwright.sync_api import expect, sync_playwright

APP = Path(__file__).resolve().parents[1]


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
import json,sys
from pathlib import Path
args=sys.argv[1:]
if args[:2]==['api','graphql']:
 name=next(v[5:] for v in args if v.startswith('name='))
 rows=json.loads((Path(__file__).parent/name/'prs.json').read_text())
 print(json.dumps({'data':{'repository':{'pullRequests':{'nodes':rows,'pageInfo':{'hasNextPage':False,'endCursor':None}}}}}))
elif args[:2]==['pr','view']:print(Path('pr.json').read_text())
else:sys.exit(1)
""")
        gh.chmod(0o755)

        def cmd(repo, *args):
            return sp.check_output(args, cwd=repo, env=env, text=True).strip()

        def cli(repo, *args):
            return json.loads(
                cmd(repo, sys.executable, APP / "scripts/review.py", "--review", "pr-12", *args)
            )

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
            pr = {
                "number": 12,
                "state": "OPEN",
                "isDraft": False,
                "title": key + " 示例改动",
                "url": f"https://github.com/demo/{key}/pull/12",
                "headRefOid": head,
                "baseRefOid": base,
                "author": {"login": "demo"},
                "updatedAt": "2026-01-01T00:00:00Z",
                "additions": 1,
                "deletions": 0,
                "changedFiles": 1,
            }
            merged = dict(pr, number=10, state="MERGED", title=key + " 历史合并", updatedAt="2025-12-01T00:00:00Z")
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
                    expect(page.locator("#list .row")).to_have_count(3)  # 2 open PRs + 1 standalone local
                    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                    page.screenshot(path=out / f"{width}x{height}.png")
                    return page

                # Wait briefly for initial background sync to populate cache
                desktop = b.new_page(viewport={"width": 1440, "height": 900})
                desktop.set_default_timeout(6000)
                desktop.on("pageerror", lambda e: errors.append(str(e)))
                desktop.on("response", lambda r: errors.append([r.status, r.url]) if r.status >= 400 else None)
                desktop.goto(url)
                # Trigger sync wait
                desktop.locator("#syncBtn").click()
                expect(desktop.locator("#list .row")).to_have_count(3)
                expect(desktop.locator("#syncBtn")).not_to_have_class("spin")
                assert desktop.evaluate("document.documentElement.scrollWidth <= innerWidth")

                # Verify SSR boot inline & ETag 304 on /api/pulls?scope=open
                r1 = desktop.request.get(url + "/api/pulls?scope=open&slim=1")
                assert r1.ok and r1.headers.get("etag")
                j1 = r1.json()
                assert all(p["state"] == "OPEN" for repo in j1["repositories"] for p in repo["prs"])
                assert all("headRefOid" not in p for repo in j1["repositories"] for p in repo["prs"])
                r2 = desktop.request.get(url + "/api/pulls?scope=open&slim=1", headers={"If-None-Match": r1.headers["etag"]})
                assert r2.status == 304

                # Verify history lazy load
                desktop.locator('.tabs button[data-tab="history"]').click()
                expect(desktop.locator("#list .row")).to_have_count(2)
                expect(desktop.locator("#list")).to_contain_text("alpha 历史合并")
                desktop.locator('.tabs button[data-tab="open"]').click()
                expect(desktop.locator("#list .row")).to_have_count(3)

                # Verify search across repo + #number
                desktop.get_by_role("searchbox").fill("alpha #12")
                expect(desktop.locator("#list .row")).to_have_count(1)
                desktop.get_by_text("alpha 示例改动", exact=True).click()
                expect(desktop.locator("#diffBody")).to_contain_text("alpha 改后的全文")
                expect(desktop.locator("#more")).to_have_count(0)
                desktop.locator('#viewSwitch button[data-view="outline"]').click()
                expect(desktop.locator(".topic-card")).to_have_count(1)
                expect(desktop.locator(".topic-card")).to_contain_text("首页增加一段例子。")

                # Mobile 390 + 320 + landscape 844x390 checks
                phone = open_page(390, 844)
                phone.get_by_text("alpha 示例改动", exact=True).tap()
                expect(phone.locator("#diffBody")).to_contain_text("alpha 改后的全文")
                assert phone.evaluate("document.documentElement.scrollWidth <= innerWidth")
                phone.locator("#mMode").tap()
                expect(phone.locator("#mdBody h1")).to_have_text("alpha 改后的全文")
                details = phone.locator(".frontmatter")
                expect(details.locator("pre")).not_to_be_visible()
                details.locator("summary").tap()
                expect(details.locator("pre")).to_contain_text("<strong>示例</strong>")
                expect(details.locator("strong")).to_have_count(0)
                phone.locator("#mMode").tap()
                phone.locator(".lno").first.tap()
                phone.locator(".composer textarea").fill("请补一个金额示例。")
                phone.locator('.composer [type="submit"]').tap()
                expect(phone.locator(".inline-thread")).to_contain_text("请补一个金额示例。")
                anchored = cli(root / "alpha", "comments")[0]
                assert anchored["base"] and anchored["head"] == anchored["commit"]

                compact = open_page(320, 568)
                compact.close()
                land = open_page(844, 390)
                land.get_by_text("alpha 示例改动", exact=True).click()
                expect(land.locator("#diffBody")).to_contain_text("alpha 改后的全文")
                expect(land.locator(".m-bar")).to_be_visible()  # Landscape uses compact bar!
                assert land.evaluate("document.documentElement.scrollWidth <= innerWidth")
                land.close()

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
