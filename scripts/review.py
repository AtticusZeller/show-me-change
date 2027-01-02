#!/usr/bin/env python3
import argparse
import binascii
import gzip
import json
import re
import sqlite3
import ssl
import struct
import subprocess
import sys
import zlib
from collections import OrderedDict
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from functools import lru_cache
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from ipaddress import IPv4Address, IPv4Network
from itertools import takewhile
from pathlib import Path
from threading import Lock, Thread
from time import monotonic
from urllib.parse import parse_qs


def run_bytes(repo, *command):
    result = subprocess.run(command, cwd=repo, check=False, capture_output=True, timeout=60)
    if result.returncode:
        raise RuntimeError(result.stderr.decode(errors="replace").strip() or "命令失败")
    return result.stdout


def run(repo, *command):
    return run_bytes(repo, *command).decode(errors="replace")


_MERGE_BASE_LOCK = Lock()
_MERGE_BASE_CACHE = OrderedDict()


def db_stamp(path, *, has_wal=None):
    try:
        st = path.stat()
        if st.st_size < 28:
            return None
        if has_wal is None:
            wal = path.with_name(path.name + "-wal")
            has_wal = wal.exists() and wal.stat().st_size > 0
        if has_wal:
            return None
        with path.open("rb") as fh:
            hdr = fh.read(28)
        if len(hdr) < 28:
            return None
        return (st.st_ino, st.st_size, st.st_mtime_ns, hdr[24:28])
    except OSError:
        return None


def _batch_check(repo, queries):
    result = subprocess.run(
        ["git", "cat-file", "--batch-check=%(objectname) %(objecttype)"],
        input="".join(f"{q}\n" for q in queries).encode(),
        cwd=repo,
        check=False,
        capture_output=True,
        timeout=60,
    )
    if result.returncode:
        raise RuntimeError(result.stderr.decode(errors="replace").strip() or "命令失败")
    return result.stdout.decode(errors="replace").splitlines()


def _merge_base(repo, base, head):
    if base == head:
        return base
    key = (repo, base, head)
    with _MERGE_BASE_LOCK:
        cached = _MERGE_BASE_CACHE.get(key)
        if cached is not None:
            _MERGE_BASE_CACHE.move_to_end(key)
            return cached
    mb = run(repo, "git", "merge-base", base, head).strip()
    with _MERGE_BASE_LOCK:
        _MERGE_BASE_CACHE[key] = mb
        _MERGE_BASE_CACHE.move_to_end(key)
        while len(_MERGE_BASE_CACHE) > 512:
            _MERGE_BASE_CACHE.popitem(last=False)
    return mb


PR_VIEW_FIELDS = (
    "baseRefOid,headRefOid,title,url,body,state,isDraft,author,"
    "baseRefName,headRefName,isCrossRepository,mergeable,mergeStateStatus,reviewDecision"
)

DEFAULT_PR_META = {
    "state": None,
    "isDraft": None,
    "url": None,
    "author": None,
    "isBot": False,
    "baseRefName": None,
    "headRefName": None,
    "isCrossRepository": None,
    "mergeable": None,
    "mergeStateStatus": None,
    "reviewDecision": None,
    "isArchived": False,
    "viewerPermission": None,
}

ARCHIVED_REPO_ERROR = "Repository is archived (read-only)"
_ARCHIVED_ERROR_RE = re.compile(r"archived|read-only", re.IGNORECASE)
_PR_URL_REPO_RE = re.compile(
    r"^https://github\.com/([A-Za-z0-9][A-Za-z0-9._-]*/(?!\.{1,2}(?:/|$))[A-Za-z0-9._][A-Za-z0-9._-]*)/pull/[1-9][0-9]*(?:[/?#].*)?$"
)
_REPO_FLAGS_LOCK = Lock()
_REPO_FLAGS_CACHE = OrderedDict()
_REPO_FLAGS_TTL = 600.0


def _opt_str(value):
    return value if isinstance(value, str) and value else None


def _pr_github_slug(source, pr_meta=None):
    slug = _opt_str(source.get("github")) if isinstance(source, dict) else None
    if slug:
        return slug
    url = _opt_str(pr_meta.get("url")) if isinstance(pr_meta, dict) else None
    if url:
        match = _PR_URL_REPO_RE.match(url)
        if match:
            return match.group(1)
    return None


def _cached_repo_flags(repo, github_slug=None):
    key = (str(repo), github_slug or "")
    now = monotonic()
    with _REPO_FLAGS_LOCK:
        cached = _REPO_FLAGS_CACHE.get(key)
        if cached is not None and now < cached[0]:
            _REPO_FLAGS_CACHE.move_to_end(key)
            return dict(cached[1])
    return None


def _repo_flags(repo, github_slug=None):
    cached = _cached_repo_flags(repo, github_slug)
    if cached is not None:
        return cached
    key = (str(repo), github_slug or "")
    cmd = ["gh", "repo", "view"]
    if github_slug:
        cmd.append(github_slug)
    cmd.extend(["--json", "isArchived,viewerPermission"])
    flags = {}
    try:
        data = json.loads(run(repo, *cmd))
        if isinstance(data, dict):
            if isinstance(data.get("isArchived"), bool):
                flags["isArchived"] = data["isArchived"]
            perm = _opt_str(data.get("viewerPermission"))
            if perm is not None:
                flags["viewerPermission"] = perm
    except (OSError, RuntimeError, ValueError, TypeError, subprocess.TimeoutExpired):
        flags = {}
    with _REPO_FLAGS_LOCK:
        _REPO_FLAGS_CACHE[key] = (monotonic() + _REPO_FLAGS_TTL, dict(flags))
        _REPO_FLAGS_CACHE.move_to_end(key)
        while len(_REPO_FLAGS_CACHE) > 256:
            _REPO_FLAGS_CACHE.popitem(last=False)
    return flags


def _mark_repo_archived(repo, github_slug=None):
    expires = monotonic() + _REPO_FLAGS_TTL
    with _REPO_FLAGS_LOCK:
        for key in {(str(repo), github_slug or ""), (str(repo), "")}:
            cached = _REPO_FLAGS_CACHE.get(key)
            flags = dict(cached[1]) if cached is not None else {}
            flags["isArchived"] = True
            _REPO_FLAGS_CACHE[key] = (expires, flags)
            _REPO_FLAGS_CACHE.move_to_end(key)


def _extract_pr_info(pr, repo_flags=None):
    flags = repo_flags if isinstance(repo_flags, dict) else {}
    raw_author = pr.get("author")
    if isinstance(raw_author, dict):
        author = raw_author.get("login") or raw_author.get("name") or None
    elif isinstance(raw_author, str):
        author = raw_author or None
    else:
        author = None
    body = pr.get("body") if isinstance(pr.get("body"), str) else ""
    if isinstance(flags.get("isArchived"), bool):
        is_archived = flags["isArchived"]
    elif isinstance(pr.get("isArchived"), bool):
        is_archived = pr["isArchived"]
    else:
        is_archived = False
    viewer_permission = _opt_str(flags.get("viewerPermission")) or _opt_str(pr.get("viewerPermission"))
    meta = {
        "state": _opt_str(pr.get("state")),
        "isDraft": pr.get("isDraft") if isinstance(pr.get("isDraft"), bool) else None,
        "url": _opt_str(pr.get("url")),
        "author": author,
        "isBot": isinstance(raw_author, dict) and raw_author.get("is_bot") is True,
        "baseRefName": _opt_str(pr.get("baseRefName")),
        "headRefName": _opt_str(pr.get("headRefName")),
        "isCrossRepository": pr.get("isCrossRepository") if isinstance(pr.get("isCrossRepository"), bool) else None,
        "mergeable": _opt_str(pr.get("mergeable")),
        "mergeStateStatus": _opt_str(pr.get("mergeStateStatus")),
        "reviewDecision": _opt_str(pr.get("reviewDecision")),
        "isArchived": is_archived,
        "viewerPermission": viewer_permission,
    }
    return body, meta


def _resolve_local_refs(repo, base_ref, head_ref):
    refs = (base_ref, head_ref)
    if any("\n" in r or "\r" in r for r in refs):
        base, head = (
            run(repo, "git", "rev-parse", "--verify", "--end-of-options", ref + "^{commit}").strip()
            for ref in refs
        )
    else:
        lines = _batch_check(repo, (refs[0] + "^{commit}", refs[1] + "^{commit}"))
        if len(lines) != 2 or not all(line.endswith(" commit") for line in lines):
            raise RuntimeError("无效的提交引用")
        base, head = (line.split(" ", 1)[0] for line in lines)
    return _merge_base(repo, base, head), head


def resolve_local_range(repo, base_ref, head_ref):
    if not (repo and base_ref and head_ref and Path(repo).is_dir()):
        return None
    try:
        return _resolve_local_refs(repo, base_ref, head_ref)
    except ERRORS:
        return None


_PR_DIRECT_QUERY = """
query($owner: String!, $name: String!, $number: Int!) {
  repository(owner: $owner, name: $name) {
    isArchived
    viewerPermission
    pullRequest(number: $number) {
      number
      title
      url
      body
      state
      isDraft
      baseRefOid
      headRefOid
      baseRefName
      headRefName
      isCrossRepository
      mergeable
      mergeStateStatus
      reviewDecision
      author { __typename login }
    }
  }
}
""".strip()


def _direct_pr_and_flags(repo, slug, pr_number):
    if not slug or "/" not in slug:
        return None
    try:
        from github_sync import direct_graphql
    except ImportError:
        return None
    owner, name = slug.split("/", 1)
    try:
        data = direct_graphql(_PR_DIRECT_QUERY, {"owner": owner, "name": name, "number": int(pr_number)})
    except RuntimeError:
        return None
    if not isinstance(data, dict):
        return None
    repo_node = data.get("repository")
    if not isinstance(repo_node, dict):
        return None
    pr = repo_node.get("pullRequest")
    if not isinstance(pr, dict) or not pr.get("baseRefOid") or not pr.get("headRefOid"):
        return None
    raw_author = pr.get("author")
    if isinstance(raw_author, dict):
        pr = {
            **pr,
            "author": {
                "login": raw_author.get("login"),
                "is_bot": raw_author.get("__typename") == "Bot",
            },
        }
    flags = {}
    if isinstance(repo_node.get("isArchived"), bool):
        flags["isArchived"] = repo_node["isArchived"]
    perm = _opt_str(repo_node.get("viewerPermission"))
    if perm is not None:
        flags["viewerPermission"] = perm
    key = (str(repo), slug)
    with _REPO_FLAGS_LOCK:
        _REPO_FLAGS_CACHE[key] = (monotonic() + _REPO_FLAGS_TTL, dict(flags))
        _REPO_FLAGS_CACHE.move_to_end(key)
        while len(_REPO_FLAGS_CACHE) > 256:
            _REPO_FLAGS_CACHE.popitem(last=False)
    return pr, flags


def _start_repo_flags(repo, github_slug):
    cached = _cached_repo_flags(repo, github_slug)
    if cached is not None:
        return None, {"flags": cached}
    holder = {}

    def load():
        holder["flags"] = _repo_flags(repo, github_slug)

    worker = Thread(target=load, daemon=True)
    worker.start()
    return worker, holder


