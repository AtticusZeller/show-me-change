#!/usr/bin/env python3
import argparse
import json
import re
import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from http.server import ThreadingHTTPServer
from pathlib import Path
from threading import Lock, Thread
from time import time
from urllib.parse import unquote

from github_sync import sync
from review import ASSETS, ERRORS, Handler, Review, run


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


def local_reviews(directory):
    entries = {}
    for file in directory.glob("*.sqlite3"):
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", file.stem):
            continue
        try:
            with closing(sqlite3.connect(file.as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
                row = db.execute("SELECT data FROM review WHERE id=1").fetchone()
                if not row:
                    continue
                stored = json.loads(row[0])
                source = stored["source"]
                entries[file.stem] = {
                    "title": source.get("title") or file.stem,
                    "pr": source.get("pr"),
                    "topics": len({i["group"] for i in stored["items"]}),
                    "notes": sum(not c.get("resolved") for c in stored["comments"]),
                }
        except (sqlite3.Error, ValueError, KeyError):
            continue
    return entries


class Hub:
    def __init__(self, repos, directory, interval):
        self.repos = repos
        self.stores = {
            name: Path(run(repo, "git", "rev-parse", "--path-format=absolute", "--git-common-dir").strip())
            / "show-me-change"
            for name, repo in repos.items()
        }
        self.directory = directory
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.interval = interval
        self.lock = Lock()
        self.reviews = {}
        self.pages = {}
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
                prior = self.pages.get(name, {})
                prs = sync(name, None if manual else prior.get("prs"))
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

    def snapshot(self):
        with self.lock:
            pages = dict(self.pages)
            failed = set(self.failed)
            busy = self.syncing
        entries = []
        for name in self.repos:
            page = pages.get(name, {})
            try:
                local = local_reviews(self.stores[name])
            except ERRORS:
                local = {}
                failed.add(name)
            entries.append({"name": name, "failed": name in failed, "local": local, **page})
        return {"repositories": entries, "syncing": busy}

    def open_review(self, name, kind, key):
        if name not in self.repos:
            raise LookupError
        number = int(key) if kind == "pr" and re.fullmatch("[1-9][0-9]{0,9}", key) else None
        if kind == "pr" and not number:
            raise LookupError
        repo = self.repos[name]
        slug = key
        if number:
            existing = local_reviews(self.stores[name])
            bound = next((k for k, v in existing.items() if v["pr"] == number), None)
            if not bound and not any(x["number"] == number for x in self.pages.get(name, {}).get("prs", [])):
                raise LookupError
            slug = bound or f"pr-{number}"
            if slug in existing and existing[slug]["pr"] != number:
                slug = f"github-pr-{number}"
        with self.lock:
            if (name, slug) not in self.reviews:
                review = Review(repo, slug)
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
                    with review.state(write=True, source=source) as state:
                        review.last_head = state["head"]
                elif local_reviews(self.stores[name]).get(slug, {}).get("pr") != number:
                    raise ValueError("同名本地审阅已存在，请打开本地记录。")
        return review


class Dashboard(Handler):
    def dispatch(self, path, query):
        hub = self.server.hub
        if path == "/" and self.command == "GET":
            return self.respond((ASSETS / "hub.html").read_bytes(), content_type="text/html; charset=utf-8")
        if path == "/api/pulls" and self.command == "GET":
            hub.refresh()
            return self.respond(hub.snapshot())
        if path == "/api/sync" and self.command == "POST":
            if (
                self.headers.get("Sec-Fetch-Site", "same-origin") != "same-origin"
                or self.headers.get_content_type() != "application/json"
            ):
                return self.send_error(403)
            hub.refresh(True)
            return self.respond({"syncing": True})
        if path == "/review-tools.js" and self.command == "GET":
            return self.respond(
                (ASSETS / "review-tools.js").read_bytes(), content_type="text/javascript; charset=utf-8"
            )
        match = re.fullmatch(r"/r/([\w.-]+/[\w.-]+)/(pr|local)/([\w.-]+)(/.*)", unquote(path))
        if not match:
            return self.send_error(404)
        name, kind, key, tail = match.groups()
        if tail == "/" and self.command == "GET":
            return self.respond((ASSETS / "index.html").read_bytes(), content_type="text/html; charset=utf-8")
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
    args = parser.parse_args()
    if args.interval < 30:
        parser.error("同步间隔至少为 30 秒")
    repos = discover(args.root)
    if not repos:
        parser.error("没有找到带 GitHub origin 的本地仓库。")
    with ThreadingHTTPServer((args.host, args.port), Dashboard) as server:
        server.hub = Hub(repos, args.cache, args.interval)
        print(f"http://127.0.0.1:{server.server_port}", flush=True)
        server.hub.refresh()
        server.serve_forever()


if __name__ == "__main__":
    try:
        main()
    except ERRORS as exc:
        sys.exit(str(exc))
