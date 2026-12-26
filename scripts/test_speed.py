import gzip
import json
import os
import shutil
import sqlite3
import subprocess as sp
import sys
import tempfile
import unittest
import urllib.parse
import urllib.request
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))

import hub
import review

GIT_ENV = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")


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

            h = hub.Hub({"demo/alpha": repo}, root / "cache", 180)
            h.pages["demo/alpha"] = {"prs": [pr_meta], "updated": 1}

            orig_read = hub.read_local_review
            read_calls = []

            def counted_read(file):
                read_calls.append(file.name)
                return orig_read(file)

            hub.read_local_review = counted_read
            try:
                snap1 = h.snapshot()
                assert len(snap1["repositories"][0]["local"]) == 30
                assert len(read_calls) == 30

                read_calls.clear()
                snap2 = h.snapshot()
                assert len(snap2["repositories"][0]["local"]) == 30
                assert len(read_calls) == 0, read_calls

                read_calls.clear()
                rev = h.open_review("demo/alpha", "pr", "12")
                with rev.state(include_stats=True) as st:
                    assert st["head"] == head
                gh_calls = gh_log.read_text().splitlines()
                assert len(gh_calls) == 1, f"expected 1 gh call on cold PR open, got {gh_calls}"
                assert read_calls == ["pr-12.sqlite3"], read_calls

                read_calls.clear()
                for _ in range(10):
                    assert h.open_review("demo/alpha", "pr", "12") is rev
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
                rev2 = h.open_review("demo/alpha", "pr", "12")
                assert rev2.slug == "github-pr-12", rev2.slug
            finally:
                hub.read_local_review = orig_read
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
                    "baseRefName": "main",
                    "headRefName": "topic",
                    "mergeable": "MERGEABLE",
                    "mergeStateStatus": "CLEAN",
                    "reviewDecision": "REVIEW_REQUIRED",
                }
            assert len(gh_log.read_text().splitlines()) == 1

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


