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


def load_tests(loader, tests, pattern):
    return unittest.TestSuite(
        unittest.FunctionTestCase(test) for name, test in globals().items() if name.startswith("test_")
    )


if __name__ == "__main__":
    unittest.main()
