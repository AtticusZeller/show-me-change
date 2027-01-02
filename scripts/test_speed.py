import gzip
import http.client
import json
import os
import re
import shutil
import sqlite3
import subprocess as sp
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from threading import Thread

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))

import github_sync
import hub
import review
from verify_inventory import write_inventory

GIT_ENV = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")


def local_hub(repos, directory):
    checkouts = {name: hub.Checkout.local(name.replace("/", "@"), path) for name, path in repos.items()}
    return hub.Hub(checkouts, directory)


def git(repo, *args):
    return sp.check_output(["git", *args], cwd=repo, env=GIT_ENV, text=True).strip()


def test_db_stamp_detects_rapid_same_size_writes():
    with tempfile.TemporaryDirectory() as tmp:
        db_path = Path(tmp) / "rapid.sqlite3"
        conn = sqlite3.connect(db_path)
        conn.execute("CREATE TABLE review (id INTEGER PRIMARY KEY, data TEXT)")
        conn.execute("REPLACE INTO review VALUES (1, ?)", ('{"pr": 7}',))
        conn.commit()
        s1 = review.db_stamp(db_path)
        assert s1 is not None
        conn.execute("REPLACE INTO review VALUES (1, ?)", ('{"pr": 8}',))
        conn.commit()
        s2 = review.db_stamp(db_path)
        conn.close()
        assert s2 is not None and s1 != s2, (s1, s2)


def test_hub_no_repeated_all_db_scans_and_single_cold_pr_fetch():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        env = dict(GIT_ENV, PATH=f"{root}:{os.environ['PATH']}")
        gh_log = root / "gh.log"
        gh = root / "gh"
        gh.write_text(
            f"""#!/usr/bin/env python3
import json, sys
from pathlib import Path
with open({str(gh_log)!r}, "a") as f:
    f.write(" ".join(sys.argv[1:]) + "\\n")
args = sys.argv[1:]
if args[:2] == ["pr", "view"]:
    print(Path("pr.json").read_text())
else:
    sys.exit(1)
"""
        )
        gh.chmod(0o755)
        old_path = os.environ["PATH"]
        os.environ["PATH"] = env["PATH"]
        try:
            repo = root / "alpha"
            repo.mkdir()
            git(repo, "init", "-qb", "main")
            git(repo, "config", "user.name", "Test")
            git(repo, "config", "user.email", "t@example.invalid")
            git(repo, "remote", "add", "origin", "https://github.com/demo/alpha.git")
            git(repo, "commit", "--allow-empty", "-qm", "base")
            base = git(repo, "rev-parse", "HEAD")
            git(repo, "switch", "-qc", "topic")
            (repo / "a.py").write_text("x = 1\n")
            git(repo, "add", ".")
            git(repo, "commit", "-qm", "add a")
            head = git(repo, "rev-parse", "HEAD")
            pr_meta = {
                "number": 12,
                "state": "OPEN",
                "isDraft": False,
                "title": "PR 12",
                "url": "https://github.com/demo/alpha/pull/12",
                "headRefOid": head,
                "baseRefOid": base,
            }
            (repo / "pr.json").write_text(json.dumps(pr_meta))

            store = repo / ".git/show-me-change"
            store.mkdir(parents=True)
            for i in range(100, 130):
                c = sqlite3.connect(store / f"pr-{i}.sqlite3")
                c.execute("CREATE TABLE review (id INTEGER PRIMARY KEY, data TEXT)")
                rec = {
                    "source": {"repo": str(repo), "pr": i, "title": f"PR {i}"},
                    "items": [],
                    "comments": [],
                }
                c.execute("REPLACE INTO review VALUES (1, ?)", (json.dumps(rec),))
                c.commit()
                c.close()

            h = local_hub({"demo/alpha": repo}, root / "cache")
            h.pages["demo/alpha"] = {"prs": [pr_meta], "updated": 1}

            orig_read = hub.read_review_summary
            read_calls = []

            def counted_read(file, *, fallback_repo=None):
                read_calls.append(file.name)
                return orig_read(file, fallback_repo=fallback_repo)

            hub.read_review_summary = counted_read
            try:
                snap1 = h.snapshot()
                assert len(snap1["repositories"][0]["local"]) == 30
                assert len(read_calls) == 30

                read_calls.clear()
                snap2 = h.snapshot()
                assert len(snap2["repositories"][0]["local"]) == 30
                assert len(read_calls) == 0, read_calls

                read_calls.clear()
                rev = h.open_review("demo/alpha", "12")
                with rev.state(include_stats=True) as st:
                    assert st["head"] == head
                gh_calls = gh_log.read_text().splitlines()
                pr_view_calls = [c for c in gh_calls if c.startswith("pr view ")]
                repo_view_calls = [c for c in gh_calls if c.startswith("repo view ")]
                assert len(pr_view_calls) == 1, f"expected 1 gh pr view call on cold PR open, got {gh_calls}"
                assert len(repo_view_calls) == 1, f"expected 1 cached gh repo view call, got {gh_calls}"
                assert read_calls == ["pr-12.sqlite3"], read_calls

                read_calls.clear()
                for _ in range(10):
                    assert h.open_review("demo/alpha", "12") is rev
                assert len(read_calls) == 0, read_calls

                c = sqlite3.connect(store / "pr-105.sqlite3")
                rec = {
                    "source": {"repo": str(repo), "pr": 105, "title": "PR 105 updated"},
                    "items": [],
                    "comments": [{"id": 1, "resolved": False}],
                }
                c.execute("REPLACE INTO review VALUES (1, ?)", (json.dumps(rec),))
                c.commit()
                c.close()
                read_calls.clear()
                snap3 = h.snapshot()
                assert snap3["repositories"][0]["local"]["pr-105"]["notes"] == 1
                assert read_calls == ["pr-105.sqlite3"], read_calls

                c = sqlite3.connect(store / "pr-12.sqlite3")
                rec = {
                    "source": {"repo": str(repo), "pr": None, "title": "Local 12"},
                    "items": [],
                    "comments": [],
                }
                c.execute("REPLACE INTO review VALUES (1, ?)", (json.dumps(rec),))
                c.commit()
                c.close()
                rev2 = h.open_review("demo/alpha", "12")
                assert rev2.slug == "github-pr-12", rev2.slug
            finally:
                hub.read_review_summary = orig_read
        finally:
            os.environ["PATH"] = old_path


def test_hot_diff_file_cache_active_range_and_gzip():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        repo = root / "repo"
        repo.mkdir()
        git(repo, "init", "-qb", "main")
        git(repo, "config", "user.name", "Test")
        git(repo, "config", "user.email", "t@example.invalid")
        git(repo, "commit", "--allow-empty", "-qm", "base")
        base = git(repo, "rev-parse", "HEAD")
        git(repo, "switch", "-qc", "topic")
        (repo / "big.py").write_text("\n".join(f"line_{i} = {i}" for i in range(300)) + "\n")
        git(repo, "add", ".")
        git(repo, "commit", "-qm", "add big")
        c1 = git(repo, "rev-parse", "HEAD")

        cli = [sys.executable, str(SCRIPTS / "review.py"), "--review", "spd"]
        sp.check_call(
            [*cli, "init", "--base", "main", "--head", "HEAD", "--title", "Speed"],
            cwd=repo,
            env=GIT_ENV,
            stdout=sp.DEVNULL,
        )

        real_git = shutil.which("git")
        glog = root / "git.log"
        gdir = root / "gbin"
        gdir.mkdir()
        gwrap = gdir / "git"
        gwrap.write_text(
            f"#!/usr/bin/env python3\nimport os,sys\nopen({str(glog)!r},'a').write(' '.join(sys.argv[1:])+'\\n')\nos.execv({real_git!r},[{real_git!r},*sys.argv[1:]])\n"
        )
        gwrap.chmod(0o755)
        senv = dict(GIT_ENV, PATH=f"{gdir}:{os.environ['PATH']}")

        def take_git():
            if not glog.exists():
                return []
            lines = glog.read_text().splitlines()
            glog.write_text("")
            return lines

        with sp.Popen(
            [*cli, "serve", "--port", "0"], cwd=repo, env=senv, stdout=sp.PIPE, stderr=sp.DEVNULL, text=True
        ) as proc:
            try:
                url = proc.stdout.readline().strip()
                q = urllib.parse.urlencode({"commit": c1, "file": "big.py"})
                with urllib.request.urlopen(f"{url}/api/state") as r:
                    assert json.loads(r.read())["head"] == c1

                take_git()
                with urllib.request.urlopen(f"{url}/api/diff?{q}") as r:
                    d1 = json.loads(r.read())["diff"]
                with urllib.request.urlopen(f"{url}/api/file?{q}") as r:
                    f1 = json.loads(r.read())["content"]
                assert "+line_0 = 0" in d1 and "line_299 = 299" in f1

                take_git()
                for _ in range(5):
                    req = urllib.request.Request(f"{url}/api/diff?{q}", headers={"Accept-Encoding": "gzip"})
                    with urllib.request.urlopen(req) as r:
                        assert r.headers.get("Content-Encoding") == "gzip"
                        assert json.loads(gzip.decompress(r.read()))["diff"] == d1
                    req = urllib.request.Request(f"{url}/api/file?{q}", headers={"Accept-Encoding": "gzip"})
                    with urllib.request.urlopen(req) as r:
                        assert r.headers.get("Content-Encoding") == "gzip"
                        assert json.loads(gzip.decompress(r.read()))["content"] == f1
                calls = take_git()
                assert not any(c.startswith(("show ", "ls-tree ", "log ", "merge-base ")) for c in calls), (
                    calls
                )
                assert not any(c == "cat-file --batch" for c in calls), calls

                git(repo, "switch", "-qc", "rewritten", base)
                (repo / "other.py").write_text("y = 2\n")
                git(repo, "add", ".")
                git(repo, "commit", "-qm", "rewrite")
                try:
                    urllib.request.urlopen(f"{url}/api/diff?{q}")
                    raise AssertionError("expected 400 after branch rewrite")
                except urllib.error.HTTPError as exc:
                    assert exc.code == 400
                try:
                    urllib.request.urlopen(f"{url}/api/file?{q}")
                    raise AssertionError("expected 400 after branch rewrite")
                except urllib.error.HTTPError as exc:
                    assert exc.code == 400
            finally:
                proc.terminate()
                proc.wait(timeout=6)


def test_pr_diff_file_range_never_call_gh_and_closed_pr_skips_polling():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        gh_log = root / "gh.log"
        gh = root / "gh"
        gh.write_text(
            f"""#!/usr/bin/env python3
import sys
from pathlib import Path
with open({str(gh_log)!r}, "a") as f:
    f.write(" ".join(sys.argv[1:]) + "\\n")
if sys.argv[1:3] == ["pr", "view"]:
    print(Path("pr.json").read_text())
else:
    sys.exit(1)
"""
        )
        gh.chmod(0o755)
        old_path = os.environ["PATH"]
        os.environ["PATH"] = f"{root}:{old_path}"
        try:
            repo = root / "repo"
            repo.mkdir()
            git(repo, "init", "-qb", "main")
            git(repo, "config", "user.name", "Test")
            git(repo, "config", "user.email", "t@example.invalid")
            git(repo, "commit", "--allow-empty", "-qm", "base")
            base = git(repo, "rev-parse", "HEAD")
            git(repo, "switch", "-qc", "topic")
            (repo / "mod.py").write_text("val = 1\n")
            git(repo, "add", ".")
            git(repo, "commit", "-qm", "add mod")
            head = git(repo, "rev-parse", "HEAD")

            pr_json = {
                "baseRefOid": base,
                "headRefOid": head,
                "title": "PR Speed",
                "url": "https://github.com/demo/repo/pull/55",
                "body": "PR description body",
                "state": "OPEN",
                "isDraft": False,
                "author": {"login": "alice"},
                "baseRefName": "main",
                "headRefName": "topic",
                "mergeable": "MERGEABLE",
                "mergeStateStatus": "CLEAN",
                "reviewDecision": "REVIEW_REQUIRED",
            }
            (repo / "pr.json").write_text(json.dumps(pr_json))

            rev = review.Review(str(repo), "pr-55")
            source = {"repo": rev.repo, "base": None, "head": None, "title": None, "pr": 55}
            with rev.state(write=True, source=source, include_stats=True) as st:
                assert st["pr_body"] == "PR description body"
                assert st["pr_meta"] == {
                    "state": "OPEN",
                    "isDraft": False,
                    "url": "https://github.com/demo/repo/pull/55",
                    "author": "alice",
                    "isBot": False,
                    "baseRefName": "main",
                    "headRefName": "topic",
                    "isCrossRepository": None,
                    "mergeable": "MERGEABLE",
                    "mergeStateStatus": "CLEAN",
                    "reviewDecision": "REVIEW_REQUIRED",
                    "isArchived": False,
                    "viewerPermission": None,
                }
            init_calls = gh_log.read_text().splitlines()
            assert len([c for c in init_calls if c.startswith("pr view ")]) == 1, init_calls
            assert len([c for c in init_calls if c.startswith("repo view ")]) == 1, init_calls

            rev.expires = 0.0
            gh_log.write_text("")
            assert "+val = 1" in rev.cached_diff(head, "mod.py")
            assert "+val = 1" in rev.cached_range_diff(base, head, "mod.py")
            assert rev.cached_blob(head, "mod.py")["content"] == "val = 1\n"
            assert gh_log.read_text().splitlines() == []

            pr_json["state"] = "MERGED"
            (repo / "pr.json").write_text(json.dumps(pr_json))
            with rev.state(refresh=True, include_stats=True) as st:
                assert st["pr_meta"]["state"] == "MERGED"
            assert len(gh_log.read_text().splitlines()) == 1

            gh_log.write_text("")
            fresh_rev = review.Review(str(repo), "pr-55")
            with fresh_rev.state(refresh=False, include_stats=True) as st:
                assert st["pr_meta"]["state"] == "MERGED"
            assert gh_log.read_text().splitlines() == []

            with fresh_rev.state(refresh=True, include_stats=True) as st:
                assert st["head"] == head
            assert len(gh_log.read_text().splitlines()) == 1

            pr_json["state"] = "CLOSED"
            (repo / "pr.json").write_text(json.dumps(pr_json))
            with fresh_rev.state(refresh=True, include_stats=True) as st:
                assert st["pr_meta"]["state"] == "CLOSED"
            gh_log.write_text("")
            fresh_rev2 = review.Review(str(repo), "pr-55")
            with fresh_rev2.state(refresh=False, include_stats=True) as st:
                assert st["pr_meta"]["state"] == "CLOSED"
            assert gh_log.read_text().splitlines() == []
        finally:
            os.environ["PATH"] = old_path


