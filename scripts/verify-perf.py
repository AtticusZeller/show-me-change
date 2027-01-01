#!/usr/bin/env python3
import argparse
import gzip
import http.client
import json
import os
import socket
import subprocess as sp
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from tempfile import TemporaryDirectory, mkdtemp
from threading import Thread
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright
from verify_inventory import write_inventory

APP = Path(__file__).resolve().parents[1]
SCRIPTS = APP / "scripts"
REVIEW_PY = SCRIPTS / "review.py"
HUB_PY = SCRIPTS / "hub.py"

FILE_COUNT = 30
COMMIT_COUNT = 5
GH_DELAY_SEC = 0.7

SLA_GZIP_RATIO_MIN = 3.0
SLA_SWR_STATE_MAX_MS = 100.0
SLA_SYNC_REFRESH_MIN_MS = 650.0
SLA_BATCH_DIFFS_MAX_MS = 150.0
SLA_FIRST_PAINT_MAX_MS = 1500.0


def make_slow_mock_gh(root: Path, delay_flag: Path, log_path: Path) -> Path:
    write_inventory(root, "demo/perf")
    gh = root / "gh"
    gh.write_text(
        f"""#!/usr/bin/env python3
import json
import sys
import time
from pathlib import Path

ROOT = Path({str(root)!r})
DELAY_FLAG = Path({str(delay_flag)!r})
LOG = Path({str(log_path)!r})
args = sys.argv[1:]

with LOG.open("a", encoding="utf-8") as fh:
    fh.write(" ".join(args) + "\\n")

if DELAY_FLAG.exists():
    time.sleep(float(DELAY_FLAG.read_text(encoding="utf-8").strip()))


def repo_dir_from_args(argv):
    for i, token in enumerate(argv):
        if token in ("-R", "--repo") and i + 1 < len(argv):
            return ROOT / argv[i + 1].split("/")[-1]
    if argv[:2] == ["repo", "view"] and len(argv) >= 3 and not argv[2].startswith("-"):
        return ROOT / argv[2].split("/")[-1]
    return Path.cwd()


if args[:2] == ["api", "graphql"]:
    if not any(v.startswith("name=") for v in args):
        print((Path(__file__).parent / "inventory.json").read_text())
        sys.exit(0)
    name = next(v[5:] for v in args if v.startswith("name="))
    rows = json.loads((ROOT / name / "prs.json").read_text(encoding="utf-8"))
    print(
        json.dumps(
            {{
                "data": {{
                    "repository": {{
                        "isArchived": False,
                        "pullRequests": {{
                            "nodes": rows,
                            "pageInfo": {{"hasNextPage": False, "endCursor": None}},
                        }},
                    }}
                }}
            }}
        )
    )
elif args[:2] == ["repo", "view"]:
    print(json.dumps({{"isArchived": False, "viewerPermission": "ADMIN"}}))
elif args[:2] == ["pr", "view"]:
    rdir = repo_dir_from_args(args)
    print((rdir / "pr.json").read_text(encoding="utf-8"))
else:
    sys.stderr.write(f"unsupported gh command: {{args}}\\n")
    sys.exit(1)
""",
        encoding="utf-8",
    )
    gh.chmod(0o755)
    return gh


def file_content(idx: int, revision: int) -> str:
    lines = [f'"""Perf module {idx:02d} (rev {revision})."""', ""]
    for n in range(1, 26):
        lines.append(f"def compute_{idx:02d}_{n:02d}(x: int) -> int:")
        lines.append(f"    return (x * {idx + n}) + {revision * 10 + n}")
    return "\n".join(lines) + "\n"