def _resolve_revisions(source):
    repo = source["repo"]
    if source["pr"]:
        known_slug = source.get("github") or None
        direct = _direct_pr_and_flags(repo, known_slug, source["pr"]) if known_slug else None
        if direct is not None:
            pr, repo_flags = direct
            base, head = pr["baseRefOid"], pr["headRefOid"]
            lines = _batch_check(repo, (base, head))
            missing = [sha for sha, line in zip((base, head), lines) if line.endswith(" missing")]
            if missing:
                url = pr["url"].rsplit("/pull/", 1)[0] + ".git"
                run(
                    repo,
                    "git",
                    "-c",
                    "credential.helper=",
                    "-c",
                    "credential.helper=!gh auth git-credential",
                    "fetch",
                    "--no-tags",
                    "--no-write-fetch-head",
                    "--no-recurse-submodules",
                    url,
                    *missing,
                )
            title = source["title"] or pr["title"]
            pr_body, pr_meta = _extract_pr_info(pr, repo_flags)
            return _merge_base(repo, base, head), head, title, pr_body, pr_meta
        flags_task = _start_repo_flags(repo, known_slug) if known_slug else None
        flags_slug = known_slug
        try:
            pr = json.loads(
                run(
                    repo,
                    "gh",
                    "pr",
                    "view",
                    str(source["pr"]),
                    *(["-R", known_slug] if known_slug else []),
                    "--json",
                    PR_VIEW_FIELDS,
                )
            )
            slug = _pr_github_slug(source, pr)
            if flags_task is None and slug:
                flags_task = _start_repo_flags(repo, slug)
                flags_slug = slug
            base, head = pr["baseRefOid"], pr["headRefOid"]
            lines = _batch_check(repo, (base, head))
            missing = [sha for sha, line in zip((base, head), lines) if line.endswith(" missing")]
            if missing:
                url = pr["url"].rsplit("/pull/", 1)[0] + ".git"
                run(
                    repo,
                    "git",
                    "-c",
                    "credential.helper=",
                    "-c",
                    "credential.helper=!gh auth git-credential",
                    "fetch",
                    "--no-tags",
                    "--no-write-fetch-head",
                    "--no-recurse-submodules",
                    url,
                    *missing,
                )
        finally:
            if flags_task is not None and flags_task[0] is not None:
                flags_task[0].join()
        title = source["title"] or pr["title"]
        if flags_task is not None and slug == flags_slug:
            repo_flags = flags_task[1].get("flags", {})
        else:
            repo_flags = _repo_flags(repo, slug)
        pr_body, pr_meta = _extract_pr_info(pr, repo_flags)
        return _merge_base(repo, base, head), head, title, pr_body, pr_meta
    base, head = _resolve_local_refs(repo, source["base"], source["head"])
    return base, head, source["title"], "", None


def revisions(source):
    return _resolve_revisions(source)[:3]


DIFF_OPTIONS = (
    "--no-renames",
    "--no-ext-diff",
    "--no-textconv",
    "--no-color",
    "--no-relative",
)
COMMIT_DIFF_OPTIONS = ("--diff-merges=first-parent", *DIFF_OPTIONS)


def parse_numstat(entries):
    stats = {}
    for entry in entries:
        adds, dels, path = entry.split("\t", 2)
        binary = adds == "-" or dels == "-"
        stats[path] = {
            "additions": 0 if binary else int(adds),
            "deletions": 0 if binary else int(dels),
            "binary": binary,
        }
    return stats


def diff_stats(repo, base, head):
    raw = run(repo, "git", "diff", *DIFF_OPTIONS, "--numstat", "-z", base, head, "--")
    return parse_numstat(entry for entry in raw.split("\0") if entry)


def history(repo, base, head, *, include_stats=False):
    raw = run(
        repo,
        "git",
        "log",
        "--reverse",
        "--topo-order",
        *COMMIT_DIFF_OPTIONS,
        "--no-show-signature",
        "--numstat" if include_stats else "--name-only",
        "-z",
        "--format=%x00%H%x00%an%x00%aI%x00%s",
        f"{base}..{head}",
        "--",
    )
    fields = iter(raw.split("\0"))
    next(fields)
    for sha in fields:
        author, date, subject = next(fields), next(fields), next(fields)
        entries = list(takewhile(bool, fields))
        if entries:
            entries[0] = entries[0].removeprefix("\n")
        commit = {"sha": sha, "subject": subject, "author": author, "date": date}
        if include_stats:
            stats = parse_numstat(entries)
            commit["files"] = list(stats)
            commit["stats"] = stats
        else:
            commit["files"] = entries
        yield commit


def text(value):
    return isinstance(value, str) and bool(value.strip())


def validate_scene_png(raw):
    if not raw.startswith(b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR") or len(raw) < 33:
        raise ValueError("场景图片需要 PNG 格式")
    if binascii.crc32(raw[12:29]) != struct.unpack_from(">I", raw, 29)[0]:
        raise ValueError("PNG 头校验失败")
    width, height, depth, color, compression, filtering, interlace = struct.unpack_from(">IIBBBBB", raw, 16)
    if not 0 < width * height <= 16000000:
        raise ValueError("场景图像素数必须在 1 到 1600 万之间")
    depths = {0: (1, 2, 4, 8, 16), 2: (8, 16), 3: (1, 2, 4, 8), 4: (8, 16), 6: (8, 16)}
    if depth not in depths.get(color, ()) or compression or filtering or interlace > 1:
        raise ValueError("无效的 PNG 头")
    channels = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}[color]
    offset = 33
    pixels = bytearray()
    palette = False
    while offset + 12 <= len(raw):
        size, kind = struct.unpack_from(">I4s", raw, offset)
        end = offset + 8 + size
        if (
            end + 4 > len(raw)
            or binascii.crc32(raw[offset + 4 : end]) != struct.unpack_from(">I", raw, end)[0]
        ):
            break
        offset = end + 4
        if kind == b"PLTE":
            palette = 0 < size <= 768 and size % 3 == 0
        elif kind == b"IDAT":
            pixels.extend(raw[end - size : end])
        elif kind == b"IEND":
            if size or offset != len(raw) or (color == 3 and not palette):
                break
            validate_scanlines(pixels, width, height, channels * depth, interlace)
            return
        elif kind[0] & 32 == 0:
            break
    raise ValueError("PNG 数据损坏或不完整")


def validate_scanlines(pixels, width, height, bits, interlace):
    adam7 = ((0, 0, 8, 8), (4, 0, 8, 8), (0, 4, 4, 8), (2, 0, 4, 4), (0, 2, 2, 4), (1, 0, 2, 2), (0, 1, 1, 2))
    decoder = zlib.decompressobj()
    try:
        for x, y, dx, dy in adam7 if interlace else ((0, 0, 1, 1),):
            columns, rows = len(range(x, width, dx)), len(range(y, height, dy))
            if not columns or not rows:
                continue
            stride = 1 + (columns * bits + 7) // 8
            remaining = rows * stride
            next_filter = 0
            while remaining:
                block = decoder.decompress(pixels, min(remaining, 1024 * 1024))
                if not block or any(value > 4 for value in block[next_filter::stride]):
                    raise ValueError("无效的 PNG 像素行")
                remaining -= len(block)
                next_filter = (next_filter - len(block)) % stride
                pixels = decoder.unconsumed_tail
        if decoder.decompress(pixels, 1) or not decoder.eof or decoder.unused_data:
            raise ValueError("PNG 像素数据长度错误")
    except zlib.error as exc:
        raise ValueError("PNG 像素数据无法解压") from exc


def read_scene_images(paths):
    images = {}
    for path in paths:
        if path.name in images or not path.is_file():
            raise ValueError(f"场景图片重名或不是文件：{path}")
        limit = 5 * 1024 * 1024
        with path.open("rb") as stream:
            raw = stream.read(limit + 1)
        if len(raw) > limit:
            raise ValueError("单张场景图不能超过 5 MiB")
        validate_scene_png(raw)
        images[path.name] = raw
    return images


def read_scene_image(path, digest):
    if not path.is_file():
        return None
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='scene_images'").fetchone():
            return None
        row = db.execute("SELECT png FROM scene_images WHERE digest=?", (digest,)).fetchone()
        return row[0] if row else None


@lru_cache(maxsize=4)
def cached_scene_image(path, digest, stamp):
    return read_scene_image(path, digest)


def scene_outline(scenes, images, head):
    if not isinstance(scenes, list) or not scenes:
        raise ValueError("scenes 需要非空数组")
    metadata, items, used = {}, [], set()
    titles = set()
    for scene in scenes:
        fields = {"id", "title", "context", "visual", "annotations", "outcome"}
        if not isinstance(scene, dict) or scene.keys() != fields or not all(
            text(scene[k]) for k in ("id", "title", "context", "outcome")
        ):
            raise ValueError("场景需要 id、title、context、visual、annotations 和 outcome")
        key, title = scene["id"], scene["title"]
        if key in metadata or title in titles:
            raise ValueError("场景 ID 和标题不能重复")
        titles.add(title)
        visual = scene["visual"]
        if (
            not isinstance(visual, dict)
            or visual.keys() != {"image", "alt"}
            or not text(visual["alt"])
            or not text(visual["image"])
            or visual["image"] not in images
        ):
            raise ValueError("visual 需要 alt 和通过 --image 提供的 PNG 文件名")
        name = visual["image"]
        used.add(name)
        metadata[key] = {
            "head": head,
            "context": scene["context"],
            "outcome": scene["outcome"],
            "visual": {"image": sha256(images[name]).hexdigest(), "alt": visual["alt"]},
        }
        pins = scene["annotations"]
        if not isinstance(pins, list) or not pins:
            raise ValueError("场景需要非空 annotations")
        for pin in pins:
            if (
                not isinstance(pin, dict)
                or pin.keys() != {"id", "label", "x", "y", "text", "commits", "files"}
                or not text(pin["label"])
                or not pin["files"]
                or not all(type(pin[k]) in (int, float) and 0 <= pin[k] <= 100 for k in ("x", "y"))
            ):
                raise ValueError("标注需要 id、label、text、commits、files 和百分比坐标 x、y (0–100)")
            items.append(dict(pin, group=title, scene=key))
    if used != images.keys():
        raise ValueError("--image 包含未使用的图片")
    return metadata, items


def update(state, payload, *, replace=False, expected_head=None, images=None):
    if not isinstance(payload, dict):
        raise TypeError("需要包含 head 和 items 或 scenes 的 JSON 对象")
    head = expected_head if expected_head is not None else payload.get("head")
    if head != state["head"]:
        raise ValueError("head 已变化，请重新读取 status")
    scenes = {}
    if "scenes" in payload:
        if not replace or payload.keys() - {"head", "scenes"}:
            raise ValueError("场景需要 --replace 并单独提交 head 和 scenes")
        scenes, items = scene_outline(payload["scenes"], images or {}, head)
        payload = {"items": items}
    elif images or (state.get("scenes") and not replace):
        raise ValueError("场景审阅请整体更新，使用 --replace 和 scenes")
    if payload.keys() - {"head", "items", "remove"}:
        raise ValueError("更新载荷包含不支持的顶层字段")
    raw_items = payload.get("items")
    raw_remove = payload.get("remove")
    if raw_items is None and raw_remove is None and not replace:
        raise TypeError("需要包含 head 和 items 或 scenes 的 JSON 对象")
    if raw_items is not None and not isinstance(raw_items, list):
        raise TypeError("items 必须为数组")
    if raw_remove is not None and (not isinstance(raw_remove, list) or not all(text(k) for k in raw_remove)):
        raise ValueError("remove 必须为非空字符串 ID 数组")
    files = {c["sha"]: c["files"] for c in state["commits"]}
    orig_items = {item["id"]: item for item in state["items"]}
    pending = {}
    required_keys = {"id", "group", "text", "commits", "files"}
    allowed_keys = required_keys | ({"scene", "x", "y", "label"} if scenes else {"section"})
    for item in raw_items or ():
        if (
            not isinstance(item, dict)
            or not required_keys <= item.keys() <= allowed_keys
            or not all(text(item[k]) for k in ("id", "group", "text"))
            or ("section" in item and not isinstance(item["section"], str))
            or not isinstance(item["commits"], list)
            or not item["commits"]
            or not all(text(c) and c in files for c in item["commits"])
            or not isinstance(item["files"], list)
        ):
            raise ValueError("条目字段错误或引用了范围外的提交")
        paths = {path for sha in item["commits"] for path in files[sha]}
        if not all(isinstance(path, str) and path in paths for path in item["files"]):
            raise ValueError("文件不属于所引用的提交")
        if item["id"] in pending:
            raise ValueError(f"条目 ID 重复：{item['id']}")
        normalized = dict(item)
        normalized.setdefault("section", "")
        pending[item["id"]] = normalized
    remove_ids = set(raw_remove or ())
    if replace:
        state["scenes"] = scenes
        state["_images"] = images or {}
        removed_ids = set(orig_items) - set(pending)
        state["items"] = list(pending.values())
    else:
        kept = {key: row for key, row in orig_items.items() if key not in remove_ids}
        removed_ids = (set(orig_items) - set(kept)) - set(pending)
        state["items"] = list((kept | pending).values())
    return {"head": state["head"], "updated": len(pending), "removed": len(removed_ids)}