def test_pure_pr_hub_excludes_local_reviews_and_returns_404():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        repo = root / "alpha"
        repo.mkdir()
        git(repo, "init", "-qb", "main")
        git(repo, "config", "user.name", "Test")
        git(repo, "config", "user.email", "t@example.invalid")
        git(repo, "remote", "add", "origin", "https://github.com/demo/alpha.git")
        git(repo, "commit", "--allow-empty", "-qm", "base")
        base = git(repo, "rev-parse", "HEAD")
        git(repo, "switch", "-qc", "topic")
        (repo / "a.py").write_text("a = 1\n")
        git(repo, "add", ".")
        git(repo, "commit", "-qm", "add a")
        c1 = git(repo, "rev-parse", "HEAD")

        rev_local = review.Review(str(repo), "local-topic")
        src_local = {"repo": rev_local.repo, "base": "main", "head": "topic", "title": "Local Topic", "pr": None}
        with rev_local.state(write=True, source=src_local, include_stats=True) as st:
            review.mark_reviewed(st, {"files": {"a.py": c1}})
            review.add_comment(rev_local.repo, st, {"item": "", "commit": c1, "body": "local note"})

        store = repo / ".git/show-me-change"
        c = sqlite3.connect(store / "pr-15.sqlite3")
        c.execute("CREATE TABLE review (id INTEGER PRIMARY KEY, data TEXT)")
        rec = {
            "source": {"repo": str(repo), "base": None, "head": None, "title": "PR 15", "pr": 15},
            "last_pr": [base, c1, "PR 15"],
            "pr_meta": {"state": "OPEN"},
            "items": [],
            "comments": [{"id": 1, "resolved": False, "replies": []}],
            "reviewed": {"items": {}, "files": {"a.py": c1}},
        }
        c.execute("REPLACE INTO review VALUES (1, ?)", (json.dumps(rec),))
        c.commit()
        c.close()

        h = local_hub({"demo/alpha": repo}, root / "cache")
        h.pages["demo/alpha"] = {"prs": [{"number": 15, "state": "OPEN", "title": "PR 15"}], "updated": 1}

        snap = h.snapshot()["repositories"][0]
        assert list(snap["local"]) == ["pr-15"], snap["local"]
        assert (snap["local"]["pr-15"]["reviewed_files"], snap["local"]["pr-15"]["total_files"]) == (1, 1)

        inbox = hub.cli_inbox(h, base_url="http://127.0.0.1:42739")
        assert len(inbox) == 1 and inbox[0]["pr"] == 15 and inbox[0]["kind"] == "pr", inbox

        listed = hub.cli_list(h, base_url="http://127.0.0.1:42739")
        assert "local" not in listed[0], listed[0]
        assert [p["number"] for p in listed[0]["prs"]] == [15]

        assert h.has_local_review("demo/alpha", "local-topic") is False
        try:
            h.open_review("demo/alpha", "local-topic")
            raise AssertionError("expected LookupError for non-PR key")
        except LookupError:
            pass

        with hub.ThreadingHTTPServer(("127.0.0.1", 0), hub.Dashboard) as srv:
            srv.hub = h
            srv.refresh = lambda manual=False: None
            t = hub.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            try:
                for p in (
                    "/r/demo/alpha/local/local-topic",
                    "/r/demo/alpha/local/local-topic/",
                    "/r/demo/alpha/local/local-topic/api/state",
                ):
                    try:
                        urllib.request.urlopen(f"http://127.0.0.1:{srv.server_port}{p}")
                        raise AssertionError(f"expected 404 for {p}")
                    except urllib.error.HTTPError as exc:
                        assert exc.code == 404, (p, exc.code)
                        exc.close()
            finally:
                srv.shutdown()
                t.join(timeout=5)


def test_shared_truth_ephemeral_title_slug_cli_list_and_ssr_escape():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        gh = root / "gh"
        gh.write_text(
            """#!/usr/bin/env python3
import sys
from pathlib import Path
if sys.argv[1:3] == ["pr", "view"]:
    print(Path("pr.json").read_text())
else:
    sys.exit(1)
"""
        )
        gh.chmod(0o755)
        old_path = os.environ["PATH"]
        os.environ["PATH"] = f"{root}:{old_path}"
        try:
            repo = root / "alpha"
            repo.mkdir()
            git(repo, "init", "-qb", "main")
            git(repo, "config", "user.name", "Test")
            git(repo, "config", "user.email", "t@example.invalid")
            git(repo, "remote", "add", "origin", "https://github.com/demo/alpha.git")
            (repo / "keep.py").write_text("k = 0\n")
            git(repo, "add", ".")
            git(repo, "commit", "-qm", "base")
            base = git(repo, "rev-parse", "HEAD")

            git(repo, "switch", "-qc", "topic")
            (repo / "temp.txt").write_text("ephemeral\n")
            (repo / "keep.py").write_text("k = 1\n")
            (repo / "real.py").write_text("r = 1\n")
            git(repo, "add", ".")
            git(repo, "commit", "-qm", "c1 add temp and real")
            c1 = git(repo, "rev-parse", "HEAD")

            (repo / "temp.txt").unlink()
            (repo / "keep.py").write_text("k = 0\n")
            git(repo, "add", "-A")
            git(repo, "commit", "-qm", "c2 delete temp and revert keep")
            head = git(repo, "rev-parse", "HEAD")

            dangerous_title = "Fix <!-- <script>alert(1)</script> title"
            pr42 = {
                "baseRefOid": base,
                "headRefOid": head,
                "title": dangerous_title,
                "url": "https://github.com/demo/alpha/pull/42",
                "body": "Body",
                "state": "OPEN",
                "isDraft": False,
                "author": {"login": "dev"},
                "baseRefName": "main",
                "headRefName": "topic",
                "mergeable": "MERGEABLE",
                "mergeStateStatus": "CLEAN",
                "reviewDecision": "APPROVED",
            }
            (repo / "pr.json").write_text(json.dumps(pr42))

            # Create two reviews bound to PR #42: a-custom (alphabetically earlier) and pr-42 (preferred)
            rev_custom = review.Review(str(repo), "a-custom")
            src42 = {"repo": rev_custom.repo, "base": None, "head": None, "title": None, "pr": 42}
            with rev_custom.state(write=True, source=src42, include_stats=True):
                pass

            rev42 = review.Review(str(repo), "pr-42")
            with rev42.state(write=True, source=src42, include_stats=True) as st:
                review.mark_reviewed(st, {"files": {"real.py": c1}})

            # Also create a merged PR #10 and closed PR #11 locally
            pr10 = dict(pr42, title="Merged PR 10", state="MERGED", url="https://github.com/demo/alpha/pull/10")
            (repo / "pr.json").write_text(json.dumps(pr10))
            rev10 = review.Review(str(repo), "pr-10")
            with rev10.state(write=True, source=dict(src42, pr=10), include_stats=True):
                pass

            pr11 = dict(pr42, title="Closed PR 11", state="CLOSED", url="https://github.com/demo/alpha/pull/11")
            (repo / "pr.json").write_text(json.dumps(pr11))
            rev11 = review.Review(str(repo), "pr-11")
            with rev11.state(write=True, source=dict(src42, pr=11), include_stats=True):
                pass

            # Restore PR 42 payload for refresh
            (repo / "pr.json").write_text(json.dumps(pr42))

            # 1. Shared truth across summarize_state / list_reviews / read_review_summary
            with rev42.state(local=True, include_stats=True) as st42:
                summary = review.summarize_state(st42)
            assert summary["files"] == {"total": 1, "read": ["real.py"], "unread": [], "stale": []}, summary
            assert summary["ready"] is True, summary

            listed_cli = {r["review"]: r for r in review.list_reviews(str(repo))}
            assert listed_cli["pr-42"]["reviewed_files"] == 1
            assert listed_cli["pr-42"]["total_files"] == 1
            assert listed_cli["pr-42"]["title"] == dangerous_title

            hub_info = hub.read_review_summary(rev42.path)
            assert hub_info["title"] == dangerous_title
            assert (hub_info["reviewed_files"], hub_info["total_files"]) == (1, 1)

            # 2. Unified PR slug tie-breaking (review.py vs hub.py both prefer pr-42 over a-custom)
            resolved_cli = review.resolve_review_by_pr(str(repo), 42)
            assert resolved_cli.slug == "pr-42"

            h = local_hub({"demo/alpha": repo}, root / "cache")
            h.pages["demo/alpha"] = {
                "prs": [
                    {"number": 42, "state": "OPEN", "title": dangerous_title, "isDraft": False},
                    {"number": 10, "state": "MERGED", "title": "Merged PR 10", "isDraft": False},
                ],
                "updated": 1,
            }
            opened_hub = h.open_review("demo/alpha", "42")
            assert opened_hub.slug == "pr-42"

            # 3. cli_list excludes MERGED (#10 in pages) & CLOSED (#11 only in sqlite pr_meta), keeps OPEN #42
            hub_list = hub.cli_list(h, base_url="http://127.0.0.1:42739")
            assert "local" not in hub_list[0], hub_list[0]
            prs = hub_list[0]["prs"]
            assert [p["number"] for p in prs] == [42], prs
            assert prs[0]["state"] == "OPEN"
            assert prs[0]["slug"] == "pr-42"
            assert (prs[0]["reviewed_files"], prs[0]["total_files"]) == (1, 1)

            # 4. Unified shell SSR escapes '<' to '\u003c' so neither '</script>' nor '<!-- <script>' appears raw
            with hub.ThreadingHTTPServer(("127.0.0.1", 0), hub.Dashboard) as srv:
                srv.hub = h
                srv.refresh = lambda manual=False: None
                t = hub.Thread(target=srv.serve_forever, daemon=True)
                t.start()
                try:
                    prefix = '<script id="hubBoot" type="application/json">'
                    for req_path, expected_active in (
                        ("/", None),
                        ("/r/demo/alpha/pr/42/", {"repo": "demo/alpha", "number": 42}),
                    ):
                        with urllib.request.urlopen(f"http://127.0.0.1:{srv.server_port}{req_path}") as resp:
                            assert resp.status == 200
                            assert resp.headers.get("Content-Type") == "text/html; charset=utf-8"
                            assert resp.headers.get("Cache-Control") == "no-store"
                            html = resp.read().decode("utf-8")
                        start = html.index(prefix) + len(prefix)
                        end = html.index("</script>", start)
                        boot_raw = html[start:end]
                        assert "<" not in boot_raw, boot_raw
                        assert r"\u003c!-- \u003cscript>alert(1)\u003c/script>" in boot_raw, boot_raw
                        boot_data = json.loads(boot_raw)
                        assert boot_data["hub"] is True
                        assert boot_data["active"] == expected_active
                        repo_entry = boot_data["open"]["repositories"][0]
                        assert repo_entry["prs"][0]["title"] == dangerous_title
                        assert repo_entry["historyCount"] == 1
                        assert repo_entry["mergedCount"] == 1
                        assert repo_entry["closedCount"] == 0
                        assert "repo" not in repo_entry["local"]["pr-42"]
                finally:
                    srv.shutdown()
                    t.join(timeout=5)
        finally:
            os.environ["PATH"] = old_path


def test_pr_actions_hub_repo_flag_and_errors():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        gh_log = root / "gh.log"
        gh = root / "gh"
        gh.write_text(
            f"""#!/usr/bin/env python3
import json, sys
from pathlib import Path
args = sys.argv[1:]
with open({str(gh_log)!r}, "a") as f:
    f.write(json.dumps(args) + "\\n")
pr_file = Path("pr.json")
pr = json.loads(pr_file.read_text())
if args[:2] == ["pr", "view"]:
    print(json.dumps(pr))
elif (Path.cwd() / "fail_gh").exists():
    sys.stderr.write("GraphQL: action forbidden\\n")
    sys.exit(1)
elif args[:2] == ["pr", "merge"]:
    pr["state"] = "MERGED"
    pr_file.write_text(json.dumps(pr))
elif args[:2] == ["pr", "close"]:
    pr["state"] = "CLOSED"
    pr_file.write_text(json.dumps(pr))
elif args[:2] == ["pr", "reopen"]:
    pr["state"] = "OPEN"
    pr_file.write_text(json.dumps(pr))
else:
    sys.exit(1)
"""
        )
        gh.chmod(0o755)
        old_path = os.environ["PATH"]
        os.environ["PATH"] = f"{root}:{old_path}"
        try:
            repo = root / "alpha"
            repo.mkdir()
            git(repo, "init", "-qb", "main")
            git(repo, "config", "user.name", "Test")
            git(repo, "config", "user.email", "t@example.invalid")
            git(repo, "commit", "--allow-empty", "-qm", "base")
            base = git(repo, "rev-parse", "HEAD")
            git(repo, "switch", "-qc", "topic")
            (repo / "x.py").write_text("x = 1\n")
            git(repo, "add", ".")
            git(repo, "commit", "-qm", "add x")
            head = git(repo, "rev-parse", "HEAD")
            pr_data = {
                "baseRefOid": base,
                "headRefOid": head,
                "title": "Action PR",
                "url": "https://github.com/demo/alpha/pull/77",
                "body": "desc",
                "state": "OPEN",
                "isDraft": False,
                "author": {"login": "alice"},
                "baseRefName": "main",
                "headRefName": "topic",
                "mergeable": "MERGEABLE",
                "mergeStateStatus": "CLEAN",
                "reviewDecision": "REVIEW_REQUIRED",
            }
            (repo / "pr.json").write_text(json.dumps(pr_data))
            rev = review.Review(str(repo), "pr-77")
            src = {
                "repo": rev.repo,
                "base": None,
                "head": None,
                "title": None,
                "pr": 77,
                "github": "demo/alpha",
            }
            with rev.state(write=True, source=src, include_stats=True):
                pass
            gh_log.write_text("")

            try:
                review.pr_action(rev, "review", {"action": "approve", "body": ""})
                raise AssertionError("expected ValueError for removed review action")
            except ValueError as exc:
                assert "不支持的 PR 操作" in str(exc)
            assert gh_log.read_text() == ""

            (repo / "fail_gh").write_text("1")
            try:
                review.pr_action(rev, "close", {})
                raise AssertionError("expected UpstreamError")
            except review.UpstreamError as exc:
                assert "GraphQL: action forbidden" in str(exc)
            (repo / "fail_gh").unlink()

            gh_log.write_text("")
            st = review.pr_action(rev, "close", {})
            assert st["pr_meta"]["state"] == "CLOSED"
            st = review.pr_action(rev, "reopen", {})
            assert st["pr_meta"]["state"] == "OPEN"
            st = review.pr_action(rev, "merge", {"method": "squash", "delete_branch": True})
            assert st["pr_meta"]["state"] == "MERGED"
            calls = [json.loads(line) for line in gh_log.read_text().splitlines()]
            assert ["pr", "close", "77", "-R", "demo/alpha"] in calls
            assert ["pr", "reopen", "77", "-R", "demo/alpha"] in calls
            assert ["pr", "merge", "77", "-R", "demo/alpha", "--squash", "--delete-branch"] in calls
        finally:
            os.environ["PATH"] = old_path



