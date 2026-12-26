#!/usr/bin/env python3
from __future__ import annotations

import argparse
import gzip
import http.client
import json
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from tempfile import mkdtemp
from urllib.parse import urlencode, urlparse

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import sync_playwright

DEFAULT_URL = "http://127.0.0.1:42739"
DEFAULT_MAX_PRS = 3
WARM_STATE_BUDGET_MS = 150.0
GZIP_MIN_BYTES = 1024

LEGACY_ZH_CONTROLS = (
    "进行中",
    "历史",
    "标为已阅",
    "差异",
    "未解决",
    "全已阅",
    "原文",
    "预览",
)

HUB_VIEWPORTS = (
    (1440, 900, False),
    (390, 844, True),
    (360, 740, True),
    (844, 390, True),
)

PR_MOBILE_VIEWPORTS = (
    (390, 844, "drawer_390"),
    (360, 740, "drawer_360"),
    (844, 390, "drawer_844"),
)

SHELL_CHROME_SELECTOR = (
    "#hubHead, .hub-group-hdr, .hub-sig, .hub-more-btn, .hub-empty, #hubFilterBar, #hubSyncPop, "
    "#viewSwitch button, #inboxBtn, #prActions, #filesTreeToggle, #scopeToggle, "
    "#scopePop .scope-all, #scopePop .scope-section-hdr, .float-mode-pill button, .read-btn, .stale-pill, "
    ".topic-read-btn, .pr-desc-toggle, .m-bar, .rail-sec-title, .read-stat, "
    ".stale-banner > summary, #inboxSeg, .empty"
)
ARCHIVED_WRITE_SELECTORS = (
    "#prReviewBtn",
    "#prMergeTrigger",
    "#prMergeMenuBtn",
    "#prCloseMenuBtn",
    "#prReopenBtn",
)


def make_connection(base_url: str, timeout: float = 15.0) -> http.client.HTTPConnection:
    parsed = urlparse(base_url)
    host = parsed.hostname or "127.0.0.1"
    if parsed.scheme == "https":
        return http.client.HTTPSConnection(host, parsed.port or 443, timeout=timeout)
    return http.client.HTTPConnection(host, parsed.port or 80, timeout=timeout)


def http_get_probe(
    base_url: str,
    path: str,
    *,
    conn: http.client.HTTPConnection | None = None,
) -> dict:
    own_conn = conn is None
    active = conn or make_connection(base_url)
    headers = {
        "Accept-Encoding": "gzip",
        "Connection": "keep-alive",
    }
    t0 = time.perf_counter()
    try:
        active.request("GET", path, headers=headers)
        resp = active.getresponse()
        wire = resp.read()
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        ver = f"HTTP/{resp.version / 10:.1f}"
        enc = (resp.getheader("Content-Encoding") or "").lower()
        is_gzip = enc == "gzip"
        raw = gzip.decompress(wire) if is_gzip and wire else wire
        payload = None
        if resp.status == 200 and raw:
            try:
                payload = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                payload = None
        return {
            "path": path,
            "status": resp.status,
            "http_version": ver,
            "content_encoding": enc or None,
            "gzip": is_gzip,
            "wire_bytes": len(wire),
            "raw_bytes": len(raw),
            "latency_ms": elapsed_ms,
            "json": payload,
        }
    finally:
        if own_conn:
            active.close()


def slugify_pr(repo: str, number: int) -> str:
    short = repo.split("/")[-1]
    safe = re.sub(r"[^a-zA-Z0-9._-]+", "-", short).strip("-") or "repo"
    return f"{safe}-pr-{number}"


def attach_write_guard(context, write_attempts: list[dict], errors: list[str]) -> None:
    def guard(route):
        method = route.request.method.upper()
        if method not in ("GET", "HEAD"):
            record = {
                "method": method,
                "url": route.request.url,
                "resource_type": route.request.resource_type,
            }
            write_attempts.append(record)
            errors.append(f"FATAL write blocked: {method} {route.request.url}")
            route.abort("blockedbyclient")
            return
        route.continue_()

    context.route("**/*", guard)


def attach_page_monitors(page) -> dict:
    mon = {
        "pageerrors": [],
        "console_errors": [],
        "http_errors": [],
        "api_responses": [],
    }

    def on_pageerror(err):
        mon["pageerrors"].append(str(err))

    def on_console(msg):
        if msg.type == "error":
            mon["console_errors"].append(msg.text)

    def on_response(resp):
        url = resp.url
        status = resp.status
        if status >= 400:
            mon["http_errors"].append({"status": status, "url": url})
        if "/api/state" in url or "/api/diffs" in url:
            try:
                headers = resp.all_headers()
            except PlaywrightError:
                headers = {}
            timing = resp.request.timing or {}
            req_start = timing.get("requestStart", -1)
            resp_end = timing.get("responseEnd", -1)
            dur_ms = round(resp_end - req_start, 2) if req_start >= 0 and resp_end >= req_start else None
            mon["api_responses"].append(
                {
                    "endpoint": "state" if "/api/state" in url else "diffs",
                    "url": url,
                    "status": status,
                    "content_encoding": headers.get("content-encoding"),
                    "timing_ms": dur_ms,
                }
            )

    page.on("pageerror", on_pageerror)
    page.on("console", on_console)
    page.on("response", on_response)
    return mon


def check_overflow(page) -> dict:
    metrics = page.evaluate(
        "() => ({ scrollWidth: document.documentElement.scrollWidth, innerWidth: window.innerWidth })"
    )
    metrics["overflow"] = metrics["scrollWidth"] > metrics["innerWidth"]
    return metrics


