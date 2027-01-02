from __future__ import annotations

import gzip
import http.client
import json
import os
import queue
import re
import shutil
import ssl
import subprocess
from dataclasses import dataclass
from threading import Lock
from time import monotonic

_REPO_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*/(?!\.{1,2}$)[A-Za-z0-9._][A-Za-z0-9._-]*$")
_STATES = frozenset({"OPEN", "CLOSED", "MERGED"})
_PAGE_SIZE = 100
_INCREMENTAL_PAGE_SIZE = 15
_TIMEOUT_SECONDS = 30
_PENDING_MERGE_STATES = frozenset({None, "", "UNKNOWN", "BLOCKED", "UNSTABLE"})
_SUBPROCESS_RUN = subprocess.run
_PROXY_ENV_KEYS = ("HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy")
_TOKEN_TTL = 900.0
_TOKEN_LOCK = Lock()
_TOKEN_CACHE: tuple[str, int, float, str] | None = None
_SSL_CONTEXT = ssl.create_default_context()
_CONN_POOL: queue.LifoQueue[http.client.HTTPSConnection] = queue.LifoQueue(maxsize=12)

_REPOSITORIES = """
query($pageSize: Int!, $after: String) {
  viewer {
    id
    repositories(first: $pageSize, after: $after, affiliations: [OWNER, COLLABORATOR, ORGANIZATION_MEMBER]) {
      pageInfo { hasNextPage endCursor }
      nodes {
        id
        nameWithOwner
        isArchived
        pushedAt
        pullRequests(first: 1, orderBy: {field: UPDATED_AT, direction: DESC}) {
          totalCount
          nodes { updatedAt }
        }
        open: pullRequests(first: $pageSize, states: [OPEN], orderBy: {field: UPDATED_AT, direction: DESC}) {
          totalCount
          nodes { number title state isDraft updatedAt author { __typename login } }
        }
      }
    }
  }
}
""".strip()

_PR_FIELDS = """
        number
        title
        url
        state
        isDraft
        updatedAt
        additions
        deletions
        changedFiles
        baseRefName
        headRefName
        isCrossRepository
        mergeable
        mergeStateStatus
        reviewDecision
        author { __typename login }
""".strip()

_QUERY = f"""
query($owner: String!, $name: String!, $pageSize: Int!, $after: String) {{
  repository(owner: $owner, name: $name) {{
    isArchived
    pullRequests(
      first: $pageSize
      after: $after
      states: [OPEN, CLOSED, MERGED]
      orderBy: {{field: UPDATED_AT, direction: DESC}}
    ) {{
      pageInfo {{
        hasNextPage
        endCursor
      }}
      nodes {{
        {_PR_FIELDS}
      }}
    }}
  }}
}}
""".strip()

_OPEN_QUERY = f"""
query($owner: String!, $name: String!, $pageSize: Int!, $after: String) {{
  repository(owner: $owner, name: $name) {{
    isArchived
    pullRequests(
      first: $pageSize
      after: $after
      states: [OPEN]
      orderBy: {{field: UPDATED_AT, direction: DESC}}
    ) {{
      pageInfo {{
        hasNextPage
        endCursor
      }}
      nodes {{
        {_PR_FIELDS}
      }}
    }}
  }}
}}
""".strip()