def test_github_sync_repo_archived_and_hub_slim_keys():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        resp_file = root / "resp.json"
        gh_log = root / "gh.log"
        gh = root / "gh"
        gh.write_text(
            f"""#!/usr/bin/env python3
import json, sys
from pathlib import Path
with open({str(gh_log)!r}, "a") as f:
    f.write(json.dumps(sys.argv[1:]) + "\\n")
print(Path({str(resp_file)!r}).read_text())
"""
        )
        gh.chmod(0o755)
        old_path = os.environ["PATH"]
        os.environ["PATH"] = f"{root}:{old_path}"
        try:
            node = {
                "number": 7,
                "title": "Archived PR",
                "url": "https://github.com/demo/old/pull/7",
                "state": "OPEN",
                "isDraft": False,
                "updatedAt": "2026-01-02T00:00:00Z",
                "headRefOid": "1" * 40,
                "baseRefOid": "0" * 40,
                "additions": 3,
                "deletions": 1,
                "changedFiles": 1,
                "author": {"login": "octo"},
            }
            resp_file.write_text(
                json.dumps(
                    {
                        "data": {
                            "repository": {
                                "isArchived": False,
                                "pullRequests": {
                                    "pageInfo": {"hasNextPage": False, "endCursor": None},
                                    "nodes": [node],
                                },
                            }
                        }
                    }
                )
            )
            prs = github_sync.sync("demo/old")
            assert len(prs) == 1 and prs[0]["repoArchived"] is False
            calls = [json.loads(line) for line in gh_log.read_text().splitlines()]
            assert any("isArchived" in arg for arg in calls[0]), calls[0]

            node_newer = dict(node, number=8, updatedAt="2026-01-03T00:00:00Z")
            resp_file.write_text(
                json.dumps(
                    {
                        "data": {
                            "repository": {
                                "isArchived": True,
                                "pullRequests": {
                                    "pageInfo": {"hasNextPage": False, "endCursor": None},
                                    "nodes": [node_newer],
                                },
                            }
                        }
                    }
                )
            )
            prs2 = github_sync.sync("demo/old", previous=prs)
            assert prs[0]["repoArchived"] is False
            assert {p["number"]: p["repoArchived"] for p in prs2} == {7: True, 8: True}

            repo = root / "old"
            repo.mkdir()
            git(repo, "init", "-qb", "main")
            git(repo, "config", "user.name", "Test")
            git(repo, "config", "user.email", "t@example.invalid")
            git(repo, "commit", "--allow-empty", "-qm", "base")
            for key in (
                "changedFiles",
                "baseRefName",
                "headRefName",
                "isCrossRepository",
                "mergeable",
                "mergeStateStatus",
                "reviewDecision",
            ):
                assert key in hub.Hub._SLIM_KEYS, key
            h = local_hub({"demo/old": repo}, root / "cache")
            h.pages["demo/old"] = {"prs": [dict(prs[0], changedFiles=29)], "updated": 1}
            slim_open = h.snapshot("open", slim=True)["repositories"][0]["prs"]
            assert len(slim_open) == 1 and slim_open[0]["changedFiles"] == 29, slim_open
            assert "headRefOid" not in slim_open[0] and "url" not in slim_open[0], slim_open
            assert h.update_pr_state(
                "demo/old",
                prs[0]["number"],
                "OPEN",
                pr_meta={
                    "baseRefName": "main",
                    "headRefName": "feat/stack-root",
                    "isCrossRepository": False,
                    "mergeable": "MERGEABLE",
                    "mergeStateStatus": "CLEAN",
                    "reviewDecision": "CHANGES_REQUESTED",
                },
            )
            slim_after = h.snapshot("open", slim=True)["repositories"][0]["prs"][0]
            assert slim_after["baseRefName"] == "main" and slim_after["headRefName"] == "feat/stack-root", slim_after
            assert slim_after["isCrossRepository"] is False, slim_after
            assert slim_after["reviewDecision"] == "CHANGES_REQUESTED", slim_after
            assert h.update_pr_state(
                "demo/old",
                prs[0]["number"],
                "OPEN",
                pr_meta={"reviewDecision": None},
            )
            slim_cleared = h.snapshot("open", slim=True)["repositories"][0]["prs"][0]
            assert slim_cleared["reviewDecision"] is None, slim_cleared[0]

            h.pages["demo/old"] = {"prs": prs2, "updated": 1}
            assert h.snapshot("open", slim=True)["repositories"][0]["prs"] == []
            assert h.snapshot("open", slim=True)["repositories"][0]["historyCount"] == 2
            slim_hist = h.snapshot("history", slim=True)["repositories"][0]["prs"]
            assert [p["repoArchived"] for p in slim_hist] == [True, True]
            assert [p["changedFiles"] for p in slim_hist] == [1, 1]
        finally:
            os.environ["PATH"] = old_path


def test_archived_repo_blocks_writes_and_persists_runtime_archived_error():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        gh_log = root / "gh.log"
        repo_view_file = root / "repo_view.json"
        action_err_file = root / "action_err.txt"
        gh = root / "gh"
        gh.write_text(
            f"""#!/usr/bin/env python3
import json, sys
from pathlib import Path
args = sys.argv[1:]
with open({str(gh_log)!r}, "a") as f:
    f.write(json.dumps(args) + "\\n")
if args[:2] == ["pr", "view"]:
    print(Path("pr.json").read_text())
elif args[:2] == ["repo", "view"]:
    rv = Path({str(repo_view_file)!r})
    if rv.exists():
        print(rv.read_text())
    else:
        sys.exit(1)
elif args[:2] in (["pr", "merge"], ["pr", "close"], ["pr", "reopen"]):
    ef = Path({str(action_err_file)!r})
    if ef.exists():
        sys.stderr.write(ef.read_text())
        sys.exit(1)
else:
    sys.exit(1)
"""
        )
        gh.chmod(0o755)
        old_path = os.environ["PATH"]
        os.environ["PATH"] = f"{root}:{old_path}"
        try:
            def init_repo(name, pr_num):
                repo = root / name
                repo.mkdir()
                git(repo, "init", "-qb", "main")
                git(repo, "config", "user.name", "Test")
                git(repo, "config", "user.email", "t@example.invalid")
                git(repo, "commit", "--allow-empty", "-qm", "base")
                base = git(repo, "rev-parse", "HEAD")
                git(repo, "switch", "-qc", "topic")
                (repo / "a.py").write_text("x = 1\n")
                git(repo, "add", ".")
                git(repo, "commit", "-qm", "add a")
                head = git(repo, "rev-parse", "HEAD")
                (repo / "pr.json").write_text(
                    json.dumps(
                        {
                            "baseRefOid": base,
                            "headRefOid": head,
                            "title": f"PR {pr_num}",
                            "url": f"https://github.com/demo/{name}/pull/{pr_num}",
                            "body": "",
                            "state": "OPEN",
                            "isDraft": False,
                            "author": {"login": "alice"},
                            "baseRefName": "main",
                            "headRefName": "topic",
                            "mergeable": "MERGEABLE",
                            "mergeStateStatus": "CLEAN",
                            "reviewDecision": "REVIEW_REQUIRED",
                        }
                    )
                )
                return repo

            # Case 1: gh repo view reports isArchived=True upfront -> HTTP 400 without calling gh
            repo1 = init_repo("arch1", 21)
            repo_view_file.write_text(json.dumps({"isArchived": True, "viewerPermission": "ADMIN"}))
            rev1 = review.Review(str(repo1), "pr-21")
            src1 = {"repo": rev1.repo, "base": None, "head": None, "title": None, "pr": 21}
            with rev1.state(write=True, source=src1, include_stats=True) as st1:
                assert st1["pr_meta"]["isArchived"] is True
                assert st1["pr_meta"]["viewerPermission"] == "ADMIN"

            with review.ThreadingHTTPServer(("127.0.0.1", 0), review.Handler) as srv:
                srv.review = rev1
                t = hub.Thread(target=srv.serve_forever, daemon=True)
                t.start()
                try:
                    gh_log.write_text("")
                    for endpoint, body in (
                        ("/api/pr/merge", {"method": "squash", "delete_branch": False}),
                        ("/api/pr/close", {}),
                        ("/api/pr/reopen", {}),
                    ):
                        req = urllib.request.Request(
                            f"http://127.0.0.1:{srv.server_port}{endpoint}",
                            data=json.dumps(body).encode(),
                            headers={"Content-Type": "application/json", "Sec-Fetch-Site": "same-origin"},
                            method="POST",
                        )
                        try:
                            urllib.request.urlopen(req)
                            raise AssertionError(f"expected 400 for {endpoint}")
                        except urllib.error.HTTPError as exc:
                            assert exc.code == 400, (endpoint, exc.code)
                            payload = json.loads(exc.read())
                            assert payload == {"error": "Repository is archived (read-only)"}, payload
                            exc.close()
                    assert gh_log.read_text() == "", gh_log.read_text()
                finally:
                    srv.shutdown()
                    t.join(timeout=5)

            # Case 2: repo initially not marked archived, gh returns archived/read-only error ->
            # HTTP 400, persisted in SQLite, subsequent write blocked without calling gh
            repo_view_file.unlink()
            repo2 = init_repo("arch2", 22)
            rev2 = review.Review(str(repo2), "pr-22")
            src2 = {"repo": rev2.repo, "base": None, "head": None, "title": None, "pr": 22}
            with rev2.state(write=True, source=src2, include_stats=True) as st2:
                assert st2["pr_meta"]["isArchived"] is False
                assert st2["pr_meta"]["viewerPermission"] is None

            action_err_file.write_text("GraphQL: Repository was archived so is read-only.\n")
            with review.ThreadingHTTPServer(("127.0.0.1", 0), review.Handler) as srv:
                srv.review = rev2
                t = hub.Thread(target=srv.serve_forever, daemon=True)
                t.start()
                try:
                    gh_log.write_text("")
                    req = urllib.request.Request(
                        f"http://127.0.0.1:{srv.server_port}/api/pr/merge",
                        data=json.dumps({"method": "squash", "delete_branch": True}).encode(),
                        headers={"Content-Type": "application/json", "Sec-Fetch-Site": "same-origin"},
                        method="POST",
                    )
                    try:
                        urllib.request.urlopen(req)
                        raise AssertionError("expected 400 on runtime archived error")
                    except urllib.error.HTTPError as exc:
                        assert exc.code == 400, exc.code
                        payload = json.loads(exc.read())
                        assert payload == {"error": "Repository is archived (read-only)"}, payload
                        exc.close()

                    calls = [json.loads(line) for line in gh_log.read_text().splitlines()]
                    assert calls == [["pr", "merge", "22", "-R", "demo/arch2", "--squash", "--delete-branch"]], calls

                    fresh_rev2 = review.Review(str(repo2), "pr-22")
                    with fresh_rev2.state(local=True, include_stats=True) as persisted:
                        assert persisted["pr_meta"]["isArchived"] is True

                    gh_log.write_text("")
                    req2 = urllib.request.Request(
                        f"http://127.0.0.1:{srv.server_port}/api/pr/close",
                        data=b"{}",
                        headers={"Content-Type": "application/json", "Sec-Fetch-Site": "same-origin"},
                        method="POST",
                    )
                    try:
                        urllib.request.urlopen(req2)
                        raise AssertionError("expected 400 after archived persistence")
                    except urllib.error.HTTPError as exc:
                        assert exc.code == 400, exc.code
                        assert json.loads(exc.read()) == {"error": "Repository is archived (read-only)"}
                        exc.close()
                    assert gh_log.read_text() == "", gh_log.read_text()
                finally:
                    srv.shutdown()
                    t.join(timeout=5)
        finally:
            os.environ["PATH"] = old_path


def test_cli_init_pr_action_always_passes_repo_flag_without_source_github():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        gh_log = root / "gh.log"
        gh = root / "gh"
        gh.write_text(
            f"""#!/usr/bin/env python3
import json, sys
from pathlib import Path
args = sys.argv[1:]
with open({str(gh_log)!r}, "a") as f:
    f.write(json.dumps(args) + "\\n")
pr_file = Path("pr.json")
pr = json.loads(pr_file.read_text())
if args[:2] == ["pr", "view"]:
    print(json.dumps(pr))
elif args[:2] == ["pr", "merge"]:
    pr["state"] = "MERGED"
    pr_file.write_text(json.dumps(pr))
else:
    sys.exit(1)
"""
        )
        gh.chmod(0o755)
        old_path = os.environ["PATH"]
        os.environ["PATH"] = f"{root}:{old_path}"
        try:
            repo = root / "cli_repo"
            repo.mkdir()
            git(repo, "init", "-qb", "main")
            git(repo, "config", "user.name", "Test")
            git(repo, "config", "user.email", "t@example.invalid")
            git(repo, "commit", "--allow-empty", "-qm", "base")
            base = git(repo, "rev-parse", "HEAD")
            git(repo, "switch", "-qc", "topic")
            (repo / "m.py").write_text("m = 1\n")
            git(repo, "add", ".")
            git(repo, "commit", "-qm", "add m")
            head = git(repo, "rev-parse", "HEAD")
            (repo / "pr.json").write_text(
                json.dumps(
                    {
                        "baseRefOid": base,
                        "headRefOid": head,
                        "title": "CLI PR",
                        "url": "https://github.com/octo/cli-repo/pull/79",
                        "body": "",
                        "state": "OPEN",
                        "isDraft": False,
                        "author": {"login": "bob"},
                    }
                )
            )
            rev = review.Review(str(repo), "pr-79")
            # CLI-style source without "github" key
            src = {"repo": rev.repo, "base": None, "head": None, "title": None, "pr": 79}
            with rev.state(write=True, source=src, include_stats=True):
                pass
            gh_log.write_text("")
            st = review.pr_action(rev, "merge", {"method": "squash", "delete_branch": True})
            assert st["pr_meta"]["state"] == "MERGED"
            calls = [json.loads(line) for line in gh_log.read_text().splitlines()]
            assert calls[0] == ["pr", "merge", "79", "-R", "octo/cli-repo", "--squash", "--delete-branch"], calls
        finally:
            os.environ["PATH"] = old_path