def item_version(item, files, scenes):
    paths = [(path, files.get(path)) for path in item["files"]]
    fields = [item["group"], item["section"], item["text"], item["commits"], paths]
    if "scene" in item:
        fields.extend([item["scene"], scenes[item["scene"]], item["label"], item["x"], item["y"]])
    return sha256(json.dumps(fields).encode()).hexdigest()


def versions(commits, items, *, scenes, latest_files=None):
    files = (
        dict(latest_files)
        if latest_files is not None
        else {path: c["sha"] for c in commits for path in c["files"]}
    )
    tokens = {item["id"]: item_version(item, files, scenes) for item in items}
    return {"files": files, "items": tokens}


def project_reviewed(stored, state):
    stored_files = stored.get("files", {}) if isinstance(stored, dict) else {}
    if "commits" not in state:
        return {"files": dict(stored_files)}, {}
    ver_files = state["versions"]["files"]
    eff_files = {}
    stale_files = {}
    for path, sha in stored_files.items():
        cur_ver = ver_files.get(path)
        if not cur_ver:
            continue
        if sha != cur_ver:
            stale_files[path] = sha
        else:
            eff_files[path] = sha
    return {"files": eff_files}, stale_files


def mark_reviewed(state, changes):
    expected = changes.pop("expected", {})
    changes.pop("items", None)
    if changes.keys() != {"files"}:
        raise ValueError("请提供 files")
    entries = changes["files"]
    if not isinstance(entries, dict):
        raise TypeError("审阅记录需要键值对")
    if (
        not isinstance(expected, dict)
        or expected.keys() - {"files", "items"}
        or not isinstance(expected.get("files", {}), dict)
    ):
        raise ValueError("请提供要撤销的版本")
    exp_files = expected.get("files", {})
    ver_files = state["versions"]["files"]
    for path, token in exp_files.items():
        if not text(token) or ver_files.get(path) != token:
            raise ValueError("文件不存在，或版本已变化，请刷新")
    marks = state["stored_reviewed"].setdefault("files", {})
    for path, token in entries.items():
        version = ver_files.get(path)
        supplied = token if token is not None else exp_files.get(path)
        if not version or supplied != version:
            raise ValueError("文件不存在，或版本已变化，请刷新")
        if token is None:
            marks.pop(path, None)
        else:
            marks[path] = token
    state["reviewed"], state["stale_files"] = project_reviewed(state["stored_reviewed"], state)
    return state["reviewed"]


def _last_author(note):
    replies = note.get("replies")
    return replies[-1]["author"] if replies else "user"


def description_lines(state):
    return state.get("pr_body", "").replace("\r\n", "\n").split("\n")


def description_matches(lines, note):
    start = note["description_line"] - 1
    quote = note["quote"].split("\n")
    return lines[start : start + len(quote)] == quote


def refresh_threads(state):
    shas = {c["sha"] for c in state["commits"]}
    items = {i["id"]: i for i in state["items"]}
    tokens = state["versions"]
    description = description_lines(state)
    for note in state["comments"]:
        sha, key = note["commit"], note["item"]
        note["last_author"] = _last_author(note)
        reason = None
        if "file" in note:
            path = note["file"]
            if "base" in note and note["base"] != state["base"]:
                reason = "base_changed"
            elif sha not in shas:
                reason = "commit_dropped"
            elif tokens["files"].get(path) != sha:
                reason = "file_changed"
        elif "description_line" in note:
            if not description_matches(description, note):
                reason = "description_changed"
        elif key:
            if sha not in shas:
                reason = "commit_dropped"
            else:
                item = items.get(key)
                if (
                    not item
                    or sha not in item["commits"]
                    or note.get("item_text", item["text"]) != item["text"]
                    or ("item_version" in note and note["item_version"] != tokens["items"][key])
                ):
                    reason = "item_changed"
        elif sha not in shas:
            reason = "commit_dropped"
        note["outdated"] = reason is not None
        note["outdated_reason"] = reason


SLUG_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")


def _repo_dirs(repo):
    common, toplevel = run(
        repo, "git", "rev-parse", "--path-format=absolute", "--git-common-dir", "--show-toplevel"
    ).splitlines()[:2]
    return Path(common), Path(toplevel)


BATCH_DIFF_MAX_FILE_BYTES = 512 * 1024
BATCH_DIFF_MAX_TOTAL_BYTES = 4 * 1024 * 1024


