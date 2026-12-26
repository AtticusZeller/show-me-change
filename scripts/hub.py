#!/usr/bin/env python3
import argparse
import inspect
import json
import os
import re
import ssl
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from http.server import ThreadingHTTPServer
from pathlib import Path
from threading import Lock, Thread
from time import time
from urllib.parse import parse_qs, quote, unquote

from github_sync import sync
from review import (
    ASSETS,
    ERRORS,
    SLUG_RE,
    Handler,
    Review,
    db_stamp,
    pick_pr_slug,
    read_review_summary,
    resolve_local_range,
    run,
)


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


PR_KEY_RE = re.compile(r"[1-9][0-9]{0,9}")
_PUBLIC_LOCAL_KEYS = (
    "title",
    "pr",
    "topics",
    "notes",
    "awaiting_human",
    "awaiting_agent",
    "reviewed_files",
    "total_files",
    "updated_at",
)


def read_local_review(file, *, fallback_repo=None):
    return read_review_summary(file, fallback_repo=fallback_repo)


_DEFAULT_READ_LOCAL_REVIEW = read_local_review


def _read_local(file, fallback_repo):
    fn = read_local_review
    if fn is _DEFAULT_READ_LOCAL_REVIEW:
        return fn(file, fallback_repo=fallback_repo)
    params = inspect.signature(fn).parameters
    if "fallback_repo" in params or any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return fn(file, fallback_repo=fallback_repo)
    return fn(file)


def _stored_git_key(info):
    if info.get("pr") is not None:
        return None
    base, head = info.get("base"), info.get("head")
    return (base, head) if base and head else None


def _current_git_key(info):
    if info.get("pr") is not None:
        return None
    return resolve_local_range(info.get("repo"), info.get("base_ref"), info.get("head_ref"))


def _cache_valid(cached, stamp):
    if stamp is None or not cached or cached[0] != stamp:
        return False
    git_key, info = cached[1], cached[2]
    if info.get("pr") is not None:
        return True
    return _current_git_key(info) == git_key