@dataclass(frozen=True)
class Repository:
    viewer_id: str
    id: str
    pull_count: int
    archived: bool = False
    latest: str = ""
    open_prs: list[dict] | None = None
    more_open: bool = False
    pushed_at: str = ""

    @property
    def complete_open(self):
        return self.open_prs is not None and not self.more_open

    def unchanged_history(self, previous):
        return (
            self.complete_open and not self.open_prs
            and bool(self.latest)
            and len(previous) == self.pull_count
            and previous[0]["updatedAt"] == self.latest
            and all(
                pr["state"] != "OPEN" and pr.get("repoArchived") == self.archived and "isBot" in pr
                for pr in previous
            )
        )

    def _matches_open_and_history_shape(self, previous):
        if (
            not self.complete_open
            or not self.latest
            or len(previous) != self.pull_count
            or previous[0]["updatedAt"] != self.latest
        ):
            return None
        if not all(pr.get("repoArchived") == self.archived and "isBot" in pr for pr in previous):
            return None
        cached_open = {pr["number"]: pr for pr in previous if pr.get("state") == "OPEN"}
        if len(cached_open) != len(self.open_prs):
            return None
        for pr in self.open_prs:
            prior = cached_open.get(pr["number"])
            if prior is None:
                return None
            if (
                prior.get("title") != pr.get("title")
                or prior.get("state") != pr.get("state")
                or prior.get("isDraft") != pr.get("isDraft")
                or prior.get("updatedAt") != pr.get("updatedAt")
                or prior.get("isBot") != pr.get("isBot")
            ):
                return None
        return cached_open

    def open_only_refreshable(self, previous):
        return bool(self.open_prs) and self._matches_open_and_history_shape(previous) is not None

    def unchanged(self, previous, pushed_at=""):
        if self.unchanged_history(previous):
            return True
        if not self.pushed_at or pushed_at != self.pushed_at:
            return False
        cached_open = self._matches_open_and_history_shape(previous)
        if cached_open is None:
            return False
        for pr in self.open_prs:
            prior = cached_open[pr["number"]]
            if not {"mergeStateStatus", "baseRefName", "isCrossRepository"} <= prior.keys():
                return False
            if prior.get("mergeStateStatus") in _PENDING_MERGE_STATES:
                return False
        return True


def _is_native_gh_binary(path: str) -> tuple[str, int] | None:
    try:
        resolved = os.path.realpath(path)
        st = os.stat(resolved)
        with open(resolved, "rb") as fh:
            head = fh.read(4)
    except OSError:
        return None
    if head.startswith(b"#!") or len(head) < 2:
        return None
    return resolved, st.st_mtime_ns


def _direct_token() -> str | None:
    global _TOKEN_CACHE
    if subprocess.run is not _SUBPROCESS_RUN:
        return None
    host = os.environ.get("GH_HOST", "").strip().lower()
    if host and host != "github.com":
        return None
    if any(os.environ.get(key) for key in _PROXY_ENV_KEYS):
        return None
    gh_path = shutil.which("gh")
    if not gh_path:
        return None
    native = _is_native_gh_binary(gh_path)
    if native is None:
        return None
    resolved, mtime_ns = native
    now = monotonic()
    with _TOKEN_LOCK:
        if (
            _TOKEN_CACHE is not None
            and _TOKEN_CACHE[0] == resolved
            and _TOKEN_CACHE[1] == mtime_ns
            and now < _TOKEN_CACHE[2]
        ):
            return _TOKEN_CACHE[3]
    try:
        proc = _SUBPROCESS_RUN(
            [resolved, "auth", "token"],
            check=True,
            capture_output=True,
            text=True,
            timeout=10,
            env={**os.environ, "GH_PROMPT_DISABLED": "1"},
        )
        token = proc.stdout.strip()
    except (subprocess.SubprocessError, OSError):
        return None
    if not token:
        return None
    with _TOKEN_LOCK:
        _TOKEN_CACHE = (resolved, mtime_ns, monotonic() + _TOKEN_TTL, token)
    return token


def _invalidate_token():
    global _TOKEN_CACHE
    with _TOKEN_LOCK:
        _TOKEN_CACHE = None


def _borrow_conn() -> http.client.HTTPSConnection:
    try:
        return _CONN_POOL.get_nowait()
    except queue.Empty:
        return http.client.HTTPSConnection("api.github.com", timeout=_TIMEOUT_SECONDS, context=_SSL_CONTEXT)


def _return_conn(conn: http.client.HTTPSConnection) -> None:
    try:
        _CONN_POOL.put_nowait(conn)
    except queue.Full:
        conn.close()


