from __future__ import annotations

import json
import os
import re
import subprocess

_REPO_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*/(?!\.{1,2}$)[A-Za-z0-9._][A-Za-z0-9._-]*$")
_STATES = frozenset({"OPEN", "CLOSED", "MERGED"})
_PAGE_SIZE = 100
_TIMEOUT_SECONDS = 30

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
        author {
          login
        }
      }
    }
  }
}
""".strip()


def _fetch_page(owner, name, cursor):
    command = [
        "gh",
        "api",
        "graphql",
        "-f",
        f"query={_QUERY}",
        "-f",
        f"owner={owner}",
        "-f",
        f"name={name}",
        "-F",
        f"pageSize={_PAGE_SIZE}",
    ]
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
        repo_data = response["data"]["repository"]
        page = repo_data["pullRequests"]
        repo_archived = bool(repo_data["isArchived"]) if "isArchived" in repo_data else None
        return page["nodes"], page["pageInfo"], repo_archived
    except (subprocess.SubprocessError, OSError, KeyError, ValueError, TypeError, AttributeError) as exc:
        raise RuntimeError("无法读取 GitHub 上的 PR") from exc


def sync(repo: str, previous: list[dict] | None = None) -> list[dict]:
    if not _REPO_RE.fullmatch(repo):
        raise RuntimeError("仓库名称应为 owner/repo")
    owner, name = repo.split("/")
    rows = {pr["number"]: pr for pr in previous or []}
    latest = max((pr["updatedAt"] for pr in rows.values()), default="")
    missing_open = {
        num
        for num, pr in rows.items()
        if pr.get("state") == "OPEN" and ("mergeStateStatus" not in pr or "baseRefName" not in pr or "isCrossRepository" not in pr)
    }
    cursor = None
    cursors = set()
    repo_archived = None
    while True:
        nodes, info, page_archived = _fetch_page(owner, name, cursor)
        if page_archived is not None:
            repo_archived = page_archived
        for pr in nodes:
            if (
                pr.get("state") not in _STATES
                or not isinstance(pr.get("number"), int)
                or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:]+Z", pr.get("updatedAt", ""))
            ):
                raise RuntimeError("GitHub 返回的 PR 不完整")
            pr["author"] = (pr.get("author") or {}).get("login", "")
            if page_archived is not None:
                pr["repoArchived"] = page_archived
            missing_open.discard(pr["number"])
            if pr["updatedAt"] >= rows.get(pr["number"], {}).get("updatedAt", ""):
                rows[pr["number"]] = pr
        if not info["hasNextPage"] or (not missing_open and any(p["updatedAt"] < latest for p in nodes)):
            break
        cursor = info["endCursor"]
        if not nodes or not cursor or cursor in cursors:
            raise RuntimeError("GitHub 分页未能继续")
        cursors.add(cursor)
    if repo_archived is not None:
        rows = {
            num: (pr if pr.get("repoArchived") is repo_archived else {**pr, "repoArchived": repo_archived})
            for num, pr in rows.items()
        }
    return sorted(rows.values(), key=lambda p: (p["updatedAt"], p["number"]), reverse=True)