def find_legacy_zh_chrome(page, selector: str = SHELL_CHROME_SELECTOR) -> list[dict]:
    return page.evaluate(
        """({ selector, banned }) => {
          const hits = [];
          const seen = new Set();
          const checkText = (src, text) => {
            if (!text) return;
            for (const token of banned) {
              if (text.includes(token)) {
                const key = `${src}:${token}`;
                if (!seen.has(key)) {
                  seen.add(key);
                  hits.push({ source: src, token, text: text.slice(0, 80) });
                }
              }
            }
          };
          for (const el of document.querySelectorAll(selector)) {
            const style = getComputedStyle(el);
            if (style.display === 'none' || style.visibility === 'hidden' || el.hidden || el.closest('[hidden]')) continue;
            const rect = el.getBoundingClientRect();
            if (rect.width === 0 && rect.height === 0) continue;
            checkText(el.tagName.toLowerCase() + (el.id ? '#' + el.id : ''), (el.innerText || '').trim());
            checkText(el.tagName.toLowerCase() + '[aria-label]', el.getAttribute('aria-label') || '');
            checkText(el.tagName.toLowerCase() + '[placeholder]', el.getAttribute('placeholder') || '');
          }
          for (const id of ['hubSearchInput', 'fileFilterInput', 'mFileFilterInput']) {
            const inp = document.getElementById(id);
            if (inp) {
              checkText('#' + id + '[placeholder]', inp.getAttribute('placeholder') || '');
              checkText('#' + id + '[aria-label]', inp.getAttribute('aria-label') || '');
            }
          }
          return hits;
        }""",
        {"selector": selector, "banned": list(LEGACY_ZH_CONTROLS)},
    )


def count_local_cards(page) -> dict:
    return page.evaluate(
        """() => {
          const localLinks = document.querySelectorAll("a[href*='/local/']").length;
          const localPills = document.querySelectorAll(".local-pill").length;
          let localBadges = 0;
          for (const el of document.querySelectorAll('.hub-sig, .hub-repo-pill, .badge')) {
            if ((el.textContent || '').trim().toLowerCase() === 'local') localBadges += 1;
          }
          return {
            local_links: localLinks,
            local_pills: localPills,
            local_badges: localBadges,
            total: localLinks + localPills + localBadges,
          };
        }"""
    )