def direct_graphql(query: str, variables: dict | None = None):
    token = _direct_token()
    if not token:
        return None
    payload = json.dumps({"query": query, "variables": variables or {}}, separators=(",", ":")).encode()
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "Accept": "application/json",
        "Accept-Encoding": "gzip",
        "User-Agent": "show-me-change",
    }
    for attempt in range(2):
        conn = _borrow_conn()
        reused = conn.sock is not None
        try:
            conn.request("POST", "/graphql", body=payload, headers=headers)
            resp = conn.getresponse()
            raw = resp.read()
            status = resp.status
            enc = resp.getheader("Content-Encoding", "")
            conn_hdr = (resp.getheader("Connection") or "").lower()
            if conn_hdr == "close":
                conn.close()
            else:
                _return_conn(conn)
        except (http.client.HTTPException, OSError):
            conn.close()
            if reused and attempt == 0:
                continue
            return None
        if status == 401:
            _invalidate_token()
            return None
        if status != 200:
            raise RuntimeError("无法读取 GitHub 数据")
        try:
            if enc.lower() == "gzip":
                raw = gzip.decompress(raw)
            response = json.loads(raw)
        except (OSError, ValueError, TypeError) as exc:
            raise RuntimeError("无法读取 GitHub 数据") from exc
        if not isinstance(response, dict) or response.get("errors"):
            raise RuntimeError("GitHub 返回了不完整的结果")
        if "data" not in response:
            raise RuntimeError("无法读取 GitHub 数据")
        return response["data"]
    return None


def _graphql(query, cursor, page_size=_PAGE_SIZE, **fields):
    variables = {"pageSize": page_size, **fields}
    if cursor:
        variables["after"] = cursor
    direct = direct_graphql(query, variables)
    if direct is not None:
        return direct
    command = ["gh", "api", "graphql", "-f", f"query={query}", "-F", f"pageSize={page_size}"]
    for key, value in fields.items():
        command.extend(["-f", f"{key}={value}"])
    if cursor:
        command.extend(["-f", f"after={cursor}"])
    try:
        raw = subprocess.run(
            command,
            check=True,
            capture_output=True,
            timeout=_TIMEOUT_SECONDS,
            env={**os.environ, "GH_PROMPT_DISABLED": "1"},
        )
        response = json.loads(raw.stdout)
        if response.get("errors"):
            raise RuntimeError("GitHub 返回了不完整的结果")
        return response["data"]
    except (subprocess.SubprocessError, OSError, KeyError, ValueError, TypeError, AttributeError) as exc:
        raise RuntimeError("无法读取 GitHub 数据") from exc


def _next_cursor(page, seen):
    info = page["pageInfo"]
    if not info["hasNextPage"]:
        return None
    cursor = info["endCursor"]
    if not page["nodes"] or not cursor or cursor in seen:
        raise RuntimeError("GitHub 分页未能继续")
    seen.add(cursor)
    return cursor


def _normalize_pr(pr, archived):
    if (
        pr.get("state") not in _STATES
        or not isinstance(pr.get("number"), int)
        or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:]+Z", pr.get("updatedAt", ""))
    ):
        raise RuntimeError("GitHub 返回的 PR 不完整")
    author = pr.get("author") or {}
    pr["author"] = author.get("login", "")
    pr["isBot"] = author.get("__typename") == "Bot"
    if archived is not None:
        pr["repoArchived"] = archived
    return pr


def repositories() -> dict[str, Repository]:
    repos = {}
    seen = set()
    cursor = viewer_id = None
    while True:
        try:
            viewer = _graphql(_REPOSITORIES, cursor)["viewer"]
            if not isinstance(viewer["id"], str) or not viewer["id"]:
                raise RuntimeError("GitHub 返回的账号 ID 无效")
            if viewer_id and viewer["id"] != viewer_id:
                raise RuntimeError("GitHub 账号在分页期间变更")
            viewer_id = viewer["id"]
            page = viewer["repositories"]
            for node in page["nodes"]:
                name = node["nameWithOwner"]
                count = node["pullRequests"]["totalCount"]
                if not _REPO_RE.fullmatch(name) or not isinstance(count, int) or count < 0:
                    raise RuntimeError("GitHub 返回的仓库信息不完整")
                if not isinstance(node["id"], str) or not node["id"]:
                    raise RuntimeError("GitHub 返回的仓库 ID 无效")
                archived = node.get("isArchived", False)
                pushed_at = node.get("pushedAt") or ""
                if not isinstance(pushed_at, str):
                    pushed_at = ""
                recent = node["pullRequests"].get("nodes") or []
                latest = recent[0]["updatedAt"] if recent else ""
                opened = node.get("open")
                open_prs = None
                more_open = False
                if opened:
                    open_prs = [_normalize_pr(pr, archived) for pr in opened["nodes"]]
                    more_open = len(open_prs) < opened["totalCount"]
                repos[name] = Repository(
                    viewer_id, node["id"], count, archived, latest, open_prs, more_open, pushed_at
                )
            cursor = _next_cursor(page, seen)
        except (KeyError, TypeError, AttributeError) as exc:
            raise RuntimeError("GitHub 返回的仓库列表不完整") from exc
        if not cursor:
            return repos


