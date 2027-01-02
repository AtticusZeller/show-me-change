from __future__ import annotations

import copy
import json
import os
import sqlite3
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import github_sync
import hub

EXPECTED_KEYS = {
    "number",
    "title",
    "url",
    "state",
    "isDraft",
    "updatedAt",
    "additions",
    "deletions",
    "changedFiles",
    "baseRefName",
    "headRefName",
    "isCrossRepository",
    "mergeable",
    "mergeStateStatus",
    "reviewDecision",
    "author",
    "isBot",
}

FAKE_GH_SCRIPT = """#!{python}
import json
import os
import sys
from pathlib import Path

state_path = Path(os.environ["FAKE_GH_STATE"])
log_path = Path(os.environ["FAKE_GH_LOG"])
args = sys.argv[1:]

fields = {{}}
idx = 0
while idx < len(args):
    if args[idx] in ("-f", "-F") and idx + 1 < len(args):
        key, _, value = args[idx + 1].partition("=")
        fields[key] = value
        idx += 2
    else:
        idx += 1

with log_path.open("a", encoding="utf-8") as fh:
    fh.write(json.dumps({{"args": args, "fields": fields, "prompt_disabled": os.environ.get("GH_PROMPT_DISABLED")}}) + "\\n")

config = json.loads(state_path.read_text(encoding="utf-8"))
cursor_key = fields.get("after") or "__FIRST__"
responses = config["responses"]
if isinstance(responses, list):
    step_path = state_path.with_suffix(".step")
    step = int(step_path.read_text(encoding="utf-8")) if step_path.exists() else 0
    step_path.write_text(str(step + 1), encoding="utf-8")
    resp = responses[step]
else:
    resp = responses[cursor_key]

if resp.get("stderr"):
    sys.stderr.write(resp["stderr"])
if resp.get("stdout") is not None:
    stdout = resp["stdout"]
    sys.stdout.write(stdout if isinstance(stdout, str) else json.dumps(stdout))
sys.exit(resp.get("exit_code", 0))
"""


def make_node(
    number: int,
    updated_at: str,
    *,
    state: str = "OPEN",
    is_draft: bool = False,
    title: str | None = None,
    author: str | None = "octocat",
    additions: int = 10,
    deletions: int = 2,
    changed_files: int = 1,
    base_ref: str = "main",
    head_ref: str | None = None,
    is_cross_repo: bool = False,
    mergeable: str = "MERGEABLE",
    merge_state_status: str = "CLEAN",
    review_decision: str | None = None,
) -> dict:
    return {
        "number": number,
        "title": title if title is not None else f"PR #{number}",
        "url": f"https://github.com/octo/demo/pull/{number}",
        "state": state,
        "isDraft": is_draft,
        "updatedAt": updated_at,
        "additions": additions,
        "deletions": deletions,
        "changedFiles": changed_files,
        "baseRefName": base_ref,
        "headRefName": head_ref if head_ref is not None else f"feat/pr-{number}",
        "isCrossRepository": is_cross_repo,
        "mergeable": mergeable,
        "mergeStateStatus": merge_state_status,
        "reviewDecision": review_decision,
        "author": None if author is None else {"login": author, "__typename": "User"},
    }


def make_page(nodes: list[dict], *, has_next: bool = False, end_cursor: str | None = None) -> dict:
    return {
        "data": {
            "repository": {
                "pullRequests": {
                    "pageInfo": {"hasNextPage": has_next, "endCursor": end_cursor},
                    "nodes": nodes,
                }
            }
        }
    }


class GithubSyncTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self._tmp.name)
        self.bin_dir = self.tmp_dir / "bin"
        self.bin_dir.mkdir()
        self.gh_path = self.bin_dir / "gh"
        self.gh_path.write_text(FAKE_GH_SCRIPT.format(python=sys.executable), encoding="utf-8")
        self.gh_path.chmod(self.gh_path.stat().st_mode | stat.S_IXUSR)
        self.state_path = self.tmp_dir / "state.json"
        self.log_path = self.tmp_dir / "calls.jsonl"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _run_with_fake_gh(self, responses: dict | list) -> mock._patch_dict:
        self.state_path.write_text(json.dumps({"responses": responses}), encoding="utf-8")
        step_path = self.state_path.with_suffix(".step")
        if step_path.exists():
            step_path.unlink()
        if self.log_path.exists():
            self.log_path.unlink()
        env = {
            "PATH": f"{self.bin_dir}{os.pathsep}{os.environ.get('PATH', '')}",
            "FAKE_GH_STATE": str(self.state_path),
            "FAKE_GH_LOG": str(self.log_path),
        }
        return mock.patch.dict(os.environ, env, clear=False)

    def _calls(self) -> list[dict]:
        if not self.log_path.exists():
            return []
        return [json.loads(line) for line in self.log_path.read_text(encoding="utf-8").splitlines() if line]

    def test_account_inventory_includes_all_affiliations_across_pages(self):
        first = self.inventory_page("me/private", "next")
        second = self.inventory_page("team/shared")
        with self._run_with_fake_gh([first, second]):
            repos = github_sync.repositories()
        self.assertEqual(list(repos), ["me/private", "team/shared"])
        self.assertEqual(repos["team/shared"].pull_count, 3)
        calls = self._calls()
        self.assertEqual(calls[1]["fields"]["after"], "next")
        self.assertIn("affiliations: [OWNER, COLLABORATOR, ORGANIZATION_MEMBER]", calls[0]["fields"]["query"])

    @staticmethod
    def inventory_page(name, cursor=None, viewer="viewer"):
        page = {
            "pageInfo": {"hasNextPage": bool(cursor), "endCursor": cursor},
            "nodes": [{"id": name, "nameWithOwner": name, "pullRequests": {"totalCount": 3}}],
        }
        return {"stdout": {"data": {"viewer": {"id": viewer, "repositories": page}}}}

    def test_inventory_rejects_partial_or_mixed_account_pages(self):
        first = self.inventory_page("me/private", "next")
        for second in (
            {"exit_code": 1}, first, self.inventory_page("other/private", viewer="other"),
            self.inventory_page("team/.."), {"stdout": {"data": {"viewer": None}}},
        ):
            with self._run_with_fake_gh([first, second]), self.assertRaises(RuntimeError):
                github_sync.repositories()

    def test_full_sync_pagination_schema_and_deleted_author(self) -> None:
        responses = {
            "__FIRST__": {
                "stdout": make_page(
                    [
                        make_node(5, "2026-12-25T12:00:00Z", state="OPEN", is_draft=True, author="alice"),
                        make_node(4, "2026-12-25T11:00:00Z", state="MERGED", author=None),
                    ],
                    has_next=True,
                    end_cursor="cursor-1",
                )
            },
            "cursor-1": {
                "stdout": make_page(
                    [
                        make_node(3, "2026-12-25T10:00:00Z", state="CLOSED", author="bob"),
                    ],
                    has_next=True,
                    end_cursor="cursor-2",
                )
            },
            "cursor-2": {
                "stdout": make_page(
                    [
                        make_node(2, "2026-12-25T09:00:00Z", state="OPEN", author="carol"),
                    ],
                    has_next=False,
                    end_cursor="cursor-3",
                )
            },
        }
        with self._run_with_fake_gh(responses):
            items = github_sync.sync("octo/demo")

        self.assertEqual([item["number"] for item in items], [5, 4, 3, 2])
        for item in items:
            self.assertEqual(set(item.keys()), EXPECTED_KEYS)
        self.assertEqual(items[0]["isDraft"], True)
        self.assertEqual(items[0]["author"], "alice")
        self.assertEqual(items[1]["state"], "MERGED")
        self.assertEqual(items[1]["author"], "")
        self.assertEqual(items[2]["state"], "CLOSED")

        calls = self._calls()
        self.assertEqual(len(calls), 3)
        self.assertEqual(calls[0]["args"][:2], ["api", "graphql"])
        self.assertEqual(calls[0]["fields"]["owner"], "octo")
        self.assertEqual(calls[0]["fields"]["name"], "demo")
        self.assertIn("pageInfo", calls[0]["fields"]["query"])
        self.assertIn("states: [OPEN, CLOSED, MERGED]", calls[0]["fields"]["query"])
        self.assertIn("UPDATED_AT", calls[0]["fields"]["query"])
        self.assertNotIn("after", calls[0]["fields"])
        self.assertEqual(calls[1]["fields"]["after"], "cursor-1")
        self.assertEqual(calls[2]["fields"]["after"], "cursor-2")
        self.assertEqual(calls[0]["prompt_disabled"], "1")

    def test_bot_type_backfills_old_history_without_login_heuristics(self):
        user = make_node(8, "2026-12-25T12:00:00Z", author="dependabot")
        deleted = make_node(7, "2026-12-24T12:00:00Z", author=None, state="CLOSED")
        bot = make_node(1, "2026-12-01T12:00:00Z", state="MERGED")
        bot["author"] = {"__typename": "Bot", "login": "new-automation"}
        previous = [dict(user, author="dependabot", isBot=False), dict(bot, author="new-automation")]
        with self._run_with_fake_gh([
            {"stdout": make_page([user, deleted], has_next=True, end_cursor="next")},
            {"stdout": make_page([bot])},
        ]):
            rows = github_sync.sync("octo/demo", previous)
        self.assertEqual([(r["author"], r["isBot"]) for r in rows], [
            ("dependabot", False), ("", False), ("new-automation", True),
        ])
        self.assertIn("__typename", self._calls()[0]["fields"]["query"])

    def test_list_batches_open_prs_and_paginates_only_an_incomplete_repository(self):
        stamp = "2026-12-25T12:00:00Z"
        bot = dict(make_node(4, stamp), author={"login": "engineer", "__typename": "Bot"})
        first = self.inventory_page("octo/demo")
        nodes = first["stdout"]["data"]["viewer"]["repositories"]["nodes"]
        nodes[0]["open"] = {"totalCount": 2, "nodes": [bot, make_node(3, stamp)]}
        nodes.append({
            "id": "large", "nameWithOwner": "octo/large", "pullRequests": {"totalCount": 101},
            "open": {"nodes": [make_node(i, stamp) for i in range(1, 101)], "totalCount": 101},
        })
        responses = [
            first,
            {"stdout": make_page([make_node(i, stamp) for i in range(1, 101)], has_next=True, end_cursor="next")},
            {"stdout": make_page([make_node(101, stamp)])},
        ]
        with self._run_with_fake_gh(responses):
            result = subprocess.check_output([
                sys.executable, str(Path(hub.__file__)), "list", "--root", str(self.tmp_dir),
                "--data", str(self.tmp_dir / "data"), "--cache", str(self.tmp_dir / "cache"),
            ])
        rows = {r["repo"]: r["prs"] for r in json.loads(result)}
        self.assertEqual([p["number"] for p in rows["octo/demo"]], [3])
        self.assertEqual({p["number"] for p in rows["octo/large"]}, set(range(1, 102)))
        self.assertEqual([c["fields"].get("name") for c in self._calls()], [None, "large", "large"])
        self.assertFalse((self.tmp_dir / "cache").exists())

    def test_known_bot_is_hidden_with_partial_inbox_and_failed_pagination(self):
        name = "octo/demo"
        stamp = "2026-12-25T12:00:00Z"
        opened = [make_node(i, stamp) for i in range(1, 102)]
        opened[0]["author"] = {"__typename": "User", "login": "dependabot"}
        opened[1]["author"] = {"__typename": "Bot", "login": "ci"}
        opened[2]["author"] = None
        first = self.inventory_page(name)
        node = first["stdout"]["data"]["viewer"]["repositories"]["nodes"][0]
        node["open"] = {"totalCount": 3, "nodes": opened[:3]}
        key = hub.storage_key(github_sync.Repository("viewer", name, 3))
        cache = self.tmp_dir / "cache"
        cache.mkdir()
        file = cache / f"{key}.json"
        store = self.tmp_dir / "data" / key / ".git/show-me-change"
        store.mkdir(parents=True)
        for number in (1, 2, 3):
            record = {
                "source": {"pr": number}, "pr_meta": {"state": "OPEN"},
                "comments": [{"id": 1, "resolved": False, "replies": []}],
            }
            with sqlite3.connect(store / f"pr-{number}.sqlite3") as db:
                db.execute("CREATE TABLE review (id INTEGER PRIMARY KEY, data TEXT)")
                db.execute("INSERT INTO review VALUES (1, ?)", (json.dumps(record),))

        def cli(*args):
            with self._run_with_fake_gh([first, {"exit_code": 1}]):
                proc = subprocess.run([
                    sys.executable, str(Path(hub.__file__)), "--root", str(self.tmp_dir / "empty"),
                    "--cache", str(cache), "--data", str(self.tmp_dir / "data"), *args,
                ], check=True, capture_output=True)
            return json.loads(proc.stdout)

        cached = [dict(pr, author=(pr["author"] or {}).get("login", "")) for pr in opened]
        file.write_text(json.dumps({"prs": [dict(cached[0], isBot=False)], "updated": 1}))
        for flags in ([], ["--all"]):
            self.assertEqual(sorted(p["pr"] for p in cli("inbox", *flags)), [1, 3])
        self.assertEqual(sorted(p["pr"] for p in cli("inbox", "--include-bots")), [1, 2, 3])
        node["open"] = {"totalCount": 101, "nodes": opened[:100]}
        node["pullRequests"]["totalCount"] = 101
        file.write_text(json.dumps({"prs": cached, "updated": 1}))
        result = cli("list")[0]["prs"]
        self.assertEqual({p["number"] for p in result}, set(range(1, 102)) - {2})
        self.assertEqual(len(self._calls()), 2)
        self.assertEqual(len(cli("list", "--include-bots")[0]["prs"]), 101)

    def test_legacy_history_remains_visible_if_backfill_fails(self):
        name = "octo/demo"
        cache = self.tmp_dir / "cache"
        cache.mkdir()
        legacy = dict(make_node(7, "2026-12-01T01:00:00Z", state="MERGED"), author="alice")
        (cache / "demo.json").write_text(json.dumps({"prs": [legacy], "updated": 1}))
        checkout = hub.Checkout("demo", self.tmp_dir, self.tmp_dir / ".git")
        inventory = {name: github_sync.Repository("viewer", "id", 1, False, legacy["updatedAt"], [])}
        server = hub.Hub({name: checkout}, cache, inventory=inventory)
        with self._run_with_fake_gh([{"exit_code": 1}]):
            server.fetch(inventory)
        history = server.snapshot("history", slim=True)["repositories"][0]
        self.assertTrue(history["failed"])
        self.assertEqual([pr["number"] for pr in history["prs"]], [7])

    def test_unchanged_history_reuses_cache_but_reopen_and_manual_sync_revalidate(self):
        name = "octo/demo"
        stamp = "2026-12-25T12:00:00Z"
        closed = make_node(1, stamp, state="CLOSED")
        reopened = make_node(1, stamp)
        checkout = hub.Checkout("demo", self.tmp_dir, self.tmp_dir / ".git")
        cache = self.tmp_dir / "cache"
        empty = github_sync.Repository("viewer", "id", 1, False, stamp, [])
        active = github_sync.Repository("viewer", "id", 1, False, stamp, [reopened])
        responses = []
        for row in (closed, closed, reopened):
            page = make_page([row])
            page["data"]["repository"]["isArchived"] = False
            responses.append({"stdout": page})
        with self._run_with_fake_gh(responses):
            hub.Hub({name: checkout}, cache).fetch({name: empty})
            warm = hub.Hub({name: checkout}, cache)
            warm.fetch({name: empty})
            self.assertEqual(len(self._calls()), 1)
            self.assertEqual(warm.snapshot("history")["repositories"][0]["prs"][0]["state"], "CLOSED")
            warm.fetch({name: empty}, manual=True)
            self.assertEqual(len(self._calls()), 2)
            warm.fetch({name: active})
            self.assertEqual(warm.snapshot("open")["repositories"][0]["prs"][0]["number"], 1)

    def test_empty_repo_returns_empty_list(self) -> None:
        responses = {"__FIRST__": {"stdout": make_page([], has_next=False, end_cursor=None)}}
        with self._run_with_fake_gh(responses):
            self.assertEqual(github_sync.sync("octo/empty"), [])

    def test_incremental_sync_conservatively_merges_matching_timestamps_across_pages(self) -> None:
        initial = {
            "__FIRST__": {
                "stdout": make_page(
                    [
                        make_node(10, "2026-12-25T10:00:00Z", title="old #10"),
                        make_node(9, "2026-12-25T09:00:00Z", title="old #9"),
                        make_node(8, "2026-12-25T08:00:00Z", title="old #8"),
                    ],
                    has_next=False,
                )
            }
        }
        with self._run_with_fake_gh(initial):
            cached = github_sync.sync("octo/demo")

        cached_snapshot = copy.deepcopy(cached)
        incremental = {
            "__FIRST__": {
                "stdout": make_page(
                    [
                        make_node(12, "2026-12-25T11:00:00Z", title="new #12"),
                        make_node(11, "2026-12-25T10:00:00Z", title="same-second #11"),
                    ],
                    has_next=True,
                    end_cursor="c1",
                )
            },
            "c1": {
                "stdout": make_page(
                    [
                        make_node(10, "2026-12-25T10:00:00Z", state="CLOSED", title="closed same-second #10"),
                        make_node(9, "2026-12-25T09:00:00Z", title="old #9"),
                    ],
                    has_next=True,
                    end_cursor="c2",
                )
            },
            "c2": {
                "exit_code": 1,
                "stderr": "should not have fetched page 3",
            },
        }
        with self._run_with_fake_gh(incremental):
            updated = github_sync.sync("octo/demo", previous=cached)

        self.assertEqual(len(self._calls()), 2)
        self.assertEqual(cached, cached_snapshot)
        self.assertEqual([item["number"] for item in updated], [12, 11, 10, 9, 8])
        by_num = {item["number"]: item for item in updated}
        self.assertEqual(by_num[10]["state"], "CLOSED")
        self.assertEqual(by_num[10]["title"], "closed same-second #10")
        self.assertEqual(by_num[8]["title"], "old #8")

    def test_incremental_sync_update_close_merge_and_reopen(self) -> None:
        initial = {
            "__FIRST__": {
                "stdout": make_page(
                    [
                        make_node(4, "2026-12-25T04:00:00Z", state="OPEN"),
                        make_node(3, "2026-12-25T03:00:00Z", state="CLOSED"),
                        make_node(2, "2026-12-25T02:00:00Z", state="OPEN"),
                        make_node(
                            1, "2026-12-25T01:00:00Z", state="OPEN", additions=5, deletions=1, changed_files=1
                        ),
                        make_node(0, "2026-12-25T00:30:00Z", state="MERGED"),
                    ],
                    has_next=False,
                )
            }
        }
        with self._run_with_fake_gh(initial):
            cached = github_sync.sync("octo/demo")

        next_responses = {
            "__FIRST__": {
                "stdout": make_page(
                    [
                        make_node(
                            1,
                            "2026-12-25T08:00:00Z",
                            state="OPEN",
                            is_draft=True,
                            title="updated #1",
                            additions=42,
                            deletions=7,
                            changed_files=5,
                        ),
                        make_node(2, "2026-12-25T07:00:00Z", state="CLOSED"),
                        make_node(3, "2026-12-25T06:00:00Z", state="OPEN"),
                        make_node(4, "2026-12-25T05:00:00Z", state="MERGED"),
                        make_node(0, "2026-12-25T00:30:00Z", state="MERGED"),
                    ],
                    has_next=True,
                    end_cursor="unused",
                )
            }
        }
        with self._run_with_fake_gh(next_responses):
            updated = github_sync.sync("octo/demo", previous=cached)

        self.assertEqual(len(self._calls()), 1)
        self.assertEqual([item["number"] for item in updated], [1, 2, 3, 4, 0])
        by_num = {item["number"]: item for item in updated}
        self.assertEqual(by_num[1]["title"], "updated #1")
        self.assertEqual(by_num[1]["isDraft"], True)
        self.assertEqual(
            (by_num[1]["additions"], by_num[1]["deletions"], by_num[1]["changedFiles"]), (42, 7, 5)
        )
        self.assertEqual(by_num[2]["state"], "CLOSED")
        self.assertEqual(by_num[3]["state"], "OPEN")
        self.assertEqual(by_num[4]["state"], "MERGED")
        self.assertEqual(by_num[0]["state"], "MERGED")

    def test_legacy_open_cache_without_merge_fields_backfills_across_pages(self) -> None:
        legacy_cached = [
            {
                "number": 10,
                "title": "recent #10",
                "url": "https://github.com/octo/demo/pull/10",
                "state": "OPEN",
                "isDraft": False,
                "updatedAt": "2026-12-25T10:00:00Z",
                "additions": 1,
                "deletions": 0,
                "changedFiles": 1,
                "author": "octocat",
            },
            {
                "number": 5,
                "title": "older open #5",
                "url": "https://github.com/octo/demo/pull/5",
                "state": "OPEN",
                "isDraft": False,
                "updatedAt": "2026-12-20T05:00:00Z",
                "additions": 2,
                "deletions": 1,
                "changedFiles": 1,
                "author": "octocat",
            },
        ]
        responses = {
            "__FIRST__": {
                "stdout": make_page(
                    [
                        make_node(
                            10,
                            "2026-12-25T10:00:00Z",
                            base_ref="feat/pr-5",
                            head_ref="feat/pr-10",
                            merge_state_status="CLEAN",
                        ),
                        make_node(8, "2026-12-24T08:00:00Z", state="MERGED"),
                    ],
                    has_next=True,
                    end_cursor="c1",
                )
            },
            "c1": {
                "stdout": make_page(
                    [
                        make_node(
                            5,
                            "2026-12-20T05:00:00Z",
                            base_ref="main",
                            head_ref="feat/pr-5",
                            is_cross_repo=True,
                            mergeable="CONFLICTING",
                            merge_state_status="DIRTY",
                        ),
                    ],
                    has_next=True,
                    end_cursor="c2",
                )
            },
            "c2": {"exit_code": 1, "stderr": "should stop once legacy open PRs are backfilled"},
        }
        with self._run_with_fake_gh(responses):
            updated = github_sync.sync("octo/demo", previous=legacy_cached)
        self.assertEqual(len(self._calls()), 2)
        by_num = {item["number"]: item for item in updated}
        self.assertEqual(by_num[10]["baseRefName"], "feat/pr-5")
        self.assertEqual(by_num[5]["isCrossRepository"], True)
        self.assertEqual(by_num[5]["mergeable"], "CONFLICTING")
        self.assertEqual(by_num[5]["mergeStateStatus"], "DIRTY")

    def test_empty_previous_triggers_full_sync(self) -> None:
        responses = {
            "__FIRST__": {
                "stdout": make_page([make_node(2, "2026-12-25T02:00:00Z")], has_next=True, end_cursor="c1")
            },
            "c1": {"stdout": make_page([make_node(1, "2026-12-25T01:00:00Z")], has_next=False)},
        }
        with self._run_with_fake_gh(responses):
            items = github_sync.sync("octo/demo", previous=[])
        self.assertEqual([item["number"] for item in items], [2, 1])
        self.assertEqual(len(self._calls()), 2)

    def test_duplicate_pr_across_pages_keeps_fresher_entry(self) -> None:
        responses = {
            "__FIRST__": {
                "stdout": make_page(
                    [make_node(5, "2026-12-25T10:00:00Z", title="fresh")],
                    has_next=True,
                    end_cursor="c1",
                )
            },
            "c1": {
                "stdout": make_page(
                    [
                        make_node(5, "2026-12-25T09:00:00Z", title="stale"),
                        make_node(4, "2026-12-25T08:00:00Z", title="older"),
                    ],
                    has_next=False,
                )
            },
        }
        with self._run_with_fake_gh(responses):
            items = github_sync.sync("octo/demo")
        self.assertEqual([(item["number"], item["title"]) for item in items], [(5, "fresh"), (4, "older")])

    def test_error_sanitizes_secrets_and_never_retries(self) -> None:
        responses = [
            {
                "exit_code": 1,
                "stderr": (
                    "gh: auth failed for gho_secretToken123 and github_pat_private456 "
                    "Authorization: Bearer superSecretBearer https://x-access-token:pw999@github.com/o/r"
                ),
            }
        ]
        with self._run_with_fake_gh(responses), self.assertRaises(RuntimeError) as ctx:
            github_sync.sync("octo/demo")

        msg = str(ctx.exception)
        self.assertNotIn("gho_secretToken123", msg)
        self.assertNotIn("github_pat_private456", msg)
        self.assertNotIn("superSecretBearer", msg)
        self.assertNotIn("pw999", msg)
        self.assertNotIn("Authorization", msg)
        self.assertEqual(len(self._calls()), 1)

    def test_page_two_failure_raises_without_partial_data_or_retry(self) -> None:
        responses = {
            "__FIRST__": {
                "stdout": make_page([make_node(2, "2026-12-25T02:00:00Z")], has_next=True, end_cursor="c1")
            },
            "c1": {"exit_code": 1, "stderr": "HTTP 502 Bad Gateway"},
        }
        with self._run_with_fake_gh(responses), self.assertRaises(RuntimeError) as ctx:
            github_sync.sync("octo/demo")
        self.assertIn("GitHub", str(ctx.exception))
        self.assertEqual(len(self._calls()), 2)

    def test_graphql_errors_with_partial_data_raise(self) -> None:
        payload = make_page([make_node(1, "2026-12-25T01:00:00Z")], has_next=False)
        payload["errors"] = [{"message": "API rate limit exceeded with ghp_leaked999"}]
        responses = {"__FIRST__": {"stdout": payload}}
        with self._run_with_fake_gh(responses), self.assertRaises(RuntimeError) as ctx:
            github_sync.sync("octo/demo")
        self.assertNotIn("ghp_leaked999", str(ctx.exception))
        self.assertIn("不完整", str(ctx.exception))

    def test_invalid_json_missing_repo_bad_cursor_and_bad_node(self) -> None:
        cases = [
            {"__FIRST__": {"stdout": "{not-json"}},
            {"__FIRST__": {"stdout": {"data": {"repository": None}}}},
            {
                "__FIRST__": {
                    "stdout": make_page(
                        [make_node(1, "2026-12-25T01:00:00Z")], has_next=True, end_cursor=None
                    )
                }
            },
            {
                "__FIRST__": {
                    "stdout": make_page(
                        [make_node(2, "2026-12-25T02:00:00Z")], has_next=True, end_cursor="loop"
                    )
                },
                "loop": {
                    "stdout": make_page(
                        [make_node(1, "2026-12-25T01:00:00Z")], has_next=True, end_cursor="loop"
                    )
                },
            },
            {"__FIRST__": {"stdout": make_page([], has_next=True, end_cursor="c1")}},
            {
                "__FIRST__": {
                    "stdout": make_page(
                        [make_node(1, "2026-12-25T01:00:00Z", state="UNKNOWN")], has_next=False
                    )
                }
            },
            {"__FIRST__": {"stdout": make_page([make_node(1, "not-a-timestamp")], has_next=False)}},
        ]
        for responses in cases:
            with self._run_with_fake_gh(responses), self.assertRaises(RuntimeError):
                github_sync.sync("octo/demo")

    def test_invalid_repo_and_missing_gh_and_timeout(self) -> None:
        for bad_repo in ("", "no-slash", "a/b/c", "-bad/repo", "owner/..", "owner/.", "bad repo/name"):
            with self.assertRaises(RuntimeError):
                github_sync.sync(bad_repo)

        with mock.patch.dict(os.environ, {"PATH": ""}, clear=False), self.assertRaises(RuntimeError):
            github_sync.sync("octo/demo")

        with (
            mock.patch.object(
                github_sync.subprocess,
                "run",
                side_effect=subprocess.TimeoutExpired(cmd=["gh"], timeout=30),
            ) as mocked,
            self.assertRaises(RuntimeError) as ctx,
        ):
            github_sync.sync("octo/demo")
        self.assertIn("GitHub", str(ctx.exception))
        self.assertEqual(mocked.call_count, 1)


    def test_unchanged_open_repo_skips_sync_when_pushed_at_and_status_settled(self):
        name = "octo/demo"
        stamp = "2026-12-25T12:00:00Z"
        pushed = "2026-12-25T12:00:00Z"
        open_clean = make_node(2, stamp, state="OPEN", merge_state_status="CLEAN")
        open_blocked = make_node(2, stamp, state="OPEN", merge_state_status="BLOCKED")
        merged = make_node(1, "2026-12-24T12:00:00Z", state="MERGED")
        checkout = hub.Checkout("demo", self.tmp_dir, self.tmp_dir / ".git")
        cache = self.tmp_dir / "cache"

        open_summary = {
            "number": 2,
            "title": "PR #2",
            "state": "OPEN",
            "isDraft": False,
            "updatedAt": stamp,
            "author": "octocat",
            "isBot": False,
            "repoArchived": False,
        }
        repo_same = github_sync.Repository("viewer", "id", 2, False, stamp, [open_summary], False, pushed)
        repo_pushed = github_sync.Repository(
            "viewer", "id", 2, False, stamp, [open_summary], False, "2026-12-25T12:05:00Z"
        )

        page_clean = make_page([open_clean, merged])
        page_clean["data"]["repository"]["isArchived"] = False
        page_blocked = make_page([open_blocked, merged])
        page_blocked["data"]["repository"]["isArchived"] = False

        with self._run_with_fake_gh([{"stdout": page_clean}, {"stdout": page_blocked}, {"stdout": page_clean}]):
            warm = hub.Hub({name: checkout}, cache)
            warm.fetch({name: repo_same})
            self.assertEqual(len(self._calls()), 1)

            warm.fetch({name: repo_same})
            self.assertEqual(len(self._calls()), 1)

            warm.fetch({name: repo_pushed})
            self.assertEqual(len(self._calls()), 2)

            warm.fetch({name: repo_pushed})
            self.assertEqual(len(self._calls()), 3)

    def test_incremental_sync_uses_small_first_page_and_escalates_on_second_page(self):
        cached = [
            dict(make_node(10, "2026-12-25T10:00:00Z"), author="octocat", isBot=False, repoArchived=False),
            dict(make_node(9, "2026-12-25T09:00:00Z"), author="octocat", isBot=False, repoArchived=False),
        ]
        responses = {
            "__FIRST__": {
                "stdout": make_page(
                    [make_node(11, "2026-12-25T11:00:00Z")],
                    has_next=True,
                    end_cursor="c1",
                )
            },
            "c1": {
                "stdout": make_page(
                    [make_node(9, "2026-12-25T09:00:00Z")],
                    has_next=False,
                )
            },
        }
        with self._run_with_fake_gh(responses):
            rows = github_sync.sync("octo/demo", previous=cached)
        calls = self._calls()
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0]["fields"]["pageSize"], str(github_sync._INCREMENTAL_PAGE_SIZE))
        self.assertEqual(calls[1]["fields"]["pageSize"], str(github_sync._PAGE_SIZE))
        self.assertEqual([r["number"] for r in rows], [11, 10, 9])

    def test_inventory_disk_cache_and_snapshot_response_cache_invalidation(self):
        cache = self.tmp_dir / "cache"
        repo = github_sync.Repository(
            "viewer", "rid", 2, False, "2026-12-25T12:00:00Z", [], False, "2026-12-25T12:00:00Z"
        )
        inv = {"octo/demo": repo}
        hub._save_cached_inventory(cache, inv)
        loaded = hub._load_cached_inventory(cache)
        self.assertEqual(loaded, inv)

        checkout = hub.Checkout("demo", self.tmp_dir, self.tmp_dir / ".git")
        h = hub.Hub({"octo/demo": checkout}, cache)
        h.pages["octo/demo"] = {
            "prs": [dict(make_node(1, "2026-12-25T10:00:00Z", state="MERGED"), author="a", isBot=False)],
            "updated": 1,
        }
        raw1, _, tag1, _ = h.snapshot_response("history", slim=True)
        raw2, _, tag2, _ = h.snapshot_response("history", slim=True)
        self.assertIs(raw1, raw2)
        self.assertEqual(tag1, tag2)

        h.pages["octo/demo"] = {
            "prs": [
                dict(make_node(2, "2026-12-25T11:00:00Z", state="MERGED"), author="a", isBot=False),
                dict(make_node(1, "2026-12-25T10:00:00Z", state="MERGED"), author="a", isBot=False),
            ],
            "updated": 2,
        }
        raw3, _, tag3, _ = h.snapshot_response("history", slim=True)
        self.assertNotEqual(tag1, tag3)
        self.assertEqual(len(json.loads(raw3)["repositories"][0]["prs"]), 2)

    def test_old_open_pr_beyond_incremental_page_refreshes_via_open_query(self):
        name = "octo/demo"
        stamp = "2026-12-25T12:00:00Z"
        old_open = make_node(1, "2026-12-01T00:00:00Z", state="OPEN", merge_state_status="BLOCKED")
        old_open_clean = make_node(1, "2026-12-01T00:00:00Z", state="OPEN", merge_state_status="CLEAN")
        merged = [make_node(i, f"2026-12-25T11:{i:02d}:00Z", state="MERGED") for i in range(2, 22)]
        merged[-1]["updatedAt"] = stamp
        cached_rows = sorted(
            [dict(pr, author="octocat", isBot=False, repoArchived=False) for pr in [old_open, *merged]],
            key=lambda p: (p["updatedAt"], p["number"]),
            reverse=True,
        )
        cache = self.tmp_dir / "cache"
        cache.mkdir()
        (cache / "demo.json").write_text(
            json.dumps({"prs": cached_rows, "updated": 1, "pushedAt": stamp})
        )
        checkout = hub.Checkout("demo", self.tmp_dir, self.tmp_dir / ".git")
        open_summary = {
            "number": 1,
            "title": "PR #1",
            "state": "OPEN",
            "isDraft": False,
            "updatedAt": "2026-12-01T00:00:00Z",
            "author": "octocat",
            "isBot": False,
            "repoArchived": False,
        }
        repo = github_sync.Repository(
            "viewer", "id", len(cached_rows), False, stamp, [open_summary], False, stamp
        )
        open_page = make_page([old_open_clean])
        open_page["data"]["repository"]["isArchived"] = False
        with self._run_with_fake_gh([{"stdout": open_page}]):
            h = hub.Hub({name: checkout}, cache)
            h.fetch({name: repo})
            self.assertEqual(len(self._calls()), 1)
            self.assertIn("states: [OPEN]", self._calls()[0]["fields"]["query"])
            h.fetch({name: repo})
            self.assertEqual(len(self._calls()), 1)
        by_num = {pr["number"]: pr for pr in h.pages[name]["prs"]}
        self.assertEqual(by_num[1]["mergeStateStatus"], "CLEAN")

    def test_snapshot_response_invalidates_under_active_sqlite_wal(self):
        cache = self.tmp_dir / "cache"
        store = self.tmp_dir / ".git" / "show-me-change"
        store.mkdir(parents=True)
        db_file = store / "pr-1.sqlite3"
        con = sqlite3.connect(db_file)
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("CREATE TABLE review (id INTEGER PRIMARY KEY, data TEXT)")
        rec1 = {"source": {"pr": 1}, "comments": [{"id": 1, "resolved": False, "replies": []}]}
        con.execute("INSERT INTO review VALUES (1, ?)", (json.dumps(rec1),))
        con.commit()
        reader = sqlite3.connect(db_file)
        reader.execute("BEGIN")
        reader.execute("SELECT data FROM review WHERE id=1").fetchone()
        try:
            checkout = hub.Checkout("demo", self.tmp_dir, self.tmp_dir / ".git")
            h = hub.Hub({"octo/demo": checkout}, cache)
            h.pages["octo/demo"] = {
                "prs": [dict(make_node(1, "2026-12-25T10:00:00Z", state="OPEN"), author="a", isBot=False)],
                "updated": 1,
            }
            raw1, _, tag1, _ = h.snapshot_response("open", slim=True)
            rec2 = {
                "source": {"pr": 1},
                "comments": [
                    {"id": 1, "resolved": False, "replies": []},
                    {"id": 2, "resolved": False, "replies": []},
                ],
            }
            con.execute("UPDATE review SET data=? WHERE id=1", (json.dumps(rec2),))
            con.commit()
            raw2, _, tag2, _ = h.snapshot_response("open", slim=True)
            self.assertNotEqual(tag1, tag2)
            loc1 = json.loads(raw1)["repositories"][0]["local"]["pr-1"]["notes"]
            loc2 = json.loads(raw2)["repositories"][0]["local"]["pr-1"]["notes"]
            self.assertEqual((loc1, loc2), (1, 2))
        finally:
            reader.close()
            con.close()

    def test_inventory_cache_rejects_malformed_schema_and_adopt_caches_checks_full_checkout(self):
        cache = self.tmp_dir / "cache"
        cache.mkdir()
        for bad in (
            {"version": 1, "repositories": {"octo/demo": {"viewer_id": "", "id": "x", "pull_count": 1}}},
            {"version": 1, "repositories": {"octo/demo": {"viewer_id": "v", "id": "x", "pull_count": True}}},
            {"version": 1, "repositories": {"octo/demo": {"viewer_id": "v", "id": "x", "pull_count": 1, "open_prs": ["bad"]}}},
        ):
            (cache / "_inventory.json").write_text(json.dumps(bad))
            self.assertIsNone(hub._load_cached_inventory(cache))

        c_local = hub.Checkout("k1", self.tmp_dir / "a", self.tmp_dir / "a/.git", managed=False)
        c_managed = hub.Checkout("k1", self.tmp_dir / "b", self.tmp_dir / "b/.git", managed=True)
        h1 = hub.Hub({"octo/demo": c_local}, cache)
        h1._local_cache["octo/demo"] = {"pr-1": ((1, 2), {"pr": 1})}
        h2 = hub.Hub({"octo/demo": c_managed}, cache)
        h2.adopt_caches(h1)
        self.assertNotIn("octo/demo", h2._local_cache)

    def test_direct_graphql_pool_gzip_retry_401_and_proxy_bypass(self):
        import gzip as gzip_mod
        import http.client

        class FakeResp:
            def __init__(self, status, body, headers=None):
                self.status = status
                self._body = body
                self._headers = headers or {}

            def read(self):
                return self._body

            def getheader(self, name, default=None):
                for k, v in self._headers.items():
                    if k.lower() == name.lower():
                        return v
                return default

        class FakeConn:
            def __init__(self, responses):
                self._responses = list(responses)
                self.sock = object()
                self.closed = False
                self.requests = 0

            def request(self, method, path, body=None, headers=None):
                self.requests += 1
                self._next = self._responses.pop(0)
                if isinstance(self._next, Exception):
                    raise self._next

            def getresponse(self):
                return self._next

            def close(self):
                self.closed = True
                self.sock = None

        gz_body = gzip_mod.compress(json.dumps({"data": {"ok": 1}}).encode())
        broken_conn = FakeConn([http.client.RemoteDisconnected("closed")])
        good_conn = FakeConn([FakeResp(200, gz_body, {"Content-Encoding": "gzip"})])
        unauth_conn = FakeConn([FakeResp(401, b'{"message":"Bad credentials"}')])
        conns = [broken_conn, good_conn, unauth_conn]

        with (
            mock.patch.object(github_sync, "_direct_token", return_value="gho_secret_token_xyz"),
            mock.patch.object(github_sync, "_borrow_conn", side_effect=lambda: conns.pop(0)),
            mock.patch.object(github_sync, "_return_conn") as ret_mock,
            mock.patch.object(github_sync, "_invalidate_token") as inv_mock,
        ):
            data = github_sync.direct_graphql("query { viewer { id } }")
            self.assertEqual(data, {"ok": 1})
            self.assertTrue(broken_conn.closed)
            ret_mock.assert_called_once_with(good_conn)

            self.assertIsNone(github_sync.direct_graphql("query { viewer { id } }"))
            inv_mock.assert_called_once()

        with mock.patch.dict(os.environ, {"HTTPS_PROXY": "http://127.0.0.1:7890"}, clear=False):
            self.assertIsNone(github_sync._direct_token())
        with mock.patch.dict(os.environ, {"GH_HOST": "github.corp.example"}, clear=False):
            self.assertIsNone(github_sync._direct_token())

    def test_direct_pr_and_flags_normalizes_bot_author_and_caches_repo_flags(self):
        import review as review_mod

        fake_data = {
            "repository": {
                "isArchived": True,
                "viewerPermission": "READ",
                "pullRequest": {
                    "number": 7,
                    "title": "Bump deps",
                    "url": "https://github.com/octo/demo/pull/7",
                    "body": "auto bump",
                    "state": "OPEN",
                    "isDraft": False,
                    "baseRefOid": "a" * 40,
                    "headRefOid": "b" * 40,
                    "baseRefName": "main",
                    "headRefName": "deps",
                    "isCrossRepository": False,
                    "mergeable": "MERGEABLE",
                    "mergeStateStatus": "CLEAN",
                    "reviewDecision": None,
                    "author": {"__typename": "Bot", "login": "dependabot"},
                },
            }
        }
        with mock.patch.object(github_sync, "direct_graphql", return_value=fake_data):
            res = review_mod._direct_pr_and_flags(str(self.tmp_dir), "octo/demo", 7)
        self.assertIsNotNone(res)
        pr, flags = res
        self.assertEqual(flags, {"isArchived": True, "viewerPermission": "READ"})
        _, meta = review_mod._extract_pr_info(pr, flags)
        self.assertTrue(meta["isBot"])
        self.assertTrue(meta["isArchived"])
        self.assertEqual(meta["viewerPermission"], "READ")
        self.assertEqual(review_mod._cached_repo_flags(str(self.tmp_dir), "octo/demo"), flags)

    def test_local_checkouts_parallel_preserves_root_priority(self):
        root_a = self.tmp_dir / "root_a"
        root_b = self.tmp_dir / "root_b"
        for base_dir, folder, url in (
            (root_a, "alpha", "https://github.com/Demo/Alpha.git"),
            (root_b, "alpha-dup", "git@github.com:demo/alpha.git"),
            (root_b, "beta", "https://github.com/demo/beta.git"),
        ):
            repo = base_dir / folder
            repo.mkdir(parents=True)
            subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
            subprocess.run(["git", "remote", "add", "origin", url], cwd=repo, check=True)
        found = hub.local_checkouts([root_a, root_b])
        self.assertEqual(found["demo/alpha"], (root_a / "alpha").resolve())
        self.assertEqual(found["demo/beta"], (root_b / "beta").resolve())

if __name__ == "__main__":
    unittest.main()