class Hub:
    def __init__(self, repos, directory, interval, *, readonly=False):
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
        if not readonly:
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
        if _cache_valid(cached, stamp):
            return cached[2]
        if not file.is_file():
            with self.lock:
                self._local_cache.setdefault(name, {}).pop(slug, None)
            return None
        entry = _read_local(file, str(self.tops[name]))
        if entry is None:
            return None
        stamp2 = db_stamp(file)
        if stamp is not None and stamp2 == stamp:
            git_key = _stored_git_key(entry)
            if entry.get("pr") is not None or _current_git_key(entry) == git_key:
                with self.lock:
                    self._local_cache.setdefault(name, {})[slug] = (stamp, git_key, entry)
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
        db_files.sort(key=lambda item: item[0])
        with self.lock:
            prev = dict(self._local_cache.get(name, {}))
        fallback_repo = str(self.tops[name])
        fresh_cache = {}
        result = {}
        for slug, file, fname in db_files:
            has_wal = fname in wals
            stamp = db_stamp(file, has_wal=has_wal)
            cached = prev.get(slug)
            if _cache_valid(cached, stamp):
                fresh_cache[slug] = cached
                result[slug] = cached[2]
            else:
                info = _read_local(file, fallback_repo)
                if info is not None:
                    result[slug] = info
                    if stamp is not None and db_stamp(file, has_wal=has_wal) == stamp:
                        git_key = _stored_git_key(info)
                        if info.get("pr") is not None or _current_git_key(info) == git_key:
                            fresh_cache[slug] = (stamp, git_key, info)
        with self.lock:
            self._local_cache[name] = fresh_cache
        return result

    _SLIM_KEYS = (
        "number",
        "title",
        "state",
        "isDraft",
        "updatedAt",
        "additions",
        "deletions",
        "author",
        "repoArchived",
    )

    def update_pr_state(self, name, number, state):
        if state not in ("OPEN", "CLOSED", "MERGED"):
            return False
        updated = False
        with self.lock:
            page = self.pages.get(name)
            if isinstance(page, dict):
                prs = page.get("prs")
                if isinstance(prs, list):
                    new_prs = []
                    for pr in prs:
                        if isinstance(pr, dict) and pr.get("number") == number and pr.get("state") != state:
                            pr = {**pr, "state": state}
                            updated = True
                        new_prs.append(pr)
                    if updated:
                        self.pages[name] = {**page, "prs": new_prs}
        return updated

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
                    raw_local = self.local_entries(name)
                    local = {
                        slug: {k: info[k] for k in _PUBLIC_LOCAL_KEYS if k in info}
                        for slug, info in raw_local.items()
                    }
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

    def has_local_review(self, name, kind, key):
        if name not in self.repos:
            return False
        if kind == "local":
            return bool(SLUG_RE.fullmatch(key) and (self.stores[name] / f"{key}.sqlite3").is_file())
        if kind != "pr" or not PR_KEY_RE.fullmatch(key):
            return False
        number = int(key)
        with self.lock:
            cached_slug = self._pr_slugs.get((name, number))
        if cached_slug:
            entry = self._read_single_local(name, cached_slug)
            if entry and entry.get("pr") == number:
                return True
        existing = self.local_entries(name)
        return pick_pr_slug(number, existing) is not None

    def open_review(self, name, kind, key):
        if name not in self.repos:
            raise LookupError
        number = int(key) if kind == "pr" and PR_KEY_RE.fullmatch(key) else None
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
            bound = pick_pr_slug(number, existing, allow_new=False)
            if not bound and not any(x["number"] == number for x in self.pages.get(name, {}).get("prs", [])):
                raise LookupError
            slug = bound or pick_pr_slug(number, existing, allow_new=True)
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


def _review_url(base_url, repo_name, kind, key):
    if kind == "pr":
        return f"{base_url}/r/{repo_name}/pr/{key}/"
    return f"{base_url}/r/{repo_name}/local/{quote(str(key), safe='')}/"


def cli_inbox(hub, *, base_url, awaiting=None):
    items = []
    for name, repo_path in hub.repos.items():
        for slug, info in hub.local_entries(name).items():
            if info["notes"] <= 0:
                continue
            if awaiting == "agent" and info["awaiting_agent"] <= 0:
                continue
            if awaiting == "human" and info["awaiting_human"] <= 0:
                continue
            kind = "pr" if info["pr"] else "local"
            key = info["pr"] if info["pr"] else slug
            items.append(
                {
                    "repo": name,
                    "repo_path": str(repo_path),
                    "kind": kind,
                    "slug": slug,
                    "pr": info["pr"],
                    "title": info["title"],
                    "url": _review_url(base_url, name, kind, key),
                    "awaiting_agent": info["awaiting_agent"],
                    "awaiting_human": info["awaiting_human"],
                    "notes": info["notes"],
                    "topics": info["topics"],
                    "reviewed_files": info["reviewed_files"],
                    "total_files": info["total_files"],
                    "updated_at": info["updated_at"],
                }
            )
    items.sort(key=lambda x: (x["updated_at"], x["notes"], x["repo"], x["slug"]), reverse=True)
    return items


