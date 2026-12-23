#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
REPORT_DIR="${A11Y_REPORT_DIR:-$ROOT_DIR/a11y-report}"
PORT="${A11Y_PORT:-8787}"
BASE_URL="http://127.0.0.1:$PORT"
WRANGLER="${WRANGLER_VERSION:-4.40.0}"
SERVER_PID=""

mkdir -p "$REPORT_DIR"
REPORT_DIR="$(cd "$REPORT_DIR" && mktemp -d "$PWD/run.XXXXXX")"
SERVER_LOG="$REPORT_DIR/wrangler.log"
cd "$ROOT_DIR"

cleanup() {
  if [ -n "$SERVER_PID" ] && kill -0 "$SERVER_PID" 2>/dev/null; then
    kill "$SERVER_PID" 2>/dev/null || true
    wait "$SERVER_PID" 2>/dev/null || true
  fi
}
trap cleanup EXIT INT TERM

echo "Applying learn/schema.sql to the local D1 database..."
npx --yes "wrangler@$WRANGLER" d1 execute education_db --local --file=schema.sql

echo "Starting Wrangler locally..."
SKIP_D1_MIGRATIONS=1 npx --yes "wrangler@$WRANGLER" dev --local --port "$PORT" --ip 127.0.0.1 >"$SERVER_LOG" 2>&1 &
SERVER_PID=$!

ready=false
for _ in {1..60}; do
  if ! kill -0 "$SERVER_PID" 2>/dev/null; then
    echo "Wrangler exited before the local site became ready."
    cat "$SERVER_LOG"
    exit 1
  fi
  if grep -Fq "Ready on http://127.0.0.1:$PORT" "$SERVER_LOG" &&
    curl --fail --silent --show-error "$BASE_URL/status" >/dev/null 2>&1; then
    ready=true
    break
  fi
  sleep 1
done

if [ "$ready" != true ]; then
  echo "Timed out waiting for Wrangler at $BASE_URL."
  cat "$SERVER_LOG"
  exit 1
fi

paths=("/" "/about" "/activity" "/login" "/teach" "/gsoc" "/status" "/privacy" "/terms" "/404")
scan_results=()

for path in "${paths[@]}"; do
  slug="${path#/}"
  [ -n "$slug" ] || slug="home"
  report="$REPORT_DIR/$slug.json"
  rm -f "$report"
  echo "Scanning $path..."
  if npx --yes @axe-core/cli "$BASE_URL$path" \
    --tags wcag2a,wcag2aa,wcag21a,wcag21aa,wcag22aa \
    --chrome-options="--headless --disable-dev-shm-usage" \
    --dir "$REPORT_DIR" --save "$slug.json" && [ -s "$report" ]; then
    scan_results+=("$slug" "ok")
  else
    echo "Axe scan failed for $path; continuing report-only."
    scan_results+=("$slug" "scan_error")
  fi
done

python3 - "$REPORT_DIR" "${scan_results[@]}" <<'PY'
import json
import sys
from pathlib import Path

report_dir = Path(sys.argv[1])
pages = []

for slug, status in zip(sys.argv[2::2], sys.argv[3::2]):
    route = "/" if slug == "home" else f"/{slug}"
    if status == "scan_error":
        pages.append({"page": route, "status": status})
        continue
    path = report_dir / f"{slug}.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        entries = [data] if isinstance(data, dict) else data
        if not isinstance(entries, list) or not entries or any(
            not isinstance(entry, dict) or not isinstance(entry.get("violations"), list)
            for entry in entries
        ):
            raise ValueError("unexpected axe results format")
    except (OSError, ValueError) as exc:
        print(f"{path.stem}: report could not be parsed ({exc})")
        pages.append({"page": route, "status": "parse_error"})
        continue

    violations = sum(len(entry["violations"]) for entry in entries)
    pages.append({"page": route, "status": status, "violations": violations})

summary_lines = ["Accessibility report summary (WCAG 2.2 AA tags; report-only):"]
for page in pages:
    if page["status"] == "ok":
        summary_lines.append(f"{page['page']}: {page['violations']} violation(s)")
    else:
        summary_lines.append(f"{page['page']}: {page['status'].replace('_', ' ')}")

summary_lines.append("")
# TODO(#1131): Make the accessibility audit blocking after the baseline violations are fixed.
summary_lines.append("TODO(#1131): Make this check blocking after the baseline is clean.")

summary = "\n".join(summary_lines) + "\n"
(report_dir / "summary.txt").write_text(summary, encoding="utf-8")
(report_dir / "combined.json").write_text(json.dumps({"pages": pages}, indent=2) + "\n", encoding="utf-8")
print(summary, end="")
PY

echo "Accessibility report written to $REPORT_DIR"