class Review:
    _CACHE_MAX_ITEMS = 512
    _CACHE_MAX_BYTES = 12 * 1024 * 1024

    def __init__(self, repo, slug, *, common_dir=None, toplevel=None):
        if not SLUG_RE.fullmatch(slug):
            raise ValueError("无效的 review 名称")
        self.slug = slug
        self.pr_lock = Lock()
        self.head_lock = Lock()
        self.range_lock = Lock()
        self.cache_lock = Lock()
        self._bg_refresh_lock = Lock()
        self._bg_refreshing = False
        self.last_head = None
        self.cached_range = None
        self.cached_source = None
        self.expires = 0.0
        self._db_cache = None
        self._diff_cache = OrderedDict()
        self._diff_bytes = 0
        self._blob_cache = OrderedDict()
        self._blob_bytes = 0
        self._diffs_resp_cache = OrderedDict()
        self._state_resp_cache = None
        if common_dir is not None and toplevel is not None:
            common = str(common_dir)
            self.repo = str(toplevel)
        else:
            common, self.repo = map(str, _repo_dirs(repo))
        self.path = Path(common) / "show-me-change" / f"{slug}.sqlite3"

    def _read_raw(self):
        stamp = db_stamp(self.path)
        if stamp is not None:
            cached = self._db_cache
            if cached and cached[0] == stamp:
                return cached[1]
        with closing(sqlite3.connect(self.path, timeout=65)) as db:
            row = db.execute("SELECT data FROM review WHERE id=1").fetchone()
        if not row:
            return None
        parsed = json.loads(row[0])
        if stamp is not None:
            self._db_cache = (stamp, parsed)
        return parsed

    def scene_image(self, digest):
        stamp = db_stamp(self.path)
        if stamp is None:
            return read_scene_image(self.path, digest)
        return cached_scene_image(self.path, digest, stamp)

    def _pr_fresh(self, source, last_pr, pr_meta, refresh):
        if refresh or not source or not source.get("pr") or not last_pr:
            return False
        if isinstance(pr_meta, dict) and pr_meta.get("state") in ("MERGED", "CLOSED"):
            return True
        return bool(self.cached_source == source and monotonic() < self.expires)

    def sync_pr(self, db, refresh):
        def read():
            return json.loads(db.execute("SELECT data FROM review WHERE id=1").fetchone()[0])

        with self.pr_lock:
            before = read()
            source = before["source"]
            if not source["pr"]:
                return
            previous = before.get("last_pr")
            if self._pr_fresh(source, previous, before.get("pr_meta"), refresh):
                return
            base, head, title, pr_body, pr_meta = _resolve_revisions(source)
            tip = [base, head, title]
            with db:
                db.execute("BEGIN IMMEDIATE")
                current = read()
                if current["source"] != source:
                    return
                if current.get("last_pr") == previous and (
                    tip != previous or current.get("pr_body") != pr_body or current.get("pr_meta") != pr_meta
                ):
                    current["last_pr"] = tip
                    current["pr_body"] = pr_body
                    current["pr_meta"] = pr_meta
                    db.execute("UPDATE review SET data=? WHERE id=1", (json.dumps(current),))
                    self._db_cache = None
            self.cached_source = source
            self.expires = monotonic() + 30

    def _trigger_bg_sync_pr(self):
        with self._bg_refresh_lock:
            if self._bg_refreshing:
                return False
            self._bg_refreshing = True

        def worker():
            try:
                if not self.path.is_file():
                    return
                with closing(sqlite3.connect(self.path, timeout=65)) as db, db:
                    self.sync_pr(db, refresh=False)
            except ERRORS:
                pass
            finally:
                with self._bg_refresh_lock:
                    self._bg_refreshing = False

        Thread(target=worker, daemon=True).start()
        return True

    def _ensure_pr_synced(self, source, last_pr, pr_meta, refresh, *, swr=False):
        if not source or not source.get("pr") or self._pr_fresh(source, last_pr, pr_meta, refresh):
            return False
        if swr and not refresh and last_pr:
            self._trigger_bg_sync_pr()
            return False
        with closing(sqlite3.connect(self.path, timeout=65)) as db, db:
            self.sync_pr(db, refresh)
        return True

    def range_index(self, base, head, *, include_stats=False):
        cached = self.cached_range
        if (
            cached
            and cached[0] == base
            and cached[1] == head
            and (not include_stats or cached[3] is not None)
        ):
            return cached
        with self.range_lock:
            cached = self.cached_range
            if (
                cached
                and cached[0] == base
                and cached[1] == head
                and (not include_stats or cached[3] is not None)
            ):
                return cached
            commits = list(history(self.repo, base, head, include_stats=include_stats))
            stats = diff_stats(self.repo, base, head) if include_stats else None
            commit_files = {c["sha"]: frozenset(c["files"]) for c in commits}
            latest_files = {path: c["sha"] for c in commits for path in c["files"]}
            entry = (base, head, commits, stats, commit_files, latest_files)
            self.cached_range = entry
            return entry

    def active_range(self):
        if not self.path.is_file() or not self.path.stat().st_size:
            raise ValueError("请先运行 init")
        record = self._read_raw()
        source = record.get("source") if record else None
        if not source:
            raise ValueError("请先运行 init")
        tip = record.get("last_pr") if source["pr"] else revisions(source)
        if not tip:
            raise ValueError("无效的提交或文件")
        return tip[0], tip[1]

    def validate_active_file(self, sha, path):
        base, head = self.active_range()
        commit_files = self.range_index(base, head, include_stats=False)[4]
        if path not in commit_files.get(sha, ()):
            raise ValueError("无效的提交或文件")

    def validate_active_blob(self, sha, path):
        base, head = self.active_range()
        _, _, _, stats, commit_files, latest_files = self.range_index(base, head, include_stats=False)
        if sha not in (base, head) and sha not in commit_files:
            raise ValueError("无效的提交或文件")
        if path not in latest_files and (stats is None or path not in stats):
            raise ValueError("无效的提交或文件")

    def _lru_get(self, cache, key):
        with self.cache_lock:
            val = cache.get(key)
            if val is not None:
                cache.move_to_end(key)
            return val

    def _lru_put_many(self, cache, bytes_attr, items):
        limit = self._CACHE_MAX_BYTES // 2
        with self.cache_lock:
            total = getattr(self, bytes_attr)
            for key, val, size in items:
                if size > limit:
                    continue
                if key in cache:
                    cache.move_to_end(key)
                    continue
                cache[key] = (val, size)
                total += size
            while len(cache) > self._CACHE_MAX_ITEMS or total > self._CACHE_MAX_BYTES:
                _, (_, old_size) = cache.popitem(last=False)
                total -= old_size
            setattr(self, bytes_attr, total)

    def _lru_put(self, cache, bytes_attr, key, val, size):
        self._lru_put_many(cache, bytes_attr, ((key, val, size),))

    def validate_active_range_file(self, base, head, path):
        if self.active_range() != (base, head):
            raise ValueError("范围已变化，请刷新")
        stats = self.range_index(base, head, include_stats=True)[3]
        if path not in stats:
            raise ValueError("无效的范围或文件")

    def _cached_diff_raw(self, sha, path):
        key = (sha, path)
        hit = self._lru_get(self._diff_cache, key)
        if hit is not None:
            return hit[0]
        patch = _raw_file_diff(self.repo, sha, path)
        self._lru_put(
            self._diff_cache, "_diff_bytes", key, patch, len(patch.encode("utf-8", errors="replace"))
        )
        return patch

    def _cached_range_diff_raw(self, base, head, path):
        key = ("range", base, head, path)
        hit = self._lru_get(self._diff_cache, key)
        if hit is not None:
            return hit[0]
        patch = _raw_range_diff(self.repo, base, head, path)
        self._lru_put(
            self._diff_cache, "_diff_bytes", key, patch, len(patch.encode("utf-8", errors="replace"))
        )
        return patch

    def cached_diff(self, sha, path):
        self.validate_active_file(sha, path)
        return self._cached_diff_raw(sha, path)

    def cached_range_diff(self, base, head, path):
        self.validate_active_range_file(base, head, path)
        return self._cached_range_diff_raw(base, head, path)

    def cached_range_diffs(self, base, head):
        if self.active_range() != (base, head):
            raise ValueError("范围已变化，请刷新")
        stats = self.range_index(base, head, include_stats=True)[3]
        target = list(stats)
        hits = {}
        missing = []
        with self.cache_lock:
            for path in target:
                key = ("range", base, head, path)
                hit = self._diff_cache.get(key)
                if hit is not None:
                    self._diff_cache.move_to_end(key)
                    hits[path] = hit
                else:
                    missing.append(path)
        if missing:
            use_all = len(missing) == len(stats)
            raw = _raw_range_diffs(self.repo, base, head, None if use_all else missing)
            parsed = _split_git_diff(raw, allowed=stats)
            to_put = []
            for path in missing:
                patch = parsed.get(path, "")
                size = len(patch.encode("utf-8", errors="replace"))
                to_put.append((("range", base, head, path), patch, size))
                hits[path] = (patch, size)
            self._lru_put_many(self._diff_cache, "_diff_bytes", to_put)
        result = {}
        total_bytes = 0
        for path in target:
            patch, size = hits[path]
            if size <= BATCH_DIFF_MAX_FILE_BYTES and total_bytes + size <= BATCH_DIFF_MAX_TOTAL_BYTES:
                result[path] = patch
                total_bytes += size
        return result

    def cached_commit_diffs(self, sha):
        base, head = self.active_range()
        _, _, commits, _, commit_files, _ = self.range_index(base, head, include_stats=False)
        allowed = commit_files.get(sha)
        if allowed is None:
            raise ValueError("无效的提交或文件")
        commit_obj = next(c for c in commits if c["sha"] == sha)
        target = list(commit_obj["files"])
        hits = {}
        missing = []
        with self.cache_lock:
            for path in target:
                key = (sha, path)
                hit = self._diff_cache.get(key)
                if hit is not None:
                    self._diff_cache.move_to_end(key)
                    hits[path] = hit
                else:
                    missing.append(path)
        if missing:
            use_all = len(missing) == len(allowed)
            raw = _raw_commit_diffs(self.repo, sha, None if use_all else missing)
            parsed = _split_git_diff(raw, allowed=allowed)
            to_put = []
            for path in missing:
                patch = parsed.get(path, "")
                size = len(patch.encode("utf-8", errors="replace"))
                to_put.append(((sha, path), patch, size))
                hits[path] = (patch, size)
            self._lru_put_many(self._diff_cache, "_diff_bytes", to_put)
        result = {}
        total_bytes = 0
        for path in target:
            patch, size = hits[path]
            if size <= BATCH_DIFF_MAX_FILE_BYTES and total_bytes + size <= BATCH_DIFF_MAX_TOTAL_BYTES:
                result[path] = patch
                total_bytes += size
        return result

    def cached_blob(self, sha, path):
        self.validate_active_blob(sha, path)
        key = (sha, path)
        hit = self._lru_get(self._blob_cache, key)
        if hit is not None:
            return hit[0]
        blob = _raw_file_blob(self.repo, sha, path)
        size = len(blob["content"].encode("utf-8", errors="replace")) if blob["content"] else 64
        self._lru_put(self._blob_cache, "_blob_bytes", key, blob, size)
        return blob

    def _build_state(self, record, source, *, write, initial, local, include_stats, initial_pr=None):
        comments = record["comments"] if write else [dict(note) for note in record["comments"]]
        for note in comments:
            note.setdefault("replies", [])
            note.setdefault("outdated", False)
            note.setdefault("outdated_reason", None)
            note["last_author"] = _last_author(note)
        raw_reviewed = record.get("reviewed")
        stored_files = (
            dict(raw_reviewed["files"])
            if isinstance(raw_reviewed, dict) and isinstance(raw_reviewed.get("files"), dict)
            else {}
        )
        stored_reviewed = {"files": stored_files}
        state = {"items": record["items"], "comments": comments, "scenes": record.get("scenes", {})}
        if write:
            state["next_id"] = record.get("next_id", max((c["id"] for c in comments), default=0) + 1)
            state["stored_reviewed"] = stored_reviewed
        if initial is not None:
            if source["pr"]:
                record["last_pr"] = list(initial)
                if initial_pr is not None:
                    record["pr_body"], record["pr_meta"] = initial_pr
            else:
                record.pop("last_pr", None)
                record.pop("pr_body", None)
                record.pop("pr_meta", None)
        if source["pr"]:
            state["pr_body"] = record.get("pr_body") if isinstance(record.get("pr_body"), str) else ""
            raw_meta = record.get("pr_meta")
            state["pr_meta"] = (
                {**DEFAULT_PR_META, **raw_meta} if isinstance(raw_meta, dict) else dict(DEFAULT_PR_META)
            )
        else:
            state["pr_body"] = ""
            state["pr_meta"] = None
        try:
            tip = record.get("last_pr") if source["pr"] else initial or revisions(source)
            if tip:
                base, head, title = tip
                _, _, commits, stats, _, latest_files = self.range_index(
                    base, head, include_stats=include_stats
                )
                state.update(review=self.slug, title=title, base=base, head=head, commits=commits)
                if include_stats:
                    state["stats"] = stats
                    state["pr"] = source["pr"]
                state["versions"] = versions(
                    commits, state["items"], latest_files=latest_files, scenes=state["scenes"]
                )
                state["reviewed"], state["stale_files"] = project_reviewed(stored_reviewed, state)
                refresh_threads(state)
            else:
                state["reviewed"], state["stale_files"] = project_reviewed(stored_reviewed, {})
        except (OSError, RuntimeError, subprocess.TimeoutExpired):
            if not local:
                raise
            state["reviewed"], state["stale_files"] = project_reviewed(stored_reviewed, {})
        return state

    @contextmanager
    def state(self, *, write=False, source=None, local=False, refresh=False, swr=False, include_stats=False):
        resolved = _resolve_revisions(source) if source else None
        initial = resolved[:3] if resolved else None
        initial_pr = resolved[3:] if resolved and source["pr"] else None
        if source:
            self.path.parent.mkdir(mode=0o700, exist_ok=True)
        elif not self.path.is_file() or not self.path.stat().st_size:
            raise ValueError("请先运行 init")
        if not write and not source:
            record = self._read_raw()
            rec_source = record.get("source") if record else None
            last_pr = record.get("last_pr") if record else None
            pr_meta = record.get("pr_meta") if record else None
            if not local and self._ensure_pr_synced(rec_source, last_pr, pr_meta, refresh, swr=swr):
                record = self._read_raw()
            yield self._build_state(
                record, record["source"], write=False, initial=None, local=local, include_stats=include_stats
            )
            return

        with closing(sqlite3.connect(self.path, timeout=65)) as db, db:
            if not source and not local:
                self.sync_pr(db, refresh)
            if write:
                db.execute("BEGIN IMMEDIATE")
            if source:
                db.execute("CREATE TABLE IF NOT EXISTS review (id INTEGER PRIMARY KEY, data TEXT)")
            row = db.execute("SELECT data FROM review WHERE id=1").fetchone()
            record = json.loads(row[0]) if row else {"items": [], "comments": []}
            source = source or record["source"]
            state = self._build_state(
                record,
                source,
                write=write,
                initial=initial,
                local=local,
                include_stats=include_stats,
                initial_pr=initial_pr,
            )
            yield state
            if write:
                images = state.pop("_images", None)
                if images is not None and (images or record.get("scenes")):
                    db.execute("CREATE TABLE IF NOT EXISTS scene_images (digest TEXT PRIMARY KEY, png BLOB)")
                    db.execute("DELETE FROM scene_images")
                    db.executemany(
                        "INSERT OR IGNORE INTO scene_images VALUES (?, ?)",
                        ((sha256(raw).hexdigest(), raw) for raw in images.values()),
                    )
                record.update(
                    scenes=state["scenes"],
                    source=source,
                    next_id=state.pop("next_id"),
                    items=state["items"],
                    reviewed=state.pop("stored_reviewed"),
                )
                db.execute("REPLACE INTO review VALUES (1, ?)", (json.dumps(record),))
                self._db_cache = None
                if initial and source["pr"]:
                    self.cached_source = source
                    self.expires = monotonic() + 30


def validate_commit_file(state, sha, path):
    if not any(c["sha"] == sha and path in c["files"] for c in state["commits"]):
        raise ValueError("无效的提交或文件")


def _raw_file_diff(repo, sha, path):
    return run(
        repo,
        "git",
        "--no-literal-pathspecs",
        "show",
        "--format=",
        *COMMIT_DIFF_OPTIONS,
        sha,
        "--",
        f":(literal){path}",
        f":(literal,exclude){path}/",
    )


def _raw_range_diff(repo, base, head, path):
    return run(
        repo,
        "git",
        "--no-literal-pathspecs",
        "diff",
        *DIFF_OPTIONS,
        base,
        head,
        "--",
        f":(literal){path}",
        f":(literal,exclude){path}/",
    )


def validate_range_file(repo, state, base, head, path):
    if not text(base) or not text(head) or base != state["base"] or head != state["head"]:
        raise ValueError("范围已变化，请刷新")
    stats = state["stats"] if "stats" in state else diff_stats(repo, base, head)
    if not isinstance(path, str) or path not in stats:
        raise ValueError("无效的范围或文件")


def _unquote_git_path(quoted):
    out = bytearray()
    i = 0
    n = len(quoted)
    escapes = {
        "a": 7,
        "b": 8,
        "t": 9,
        "n": 10,
        "v": 11,
        "f": 12,
        "r": 13,
        '"': 34,
        "\\": 92,
    }
    while i < n:
        ch = quoted[i]
        if ch == "\\" and i + 1 < n:
            nxt = quoted[i + 1]
            if nxt in escapes:
                out.append(escapes[nxt])
                i += 2
                continue
            if i + 3 < n and all(c in "01234567" for c in quoted[i + 1 : i + 4]):
                out.append(int(quoted[i + 1 : i + 4], 8))
                i += 4
                continue
        out.extend(ch.encode("utf-8"))
        i += 1
    return out.decode("utf-8", errors="replace")