def verify_hub_viewports(
    browser,
    base_url: str,
    out_dir: Path,
    write_attempts: list[dict],
    global_errors: list[str],
    screenshots: list[str],
) -> list[dict]:
    results = []
    for width, height, is_mobile in HUB_VIEWPORTS:
        vp_label = f"{width}x{height}"
        vp_errors: list[str] = []
        ctx = browser.new_context(
            viewport={"width": width, "height": height},
            is_mobile=is_mobile,
            has_touch=is_mobile,
        )
        attach_write_guard(ctx, write_attempts, global_errors)
        page = ctx.new_page()
        mon = attach_page_monitors(page)
        groups_checked = False
        sidebar_toggle_checked = False
        zero_reload_switched = None
        open_count = 0
        merged_count = 0
        closed_count = 0
        try:
            page.goto(f"{base_url}/", wait_until="domcontentloaded", timeout=20000)
            page.locator("#hubSidebar").wait_for(state="visible", timeout=15000)
            page.locator("#hubList .hub-pr-item, #hubList .hub-empty").first.wait_for(
                state="visible", timeout=15000
            )
            page.wait_for_function(
                "() => (document.querySelector('[data-hub-group=\"merged\"] .hub-group-cnt')?.textContent || '').trim() !== '…'",
                timeout=15000,
            )

            if width > 900:
                page.wait_for_function(
                    "() => (document.querySelector('#prTitle')?.textContent || '').trim().length > 0",
                    timeout=15000,
                )
                if page.locator("#prReviewBtn").count() > 0:
                    vp_errors.append(f"hub {vp_label}: unexpected #prReviewBtn (Approve button) rendered")
            else:
                body_cls = page.locator("body").get_attribute("class") or ""
                if "hub-list-only" not in body_cls.split():
                    vp_errors.append(f"hub {vp_label}: expected body.hub-list-only on narrow '/', got {body_cls!r}")

            ov_init = check_overflow(page)
            if ov_init["overflow"]:
                vp_errors.append(
                    f"hub {vp_label} overflow: {ov_init['scrollWidth']} > {ov_init['innerWidth']}"
                )
            local_chk = count_local_cards(page)
            if local_chk["total"] > 0:
                vp_errors.append(f"hub {vp_label} found Local cards/badges: {local_chk}")
            archived_in_open = page.locator('[data-hub-group="open"] .hub-sig.is-archived').count()
            if archived_in_open > 0:
                vp_errors.append(f"hub {vp_label} found {archived_in_open} archived PRs inside Open group")
            zh_chk = find_legacy_zh_chrome(page)
            if zh_chk:
                vp_errors.append(f"hub {vp_label} legacy Chinese controls: {zh_chk}")

            open_count = page.locator('[data-hub-group="open"] .hub-pr-item').count()
            merged_count = page.locator('[data-hub-group="merged"] .hub-pr-item').count()

            shot_name = f"hub-{vp_label}.png"
            page.screenshot(path=str(out_dir / shot_name), full_page=False)
            screenshots.append(shot_name)

            # Expand Closed group to verify all 3 groups render cleanly without overflow
            closed_toggle = page.locator('[data-hub-toggle-group="closed"]')
            closed_toggle.click()
            page.wait_for_function(
                "() => document.querySelector('[data-hub-toggle-group=\"closed\"]')?.getAttribute('aria-expanded') === 'true'",
                timeout=5000,
            )
            closed_count = page.locator('[data-hub-group="closed"] .hub-pr-item').count()
            ov_closed = check_overflow(page)
            if ov_closed["overflow"]:
                vp_errors.append(
                    f"hub {vp_label} Closed-expanded overflow: {ov_closed['scrollWidth']} > {ov_closed['innerWidth']}"
                )
            closed_toggle.click()
            groups_checked = True

            # Desktop: verify toggle sidebar (#focusToggleBtn) expands workspace without squishing
            if width > 900:
                sb_before = page.locator("#hubSidebar").bounding_box()
                page.locator("#focusToggleBtn").click()
                page.locator("#hubSidebar").wait_for(state="hidden", timeout=5000)
                ws_collapsed = page.locator("#workspacePane").bounding_box()
                if not ws_collapsed or ws_collapsed["width"] < width * 0.95:
                    vp_errors.append(
                        f"hub {vp_label} sidebar toggle squished workspace: {ws_collapsed}"
                    )
                ov_collapsed = check_overflow(page)
                if ov_collapsed["overflow"]:
                    vp_errors.append(
                        f"hub {vp_label} sidebar-collapsed overflow: "
                        f"{ov_collapsed['scrollWidth']} > {ov_collapsed['innerWidth']}"
                    )
                page.locator("#focusToggleBtn").click()
                page.locator("#hubSidebar").wait_for(state="visible", timeout=5000)
                sb_after = page.locator("#hubSidebar").bounding_box()
                if not sb_before or not sb_after or not (250 <= sb_after["width"] <= 270):
                    vp_errors.append(
                        f"hub {vp_label} sidebar failed to restore width: "
                        f"before={sb_before} after={sb_after}"
                    )
                else:
                    sidebar_toggle_checked = True

            # Desktop: verify left Reviews sidebar zero-reload PR switch (pushState)
            if width > 900 and open_count >= 2:
                page.evaluate("() => { window.__liveShellToken = 'same-doc' }")
                other = page.locator('[data-hub-group="open"] .hub-pr-item:not(.is-active)').first
                target_href = other.get_attribute("href") or ""
                other.click()
                page.wait_for_function(
                    "(href) => location.pathname === href && (document.querySelector('#prTitle')?.textContent || '').trim().length > 0",
                    arg=target_href,
                    timeout=15000,
                )
                token = page.evaluate("() => window.__liveShellToken")
                if token != "same-doc":
                    vp_errors.append(f"hub {vp_label} sidebar switch triggered full page reload (token={token!r})")
                else:
                    zero_reload_switched = target_href
                if page.locator("#prReviewBtn").count() > 0:
                    vp_errors.append(f"hub {vp_label}: unexpected #prReviewBtn after sidebar PR switch")
        except PlaywrightError as exc:
            vp_errors.append(f"hub {vp_label} exception: {exc}")
        finally:
            ctx.close()

        if mon["pageerrors"]:
            vp_errors.append(f"hub {vp_label} pageerrors: {mon['pageerrors']}")
        if mon["console_errors"]:
            vp_errors.append(f"hub {vp_label} console_errors: {mon['console_errors']}")
        if mon["http_errors"]:
            vp_errors.append(f"hub {vp_label} http_errors: {mon['http_errors']}")

        global_errors.extend(vp_errors)
        results.append(
            {
                "viewport": vp_label,
                "is_mobile": is_mobile,
                "open_rows": open_count,
                "merged_rows": merged_count,
                "closed_rows": closed_count,
                "groups_checked": groups_checked,
                "sidebar_toggle_checked": sidebar_toggle_checked,
                "zero_reload_switched": zero_reload_switched,
                "pageerrors": len(mon["pageerrors"]),
                "console_errors": len(mon["console_errors"]),
                "http_errors": len(mon["http_errors"]),
                "passed": len(vp_errors) == 0,
                "errors": vp_errors,
            }
        )
    return results


