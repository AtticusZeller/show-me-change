#!/usr/bin/env python3
import argparse
import gzip
import json
import os
import re
import ssl
import struct
import subprocess
import sys
import zlib
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from hashlib import sha256
from http.server import ThreadingHTTPServer
from pathlib import Path
from threading import Event, Lock, Thread
from time import time
from urllib.parse import parse_qs, unquote

from github_sync import Repository, repositories, sync, sync_open
from review import (
    ASSETS,
    ERRORS,
    SLUG_RE,
    Handler,
    Review,
    db_stamp,
    pick_pr_slug,
    read_review_summary,
    run,
)


def _origin_slug(repo_dir: Path):
    command = ["git", "-C", str(repo_dir), "remote", "get-url", "origin"]
    url = subprocess.run(command, check=False, capture_output=True, text=True, timeout=10).stdout.strip()
    match = re.fullmatch(
        r"(?:https://github\.com/|(?:ssh://)?git@github\.com[:/])([\w.-]+/[\w.-]+?)(?:\.git)?", url
    )
    return (match[1].lower(), repo_dir.resolve()) if match else None


def local_checkouts(roots):
    candidates = [git.parent for root in roots for git in sorted(root.glob("*/.git"))]
    if not candidates:
        return {}
    repos = {}
    workers = min(8, len(candidates))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for found in pool.map(_origin_slug, candidates):
            if found is not None:
                repos.setdefault(found[0], found[1])
    return repos


PR_KEY_RE = re.compile(r"[1-9][0-9]{0,9}")
_PR_SLUG_RE = re.compile(r"(?:github-)?pr-([1-9][0-9]{0,9})")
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
_SHELL_CACHE_LOCK = Lock()
_SHELL_CACHE = None

_GZIP_HDR = b"\x1f\x8b\x08\x00\x00\x00\x00\x00\x00\xff"


def _gf2_mat_vec(mat, vec):
    acc = 0
    i = 0
    while vec:
        if vec & 1:
            acc ^= mat[i]
        vec >>= 1
        i += 1
    return acc


def _gf2_mat_sq(mat):
    return [_gf2_mat_vec(mat, row) for row in mat]


def _crc32_shift_matrix(nbytes):
    odd = [0xEDB88320] + [1 << i for i in range(31)]
    odd = _gf2_mat_sq(_gf2_mat_sq(odd))
    res = [1 << i for i in range(32)]
    n = nbytes
    while n > 0:
        even = _gf2_mat_sq(odd)
        if n & 1:
            res = [_gf2_mat_vec(even, row) for row in res]
        n >>= 1
        if n == 0:
            break
        odd = _gf2_mat_sq(even)
        if n & 1:
            res = [_gf2_mat_vec(odd, row) for row in res]
        n >>= 1
    return res


def _shell_parts():
    global _SHELL_CACHE
    path = ASSETS / "index.html"
    st = path.stat()
    key = (path, st.st_mtime_ns, st.st_size)
    cached = _SHELL_CACHE
    if cached is not None and cached[0] == key:
        return cached[1:]
    with _SHELL_CACHE_LOCK:
        cached = _SHELL_CACHE
        if cached is not None and cached[0] == key:
            return cached[1:]
        raw = path.read_bytes()
        pre, sep, suf = raw.partition(b"<!--HUB_BOOT-->")
        if not sep:
            raise RuntimeError("Missing <!--HUB_BOOT--> marker in assets/index.html")
        c_pre = zlib.compressobj(6, zlib.DEFLATED, -15)
        pre_def = c_pre.compress(pre) + c_pre.flush(zlib.Z_FULL_FLUSH)
        c_suf = zlib.compressobj(6, zlib.DEFLATED, -15)
        suf_def = c_suf.compress(suf) + c_suf.flush(zlib.Z_FINISH)
        parts = (
            pre,
            suf,
            pre_def,
            suf_def,
            zlib.crc32(pre) & 0xFFFFFFFF,
            zlib.crc32(suf) & 0xFFFFFFFF,
            _crc32_shift_matrix(len(suf)),
        )
        _SHELL_CACHE = (key, *parts)
        return parts


def _cache_valid(cached, stamp):
    return bool(stamp is not None and cached and cached[0] == stamp)


def storage_key(repo: Repository):
    return sha256(f"{repo.viewer_id}:{repo.id}".encode()).hexdigest()


_INVENTORY_CACHE_FILE = "_inventory.json"


def _valid_cached_open_prs(open_prs) -> bool:
    if open_prs is None:
        return True
    if not isinstance(open_prs, list):
        return False
    return all(
        isinstance(pr, dict)
        and type(pr.get("number")) is int
        and pr.get("state") in ("OPEN", "CLOSED", "MERGED")
        for pr in open_prs
    )