def _parse_diff_git_path(header_line, allowed=None):
    rest = header_line[len("diff --git ") :].rstrip("\r\n")
    if rest.startswith('"'):
        i = 1
        while i < len(rest):
            if rest[i] == "\\":
                i += 2
                continue
            if rest[i] == '"':
                first = _unquote_git_path(rest[1:i])
                return first.removeprefix("a/")
            i += 1
        return None
    if rest.startswith("a/") and len(rest) >= 5 and (len(rest) - 5) % 2 == 0:
        half = (len(rest) - 5) // 2
        mid = 2 + half
        if rest[mid : mid + 3] == " b/" and rest[2:mid] == rest[mid + 3 :]:
            return rest[2:mid]
    if allowed:
        for path in allowed:
            if rest == f"{path} {path}" or rest.endswith(f"/{path}"):
                return path
    return None


def _split_git_diff(raw, allowed=None):
    patches = {}
    if not raw:
        return patches
    pos = 0
    if not raw.startswith("diff --git "):
        idx = raw.find("\ndiff --git ")
        if idx == -1:
            return patches
        pos = idx + 1
    n = len(raw)
    while pos < n:
        nxt = raw.find("\ndiff --git ", pos)
        end = n if nxt == -1 else nxt + 1
        chunk = raw[pos:end]
        nl = chunk.find("\n")
        header = chunk if nl == -1 else chunk[:nl]
        path = _parse_diff_git_path(header, allowed=allowed)
        if path is not None:
            patches[path] = patches.get(path, "") + chunk
        pos = end
    return patches


def _raw_range_diffs(repo, base, head, paths=None):
    cmd = ["git", "--no-literal-pathspecs", "diff", *DIFF_OPTIONS, base, head, "--"]
    if paths is not None:
        cmd.extend(f":(literal){p}" for p in paths)
    return run(repo, *cmd)


def _raw_commit_diffs(repo, sha, paths=None):
    cmd = ["git", "--no-literal-pathspecs", "show", "--format=", *COMMIT_DIFF_OPTIONS, sha, "--"]
    if paths is not None:
        cmd.extend(f":(literal){p}" for p in paths)
    return run(repo, *cmd)


def _decode_blob(raw):
    if b"\x00" in raw:
        return {"content": None, "binary": True, "deleted": False}
    try:
        return {"content": raw.decode("utf-8"), "binary": False, "deleted": False}
    except UnicodeDecodeError:
        return {"content": None, "binary": True, "deleted": False}


def _raw_file_blob(repo, sha, path):
    if "\n" not in path and "\r" not in path:
        result = subprocess.run(
            ["git", "cat-file", "--batch"],
            input=f"{sha}:{path}\n".encode(),
            cwd=repo,
            check=False,
            capture_output=True,
            timeout=60,
        )
        if result.returncode == 0 and result.stdout:
            header, _, rest = result.stdout.partition(b"\n")
            if not header.endswith(b" missing"):
                parts = header.decode(errors="replace").split(" ")
                if len(parts) == 3:
                    _, obj_type, size_s = parts
                    if obj_type == "tree":
                        return {"content": None, "binary": False, "deleted": True}
                    if obj_type != "blob":
                        return {"content": None, "binary": False, "deleted": False}
                    return _decode_blob(rest[: int(size_s)])
    listed = run(repo, "git", "--literal-pathspecs", "ls-tree", "-z", "--full-tree", sha, "--", path)
    if not listed:
        return {"content": None, "binary": False, "deleted": True}
    meta, _, found = listed.split("\0", 1)[0].partition("\t")
    _, obj_type, oid = meta.split(" ", 2)
    if found != path or obj_type == "tree":
        return {"content": None, "binary": False, "deleted": True}
    if obj_type != "blob":
        return {"content": None, "binary": False, "deleted": False}
    return _decode_blob(run_bytes(repo, "git", "cat-file", "blob", oid))


def source_range(patch, data):
    patch = patch.replace("\r\n", "\n")
    quote = data.get("quote", "").replace("\r\n", "\n").removesuffix("\r")
    if "line" not in data:
        if quote not in patch:
            raise ValueError("引用不在指定差异中")
        return {}
    rows = patch.removesuffix("\n").split("\n")
    start = data["line"]
    end = data.get("end_line", start)
    if type(start) is not int or type(end) is not int or not 1 <= start <= end <= len(rows):
        raise ValueError("行号不在文件差异中")
    selected = rows[start - 1 : end]
    if quote not in "\n".join(selected):
        raise ValueError("引用不在指定差异中")
    if not all(row.startswith((" ", "-", "+")) for row in (selected[0], selected[-1])) or any(
        row.startswith("@@") for row in selected
    ):
        raise ValueError("请选择同一个差异块内的源码行")
    for i in range(start - 2, -1, -1):
        header = re.match(r"^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@", rows[i])
        if header:
            sign = next((row[0] for row in selected if row.startswith(("-", "+"))), "+")
            prefixes = (" ", sign)
            first = int(header[1 if sign == "-" else 2]) + sum(
                row.startswith(prefixes) for row in rows[i + 1 : start - 1]
            )
            last = first + sum(row.startswith(prefixes) for row in selected) - 1
            return {"side": "old" if sign == "-" else "new", "source_line": first, "source_end": last}
    raise ValueError("差异标题不对应源码行")


def add_comment(repo, state, data, *, review=None):
    required = {"item", "commit", "body"}
    optional = {"file", "line", "end_line", "quote", "description_line", "expected_item_version", "base", "head"}
    if not required <= data.keys() <= required | optional or not text(data["body"]):
        raise ValueError("需要 item、commit 和非空 body")
    sha, key = data["commit"], data["item"]
    has_range = "base" in data or "head" in data
    if has_range and not ("base" in data and "head" in data and "file" in data):
        raise ValueError("范围批注须同时提供 base、head 和 file")
    if "description_line" in data:
        line = data["description_line"]
        if (state.get("pr_meta") or {}).get("isArchived"):
            raise ValueError(ARCHIVED_REPO_ERROR)
        if key != "" or "file" in data or type(line) is not int or line < 1 or not text(data.get("quote")):
            raise ValueError("PR 描述批注须指定正整数起始行和原文，不能关联文件或条目")
        if not description_matches(description_lines(state), data):
            raise ValueError("PR description changed. Copy your draft and reopen the updated paragraph.")
    if "expected_item_version" in data:
        expected = data.pop("expected_item_version")
        if (
            not text(key)
            or "file" in data
            or not text(expected)
            or state["versions"]["items"].get(key) != expected
        ):
            raise ValueError("说明已变更或关联已失效，请刷新并重新核对最新说明后再保存批注。")
    if not any(c["sha"] == sha for c in state["commits"]):
        raise ValueError("This commit is no longer in the review. Refresh and check the latest changes.")
    if (
        not isinstance(data.get("quote", ""), str)
        or ("line" in data and "file" not in data)
        or ("end_line" in data and "line" not in data)
    ):
        raise ValueError("引用须为文本，行号须关联文件")
    note = dict(
        data,
        id=state["next_id"],
        resolved=False,
        created=datetime.now(timezone.utc).isoformat(),
        replies=[],
        outdated=False,
        outdated_reason=None,
        last_author="user",
    )
    if key != "":
        linked = next((i for i in state["items"] if i["id"] == key), None)
        if not linked or sha not in linked["commits"]:
            raise ValueError("条目未关联此提交")
        if linked.get("scene") and state["scenes"][linked["scene"]]["head"] != state["head"]:
            raise ValueError("场景已过期，请先更新场景")
        if "file" in data and data["file"] not in linked["files"]:
            raise ValueError("条目未关联此文件")
        note.update(item_text=linked["text"], item_version=state["versions"]["items"][key])
    if "file" in data:
        path = data["file"]
        if has_range:
            if not isinstance(path, str) or state["versions"]["files"].get(path) != sha:
                raise ValueError("范围批注的提交须为文件最新版本")
            validate_range_file(repo, state, data["base"], data["head"], path)
            patch = (
                review._cached_range_diff_raw(data["base"], data["head"], path)
                if review is not None
                else _raw_range_diff(repo, data["base"], data["head"], path)
            )
            note.update(source_range(patch, data))
            note["outdated"] = False
            note["outdated_reason"] = None
        else:
            validate_commit_file(state, sha, path)
            patch = (
                review._cached_diff_raw(sha, path)
                if review is not None
                else _raw_file_diff(repo, sha, path)
            )
            note.update(source_range(patch, data))
            is_old = state["versions"]["files"][path] != sha
            note["outdated"] = is_old
            note["outdated_reason"] = "file_changed" if is_old else None
    state["comments"].append(note)
    state["next_id"] += 1
    return note


def edit_comment(state, number, data, author):
    comments = state["comments"]
    note = next((c for c in comments if c["id"] == number), None)
    if note is None:
        raise LookupError("批注不存在")
    if set(data) == {"resolved"} and isinstance(data["resolved"], bool):
        note.update(data)
    elif set(data) == {"reply"} and text(data["reply"]):
        note["replies"].append(
            {"author": author, "body": data["reply"], "created": datetime.now(timezone.utc).isoformat()}
        )
    elif set(data) == {"body"} and text(data["body"]):
        note["body"] = data["body"]
        note["edited"] = datetime.now(timezone.utc).isoformat()
    elif data.get("delete") is True and set(data) <= {"delete", "force"}:
        force = data.get("force", False)
        if not isinstance(force, bool):
            raise ValueError("force 必须为布尔值")
        if not note["resolved"] and not (force and author == "user"):
            raise ValueError("只能删除已解决的批注")
        comments.remove(note)
        return {"deleted": number}
    else:
        raise ValueError("请提供 resolved、非空 body、非空 reply 或 delete: true")
    note["last_author"] = _last_author(note)
    return note


def batch_comments(state, payload, author="agent"):
    if not isinstance(payload, dict):
        raise TypeError("batch 需要 JSON 对象")
    allowed = {"replies", "resolve", "reopen", "delete"}
    if not payload or payload.keys() - allowed:
        raise ValueError("batch 仅支持 replies、resolve、reopen、delete 字段")
    replies = payload.get("replies", [])
    resolve_ids = payload.get("resolve", [])
    reopen_ids = payload.get("reopen", [])
    delete_ids = payload.get("delete", [])
    if not isinstance(replies, list):
        raise TypeError("replies 必须为数组")
    for name, values in (("resolve", resolve_ids), ("reopen", reopen_ids), ("delete", delete_ids)):
        if not isinstance(values, list) or not all(type(x) is int for x in values):
            raise ValueError(f"{name} 必须为整数 ID 数组")
    reply_resolve_ids = set()
    for entry in replies:
        if (
            not isinstance(entry, dict)
            or not {"id", "body"} <= entry.keys() <= {"id", "body", "resolve"}
            or type(entry["id"]) is not int
            or not text(entry["body"])
            or ("resolve" in entry and not isinstance(entry["resolve"], bool))
        ):
            raise ValueError("replies 条目须包含整数 id、非空 body 及可选布尔 resolve")
        if entry.get("resolve"):
            reply_resolve_ids.add(entry["id"])
    resolve_set = set(resolve_ids) | reply_resolve_ids
    reopen_set = set(reopen_ids)
    delete_set = set(delete_ids)
    conflict_res_reopen = sorted(resolve_set & reopen_set)
    if conflict_res_reopen:
        raise ValueError(
            f"Conflicting batch operations (resolve and reopen) for comment IDs: {conflict_res_reopen}"
        )
    conflict_delete = sorted(delete_set & (resolve_set | reopen_set))
    if conflict_delete:
        raise ValueError(
            f"Conflicting batch operations (delete with resolve/reopen) for comment IDs: {conflict_delete}"
        )
    replied = []
    resolved = []
    reopened = []
    deleted = []
    touched = set()
    for entry in replies:
        cid = entry["id"]
        edit_comment(state, cid, {"reply": entry["body"]}, author)
        replied.append(cid)
        touched.add(cid)
        if entry.get("resolve"):
            edit_comment(state, cid, {"resolved": True}, author)
            resolved.append(cid)
    for cid in resolve_ids:
        edit_comment(state, cid, {"resolved": True}, author)
        resolved.append(cid)
        touched.add(cid)
    for cid in reopen_ids:
        edit_comment(state, cid, {"resolved": False}, author)
        reopened.append(cid)
        touched.add(cid)
    for cid in delete_ids:
        edit_comment(state, cid, {"delete": True}, author)
        deleted.append(cid)
        touched.add(cid)
    return {
        "replied": replied,
        "resolved": list(dict.fromkeys(resolved)),
        "reopened": reopened,
        "deleted": deleted,
        "updated": len(touched),
    }


