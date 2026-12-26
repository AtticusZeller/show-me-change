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
 row=json.loads((Path(__file__).parent/name/'pr.json').read_text())
 print(json.dumps({'data':{'repository':{'pullRequests':{'nodes':[row],'pageInfo':{'hasNextPage':False,'endCursor':None}}}}}))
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
            (repo / "pr.json").write_text(json.dumps(pr))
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
                (repo / "local.json").write_text(
                    json.dumps(
                        {
                            "head": head,
                            "items": [
                                {
                                    "id": "local",
                                    "group": "本地记录",
                                    "section": "文档",
                                    "text": "仅供本地阅读。",
                                    "files": ["doc.md"],
                                    "commits": [head],
                                }
                            ],
                        }
                    )
                )
                cli(repo, "update", "local.json")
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

                def open_page(width):
                    page = b.new_page(
                        viewport={"width": width, "height": 844}, is_mobile=width < 780, has_touch=width < 780
                    )
                    page.set_default_timeout(6000)
                    page.on("pageerror", lambda e: errors.append(e.stack))
                    page.on(
                        "response", lambda r: errors.append([r.status, r.url]) if r.status >= 400 else None
                    )
                    page.goto(url)
                    expect(page.locator("#list .row")).to_have_count(2)
                    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
                    page.screenshot(path=out / f"{width}.png")
                    return page

                desktop = open_page(1440)
                cdp = desktop.context.new_cdp_session(desktop)
                manifest = cdp.send("Page.getAppManifest")
                assert not manifest["errors"], manifest
                meta = json.loads(manifest["data"])
                assert meta["start_url"] == meta["scope"] == "/" and meta["display"] == "standalone"
                for icon in meta["icons"]:
                    response = desktop.request.get(url + icon["src"])
                    assert response.ok and response.headers["content-type"] == "image/png"
                    assert int.from_bytes(response.body()[16:20], "big") == int(icon["sizes"].split("x")[0])
                desktop.evaluate("""() => {
                  const event=new Event('beforeinstallprompt',{cancelable:true})
                  event.prompt=()=>{window.prompts=(window.prompts||0)+1}
                  event.userChoice=Promise.resolve({outcome:'accepted'})
                  window.dispatchEvent(event)
                }""")
                desktop.locator("#install").click()
                expect(desktop.locator("#install")).to_be_hidden()
                assert desktop.evaluate("window.prompts") == 1
                cmd(
                    root / "alpha",
                    sys.executable,
                    APP / "scripts/review.py",
                    "--review",
                    "pr-13",
                    "init",
                    "--pr",
                    "13",
                )
                response = desktop.request.get(url + "/r/demo/alpha/pr/13/api/state")
                assert response.ok and response.json()["review"] == "pr-13"
                assert desktop.request.get(url + "/r/demo/alpha/pr/14/api/state").status == 404
                phone = open_page(390)
                compact = b.new_page(
                    viewport={"width": 320, "height": 568},
                    is_mobile=True,
                    has_touch=True,
                    user_agent="Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) Version/17.0 Mobile Safari/604.1",
                )
                sample = desktop.request.get(url + "/api/pulls").json()
                sample["repositories"][0]["failed"] = True
                compact.route("**/api/pulls", lambda route: route.fulfill(json=sample))
                compact.goto(url)
                expect(compact.locator("#failBtn")).to_be_visible()
                compact.locator("#install").tap()
                expect(compact.locator("#installHelp")).to_contain_text("添加到主屏幕")
                expect(compact.locator("#sync")).to_be_in_viewport(ratio=1)
                assert compact.evaluate("document.documentElement.scrollWidth<=innerWidth")
                compact.screenshot(path=out / "install-320.png")
                compact.close()
                desktop.get_by_label("仓库", exact=True).select_option("demo/alpha")
                desktop.get_by_role("searchbox").fill("#12")
                desktop.get_by_text("alpha 示例改动", exact=True).click()
                expect(desktop.get_by_label("源码差异")).to_contain_text("alpha 改后的全文")
                expect(desktop.locator("[data-view=history]")).to_be_hidden()
                desktop.get_by_role("link", name="功能清单").click()
                expect(desktop.locator(".intent")).to_have_count(1)
                with desktop.expect_response("**/api/reviewed"):
                    desktop.locator(".batch").click()
                phone.get_by_text("alpha 示例改动", exact=True).tap()
                expect(phone.locator("#ratio")).to_have_text("1 / 1")
                expect(phone.get_by_label("源码差异")).to_contain_text("alpha 改后的全文")
                phone.get_by_role("button", name="预览", exact=True).tap()
                expect(phone.locator(".reader-body.markdown")).to_contain_text("alpha 改后的全文")
                expect(phone.locator(".markdown h1")).to_have_text("alpha 改后的全文")
                details = phone.locator(".frontmatter")
                expect(details.locator("pre")).not_to_be_visible()
                details.locator("summary").tap()
                expect(details.locator("pre")).to_contain_text("<strong>示例</strong>")
                expect(details.locator("strong")).to_have_count(0)
                phone.get_by_role("button", name="原文", exact=True).tap()
                expect(phone.locator(".reader-body")).to_contain_text("name: alpha")
                phone.get_by_role("button", name="差异", exact=True).tap()
                phone.locator(".line-no").first.tap()
                phone.locator("#compose textarea").fill("请补一个金额示例。")
                phone.locator("#compose [type=submit]").tap()
                expect(phone.locator(".discussion")).to_be_visible()
                anchored = cli(root / "alpha", "comments")[0]
                assert anchored["base"] and anchored["head"] == anchored["commit"]
                phone.reload()
                expect(phone.locator(".tree-reader .discussion")).to_contain_text("请补一个金额示例。")
                expect(phone.locator(".tree-node small svg")).to_have_count(1)
                phone.locator("#more > summary").tap()
                phone.locator("#selection").tap()
                phone.locator("#choices input").last.uncheck()
                phone.locator('[data-action="apply-scope"]').tap()
                expect(phone.get_by_label("源码差异")).to_contain_text("alpha 改后的全文")
                expect(phone.locator(".tree-node small svg")).to_have_count(0)
                expect(phone.locator(".tree-reader .discussion")).to_have_count(0)
                phone.locator("#reset").tap()
                expect(phone.locator(".tree-reader .discussion")).to_contain_text("请补一个金额示例。")
                phone.screenshot(path=out / "phone-note.png")
                desktop.locator("#more > summary").click()
                desktop.locator("#refresh").click()
                desktop.locator("#inbox").click()
                expect(desktop.locator(".discussion")).to_contain_text("请补一个金额示例。")
                desktop.get_by_role("link", name="返回审阅中心").click()
                expect(desktop.locator("#repo")).to_have_value("demo/alpha")
                expect(desktop.locator("#q")).to_have_value("#12")
                desktop.locator("#clear").click()
                beta = desktop.locator(".row").filter(has_text="beta 示例改动")
                expect(beta).not_to_contain_text("个主题")
                desktop.locator("nav [data-key=LOCAL]").click()
                desktop.get_by_text("同名本地记录", exact=True).click()
                expect(desktop.locator(".hero h1")).to_have_text("同名本地记录")
                desktop.get_by_role("link", name="返回审阅中心").click()
                expect(desktop.locator("[data-key=LOCAL]")).to_have_attribute("aria-pressed", "true")
                desktop.locator("[data-key=OPEN]").click()
                desktop.get_by_text("beta 示例改动", exact=True).click()
                expect(desktop.locator(".hero h1")).to_have_text("beta 示例改动")
                expect(desktop.locator(".tree-node")).to_have_count(1)
                expect(desktop.get_by_label("源码差异")).to_contain_text("beta 改后的全文")
                desktop.get_by_role("button", name="预览", exact=True).click()
                expect(desktop.locator(".reader-body.markdown")).to_contain_text("beta 改后的全文")
                expect(desktop.locator(".tree-node")).to_have_count(1)
                expect(desktop.locator("#meta")).to_contain_text("1 个文件")
                assert (
                    not cli(root / "beta", "comments")
                    and not cli(root / "beta", "status")["reviewed"]["files"]
                )
                assert cli(root / "beta", "status")["title"] == "同名本地记录"
                desktop.get_by_role("link", name="返回审阅中心").click()
                pr.update(state="MERGED", updatedAt="2026-01-02T00:00:00Z")
                (repo / "pr.json").write_text(json.dumps(pr))
                desktop.locator("#sync").click()
                desktop.locator("[data-key=MERGED]").click()
                expect(desktop.get_by_text("beta 示例改动", exact=True)).to_be_visible()
                expect(desktop.locator("#list .row")).to_have_count(1)
                desktop.screenshot(path=out / "merged.png")
                assert not errors, errors
                b.close()
                print(
                    "Desktop + touch, same PR number in two repos, shared progress, isolated notes and merge sync OK"
                )
            finally:
                server.terminate()
                server.wait(timeout=8)


if __name__ == "__main__":
    main()