def test_hub_dashboard_pr_actions_sync_pages_state_and_refresh():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        gh = root / "gh"
        gh.write_text(
            """#!/usr/bin/env python3
import json, sys
from pathlib import Path
args = sys.argv[1:]
pr_file = Path("pr.json")
if args[:2] == ["pr", "view"]:
    print(pr_file.read_text())
elif args[:2] == ["pr", "close"]:
    pr = json.loads(pr_file.read_text())
    pr["state"] = "CLOSED"
    pr_file.write_text(json.dumps(pr))
elif args[:2] == ["pr", "reopen"]:
    pr = json.loads(pr_file.read_text())
    pr["state"] = "OPEN"
    pr_file.write_text(json.dumps(pr))
elif args[:2] == ["pr", "merge"]:
    pr = json.loads(pr_file.read_text())
    pr["state"] = "MERGED"
    pr_file.write_text(json.dumps(pr))
else:
    sys.exit(1)
"""
        )
        gh.chmod(0o755)
        old_path = os.environ["PATH"]
        os.environ["PATH"] = f"{root}:{old_path}"
        try:
            repo = root / "alpha"
            repo.mkdir()
            git(repo, "init", "-qb", "main")
            git(repo, "config", "user.name", "Test")
            git(repo, "config", "user.email", "t@example.invalid")
            git(repo, "remote", "add", "origin", "https://github.com/demo/alpha.git")
            git(repo, "commit", "--allow-empty", "-qm", "base")
            base = git(repo, "rev-parse", "HEAD")
            git(repo, "switch", "-qc", "topic")
            (repo / "f.py").write_text("f = 1\n")
            git(repo, "add", ".")
            git(repo, "commit", "-qm", "add f")
            head = git(repo, "rev-parse", "HEAD")
            pr_data = {
                "number": 12,
                "baseRefOid": base,
                "headRefOid": head,
                "title": "Hub Action PR",
                "url": "https://github.com/demo/alpha/pull/12",
                "body": "",
                "state": "OPEN",
                "isDraft": False,
                "author": {"login": "alice"},
                "updatedAt": "2026-01-01T00:00:00Z",
            }
            (repo / "pr.json").write_text(json.dumps(pr_data))

            h = local_hub({"demo/alpha": repo}, root / "cache")
            h.pages["demo/alpha"] = {"prs": [dict(pr_data)], "updated": 1}
            refresh_calls = []

            def spy_refresh(manual=False):
                refresh_calls.append(manual)


            with hub.ThreadingHTTPServer(("127.0.0.1", 0), hub.Dashboard) as srv:
                srv.hub = h
                srv.refresh = spy_refresh
                t = hub.Thread(target=srv.serve_forever, daemon=True)
                t.start()
                try:
                    def post(endpoint, body):
                        req = urllib.request.Request(
                            f"http://127.0.0.1:{srv.server_port}{endpoint}",
                            data=json.dumps(body).encode(),
                            headers={"Content-Type": "application/json", "Sec-Fetch-Site": "same-origin"},
                            method="POST",
                        )
                        with urllib.request.urlopen(req) as resp:
                            assert resp.status == 200
                            return json.loads(resp.read())

                    res_close = post("/r/demo/alpha/pr/12/api/pr/close", {})
                    assert res_close["pr_meta"]["state"] == "CLOSED"
                    assert h.pages["demo/alpha"]["prs"][0]["state"] == "CLOSED"
                    assert refresh_calls == [True], refresh_calls
                    snap_open = h.snapshot("open", slim=True)["repositories"][0]
                    assert snap_open["prs"] == [] and snap_open["historyCount"] == 1

                    res_reopen = post("/r/demo/alpha/pr/12/api/pr/reopen", {})
                    assert res_reopen["pr_meta"]["state"] == "OPEN"
                    assert h.pages["demo/alpha"]["prs"][0]["state"] == "OPEN"
                    assert refresh_calls == [True, True], refresh_calls
                    snap_open2 = h.snapshot("open", slim=True)["repositories"][0]
                    assert len(snap_open2["prs"]) == 1 and snap_open2["historyCount"] == 0

                    res_merge = post("/r/demo/alpha/pr/12/api/pr/merge", {"method": "squash", "delete_branch": True})
                    assert res_merge["pr_meta"]["state"] == "MERGED"
                    assert h.pages["demo/alpha"]["prs"][0]["state"] == "MERGED"
                    assert refresh_calls == [True, True, True], refresh_calls
                    snap_hist = h.snapshot("history", slim=True)["repositories"][0]
                    assert len(snap_hist["prs"]) == 1 and snap_hist["prs"][0]["state"] == "MERGED"
                finally:
                    srv.shutdown()
                    t.join(timeout=5)
        finally:
            os.environ["PATH"] = old_path


def test_hub_fallback_repo_after_temp_worktree_deleted():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        repo = root / "alpha"
        repo.mkdir()
        git(repo, "init", "-qb", "main")
        git(repo, "config", "user.name", "Test")
        git(repo, "config", "user.email", "t@example.invalid")
        git(repo, "remote", "add", "origin", "https://github.com/demo/alpha.git")
        git(repo, "commit", "--allow-empty", "-qm", "base")
        base = git(repo, "rev-parse", "HEAD")

        wt = root / "temp-wt"
        git(repo, "worktree", "add", "-q", "-b", "topic", str(wt))
        (wt / "a.py").write_text("a = 1\n")
        (wt / "b.py").write_text("b = 2\n")
        git(wt, "add", ".")
        git(wt, "commit", "-qm", "add a and b")
        c1 = git(wt, "rev-parse", "HEAD")

        rev_local = review.Review(str(wt), "wt-local")
        src_local = {"repo": rev_local.repo, "base": "main", "head": "topic", "title": "WT Local", "pr": None}
        with rev_local.state(write=True, source=src_local, include_stats=True) as st:
            review.mark_reviewed(st, {"files": {"a.py": c1}})
            review.add_comment(rev_local.repo, st, {"item": "", "commit": c1, "body": "local comment"})

        pr_path = repo / ".git/show-me-change/pr-33.sqlite3"
        c = sqlite3.connect(pr_path)
        c.execute("CREATE TABLE review (id INTEGER PRIMARY KEY, data TEXT)")
        rec = {
            "source": {"repo": str(wt.resolve()), "base": None, "head": None, "title": "WT PR 33", "pr": 33},
            "last_pr": [base, c1, "WT PR 33"],
            "pr_meta": {"state": "OPEN"},
            "items": [],
            "comments": [{"id": 1, "resolved": False, "replies": []}],
            "reviewed": {"items": {}, "files": {"a.py": c1}},
        }
        c.execute("REPLACE INTO review VALUES (1, ?)", (json.dumps(rec),))
        c.commit()
        c.close()

        # Remove the temporary worktree that created the review
        git(repo, "worktree", "remove", "--force", str(wt))
        assert not wt.exists()

        # Backward-compatible 1-arg call still works without raising
        single_arg = hub.read_review_summary(pr_path)
        assert single_arg is not None and (single_arg["reviewed_files"], single_arg["total_files"]) == (0, 0)

        h = local_hub({"demo/alpha": repo}, root / "cache")
        h.pages["demo/alpha"] = {"prs": [{"number": 33, "state": "OPEN", "title": "WT PR 33"}], "updated": 1}
        snap_locals = h.snapshot()["repositories"][0]["local"]
        assert list(snap_locals) == ["pr-33"], snap_locals
        snap_loc = snap_locals["pr-33"]
        assert (snap_loc["reviewed_files"], snap_loc["total_files"]) == (1, 2), snap_loc

        single = h._read_single_local("demo/alpha", "pr-33")
        assert (single["reviewed_files"], single["total_files"]) == (1, 2), single

        inbox = hub.cli_inbox(h, base_url="http://127.0.0.1:42739")
        assert len(inbox) == 1 and inbox[0]["pr"] == 33 and (inbox[0]["reviewed_files"], inbox[0]["total_files"]) == (1, 2), inbox

        listed_repo = hub.cli_list(h, base_url="http://127.0.0.1:42739")[0]
        assert "local" not in listed_repo, listed_repo
        listed_prs = listed_repo["prs"]
        assert len(listed_prs) == 1 and (listed_prs[0]["reviewed_files"], listed_prs[0]["total_files"]) == (1, 2), listed_prs


def test_http11_keep_alive_connection_reuse():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        repo = root / "alpha"
        repo.mkdir()
        git(repo, "init", "-qb", "main")
        git(repo, "config", "user.name", "Test")
        git(repo, "config", "user.email", "t@example.invalid")
        git(repo, "remote", "add", "origin", "https://github.com/demo/alpha.git")
        git(repo, "commit", "--allow-empty", "-qm", "base")

        h = local_hub({"demo/alpha": repo}, root / "cache")
        h.pages["demo/alpha"] = {
            "prs": [{"number": 12, "state": "OPEN", "title": "Keep-Alive PR"}],
            "updated": 1,
        }

        with hub.ThreadingHTTPServer(("127.0.0.1", 0), hub.Dashboard) as srv:
            srv.hub = h
            srv.refresh = lambda manual=False: None
            t = hub.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            conn = http.client.HTTPConnection("127.0.0.1", srv.server_port, timeout=5)
            try:
                # 1. 200 OK
                conn.request("GET", "/api/pulls?scope=open&slim=1")
                r1 = conn.getresponse()
                body1 = r1.read()
                assert r1.version == 11 and r1.status == 200, (r1.version, r1.status)
                assert int(r1.getheader("Content-Length")) == len(body1)
                etag = r1.getheader("ETag")
                assert etag
                sock_fd = conn.sock.fileno()

                # 2. 304 Not Modified on same socket
                conn.request("GET", "/api/pulls?scope=open&slim=1", headers={"If-None-Match": etag})
                r2 = conn.getresponse()
                assert r2.read() == b"" and r2.status == 304
                assert conn.sock.fileno() == sock_fd

                # 3. 404 Not Found on same socket
                conn.request("GET", "/r/demo/alpha/local/nope/")
                r3 = conn.getresponse()
                body3 = r3.read()
                assert r3.status == 404 and int(r3.getheader("Content-Length")) == len(body3)
                assert conn.sock.fileno() == sock_fd

                # 4. 204 No Content on same socket (uninitialized PR prefetch)
                conn.request("GET", "/r/demo/alpha/pr/12/api/state?prefetch=1")
                r4 = conn.getresponse()
                assert r4.read() == b"" and r4.status == 204 and r4.getheader("Content-Length") == "0"
                assert conn.sock.fileno() == sock_fd

                # 5. 301 Redirect on same socket
                conn.request("GET", "/r/demo/alpha/pr/12")
                r5 = conn.getresponse()
                assert r5.read() == b"" and r5.status == 301 and r5.getheader("Content-Length") == "0"
                assert conn.sock.fileno() == sock_fd

                # 6. POST /api/sync with body drained, followed by GET 200 on same socket
                conn.request(
                    "POST",
                    "/api/sync",
                    body=b"{}",
                    headers={"Content-Type": "application/json", "Sec-Fetch-Site": "same-origin"},
                )
                r6 = conn.getresponse()
                body6 = r6.read()
                assert r6.status == 200 and json.loads(body6) == {"syncing": True}
                assert conn.sock.fileno() == sock_fd

                conn.request("GET", "/api/pulls?scope=open&slim=1")
                r7 = conn.getresponse()
                assert r7.status == 200 and len(r7.read()) == len(body1)
                assert conn.sock.fileno() == sock_fd

                # 7. Rejected POST with unread body must cleanly close connection instead of hanging
                conn2 = http.client.HTTPConnection("127.0.0.1", srv.server_port, timeout=5)
                try:
                    conn2.request(
                        "POST",
                        "/api/sync",
                        body=b'{"x":1}',
                        headers={"Content-Type": "application/json", "Sec-Fetch-Site": "cross-site"},
                    )
                    r8 = conn2.getresponse()
                    body8 = r8.read()
                    assert r8.status == 403 and int(r8.getheader("Content-Length")) == len(body8)
                    assert (r8.getheader("Connection") or "").lower() == "close"
                finally:
                    conn2.close()
            finally:
                conn.close()
                srv.shutdown()
                t.join(timeout=5)


def test_swr_api_state_non_blocking_and_refresh_sync():
    assert review._REPO_FLAGS_TTL == 600.0
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        gh_log = root / "gh.log"
        slow_flag = root / "slow_gh"
        gh = root / "gh"
        gh.write_text(
            f"""#!/usr/bin/env python3
import sys, time
from pathlib import Path
with open({str(gh_log)!r}, "a") as f:
    f.write(" ".join(sys.argv[1:]) + "\\n")
if sys.argv[1:3] == ["pr", "view"]:
    if Path({str(slow_flag)!r}).exists():
        time.sleep(0.6)
    print(Path("pr.json").read_text())
else:
    sys.exit(1)
"""
        )
        gh.chmod(0o755)
        old_path = os.environ["PATH"]
        os.environ["PATH"] = f"{root}:{old_path}"
        try:
            repo = root / "repo"
            repo.mkdir()
            git(repo, "init", "-qb", "main")
            git(repo, "config", "user.name", "Test")
            git(repo, "config", "user.email", "t@example.invalid")
            git(repo, "commit", "--allow-empty", "-qm", "base")
            base = git(repo, "rev-parse", "HEAD")
            git(repo, "switch", "-qc", "topic")
            (repo / "m.py").write_text("v = 1\n")
            git(repo, "add", ".")
            git(repo, "commit", "-qm", "c1")
            c1 = git(repo, "rev-parse", "HEAD")
            (repo / "m.py").write_text("v = 2\n")
            git(repo, "add", ".")
            git(repo, "commit", "-qm", "c2")
            c2 = git(repo, "rev-parse", "HEAD")
            (repo / "m.py").write_text("v = 3\n")
            git(repo, "add", ".")
            git(repo, "commit", "-qm", "c3")
            c3 = git(repo, "rev-parse", "HEAD")

            pr_data = {
                "baseRefOid": base,
                "headRefOid": c1,
                "title": "SWR PR",
                "url": "https://github.com/demo/repo/pull/66",
                "body": "SWR body",
                "state": "OPEN",
                "isDraft": False,
                "author": {"login": "alice"},
            }
            (repo / "pr.json").write_text(json.dumps(pr_data))

            rev = review.Review(str(repo), "pr-66")
            src = {"repo": rev.repo, "base": None, "head": None, "title": None, "pr": 66}
            with rev.state(write=True, source=src, include_stats=True):
                pass

            # Expire TTL, advance remote PR to c2, enable 0.6s slow gh
            rev.expires = 0.0
            gh_log.write_text("")
            (repo / "pr.json").write_text(json.dumps(dict(pr_data, headRefOid=c2)))
            slow_flag.write_text("1")

            with review.ThreadingHTTPServer(("127.0.0.1", 0), review.Handler) as srv:
                srv.review = rev
                t = hub.Thread(target=srv.serve_forever, daemon=True)
                t.start()
                try:
                    base_url = f"http://127.0.0.1:{srv.server_port}"

                    def get_state(path="/api/state"):
                        t0 = time.monotonic()
                        with urllib.request.urlopen(base_url + path) as r:
                            return json.loads(r.read()), time.monotonic() - t0

                    # 4 concurrent /api/state requests must return immediately (< 100ms) with cached c1
                    with ThreadPoolExecutor(4) as pool:
                        results = list(pool.map(lambda _: get_state("/api/state"), range(4)))
                    for payload, elapsed in results:
                        assert elapsed < 0.1, f"SWR /api/state blocked for {elapsed:.3f}s"
                        assert payload["head"] == c1, payload["head"]
                        assert payload["pr_body"] == "SWR body"
                        assert payload["stats"]["m.py"]["additions"] == 1

                    # Wait for deduplicated background sync_pr to complete
                    deadline = time.monotonic() + 3.0
                    while time.monotonic() < deadline:
                        payload, elapsed = get_state("/api/state")
                        if payload["head"] == c2:
                            assert elapsed < 0.1
                            break
                        time.sleep(0.05)
                    else:
                        raise AssertionError("background SWR sync_pr did not update head to c2")

                    # Background refresh must have been deduplicated to a single gh pr view call
                    pr_views = [ln for ln in gh_log.read_text().splitlines() if ln.startswith("pr view ")]
                    assert len(pr_views) == 1, pr_views

                    # Explicit ?refresh=1 synchronously waits for gh and returns c3 immediately
                    (repo / "pr.json").write_text(json.dumps(dict(pr_data, headRefOid=c3)))
                    payload_sync, elapsed_sync = get_state("/api/state?refresh=1")
                    assert payload_sync["head"] == c3, payload_sync["head"]
                    assert elapsed_sync >= 0.55, f"expected sync refresh to wait for gh, got {elapsed_sync:.3f}s"
                finally:
                    srv.shutdown()
                    t.join(timeout=5)
        finally:
            os.environ["PATH"] = old_path