def _fetch_page(owner, name, cursor, seen, page_size=_PAGE_SIZE, query=_QUERY):
    try:
        repo = _graphql(query, cursor, page_size=page_size, owner=owner, name=name)["repository"]
        page = repo["pullRequests"]
        return page["nodes"], _next_cursor(page, seen), repo.get("isArchived")
    except (KeyError, TypeError, AttributeError) as exc:
        raise RuntimeError("GitHub 返回的 PR 列表不完整") from exc


def sync_open(repo: str, previous: list[dict]) -> list[dict]:
    if not _REPO_RE.fullmatch(repo):
        raise RuntimeError("仓库名称应为 owner/repo")
    owner, name = repo.split("/")
    rows = {pr["number"]: pr for pr in previous}
    cursor = None
    cursors = set()
    repo_archived = None
    while True:
        nodes, cursor, page_archived = _fetch_page(
            owner, name, cursor, cursors, page_size=_PAGE_SIZE, query=_OPEN_QUERY
        )
        if page_archived is not None:
            repo_archived = page_archived
        for pr in nodes:
            _normalize_pr(pr, page_archived)
            rows[pr["number"]] = pr
        if not cursor:
            break
    if repo_archived is not None:
        rows = {
            num: (pr if pr.get("repoArchived") is repo_archived else {**pr, "repoArchived": repo_archived})
            for num, pr in rows.items()
        }
    return sorted(rows.values(), key=lambda p: (p["updatedAt"], p["number"]), reverse=True)


def sync(repo: str, previous: list[dict] | None = None) -> list[dict]:
    if not _REPO_RE.fullmatch(repo):
        raise RuntimeError("仓库名称应为 owner/repo")
    owner, name = repo.split("/")
    rows = {pr["number"]: pr for pr in previous or []}
    latest = max((pr["updatedAt"] for pr in rows.values()), default="")
    missing_metadata = {
        num
        for num, pr in rows.items()
        if "isBot" not in pr
        or (
            pr.get("state") == "OPEN"
            and not {"mergeStateStatus", "baseRefName", "isCrossRepository"} <= pr.keys()
        )
    }
    cursor = None
    cursors = set()
    repo_archived = None
    first_page_size = _INCREMENTAL_PAGE_SIZE if (rows and not missing_metadata) else _PAGE_SIZE
    page_num = 0
    while True:
        page_size = first_page_size if page_num == 0 else _PAGE_SIZE
        page_num += 1
        nodes, cursor, page_archived = _fetch_page(owner, name, cursor, cursors, page_size=page_size)
        if page_archived is not None:
            repo_archived = page_archived
        for pr in nodes:
            _normalize_pr(pr, page_archived)
            missing_metadata.discard(pr["number"])
            if pr["updatedAt"] >= rows.get(pr["number"], {}).get("updatedAt", ""):
                rows[pr["number"]] = pr
        if not cursor or (not missing_metadata and any(p["updatedAt"] < latest for p in nodes)):
            break
    if repo_archived is not None:
        rows = {
            num: (pr if pr.get("repoArchived") is repo_archived else {**pr, "repoArchived": repo_archived})
            for num, pr in rows.items()
        }
    return sorted(rows.values(), key=lambda p: (p["updatedAt"], p["number"]), reverse=True)