def _load_cached_inventory(cache_dir: Path) -> dict[str, Repository] | None:
    path = cache_dir / _INVENTORY_CACHE_FILE
    if not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict) or raw.get("version") != 1:
            return None
        repos_raw = raw.get("repositories")
        if not isinstance(repos_raw, dict):
            return None
        result = {}
        for name, item in repos_raw.items():
            if not isinstance(name, str) or not name or not isinstance(item, dict):
                return None
            viewer_id = item.get("viewer_id")
            repo_id = item.get("id")
            pull_count = item.get("pull_count")
            archived = item.get("archived", False)
            latest = item.get("latest", "")
            open_prs = item.get("open_prs")
            more_open = item.get("more_open", False)
            pushed_at = item.get("pushed_at", "")
            if (
                not isinstance(viewer_id, str)
                or not viewer_id
                or not isinstance(repo_id, str)
                or not repo_id
                or type(pull_count) is not int
                or pull_count < 0
                or not isinstance(archived, bool)
                or not isinstance(latest, str)
                or not isinstance(more_open, bool)
                or not isinstance(pushed_at, str)
                or not _valid_cached_open_prs(open_prs)
            ):
                return None
            result[name] = Repository(
                viewer_id=viewer_id,
                id=repo_id,
                pull_count=pull_count,
                archived=archived,
                latest=latest,
                open_prs=open_prs,
                more_open=more_open,
                pushed_at=pushed_at,
            )
        return result
    except (OSError, ValueError, TypeError, KeyError):
        return None


def _save_cached_inventory(cache_dir: Path, inventory: dict[str, Repository]) -> None:
    try:
        cache_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        payload = {
            "version": 1,
            "repositories": {
                name: {
                    "viewer_id": repo.viewer_id,
                    "id": repo.id,
                    "pull_count": repo.pull_count,
                    "archived": repo.archived,
                    "latest": repo.latest,
                    "open_prs": repo.open_prs,
                    "more_open": repo.more_open,
                    "pushed_at": repo.pushed_at,
                }
                for name, repo in inventory.items()
            },
        }
        path = cache_dir / _INVENTORY_CACHE_FILE
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")
        tmp.replace(path)
    except OSError:
        pass


@dataclass(frozen=True)
class Checkout:
    key: str
    path: Path
    common: Path
    managed: bool = False

    @classmethod
    def local(cls, key, repo):
        common, top = run(
            repo, "git", "rev-parse", "--path-format=absolute", "--git-common-dir", "--show-toplevel"
        ).splitlines()[:2]
        return cls(key, Path(top), Path(common))

    @property
    def store(self):
        return self.common / "show-me-change"

    def prepare(self):
        if self.managed and not (self.common / "HEAD").exists():
            self.path.mkdir(mode=0o700, parents=True, exist_ok=True)
            run(self.path, "git", "init", "-q")