def test_batch_diffs_range_and_commit_byte_identical_and_cache_warming():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        repo = root / "repo"
        repo.mkdir()
        git(repo, "init", "-qb", "main")
        git(repo, "config", "user.name", "Test")
        git(repo, "config", "user.email", "t@example.invalid")
        (repo / "removed.txt").write_text("bye\n")
        (repo / "rules").write_text("old rule file\n")
        git(repo, "add", ".")
        git(repo, "commit", "-qm", "base")
        base = git(repo, "rev-parse", "HEAD")

        git(repo, "switch", "-qc", "topic")
        (repo / "a.py").write_text("a = 1\nb = 2\n")
        (repo / "dir").mkdir()
        (repo / "dir/b.py").write_text("def f():\n    return 42\n")
        (repo / "with space").mkdir()
        (repo / "with space/file name.txt").write_text("hello world\n")
        (repo / "中文文档.md").write_text("# 标题\n内容\n")
        (repo / "empty.txt").write_text("")
        (repo / "bin.dat").write_bytes(b"\x00\x01\x02\xff\xfePNG")
        (repo / "no_nl.txt").write_text("no newline")
        (repo / "removed.txt").unlink()
        (repo / "huge.txt").write_text(("x" * 100 + "\n") * 6000)
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", "c1 multi")
        c1 = git(repo, "rev-parse", "HEAD")

        # c2: file -> directory collision ("rules" deleted, "rules/default.py" added)
        (repo / "rules").unlink()
        (repo / "rules").mkdir()
        (repo / "rules/default.py").write_text("DEFAULT = True\n")
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", "c2 rules dir")
        c2 = git(repo, "rev-parse", "HEAD")

        cli = [sys.executable, str(SCRIPTS / "review.py"), "--review", "bdiff"]
        sp.check_call(
            [*cli, "init", "--base", "main", "--head", "HEAD", "--title", "Batch Diff"],
            cwd=repo,
            env=GIT_ENV,
            stdout=sp.DEVNULL,
        )

        real_git = shutil.which("git")
        glog = root / "git.log"
        gdir = root / "gbin"
        gdir.mkdir()
        gwrap = gdir / "git"
        gwrap.write_text(
            f"#!/usr/bin/env python3\nimport os,sys\nopen({str(glog)!r},'a').write(' '.join(sys.argv[1:])+'\\n')\nos.execv({real_git!r},[{real_git!r},*sys.argv[1:]])\n"
        )
        gwrap.chmod(0o755)
        senv = dict(GIT_ENV, PATH=f"{gdir}:{os.environ['PATH']}")

        def take_git():
            if not glog.exists():
                return []
            lines = glog.read_text().splitlines()
            glog.write_text("")
            return lines

        # Precompute ground-truth single-file patches directly
        range_files = [
            "a.py",
            "dir/b.py",
            "with space/file name.txt",
            "中文文档.md",
            "empty.txt",
            "bin.dat",
            "no_nl.txt",
            "removed.txt",
            "rules",
            "rules/default.py",
        ]
        expected_range = {p: review._raw_range_diff(str(repo), base, c2, p) for p in range_files}
        c1_files = [
            "a.py",
            "dir/b.py",
            "with space/file name.txt",
            "中文文档.md",
            "empty.txt",
            "bin.dat",
            "no_nl.txt",
            "removed.txt",
        ]
        expected_c1 = {p: review._raw_file_diff(str(repo), c1, p) for p in c1_files}
        expected_c2 = {p: review._raw_file_diff(str(repo), c2, p) for p in ("rules", "rules/default.py")}

        with sp.Popen(
            [*cli, "serve", "--port", "0"], cwd=repo, env=senv, stdout=sp.PIPE, stderr=sp.DEVNULL, text=True
        ) as proc:
            try:
                url = proc.stdout.readline().strip()
                # Warm active_range / range_index
                with urllib.request.urlopen(f"{url}/api/state") as r:
                    assert json.loads(r.read())["head"] == c2

                # 1. Range batch diff: 1 git diff subprocess, gzip + immutable, omits huge.txt
                take_git()
                q_range = urllib.parse.urlencode({"base": base, "head": c2})
                req = urllib.request.Request(f"{url}/api/diffs?{q_range}", headers={"Accept-Encoding": "gzip"})
                with urllib.request.urlopen(req) as r:
                    assert r.headers.get("Content-Encoding") == "gzip"
                    assert "immutable" in (r.headers.get("Cache-Control") or "")
                    assert r.headers.get("ETag")
                    payload = json.loads(gzip.decompress(r.read()))
                calls = take_git()
                diff_calls = [c for c in calls if " diff " in f" {c} " and "--numstat" not in c]
                assert len(diff_calls) == 1, calls
                assert payload["base"] == base and payload["head"] == c2
                assert "huge.txt" not in payload["diffs"]
                for p, expected in expected_range.items():
                    assert payload["diffs"].get(p) == expected, (p, payload["diffs"].get(p), expected)

                # Subsequent per-file /api/range hits warmed _diff_cache (0 git diff calls)
                take_git()
                for p, expected in expected_range.items():
                    qp = urllib.parse.urlencode({"base": base, "head": c2, "file": p})
                    with urllib.request.urlopen(f"{url}/api/range?{qp}") as r:
                        assert json.loads(r.read())["diff"] == expected, p
                calls = take_git()
                assert not any(" diff " in f" {c} " and "--numstat" not in c for c in calls), calls

                # 2. Commit batch diff (c1): 1 git show subprocess, byte-identical, warms _diff_cache
                take_git()
                q_c1 = urllib.parse.urlencode({"commit": c1})
                req = urllib.request.Request(f"{url}/api/diffs?{q_c1}", headers={"Accept-Encoding": "gzip"})
                with urllib.request.urlopen(req) as r:
                    assert r.headers.get("Content-Encoding") == "gzip"
                    assert "immutable" in (r.headers.get("Cache-Control") or "")
                    payload_c1 = json.loads(gzip.decompress(r.read()))
                calls = take_git()
                show_calls = [c for c in calls if " show " in f" {c} "]
                assert len(show_calls) == 1, calls
                assert payload_c1["commit"] == c1
                assert "huge.txt" not in payload_c1["diffs"]
                for p, expected in expected_c1.items():
                    assert payload_c1["diffs"].get(p) == expected, p

                take_git()
                for p, expected in expected_c1.items():
                    qp = urllib.parse.urlencode({"commit": c1, "file": p})
                    with urllib.request.urlopen(f"{url}/api/diff?{qp}") as r:
                        assert json.loads(r.read())["diff"] == expected, p
                calls = take_git()
                assert not any(" show " in f" {c} " for c in calls), calls

                # 3. Commit batch diff (c2) with file/dir collision (rules & rules/default.py)
                take_git()
                q_c2 = urllib.parse.urlencode({"commit": c2})
                with urllib.request.urlopen(f"{url}/api/diffs?{q_c2}") as r:
                    payload_c2 = json.loads(r.read())
                calls = take_git()
                assert len([c for c in calls if " show " in f" {c} "]) == 1, calls
                assert payload_c2["diffs"] == expected_c2

                # 4. Security validation -> 400
                for bad_q in (
                    urllib.parse.urlencode({"base": base, "head": c1}),
                    urllib.parse.urlencode({"base": base, "head": c2, "files": "nonexistent.py"}),
                    urllib.parse.urlencode({"commit": base}),
                    urllib.parse.urlencode({"commit": c2, "files": "a.py"}),
                    urllib.parse.urlencode({"base": base}),
                    urllib.parse.urlencode({"base": base, "head": c2, "commit": c1}),
                ):
                    try:
                        urllib.request.urlopen(f"{url}/api/diffs?{bad_q}")
                        raise AssertionError(f"expected 400 for {bad_q}")
                    except urllib.error.HTTPError as exc:
                        assert exc.code == 400, (bad_q, exc.code)
                        exc.close()
            finally:
                proc.terminate()
                proc.wait(timeout=6)


def test_hub_http_errors_are_english_only():
    cjk_re = re.compile(r"[\u4e00-\u9fff]")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        repo = root / "alpha"
        repo.mkdir()
        git(repo, "init", "-qb", "main")
        git(repo, "config", "user.name", "Test")
        git(repo, "config", "user.email", "t@example.invalid")
        git(repo, "remote", "add", "origin", "https://github.com/demo/alpha.git")
        git(repo, "commit", "--allow-empty", "-qm", "base")

        # Create conflicting non-PR local reviews for both pr-12 and github-pr-12
        store = repo / ".git/show-me-change"
        store.mkdir(parents=True)
        for slug in ("pr-12", "github-pr-12"):
            c = sqlite3.connect(store / f"{slug}.sqlite3")
            c.execute("CREATE TABLE review (id INTEGER PRIMARY KEY, data TEXT)")
            rec = {
                "source": {"repo": str(repo), "base": "main", "head": "main", "title": slug, "pr": None},
                "items": [],
                "comments": [],
            }
            c.execute("REPLACE INTO review VALUES (1, ?)", (json.dumps(rec),))
            c.commit()
            c.close()

        h = local_hub({"demo/alpha": repo}, root / "cache")
        h.pages["demo/alpha"] = {
            "prs": [{"number": 12, "state": "OPEN", "title": "PR 12"}],
            "updated": 1,
        }

        with hub.ThreadingHTTPServer(("127.0.0.1", 0), hub.Dashboard) as srv:
            srv.hub = h
            srv.refresh = lambda manual=False: None
            t = hub.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            try:
                base_url = f"http://127.0.0.1:{srv.server_port}"
                expected_404 = [
                    ("/r/demo/missing/pr/1/", "Repository not found"),
                    ("/r/demo/missing/pr/1/api/state", "Repository not found"),
                    ("/r/demo/missing/pr/1/api/state?prefetch=1", "Repository not found"),
                    ("/r/demo/alpha/pr/99999/api/state", "Review not found"),
                    ("/r/demo/alpha/pr/abc/", "Review not found"),
                    ("/r/demo/alpha/pr/abc/api/state?prefetch=1", "Review not found"),
                    ("/r/demo/alpha/local/nope/", "Not Found"),
                ]
                for path, expected_msg in expected_404:
                    try:
                        urllib.request.urlopen(base_url + path)
                        raise AssertionError(f"expected 404 for {path}")
                    except urllib.error.HTTPError as exc:
                        assert exc.code == 404, (path, exc.code)
                        body = exc.read().decode("utf-8")
                        exc.close()
                        assert not cjk_re.search(body), (path, body)
                        payload = json.loads(body)
                        assert payload == {"error": expected_msg}, (path, payload)

                # Conflicting local review name -> 400 English error
                try:
                    urllib.request.urlopen(base_url + "/r/demo/alpha/pr/12/api/state")
                    raise AssertionError("expected 400 for conflicting local review")
                except urllib.error.HTTPError as exc:
                    assert exc.code == 400, exc.code
                    body = exc.read().decode("utf-8")
                    exc.close()
                    assert not cjk_re.search(body), body
                    assert json.loads(body) == {"error": "A local review with the same name already exists"}

                # Oversized /api/sync content length -> 400 English error
                conn = http.client.HTTPConnection("127.0.0.1", srv.server_port, timeout=5)
                try:
                    conn.putrequest("POST", "/api/sync")
                    conn.putheader("Content-Type", "application/json")
                    conn.putheader("Sec-Fetch-Site", "same-origin")
                    conn.putheader("Content-Length", "70000")
                    conn.endheaders()
                    resp = conn.getresponse()
                    body = resp.read().decode("utf-8")
                    assert resp.status == 400, (resp.status, body)
                    assert not cjk_re.search(body), body
                    assert json.loads(body) == {"error": "Invalid content length"}
                finally:
                    conn.close()
            finally:
                srv.shutdown()
                t.join(timeout=5)


