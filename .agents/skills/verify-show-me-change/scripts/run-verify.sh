#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../../../.." && pwd)"

DEFAULT_LIVE_URL="http://127.0.0.1:42739"
MODE="full"
WITH_LIVE=0
LIVE_URL="$DEFAULT_LIVE_URL"
OUT_DIR=""

usage() {
  cat <<'USAGE'
Usage: run-verify.sh [--doctor] [--live [URL]] [--live-only [URL]] [--out <dir>]

Options:
  --doctor           Run read-only preflight checks (toolchain, staged files, Chromium, port 42739 status).
  --live [URL]       Run all isolated suites plus strictly GET-only live inspection (default URL: http://127.0.0.1:42739).
  --live-only [URL]  Run only strictly GET-only live inspection (default URL: http://127.0.0.1:42739).
  --out <dir>        Directory for summary.json, step logs, and evidence/ screenshots (default: /tmp/smc-verify-XXXXXX).
  -h, --help         Show this help message.
USAGE
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --doctor)
      MODE="doctor"
      shift
      ;;
    --live)
      WITH_LIVE=1
      if [[ $# -ge 2 && "$2" != -* ]]; then
        LIVE_URL="$2"
        shift 2
      else
        LIVE_URL="$DEFAULT_LIVE_URL"
        shift
      fi
      ;;
    --live-only)
      MODE="live-only"
      WITH_LIVE=1
      if [[ $# -ge 2 && "$2" != -* ]]; then
        LIVE_URL="$2"
        shift 2
      else
        LIVE_URL="$DEFAULT_LIVE_URL"
        shift
      fi
      ;;
    --out)
      [[ $# -ge 2 ]] || { echo "Missing value for --out" >&2; exit 2; }
      OUT_DIR="$2"
      shift 2
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "Unknown argument: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

ACTIVE_CHILD_PID=""
ACTIVE_STEP_TMP=""
cleanup_on_signal() {
  if [[ -n "$ACTIVE_CHILD_PID" ]] && kill -0 "$ACTIVE_CHILD_PID" 2>/dev/null; then
    kill "$ACTIVE_CHILD_PID" 2>/dev/null || true
    wait "$ACTIVE_CHILD_PID" 2>/dev/null || true
  fi
  if [[ -n "$ACTIVE_STEP_TMP" && -d "$ACTIVE_STEP_TMP" ]]; then
    rm -rf "$ACTIVE_STEP_TMP"
  fi
}
trap cleanup_on_signal INT TERM

snapshot_repo_pids() {
  python3 - "$REPO_ROOT" <<'PY'
import subprocess, sys
root = sys.argv[1]
out = subprocess.check_output(["ps", "-eo", "pid=,args="], text=True)
pids = []
for line in out.splitlines():
    line = line.strip()
    if not line:
        continue
    pid_s, _, cmd = line.partition(" ")
    if root in cmd and ("scripts/review.py" in cmd or "scripts/hub.py" in cmd):
        pids.append(pid_s.strip())
print(" ".join(sorted(set(pids))))
PY
}

collect_step_evidence() {
  local step_tmp="$1"
  local log_file="$2"
  local dest_dir="$3"
  python3 - "$step_tmp" "$log_file" "$dest_dir" <<'PY'
import shutil, sys
from pathlib import Path

step_tmp = Path(sys.argv[1]).resolve()
log_file = Path(sys.argv[2])
dest_arg = sys.argv[3]
dest_dir = Path(dest_arg).resolve() if dest_arg else None

found = []
seen = set()

def register(candidate: Path):
    try:
        resolved = candidate.resolve()
    except OSError:
        return
    if resolved in seen or not resolved.is_dir():
        return
    if dest_dir is not None and (resolved == dest_dir or dest_dir in resolved.parents or resolved in dest_dir.parents):
        return
    if not resolved.name.startswith("show-me-change-"):
        return
    seen.add(resolved)
    found.append(resolved)

if step_tmp.is_dir():
    for entry in sorted(step_tmp.iterdir()):
        register(entry)

if log_file.is_file():
    for raw in log_file.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or "show-me-change-" not in line:
            continue
        for token in (line, *line.split()):
            token = token.strip("'\",;:()[]")
            if "show-me-change-" in token:
                register(Path(token))

if dest_dir is not None:
    dest_dir.mkdir(parents=True, exist_ok=True)
    for src in found:
        shutil.copytree(src, dest_dir, dirs_exist_ok=True)

for src in found:
    if step_tmp not in src.parents:
        shutil.rmtree(src, ignore_errors=True)
PY
}

check_doctor_basics() {
  echo "[doctor] repo_root: $REPO_ROOT"
  for bin in python3 git uv bash; do
    command -v "$bin" >/dev/null 2>&1 || { echo "[doctor] FAIL: missing command '$bin'" >&2; return 1; }
  done

  python3 - "$REPO_ROOT" <<'PY'
import socket, sys
from pathlib import Path

root = Path(sys.argv[1]).resolve()
if sys.version_info < (3, 10):
    sys.exit(f"[doctor] FAIL: Python >= 3.10 required, got {sys.version.split()[0]}")
print(f"[doctor] python: {sys.version.split()[0]}")

required = [
    "scripts/review.py",
    "scripts/hub.py",
    "scripts/github_sync.py",
    "scripts/test-review.sh",
    "scripts/verify-hub.py",
    "scripts/verify-ui.py",
    "scripts/verify-live.py",
    "assets/index.html",
    "assets/hub.html",
    "assets/markdown.js",
    "assets/review-tools.js",
    "assets/markdown-it.js",
]
missing = [p for p in required if not (root / p).is_file()]
if missing:
    sys.exit(f"[doctor] FAIL: missing staged files: {', '.join(missing)}")

optional_suites = ["scripts/verify-e2e.py", "scripts/verify-perf.py"]
present_opt = [p for p in optional_suites if (root / p).is_file()]
absent_opt = [p for p in optional_suites if not (root / p).is_file()]
print(
    f"[doctor] optional suites: present={present_opt or 'none'} "
    f"pending={absent_opt or 'none'}"
)

sys.path.insert(0, str(root / "scripts"))
import review, hub
for mod in (review, hub):
    mod_path = Path(mod.__file__).resolve()
    if root not in mod_path.parents:
        sys.exit(f"[doctor] FAIL: module {mod.__name__} resolved outside checkout: {mod_path}")
print(f"[doctor] staged imports ok: {Path(review.__file__).resolve()}")

with socket.socket() as s:
    s.settimeout(0.3)
    live = s.connect_ex(("127.0.0.1", 42739)) == 0
print(f"[doctor] live_hub_42739: {'listening (read-only, untouched)' if live else 'not listening'}")
PY
}

run_playwright_doctor() {
  local doctor_tmp tmp_log rc=0
  doctor_tmp="$(mktemp -d /tmp/smc-doctor-XXXXXX)"
  ACTIVE_STEP_TMP="$doctor_tmp"
  tmp_log="$doctor_tmp/doctor.log"
  (
    cd "$REPO_ROOT"
    TMPDIR="$doctor_tmp" uv run --no-project --offline --with playwright==1.66.1 python "$REPO_ROOT/scripts/verify-ui.py" --doctor
  ) >"$tmp_log" 2>&1 || rc=$?
  collect_step_evidence "$doctor_tmp" "$tmp_log" ""
  if [[ $rc -ne 0 ]]; then
    echo "[doctor] FAIL: Playwright Chromium doctor failed (rc=$rc):" >&2
    cat "$tmp_log" >&2
    echo "[doctor] Hint: uv run --no-project --with playwright==1.66.1 playwright install chromium" >&2
    rm -rf "$doctor_tmp"
    ACTIVE_STEP_TMP=""
    return $rc
  fi
  rm -rf "$doctor_tmp"
  ACTIVE_STEP_TMP=""
  echo "[doctor] playwright chromium: ok (offline)"
}

HEAD_SHA="$(git -C "$REPO_ROOT" rev-parse HEAD 2>/dev/null || echo unknown)"
BRANCH="$(git -C "$REPO_ROOT" rev-parse --abbrev-ref HEAD 2>/dev/null || echo unknown)"
DIRTY="$(git -C "$REPO_ROOT" status --porcelain 2>/dev/null | wc -l | tr -d ' ')"

if [[ "$MODE" == "doctor" ]]; then
  BEFORE_PIDS="$(snapshot_repo_pids)"
  check_doctor_basics
  run_playwright_doctor
  AFTER_PIDS="$(snapshot_repo_pids)"
  if [[ "$BEFORE_PIDS" != "$AFTER_PIDS" ]]; then
    echo "[doctor] FAIL: unexpected leftover repo processes (before='$BEFORE_PIDS', after='$AFTER_PIDS')" >&2
    exit 1
  fi
  echo "[doctor] git: branch=$BRANCH head=$HEAD_SHA dirty_entries=$DIRTY"
  echo "[doctor] PASS"
  exit 0
fi

if [[ -z "$OUT_DIR" ]]; then
  OUT_DIR="$(mktemp -d /tmp/smc-verify-XXXXXX)"
else
  mkdir -p "$OUT_DIR"
fi
OUT_DIR="$(cd "$OUT_DIR" && pwd)"
mkdir -p "$OUT_DIR/logs" "$OUT_DIR/evidence"

BEFORE_PIDS="$(snapshot_repo_pids)"
check_doctor_basics | tee "$OUT_DIR/logs/doctor.log"

STEPS_FILE="$OUT_DIR/logs/.steps.jsonl"
: > "$STEPS_FILE"
OVERALL_RC=0

record_skipped_step() {
  local name="$1"
  local reason="$2"
  echo "[verify] SKIP ${name} (${reason})"
  python3 - "$STEPS_FILE" "$name" "$reason" <<'PY'
import json, sys
path, name, reason = sys.argv[1:]
with open(path, "a", encoding="utf-8") as fh:
    fh.write(
        json.dumps(
            {
                "name": name,
                "status": "skipped",
                "returncode": 0,
                "duration_s": 0.0,
                "log": None,
                "reason": reason,
            }
        )
        + "\n"
    )
PY
}

run_step() {
  local name="$1"
  local ev_sub="$2"
  shift 2
  local log_file="$OUT_DIR/logs/${name}.log"
  local step_tmp=""
  local t0 t1 rc=0
  t0="$(python3 -c 'import time; print(f"{time.monotonic():.3f}")')"
  echo "[verify] running ${name}..."
  if [[ -n "$ev_sub" ]]; then
    mkdir -p "$OUT_DIR/evidence/$ev_sub"
    step_tmp="$(mktemp -d /tmp/smc-step-XXXXXX)"
    ACTIVE_STEP_TMP="$step_tmp"
    (
      cd "$REPO_ROOT"
      TMPDIR="$step_tmp" "$@"
    ) >"$log_file" 2>&1 &
  else
    (
      cd "$REPO_ROOT"
      "$@"
    ) >"$log_file" 2>&1 &
  fi
  ACTIVE_CHILD_PID=$!
  wait "$ACTIVE_CHILD_PID" || rc=$?
  ACTIVE_CHILD_PID=""
  t1="$(python3 -c 'import time; print(f"{time.monotonic():.3f}")')"

  if [[ -n "$ev_sub" ]]; then
    collect_step_evidence "$step_tmp" "$log_file" "$OUT_DIR/evidence/$ev_sub"
    rm -rf "$step_tmp"
    ACTIVE_STEP_TMP=""
  fi

  local dur status
  dur="$(python3 -c "print(round(float('$t1') - float('$t0'), 2))")"
  if [[ $rc -eq 0 ]]; then
    status="passed"
  else
    status="failed"
  fi
  python3 - "$STEPS_FILE" "$name" "$status" "$rc" "$dur" "logs/${name}.log" <<'PY'
import json, sys
path, name, status, rc, dur, log_rel = sys.argv[1:]
with open(path, "a", encoding="utf-8") as fh:
    fh.write(
        json.dumps(
            {
                "name": name,
                "status": status,
                "returncode": int(rc),
                "duration_s": float(dur),
                "log": log_rel,
            }
        )
        + "\n"
    )
PY
  if [[ $rc -ne 0 ]]; then
    echo "[verify] FAIL ${name} (rc=${rc}, ${dur}s) -> ${log_file}" >&2
    OVERALL_RC=1
  else
    echo "[verify] PASS ${name} (${dur}s)"
  fi
}

run_optional_pw_suite() {
  local name="$1"
  local ev_sub="$2"
  local rel_script="$3"
  local abs_script="$REPO_ROOT/$rel_script"
  if [[ ! -f "$abs_script" ]]; then
    record_skipped_step "$name" "${rel_script} not present"
    return 0
  fi
  mkdir -p "$OUT_DIR/evidence/$ev_sub"
  if grep -q -- '--out' "$abs_script"; then
    run_step "$name" "$ev_sub" \
      uv run --no-project --offline --with playwright==1.66.1 \
      python "$abs_script" --out "$OUT_DIR/evidence/$ev_sub"
  else
    run_step "$name" "$ev_sub" \
      uv run --no-project --offline --with playwright==1.66.1 \
      python "$abs_script"
  fi
}

SUMMARY_MODE="$MODE"
if [[ "$MODE" == "full" ]]; then
  run_step "unittest" "" python3 -m unittest discover -s "$REPO_ROOT/scripts" -p "test_*.py" -v
  run_step "test-review" "" bash "$REPO_ROOT/scripts/test-review.sh"
  run_step "verify-hub" "hub" uv run --no-project --offline --with playwright==1.66.1 python "$REPO_ROOT/scripts/verify-hub.py"
  run_step "verify-ui" "ui" uv run --no-project --offline --with playwright==1.66.1 python "$REPO_ROOT/scripts/verify-ui.py"
  run_optional_pw_suite "verify-e2e" "e2e" "scripts/verify-e2e.py"
  run_optional_pw_suite "verify-perf" "perf" "scripts/verify-perf.py"
  if [[ $WITH_LIVE -eq 1 ]]; then
    SUMMARY_MODE="full+live"
    run_step "verify-live" "live" \
      uv run --no-project --offline --with playwright==1.66.1 \
      python "$REPO_ROOT/scripts/verify-live.py" --url "$LIVE_URL" --out "$OUT_DIR/evidence/live"
  fi
elif [[ "$MODE" == "live-only" ]]; then
  run_step "verify-live" "live" \
    uv run --no-project --offline --with playwright==1.66.1 \
    python "$REPO_ROOT/scripts/verify-live.py" --url "$LIVE_URL" --out "$OUT_DIR/evidence/live"
fi

AFTER_PIDS="$(snapshot_repo_pids)"
LEAKED_PIDS="$(python3 - "$BEFORE_PIDS" "$AFTER_PIDS" <<'PY'
import sys
before = set(sys.argv[1].split())
after = set(sys.argv[2].split())
leaked = sorted(after - before)
print(" ".join(leaked))
PY
)"
if [[ -n "$LEAKED_PIDS" ]]; then
  echo "[verify] FAIL: leaked repo processes detected: $LEAKED_PIDS" >&2
  OVERALL_RC=1
fi

LIVE_URL_OUT=""
if [[ $WITH_LIVE -eq 1 ]]; then
  LIVE_URL_OUT="$LIVE_URL"
fi

python3 - "$OUT_DIR" "$REPO_ROOT" "$SUMMARY_MODE" "$LIVE_URL_OUT" "$BRANCH" "$HEAD_SHA" "$DIRTY" "$STEPS_FILE" "$LEAKED_PIDS" "$OVERALL_RC" <<'PY'
import json, sys
from datetime import datetime, timezone
from pathlib import Path

out_dir = Path(sys.argv[1])
repo_root, mode, live_url, branch, head_sha, dirty_s, steps_file, leaked_s, overall_rc = sys.argv[2:]
suites = [json.loads(line) for line in Path(steps_file).read_text(encoding="utf-8").splitlines() if line.strip()]

evidence_root = out_dir / "evidence"
evidence_files = sorted(
    str(p.relative_to(out_dir))
    for p in evidence_root.rglob("*")
    if p.is_file()
)
screenshot_files = [f for f in evidence_files if f.lower().endswith(".png")]

def load_report(filename: str):
    candidates = sorted(evidence_root.rglob(filename))
    if not candidates:
        top = out_dir / filename
        if top.is_file():
            candidates = [top]
    if not candidates:
        return None
    try:
        return json.loads(candidates[0].read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"error": f"failed to parse {candidates[0].relative_to(out_dir)}"}

perf_report = load_report("perf-report.json")
e2e_report = load_report("e2e-report.json")
live_report = load_report("live-report.json")
leaked = leaked_s.split() if leaked_s.strip() else []

summary = {
    "timestamp_utc": datetime.now(timezone.utc).isoformat(),
    "mode": mode,
    "live_url": live_url or None,
    "repo_root": repo_root,
    "branch": branch,
    "head_sha": head_sha,
    "dirty_entries": int(dirty_s),
    "passed": int(overall_rc) == 0 and len(leaked) == 0,
    "suites": suites,
    "perf_metrics": perf_report,
    "e2e_report": e2e_report,
    "live_report": live_report,
    "leaked_pids": leaked,
    "screenshots": len(screenshot_files),
    "screenshot_files": screenshot_files,
    "evidence_files": evidence_files,
}
(out_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
print(f"[verify] summary: {out_dir / 'summary.json'}")
print(
    f"[verify] mode={mode} head_sha={head_sha} suites={len(suites)} "
    f"screenshots={len(screenshot_files)} leaked_pids={len(leaked)}"
)
PY
rm -f "$STEPS_FILE"

if [[ $OVERALL_RC -ne 0 ]]; then
  echo "[verify] FAILED (inspect logs in $OUT_DIR/logs)" >&2
  exit 1
fi
echo "[verify] ALL PASS -> $OUT_DIR"