def select_candidate_prs(base_url: str, max_prs: int) -> tuple[list[dict], dict]:
    conn = make_connection(base_url)
    try:
        pulls_probe = http_get_probe(base_url, "/api/pulls?scope=open&slim=1", conn=conn)
        if pulls_probe["status"] != 200 or not isinstance(pulls_probe["json"], dict):
            raise RuntimeError(f"GET /api/pulls?scope=open&slim=1 failed: status={pulls_probe['status']}")
        repos = pulls_probe["json"].get("repositories") or []
        candidates = []
        for repo in repos:
            repo_name = repo.get("name", "")
            repo_archived = bool(repo.get("isArchived") or repo.get("archived"))
            for pr in repo.get("prs") or []:
                if pr.get("state") != "OPEN":
                    continue
                archived = bool(pr.get("repoArchived") or repo_archived)
                if archived:
                    raise RuntimeError(f"Archived PR leaked into scope=open: {repo_name}#{pr.get('number')}")
                number = int(pr["number"])
                href = f"/r/{repo_name}/pr/{number}/"
                state_probe = http_get_probe(base_url, f"{href}api/state?prefetch=1", conn=conn)
                md_files: list[str] = []
                total_files = 0
                commit_count = 0
                has_overview = False
                if state_probe["status"] == 200 and isinstance(state_probe["json"], dict):
                    st = state_probe["json"]
                    stats = st.get("stats") or {}
                    total_files = len(stats)
                    md_files = [f for f in stats if f.lower().endswith(".md")]
                    commit_count = len(st.get("commits") or [])
                    items = st.get("items") or []
                    pr_body = (st.get("pr_body") or "").strip()
                    has_overview = bool(items or pr_body)
                    archived = archived or bool((st.get("pr_meta") or {}).get("isArchived"))
                candidates.append(
                    {
                        "repo": repo_name,
                        "number": number,
                        "href": href,
                        "slug": slugify_pr(repo_name, number),
                        "title": pr.get("title") or f"#{number}",
                        "archived": archived,
                        "prefetched": state_probe["status"] == 200,
                        "md_files": md_files,
                        "total_files": total_files,
                        "commit_count": commit_count,
                        "has_overview": has_overview,
                    }
                )
    finally:
        conn.close()

    def score(item: dict) -> tuple:
        title_l = item["title"].lower()
        title_md_hint = int(any(k in title_l for k in ("doc", "readme", "skill", "rfc", "spec")))
        return (
            int(len(item["md_files"]) > 0),
            int(item["commit_count"] > 1),
            int(item["has_overview"]),
            int(item["prefetched"]),
            len(item["md_files"]),
            item["commit_count"],
            item["total_files"],
            title_md_hint,
        )

    ranked = sorted(candidates, key=score, reverse=True)
    selected = ranked[:max_prs]
    if max_prs >= 2 and not any(c["archived"] for c in selected):
        archived_pool = [c for c in ranked if c["archived"]]
        if archived_pool:
            selected = selected[:-1] + [archived_pool[0]]

    hub_api_meta = {
        "status": pulls_probe["status"],
        "http_version": pulls_probe["http_version"],
        "gzip": pulls_probe["gzip"],
        "latency_ms": pulls_probe["latency_ms"],
        "open_pr_total": len(candidates),
    }
    return selected, hub_api_meta


def assert_archived_controls(page, errors: list[str], label: str) -> dict:
    if page.locator("#prReviewBtn").count() > 0:
        errors.append(f"{label}: removed #prReviewBtn (Approve button) must not be rendered")
    hero_pill = page.locator("#heroArchivedPill")
    pr_pill = page.locator("#prArchivedBadge")
    if pr_pill.count() > 0:
        errors.append(f"{label}: duplicate #prArchivedBadge should not be rendered")
    has_pill = hero_pill.count() > 0 and hero_pill.first.is_visible()
    if not has_pill:
        return {"is_archived": False, "write_buttons_found": []}
    visible_archived = page.evaluate(
        "() => [...document.querySelectorAll('.pr-state-pill.archived')].filter(el => el.getBoundingClientRect().width > 0).length"
    )
    if visible_archived != 1:
        errors.append(f"{label}: expected exactly 1 visible Archived badge, got {visible_archived}")
    found_writes = [sel for sel in ARCHIVED_WRITE_SELECTORS if page.locator(sel).count() > 0]
    if found_writes:
        errors.append(f"{label}: archived PR exposes write buttons: {found_writes}")
    return {"is_archived": True, "write_buttons_found": found_writes}


def check_popover_bounds(page, selector: str, vw: int, label: str, errors: list[str]) -> dict | None:
    loc = page.locator(selector)
    if loc.count() == 0 or not loc.first.is_visible():
        errors.append(f"{label}: expected {selector} visible")
        return None
    box = loc.first.bounding_box()
    if not box:
        errors.append(f"{label}: {selector} has no bounding box")
        return None
    left = round(box["x"], 1)
    right = round(box["x"] + box["width"], 1)
    if left < -1.0 or right > vw + 1.0:
        errors.append(f"{label}: {selector} overflows viewport {vw}px (left={left}, right={right})")
    return {"left": left, "right": right, "width": round(box["width"], 1)}