def test_cli_inbox_filters_closed_merged_archived_and_all_flag():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        repo = root / "alpha"
        repo.mkdir()
        git(repo, "init", "-qb", "main")
        git(repo, "config", "user.name", "Test")
        git(repo, "config", "user.email", "t@example.invalid")
        git(repo, "remote", "add", "origin", "https://github.com/demo/alpha.git")
        git(repo, "commit", "--allow-empty", "-qm", "base")
        base = git(repo, "rev-parse", "HEAD")
        git(repo, "switch", "-qc", "topic")
        (repo / "a.py").write_text("a = 1\n")
        git(repo, "add", ".")
        git(repo, "commit", "-qm", "add a")
        head = git(repo, "rev-parse", "HEAD")

        store = repo / ".git/show-me-change"
        store.mkdir(parents=True)

        def write_pr_db(num, pr_meta=None):
            c = sqlite3.connect(store / f"pr-{num}.sqlite3")
            c.execute("CREATE TABLE review (id INTEGER PRIMARY KEY, data TEXT)")
            rec = {
                "source": {"repo": str(repo), "base": None, "head": None, "title": f"PR {num}", "pr": num},
                "last_pr": [base, head, f"PR {num}"],
                "items": [],
                "comments": [{"id": 1, "resolved": False, "replies": []}],
            }
            if pr_meta is not None:
                rec["pr_meta"] = pr_meta
            c.execute("REPLACE INTO review VALUES (1, ?)", (json.dumps(rec),))
            c.commit()
            c.close()

        write_pr_db(1, {"state": "OPEN", "isArchived": False})
        write_pr_db(2, {"state": "OPEN", "isArchived": False})
        write_pr_db(3, {"state": "CLOSED", "isArchived": False})
        write_pr_db(4, {"state": "OPEN", "isArchived": False})
        write_pr_db(5, {"state": "OPEN", "isArchived": True})
        write_pr_db(6, None)

        write_inventory(root, "demo/alpha")
        gh = root / "gh"
        gh.write_text('#!/bin/sh\ncat "$(dirname "$0")/inventory.json"\n')
        gh.chmod(0o755)
        env = dict(GIT_ENV, PATH=f"{root}:{os.environ['PATH']}")
        cache_dir = root / "cache"
        cache_dir.mkdir(parents=True)
        pages_payload = {
            "prs": [
                {"number": 1, "state": "OPEN", "repoArchived": False, "title": "PR 1", "isBot": False},
                {"number": 2, "state": "MERGED", "repoArchived": False, "title": "PR 2", "isBot": False},
                {"number": 4, "state": "OPEN", "repoArchived": True, "title": "PR 4", "isBot": False},
            ],
            "updated": 1,
        }
        cache_key = hub.storage_key(github_sync.Repository("viewer", "demo/alpha", 3))
        (cache_dir / f"{cache_key}.json").write_text(json.dumps(pages_payload))
        checkout = hub.Checkout.local(cache_key, repo)
        h = hub.Hub({"demo/alpha": checkout}, cache_dir, readonly=True)

        default_items = hub.cli_inbox(h, base_url="http://127.0.0.1:42739")
        by_pr_default = {item["pr"]: (item["state"], item["repoArchived"]) for item in default_items}
        assert by_pr_default == {
            1: ("OPEN", False),
            6: ("UNKNOWN", False),
        }, default_items

        all_items = hub.cli_inbox(h, base_url="http://127.0.0.1:42739", include_all=True)
        by_pr_all = {item["pr"]: (item["state"], item["repoArchived"]) for item in all_items}
        assert by_pr_all == {
            1: ("OPEN", False),
            2: ("MERGED", False),
            3: ("CLOSED", False),
            4: ("OPEN", True),
            5: ("OPEN", True),
            6: ("UNKNOWN", False),
        }, all_items

        cli_default = json.loads(
            sp.check_output(
                [sys.executable, str(SCRIPTS / "hub.py"), "--root", str(root), "--cache", str(cache_dir), "inbox"],
                cwd=root,
                env=env,
                text=True,
            )
        )
        assert {item["pr"]: (item["state"], item["repoArchived"]) for item in cli_default} == by_pr_default

        cli_all = json.loads(
            sp.check_output(
                [
                    sys.executable,
                    str(SCRIPTS / "hub.py"),
                    "--root",
                    str(root),
                    "--cache",
                    str(cache_dir),
                    "inbox",
                    "--all",
                ],
                cwd=root,
                env=env,
                text=True,
            )
        )
        assert {item["pr"]: (item["state"], item["repoArchived"]) for item in cli_all} == by_pr_all


def test_summarize_state_pr_meta_and_batch_conflict_rejection():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        gh = root / "gh"
        gh.write_text(
            """#!/usr/bin/env python3
import json, sys
from pathlib import Path
args = sys.argv[1:]
if args[:2] == ["pr", "view"]:
    print(Path("pr.json").read_text())
elif args[:2] == ["repo", "view"]:
    print(json.dumps({"isArchived": False, "viewerPermission": "ADMIN"}))
else:
    sys.exit(1)
"""
        )
        gh.chmod(0o755)
        old_path = os.environ["PATH"]
        env = dict(GIT_ENV, PATH=f"{root}:{old_path}")
        os.environ["PATH"] = env["PATH"]
        try:
            repo = root / "repo"
            repo.mkdir()
            git(repo, "init", "-qb", "main")
            git(repo, "config", "user.name", "Test")
            git(repo, "config", "user.email", "t@example.invalid")
            git(repo, "commit", "--allow-empty", "-qm", "base")
            base = git(repo, "rev-parse", "HEAD")
            git(repo, "switch", "-qc", "topic")
            (repo / "m.py").write_text("m = 1\n")
            git(repo, "add", ".")
            git(repo, "commit", "-qm", "add m")
            head = git(repo, "rev-parse", "HEAD")

            pr_json = {
                "baseRefOid": base,
                "headRefOid": head,
                "title": "Summary PR",
                "url": "https://github.com/demo/repo/pull/88",
                "body": "desc",
                "state": "OPEN",
                "isDraft": True,
                "author": {"login": "alice"},
                "baseRefName": "main",
                "headRefName": "topic",
                "mergeable": "MERGEABLE",
                "mergeStateStatus": "CLEAN",
                "reviewDecision": "REVIEW_REQUIRED",
            }
            (repo / "pr.json").write_text(json.dumps(pr_json))

            rev_pr = review.Review(str(repo), "pr-88")
            src_pr = {"repo": rev_pr.repo, "base": None, "head": None, "title": None, "pr": 88}
            with rev_pr.state(write=True, source=src_pr, include_stats=True) as st_pr:
                pr_summary = review.summarize_state(st_pr)
            assert pr_summary["pr"] == 88, pr_summary
            assert pr_summary["pr_meta"] == {
                "state": "OPEN",
                "isDraft": True,
                "isArchived": False,
                "mergeable": "MERGEABLE",
                "reviewDecision": "REVIEW_REQUIRED",
            }, pr_summary

            cli_pr_sum = json.loads(
                sp.check_output(
                    [sys.executable, str(SCRIPTS / "review.py"), "--pr", "88", "status", "--summary"],
                    cwd=repo,
                    env=env,
                    text=True,
                )
            )
            assert cli_pr_sum["pr"] == 88
            assert cli_pr_sum["pr_meta"] == pr_summary["pr_meta"]

            rev_loc = review.Review(str(repo), "local-batch")
            src_loc = {"repo": rev_loc.repo, "base": "main", "head": "topic", "title": "Local", "pr": None}
            with rev_loc.state(write=True, source=src_loc, include_stats=True) as st_loc:
                loc_summary = review.summarize_state(st_loc)
                assert "pr" not in loc_summary and "pr_meta" not in loc_summary, loc_summary
                n1 = review.add_comment(rev_loc.repo, st_loc, {"item": "", "commit": head, "body": "note 1"})
                n2 = review.add_comment(rev_loc.repo, st_loc, {"item": "", "commit": head, "body": "note 2"})
                review.edit_comment(st_loc, n2["id"], {"resolved": True}, "agent")
                c1, c2 = n1["id"], n2["id"]

                conflict_payloads = [
                    {"resolve": [c1], "reopen": [c1]},
                    {"replies": [{"id": c1, "body": "should not persist", "resolve": True}], "reopen": [c1]},
                    {"delete": [c2], "resolve": [c2]},
                    {"delete": [c2], "reopen": [c2]},
                    {"replies": [{"id": c2, "body": "should not persist", "resolve": True}], "delete": [c2]},
                ]
                for bad in conflict_payloads:
                    try:
                        review.batch_comments(st_loc, bad, "agent")
                        raise AssertionError(f"expected ValueError for {bad}")
                    except ValueError:
                        pass
                # Ensure zero partial mutations occurred in memory
                by_id = {c["id"]: c for c in st_loc["comments"]}
                assert by_id[c1]["replies"] == [] and by_id[c1]["resolved"] is False
                assert by_id[c2]["replies"] == [] and by_id[c2]["resolved"] is True

            # Verify CLI batch - rejects conflict atomically with non-zero exit
            proc = sp.run(
                [sys.executable, str(SCRIPTS / "review.py"), "--review", "local-batch", "batch", "-"],
                input=json.dumps({"replies": [{"id": c1, "body": "nope", "resolve": True}], "reopen": [c1]}),
                cwd=repo,
                env=env,
                text=True,
                capture_output=True,
                check=False,
            )
            assert proc.returncode != 0, proc
            with rev_loc.state(local=True) as st_after_fail:
                by_id_after = {c["id"]: c for c in st_after_fail["comments"]}
                assert by_id_after[c1]["replies"] == [] and by_id_after[c1]["resolved"] is False

            # Valid batch: reply+resolve on c1 and reopen on c2
            with rev_loc.state(write=True, local=True) as st_ok:
                res = review.batch_comments(
                    st_ok,
                    {"replies": [{"id": c1, "body": "fixed", "resolve": True}], "reopen": [c2]},
                    "agent",
                )
                assert res == {
                    "replied": [c1],
                    "resolved": [c1],
                    "reopened": [c2],
                    "deleted": [],
                    "updated": 2,
                }, res
        finally:
            os.environ["PATH"] = old_path


def test_unified_shell_ssr_counts_nonblocking_and_commit_author_date():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        gh_log = root / "gh.log"
        gh = root / "gh"
        gh.write_text(
            f"""#!/usr/bin/env python3
import sys
from pathlib import Path
with open({str(gh_log)!r}, "a") as f:
    f.write(" ".join(sys.argv[1:]) + "\\n")
if sys.argv[1:3] == ["pr", "view"]:
    print(Path("pr.json").read_text())
else:
    sys.exit(1)
"""
        )
        gh.chmod(0o755)
        old_path = os.environ["PATH"]
        os.environ["PATH"] = f"{root}:{old_path}"
        try:
            repo = root / "alpha"
            repo.mkdir()
            git(repo, "init", "-qb", "main")
            git(repo, "config", "user.name", "Alice Author")
            git(repo, "config", "user.email", "alice@example.invalid")
            git(repo, "remote", "add", "origin", "https://github.com/demo/alpha.git")
            git(repo, "commit", "--allow-empty", "-qm", "base")
            base = git(repo, "rev-parse", "HEAD")

            git(repo, "switch", "-qc", "topic")
            (repo / "a.py").write_text("x = 1\n")
            git(repo, "add", ".")
            git(repo, "commit", "-qm", "commit one")
            c1 = git(repo, "rev-parse", "HEAD")

            git(repo, "config", "user.name", "Bob Reviewer")
            (repo / "b.py").write_text("y = 2\n")
            git(repo, "add", ".")
            git(repo, "commit", "-qm", "commit two")
            head = git(repo, "rev-parse", "HEAD")

            dangerous_title = "Shell <!-- <script>x</script> PR 12"
            pr12 = {
                "number": 12,
                "baseRefOid": base,
                "headRefOid": head,
                "title": dangerous_title,
                "url": "https://github.com/demo/alpha/pull/12",
                "body": "desc",
                "state": "OPEN",
                "isDraft": False,
                "author": {"login": "alice"},
                "updatedAt": "2026-01-01T00:00:00Z",
            }
            (repo / "pr.json").write_text(json.dumps(pr12))

            h = local_hub({"demo/alpha": repo}, root / "cache")
            h.pages["demo/alpha"] = {
                "prs": [
                    {"number": 12, "state": "OPEN", "title": dangerous_title, "isDraft": False},
                    {"number": 11, "state": "MERGED", "title": "Merged 11", "isDraft": False},
                    {"number": 10, "state": "MERGED", "title": "Merged 10", "isDraft": False},
                    {"number": 9, "state": "CLOSED", "title": "Closed 9", "isDraft": False},
                ],
                "updated": 1,
            }
            refresh_calls = []

            snap_open = h.snapshot("open", slim=True)["repositories"][0]
            assert (snap_open["historyCount"], snap_open["mergedCount"], snap_open["closedCount"]) == (3, 2, 1)
            snap_hist = h.snapshot("history", slim=True)["repositories"][0]
            assert (snap_hist["historyCount"], snap_hist["mergedCount"], snap_hist["closedCount"]) == (3, 2, 1)
            assert [p["number"] for p in snap_hist["prs"]] == [11, 10, 9]

            prefix = '<script id="hubBoot" type="application/json">'

            def fetch_boot(port, path):
                with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}") as resp:
                    assert resp.status == 200
                    assert resp.headers.get("Content-Type") == "text/html; charset=utf-8"
                    assert resp.headers.get("Cache-Control") == "no-store"
                    html = resp.read().decode("utf-8")
                start = html.index(prefix) + len(prefix)
                end = html.index("</script>", start)
                raw = html[start:end]
                assert "<" not in raw, raw
                assert r"\u003c!-- \u003cscript>x\u003c/script>" in raw, raw
                return html, json.loads(raw)

            with hub.ThreadingHTTPServer(("127.0.0.1", 0), hub.Dashboard) as srv:
                srv.hub = h
                srv.refresh = lambda manual=False: refresh_calls.append(manual)
                t = hub.Thread(target=srv.serve_forever, daemon=True)
                t.start()
                try:
                    # 1. Default assets/index.html injection (<!--HUB_BOOT-->) on / and /r/demo/alpha/pr/12/
                    html_root, boot_root = fetch_boot(srv.server_port, "/")
                    assert boot_root["hub"] is True and boot_root["active"] is None
                    assert boot_root["open"]["scope"] == "open"
                    assert boot_root["open"]["repositories"][0]["mergedCount"] == 2
                    assert boot_root["open"]["repositories"][0]["closedCount"] == 1
                    assert f"{prefix}" in html_root and "</head>" in html_root

                    html_pr, boot_pr = fetch_boot(srv.server_port, "/r/demo/alpha/pr/12/")
                    assert html_root.split(prefix, 1)[0] == html_pr.split(prefix, 1)[0]
                    assert boot_pr["hub"] is True
                    assert boot_pr["active"] == {"repo": "demo/alpha", "number": 12}
                    assert boot_pr["open"]["repositories"][0]["prs"][0]["title"] == dangerous_title
                    assert len(refresh_calls) == 2 and all(c is False for c in refresh_calls)
                    # Page GET must not invoke gh pr view
                    assert not gh_log.exists() or gh_log.read_text() == ""

                    # 2. /api/state returns commits with non-empty author & valid ISO-8601 date
                    with urllib.request.urlopen(
                        f"http://127.0.0.1:{srv.server_port}/r/demo/alpha/pr/12/api/state"
                    ) as resp:
                        st = json.loads(resp.read())
                    assert [c["sha"] for c in st["commits"]] == [c1, head]
                    assert [c["author"] for c in st["commits"]] == ["Alice Author", "Bob Reviewer"]
                    for c in st["commits"]:
                        assert isinstance(c["author"], str) and c["author"]
                        assert isinstance(c["date"], str) and c["date"]
                        parsed_dt = datetime.fromisoformat(c["date"])
                        assert parsed_dt.tzinfo is not None, c["date"]
                finally:
                    srv.shutdown()
                    t.join(timeout=5)
        finally:
            os.environ["PATH"] = old_path


