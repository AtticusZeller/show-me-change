#!/usr/bin/env python3
import argparse
import json
import os
import re
import sqlite3
import ssl
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from http.server import ThreadingHTTPServer
from pathlib import Path
from threading import Lock, Thread
from time import time
from urllib.parse import parse_qs, unquote

from github_sync import sync
from review import ASSETS, ERRORS, Handler, Review, db_stamp, run


def discover(root):
    repos = {}
    for git in sorted(root.glob("*/.git")):
        command = ["git", "-C", str(git.parent), "remote", "get-url", "origin"]
        url = subprocess.run(command, check=False, capture_output=True, text=True, timeout=10).stdout.strip()
        match = re.fullmatch(
            r"(?:https://github.com/|(?:ssh://)?git@github.com[:/])([\w.-]+/[\w.-]+?)(?:\.git)?", url
        )
        if match:
            repos.setdefault(match[1], git.parent.resolve())
    return repos


SLUG_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")


def read_local_review(file):
    try:
        with closing(sqlite3.connect(file.as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
            row = db.execute("SELECT data FROM review WHERE id=1").fetchone()
            if not row:
                return None
            stored = json.loads(row[0])
            source = stored["source"]
            return {
                "title": source.get("title") or file.stem,
                "pr": source.get("pr"),
                "topics": len({i["group"] for i in stored["items"]}),
                "notes": sum(not c.get("resolved") for c in stored["comments"]),
            }
    except (sqlite3.Error, ValueError, KeyError, OSError):
        return None


class Hub:
    def __init__(self, repos, directory, interval):
        self.repos = repos
        self.stores = {}
        self.tops = {}
        for name, repo in repos.items():
            common, top = run(
                repo, "git", "rev-parse", "--path-format=absolute", "--git-common-dir", "--show-toplevel"
            ).splitlines()[:2]
            self.stores[name] = Path(common) / "show-me-change"
            self.tops[name] = Path(top)
        self.directory = directory
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.interval = interval
        self.lock = Lock()
        self.reviews = {}
        self.pages = {}
        self._local_cache = {}
        self._pr_slugs = {}
        self.syncing = False
        self.next_sync = 0
        self.failed = set()
        for name in repos:
            path = self.cache_path(name)
            if path.exists():
                try:
                    self.pages[name] = json.loads(path.read_text())
                except json.JSONDecodeError:
                    continue

    def cache_path(self, name):
        return self.directory / (name.replace("/", "@") + ".json")

    def refresh(self, manual=False):
        with self.lock:
            if self.syncing or time() < self.next_sync and not manual:
                return
            self.syncing = True
        Thread(target=self.fetch, args=(manual,), daemon=True).start()

    def fetch(self, manual):
        def pull(name):
            try:
                with self.lock:
                    prior = self.pages.get(name, {})
                    was_failed = name in self.failed
                prs = sync(name, None if (manual and was_failed) else prior.get("prs"))
                page = {"prs": prs, "updated": int(time())}
                path = self.cache_path(name)
                tmp = path.with_suffix(".tmp")
                tmp.write_text(json.dumps(page))
                tmp.replace(path)
                with self.lock:
                    self.pages[name] = page
                    self.failed.discard(name)
            except (RuntimeError, OSError, ValueError, TypeError):
                with self.lock:
                    self.failed.add(name)
                print("同步失败", name, file=sys.stderr, flush=True)

        try:
            with ThreadPoolExecutor(max_workers=3) as pool:
                list(pool.map(pull, self.repos))
        finally:
            with self.lock:
                self.syncing = False
                self.next_sync = time() + self.interval

    def _read_single_local(self, name, slug):
        file = self.stores[name] / f"{slug}.sqlite3"
        stamp = db_stamp(file)
        with self.lock:
            cache = self._local_cache.setdefault(name, {})
            cached = cache.get(slug)
            if stamp is not None and cached and cached[0] == stamp:
                return cached[1]
        if not file.is_file():
            with self.lock:
                self._local_cache.setdefault(name, {}).pop(slug, None)
            return None
        entry = read_local_review(file)
        if entry is None:
            return None
        stamp2 = db_stamp(file)
        if stamp is not None and stamp2 == stamp:
            with self.lock:
                self._local_cache.setdefault(name, {})[slug] = (stamp, entry)
        return entry

    def local_entries(self, name):
        directory = self.stores[name]
        try:
            with os.scandir(directory) as it:
                items = list(it)
        except FileNotFoundError:
            with self.lock:
                self._local_cache.pop(name, None)
            return {}
        wals = set()
        db_files = []
        for entry in items:
            fname = entry.name
            if fname.endswith(".sqlite3-wal"):
                try:
                    if entry.stat().st_size > 0:
                        wals.add(fname[:-4])
                except OSError:
                    pass
            elif fname.endswith(".sqlite3"):
                slug = fname[:-8]
                if SLUG_RE.fullmatch(slug):
                    db_files.append((slug, Path(entry.path), fname))
        with self.lock:
            prev = dict(self._local_cache.get(name, {}))
        fresh_cache = {}
        result = {}
        for slug, file, fname in db_files:
            stamp = db_stamp(file, has_wal=(fname in wals))
            cached = prev.get(slug)
            if stamp is not None and cached and cached[0] == stamp:
                fresh_cache[slug] = cached
                result[slug] = cached[1]
            else:
                info = read_local_review(file)
                if info is not None:
                    result[slug] = info
                    if stamp is not None and db_stamp(file, has_wal=(fname in wals)) == stamp:
                        fresh_cache[slug] = (stamp, info)
        with self.lock:
            self._local_cache[name] = fresh_cache
        return result

    _SLIM_KEYS = ("number", "title", "state", "isDraft", "updatedAt", "additions", "deletions", "author")

    def snapshot(self, scope="all", *, slim=False):
        with self.lock:
            pages = dict(self.pages)
            failed = set(self.failed)
            busy = self.syncing
        entries = []
        for name in self.repos:
            page = pages.get(name, {})
            raw_prs = page.get("prs", [])
            history_count = sum(1 for p in raw_prs if p.get("state") != "OPEN")
            if scope == "open":
                prs = [p for p in raw_prs if p.get("state") == "OPEN"]
            elif scope == "history":
                prs = [p for p in raw_prs if p.get("state") != "OPEN"]
            else:
                prs = raw_prs
            if slim:
                prs = [{k: p[k] for k in self._SLIM_KEYS if k in p} for p in prs]
            if scope == "history":
                local = {}
            else:
                try:
                    local = self.local_entries(name)
                except ERRORS:
                    local = {}
                    failed.add(name)
            entry = {
                "name": name,
                "failed": name in failed,
                "local": local,
                "prs": prs,
                "historyCount": history_count,
            }
            if "updated" in page:
                entry["updated"] = page["updated"]
            entries.append(entry)
        return {"repositories": entries, "syncing": busy, "scope": scope}

    def open_review(self, name, kind, key):
        if name not in self.repos:
            raise LookupError
        number = int(key) if kind == "pr" and re.fullmatch("[1-9][0-9]{0,9}", key) else None
        if kind == "pr" and not number:
            raise LookupError
        repo = self.repos[name]
        slug = key
        if number:
            with self.lock:
                cached_slug = self._pr_slugs.get((name, number))
                cached_review = self.reviews.get((name, cached_slug)) if cached_slug else None
            if cached_review is not None:
                entry = self._read_single_local(name, cached_slug)
                if entry and entry.get("pr") == number:
                    return cached_review
                with self.lock:
                    self._pr_slugs.pop((name, number), None)
            existing = self.local_entries(name)
            bound = next((k for k, v in existing.items() if v["pr"] == number), None)
            if not bound and not any(x["number"] == number for x in self.pages.get(name, {}).get("prs", [])):
                raise LookupError
            slug = bound or f"pr-{number}"
            if slug in existing and existing[slug]["pr"] != number:
                slug = f"github-pr-{number}"
        with self.lock:
            if (name, slug) not in self.reviews:
                review = Review(repo, slug, common_dir=self.stores[name].parent, toplevel=self.tops[name])
                if not number and not review.path.is_file():
                    raise LookupError
                self.reviews[name, slug] = review
            review = self.reviews[name, slug]
        if number:
            with review.head_lock:
                if not review.path.exists() or not review.path.stat().st_size:
                    source = {
                        "repo": review.repo,
                        "base": None,
                        "head": None,
                        "title": None,
                        "pr": number,
                        "github": name,
                    }
                    with review.state(write=True, source=source, include_stats=True) as state:
                        review.last_head = state["head"]
                    self._read_single_local(name, slug)
                elif (self._read_single_local(name, slug) or {}).get("pr") != number:
                    raise ValueError("同名本地审阅已存在，请打开本地记录。")
            with self.lock:
                self._pr_slugs[(name, number)] = slug
        return review


class Dashboard(Handler):
    def dispatch(self, path, query):
        hub = self.server.hub
        if path == "/" and self.command == "GET":
            hub.refresh()
            html = (ASSETS / "hub.html").read_text(encoding="utf-8")
            if "<!--BOOT-->" in html:
                boot = json.dumps(hub.snapshot("open", slim=True), separators=(",", ":")).replace("</", "<\\/")
                html = html.replace("<!--BOOT-->", f'<script id="boot" type="application/json">{boot}</script>', 1)
                return self.respond(html.encode("utf-8"), 200, "text/html; charset=utf-8", etag=True)
            return self.asset("hub.html")
        if path == "/manifest.webmanifest" and self.command == "GET":
            return self.asset("manifest.webmanifest", "application/manifest+json")
        if path == "/api/pulls" and self.command == "GET":
            hub.refresh()
            params = parse_qs(query)
            scope = params.get("scope", ["all"])[0]
            if scope not in ("all", "open", "history"):
                scope = "all"
            slim = params.get("slim") == ["1"] or scope in ("open", "history")
            return self.respond(hub.snapshot(scope, slim=slim), etag=True)
        if path == "/api/sync" and self.command == "POST":
            if (
                self.headers.get("Sec-Fetch-Site", "same-origin") != "same-origin"
                or self.headers.get_content_type() != "application/json"
            ):
                return self.send_error(403)
            hub.refresh(True)
            return self.respond({"syncing": True})
        match = re.fullmatch(r"/r/([\w.-]+/[\w.-]+)/(pr|local)/([\w.-]+)(/.*)", unquote(path))
        if not match:
            return self.send_error(404)
        name, kind, key, tail = match.groups()
        if tail == "/" and self.command == "GET":
            return self.asset("index.html")
        try:
            review = hub.open_review(name, kind, key)
        except LookupError:
            return self.send_error(404, "未找到这份审阅")
        return self.panel(review, tail, query)


def main():
    parser = argparse.ArgumentParser(description="在本机查看多个仓库的 GitHub PR")
    parser.add_argument("--root", type=Path, default=Path.home() / "dev")
    parser.add_argument("--cache", type=Path, default=Path.home() / ".cache/show-me-change")
    parser.add_argument("--port", type=int, default=42739)
    parser.add_argument("--host", choices=["127.0.0.1", "0.0.0.0"], default="127.0.0.1")
    parser.add_argument("--interval", type=int, default=180)
    parser.add_argument("--cert", type=Path, help="HTTPS 证书链文件")
    parser.add_argument("--key", type=Path, help="HTTPS 私钥文件")
    args = parser.parse_args()
    if bool(args.cert) != bool(args.key):
        parser.error("请同时指定 --cert 和 --key")
    if args.interval < 30:
        parser.error("同步间隔至少为 30 秒")
    repos = discover(args.root)
    if not repos:
        parser.error("没有找到带 GitHub origin 的本地仓库。")
    with ThreadingHTTPServer((args.host, args.port), Dashboard) as server:
        server.hub = Hub(repos, args.cache, args.interval)
        if args.cert:
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(args.cert, args.key)
            server.socket = context.wrap_socket(server.socket, server_side=True)
        scheme = "https" if args.cert else "http"
        print(f"{scheme}://127.0.0.1:{server.server_port}", flush=True)
        server.hub.refresh()
        server.serve_forever()


if __name__ == "__main__":
    try:
        main()
    except ERRORS as exc:
        sys.exit(str(exc))
