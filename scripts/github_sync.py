from __future__ import annotations

import json
import os
import re
import subprocess
from dataclasses import dataclass

_REPO_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*/(?!\.{1,2}$)[A-Za-z0-9._][A-Za-z0-9._-]*$")
_STATES = frozenset({"OPEN", "CLOSED", "MERGED"})
_PAGE_SIZE = 100
_TIMEOUT_SECONDS = 30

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

_QUERY = """
query($owner: String!, $name: String!, $pageSize: Int!, $after: String) {
  repository(owner: $owner, name: $name) {
    isArchived
    pullRequests(
      first: $pageSize
      after: $after
      states: [OPEN, CLOSED, MERGED]
      orderBy: {field: UPDATED_AT, direction: DESC}
    ) {
      pageInfo {
        hasNextPage
        endCursor
      }
      nodes {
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
      }
    }
  }
}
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


def _graphql(query, cursor, **fields):
    command = ["gh", "api", "graphql", "-f", f"query={query}", "-F", f"pageSize={_PAGE_SIZE}"]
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
                recent = node["pullRequests"].get("nodes") or []
                latest = recent[0]["updatedAt"] if recent else ""
                opened = node.get("open")
                open_prs = None
                more_open = False
                if opened:
                    open_prs = [_normalize_pr(pr, archived) for pr in opened["nodes"]]
                    more_open = len(open_prs) < opened["totalCount"]
                repos[name] = Repository(viewer_id, node["id"], count, archived, latest, open_prs, more_open)
            cursor = _next_cursor(page, seen)
        except (KeyError, TypeError, AttributeError) as exc:
            raise RuntimeError("GitHub 返回的仓库列表不完整") from exc
        if not cursor:
            return repos


def _fetch_page(owner, name, cursor, seen):
    try:
        repo = _graphql(_QUERY, cursor, owner=owner, name=name)["repository"]
        page = repo["pullRequests"]
        return page["nodes"], _next_cursor(page, seen), repo.get("isArchived")
    except (KeyError, TypeError, AttributeError) as exc:
        raise RuntimeError("GitHub 返回的 PR 列表不完整") from exc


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
    while True:
        nodes, cursor, page_archived = _fetch_page(owner, name, cursor, cursors)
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