class Hub:
    def __init__(self, repos, directory, *, readonly=False, inventory=None, open_only=False):
        self.repos = repos
        self.directory = directory
        if not readonly:
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.readonly = readonly
        self.discovery_failed = False
        self.lock = Lock()
        self._snap_lock = Lock()
        self._snap_cache = {}
        self._shell_cache = None
        self.reviews = {}
        self.pages = {}
        self._local_cache = {}
        self._pr_slugs = {}
        self.pending = None
        self.failed = set()
        for name in repos:
            repo = inventory[name] if inventory else None
            if open_only and repo.complete_open:
                self.pages[name] = {"prs": repo.open_prs}
                continue
            path = self.cache_path(name)
            if path.exists():
                try:
                    self.pages[name] = json.loads(path.read_text())
                except json.JSONDecodeError:
                    pass
            if repo and (readonly or not self.has_author_types(name, repo)):
                self.merge_open(name, repo)
        if not readonly and any(
            p.get("state") == "OPEN" and not p.get("repoArchived")
            for page in self.pages.values()
            for p in page.get("prs", ())
        ):
            Thread(target=self._warm_open_locals, daemon=True).start()

    def adopt_caches(self, previous):
        with previous.lock:
            prev_repos = dict(previous.repos)
            prev_reviews = dict(previous.reviews)
            prev_locals = {k: dict(v) for k, v in previous._local_cache.items()}
            prev_slugs = dict(previous._pr_slugs)
        with self.lock:
            for name, checkout in self.repos.items():
                old = prev_repos.get(name)
                if old == checkout:
                    if name in prev_locals:
                        self._local_cache[name] = prev_locals[name]
                    for (rname, slug), review in prev_reviews.items():
                        if rname == name:
                            self.reviews[(rname, slug)] = review
                    for (rname, num), slug in prev_slugs.items():
                        if rname == name:
                            self._pr_slugs[(rname, num)] = slug

    def _warm_open_locals(self):
        try:
            _shell_parts()
        except ERRORS:
            pass
        with self.lock:
            pages = dict(self.pages)
        for name in self.repos:
            open_nums = {
                p["number"]
                for p in pages.get(name, {}).get("prs", ())
                if p.get("state") == "OPEN" and not p.get("repoArchived") and "number" in p
            }
            if open_nums:
                try:
                    self.local_entries(name, pr_numbers=open_nums)
                except ERRORS:
                    pass
        try:
            self.snapshot_response("history", slim=True)
        except ERRORS:
            pass

    def has_author_types(self, name, repo):
        cached = self.pages.get(name, {}).get("prs", ())
        return len(cached) >= repo.pull_count and all("isBot" in pr for pr in cached)

    def merge_open(self, name, repo):
        if not repo.open_prs:
            return
        cached = self.pages.get(name, {}).get("prs", ())
        rows = {pr["number"]: pr for pr in cached}
        for pr in repo.open_prs:
            number = pr["number"]
            rows[number] = {**rows.get(number, {}), **pr}
        self.pages[name] = {"prs": list(rows.values())}

    def cache_path(self, name):
        return self.directory / f"{self.repos[name].key}.json"

    def fetch(self, inventory, manual=False):
        def pull(name):
            try:
                with self.lock:
                    prior = self.pages.get(name, {})
                    was_failed = name in self.failed
                repo = inventory[name]
                count = repo.pull_count
                if not prior.get("prs") and not count:
                    return
                previous = prior.get("prs") if "updated" in prior else None
                if (
                    previous
                    and not manual
                    and not was_failed
                    and repo.unchanged(previous, prior.get("pushedAt", ""))
                ):
                    return
                if (manual and was_failed) or (previous and len(previous) > count):
                    previous = None
                if not count:
                    prs = []
                elif previous and not manual and not was_failed and repo.open_only_refreshable(previous):
                    prs = sync_open(name, previous)
                else:
                    prs = sync(name, previous)
                    if (
                        previous
                        and repo.pushed_at
                        and prior.get("pushedAt")
                        and prior.get("pushedAt") != repo.pushed_at
                        and repo.open_prs
                    ):
                        prs = sync_open(name, prs)
                page = {"prs": prs, "updated": int(time()), "pushedAt": repo.pushed_at}
                if not self.readonly:
                    path = self.cache_path(name)
                    tmp = path.with_suffix(".tmp")
                    tmp.write_text(json.dumps(page))
                    tmp.replace(path)
                with self.lock:
                    self.pages[name] = page
                    self.failed.discard(name)
            except (RuntimeError, OSError, ValueError, TypeError):
                with self.lock:
                    self.merge_open(name, inventory[name])
                    self.failed.add(name)
                print("Sync failed:", name, file=sys.stderr, flush=True)
            finally:
                if self.pending is not None:
                    self.pending[name].set()

        def priority(name):
            opened = inventory[name].open_prs or ()
            if any(not pr.get("isBot") for pr in opened):
                return 0
            return 1 if opened else 2

        ordered = sorted(inventory, key=priority)
        workers = min(6, max(1, len(ordered)))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            list(pool.map(pull, ordered))

    def _read_single_local(self, name, slug):
        file = self.repos[name].store / f"{slug}.sqlite3"
        stamp = db_stamp(file)
        with self.lock:
            cache = self._local_cache.setdefault(name, {})
            cached = cache.get(slug)
        if _cache_valid(cached, stamp):
            return cached[1]
        if not file.is_file():
            with self.lock:
                self._local_cache.setdefault(name, {}).pop(slug, None)
            return None
        entry = read_review_summary(file, fallback_repo=str(self.repos[name].path))
        if entry is None:
            return None
        if stamp is not None:
            with self.lock:
                self._local_cache.setdefault(name, {})[slug] = (stamp, entry)
        return entry

    def _local_entries_with_sig(self, name, *, pr_numbers=None):
        if pr_numbers is not None and not pr_numbers:
            return {}, ()
        directory = self.repos[name].store
        try:
            with os.scandir(directory) as it:
                items = list(it)
        except FileNotFoundError:
            with self.lock:
                self._local_cache.pop(name, None)
            return {}, ()
        wals = set()
        db_files = []
        all_slugs = set()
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
                    all_slugs.add(slug)
                    if pr_numbers is not None:
                        pr_match = _PR_SLUG_RE.fullmatch(slug)
                        if pr_match and int(pr_match.group(1)) not in pr_numbers:
                            continue
                    db_files.append((slug, Path(entry.path), fname))
        db_files.sort(key=lambda item: item[0])
        with self.lock:
            prev = dict(self._local_cache.get(name, {}))
        fallback_repo = str(self.repos[name].path)
        updates = {}
        result = {}
        sig_parts = []
        for slug, file, fname in db_files:
            has_wal = fname in wals
            stamp = db_stamp(file, has_wal=has_wal)
            cached = prev.get(slug)
            if _cache_valid(cached, stamp):
                updates[slug] = cached
                info = cached[1]
            else:
                info = read_review_summary(file, fallback_repo=fallback_repo)
                if info is not None and stamp is not None:
                    updates[slug] = (stamp, info)
            if info is not None and (pr_numbers is None or info.get("pr") in pr_numbers):
                result[slug] = info
                sig_parts.append(
                    (slug, stamp) if stamp is not None else (slug, tuple(info.get(k) for k in _PUBLIC_LOCAL_KEYS))
                )
        with self.lock:
            if pr_numbers is None:
                self._local_cache[name] = updates
            else:
                merged = {s: v for s, v in self._local_cache.get(name, {}).items() if s in all_slugs}
                merged.update(updates)
                self._local_cache[name] = merged
        return result, tuple(sig_parts)

    def local_entries(self, name, *, pr_numbers=None):
        return self._local_entries_with_sig(name, pr_numbers=pr_numbers)[0]

    _SLIM_KEYS = (
        "number",
        "title",
        "state",
        "isDraft",
        "updatedAt",
        "additions",
        "deletions",
        "changedFiles",
        "author",
        "isBot",
        "repoArchived",
        "baseRefName",
        "headRefName",
        "isCrossRepository",
        "mergeable",
        "mergeStateStatus",
        "reviewDecision",
    )
    _SYNC_META_KEYS = (
        "isDraft",
        "baseRefName",
        "headRefName",
        "isCrossRepository",
        "mergeable",
        "mergeStateStatus",
        "reviewDecision",
    )
    _NULLABLE_SYNC_META_KEYS = frozenset({"reviewDecision"})

    def update_pr_state(self, name, number, state, *, pr_meta=None):
        if state not in ("OPEN", "CLOSED", "MERGED"):
            return False
        patch = {"state": state}
        if isinstance(pr_meta, dict):
            for key in self._SYNC_META_KEYS:
                if key in pr_meta and (pr_meta[key] is not None or key in self._NULLABLE_SYNC_META_KEYS):
                    patch[key] = pr_meta[key]
        updated = False
        with self.lock:
            page = self.pages.get(name)
            if isinstance(page, dict):
                prs = page.get("prs")
                if isinstance(prs, list):
                    new_prs = []
                    for pr in prs:
                        if (
                            isinstance(pr, dict)
                            and pr.get("number") == number
                            and any(pr.get(k) != v for k, v in patch.items())
                        ):
                            pr = {**pr, **patch}
                            updated = True
                        new_prs.append(pr)
                    if updated:
                        self.pages[name] = {**page, "prs": new_prs}
        return updated

    def _build_snapshot(self, scope, slim, pages, failed, busy, discovery_failed, local_by_repo=None):
        entries = []
        for name in self.repos:
            page = pages.get(name, {})
            raw_prs = page.get("prs", [])
            merged_count = 0
            closed_count = 0
            history_count = 0
            prs = []
            open_nums = set()
            for p in raw_prs:
                st = p.get("state")
                if st == "MERGED":
                    merged_count += 1
                elif st == "CLOSED":
                    closed_count += 1
                is_history = st != "OPEN" or bool(p.get("repoArchived"))
                if is_history:
                    history_count += 1
                if scope == "open":
                    if is_history:
                        continue
                    if "number" in p:
                        open_nums.add(p["number"])
                elif scope == "history" and not is_history:
                    continue
                prs.append({k: p[k] for k in self._SLIM_KEYS if k in p} if slim else p)
            if scope == "history" or (scope == "open" and not open_nums):
                local = {}
            elif local_by_repo is not None:
                raw_local = local_by_repo.get(name, {})
                local = {
                    slug: {k: info[k] for k in _PUBLIC_LOCAL_KEYS if k in info}
                    for slug, info in raw_local.items()
                    if info.get("pr") is not None
                }
            else:
                try:
                    raw_local = (
                        self.local_entries(name, pr_numbers=open_nums)
                        if scope == "open"
                        else self.local_entries(name)
                    )
                    local = {
                        slug: {k: info[k] for k in _PUBLIC_LOCAL_KEYS if k in info}
                        for slug, info in raw_local.items()
                        if info.get("pr") is not None
                    }
                except ERRORS:
                    local = {}
                    failed.add(name)
            entry = {
                "name": name,
                "reviewScope": self.repos[name].key,
                "failed": name in failed,
                "local": local,
                "prs": prs,
                "historyCount": history_count,
                "mergedCount": merged_count,
                "closedCount": closed_count,
            }
            if "updated" in page:
                entry["updated"] = page["updated"]
            entries.append(entry)
        return {"repositories": entries, "syncing": busy, "scope": scope, "discoveryFailed": discovery_failed}

    def snapshot(self, scope="all", *, slim=False):
        with self.lock:
            pages = dict(self.pages)
            failed = set(self.failed)
            busy = self.pending is not None
            discovery_failed = self.discovery_failed
        return self._build_snapshot(scope, slim, pages, failed, busy, discovery_failed)

    def snapshot_response(self, scope="all", *, slim=False):
        with self.lock:
            pages = dict(self.pages)
            failed = set(self.failed)
            busy = self.pending is not None
            discovery_failed = self.discovery_failed
        pages_sig = tuple(
            (name, id(page), len(page.get("prs", ())), page.get("updated"))
            for name, page in pages.items()
        )
        local_by_repo = None
        if scope == "history":
            local_sig = ()
        else:
            local_by_repo = {}
            sig_parts = []
            for name in self.repos:
                page = pages.get(name, {})
                if scope == "open":
                    open_nums = {
                        p["number"]
                        for p in page.get("prs", ())
                        if p.get("state") == "OPEN" and not p.get("repoArchived") and "number" in p
                    }
                    if not open_nums:
                        continue
                else:
                    open_nums = None
                try:
                    raw_local, rsig = self._local_entries_with_sig(name, pr_numbers=open_nums)
                    if raw_local:
                        local_by_repo[name] = raw_local
                    if rsig:
                        sig_parts.append((name, rsig))
                except ERRORS:
                    failed.add(name)
            local_sig = tuple(sig_parts)
        cache_key = (pages_sig, frozenset(failed), busy, discovery_failed, local_sig)
        slot = (scope, slim)
        with self._snap_lock:
            cached = self._snap_cache.get(slot)
            if cached is not None and cached["key"] == cache_key:
                return cached["raw"], cached["gz"], cached["etag"], cached["safe"]
        payload = self._build_snapshot(
            scope, slim, pages, failed, busy, discovery_failed, local_by_repo=local_by_repo
        )
        raw = json.dumps(payload, separators=(",", ":")).encode()
        etag = f'"{sha256(raw).hexdigest()}"'
        gz = gzip.compress(raw, compresslevel=1) if len(raw) >= 1024 else None
        safe = raw.replace(b"<", b"\\u003c") if scope == "open" and slim else None
        with self._snap_lock:
            self._snap_cache[slot] = {
                "key": cache_key,
                "pages_ref": pages,
                "raw": raw,
                "gz": gz,
                "etag": etag,
                "safe": safe,
            }
        return raw, gz, etag, safe

    def has_local_review(self, name, key):
        if name not in self.repos or not PR_KEY_RE.fullmatch(key):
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

    def has_listed_pr(self, name, number):
        return any(pr["number"] == number for pr in self.pages.get(name, {}).get("prs", ()))

    def open_review(self, name, key):
        if name not in self.repos:
            raise LookupError("Repository not found")
        if not PR_KEY_RE.fullmatch(key):
            raise LookupError("Review not found")
        number = int(key)
        checkout = self.repos[name]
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
        if not bound and not self.has_listed_pr(name, number):
            raise LookupError("Review not found")
        slug = bound or pick_pr_slug(number, existing, allow_new=True)
        with self.lock:
            if (name, slug) not in self.reviews:
                checkout.prepare()
                self.reviews[name, slug] = Review(
                    checkout.path, slug, common_dir=checkout.common, toplevel=checkout.path
                )
            review = self.reviews[name, slug]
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
                raise ValueError("A local review with the same name already exists")
        with self.lock:
            self._pr_slugs[(name, number)] = slug
        return review