def file_params(query):
    params = parse_qs(query, strict_parsing=True, max_num_fields=2)
    if set(params) != {"commit", "file"}:
        raise ValueError("需要 commit 和 file")
    return params["commit"][0], params["file"][0]


def range_params(query):
    params = parse_qs(query, strict_parsing=True, max_num_fields=3)
    if set(params) != {"base", "head", "file"}:
        raise ValueError("需要 base、head 和 file")
    return params["base"][0], params["head"][0], params["file"][0]


def diff(review, query):
    sha, path = file_params(query)
    return {"diff": review.cached_diff(sha, path)}


def range_diff_api(review, query):
    base, head, path = range_params(query)
    return {"diff": review.cached_range_diff(base, head, path)}


def diffs_params(query):
    params = parse_qs(query, strict_parsing=True, max_num_fields=2)
    keys = set(params)
    if any(len(v) != 1 for v in params.values()):
        raise ValueError("参数重复")
    if keys == {"base", "head"}:
        return "range", (params["base"][0], params["head"][0])
    if keys == {"commit"}:
        return "commit", (params["commit"][0],)
    raise ValueError("需要 base 和 head，或 commit")


def diffs_api(review, query):
    mode, ref = diffs_params(query)
    if mode == "range":
        base, head = ref
        return {"base": base, "head": head, "diffs": review.cached_range_diffs(base, head)}
    (sha,) = ref
    return {"commit": sha, "diffs": review.cached_commit_diffs(sha)}


def file_content(review, query):
    sha, path = file_params(query)
    return review.cached_blob(sha, path)


ASSETS = Path(__file__).resolve().parents[1] / "assets"
TAILNET = IPv4Network("100.64.0.0/10")
TS_NET_RE = re.compile(r"[a-z0-9-]+(?:\.[a-z0-9-]+)*\.ts\.net")
PORT_RE = re.compile(r"[1-9][0-9]{0,4}")


PUBLIC_ASSETS = {
    **{
        f"/{name}.js": "text/javascript; charset=utf-8"
        for name in ("review-tools", "markdown", "markdown-it", "mermaid", "diagram")
    },
    **{f"/{name}.png": "image/png" for name in ("icon-192", "icon-512", "apple-touch-icon")},
    "/icon.svg": "image/svg+xml",
    "/manifest.webmanifest": "application/manifest+json",
}


@lru_cache(maxsize=32)
def static_asset(name, compressed):
    body = (ASSETS / name).read_bytes()
    if compressed:
        body = gzip.compress(body, compresslevel=6, mtime=0)
    return body, '"' + sha256(body).hexdigest() + '"'


class UpstreamError(RuntimeError):
    pass


PR_MERGE_FLAGS = {
    "squash": "--squash",
    "merge": "--merge",
    "rebase": "--rebase",
}


def _require_pr_source(review):
    if not review.path.is_file() or not review.path.stat().st_size:
        raise ValueError("请先运行 init")
    record = review._read_raw()
    source = record.get("source") if record else None
    if record is None or not isinstance(source, dict):
        raise ValueError("请先运行 init")
    if not source.get("pr"):
        raise ValueError("仅 GitHub PR 支持此操作")
    return source, record.get("pr_meta")


