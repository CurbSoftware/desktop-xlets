#!/bin/bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TARGET="${1:-}"
if [ -z "$TARGET" ]; then
    echo "usage: $0 /path/to/cinnamon-6.6.9" >&2
    exit 1
fi
if [ ! -d "$TARGET" ]; then
    echo "not a directory: $TARGET" >&2
    exit 1
fi

while IFS= read -r patch; do
    [ -z "$patch" ] && continue
    echo "== $patch"
    git -C "$TARGET" apply "$ROOT/patches/$patch"
done < "$ROOT/series"

echo "applied CurbSoftware workspace panels patch series"