def cli_list(hub, *, base_url):
    result = []
    for name, repo_path in hub.repos.items():
        local_map = hub.local_entries(name)
        pr_nums = sorted({info["pr"] for info in local_map.values() if info.get("pr")})
        by_pr = {}
        for num in pr_nums:
            slug = pick_pr_slug(num, local_map)
            if slug is not None:
                by_pr[num] = (slug, local_map[slug])
        standalone = [(slug, info) for slug, info in local_map.items() if not info.get("pr")]
        cached_prs = hub.pages.get(name, {}).get("prs", [])
        pages_by_num = {pr["number"]: pr for pr in cached_prs if "number" in pr}
        prs = []
        seen_prs = set()
        for pr in cached_prs:
            if pr.get("state") != "OPEN":
                continue
            num = pr["number"]
            seen_prs.add(num)
            bound = by_pr.get(num)
            loc_slug, loc_info = bound if bound else (None, {})
            prs.append(
                {
                    "number": num,
                    "state": "OPEN",
                    "title": pr.get("title") or loc_info.get("title") or f"#{num}",
                    "isDraft": bool(pr.get("isDraft")),
                    "author": pr.get("author") or "",
                    "updatedAt": pr.get("updatedAt") or "",
                    "slug": loc_slug,
                    "url": _review_url(base_url, name, "pr", num),
                    "notes": loc_info.get("notes", 0),
                    "awaiting_agent": loc_info.get("awaiting_agent", 0),
                    "awaiting_human": loc_info.get("awaiting_human", 0),
                    "topics": loc_info.get("topics", 0),
                    "reviewed_files": loc_info.get("reviewed_files", 0),
                    "total_files": loc_info.get("total_files", 0),
                }
            )
        for num, (loc_slug, loc_info) in sorted(by_pr.items()):
            if num in seen_prs:
                continue
            page_pr = pages_by_num.get(num)
            pr_state = (page_pr.get("state") if page_pr else None) or loc_info.get("pr_state")
            if pr_state and pr_state != "OPEN":
                continue
            prs.append(
                {
                    "number": num,
                    "state": pr_state or "UNKNOWN",
                    "title": loc_info["title"],
                    "isDraft": False,
                    "author": "",
                    "updatedAt": "",
                    "slug": loc_slug,
                    "url": _review_url(base_url, name, "pr", num),
                    "notes": loc_info["notes"],
                    "awaiting_agent": loc_info["awaiting_agent"],
                    "awaiting_human": loc_info["awaiting_human"],
                    "topics": loc_info["topics"],
                    "reviewed_files": loc_info["reviewed_files"],
                    "total_files": loc_info["total_files"],
                }
            )
        local_list = [
            {
                "slug": slug,
                "title": info["title"],
                "url": _review_url(base_url, name, "local", slug),
                "notes": info["notes"],
                "awaiting_agent": info["awaiting_agent"],
                "awaiting_human": info["awaiting_human"],
                "topics": info["topics"],
                "reviewed_files": info["reviewed_files"],
                "total_files": info["total_files"],
                "updated_at": info["updated_at"],
            }
            for slug, info in sorted(standalone, key=lambda pair: (-pair[1]["updated_at"], pair[0]))
        ]
        result.append(
            {
                "repo": name,
                "repo_path": str(repo_path),
                "prs": prs,
                "local": local_list,
            }
        )
    return result