def test_w9a_pr_review_404_and_range_file_content_boundaries():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        gh = root / "gh"
        gh.write_text(
            """#!/usr/bin/env python3
import sys
from pathlib import Path
if sys.argv[1:3] == ["pr", "view"]:
    print(Path("pr.json").read_text())
else:
    sys.exit(1)
"""
        )
        gh.chmod(0o755)
        old_path = os.environ["PATH"]
        os.environ["PATH"] = f"{root}:{old_path}"
        try:
            repo = root / "alpha"
            repo.mkdir()
            git(repo, "init", "-qb", "main")
            git(repo, "config", "user.name", "Test")
            git(repo, "config", "user.email", "t@example.invalid")
            git(repo, "remote", "add", "origin", "https://github.com/demo/alpha.git")
            (repo / "only_c1.py").write_text("line1\nline2\nline3\n")
            (repo / "deleted_c1.py").write_text("gone soon\n")
            (repo / "untouched.py").write_text("secret untouched\n")
            git(repo, "add", ".")
            git(repo, "commit", "-qm", "base")
            base = git(repo, "rev-parse", "HEAD")

            git(repo, "switch", "-qc", "outside", base)
            (repo / "only_c1.py").write_text("outside branch\n")
            git(repo, "add", ".")
            git(repo, "commit", "-qm", "outside commit")
            outside_sha = git(repo, "rev-parse", "HEAD")

            git(repo, "switch", "-qc", "topic", base)
            (repo / "only_c1.py").write_text("line1\nline2 changed in c1\nline3\n")
            (repo / "added_c1.py").write_text("brand new in c1\n")
            (repo / "deleted_c1.py").unlink()
            git(repo, "add", "-A")
            git(repo, "commit", "-qm", "c1")
            c1 = git(repo, "rev-parse", "HEAD")

            (repo / "only_c2.py").write_text("c2 only\n")
            git(repo, "add", ".")
            git(repo, "commit", "-qm", "c2")
            head = git(repo, "rev-parse", "HEAD")

            pr_data = {
                "number": 91,
                "baseRefOid": base,
                "headRefOid": head,
                "title": "Multi-commit range context PR",
                "url": "https://github.com/demo/alpha/pull/91",
                "body": "",
                "state": "OPEN",
                "isDraft": False,
                "author": {"login": "alice"},
                "updatedAt": "2026-01-01T00:00:00Z",
                "additions": 147,
                "deletions": 124,
                "changedFiles": 29,
            }
            (repo / "pr.json").write_text(json.dumps(pr_data))

            h = local_hub({"demo/alpha": repo}, root / "cache")
            h.pages["demo/alpha"] = {"prs": [dict(pr_data)], "updated": 1}

            with hub.ThreadingHTTPServer(("127.0.0.1", 0), hub.Dashboard) as srv:
                srv.hub = h
                srv.refresh = lambda manual=False: None
                t = hub.Thread(target=srv.serve_forever, daemon=True)
                t.start()
                try:
                    prefix = f"http://127.0.0.1:{srv.server_port}/r/demo/alpha/pr/91"

                    # 1. /api/pr/review is completely removed -> HTTP 404
                    req = urllib.request.Request(
                        f"{prefix}/api/pr/review",
                        data=json.dumps({"action": "approve", "body": ""}).encode(),
                        headers={"Content-Type": "application/json", "Sec-Fetch-Site": "same-origin"},
                        method="POST",
                    )
                    try:
                        urllib.request.urlopen(req)
                        raise AssertionError("expected 404 for /api/pr/review")
                    except urllib.error.HTTPError as exc:
                        assert exc.code == 404, exc.code
                        exc.close()

                    # 2. Range diff context expansion: file changed only in C1 can be fetched at head & base via file=
                    q_head = urllib.parse.urlencode({"commit": head, "file": "only_c1.py"})
                    with urllib.request.urlopen(f"{prefix}/api/file?{q_head}") as resp:
                        assert resp.status == 200
                        assert json.loads(resp.read()) == {
                            "content": "line1\nline2 changed in c1\nline3\n",
                            "binary": False,
                            "deleted": False,
                        }

                    q_base = urllib.parse.urlencode({"commit": base, "file": "only_c1.py"})
                    with urllib.request.urlopen(f"{prefix}/api/file?{q_base}") as resp:
                        assert resp.status == 200
                        assert json.loads(resp.read()) == {
                            "content": "line1\nline2\nline3\n",
                            "binary": False,
                            "deleted": False,
                        }

                    q_add_base = urllib.parse.urlencode({"commit": base, "file": "added_c1.py"})
                    with urllib.request.urlopen(f"{prefix}/api/file?{q_add_base}") as resp:
                        assert json.loads(resp.read()) == {"content": None, "binary": False, "deleted": True}

                    q_add_head = urllib.parse.urlencode({"commit": head, "file": "added_c1.py"})
                    with urllib.request.urlopen(f"{prefix}/api/file?{q_add_head}") as resp:
                        assert json.loads(resp.read()) == {
                            "content": "brand new in c1\n",
                            "binary": False,
                            "deleted": False,
                        }

                    q_del_base = urllib.parse.urlencode({"commit": base, "file": "deleted_c1.py"})
                    with urllib.request.urlopen(f"{prefix}/api/file?{q_del_base}") as resp:
                        assert json.loads(resp.read()) == {
                            "content": "gone soon\n",
                            "binary": False,
                            "deleted": False,
                        }

                    q_del_head = urllib.parse.urlencode({"commit": head, "file": "deleted_c1.py"})
                    with urllib.request.urlopen(f"{prefix}/api/file?{q_del_head}") as resp:
                        assert json.loads(resp.read()) == {"content": None, "binary": False, "deleted": True}

                    q_c1 = urllib.parse.urlencode({"commit": c1, "file": "only_c1.py"})
                    with urllib.request.urlopen(f"{prefix}/api/file?{q_c1}") as resp:
                        assert json.loads(resp.read())["content"] == "line1\nline2 changed in c1\nline3\n"

                    # 3. Security boundary: untouched file, traversal path, outside commit, and duplicate params -> 400
                    for bad_url in (
                        f"{prefix}/api/file?" + urllib.parse.urlencode({"commit": head, "file": "untouched.py"}),
                        f"{prefix}/api/file?" + urllib.parse.urlencode({"commit": head, "path": "untouched.py"}),
                        f"{prefix}/api/file?" + urllib.parse.urlencode({"commit": base, "file": "untouched.py"}),
                        f"{prefix}/api/file?" + urllib.parse.urlencode({"commit": head, "path": "../pr.json"}),
                        f"{prefix}/api/file?" + urllib.parse.urlencode({"commit": outside_sha, "path": "only_c1.py"}),
                        f"{prefix}/api/file?"
                        + urllib.parse.urlencode({"commit": head, "file": "only_c1.py", "path": "only_c1.py"}),
                        f"{prefix}/api/diff?" + urllib.parse.urlencode({"commit": head, "file": "only_c1.py"}),
                    ):
                        try:
                            urllib.request.urlopen(bad_url)
                            raise AssertionError(f"expected 400 for {bad_url}")
                        except urllib.error.HTTPError as exc:
                            assert exc.code == 400, (bad_url, exc.code)
                            exc.close()

                    # 4. Hub /api/pulls?scope=open&slim=1 exposes changedFiles
                    with urllib.request.urlopen(
                        f"http://127.0.0.1:{srv.server_port}/api/pulls?scope=open&slim=1"
                    ) as resp:
                        pulls_data = json.loads(resp.read())
                    pr_row = pulls_data["repositories"][0]["prs"][0]
                    assert pr_row["changedFiles"] == 29, pr_row
                    assert pr_row["additions"] == 147 and pr_row["deletions"] == 124
                finally:
                    srv.shutdown()
                    t.join(timeout=5)
        finally:
            os.environ["PATH"] = old_path



def test_w9d_serve_shell_rfc1952_gzip_and_static_level6():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        repo = root / "alpha"
        repo.mkdir()
        git(repo, "init", "-qb", "main")
        git(repo, "config", "user.name", "Test")
        git(repo, "config", "user.email", "t@example.invalid")
        git(repo, "remote", "add", "origin", "https://github.com/demo/alpha.git")
        git(repo, "commit", "--allow-empty", "-qm", "base")

        dangerous_title = "Gzip <!-- <script>x</script> PR 12"
        h = local_hub({"demo/alpha": repo}, root / "cache")
        h.pages["demo/alpha"] = {
            "prs": [
                {"number": 12, "state": "OPEN", "title": dangerous_title, "isDraft": False},
                {"number": 11, "state": "MERGED", "title": "Merged 11", "isDraft": False},
            ],
            "updated": 1,
        }

        with hub.ThreadingHTTPServer(("127.0.0.1", 0), hub.Dashboard) as srv:
            srv.hub = h
            srv.refresh = lambda manual=False: None
            t = hub.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            try:
                prefix = '<script id="hubBoot" type="application/json">'
                for req_path, expected_active in (
                    ("/", None),
                    ("/r/demo/alpha/pr/12/", {"repo": "demo/alpha", "number": 12}),
                ):
                    with urllib.request.urlopen(f"http://127.0.0.1:{srv.server_port}{req_path}") as r_plain:
                        assert r_plain.headers.get("Content-Encoding") is None
                        plain_bytes = r_plain.read()

                    req = urllib.request.Request(
                        f"http://127.0.0.1:{srv.server_port}{req_path}",
                        headers={"Accept-Encoding": "gzip"},
                    )
                    with urllib.request.urlopen(req) as r_gz:
                        assert r_gz.status == 200
                        assert r_gz.headers.get("Content-Encoding") == "gzip"
                        assert r_gz.headers.get("Cache-Control") == "no-store"
                        gz_bytes = r_gz.read()

                    # Single-member RFC 1952 gzip stream (pre_def + boot_def + suf_def) smaller than level-1 full gzip
                    assert gz_bytes.startswith(b"\x1f\x8b\x08")
                    assert len(gz_bytes) < len(gzip.compress(plain_bytes, compresslevel=1, mtime=0))
                    decompressed = gzip.decompress(gz_bytes)
                    assert decompressed == plain_bytes
                    html = decompressed.decode("utf-8")
                    assert "<!--HUB_BOOT-->" not in html
                    start = html.index(prefix) + len(prefix)
                    end = html.index("</script>", start)
                    boot_raw = html[start:end]
                    assert "<" not in boot_raw
                    boot = json.loads(boot_raw)
                    assert boot["hub"] is True
                    assert boot["active"] == expected_active
                    assert boot["open"]["repositories"][0]["prs"][0]["title"] == dangerous_title
                    assert boot["open"]["repositories"][0]["mergedCount"] == 1
            finally:
                srv.shutdown()
                t.join(timeout=5)

        # static_asset pre-compression uses compresslevel=6
        review.static_asset.cache_clear()
        raw_js, _ = review.static_asset("review-tools.js", False)
        gz_js, _ = review.static_asset("review-tools.js", True)
        assert gzip.decompress(gz_js) == raw_js
        assert gz_js == gzip.compress(raw_js, compresslevel=6, mtime=0)


def test_w9d_open_snapshot_skips_non_open_repos_and_empty_reviewed_skips_git_diff():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)

        def make_repo(name):
            repo = root / name
            repo.mkdir()
            git(repo, "init", "-qb", "main")
            git(repo, "config", "user.name", "Test")
            git(repo, "config", "user.email", "t@example.invalid")
            git(repo, "remote", "add", "origin", f"https://github.com/demo/{name}.git")
            git(repo, "commit", "--allow-empty", "-qm", "base")
            base = git(repo, "rev-parse", "HEAD")
            git(repo, "switch", "-qc", "topic")
            (repo / "a.py").write_text("x = 1\n")
            git(repo, "add", ".")
            git(repo, "commit", "-qm", "add a")
            head = git(repo, "rev-parse", "HEAD")
            return repo, base, head

        r_open, b_open, h_open = make_repo("open-repo")
        r_merged, b_merged, h_merged = make_repo("merged-only")
        r_arch, b_arch, h_arch = make_repo("archived-repo")

        def write_db(repo, slug, pr_num, base, head, reviewed_files):
            store = repo / ".git/show-me-change"
            store.mkdir(parents=True, exist_ok=True)
            c = sqlite3.connect(store / f"{slug}.sqlite3")
            c.execute("CREATE TABLE review (id INTEGER PRIMARY KEY, data TEXT)")
            rec = {
                "source": {"repo": str(repo), "base": None, "head": None, "title": f"PR {pr_num}", "pr": pr_num},
                "last_pr": [base, head, f"PR {pr_num}"],
                "items": [],
                "comments": [],
                "reviewed": {"files": reviewed_files},
            }
            c.execute("REPLACE INTO review VALUES (1, ?)", (json.dumps(rec),))
            c.commit()
            c.close()

        # open-repo: PR 42 has reviewed file, PR 43 has empty reviewed files, PR 100..114 are historical
        write_db(r_open, "pr-42", 42, b_open, h_open, {"a.py": h_open})
        write_db(r_open, "pr-43", 43, b_open, h_open, {})
        for n in range(100, 115):
            write_db(r_open, f"pr-{n}", n, b_open, h_open, {})
        # merged-only & archived-repo have DBs on disk that must NEVER be touched in scope=="open"
        write_db(r_merged, "pr-1", 1, b_merged, h_merged, {"a.py": h_merged})
        write_db(r_arch, "pr-2", 2, b_arch, h_arch, {"a.py": h_arch})

        repos = {
            "demo/open-repo": r_open,
            "demo/merged-only": r_merged,
            "demo/archived-repo": r_arch,
        }
        h = local_hub(repos, root / "cache")
        h.pages["demo/open-repo"] = {
            "prs": [
                {"number": 42, "state": "OPEN", "title": "PR 42", "repoArchived": False},
                {"number": 43, "state": "OPEN", "title": "PR 43", "repoArchived": False},
                {"number": 100, "state": "MERGED", "title": "PR 100", "repoArchived": False},
                {"number": 101, "state": "CLOSED", "title": "PR 101", "repoArchived": False},
            ],
            "updated": 1,
        }
        h.pages["demo/merged-only"] = {
            "prs": [{"number": 1, "state": "MERGED", "title": "Merged 1", "repoArchived": False}],
            "updated": 1,
        }
        h.pages["demo/archived-repo"] = {
            "prs": [{"number": 2, "state": "OPEN", "title": "Arch 2", "repoArchived": True}],
            "updated": 1,
        }

        read_files = []
        diff_calls = []
        orig_read = hub.read_review_summary
        orig_diff_stats = review.diff_stats

        def spy_read(file, *, fallback_repo=None):
            read_files.append((file.parent.parent.parent.name, file.name))
            return orig_read(file, fallback_repo=fallback_repo)

        def spy_diff_stats(repo, base, head):
            diff_calls.append(Path(repo).name)
            return orig_diff_stats(repo, base, head)

        hub.read_review_summary = spy_read
        review.diff_stats = spy_diff_stats
        try:
            snap = h.snapshot("open", slim=True)
            by_name = {r["name"]: r for r in snap["repositories"]}

            # Only open-repo's open PR DBs (pr-42, pr-43) were read; 0 reads for merged-only, archived-repo, or pr-100..114
            assert sorted(read_files) == [("open-repo", "pr-42.sqlite3"), ("open-repo", "pr-43.sqlite3")], read_files
            # Only pr-42 (with reviewed files) invoked git diff --numstat; pr-43 (empty stored_files) invoked 0 git diffs
            assert diff_calls == ["open-repo"], diff_calls

            open_entry = by_name["demo/open-repo"]
            assert (open_entry["historyCount"], open_entry["mergedCount"], open_entry["closedCount"]) == (2, 1, 1)
            assert set(open_entry["local"]) == {"pr-42", "pr-43"}
            assert (open_entry["local"]["pr-42"]["reviewed_files"], open_entry["local"]["pr-42"]["total_files"]) == (1, 1)
            assert (open_entry["local"]["pr-43"]["reviewed_files"], open_entry["local"]["pr-43"]["total_files"]) == (0, 0)
            assert by_name["demo/merged-only"]["local"] == {}
            assert by_name["demo/merged-only"]["mergedCount"] == 1
            assert by_name["demo/archived-repo"]["local"] == {}
            assert by_name["demo/archived-repo"]["historyCount"] == 1
        finally:
            hub.read_review_summary = orig_read
            review.diff_stats = orig_diff_stats


