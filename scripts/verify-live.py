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

HUB_CHROME_SELECTOR = (
    "header, .tabs, .tabs button, .signal, .more-btn, .empty, #filterBar, #syncPop, button"
)
PR_CHROME_SELECTOR = (
    "header, #viewSwitch, #viewSwitch button, #inboxBtn, #prActions, "
    ".file-mode button, .read-btn, #scopeToggle, #scopePop, .m-bar, "
    "#heroStateBadge, .read-stat, .stale-banner > summary, #inboxSeg, .empty"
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


def find_legacy_zh_chrome(page, selector: str) -> list[dict]:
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
            if (style.display === 'none' || el.hidden) continue;
            checkText(el.tagName.toLowerCase() + (el.id ? '#' + el.id : ''), (el.innerText || '').trim());
            checkText(el.tagName.toLowerCase() + '[aria-label]', el.getAttribute('aria-label') || '');
            checkText(el.tagName.toLowerCase() + '[placeholder]', el.getAttribute('placeholder') || '');
          }
          const searchInput = document.querySelector('#q');
          if (searchInput) {
            checkText('#q[placeholder]', searchInput.getAttribute('placeholder') || '');
            checkText('#q[aria-label]', searchInput.getAttribute('aria-label') || '');
          }
          return hits;
        }""",
        {"selector": selector, "banned": list(LEGACY_ZH_CONTROLS)},
    )


def count_local_cards(page) -> dict:
    return page.evaluate(
        """() => {
          const localLinks = document.querySelectorAll("a.row[href*='/local/']").length;
          let localBadges = 0;
          for (const el of document.querySelectorAll('.signal, .repo-tag, .badge')) {
            if ((el.textContent || '').trim().toLowerCase() === 'local') localBadges += 1;
          }
          return { local_links: localLinks, local_badges: localBadges, total: localLinks + localBadges };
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
        tabs_checked = False
        open_count = 0
        history_count = 0
        try:
            page.goto(f"{base_url}/", wait_until="domcontentloaded", timeout=20000)
            page.locator("#list .row, #list .empty").first.wait_for(state="visible", timeout=15000)
            page.wait_for_function(
                "() => (document.querySelector('#list')?.textContent || '').trim() !== 'Loading...'",
                timeout=15000,
            )

            ov_open = check_overflow(page)
            if ov_open["overflow"]:
                vp_errors.append(
                    f"hub {vp_label} Open overflow: {ov_open['scrollWidth']} > {ov_open['innerWidth']}"
                )
            local_open = count_local_cards(page)
            if local_open["total"] > 0:
                vp_errors.append(f"hub {vp_label} Open found Local cards/badges: {local_open}")
            zh_open = find_legacy_zh_chrome(page, HUB_CHROME_SELECTOR)
            if zh_open:
                vp_errors.append(f"hub {vp_label} Open legacy Chinese controls: {zh_open}")

            open_count = page.locator("#list .row").count()
            shot_name = f"hub-{vp_label}.png"
            page.screenshot(path=str(out_dir / shot_name), full_page=False)
            screenshots.append(shot_name)

            hist_btn = page.locator("button[data-tab='history']")
            open_btn = page.locator("button[data-tab='open']")
            hist_btn.click()
            page.wait_for_function(
                "() => document.querySelector(\"button[data-tab='history']\")?.getAttribute('aria-pressed') === 'true'"
                " && (document.querySelector('#list')?.textContent || '').trim() !== 'Loading...'",
                timeout=15000,
            )
            page.locator("#list .row, #list .empty").first.wait_for(state="visible", timeout=15000)
            history_count = page.locator("#list .row").count()
            ov_hist = check_overflow(page)
            if ov_hist["overflow"]:
                vp_errors.append(
                    f"hub {vp_label} History overflow: {ov_hist['scrollWidth']} > {ov_hist['innerWidth']}"
                )
            local_hist = count_local_cards(page)
            if local_hist["total"] > 0:
                vp_errors.append(f"hub {vp_label} History found Local cards/badges: {local_hist}")
            zh_hist = find_legacy_zh_chrome(page, HUB_CHROME_SELECTOR)
            if zh_hist:
                vp_errors.append(f"hub {vp_label} History legacy Chinese controls: {zh_hist}")

            open_btn.click()
            page.wait_for_function(
                "() => document.querySelector(\"button[data-tab='open']\")?.getAttribute('aria-pressed') === 'true'",
                timeout=10000,
            )
            page.locator("#list .row, #list .empty").first.wait_for(state="visible", timeout=15000)
            tabs_checked = True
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
                "history_rows": history_count,
                "tabs_switched": tabs_checked,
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
                    outline_topics = (st.get("outline") or {}).get("topics") or []
                    pr_body = ((st.get("pr_meta") or {}).get("body") or "").strip()
                    has_overview = bool(outline_topics or pr_body)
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
        "files_stream_cards": 0,
        "overview_switched": False,
        "md_full_checked": None,
        "comments_panel_checked": False,
        "scope_popover_desktop": None,
        "scope_popover_390": None,
        "scope_popover_360": None,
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
        page.locator(".file-card[data-file], #root .empty").first.wait_for(state="visible", timeout=20000)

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
            pr_errors.append(f"{label} desktop overflow: {ov_desktop['scrollWidth']} > {ov_desktop['innerWidth']}")
        zh_desktop = find_legacy_zh_chrome(page, PR_CHROME_SELECTOR)
        if zh_desktop:
            pr_errors.append(f"{label} desktop legacy Chinese controls: {zh_desktop}")

        arch_info = assert_archived_controls(page, pr_errors, f"{label} desktop")
        if arch_info["is_archived"] or pr["archived"]:
            if not arch_info["is_archived"]:
                pr_errors.append(f"{label} desktop: expected Archived pill for archived repository")
            else:
                checks["archived_verified"] = True

        shot_desktop = f"pr-{idx}-{slug}-1440x900.png"
        page.screenshot(path=str(out_dir / shot_desktop), full_page=False)
        pr_shots.append(shot_desktop)
        screenshots.append(shot_desktop)

        overview_btn = page.locator("#viewSwitch button[data-view='outline']")
        files_btn = page.locator("#viewSwitch button[data-view='files']")
        if overview_btn.count() > 0 and overview_btn.first.is_visible():
            overview_btn.first.click()
            page.wait_for_function(
                "() => document.querySelector(\"#viewSwitch button[data-view='outline']\")?.getAttribute('aria-pressed') === 'true'",
                timeout=10000,
            )
            ov_outline = check_overflow(page)
            if ov_outline["overflow"]:
                pr_errors.append(
                    f"{label} Overview overflow: {ov_outline['scrollWidth']} > {ov_outline['innerWidth']}"
                )
            checks["overview_switched"] = True
            files_btn.first.click()
            page.wait_for_function(
                "() => document.querySelector(\"#viewSwitch button[data-view='files']\")?.getAttribute('aria-pressed') === 'true'",
                timeout=10000,
            )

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
            full_btn = md_card.locator("button[data-set-mode='full']")
            full_btn.click()
            md_card.locator(".md-body, .empty").first.wait_for(state="visible", timeout=15000)
            if full_btn.get_attribute("aria-pressed") != "true":
                pr_errors.append(f"{label} md Full button aria-pressed != true for {md_card_path}")
            ov_md = check_overflow(page)
            if ov_md["overflow"]:
                pr_errors.append(
                    f"{label} md Full ({md_card_path}) overflow: {ov_md['scrollWidth']} > {ov_md['innerWidth']}"
                )
            shot_md = f"pr-{idx}-{slug}-md-full-1440x900.png"
            page.screenshot(path=str(out_dir / shot_md), full_page=False)
            pr_shots.append(shot_md)
            screenshots.append(shot_md)
            checks["md_full_checked"] = md_card_path
            md_card.locator("button[data-set-mode='diff']").click()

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

        scope_toggle = page.locator("#scopeToggle")
        if scope_toggle.count() > 0 and scope_toggle.first.is_visible():
            scope_toggle.first.click()
            page.locator("#scopePop").wait_for(state="visible", timeout=5000)
            bounds = check_popover_bounds(page, "#scopePop", 1440, f"{label} desktop", pr_errors)
            page.keyboard.press("Escape")
            page.wait_for_function(
                "() => !!document.querySelector('#scopePop')?.hidden",
                timeout=5000,
            )
            checks["scope_popover_desktop"] = {"bounds": bounds, "closed_by_escape": True}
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

    for width, height, scope_key in ((390, 844, "scope_popover_390"), (360, 740, "scope_popover_360")):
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
            mpage.locator(".file-card[data-file], #root .empty").first.wait_for(state="visible", timeout=20000)
            ov_m = check_overflow(mpage)
            if ov_m["overflow"]:
                pr_errors.append(f"{label} {vp_label} overflow: {ov_m['scrollWidth']} > {ov_m['innerWidth']}")
            zh_m = find_legacy_zh_chrome(mpage, PR_CHROME_SELECTOR)
            if zh_m:
                pr_errors.append(f"{label} {vp_label} legacy Chinese controls: {zh_m}")
            assert_archived_controls(mpage, pr_errors, f"{label} {vp_label}")

            if width == 390:
                shot_mobile = f"pr-{idx}-{slug}-{vp_label}.png"
                mpage.screenshot(path=str(out_dir / shot_mobile), full_page=False)
                pr_shots.append(shot_mobile)
                screenshots.append(shot_mobile)

            scope_result = {}
            overview_btn = mpage.locator("#viewSwitch button[data-view='outline']")
            files_btn = mpage.locator("#viewSwitch button[data-view='files']")
            if overview_btn.count() > 0 and overview_btn.first.is_visible():
                overview_btn.first.click()
                mpage.wait_for_function(
                    "() => document.querySelector(\"#viewSwitch button[data-view='outline']\")?.getAttribute('aria-pressed') === 'true'",
                    timeout=10000,
                )
                mtoggle = mpage.locator("#scopeToggle")
                if mtoggle.count() > 0 and mtoggle.first.is_visible():
                    mtoggle.first.click()
                    mpage.locator("#scopePop").wait_for(state="visible", timeout=5000)
                    bounds = check_popover_bounds(mpage, "#scopePop", width, f"{label} {vp_label}", pr_errors)
                    ov_pop = check_overflow(mpage)
                    if ov_pop["overflow"]:
                        pr_errors.append(
                            f"{label} {vp_label} #scopePop overflow: {ov_pop['scrollWidth']} > {ov_pop['innerWidth']}"
                        )
                    mpage.keyboard.press("Escape")
                    mpage.wait_for_function(
                        "() => !!document.querySelector('#scopePop')?.hidden",
                        timeout=5000,
                    )
                    scope_result["scope_pop"] = {"bounds": bounds, "closed_by_escape": True}
                files_btn.first.click()
                mpage.wait_for_function(
                    "() => document.querySelector(\"#viewSwitch button[data-view='files']\")?.getAttribute('aria-pressed') === 'true'",
                    timeout=10000,
                )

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
                scope_result["m_drawer"] = {"bounds": d_bounds, "closed_by_escape": True}

            checks[scope_key] = scope_result or None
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

    passed = len(global_errors) == 0 and len(write_attempts) == 0
    report = {
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "base_url": base_url,
        "max_prs": args.max_prs,
        "warm_state_budget_ms": WARM_STATE_BUDGET_MS,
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

    state_latencies = [
        p["warm_api_state"]["latency_ms"]
        for p in pr_results
        if p.get("warm_api_state") and p["warm_api_state"].get("latency_ms") is not None
    ]
    max_state_ms = max(state_latencies) if state_latencies else None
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