class Dashboard(Handler):
    def dispatch(self, path, query):
        hub = self.server.hub
        if path == "/" and self.command == "GET":
            hub.refresh()
            html = (ASSETS / "hub.html").read_text(encoding="utf-8")
            if "<!--BOOT-->" in html:
                boot = json.dumps(hub.snapshot("open", slim=True), separators=(",", ":")).replace("<", "\\u003c")
                html = html.replace("<!--BOOT-->", f'<script id="boot" type="application/json">{boot}</script>', 1)
                return self.respond(html.encode("utf-8"), 200, "text/html; charset=utf-8", etag=False)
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
        decoded = unquote(path)
        bare = re.fullmatch(r"/r/([\w.-]+/[\w.-]+)/(pr|local)/([\w.-]+)", decoded)
        if bare and self.command == "GET":
            location = path + "/" + (f"?{query}" if query else "")
            self.send_response(301)
            self.send_header("Location", location)
            self.send_header("Content-Length", "0")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            return
        match = re.fullmatch(r"/r/([\w.-]+/[\w.-]+)/(pr|local)/([\w.-]+)(/.*)", decoded)
        if not match:
            return self.send_error(404)
        name, kind, key, tail = match.groups()
        if tail == "/" and self.command == "GET":
            if name not in hub.repos:
                return self.send_error(404, "未找到这份审阅")
            if kind == "local" and not hub.has_local_review(name, kind, key):
                return self.send_error(404, "未找到这份审阅")
            if kind == "pr" and not PR_KEY_RE.fullmatch(key):
                return self.send_error(404, "未找到这份审阅")
            return self.asset("index.html")
        if tail == "/api/state" and self.command == "GET" and parse_qs(query).get("prefetch") == ["1"]:
            if name not in hub.repos:
                return self.send_error(404, "未找到这份审阅")
            if kind == "pr" and not PR_KEY_RE.fullmatch(key):
                return self.send_error(404, "未找到这份审阅")
            if not hub.has_local_review(name, kind, key):
                if kind == "local":
                    return self.send_error(404, "未找到这份审阅")
                self.send_response(204)
                self.send_header("Content-Length", "0")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                return
        try:
            review = hub.open_review(name, kind, key)
        except LookupError:
            return self.send_error(404, "未找到这份审阅")
        on_post = None
        if (
            self.command == "POST"
            and kind == "pr"
            and PR_KEY_RE.fullmatch(key)
            and tail in ("/api/pr/merge", "/api/pr/close", "/api/pr/reopen")
        ):
            pr_number = int(key)

            def on_post(result):
                pr_meta = result.get("pr_meta") if isinstance(result, dict) else None
                new_state = pr_meta.get("state") if isinstance(pr_meta, dict) else None
                if new_state:
                    hub.update_pr_state(name, pr_number, new_state)
                    hub.refresh(True)

        return self.panel(review, tail, query, on_post=on_post)


def main():
    parser = argparse.ArgumentParser(description="在本机查看多个仓库的 GitHub PR")
    parser.add_argument("--root", type=Path, default=Path.home() / "dev")
    parser.add_argument("--cache", type=Path, default=Path.home() / ".cache/show-me-change")
    parser.add_argument("--port", type=int, default=42739)
    parser.add_argument("--host", choices=["127.0.0.1", "0.0.0.0"], default="127.0.0.1")
    parser.add_argument("--interval", type=int, default=180)
    parser.add_argument("--cert", type=Path, help="HTTPS 证书链文件")
    parser.add_argument("--key", type=Path, help="HTTPS 私钥文件")
    sub = parser.add_subparsers(dest="command")
    inbox_cmd = sub.add_parser("inbox", help="跨仓库列出有未解决批注/待复核的审阅")
    inbox_cmd.add_argument("--awaiting", choices=["agent", "human"])
    inbox_cmd.add_argument("--root", type=Path, default=argparse.SUPPRESS)
    inbox_cmd.add_argument("--cache", type=Path, default=argparse.SUPPRESS)
    inbox_cmd.add_argument("--port", type=int, default=argparse.SUPPRESS)
    list_cmd = sub.add_parser("list", help="跨仓库列出全部仓库的 OPEN PR 与本地审阅摘要")
    list_cmd.add_argument("--root", type=Path, default=argparse.SUPPRESS)
    list_cmd.add_argument("--cache", type=Path, default=argparse.SUPPRESS)
    list_cmd.add_argument("--port", type=int, default=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.command in ("inbox", "list"):
        repos = discover(args.root)
        hub = Hub(repos, args.cache, args.interval, readonly=True) if repos else None
        base_url = f"http://127.0.0.1:{args.port}"
        if hub is None:
            print("[]")
            return
        payload = (
            cli_inbox(hub, base_url=base_url, awaiting=args.awaiting)
            if args.command == "inbox"
            else cli_list(hub, base_url=base_url)
        )
        print(json.dumps(payload, ensure_ascii=False))
        return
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
