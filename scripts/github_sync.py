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
        headRefOid
        baseRefOid
        additions
        deletions
        changedFiles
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
        page = response["data"]["repository"]["pullRequests"]
        return page["nodes"], page["pageInfo"]
    except (subprocess.SubprocessError, OSError, KeyError, ValueError, TypeError, AttributeError) as exc:
        raise RuntimeError("无法读取 GitHub 上的 PR") from exc


def sync(repo: str, previous: list[dict] | None = None) -> list[dict]:
    if not _REPO_RE.fullmatch(repo):
        raise RuntimeError("仓库名称应为 owner/repo")
    owner, name = repo.split("/")
    rows = {pr["number"]: pr for pr in previous or []}
    latest = max((pr["updatedAt"] for pr in rows.values()), default="")
    cursor = None
    cursors = set()
    while True:
        nodes, info = _fetch_page(owner, name, cursor)
        for pr in nodes:
            if (
                pr.get("state") not in _STATES
                or not isinstance(pr.get("number"), int)
                or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:]+Z", pr.get("updatedAt", ""))
            ):
                raise RuntimeError("GitHub 返回的 PR 不完整")
            pr["author"] = (pr.get("author") or {}).get("login", "")
            if pr["updatedAt"] >= rows.get(pr["number"], {}).get("updatedAt", ""):
                rows[pr["number"]] = pr
        if not info["hasNextPage"] or any(p["updatedAt"] < latest for p in nodes):
            break
        cursor = info["endCursor"]
        if not nodes or not cursor or cursor in cursors:
            raise RuntimeError("GitHub 分页未能继续")
        cursors.add(cursor)
    return sorted(rows.values(), key=lambda p: (p["updatedAt"], p["number"]), reverse=True)