def _persist_pr_archived(review):
    with closing(sqlite3.connect(review.path, timeout=65)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT data FROM review WHERE id=1").fetchone()
        if not row:
            return
        record = json.loads(row[0])
        raw_meta = record.get("pr_meta")
        if isinstance(raw_meta, dict) and raw_meta.get("isArchived") is True:
            return
        meta = {**DEFAULT_PR_META, **raw_meta} if isinstance(raw_meta, dict) else dict(DEFAULT_PR_META)
        meta["isArchived"] = True
        record["pr_meta"] = meta
        db.execute("UPDATE review SET data=? WHERE id=1", (json.dumps(record),))
    review._db_cache = None


def _run_gh_action(repo, *command):
    try:
        result = subprocess.run(command, cwd=repo, check=False, capture_output=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise UpstreamError(f"执行 gh 失败：{exc}") from exc
    if result.returncode:
        err = result.stderr.decode(errors="replace").strip() or result.stdout.decode(errors="replace").strip()
        raise UpstreamError(err or "gh 命令执行失败")
    return result.stdout.decode(errors="replace")


def pr_action(review, action_type, data):
    source, pr_meta = _require_pr_source(review)
    pr_num = source["pr"]
    if type(pr_num) is not int or pr_num < 1:
        raise ValueError("无效的 PR 编号")
    if isinstance(pr_meta, dict) and pr_meta.get("isArchived"):
        raise ValueError(ARCHIVED_REPO_ERROR)
    github_slug = _pr_github_slug(source, pr_meta)
    cmd = ["gh", "pr", action_type, str(pr_num)]
    if github_slug:
        cmd.extend(["-R", github_slug])
    if action_type == "merge":
        if data.keys() - {"method", "delete_branch"}:
            raise ValueError("包含不支持的字段")
        method = data.get("method")
        if not isinstance(method, str) or method not in PR_MERGE_FLAGS:
            raise ValueError("无效的合并方式，仅支持 squash、merge、rebase")
        delete_branch = data.get("delete_branch", False)
        if not isinstance(delete_branch, bool):
            raise ValueError("delete_branch 必须为布尔值")
        cmd.append(PR_MERGE_FLAGS[method])
        if delete_branch:
            cmd.append("--delete-branch")
    elif action_type in ("close", "reopen"):
        if data:
            raise ValueError("包含不支持的字段")
    else:
        raise ValueError("不支持的 PR 操作")
    try:
        _run_gh_action(review.repo, *cmd)
    except UpstreamError as exc:
        if _ARCHIVED_ERROR_RE.search(str(exc)):
            _persist_pr_archived(review)
            _mark_repo_archived(review.repo, github_slug)
            raise ValueError(ARCHIVED_REPO_ERROR) from exc
        raise
    try:
        with review.head_lock, review.state(refresh=True, include_stats=True) as state:
            if review.last_head and state["head"] != review.last_head:
                print("SHOW_ME_CHANGE_HEAD", state["head"], flush=True)
            review.last_head = state["head"]
            return state
    except (RuntimeError, OSError, subprocess.TimeoutExpired) as exc:
        raise UpstreamError(str(exc)) from exc


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 60
    disable_nagle_algorithm = True

    def allowed_host(self, host):
        address, _, port = host.partition(":")
        if port != str(self.server.server_port):
            return False
        local = self.connection.getsockname()[0]
        peer = IPv4Address(self.client_address[0])
        is_localhost = peer.is_loopback and address == "localhost"
        if self.server.server_address[0] == "127.0.0.1":
            return address == local or is_localhost
        if not (peer.is_loopback or peer in TAILNET or str(peer) == local):
            return False
        if address == local or is_localhost or TS_NET_RE.fullmatch(address):
            return True
        try:
            return IPv4Address(address) in TAILNET
        except ValueError:
            return False

    def forwarded_ts_origin(self):
        if isinstance(self.connection, ssl.SSLSocket):
            return None
        if not IPv4Address(self.client_address[0]).is_loopback:
            return None
        protos = self.headers.get_all("X-Forwarded-Proto") or []
        if len(protos) != 1 or protos[0].strip().lower() != "https":
            return None
        hosts = self.headers.get_all("X-Forwarded-Host") or []
        if len(hosts) != 1:
            return None
        fhost = hosts[0].strip().lower()
        name, sep, fport = fhost.partition(":")
        if not TS_NET_RE.fullmatch(name):
            return None
        if sep:
            if not PORT_RE.fullmatch(fport) or int(fport) > 65535:
                return None
            if fport == "443":
                fhost = name
        return f"https://{fhost}"

    def accepts_gzip(self):
        headers = getattr(self, "headers", None)
        if not headers:
            return False
        return any(
            re.fullmatch(r"gzip(?:\s*;\s*q=(?:1(?:\.0*)?|0\.\d*[1-9]\d*))?", item.strip(), re.IGNORECASE)
            for item in headers.get("Accept-Encoding", "").split(",")
        )

    def asset(self, name, content_type="text/html; charset=utf-8"):
        compressed = self.accepts_gzip() and not name.endswith(".png")
        body, tag = static_asset(name, compressed)
        if self.headers.get("If-None-Match") == tag:
            self.send_response(304)
            self.send_header("ETag", tag)
            self.send_header("Vary", "Accept-Encoding")
            self.end_headers()
            return
        self.send_body(body, 200, content_type, compressed, tag)

    def respond(self, data, code=200, content_type="application/json", *, etag=False, immutable=False):
        raw = data if isinstance(data, bytes) else json.dumps(data).encode()
        tag = None
        if etag and code == 200:
            digest = sha256(raw).hexdigest() if etag is True else etag
            tag = f'"{digest}"'
            if self.headers.get("If-None-Match") == tag:
                self.send_response(304)
                self.send_header("ETag", tag)
                self.send_header("Vary", "Accept-Encoding")
                self.send_header(
                    "Cache-Control",
                    "private, max-age=3600, immutable" if immutable else "private, no-cache",
                )
                self.end_headers()
                return
        use_gzip = content_type != "image/png" and len(raw) >= 1024 and self.accepts_gzip()
        body = gzip.compress(raw, compresslevel=1) if use_gzip else raw
        self.send_body(body, code, content_type, use_gzip, tag, immutable=immutable)

    def send_cached_json(self, raw, gz, tag, *, immutable=False):
        if self.headers.get("If-None-Match") == tag:
            self.send_response(304)
            self.send_header("ETag", tag)
            self.send_header("Vary", "Accept-Encoding")
            self.send_header(
                "Cache-Control",
                "private, max-age=3600, immutable" if immutable else "private, no-cache",
            )
            self.end_headers()
            return
        use_gzip = gz is not None and self.accepts_gzip()
        self.send_body(gz if use_gzip else raw, 200, "application/json", use_gzip, tag, immutable=immutable)

    def _cached_state_response(self, review):
        stamp = db_stamp(review.path)
        if stamp is None:
            return None
        with review.cache_lock:
            cached = review._state_resp_cache
        if cached is None or cached[0][0] != stamp:
            return None
        record = review._read_raw()
        if not record:
            return None
        rec_source = record.get("source")
        if not rec_source or not rec_source.get("pr"):
            return None
        last_pr = record.get("last_pr")
        if not last_pr or cached[0][1] != last_pr[0] or cached[0][2] != last_pr[1]:
            return None
        if review._ensure_pr_synced(rec_source, last_pr, record.get("pr_meta"), False, swr=True):
            return None
        return cached[1], cached[2], cached[3]

    def _serve_cached_diffs(self, review, query):
        mode, ref = diffs_params(query)
        active = review.active_range()
        cache_key = (mode, ref, active)
        with review.cache_lock:
            hit = review._diffs_resp_cache.get(cache_key)
            if hit is not None:
                review._diffs_resp_cache.move_to_end(cache_key)
        if hit is None:
            payload = diffs_api(review, query)
            raw = json.dumps(payload, separators=(",", ":")).encode()
            tag = f'"{sha256(raw).hexdigest()}"'
            gz = gzip.compress(raw, compresslevel=1) if len(raw) >= 1024 else None
            hit = (raw, gz, tag)
            with review.cache_lock:
                review._diffs_resp_cache[cache_key] = hit
                review._diffs_resp_cache.move_to_end(cache_key)
                while len(review._diffs_resp_cache) > 16:
                    review._diffs_resp_cache.popitem(last=False)
        self.send_cached_json(*hit, immutable=True)

    def send_body(self, body, code, content_type, use_gzip, tag=None, *, immutable=False):
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        if self.close_connection:
            self.send_header("Connection", "close")
        if use_gzip:
            self.send_header("Content-Encoding", "gzip")
        if tag:
            self.send_header("ETag", tag)
            self.send_header("Vary", "Accept-Encoding")
        cache = (
            "private, max-age=3600, immutable"
            if immutable and tag
            else ("private, no-cache" if tag else "no-store")
        )
        self.send_header("Cache-Control", cache)
        self.send_header("Content-Security-Policy", "frame-ancestors 'none'")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        if getattr(self, "command", None) != "HEAD":
            self.wfile.write(body)

    def send_error(self, code, message=None, explain=None):
        headers = getattr(self, "headers", None)
        if headers is None or (
            getattr(self, "command", None) == "POST"
            and not getattr(self, "_body_read", False)
            and (headers.get("Content-Length", "0") != "0" or "Transfer-Encoding" in headers)
        ):
            self.close_connection = True
        default_msg = self.responses.get(code, ("Error",))[0]
        self.respond({"error": message or default_msg}, int(code))

    def handle_api(self):
        self._body_read = False
        host = self.headers.get("Host", "")
        scheme = "https" if isinstance(self.connection, ssl.SSLSocket) else "http"
        forwarded_origin = self.forwarded_ts_origin()
        expected_origin = forwarded_origin or f"{scheme}://{host}"
        forwarded_host = forwarded_origin.removeprefix("https://") if forwarded_origin else ""
        host_ok = self.allowed_host(host) or (
            forwarded_origin is not None
            and (host == forwarded_host or (":" not in forwarded_host and host == f"{forwarded_host}:443"))
        )
        if (
            self.headers.get_all("Host") != [host]
            or not host_ok
            or self.headers.get_all("Origin", [expected_origin]) != [expected_origin]
        ):
            return self.send_error(403, "来源不匹配")
        path, _, query = self.path.partition("?")
        try:
            if self.command == "GET" and path in PUBLIC_ASSETS:
                return self.asset(path[1:], PUBLIC_ASSETS[path])
            return self.dispatch(path, query)
        except (BrokenPipeError, ConnectionResetError):
            return
        except (ValueError, TypeError, RecursionError) as exc:
            self.send_error(400, str(exc))
        except UpstreamError as exc:
            self.send_error(502, str(exc))
        except ERRORS as exc:
            self.send_error(500, str(exc))

    def dispatch(self, path, query):
        return self.panel(self.server.review, path, query)

    def panel(self, review, path, query, *, on_post=None):
        if self.command == "POST":
            return self.post(review, path, on_result=on_post)
        if path == "/":
            return self.asset("index.html")
        if path == "/api/state":
            refresh = parse_qs(query).get("refresh") == ["1"]
            if not refresh:
                cached_resp = self._cached_state_response(review)
                if cached_resp is not None:
                    return self.send_cached_json(*cached_resp)
            with review.state(refresh=refresh, swr=not refresh, include_stats=True) as state, review.head_lock:
                if review.last_head and state["head"] != review.last_head:
                    print("SHOW_ME_CHANGE_HEAD", state["head"], flush=True)
                review.last_head = state["head"]
                raw = json.dumps(state, separators=(",", ":")).encode()
                tag = f'"{sha256(raw).hexdigest()}"'
                gz = gzip.compress(raw, compresslevel=1) if len(raw) >= 1024 else None
                stamp = db_stamp(review.path)
                if stamp is not None:
                    with review.cache_lock:
                        review._state_resp_cache = ((stamp, state.get("base"), state.get("head")), raw, gz, tag)
            return self.send_cached_json(raw, gz, tag)
        if match := re.fullmatch(r"/api/scene-images/([a-f0-9]{64})", path):
            png = review.scene_image(match[1])
            if png is None:
                return self.send_error(404, "Scene image not found")
            return self.respond(png, content_type="image/png", etag=match[1], immutable=True)
        if path == "/api/diffs":
            return self._serve_cached_diffs(review, query)
        if path == "/api/diff":
            return self.respond(diff(review, query), etag=True, immutable=True)
        if path == "/api/range":
            return self.respond(range_diff_api(review, query), etag=True, immutable=True)
        if path == "/api/file":
            return self.respond(file_content(review, query), etag=True, immutable=True)
        self.send_error(404)

    def post(self, review, path, *, on_result=None):
        if self.headers.get("Sec-Fetch-Site", "same-origin") != "same-origin":
            return self.send_error(403, "禁止跨站写入")
        if self.headers.get_content_type() != "application/json":
            return self.send_error(415, "需要 application/json")
        size = int(self.headers.get("Content-Length", "0"))
        if not 0 < size <= 1048576:
            raise ValueError("请求长度无效")
        raw_body = self.rfile.read(size)
        self._body_read = True
        data = json.loads(raw_body)
        if not isinstance(data, dict):
            return self.send_error(400, "需要 JSON 对象")
        if path == "/api/reviewed":
            with review.state(write=True) as state:
                result = mark_reviewed(state, data)
        elif path == "/api/comments":
            with review.state(write=True, include_stats=("base" in data or "head" in data)) as state:
                result = add_comment(review.repo, state, data, review=review)
        elif path in ("/api/pr/merge", "/api/pr/close", "/api/pr/reopen"):
            result = pr_action(review, path.rsplit("/", 1)[1], data)
        else:
            match = re.fullmatch(r"/api/comments/([1-9][0-9]*)", path)
            if not match:
                return self.send_error(404)
            try:
                with review.state(write=True, local=True) as state:
                    result = edit_comment(state, int(match[1]), data, "user")
            except LookupError as exc:
                return self.send_error(404, str(exc))
        if on_result is not None:
            on_result(result)
        self.respond(result)
        return result

    do_GET = do_POST = handle_api


def serve(review, host, port):
    if not 0 <= port <= 65535:
        raise ValueError("无效的端口")
    with ThreadingHTTPServer((host, port), Handler) as server:
        server.review = review
        with review.state() as state:
            review.last_head = state["head"]
        print(f"http://127.0.0.1:{server.server_port}", flush=True)
        server.serve_forever()


def comment_counts(comments):
    open_comments = [c for c in (comments or ()) if isinstance(c, dict) and not c.get("resolved")]
    needs_reply = 0
    awaiting_human = 0
    outdated = 0
    for note in open_comments:
        if _last_author(note) == "agent":
            awaiting_human += 1
        else:
            needs_reply += 1
        if note.get("outdated"):
            outdated += 1
    return {
        "open": len(open_comments),
        "needs_reply": needs_reply,
        "awaiting_human": awaiting_human,
        "outdated": outdated,
    }


def file_progress(state):
    if "stats" in state:
        net_files = list(state["stats"])
    elif "versions" in state:
        net_files = list(state["versions"].get("files", ()))
    else:
        net_files = []
    ver_files = state.get("versions", {}).get("files", {})
    eff_files = state.get("reviewed", {}).get("files", {})
    stale_map = state.get("stale_files", {})
    read_files = []
    stale_files = []
    unread_files = []
    for path in net_files:
        cur_ver = ver_files.get(path)
        if cur_ver and eff_files.get(path) == cur_ver:
            read_files.append(path)
        elif path in stale_map:
            stale_files.append(path)
        else:
            unread_files.append(path)
    return {
        "total": len(net_files),
        "read": read_files,
        "unread": unread_files,
        "stale": stale_files,
    }


def pick_pr_slug(pr_number, entries_by_slug, *, allow_new=False):
    matches = sorted(
        slug
        for slug, info in entries_by_slug.items()
        if isinstance(info, dict) and info.get("pr") == pr_number
    )
    if matches:
        for preferred in (f"pr-{pr_number}", f"github-pr-{pr_number}"):
            if preferred in matches:
                return preferred
        return matches[0]
    if allow_new:
        slug = f"pr-{pr_number}"
        if slug in entries_by_slug:
            slug = f"github-pr-{pr_number}"
        return slug
    return None


def _stored_file_progress(stored, repo, base, head):
    if not (repo and base and head and Path(repo).is_dir()):
        return 0, 0
    stored_reviewed = stored.get("reviewed")
    stored_files = stored_reviewed.get("files") if isinstance(stored_reviewed, dict) else None
    if not isinstance(stored_files, dict) or not stored_files:
        return 0, 0
    try:
        stats = diff_stats(repo, base, head)
        if not stats:
            return 0, 0
        commits = list(history(repo, base, head, include_stats=False))
        latest_files = {path: c["sha"] for c in commits for path in c["files"]}
        reviewed = sum(
            1 for path in stats if latest_files.get(path) and stored_files.get(path) == latest_files[path]
        )
        return reviewed, len(stats)
    except ERRORS:
        return 0, 0


def read_review_summary(file, *, fallback_repo=None):
    try:
        mtime = file.stat().st_mtime
        with closing(sqlite3.connect(file.as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
            row = db.execute("SELECT data FROM review WHERE id=1").fetchone()
            if not row:
                return None
            stored = json.loads(row[0])
    except (sqlite3.Error, ValueError, KeyError, OSError):
        return None
    source = stored.get("source")
    if not isinstance(source, dict):
        return None
    pr_num = source.get("pr")
    last_pr = stored.get("last_pr")
    last_pr_ok = isinstance(last_pr, list) and len(last_pr) >= 2 and last_pr[0] and last_pr[1]
    last_pr_title = (
        last_pr[2]
        if isinstance(last_pr, list) and len(last_pr) >= 3 and isinstance(last_pr[2], str) and last_pr[2]
        else None
    )
    raw_meta = stored.get("pr_meta")
    pr_state = _opt_str(raw_meta.get("state")) if isinstance(raw_meta, dict) else None
    pr_archived = bool(raw_meta.get("isArchived")) if isinstance(raw_meta, dict) else False
    raw_repo = source.get("repo")
    repo = raw_repo if raw_repo and Path(raw_repo).is_dir() else fallback_repo
    base_ref = None if pr_num else source.get("base")
    head_ref = None if pr_num else source.get("head")
    if pr_num:
        base, head = (last_pr[0], last_pr[1]) if last_pr_ok else (None, None)
    else:
        pair = resolve_local_range(repo, base_ref, head_ref)
        base, head = pair if pair else (None, None)
    items = stored.get("items")
    if not isinstance(items, list):
        items = []
    counts = comment_counts(stored.get("comments", []))
    reviewed_files, total_files = _stored_file_progress(stored, repo, base, head)
    return {
        "title": source.get("title") or (last_pr_title if pr_num else None) or file.stem,
        "pr": pr_num,
        "pr_state": pr_state,
        "pr_archived": pr_archived,
        "pr_bot": bool(isinstance(raw_meta, dict) and raw_meta.get("isBot")),
        "head": head,
        "topics": len({i["group"] for i in items if isinstance(i, dict) and "group" in i}),
        "notes": counts["open"],
        "awaiting_human": counts["awaiting_human"],
        "awaiting_agent": counts["needs_reply"],
        "reviewed_files": reviewed_files,
        "total_files": total_files,
        "updated_at": int(mtime),
        "updated_at_iso": datetime.fromtimestamp(mtime, timezone.utc).isoformat(),
    }


_SUMMARY_PR_META_KEYS = ("state", "isDraft", "isArchived", "mergeable", "reviewDecision")


def summarize_state(state):
    files = file_progress(state)
    covered_commits = {sha for item in state.get("items", []) for sha in item.get("commits", ())}
    uncovered_commits = [c["sha"] for c in state.get("commits", []) if c["sha"] not in covered_commits]
    counts = comment_counts(state.get("comments", []))
    summary = {
        "review": state["review"],
        "title": state["title"],
        "base": state["base"],
        "head": state["head"],
        "files": files,
        "items": {
            "total": len(state.get("items", [])),
            "uncovered_commits": uncovered_commits,
        },
        "comments": counts,
        "ready": not files["unread"] and not files["stale"] and not counts["open"],
    }
    pr_num = state.get("pr")
    if pr_num is not None:
        raw_meta = state.get("pr_meta")
        meta = raw_meta if isinstance(raw_meta, dict) else {}
        summary["pr"] = pr_num
        summary["pr_meta"] = {key: meta.get(key, DEFAULT_PR_META[key]) for key in _SUMMARY_PR_META_KEYS}
    return summary


def _read_db_source(file):
    try:
        with closing(sqlite3.connect(file.as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
            row = db.execute("SELECT data FROM review WHERE id=1").fetchone()
            if not row:
                return None
            return json.loads(row[0]).get("source")
    except (sqlite3.Error, ValueError, KeyError, OSError):
        return None


def _iter_review_dbs(common):
    store = common / "show-me-change"
    if not store.is_dir():
        return []
    found = []
    for entry in sorted(store.iterdir(), key=lambda p: p.name):
        if entry.is_file() and entry.name.endswith(".sqlite3"):
            slug = entry.name[:-8]
            if SLUG_RE.fullmatch(slug):
                found.append((slug, entry))
    return found


def resolve_review_by_pr(repo, pr_number, *, for_init=False):
    common, toplevel = _repo_dirs(repo)
    entries = {slug: _read_db_source(db_file) for slug, db_file in _iter_review_dbs(common)}
    slug = pick_pr_slug(pr_number, entries, allow_new=for_init)
    if slug is None:
        raise LookupError(f"未找到绑定 PR #{pr_number} 的审阅")
    return Review(repo, slug, common_dir=common, toplevel=toplevel)


def list_reviews(repo):
    common, toplevel = _repo_dirs(repo)
    rows = []
    for slug, db_file in _iter_review_dbs(common):
        info = read_review_summary(db_file, fallback_repo=str(toplevel))
        if info is None:
            continue
        rows.append(
            {
                "review": slug,
                "pr": info["pr"],
                "title": info["title"],
                "head": info["head"],
                "reviewed_files": info["reviewed_files"],
                "total_files": info["total_files"],
                "open_comments": info["notes"],
                "needs_reply": info["awaiting_agent"],
                "awaiting_human": info["awaiting_human"],
                "updated_at": info["updated_at_iso"],
            }
        )
    rows.sort(key=lambda r: (r["updated_at"], r["review"]), reverse=True)
    return rows


def _read_json_arg(spec):
    if spec == "-":
        return json.loads(sys.stdin.read())
    return json.loads(Path(spec).read_bytes())


def _match_commit(commit_sha, query):
    if len(query) >= 7 and re.fullmatch(r"[0-9a-fA-F]+", query):
        return commit_sha.startswith(query.lower())
    return commit_sha == query


def main():
    parser = argparse.ArgumentParser(
        description="Local interactive code review CLI for Git branches and GitHub PRs."
    )
    parser.add_argument("--repo", default=".", help="Git repository path (default: current directory)")
    parser.add_argument("--review", help="Review slug (required unless using --pr or list)")
    parser.add_argument(
        "--pr", dest="target_pr", type=int, help="Target the review bound to GitHub PR number"
    )
    commands = parser.add_subparsers(dest="command", required=True)

    commands.add_parser("list", help="List all reviews in the repository")

    init = commands.add_parser("init", help="Initialize or reconfigure a review")
    init.add_argument("--base", help="Base Git ref for local comparison")
    init.add_argument("--head", help="Head Git ref for local comparison")
    init.add_argument("--title", help="Review title")
    init.add_argument("--pr", dest="init_pr", type=int, help="GitHub PR number")

    status_cmd = commands.add_parser("status", help="Show full review state or compact summary")
    status_cmd.add_argument("--summary", action="store_true", help="Output compact agent summary JSON")

    update_cmd = commands.add_parser(
        "update", help="Publish illustrated scenes or edit outline items from JSON or stdin '-'",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""Scene snapshot: update scene.json --replace --image flow.png
{"head":"HEAD_SHA","scenes":[{
  "id":"order","title":"为什么不能只看最后一步？","context":"一次作业先探测再移动。",
  "visual":{"image":"flow.png","alt":"探测接触后继续移动，两步结果汇总到整单"},
  "annotations":[{
    "id":"receipt","label":"汇总回执","x":75,"y":60,"text":"末步成功不能覆盖前一步的未到位。",
    "commits":["FULL_SHA"],"files":["runtime.py","test_runtime.py"]
  }],"outcome":"整单仍记为未到位。"
}]}
Use distinct titles, stable scene IDs and globally unique annotation IDs.
Reserve space in the PNG (5 MiB, 16 MP max) for short labels at x/y percentages
from the top left. Map each annotation to changed files, including related tests.
See references/scene-review-spec.md.""",
    )
    update_cmd.add_argument("file", help="JSON file path or '-' to read from stdin")
    update_cmd.add_argument(
        "--image", type=Path, action="append", default=[],
        help="Import a PNG for scenes (repeatable, --replace only). Reference by basename in visual.image.",
    )
    update_cmd.add_argument("--replace", action="store_true", help="Replace all existing outline items")
    update_cmd.add_argument("--expected-head", help="Expected HEAD SHA (overrides payload head)")

    comments = commands.add_parser("comments", help="Query review comment threads")
    comments.add_argument("--open", action="store_true", help="Only unresolved comments")
    comments.add_argument("--commit", help="Filter by full SHA or >=7-char SHA prefix")
    comments.add_argument("--outdated", action="store_true", help="Only outdated comments")
    comments.add_argument(
        "--needs-reply", action="store_true", help="Only unresolved comments awaiting agent reply"
    )
    comments.add_argument(
        "--awaiting-human", action="store_true", help="Only unresolved comments awaiting human follow-up"
    )
    comments.add_argument("--file", help="Filter by repo-relative file path")
    comments.add_argument("--item", help="Filter by outline item ID")

    reply_cmd = commands.add_parser("reply", help="Reply to a comment thread as agent")
    reply_cmd.add_argument("id", type=int, help="Comment ID")
    reply_cmd.add_argument("--body", help="Reply text")
    reply_cmd.add_argument("--body-file", help="Read reply text from file path or '-' for stdin")
    reply_cmd.add_argument("--resolve", action="store_true", help="Also resolve the thread after replying")

    for action, desc in (
        ("resolve", "Resolve one or more comment threads"),
        ("reopen", "Reopen one or more resolved comment threads"),
        ("delete", "Delete one or more resolved comment threads"),
    ):
        command = commands.add_parser(action, help=desc)
        command.add_argument("ids", metavar="id", type=int, nargs="+", help="One or more comment IDs")

    batch_cmd = commands.add_parser(
        "batch", help="Execute multiple reply/resolve/reopen/delete operations atomically"
    )
    batch_cmd.add_argument("file", help="JSON file path or '-' to read from stdin")

    server = commands.add_parser("serve", help="Start the local HTTP review server")
    server.add_argument("--port", type=int, default=0, help="Port to listen on (default: ephemeral)")
    server.add_argument(
        "--host",
        choices=("127.0.0.1", "0.0.0.0"),
        default="127.0.0.1",
        help="Listen locally by default. 0.0.0.0 accepts local and Tailscale IPv4 clients.",
    )
    args = parser.parse_args()

    if args.command == "list":
        return list_reviews(args.repo)

    if args.review and args.target_pr is not None:
        parser.error("--review 与全局 --pr 不能同时使用")
    if args.target_pr is not None and args.target_pr < 1:
        parser.error("--pr 需要正整数")
    if not args.review and args.target_pr is None:
        parser.error("请提供 --review 或 --pr")

    if args.target_pr is not None:
        review = resolve_review_by_pr(args.repo, args.target_pr, for_init=(args.command == "init"))
    else:
        review = Review(args.repo, args.review)

    if args.command == "init":
        pr_num = args.init_pr
        if args.target_pr is not None:
            if pr_num is not None and pr_num != args.target_pr:
                parser.error("全局 --pr 与 init --pr 不一致")
            pr_num = args.target_pr
        if pr_num is None:
            if not all(map(text, (args.base, args.head, args.title))):
                parser.error("请提供 --base、--head 和 --title，或指定 --pr")
        elif pr_num < 1 or args.base or args.head:
            parser.error("--pr 需要正整数，不能与 --base 或 --head 同用")
        source = {
            "repo": review.repo,
            "base": args.base,
            "head": args.head,
            "title": args.title,
            "pr": pr_num,
        }
        with review.state(write=True, source=source, include_stats=True) as state:
            return state
    if args.command == "update":
        payload = _read_json_arg(args.file)
        images = read_scene_images(args.image)
        with review.state(write=True) as state:
            return update(state, payload, replace=args.replace, expected_head=args.expected_head, images=images)
    if args.command == "comments":
        with review.state(local=True) as state:
            return [
                c
                for c in state["comments"]
                if (not args.open or not c["resolved"])
                and (not args.commit or _match_commit(c["commit"], args.commit))
                and (not args.outdated or c["outdated"])
                and (not args.needs_reply or (not c["resolved"] and c["last_author"] == "user"))
                and (not args.awaiting_human or (not c["resolved"] and c["last_author"] == "agent"))
                and (args.file is None or c.get("file") == args.file)
                and (args.item is None or c.get("item") == args.item)
            ]
    if args.command == "reply":
        if (args.body is None) == (args.body_file is None):
            parser.error("请提供 --body 或 --body-file（二选一）")
        if args.body_file is not None:
            body = (
                sys.stdin.read()
                if args.body_file == "-"
                else Path(args.body_file).read_text(encoding="utf-8")
            )
        else:
            body = args.body
        with review.state(write=True, local=True) as state:
            note = edit_comment(state, args.id, {"reply": body}, "agent")
            if args.resolve:
                note = edit_comment(state, args.id, {"resolved": True}, "agent")
            return note
    if args.command in {"resolve", "reopen", "delete"}:
        change = {"delete": True} if args.command == "delete" else {"resolved": args.command == "resolve"}
        with review.state(write=True, local=True) as state:
            results = [edit_comment(state, cid, change, "agent") for cid in args.ids]
            return results[0] if len(results) == 1 else results
    if args.command == "batch":
        payload = _read_json_arg(args.file)
        with review.state(write=True, local=True) as state:
            return batch_comments(state, payload, "agent")
    if args.command == "status":
        with review.state(refresh=True, include_stats=True) as state:
            return summarize_state(state) if args.summary else state
    serve(review, args.host, args.port)


ERRORS = (OSError, TypeError, ValueError, LookupError, RuntimeError, sqlite3.Error, subprocess.TimeoutExpired)

if __name__ == "__main__":
    try:
        print(json.dumps(main(), ensure_ascii=False))
    except ERRORS as exc:
        sys.exit(str(exc))