def verify_single_pr(
    browser,
    base_url: str,
    pr: dict,
    idx: int,
    out_dir: Path,
    write_attempts: list[dict],
    global_errors: list[str],
    screenshots: list[str],
) -> dict:
    href = pr["href"]
    slug = pr["slug"]
    label = f"pr[{idx}] {pr['repo']}#{pr['number']}"
    pr_errors: list[str] = []
    pr_shots: list[str] = []
    checks = {
        "overview_dual_column": False,
        "rail_no_root": False,
        "pr_pill_menu": False,
        "no_static_file_mode": False,
        "files_stream_cards": 0,
        "file_filter_checked": False,
        "floating_mode_checked": None,
        "md_full_checked": None,
        "comments_panel_checked": False,
        "scope_popover_desktop": None,
        "drawer_390": None,
        "drawer_360": None,
        "drawer_844": None,
        "archived_verified": False,
    }
    browser_protocols: list[dict] = []
    browser_api_responses: list[dict] = []
    warm_state_probe = None
    warm_diffs_probe = None

    ctx = browser.new_context(viewport={"width": 1440, "height": 900}, is_mobile=False, has_touch=False)
    attach_write_guard(ctx, write_attempts, global_errors)
    page = ctx.new_page()
    mon = attach_page_monitors(page)
    try:
        page.goto(f"{base_url}{href}", wait_until="domcontentloaded", timeout=25000)
        page.wait_for_function(
            "() => (document.querySelector('#prTitle')?.textContent || '').trim().length > 0",
            timeout=20000,
        )
        # Single-shell defaults to Overview dual-column + right metadata rail
        page.locator(".overview-layout").wait_for(state="visible", timeout=15000)
        if not page.locator(".ov-rail").is_visible() or not page.locator("#ovStatusValue").is_visible():
            pr_errors.append(f"{label} desktop: Overview right metadata rail not visible")
        else:
            checks["overview_dual_column"] = True
            rail_text = page.locator(".ov-rail").inner_text()
            if "(root)" in rail_text:
                pr_errors.append(f"{label} desktop: unexpected '(root)' label in Overview right rail")
            else:
                checks["rail_no_root"] = True

        # Verify PR pill dropdown menu opens & closes cleanly via Escape (GET-only, zero writes)
        pr_pill_btn = page.locator("#prGhBtn")
        if pr_pill_btn.count() > 0 and pr_pill_btn.first.is_visible():
            pr_pill_btn.first.click()
            page.locator("#prPillMenu").wait_for(state="visible", timeout=5000)
            menu_text = page.locator("#prPillMenu").inner_text()
            for expected_item in (
                "Open in GitHub",
                "Copy GitHub URL",
                "Copy branch name",
                "Copy checkout command",
                "Copy pull request number",
            ):
                if expected_item not in menu_text:
                    pr_errors.append(f"{label} desktop: PR pill menu missing {expected_item!r}")
            check_popover_bounds(page, "#prPillMenu", 1440, f"{label} desktop", pr_errors)
            page.keyboard.press("Escape")
            page.wait_for_function("() => !document.querySelector('#prPillMenu')", timeout=5000)
            checks["pr_pill_menu"] = True

        ov_outline = check_overflow(page)
        if ov_outline["overflow"]:
            pr_errors.append(
                f"{label} Overview overflow: {ov_outline['scrollWidth']} > {ov_outline['innerWidth']}"
            )
        zh_outline = find_legacy_zh_chrome(page)
        if zh_outline:
            pr_errors.append(f"{label} desktop Overview legacy Chinese controls: {zh_outline}")

        arch_info = assert_archived_controls(page, pr_errors, f"{label} desktop")
        if arch_info["is_archived"] or pr["archived"]:
            if not arch_info["is_archived"]:
                pr_errors.append(f"{label} desktop: expected Archived pill for archived repository")
            else:
                checks["archived_verified"] = True

        shot_ov = f"pr-{idx}-{slug}-overview-1440x900.png"
        page.screenshot(path=str(out_dir / shot_ov), full_page=False)
        pr_shots.append(shot_ov)
        screenshots.append(shot_ov)

        # Switch to Diff view
        page.locator("#viewSwitch button[data-view='files']").click()
        page.wait_for_function(
            "() => document.querySelector(\"#viewSwitch button[data-view='files']\")?.getAttribute('aria-pressed') === 'true'",
            timeout=10000,
        )
        page.locator(".file-card[data-file], #root .empty").first.wait_for(state="visible", timeout=20000)

        static_mode_count = page.locator(".file-head .file-mode").count()
        if static_mode_count > 0:
            pr_errors.append(
                f"{label} desktop: found {static_mode_count} static .file-head .file-mode controls"
            )
        else:
            checks["no_static_file_mode"] = True

        cards = page.locator(".file-card[data-file]")
        card_count = cards.count()
        checks["files_stream_cards"] = card_count
        if card_count > 0:
            first_card = cards.first
            first_cls = first_card.get_attribute("class") or ""
            if "is-collapsed" in first_cls:
                first_card.locator(".file-toggle").click()
            page.wait_for_function(
                "() => !!document.querySelector('.file-card:not(.is-collapsed) .diff-body, "
                ".file-card:not(.is-collapsed) .raw-body, "
                ".file-card:not(.is-collapsed) .md-body, "
                ".file-card:not(.is-collapsed) .empty')",
                timeout=15000,
            )

            # Verify Filter files... input filters sidebar tree & Escape restores
            filter_inp = page.locator("#fileFilterInput")
            if filter_inp.count() > 0 and filter_inp.is_visible():
                total_tree = page.locator("#sidebarTree .tree-file").count()
                first_path = first_card.get_attribute("data-file") or ""
                needle = first_path.rsplit("/", 1)[-1]
                filter_inp.fill(needle)
                filtered_tree = page.locator("#sidebarTree .tree-file").count()
                if filtered_tree < 1 or filtered_tree > total_tree:
                    pr_errors.append(
                        f"{label} Filter files unexpected count: needle={needle!r} filtered={filtered_tree} total={total_tree}"
                    )
                filter_inp.press("Escape")
                restored_tree = page.locator("#sidebarTree .tree-file").count()
                if restored_tree != total_tree:
                    pr_errors.append(
                        f"{label} Filter files Escape did not restore tree: {restored_tree} != {total_tree}"
                    )
                checks["file_filter_checked"] = True

        browser_protocols = page.evaluate(
            """() => performance.getEntriesByType('resource')
              .filter((e) => e.name.includes('/api/state') || e.name.includes('/api/diffs'))
              .map((e) => ({
                name: e.name,
                protocol: e.nextHopProtocol || '',
                duration_ms: Math.round(e.duration * 100) / 100,
                transfer_size: e.transferSize || 0,
              }))"""
        )

        ov_desktop = check_overflow(page)
        if ov_desktop["overflow"]:
            pr_errors.append(f"{label} desktop Diff overflow: {ov_desktop['scrollWidth']} > {ov_desktop['innerWidth']}")
        zh_desktop = find_legacy_zh_chrome(page)
        if zh_desktop:
            pr_errors.append(f"{label} desktop Diff legacy Chinese controls: {zh_desktop}")

        shot_desktop = f"pr-{idx}-{slug}-1440x900.png"
        page.screenshot(path=str(out_dir / shot_desktop), full_page=False)
        pr_shots.append(shot_desktop)
        screenshots.append(shot_desktop)

        # Verify Linear 2-line Commits popover on Diff sub-toolbar
        scope_toggle = page.locator("#scopeToggle")
        if scope_toggle.count() > 0 and scope_toggle.first.is_visible():
            scope_toggle.first.click()
            page.locator("#scopePop").wait_for(state="visible", timeout=5000)
            bounds = check_popover_bounds(page, "#scopePop", 1440, f"{label} desktop", pr_errors)
            commit_rows = page.locator("#scopePop .scope-commit").count()
            subj_rows = page.locator("#scopePop .scope-commit .scope-subj").count()
            meta_rows = page.locator("#scopePop .scope-commit .scope-meta").count()
            if commit_rows != subj_rows or commit_rows != meta_rows:
                pr_errors.append(
                    f"{label} desktop 2-line Commits popover structure mismatch: rows={commit_rows} subj={subj_rows} meta={meta_rows}"
                )
            page.keyboard.press("Escape")
            page.wait_for_function(
                "() => !!document.querySelector('#scopePop')?.hidden",
                timeout=5000,
            )
            checks["scope_popover_desktop"] = {
                "bounds": bounds,
                "commit_rows": commit_rows,
                "closed_by_escape": True,
            }

        # Verify Markdown Full rendering if PR has .md file
        md_card_path = page.evaluate(
            """() => {
              for (const el of document.querySelectorAll('.file-card[data-file]')) {
                const f = el.getAttribute('data-file') || '';
                if (f.toLowerCase().endsWith('.md')) return f;
              }
              return null;
            }"""
        )
        if md_card_path:
            md_card = page.locator(f'.file-card[data-file="{md_card_path}"]').first
            md_cls = md_card.get_attribute("class") or ""
            if "is-collapsed" in md_cls:
                md_card.locator(".file-toggle").click()
            md_card.scroll_into_view_if_needed()
            page.mouse.move(10, 10)
            page.wait_for_timeout(200)
            md_float_off = md_card.locator(".card-float-tools").evaluate(
                "el => ({ opacity: getComputedStyle(el).opacity, pe: getComputedStyle(el).pointerEvents })"
            )
            if md_float_off != {"opacity": "0", "pe": "none"}:
                pr_errors.append(f"{label} md .card-float-tools not hidden by default: {md_float_off}")
            md_card.hover()
            src_btn = md_card.locator(".float-mode-pill button[data-set-mode='diff']")
            prev_btn = md_card.locator(".float-mode-pill button[data-set-mode='preview']")
            if (
                src_btn.get_attribute("data-tip") != "Show source diff"
                or prev_btn.get_attribute("data-tip") != "Show Markdown preview"
            ):
                pr_errors.append(
                    f"{label} md floating mode pill tooltips mismatch: "
                    f"{src_btn.get_attribute('data-tip')!r}/{prev_btn.get_attribute('data-tip')!r}"
                )
            prev_btn.click()
            md_card.locator(".md-body, .empty").first.wait_for(state="visible", timeout=15000)
            if prev_btn.get_attribute("aria-pressed") != "true":
                pr_errors.append(f"{label} md Preview button aria-pressed != true for {md_card_path}")
            ov_md = check_overflow(page)
            if ov_md["overflow"]:
                pr_errors.append(
                    f"{label} md Preview ({md_card_path}) overflow: "
                    f"{ov_md['scrollWidth']} > {ov_md['innerWidth']}"
                )
            shot_md = f"pr-{idx}-{slug}-md-preview-1440x900.png"
            page.screenshot(path=str(out_dir / shot_md), full_page=False)
            pr_shots.append(shot_md)
            screenshots.append(shot_md)
            checks["md_full_checked"] = md_card_path
            checks["floating_mode_checked"] = "MarkdownPreview"
            md_card.hover()
            src_btn.click()
            md_card.locator(".diff-body, .empty").first.wait_for(state="visible", timeout=15000)
        elif card_count > 0:
            first_card = cards.first
            if first_card.locator(".float-mode-pill").count() != 0:
                pr_errors.append(f"{label} desktop: non-Markdown card must not render .float-mode-pill")
            first_card.hover()
            if first_card.locator(".float-comment-btn").is_visible():
                checks["floating_mode_checked"] = "CodeHoverCommentOnly"
            else:
                pr_errors.append(f"{label} desktop: floating .float-comment-btn not visible on hover")

        # Verify Comments panel opens cleanly and closes via Escape
        inbox_btn = page.locator("#inboxBtn")
        if inbox_btn.count() > 0 and inbox_btn.first.is_visible():
            inbox_btn.first.click()
            page.wait_for_function(
                "() => document.querySelector('#inboxBtn')?.getAttribute('aria-pressed') === 'true'",
                timeout=10000,
            )
            ov_inbox = check_overflow(page)
            if ov_inbox["overflow"]:
                pr_errors.append(
                    f"{label} Comments panel overflow: {ov_inbox['scrollWidth']} > {ov_inbox['innerWidth']}"
                )
            checks["comments_panel_checked"] = True
            page.keyboard.press("Escape")
            page.wait_for_function(
                "() => document.querySelector('#inboxBtn')?.getAttribute('aria-pressed') === 'false'",
                timeout=10000,
            )
    except PlaywrightError as exc:
        pr_errors.append(f"{label} desktop exception: {exc}")
    finally:
        browser_api_responses = list(mon["api_responses"])
        ctx.close()

    if mon["pageerrors"]:
        pr_errors.append(f"{label} desktop pageerrors: {mon['pageerrors']}")
    if mon["console_errors"]:
        pr_errors.append(f"{label} desktop console_errors: {mon['console_errors']}")
    if mon["http_errors"]:
        pr_errors.append(f"{label} desktop http_errors: {mon['http_errors']}")

    conn = make_connection(base_url)
    try:
        warm_state_probe = http_get_probe(base_url, f"{href}api/state", conn=conn)
        if warm_state_probe["status"] != 200 or not isinstance(warm_state_probe["json"], dict):
            pr_errors.append(f"{label}: warm GET api/state failed (status={warm_state_probe['status']})")
        else:
            if warm_state_probe["latency_ms"] >= WARM_STATE_BUDGET_MS:
                pr_errors.append(
                    f"{label}: warm /api/state latency {warm_state_probe['latency_ms']}ms "
                    f">= {WARM_STATE_BUDGET_MS}ms budget"
                )
            if warm_state_probe["http_version"] != "HTTP/1.1":
                pr_errors.append(
                    f"{label}: /api/state expected HTTP/1.1, got {warm_state_probe['http_version']}"
                )
            if warm_state_probe["raw_bytes"] >= GZIP_MIN_BYTES and not warm_state_probe["gzip"]:
                pr_errors.append(
                    f"{label}: /api/state >= {GZIP_MIN_BYTES}B not gzipped "
                    f"(encoding={warm_state_probe['content_encoding']})"
                )
            st = warm_state_probe["json"]
            base_sha = st.get("base")
            head_sha = st.get("head")
            if base_sha and head_sha:
                q = urlencode({"base": base_sha, "head": head_sha})
                warm_diffs_probe = http_get_probe(base_url, f"{href}api/diffs?{q}", conn=conn)
                if warm_diffs_probe["status"] != 200:
                    pr_errors.append(f"{label}: warm GET api/diffs failed (status={warm_diffs_probe['status']})")
                else:
                    if warm_diffs_probe["http_version"] != "HTTP/1.1":
                        pr_errors.append(
                            f"{label}: /api/diffs expected HTTP/1.1, got {warm_diffs_probe['http_version']}"
                        )
                    if warm_diffs_probe["raw_bytes"] >= GZIP_MIN_BYTES and not warm_diffs_probe["gzip"]:
                        pr_errors.append(
                            f"{label}: /api/diffs >= {GZIP_MIN_BYTES}B not gzipped "
                            f"(encoding={warm_diffs_probe['content_encoding']})"
                        )
    except (OSError, http.client.HTTPException, RuntimeError, ValueError) as exc:
        pr_errors.append(f"{label} warm API probe exception: {exc}")
    finally:
        conn.close()

    for width, height, drawer_key in PR_MOBILE_VIEWPORTS:
        vp_label = f"{width}x{height}"
        mctx = browser.new_context(
            viewport={"width": width, "height": height},
            is_mobile=True,
            has_touch=True,
        )
        attach_write_guard(mctx, write_attempts, global_errors)
        mpage = mctx.new_page()
        mmon = attach_page_monitors(mpage)
        try:
            mpage.goto(f"{base_url}{href}", wait_until="domcontentloaded", timeout=25000)
            mpage.wait_for_function(
                "() => (document.querySelector('#prTitle')?.textContent || '').trim().length > 0",
                timeout=20000,
            )
            mpage.locator(".overview-layout").wait_for(state="visible", timeout=20000)
            ov_m_ov = check_overflow(mpage)
            if ov_m_ov["overflow"]:
                pr_errors.append(f"{label} {vp_label} Overview overflow: {ov_m_ov['scrollWidth']} > {ov_m_ov['innerWidth']}")
            zh_m = find_legacy_zh_chrome(mpage)
            if zh_m:
                pr_errors.append(f"{label} {vp_label} legacy Chinese controls: {zh_m}")
            assert_archived_controls(mpage, pr_errors, f"{label} {vp_label}")

            drawer_result = {}
            # Open & close mobile Reviews drawer
            menu_btn = mpage.locator("#hubMenuBtn")
            if menu_btn.count() > 0 and menu_btn.is_visible():
                menu_btn.click()
                mpage.locator("#hubSidebar").wait_for(state="visible", timeout=5000)
                ov_hdrawer = check_overflow(mpage)
                if ov_hdrawer["overflow"]:
                    pr_errors.append(
                        f"{label} {vp_label} hub drawer overflow: {ov_hdrawer['scrollWidth']} > {ov_hdrawer['innerWidth']}"
                    )
                mpage.keyboard.press("Escape")
                mpage.wait_for_function(
                    "() => !document.body.classList.contains('hub-drawer-open')",
                    timeout=5000,
                )
                drawer_result["hub_drawer"] = True

            # Switch to Diff view on mobile & inspect #mDrawer + .m-commits
            mpage.locator("#viewSwitch button[data-view='files']").click()
            mpage.wait_for_function(
                "() => document.querySelector(\"#viewSwitch button[data-view='files']\")?.getAttribute('aria-pressed') === 'true'",
                timeout=10000,
            )
            mpage.locator(".file-card[data-file], #root .empty").first.wait_for(state="visible", timeout=20000)
            ov_m_diff = check_overflow(mpage)
            if ov_m_diff["overflow"]:
                pr_errors.append(f"{label} {vp_label} Diff overflow: {ov_m_diff['scrollWidth']} > {ov_m_diff['innerWidth']}")

            if width == 390:
                shot_mobile = f"pr-{idx}-{slug}-{vp_label}.png"
                mpage.screenshot(path=str(out_dir / shot_mobile), full_page=False)
                pr_shots.append(shot_mobile)
                screenshots.append(shot_mobile)

            mpick = mpage.locator("#mPick")
            if mpick.count() > 0 and mpick.first.is_visible():
                mpick.first.click()
                mpage.locator("#mDrawer").wait_for(state="visible", timeout=5000)
                mcommits = mpage.locator("#mDrawer .m-commits > summary")
                if mcommits.count() > 0 and mcommits.first.is_visible():
                    mcommits.first.click()
                d_bounds = check_popover_bounds(mpage, "#mDrawer", width, f"{label} {vp_label}", pr_errors)
                ov_drawer = check_overflow(mpage)
                if ov_drawer["overflow"]:
                    pr_errors.append(
                        f"{label} {vp_label} #mDrawer overflow: {ov_drawer['scrollWidth']} > {ov_drawer['innerWidth']}"
                    )
                mpage.keyboard.press("Escape")
                mpage.wait_for_function(
                    "() => !!document.querySelector('#mDrawer')?.hidden",
                    timeout=5000,
                )
                drawer_result["m_drawer"] = {"bounds": d_bounds, "closed_by_escape": True}

            checks[drawer_key] = drawer_result or None
        except PlaywrightError as exc:
            pr_errors.append(f"{label} {vp_label} exception: {exc}")
        finally:
            mctx.close()

        if mmon["pageerrors"]:
            pr_errors.append(f"{label} {vp_label} pageerrors: {mmon['pageerrors']}")
        if mmon["console_errors"]:
            pr_errors.append(f"{label} {vp_label} console_errors: {mmon['console_errors']}")
        if mmon["http_errors"]:
            pr_errors.append(f"{label} {vp_label} http_errors: {mmon['http_errors']}")

    global_errors.extend(pr_errors)

    def strip_json(probe: dict | None) -> dict | None:
        if probe is None:
            return None
        return {k: v for k, v in probe.items() if k != "json"}

    return {
        "repo": pr["repo"],
        "number": pr["number"],
        "href": href,
        "title": pr["title"],
        "archived": pr["archived"],
        "warm_api_state": strip_json(warm_state_probe),
        "warm_api_diffs": strip_json(warm_diffs_probe),
        "browser_api_responses": browser_api_responses,
        "browser_protocols": browser_protocols,
        "checks": checks,
        "screenshots": pr_shots,
        "passed": len(pr_errors) == 0,
        "errors": pr_errors,
    }


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Strictly GET-only live inspection gate for Show Me Change Hub."
    )
    parser.add_argument("--url", default=DEFAULT_URL, help=f"Hub base URL (default: {DEFAULT_URL})")
    parser.add_argument(
        "--max-prs",
        type=int,
        default=DEFAULT_MAX_PRS,
        help=f"Maximum number of Open PRs to inspect (default: {DEFAULT_MAX_PRS})",
    )
    parser.add_argument("--out", type=Path, default=None, help="Output directory for screenshots and live-report.json")
    args = parser.parse_args(argv)
    if args.max_prs < 1:
        parser.error("--max-prs must be >= 1")
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    base_url = args.url.rstrip("/")
    out_dir = args.out if args.out is not None else Path(mkdtemp(prefix="show-me-change-live-"))
    out_dir.mkdir(parents=True, exist_ok=True)
    out_dir = out_dir.resolve()
    print(out_dir, flush=True)

    write_attempts: list[dict] = []
    global_errors: list[str] = []
    screenshots: list[str] = []
    hub_results: list[dict] = []
    pr_results: list[dict] = []
    hub_api_meta: dict = {}

    try:
        candidates, hub_api_meta = select_candidate_prs(base_url, args.max_prs)
    except (OSError, http.client.HTTPException, RuntimeError, ValueError) as exc:
        global_errors.append(f"failed to fetch live Open PR list from {base_url}: {exc}")
        candidates = []

    if not global_errors:
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            try:
                hub_results = verify_hub_viewports(
                    browser, base_url, out_dir, write_attempts, global_errors, screenshots
                )
                for idx, pr in enumerate(candidates, start=1):
                    pr_results.append(
                        verify_single_pr(
                            browser, base_url, pr, idx, out_dir, write_attempts, global_errors, screenshots
                        )
                    )
            finally:
                browser.close()

    state_latencies = [
        p["warm_api_state"]["latency_ms"]
        for p in pr_results
        if p.get("warm_api_state") and p["warm_api_state"].get("latency_ms") is not None
    ]
    max_state_ms = max(state_latencies) if state_latencies else None

    passed = len(global_errors) == 0 and len(write_attempts) == 0
    report = {
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "base_url": base_url,
        "max_prs": args.max_prs,
        "warm_state_budget_ms": WARM_STATE_BUDGET_MS,
        "max_warm_state_ms": max_state_ms,
        "passed": passed,
        "write_attempts": write_attempts,
        "hub_api": hub_api_meta,
        "hub_viewports": hub_results,
        "prs_inspected": len(pr_results),
        "prs": pr_results,
        "screenshots": screenshots,
        "errors": global_errors,
    }
    report_path = out_dir / "live-report.json"
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(
        f"[verify-live] {'PASS' if passed else 'FAIL'} url={base_url} "
        f"hub_vps={len(hub_results)} prs={len(pr_results)} "
        f"max_warm_state_ms={max_state_ms} write_attempts={len(write_attempts)} "
        f"screenshots={len(screenshots)} report={report_path}",
        flush=True,
    )
    if global_errors:
        for err in global_errors:
            print(f"[verify-live] ERROR: {err}", file=sys.stderr, flush=True)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
