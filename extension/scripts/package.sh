#!/usr/bin/env bash
# Build the Chrome Web Store upload zip. Never uploads anything.
#   scripts/package.sh [--list] [--no-lint] [--out DIR]
# Runs the manifest lint first, then zips the extension without tests, store
# docs, scripts, dev files, dotfiles or node_modules. Output: dist/nimbus-hands-<version>.zip
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
EXT="$(cd "$HERE/.." && pwd)"
OUT="$EXT/../dist"
LIST=0; LINT=1
while [ $# -gt 0 ]; do
  case "$1" in
    --list) LIST=1 ;;
    --no-lint) LINT=0 ;;
    --out) OUT="$2"; shift ;;
    *) echo "unknown option: $1" >&2; exit 2 ;;
  esac
  shift
done

command -v node >/dev/null || { echo "node is required" >&2; exit 1; }
[ -f "$EXT/manifest.json" ] || { echo "no manifest.json in $EXT" >&2; exit 1; }

if [ "$LINT" = 1 ]; then
  node "$HERE/lint-manifest.mjs" "$EXT" >&2 || { echo "lint failed, not packaging" >&2; exit 1; }
fi

VERSION="$(node -e 'console.log(JSON.parse(require("fs").readFileSync(process.argv[1],"utf8")).version)' "$EXT/manifest.json")"
mkdir -p "$OUT"
OUT="$(cd "$OUT" && pwd)"
ZIP="$OUT/nimbus-hands-$VERSION.zip"
rm -f "$ZIP"

python3 -I - "$EXT" "$ZIP" "$LIST" <<'PY'
import os, sys, zipfile, re
ext, zip_path, list_only = sys.argv[1], sys.argv[2], sys.argv[3] == "1"
SKIP_DIRS = {"test", "tests", "store", "scripts", "node_modules", "dist", "__pycache__"}
SKIP_FILES = {"package.json", "package-lock.json", "README.md", "CHANGELOG.md"}
SKIP_RE = re.compile(r"(\.map|\.md|\.log|\.zip|\.py|\.sh|\.test\.m?js|\.swp|~)$")
files = []
for root, dirs, names in os.walk(ext):
    dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and not d.startswith("."))
    for n in sorted(names):
        if n.startswith(".") or n in SKIP_FILES or SKIP_RE.search(n):
            continue
        full = os.path.join(root, n)
        files.append((os.path.relpath(full, ext).replace(os.sep, "/"), full))
assert any(r == "manifest.json" for r, _ in files), "manifest.json would not be at zip root"
if list_only:
    for r, _ in files: print(r)
    sys.exit(0)
with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as z:
    for rel, full in files:
        zi = zipfile.ZipInfo(rel, date_time=(2026, 1, 1, 0, 0, 0))  # reproducible
        zi.compress_type = zipfile.ZIP_DEFLATED
        zi.external_attr = 0o644 << 16
        with open(full, "rb") as fh: data = fh.read()
        if rel == "manifest.json":  # the store assigns its own key; the dev key must not ship
            import json
            mj = json.loads(data); mj.pop("key", None)
            data = (json.dumps(mj, indent=2) + "\n").encode()
        z.writestr(zi, data)
print(f"{len(files)} files")
PY

if [ "$LIST" = 0 ]; then
  echo "wrote $ZIP ($(wc -c < "$ZIP") bytes)"
  echo "Upload manually at the Chrome Web Store developer dashboard. Nothing was submitted."
fi