def build_30_file_5_commit_repo(root: Path, env: dict) -> dict:
    repo = root / "perf"
    repo.mkdir()

    def run_cmd(*args) -> str:
        return sp.check_output(args, cwd=repo, env=env, text=True).strip()

    def git(*args) -> str:
        return run_cmd("git", *args)

    git("init", "-q", "-b", "main")
    git("config", "core.autocrlf", "false")
    git("config", "user.name", "PerfBench")
    git("config", "user.email", "perf@example.invalid")
    git("remote", "add", "origin", "https://github.com/demo/perf.git")
    (repo / "src").mkdir()

    expected_files = [f"src/mod_{i:02d}.py" for i in range(1, FILE_COUNT + 1)]
    for i, rel in enumerate(expected_files, start=1):
        (repo / rel).write_text(file_content(i, revision=0), encoding="utf-8")
    git("add", ".")
    git("commit", "-qm", "base: 30 modules")
    base = git("rev-parse", "HEAD")

    git("switch", "-qc", "feat/perf-30")
    commits = []
    per_commit = FILE_COUNT // COMMIT_COUNT
    for c_idx in range(COMMIT_COUNT):
        start = c_idx * per_commit
        chunk = expected_files[start : start + per_commit]
        for offset, rel in enumerate(chunk):
            file_num = start + offset + 1
            (repo / rel).write_text(file_content(file_num, revision=1), encoding="utf-8")
        git("add", ".")
        git("commit", "-qm", f"commit {c_idx + 1}: update {chunk[0]}..{chunk[-1]}")
        commits.append(git("rev-parse", "HEAD"))
    head = commits[-1]

    pr_doc = {
        "number": 30,
        "state": "OPEN",
        "isDraft": False,
        "title": "Perf 30-file PR (v1)",
        "url": "https://github.com/demo/perf/pull/30",
        "body": "Performance benchmark PR with 30 changed files across 5 commits.",
        "headRefOid": head,
        "baseRefOid": base,
        "baseRefName": "main",
        "headRefName": "feat/perf-30",
        "mergeable": "MERGEABLE",
        "mergeStateStatus": "CLEAN",
        "reviewDecision": "REVIEW_REQUIRED",
        "author": {"login": "perf-bot"},
        "updatedAt": "2026-03-01T12:00:00Z",
        "additions": FILE_COUNT * 26,
        "deletions": FILE_COUNT * 26,
        "changedFiles": FILE_COUNT,
    }
    (repo / "pr.json").write_text(json.dumps(pr_doc), encoding="utf-8")
    (repo / "prs.json").write_text(json.dumps([pr_doc]), encoding="utf-8")

    init_raw = run_cmd(sys.executable, str(REVIEW_PY), "--pr", "30", "init")
    init_state = json.loads(init_raw)
    assert init_state["head"] == head and len(init_state["commits"]) == COMMIT_COUNT
    assert len(init_state["stats"]) == FILE_COUNT

    return {
        "repo": repo,
        "base": base,
        "head": head,
        "commits": commits,
        "files": expected_files,
        "pr_doc": pr_doc,
    }