def test_w9d_add_comment_reuses_diff_cache():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        repo = root / "repo"
        repo.mkdir()
        git(repo, "init", "-qb", "main")
        git(repo, "config", "user.name", "Test")
        git(repo, "config", "user.email", "t@example.invalid")
        git(repo, "commit", "--allow-empty", "-qm", "base")
        base = git(repo, "rev-parse", "HEAD")
        git(repo, "switch", "-qc", "topic")
        (repo / "a.py").write_text("x = 1\ny = 2\n")
        git(repo, "add", ".")
        git(repo, "commit", "-qm", "add a")
        head = git(repo, "rev-parse", "HEAD")

        rev = review.Review(str(repo), "cache-note")
        src = {"repo": rev.repo, "base": "main", "head": "topic", "title": "Cache Note", "pr": None}
        with rev.state(write=True, source=src, include_stats=True):
            pass

        patch = rev.cached_range_diff(base, head, "a.py")
        line = patch.split("\n").index("+x = 1") + 1

        orig_raw_range = review._raw_range_diff
        raw_calls = []

        def spy_raw_range(*args):
            raw_calls.append(args)
            return orig_raw_range(*args)

        review._raw_range_diff = spy_raw_range
        try:
            with rev.state(write=True, include_stats=True) as st:
                note = review.add_comment(
                    rev.repo,
                    st,
                    {
                        "item": "",
                        "commit": head,
                        "file": "a.py",
                        "line": line,
                        "quote": "+x = 1",
                        "base": base,
                        "head": head,
                        "body": "cached range note",
                    },
                    review=rev,
                )
            assert note["source_line"] == 1 and note["side"] == "new"
            assert raw_calls == [], raw_calls
        finally:
            review._raw_range_diff = orig_raw_range



def test_pwa_manifest_public_assets_and_localhost_loopback():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        repo = root / "repo"
        repo.mkdir()
        git(repo, "init", "-qb", "main")
        git(repo, "config", "user.name", "Test")
        git(repo, "config", "user.email", "t@example.invalid")
        git(repo, "remote", "add", "origin", "https://github.com/demo/alpha.git")
        git(repo, "commit", "--allow-empty", "-qm", "base")
        git(repo, "switch", "-qc", "topic")
        (repo / "a.txt").write_text("hi\n")
        git(repo, "add", ".")
        git(repo, "commit", "-qm", "change")

        rev = review.Review(str(repo), "pwa")
        src = {"repo": rev.repo, "base": "main", "head": "topic", "title": "PWA", "pr": None}
        with rev.state(write=True, source=src, include_stats=True):
            pass

        with review.ThreadingHTTPServer(("127.0.0.1", 0), review.Handler) as srv:
            srv.review = rev
            t = Thread(target=srv.serve_forever, daemon=True)
            t.start()
            try:
                for host_hdr in (f"127.0.0.1:{srv.server_port}", f"localhost:{srv.server_port}"):
                    conn = http.client.HTTPConnection("127.0.0.1", srv.server_port, timeout=5)
                    try:
                        conn.request("GET", "/manifest.webmanifest", headers={"Host": host_hdr})
                        resp = conn.getresponse()
                        body = resp.read()
                        assert resp.status == 200, (host_hdr, resp.status, body)
                        assert resp.getheader("Content-Type") == "application/manifest+json"
                        etag = resp.getheader("ETag")
                        assert etag
                        manifest = json.loads(body)
                        assert manifest["id"] == "/"
                        assert manifest["start_url"] == "/"
                        assert manifest["scope"] == "/"
                        assert manifest["display"] == "standalone"
                        assert "standalone" in manifest["display_override"]
                        assert "focus-existing" in manifest["launch_handler"]["client_mode"]
                        sizes = {icon["sizes"] for icon in manifest["icons"]}
                        assert {"192x192", "512x512"}.issubset(sizes)

                        conn.request(
                            "GET",
                            "/manifest.webmanifest",
                            headers={"Host": host_hdr, "If-None-Match": etag},
                        )
                        r304 = conn.getresponse()
                        r304.read()
                        assert r304.status == 304
                    finally:
                        conn.close()
            finally:
                srv.shutdown()
                t.join(timeout=5)

        h = local_hub({"demo/alpha": repo}, root / "cache")
        h.pages["demo/alpha"] = {"prs": [], "updated": 1}
        with hub.ThreadingHTTPServer(("127.0.0.1", 0), hub.Dashboard) as srv:
            srv.hub = h
            srv.refresh = lambda manual=False: None
            t = Thread(target=srv.serve_forever, daemon=True)
            t.start()
            try:
                conn = http.client.HTTPConnection("127.0.0.1", srv.server_port, timeout=5)
                try:
                    conn.request("GET", "/", headers={"Host": f"localhost:{srv.server_port}"})
                    r_home = conn.getresponse()
                    r_home.read()
                    assert r_home.status == 200
                    conn.request("GET", "/manifest.webmanifest", headers={"Host": f"localhost:{srv.server_port}"})
                    r_man = conn.getresponse()
                    r_man.read()
                    assert r_man.status == 200
                    assert r_man.getheader("Content-Type") == "application/manifest+json"
                finally:
                    conn.close()
            finally:
                srv.shutdown()
                t.join(timeout=5)

    class _FakeConn:
        def __init__(self, local_ip):
            self._local_ip = local_ip

        def getsockname(self):
            return (self._local_ip, 42739)

    class _FakeServer:
        def __init__(self, bind_ip, port=42739):
            self.server_address = (bind_ip, port)
            self.server_port = port

    def check_host(bind_ip, local_ip, peer_ip, host):
        dummy = object.__new__(review.Handler)
        dummy.server = _FakeServer(bind_ip)
        dummy.connection = _FakeConn(local_ip)
        dummy.client_address = (peer_ip, 54321)
        return dummy.allowed_host(host)

    assert check_host("127.0.0.1", "127.0.0.1", "127.0.0.1", "localhost:42739")
    assert check_host("0.0.0.0", "127.0.0.1", "127.0.0.1", "localhost:42739")
    assert not check_host("0.0.0.0", "100.64.0.2", "100.64.0.9", "localhost:42739")
    assert not check_host("127.0.0.1", "127.0.0.1", "127.0.0.1", "example.org:42739")


def test_loopback_tailscale_serve_https_proxy_origin_and_forged_headers():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        repo = root / "repo"
        repo.mkdir()
        git(repo, "init", "-qb", "main")
        git(repo, "config", "user.name", "Test")
        git(repo, "config", "user.email", "t@example.invalid")
        git(repo, "remote", "add", "origin", "https://github.com/demo/alpha.git")
        git(repo, "commit", "--allow-empty", "-qm", "base")
        git(repo, "switch", "-qc", "topic")
        (repo / "a.txt").write_text("hi\n")
        git(repo, "add", ".")
        git(repo, "commit", "-qm", "change")

        h = local_hub({"demo/alpha": repo}, root / "cache")
        h.pages["demo/alpha"] = {"prs": [], "updated": 1}
        with hub.ThreadingHTTPServer(("127.0.0.1", 0), hub.Dashboard) as srv:
            srv.hub = h
            srv.refresh = lambda manual=False: None
            t = Thread(target=srv.serve_forever, daemon=True)
            t.start()
            try:
                def send(method, path, headers, body=b""):
                    conn = http.client.HTTPConnection("127.0.0.1", srv.server_port, timeout=5)
                    try:
                        conn.request(method, path, body=body, headers=headers)
                        resp = conn.getresponse()
                        data = resp.read()
                        return resp.status, data
                    finally:
                        conn.close()

                ts_host = "show-me-change.tail1234.ts.net"
                ts_origin = f"https://{ts_host}"
                upstream = f"127.0.0.1:{srv.server_port}"

                # 1. tailscale serve default proxy (Host rewritten to 127.0.0.1:<port>)
                st, _ = send(
                    "GET",
                    "/manifest.webmanifest",
                    {"Host": upstream, "X-Forwarded-Proto": "https", "X-Forwarded-Host": ts_host},
                )
                assert st == 200, st
                st, _ = send(
                    "POST",
                    "/api/sync",
                    {
                        "Host": upstream,
                        "Origin": ts_origin,
                        "Sec-Fetch-Site": "same-origin",
                        "Content-Type": "application/json",
                        "X-Forwarded-Proto": "https",
                        "X-Forwarded-Host": ts_host,
                    },
                    b"{}",
                )
                assert st == 200, st

                # 2. Preserved Host + :443 normalization + custom HTTPS port
                st, _ = send(
                    "GET",
                    "/",
                    {"Host": ts_host, "X-Forwarded-Proto": "https", "X-Forwarded-Host": f"{ts_host}:443"},
                )
                assert st == 200, st
                st, _ = send(
                    "POST",
                    "/api/sync",
                    {
                        "Host": upstream,
                        "Origin": f"{ts_origin}:8443",
                        "Sec-Fetch-Site": "same-origin",
                        "Content-Type": "application/json",
                        "X-Forwarded-Proto": "https",
                        "X-Forwarded-Host": f"{ts_host}:8443",
                    },
                    b"{}",
                )
                assert st == 200, st

                # 3. Reject mismatched Origin, non-ts.net X-Forwarded-Host, HTTP proto, invalid port, cross-site
                for bad_headers in (
                    {
                        "Host": upstream,
                        "Origin": "https://evil.example",
                        "Sec-Fetch-Site": "same-origin",
                        "Content-Type": "application/json",
                        "X-Forwarded-Proto": "https",
                        "X-Forwarded-Host": ts_host,
                    },
                    {
                        "Host": upstream,
                        "Origin": f"http://{upstream}",
                        "Sec-Fetch-Site": "same-origin",
                        "Content-Type": "application/json",
                        "X-Forwarded-Proto": "https",
                        "X-Forwarded-Host": ts_host,
                    },
                    {
                        "Host": upstream,
                        "Origin": "https://evil.ts.net.attacker.com",
                        "Sec-Fetch-Site": "same-origin",
                        "Content-Type": "application/json",
                        "X-Forwarded-Proto": "https",
                        "X-Forwarded-Host": "evil.ts.net.attacker.com",
                    },
                    {
                        "Host": upstream,
                        "Origin": ts_origin,
                        "Sec-Fetch-Site": "same-origin",
                        "Content-Type": "application/json",
                        "X-Forwarded-Proto": "http",
                        "X-Forwarded-Host": ts_host,
                    },
                    {
                        "Host": upstream,
                        "Origin": f"{ts_origin}:70000",
                        "Sec-Fetch-Site": "same-origin",
                        "Content-Type": "application/json",
                        "X-Forwarded-Proto": "https",
                        "X-Forwarded-Host": f"{ts_host}:70000",
                    },
                    {
                        "Host": upstream,
                        "Origin": ts_origin,
                        "Sec-Fetch-Site": "cross-site",
                        "Content-Type": "application/json",
                        "X-Forwarded-Proto": "https",
                        "X-Forwarded-Host": ts_host,
                    },
                ):
                    st, _ = send("POST", "/api/sync", bad_headers, b"{}")
                    assert st == 403, (bad_headers, st)
            finally:
                srv.shutdown()
                t.join(timeout=5)

    # 4. Non-loopback peer cannot spoof X-Forwarded-Proto / X-Forwarded-Host
    from email.message import Message

    def check_forwarded(peer_ip, proto, fhost):
        dummy = object.__new__(review.Handler)
        dummy.connection = object()
        dummy.client_address = (peer_ip, 54321)
        msg = Message()
        if proto is not None:
            for v in (proto if isinstance(proto, list) else [proto]):
                msg["X-Forwarded-Proto"] = v
        if fhost is not None:
            for v in (fhost if isinstance(fhost, list) else [fhost]):
                msg["X-Forwarded-Host"] = v
        dummy.headers = msg
        return dummy.forwarded_ts_origin()

    assert check_forwarded("127.0.0.1", "https", "show-me-change.tail1234.ts.net") == "https://show-me-change.tail1234.ts.net"
    assert check_forwarded("127.0.0.1", "https", "show-me-change.tail1234.ts.net:443") == "https://show-me-change.tail1234.ts.net"
    assert check_forwarded("100.64.0.9", "https", "show-me-change.tail1234.ts.net") is None
    assert check_forwarded("127.0.0.1", ["https", "https"], "show-me-change.tail1234.ts.net") is None
    assert check_forwarded("127.0.0.1", "https", ["a.ts.net", "b.ts.net"]) is None
    assert check_forwarded("127.0.0.1", "https", "a.ts.net:0443") is None

def load_tests(loader, tests, pattern):
    return unittest.TestSuite(
        unittest.FunctionTestCase(test) for name, test in globals().items() if name.startswith("test_")
    )


if __name__ == "__main__":
    unittest.main()