def _review_url(base_url, repo_name, pr_number):
    return f"{base_url}/r/{repo_name}/pr/{pr_number}/"


def cli_inbox(hub, *, base_url, awaiting=None, include_all=False, include_bots=False):
    items = []
    for name, checkout in hub.repos.items():
        cached_prs = hub.pages.get(name, {}).get("prs", [])
        pages_by_num = {pr["number"]: pr for pr in cached_prs if isinstance(pr, dict) and "number" in pr}
        for slug, info in hub.local_entries(name).items():
            pr_num = info.get("pr")
            if not pr_num or info["notes"] <= 0:
                continue
            page_pr = pages_by_num.get(pr_num)
            if not include_bots and (page_pr or {}).get("isBot", info.get("pr_bot")):
                continue
            raw_state = (page_pr.get("state") if page_pr else None) or info.get("pr_state")
            pr_state = raw_state or "UNKNOWN"
            repo_archived = bool(
                (page_pr.get("repoArchived") if page_pr else False)
                or info.get("pr_archived")
            )
            if not include_all and (repo_archived or (raw_state and raw_state != "OPEN")):
                continue
            if awaiting == "agent" and info["awaiting_agent"] <= 0:
                continue
            if awaiting == "human" and info["awaiting_human"] <= 0:
                continue
            items.append(
                {
                    "repo": name,
                    "repo_path": str(checkout.path) if checkout.path.is_dir() else None,
                    "kind": "pr",
                    "slug": slug,
                    "pr": pr_num,
                    "state": pr_state,
                    "repoArchived": repo_archived,
                    "title": info["title"],
                    "url": _review_url(base_url, name, pr_num),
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


def cli_list(hub, *, base_url, include_bots=False):
    result = []
    for name, checkout in hub.repos.items():
        active = [
            pr
            for pr in hub.pages.get(name, {}).get("prs", ())
            if pr.get("state") == "OPEN" and not pr.get("repoArchived") and (include_bots or not pr.get("isBot"))
        ]
        local_map = hub.local_entries(name, pr_numbers={pr["number"] for pr in active})
        prs = []
        for pr in active:
            num = pr["number"]
            loc_slug = pick_pr_slug(num, local_map)
            loc_info = local_map.get(loc_slug, {})
            if loc_info.get("pr_archived"):
                continue
            prs.append(
                {
                    "number": num,
                    "state": "OPEN",
                    "title": pr.get("title") or loc_info.get("title") or f"#{num}",
                    "isDraft": bool(pr.get("isDraft")),
                    "author": pr.get("author") or "",
                    "updatedAt": pr.get("updatedAt") or "",
                    "slug": loc_slug,
                    "url": _review_url(base_url, name, num),
                    "notes": loc_info.get("notes", 0),
                    "awaiting_agent": loc_info.get("awaiting_agent", 0),
                    "awaiting_human": loc_info.get("awaiting_human", 0),
                    "topics": loc_info.get("topics", 0),
                    "reviewed_files": loc_info.get("reviewed_files", 0),
                    "total_files": loc_info.get("total_files", 0),
                }
            )
        result.append(
            {
                "repo": name,
                "repo_path": str(checkout.path) if checkout.path.is_dir() else None,
                "prs": prs,
            }
        )
    return result


def account_hub(args, inventory, local):
    data = args.data.resolve()
    repos = {}
    local_tasks = []
    for name, repo in inventory.items():
        key = storage_key(repo)
        path = data / key
        managed = Checkout(key, path, path / ".git", managed=True)
        existing = local.get(name.lower())
        if existing and not any(managed.store.glob("*.sqlite3")):
            local_tasks.append((name, key, existing))
        else:
            repos[name] = managed
    if local_tasks:
        workers = min(8, len(local_tasks))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            resolved = list(pool.map(lambda item: (item[0], Checkout.local(item[1], item[2])), local_tasks))
        by_name = dict(resolved)
        repos = {name: by_name.get(name, repos.get(name)) for name in inventory}
    return Hub(repos, args.cache, readonly=bool(args.command), inventory=inventory, open_only=args.command == "list")


class HubServer(ThreadingHTTPServer):
    def __init__(self, args, local, inventory):
        self.args = args
        self.local = local
        self.hub = account_hub(args, inventory, local)
        self.sync_lock = Lock()
        self.next_sync = 0
        super().__init__((args.host, args.port), Dashboard)

    def refresh(self, manual=False, *, inventory=None):
        with self.sync_lock:
            if self.hub.pending is not None or time() < self.next_sync and not manual:
                return
            self.hub.pending = {name: Event() for name in self.hub.repos}
        Thread(target=self.fetch, args=(manual, inventory), daemon=True).start()

    def fetch(self, manual, inventory):
        pending = self.hub.pending
        try:
            if inventory is None:
                inventory = repositories()
                _save_cached_inventory(self.args.cache, inventory)
                current = {name: checkout.key for name, checkout in self.hub.repos.items()}
                incoming = {name: storage_key(repo) for name, repo in inventory.items()}
                if self.hub.discovery_failed or current != incoming:
                    hub = account_hub(self.args, inventory, self.local)
                    hub.adopt_caches(self.hub)
                    pending.update({name: Event() for name in hub.repos if name not in pending})
                    hub.pending = pending
                    self.hub = hub
            self.hub.fetch(inventory, manual)
        except ERRORS as exc:
            empty = Hub({}, self.args.cache, readonly=True)
            empty.discovery_failed = True
            empty.pending = pending
            self.hub = empty
            print(f"GitHub repository sync failed: {exc}", file=sys.stderr, flush=True)
        finally:
            with self.sync_lock:
                self.hub.pending = None
                for event in pending.values():
                    event.set()
                self.next_sync = time() + self.args.interval


class Dashboard(Handler):
    def _serve_shell(self, hub, active=None):
        pre_raw, suf_raw, pre_def, suf_def, pre_crc, suf_crc, suf_mat = _shell_parts()
        _, _, open_etag, open_safe = hub.snapshot_response("open", slim=True)
        use_gzip = self.accepts_gzip()
        if active is None:
            shell_key = (id(pre_raw), id(suf_raw), open_etag)
            with hub._snap_lock:
                cached = hub._shell_cache
            if cached is not None and cached[0] == shell_key:
                body = cached[1] if use_gzip else cached[2]
                return self.send_body(body, 200, "text/html; charset=utf-8", use_gzip)
            tag = (
                b'<script id="hubBoot" type="application/json">{"hub":true,"open":'
                + open_safe
                + b',"active":null}</script>'
            )
            c_tag = zlib.compressobj(1, zlib.DEFLATED, -15)
            tag_def = c_tag.compress(tag) + c_tag.flush(zlib.Z_FULL_FLUSH)
            crc = _gf2_mat_vec(suf_mat, zlib.crc32(tag, pre_crc) & 0xFFFFFFFF) ^ suf_crc
            isize = (len(pre_raw) + len(tag) + len(suf_raw)) & 0xFFFFFFFF
            gz_body = _GZIP_HDR + pre_def + tag_def + suf_def + struct.pack("<II", crc, isize)
            raw_body = pre_raw + tag + suf_raw
            with hub._snap_lock:
                hub._shell_cache = (shell_key, gz_body, raw_body, pre_raw, suf_raw)
            return self.send_body(gz_body if use_gzip else raw_body, 200, "text/html; charset=utf-8", use_gzip)
        active_bytes = json.dumps(active, separators=(",", ":")).replace("<", "\\u003c").encode()
        tag = (
            b'<script id="hubBoot" type="application/json">{"hub":true,"open":'
            + open_safe
            + b',"active":'
            + active_bytes
            + b"}</script>"
        )
        if use_gzip:
            c_tag = zlib.compressobj(1, zlib.DEFLATED, -15)
            tag_def = c_tag.compress(tag) + c_tag.flush(zlib.Z_FULL_FLUSH)
            crc = _gf2_mat_vec(suf_mat, zlib.crc32(tag, pre_crc) & 0xFFFFFFFF) ^ suf_crc
            isize = (len(pre_raw) + len(tag) + len(suf_raw)) & 0xFFFFFFFF
            body = _GZIP_HDR + pre_def + tag_def + suf_def + struct.pack("<II", crc, isize)
            return self.send_body(body, 200, "text/html; charset=utf-8", True)
        return self.send_body(pre_raw + tag + suf_raw, 200, "text/html; charset=utf-8", False)

    def dispatch(self, path, query):
        hub = self.server.hub
        if path == "/" and self.command == "GET":
            self.server.refresh()
            return self._serve_shell(hub, active=None)
        if path == "/api/pulls" and self.command == "GET":
            self.server.refresh()
            params = parse_qs(query)
            scope = params.get("scope", ["all"])[0]
            if scope not in ("all", "open", "history"):
                scope = "all"
            slim = params.get("slim") == ["1"] or scope in ("open", "history")
            raw, gz, tag, _ = hub.snapshot_response(scope, slim=slim)
            if self.headers.get("If-None-Match") == tag:
                self.send_response(304)
                self.send_header("ETag", tag)
                self.send_header("Vary", "Accept-Encoding")
                self.send_header("Cache-Control", "private, no-cache")
                self.end_headers()
                return
            use_gzip = gz is not None and self.accepts_gzip()
            return self.send_body(gz if use_gzip else raw, 200, "application/json", use_gzip, tag)
        if path == "/api/sync" and self.command == "POST":
            if (
                self.headers.get("Sec-Fetch-Site", "same-origin") != "same-origin"
                or self.headers.get_content_type() != "application/json"
            ):
                return self.send_error(403)
            size = int(self.headers.get("Content-Length", "0"))
            if size < 0 or size > 65536:
                return self.send_error(400, "Invalid content length")
            if size > 0:
                self.rfile.read(size)
            self._body_read = True
            self.server.refresh(True)
            return self.respond({"syncing": True})
        decoded = unquote(path)
        bare = re.fullmatch(r"/r/([\w.-]+/[\w.-]+)/pr/([\w.-]+)", decoded)
        if bare and self.command == "GET":
            location = path + "/" + (f"?{query}" if query else "")
            self.send_response(301)
            self.send_header("Location", location)
            self.send_header("Content-Length", "0")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            return
        match = re.fullmatch(r"/r/([\w.-]+/[\w.-]+)/pr/([\w.-]+)(/.*)", decoded)
        if not match:
            return self.send_error(404)
        name, key, tail = match.groups()
        if name not in hub.repos:
            return self.send_error(404, "Repository not found")
        if not PR_KEY_RE.fullmatch(key):
            return self.send_error(404, "Review not found")
        if tail == "/" and self.command == "GET":
            self.server.refresh()
            return self._serve_shell(hub, active={"repo": name, "number": int(key)})
        if (
            tail == "/api/state"
            and self.command == "GET"
            and parse_qs(query).get("prefetch") == ["1"]
            and not hub.has_local_review(name, key)
        ):
            self.send_response(204)
            self.send_header("Content-Length", "0")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            return
        pending = hub.pending
        if pending is not None and not hub.has_listed_pr(name, int(key)) and not hub.has_local_review(name, key):
            pending[name].wait()
            hub = self.server.hub
            if name not in hub.repos:
                return self.send_error(404, "Repository not found")
        scope = self.headers.get("X-Review-Scope")
        if scope is not None and scope != hub.repos[name].key:
            return self.send_error(409, "GitHub account or repository changed. Reload this page.")
        try:
            review = hub.open_review(name, key)
        except LookupError as exc:
            return self.send_error(404, str(exc) or "Review not found")
        on_post = None
        if self.command == "POST" and tail in ("/api/pr/merge", "/api/pr/close", "/api/pr/reopen"):
            pr_number = int(key)

            def on_post(result):
                pr_meta = result.get("pr_meta") if isinstance(result, dict) else None
                new_state = pr_meta.get("state") if isinstance(pr_meta, dict) else None
                if new_state:
                    hub.update_pr_state(name, pr_number, new_state, pr_meta=pr_meta)
                    self.server.refresh(True)

        return self.panel(review, tail, query, on_post=on_post)


def main():
    parser = argparse.ArgumentParser(description="在本机查看多个仓库的 GitHub PR")
    root_options = {
        "type": Path,
        "action": "append",
        "default": [],
        "metavar": "DIR",
        "help": "优先复用的本地检出目录，可重复指定，不限制 GitHub 仓库范围（默认 ~/dev）",
    }
    parser.add_argument("--root", **root_options)
    parser.add_argument(
        "--data", type=Path, default=Path.home() / ".local/share/show-me-change",
        help="未检出仓库的 Git 对象和本地审阅数据",
    )
    parser.add_argument("--cache", type=Path, default=Path.home() / ".cache/show-me-change")
    parser.add_argument("--port", type=int, default=42739)
    parser.add_argument("--host", choices=["127.0.0.1", "0.0.0.0"], default="127.0.0.1")
    parser.add_argument("--interval", type=int, default=180)
    parser.add_argument("--cert", type=Path, help="HTTPS 证书链文件")
    parser.add_argument("--key", type=Path, help="HTTPS 私钥文件")
    sub = parser.add_subparsers(dest="command")
    inbox_cmd = sub.add_parser("inbox", help="跨仓库列出有未解决批注/待复核的 GitHub PR 审阅")
    inbox_cmd.add_argument("--awaiting", choices=["agent", "human"])
    inbox_cmd.add_argument(
        "--all",
        dest="include_all",
        action="store_true",
        help="包含已合并、已关闭或归档仓库的 PR",
    )
    list_cmd = sub.add_parser("list", help="跨仓库列出全部仓库的 OPEN PR 审阅摘要")
    for cmd in (inbox_cmd, list_cmd):
        cmd.add_argument("--include-bots", action="store_true", help="包含 GitHub Bot 创建的 PR")
        cmd.add_argument("--root", dest="command_roots", **root_options)
        cmd.add_argument("--data", type=Path, default=argparse.SUPPRESS)
        cmd.add_argument("--cache", type=Path, default=argparse.SUPPRESS)
        cmd.add_argument("--port", type=int, default=argparse.SUPPRESS)
    args = parser.parse_args()
    if not args.command:
        if bool(args.cert) != bool(args.key):
            parser.error("请同时指定 --cert 和 --key")
        if args.interval < 30:
            parser.error("同步间隔至少为 30 秒")
    roots = args.root + args.command_roots if args.command else args.root
    local = local_checkouts(roots or [Path.home() / "dev"])
    if args.command:
        inventory = repositories()
        hub = account_hub(args, inventory, local)
        if args.command == "list":
            hub.fetch({name: repo for name, repo in inventory.items() if not repo.complete_open})
        else:
            hub.fetch({
                name: repo for name, repo in inventory.items()
                if hub.repos[name].store.is_dir() and not hub.has_author_types(name, repo)
            })
        base_url = f"http://127.0.0.1:{args.port}"
        payload = (
            cli_inbox(
                hub, base_url=base_url, awaiting=args.awaiting, include_all=args.include_all,
                include_bots=args.include_bots,
            )
            if args.command == "inbox"
            else cli_list(hub, base_url=base_url, include_bots=args.include_bots)
        )
        print(json.dumps(payload, ensure_ascii=False))
        return
    cached_inventory = _load_cached_inventory(args.cache)
    if cached_inventory is not None:
        inventory = cached_inventory
        boot_inventory = None
    else:
        inventory = repositories()
        _save_cached_inventory(args.cache, inventory)
        boot_inventory = inventory
    with HubServer(args, local, inventory) as server:
        if args.cert:
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(args.cert, args.key)
            server.socket = context.wrap_socket(server.socket, server_side=True)
        scheme = "https" if args.cert else "http"
        server.refresh(inventory=boot_inventory)
        print(f"{scheme}://127.0.0.1:{server.server_port}", flush=True)
        server.serve_forever()


if __name__ == "__main__":
    try:
        main()
    except ERRORS as exc:
        sys.exit(str(exc))