def test_hub_local_branch_cache_invalidates_on_commit_and_amend():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        repo = root / "alpha"
        repo.mkdir()
        git(repo, "init", "-qb", "main")
        git(repo, "config", "user.name", "Test")
        git(repo, "config", "user.email", "t@example.invalid")
        git(repo, "remote", "add", "origin", "https://github.com/demo/alpha.git")
        git(repo, "commit", "--allow-empty", "-qm", "base")
        git(repo, "switch", "-qc", "topic")
        (repo / "a.py").write_text("a = 1\n")
        git(repo, "add", ".")
        git(repo, "commit", "-qm", "add a")
        c1 = git(repo, "rev-parse", "HEAD")

        rev = review.Review(str(repo), "local-topic")
        source = {"repo": rev.repo, "base": "main", "head": "topic", "title": "Local Topic", "pr": None}
        with rev.state(write=True, source=source, include_stats=True) as st:
            review.mark_reviewed(st, {"files": {"a.py": c1}})

        h = hub.Hub({"demo/alpha": repo}, root / "cache", 180)
        orig_read = hub.read_local_review
        read_calls = []

        def counted_read(file):
            read_calls.append(file.name)
            return orig_read(file)

        hub.read_local_review = counted_read
        try:
            s1 = h.snapshot()["repositories"][0]["local"]["local-topic"]
            assert (s1["reviewed_files"], s1["total_files"]) == (1, 1), s1
            assert read_calls == ["local-topic.sqlite3"]

            read_calls.clear()
            s2 = h.snapshot()["repositories"][0]["local"]["local-topic"]
            assert (s2["reviewed_files"], s2["total_files"]) == (1, 1), s2
            assert read_calls == [], read_calls

            (repo / "a.py").write_text("a = 2\n")
            (repo / "b.py").write_text("b = 1\n")
            git(repo, "add", ".")
            git(repo, "commit", "-qm", "touch a and add b")

            s3 = h.snapshot()["repositories"][0]["local"]["local-topic"]
            assert (s3["reviewed_files"], s3["total_files"]) == (0, 2), s3
            assert read_calls == ["local-topic.sqlite3"], read_calls

            read_calls.clear()
            s4 = h.snapshot()["repositories"][0]["local"]["local-topic"]
            assert (s4["reviewed_files"], s4["total_files"]) == (0, 2), s4
            assert read_calls == [], read_calls

            (repo / "b.py").unlink()
            git(repo, "add", "-A")
            git(repo, "commit", "--amend", "-qm", "amend remove b")

            s5 = h.snapshot()["repositories"][0]["local"]["local-topic"]
            assert (s5["reviewed_files"], s5["total_files"]) == (0, 1), s5
            assert read_calls == ["local-topic.sqlite3"], read_calls
        finally:
            hub.read_local_review = orig_read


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

            # 1. Shared truth across summarize_state / list_reviews / hub.read_local_review
            with rev42.state(local=True, include_stats=True) as st42:
                summary = review.summarize_state(st42)
            assert summary["files"] == {"total": 1, "read": ["real.py"], "unread": [], "stale": []}, summary
            assert summary["ready"] is True, summary

            listed_cli = {r["review"]: r for r in review.list_reviews(str(repo))}
            assert listed_cli["pr-42"]["reviewed_files"] == 1
            assert listed_cli["pr-42"]["total_files"] == 1
            assert listed_cli["pr-42"]["title"] == dangerous_title

            hub_info = hub.read_local_review(rev42.path)
            assert hub_info["title"] == dangerous_title
            assert (hub_info["reviewed_files"], hub_info["total_files"]) == (1, 1)

            # 2. Unified PR slug tie-breaking (review.py vs hub.py both prefer pr-42 over a-custom)
            resolved_cli = review.resolve_review_by_pr(str(repo), 42)
            assert resolved_cli.slug == "pr-42"

            h = hub.Hub({"demo/alpha": repo}, root / "cache", 180)
            h.pages["demo/alpha"] = {
                "prs": [
                    {"number": 42, "state": "OPEN", "title": dangerous_title, "isDraft": False},
                    {"number": 10, "state": "MERGED", "title": "Merged PR 10", "isDraft": False},
                ],
                "updated": 1,
            }
            opened_hub = h.open_review("demo/alpha", "pr", "42")
            assert opened_hub.slug == "pr-42"

            # 3. cli_list excludes MERGED (#10 in pages) & CLOSED (#11 only in sqlite pr_meta), keeps OPEN #42
            hub_list = hub.cli_list(h, base_url="http://127.0.0.1:42739")
            prs = hub_list[0]["prs"]
            assert [p["number"] for p in prs] == [42], prs
            assert prs[0]["state"] == "OPEN"
            assert prs[0]["slug"] == "pr-42"
            assert (prs[0]["reviewed_files"], prs[0]["total_files"]) == (1, 1)

            # 4. SSR <!--BOOT--> escapes '<' to '\u003c' so neither '</script>' nor '<!-- <script>' appears raw
            with hub.ThreadingHTTPServer(("127.0.0.1", 0), hub.Dashboard) as srv:
                srv.hub = h
                srv.next_sync = 9999999999
                h.next_sync = 9999999999
                t = hub.Thread(target=srv.serve_forever, daemon=True)
                t.start()
                try:
                    with urllib.request.urlopen(f"http://127.0.0.1:{srv.server_port}/") as resp:
                        html = resp.read().decode("utf-8")
                    prefix = '<script id="boot" type="application/json">'
                    start = html.index(prefix) + len(prefix)
                    end = html.index("</script>", start)
                    boot_raw = html[start:end]
                    assert "<" not in boot_raw, boot_raw
                    assert r"\u003c!-- \u003cscript>alert(1)\u003c/script>" in boot_raw, boot_raw
                    boot_data = json.loads(boot_raw)
                    assert boot_data["repositories"][0]["prs"][0]["title"] == dangerous_title
                    assert "repo" not in boot_data["repositories"][0]["local"]["pr-42"]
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
elif args[:2] == ["pr", "review"]:
    if (Path.cwd() / "fail_gh").exists():
        sys.stderr.write("GraphQL: review forbidden\\n")
        sys.exit(1)
    if "--approve" in args:
        pr["reviewDecision"] = "APPROVED"
    elif "--request-changes" in args:
        pr["reviewDecision"] = "CHANGES_REQUESTED"
    pr_file.write_text(json.dumps(pr))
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

            st = review.pr_action(rev, "review", {"action": "approve", "body": ""})
            assert st["pr_meta"]["reviewDecision"] == "APPROVED"
            calls = [json.loads(line) for line in gh_log.read_text().splitlines()]
            assert calls[0] == ["pr", "review", "77", "-R", "demo/alpha", "--approve"]
            assert calls[1][:4] == ["pr", "view", "77", "-R"]

            (repo / "fail_gh").write_text("1")
            try:
                review.pr_action(rev, "review", {"action": "approve"})
                raise AssertionError("expected UpstreamError")
            except review.UpstreamError as exc:
                assert "GraphQL: review forbidden" in str(exc)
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


def load_tests(loader, tests, pattern):
    return unittest.TestSuite(
        unittest.FunctionTestCase(test) for name, test in globals().items() if name.startswith("test_")
    )


if __name__ == "__main__":
    unittest.main()
