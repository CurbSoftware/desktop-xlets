#!/bin/bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
WORKSPACE="$(cd "$ROOT/../../../.." && pwd)"
CINNAMON_VERSION="${CINNAMON_VERSION:-6.6.9}"
CURB_REVISION="${CURB_REVISION:-1}"
MARKER_VERSION="${MARKER_VERSION:-1.0.0}"
BUILD_DIR="${BUILD_DIR:-/tmp/opencode/curb-core-build}"
SOURCE_DIR="$BUILD_DIR/cinnamon-$CINNAMON_VERSION"
OUTPUT_DIR="${OUTPUT_DIR:-$WORKSPACE/published/curbxlets-core/$CINNAMON_VERSION}"
CORE_MANIFEST="${CORE_MANIFEST:-$WORKSPACE/apps/desktop-xlets/cinnamon/core-manifest.json}"
APPIMAGE_VERSION_FILE="$WORKSPACE/apps/desktop-xlets/cinnamon/dev-tools/appimage/VERSION"
APPIMAGE_VERSION="${APPIMAGE_VERSION:-$(cat "$APPIMAGE_VERSION_FILE" 2>/dev/null || echo 0.0.0)}"
RELEASE_TAG="${RELEASE_TAG:-v$APPIMAGE_VERSION}"
RELEASE_BASE_URL="${RELEASE_BASE_URL:-https://github.com/CurbSoftware/desktop-xlets/releases/download/$RELEASE_TAG}"

# Debian version order, not marketing order. Linux Mint ships
# 6.6.9+zena, so 6.6.9-curb1 would be a downgrade and apt would refuse it.
# Append the Curb revision to the installed stock version instead. The
# result stays above stock and preserves the Cinnamon version for
# detection. Override PACKAGE_VERSION for a different base.
if [ -n "${PACKAGE_VERSION:-}" ]; then
    VERSION="$PACKAGE_VERSION"
else
    STOCK_VERSION="$(dpkg-query -W -f='${Version}' cinnamon 2>/dev/null || true)"
    STOCK_VERSION="${STOCK_VERSION%%+curb*}"
    if [ -n "$STOCK_VERSION" ]; then
        VERSION="${STOCK_VERSION}+curb${CURB_REVISION}"
    else
        VERSION="${CINNAMON_VERSION}+curb${CURB_REVISION}"
    fi
fi

mkdir -p "$BUILD_DIR" "$OUTPUT_DIR"

if [ ! -d "$SOURCE_DIR/.git" ]; then
    git clone --depth 1 --branch "$CINNAMON_VERSION" \
        https://github.com/linuxmint/cinnamon.git "$SOURCE_DIR"
else
    git -C "$SOURCE_DIR" fetch --depth 1 origin "refs/tags/$CINNAMON_VERSION:refs/tags/$CINNAMON_VERSION" || true
    git -C "$SOURCE_DIR" reset --hard "$CINNAMON_VERSION"
    git -C "$SOURCE_DIR" clean -fdx
fi

"$ROOT/apply.sh" "$SOURCE_DIR"

MARKER_DIR="$SOURCE_DIR/files/usr/share/cinnamon/curb-workspace-panels"
mkdir -p "$MARKER_DIR"
printf '%s\n' "$MARKER_VERSION" > "$MARKER_DIR/VERSION"

python3 - "$SOURCE_DIR/debian/changelog" "$VERSION" <<'PY'
import sys
from datetime import datetime

path, version = sys.argv[1], sys.argv[2]
entry = """cinnamon ({version}) unstable; urgency=medium

  * CurbSoftware workspace-scoped panels, applets, and desklets.

 -- CurbSoftware <curbsoftware@gmail.com>  {date}

""".format(version=version, date=datetime.now().astimezone().strftime("%a, %d %b %Y %H:%M:%S %z"))
with open(path, "r", encoding="utf-8") as handle:
    old = handle.read()
with open(path, "w", encoding="utf-8") as handle:
    handle.write(entry + old)
PY

(
    cd "$SOURCE_DIR"
    dpkg-buildpackage -b -uc -us
)

shopt -s nullglob
PACKAGES=(
    "$BUILD_DIR/cinnamon_${VERSION}_"*.deb
    "$BUILD_DIR/cinnamon-common_${VERSION}_"*.deb
)
if [ ${#PACKAGES[@]} -lt 2 ]; then
    echo "expected cinnamon and cinnamon-common packages for $VERSION" >&2
    exit 1
fi

rm -f "$OUTPUT_DIR"/*.deb
for package in "${PACKAGES[@]}"; do
    cp "$package" "$OUTPUT_DIR/"
done

python3 - "$OUTPUT_DIR" "$CORE_MANIFEST" "$VERSION" "$MARKER_VERSION" \
    "$CINNAMON_VERSION" "$RELEASE_BASE_URL" "$APPIMAGE_VERSION" <<'PY'
import hashlib
import json
import sys
from pathlib import Path

output = Path(sys.argv[1])
manifest_path = Path(sys.argv[2])
version = sys.argv[3]
marker = sys.argv[4]
cinnamon_version = sys.argv[5]
release_base_url = sys.argv[6].rstrip("/")
min_appimage = sys.argv[7]

packages = []
for path in sorted(output.glob("*.deb")):
    name = path.name.split("_", 1)[0]
    packages.append({
        "name": name,
        "file": path.name,
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "url": release_base_url + "/" + path.name,
    })

payload = {
    "schemaVersion": 1,
    "cinnamon": {
        cinnamon_version: {
            "version": version,
            "marker": marker,
            "minAppImage": min_appimage,
            "releaseBaseUrl": release_base_url,
            "packages": packages,
        }
    },
}
manifest_path.parent.mkdir(parents=True, exist_ok=True)
manifest_path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n",
                         encoding="utf-8")
print("wrote " + str(manifest_path))
PY

echo "packages in $OUTPUT_DIR"
ls -lh "$OUTPUT_DIR"