def wait_hub_ready(base_url: str, timeout: float = 15.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(f"{base_url}/api/pulls?scope=open&slim=1", timeout=5) as resp:
                data = json.loads(resp.read())
            repos = data.get("repositories", [])
            if not data.get("syncing") and repos and repos[0].get("prs"):
                return data
        except (urllib.error.URLError, OSError, json.JSONDecodeError):
            pass
        time.sleep(0.05)
    raise AssertionError("Hub did not finish initial sync in time")


def verify_sla_1_keep_alive(host: str, port: int) -> dict:
    conn = http.client.HTTPConnection(host, port, timeout=5)
    records = []
    try:
        conn.request("GET", "/")
        r1 = conn.getresponse()
        b1 = r1.read()
        assert r1.version == 11 and r1.status == 200, (r1.version, r1.status)
        assert int(r1.getheader("Content-Length")) == len(b1)
        sock_fd = conn.sock.fileno()
        records.append({"req": "GET /", "status": r1.status, "version": "HTTP/1.1", "fd": sock_fd})

        conn.request("GET", "/api/pulls?scope=open&slim=1")
        r2 = conn.getresponse()
        b2 = r2.read()
        assert r2.version == 11 and r2.status == 200 and int(r2.getheader("Content-Length")) == len(b2), (
            r2.version,
            r2.status,
        )
        etag = r2.getheader("ETag")
        assert etag and conn.sock.fileno() == sock_fd
        records.append(
            {"req": "GET /api/pulls", "status": r2.status, "version": "HTTP/1.1", "fd": conn.sock.fileno()}
        )

        conn.request("GET", "/r/demo/perf/pr/30/")
        r3 = conn.getresponse()
        b3 = r3.read()
        assert r3.version == 11 and r3.status == 200 and int(r3.getheader("Content-Length")) == len(b3)
        assert conn.sock.fileno() == sock_fd
        records.append(
            {
                "req": "GET /r/demo/perf/pr/30/",
                "status": r3.status,
                "version": "HTTP/1.1",
                "fd": conn.sock.fileno(),
            }
        )

        conn.request("GET", "/r/demo/perf/pr/30/api/state")
        r4 = conn.getresponse()
        b4 = r4.read()
        assert r4.version == 11 and r4.status == 200 and int(r4.getheader("Content-Length")) == len(b4)
        assert conn.sock.fileno() == sock_fd
        records.append(
            {
                "req": "GET /r/demo/perf/pr/30/api/state",
                "status": r4.status,
                "version": "HTTP/1.1",
                "fd": conn.sock.fileno(),
            }
        )

        conn.request("GET", "/api/pulls?scope=open&slim=1", headers={"If-None-Match": etag})
        r5 = conn.getresponse()
        b5 = r5.read()
        assert r5.version == 11 and r5.status == 304 and b5 == b""
        assert conn.sock.fileno() == sock_fd
        records.append(
            {
                "req": "GET /api/pulls (304 ETag)",
                "status": r5.status,
                "version": "HTTP/1.1",
                "fd": conn.sock.fileno(),
            }
        )

        conn.request("GET", "/r/demo/perf/local/nonexistent/")
        r6 = conn.getresponse()
        b6 = r6.read()
        assert r6.version == 11 and r6.status == 404 and int(r6.getheader("Content-Length")) == len(b6)
        assert conn.sock.fileno() == sock_fd
        records.append(
            {"req": "GET /local/nonexistent (404)", "status": r6.status, "version": "HTTP/1.1", "fd": conn.sock.fileno()}
        )
    finally:
        conn.close()

    assert len(records) == 6 and len({r["fd"] for r in records}) == 1
    return {
        "passed": True,
        "requests": len(records),
        "reused_socket_fd": sock_fd,
        "all_http_1_1": True,
        "statuses": [r["status"] for r in records],
    }


def verify_sla_2_gzip(base_url: str) -> dict:
    raw_req = urllib.request.Request(f"{base_url}/r/demo/perf/pr/30/", headers={"Accept-Encoding": "identity"})
    with urllib.request.urlopen(raw_req, timeout=5) as r_raw:
        raw_body = r_raw.read()
        assert not r_raw.headers.get("Content-Encoding")

    gz_req = urllib.request.Request(f"{base_url}/r/demo/perf/pr/30/", headers={"Accept-Encoding": "gzip"})
    with urllib.request.urlopen(gz_req, timeout=5) as r_gz:
        assert r_gz.headers.get("Content-Encoding") == "gzip", dict(r_gz.headers)
        gz_body = r_gz.read()

    assert gzip.decompress(gz_body) == raw_body
    ratio = len(raw_body) / len(gz_body)
    assert ratio >= SLA_GZIP_RATIO_MIN, f"Gzip ratio {ratio:.2f}x < {SLA_GZIP_RATIO_MIN}x"
    return {
        "passed": True,
        "raw_bytes": len(raw_body),
        "gzip_bytes": len(gz_body),
        "compression_ratio": round(ratio, 2),
        "sla_min_ratio": SLA_GZIP_RATIO_MIN,
    }


def verify_sla_3_swr_non_blocking(repo: Path, pr_doc: dict, gh_log: Path, slow_env_path: str) -> dict:
    sys.path.insert(0, str(SCRIPTS))
    import review as review_mod

    old_path = os.environ["PATH"]
    os.environ["PATH"] = slow_env_path
    srv = None
    thread = None
    try:
        rev = review_mod.Review(str(repo), "pr-30")
        with rev.state(refresh=False, swr=True, include_stats=True) as st:
            assert st["title"] == "Perf 30-file PR (v1)", st["title"]

        deadline_bg = time.monotonic() + 3.0
        while rev._bg_refreshing and time.monotonic() < deadline_bg:
            time.sleep(0.03)

        rev.expires = 0.0
        gh_log.write_text("", encoding="utf-8")
        pr_v2 = dict(pr_doc, title="Perf 30-file PR (v2-swr)", reviewDecision="APPROVED")
        (repo / "pr.json").write_text(json.dumps(pr_v2), encoding="utf-8")

        class QuietHandler(review_mod.Handler):
            def log_message(self, fmt, *args):
                pass

        srv = review_mod.ThreadingHTTPServer(("127.0.0.1", 0), QuietHandler)
        srv.review = rev
        thread = Thread(target=srv.serve_forever, daemon=True)
        thread.start()
        rev_url = f"http://127.0.0.1:{srv.server_port}"

        def fetch_state(path: str):
            t0 = time.perf_counter()
            with urllib.request.urlopen(rev_url + path, timeout=5) as resp:
                body = json.loads(resp.read())
            return body, (time.perf_counter() - t0) * 1000.0

        swr_state, swr_ms = fetch_state("/api/state")
        assert swr_ms < SLA_SWR_STATE_MAX_MS, f"SWR /api/state took {swr_ms:.1f}ms >= {SLA_SWR_STATE_MAX_MS}ms"
        assert swr_state["title"] == "Perf 30-file PR (v1)", swr_state["title"]

        bg_updated = False
        deadline = time.monotonic() + 3.5
        while time.monotonic() < deadline:
            cur_state, _ = fetch_state("/api/state")
            if cur_state["title"] == "Perf 30-file PR (v2-swr)":
                assert cur_state["pr_meta"]["reviewDecision"] == "APPROVED"
                bg_updated = True
                break
            time.sleep(0.05)
        assert bg_updated, "Background SWR refresh did not update state to v2-swr"

        bg_pr_views = [ln for ln in gh_log.read_text(encoding="utf-8").splitlines() if ln.startswith("pr view ")]
        assert len(bg_pr_views) == 1, f"Expected 1 background gh pr view call, got {bg_pr_views}"

        pr_v3 = dict(pr_doc, title="Perf 30-file PR (v3-sync)", reviewDecision="CHANGES_REQUESTED")
        (repo / "pr.json").write_text(json.dumps(pr_v3), encoding="utf-8")
        sync_state, sync_ms = fetch_state("/api/state?refresh=1")
        assert sync_ms >= SLA_SYNC_REFRESH_MIN_MS, f"Expected sync refresh >= {SLA_SYNC_REFRESH_MIN_MS}ms, got {sync_ms:.1f}ms"
        assert sync_state["title"] == "Perf 30-file PR (v3-sync)", sync_state["title"]
        assert sync_state["pr_meta"]["reviewDecision"] == "CHANGES_REQUESTED", sync_state["pr_meta"]

        srv_port = srv.server_port
    finally:
        if srv is not None:
            srv.shutdown()
            srv.server_close()
        if thread is not None:
            thread.join(timeout=5)
        os.environ["PATH"] = old_path

    with socket.socket() as sock:
        assert sock.connect_ex(("127.0.0.1", srv_port)) != 0, f"Review port {srv_port} still open"

    return {
        "passed": True,
        "gh_delay_ms": int(GH_DELAY_SEC * 1000),
        "swr_state_ms": round(swr_ms, 2),
        "sla_swr_max_ms": SLA_SWR_STATE_MAX_MS,
        "bg_refresh_updated": bg_updated,
        "sync_refresh_ms": round(sync_ms, 2),
        "sla_sync_min_ms": SLA_SYNC_REFRESH_MIN_MS,
    }


def verify_sla_4_batch_diffs(base_url: str, base: str, head: str, expected_files: list[str]) -> dict:
    q = urllib.parse.urlencode({"base": base, "head": head})
    req = urllib.request.Request(
        f"{base_url}/r/demo/perf/pr/30/api/diffs?{q}",
        headers={"Accept-Encoding": "gzip"},
    )
    t0 = time.perf_counter()
    with urllib.request.urlopen(req, timeout=5) as resp:
        assert resp.status == 200
        raw = resp.read()
        encoding = resp.headers.get("Content-Encoding")
    elapsed_ms = (time.perf_counter() - t0) * 1000.0

    body = gzip.decompress(raw) if encoding == "gzip" else raw
    payload = json.loads(body)
    diffs = payload["diffs"]
    assert len(diffs) == FILE_COUNT, f"Expected {FILE_COUNT} diffs, got {len(diffs)}"
    for path in expected_files:
        assert path in diffs and "@@ " in diffs[path], f"Missing or empty diff for {path}"
    assert elapsed_ms < SLA_BATCH_DIFFS_MAX_MS, (
        f"Batch /api/diffs took {elapsed_ms:.1f}ms >= {SLA_BATCH_DIFFS_MAX_MS}ms"
    )
    return {
        "passed": True,
        "files_returned": len(diffs),
        "elapsed_ms": round(elapsed_ms, 2),
        "sla_max_ms": SLA_BATCH_DIFFS_MAX_MS,
        "gzip_bytes": len(raw),
        "raw_bytes": len(body),
    }


def verify_sla_5_playwright_first_paint(base_url: str) -> dict:
    pageerrors = []
    console_errors = []
    http_errors = []
    diffs_reqs = []
    range_reqs = []

    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        try:
            ctx = browser.new_context(viewport={"width": 1440, "height": 900})
            page = ctx.new_page()
            page.set_default_timeout(8000)
            page.on("pageerror", lambda e: pageerrors.append(str(e)))
            page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
            page.on(
                "response",
                lambda r: http_errors.append({"status": r.status, "url": r.url}) if r.status >= 400 else None,
            )
            page.on("request", lambda r: diffs_reqs.append(r.url) if "/api/diffs?" in r.url else None)
            page.on("request", lambda r: range_reqs.append(r.url) if "/api/range?" in r.url else None)

            t0 = time.perf_counter()
            page.goto(f"{base_url}/r/demo/perf/pr/30/?view=files")
            page.locator("#fileStream .file-card .dline").first.wait_for(state="visible", timeout=5000)
            first_paint_ms = (time.perf_counter() - t0) * 1000.0

            expect(page.locator("#fileStream .file-card")).to_have_count(FILE_COUNT)
            page.locator('#sidebar .tree-file[data-open-file="src/mod_30.py"]').click()
            mod30 = page.locator('#fileStream .file-card[data-file="src/mod_30.py"]')
            expect(mod30.locator(".diff-body .dline").first).to_be_visible()
            mod30.hover()
            expect(mod30.locator(".float-mode-pill")).to_have_count(0)
            expect(mod30.locator(".card-float-tools button:visible")).to_have_count(0)

            # Verify sidebar collapse does not squish 30-file workspace
            page.locator("#focusToggleBtn").click()
            expect(page.locator("#hubSidebar")).to_be_hidden()
            ws_box = page.locator("#workspacePane").bounding_box()
            assert ws_box and ws_box["width"] >= 1440 * 0.95, ws_box
            page.keyboard.press("[")
            expect(page.locator("#hubSidebar")).to_be_visible()

            page.close()
            ctx.close()
        finally:
            browser.close()

    assert not pageerrors, f"Page errors: {pageerrors}"
    assert not console_errors, f"Console errors: {console_errors}"
    assert not http_errors, f"HTTP >= 400 errors: {http_errors}"
    assert len(diffs_reqs) == 1, f"Expected /api/diffs count == 1, got {len(diffs_reqs)}: {diffs_reqs}"
    assert len(range_reqs) == 0, f"Expected /api/range count == 0, got {len(range_reqs)}: {range_reqs}"
    assert first_paint_ms < SLA_FIRST_PAINT_MAX_MS, (
        f"30-file first paint {first_paint_ms:.1f}ms >= {SLA_FIRST_PAINT_MAX_MS}ms"
    )
    return {
        "passed": True,
        "file_count": FILE_COUNT,
        "first_paint_ms": round(first_paint_ms, 2),
        "sla_max_ms": SLA_FIRST_PAINT_MAX_MS,
        "api_diffs_requests": len(diffs_reqs),
        "api_range_requests": len(range_reqs),
        "pageerrors": len(pageerrors),
        "console_errors": len(console_errors),
        "http_errors": len(http_errors),
    }


def main():
    parser = argparse.ArgumentParser(description="100x performance SLA verification gate for show-me-change.")
    parser.add_argument("--out", type=Path, help="Output directory for perf-report.json")
    args = parser.parse_args()

    if args.out:
        out = args.out.resolve()
        out.mkdir(parents=True, exist_ok=True)
    else:
        out = Path(mkdtemp(prefix="show-me-change-perf-"))
    print(out, flush=True)

    hub_server = None
    hub_port = None
    t_total = time.perf_counter()

    with TemporaryDirectory(prefix="smc-perf-work-") as tmp:
        root = Path(tmp)
        delay_flag = root / "gh_delay.txt"
        gh_log = root / "gh_calls.log"
        make_slow_mock_gh(root, delay_flag, gh_log)

        slow_path = f"{root}:{os.environ['PATH']}"
        env = dict(
            os.environ,
            PATH=slow_path,
            GIT_CONFIG_GLOBAL=os.devnull,
            GIT_CONFIG_NOSYSTEM="1",
        )
        fixture = build_30_file_5_commit_repo(root, env)

        delay_flag.write_text(f"{GH_DELAY_SEC}\n", encoding="utf-8")

        try:
            hub_server = sp.Popen(
                [
                    sys.executable,
                    str(HUB_PY),
                    "--root",
                    str(root),
                    "--cache",
                    str(root / "cache"),
                    "--port",
                    "0",
                ],
                env=env,
                stdout=sp.PIPE,
                stderr=sp.PIPE,
                text=True,
            )
            hub_url = hub_server.stdout.readline().strip()
            assert hub_url.startswith("http://127.0.0.1:"), f"Failed to start hub: {hub_url!r}"
            hub_port = urlsplit(hub_url).port
            wait_hub_ready(hub_url)

            sla1 = verify_sla_1_keep_alive("127.0.0.1", hub_port)
            sla2 = verify_sla_2_gzip(hub_url)
            sla3 = verify_sla_3_swr_non_blocking(fixture["repo"], fixture["pr_doc"], gh_log, slow_path)
            sla4 = verify_sla_4_batch_diffs(hub_url, fixture["base"], fixture["head"], fixture["files"])
            sla5 = verify_sla_5_playwright_first_paint(hub_url)
        finally:
            if hub_server is not None:
                hub_server.terminate()
                try:
                    hub_server.wait(timeout=10)
                except sp.TimeoutExpired:
                    hub_server.kill()
                    hub_server.wait(timeout=5)
                if hub_server.stdout:
                    hub_server.stdout.close()
                if hub_server.stderr:
                    hub_server.stderr.close()

    if hub_port is not None:
        with socket.socket() as sock:
            assert sock.connect_ex(("127.0.0.1", hub_port)) != 0, f"Hub port {hub_port} still open"

    report = {
        "ok": True,
        "out_dir": str(out),
        "total_duration_ms": round((time.perf_counter() - t_total) * 1000, 1),
        "fixture": {
            "files": FILE_COUNT,
            "commits": COMMIT_COUNT,
            "mock_gh_delay_ms": int(GH_DELAY_SEC * 1000),
        },
        "sla": {
            "1_http11_keep_alive": sla1,
            "2_gzip_compression": sla2,
            "3_swr_non_blocking": sla3,
            "4_batch_diffs": sla4,
            "5_playwright_first_paint": sla5,
        },
    }
    report_path = out / "perf-report.json"
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print(
        f"PERF PASS ({report['total_duration_ms']} ms) | "
        f"Keep-Alive: {sla1['requests']} reqs HTTP/1.1 | "
        f"Gzip: {sla2['compression_ratio']}x ({sla2['raw_bytes']}->{sla2['gzip_bytes']}B) | "
        f"SWR /api/state: {sla3['swr_state_ms']}ms (<{SLA_SWR_STATE_MAX_MS:.0f}ms) vs ?refresh=1 {sla3['sync_refresh_ms']}ms | "
        f"Batch /api/diffs (30 files): {sla4['elapsed_ms']}ms (<{SLA_BATCH_DIFFS_MAX_MS:.0f}ms) | "
        f"Playwright 30-file first paint: {sla5['first_paint_ms']}ms (<{SLA_FIRST_PAINT_MAX_MS:.0f}ms, diffs={sla5['api_diffs_requests']}, range={sla5['api_range_requests']})",
        flush=True,
    )


if __name__ == "__main__":
    main()
