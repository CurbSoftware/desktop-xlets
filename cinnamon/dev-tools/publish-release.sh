#!/usr/bin/env bash
# Attach a staged CurbXlets release to one GitHub Release.
#
# Usage:
#   ./publish-release.sh /path/to/published/curbxlets-release/v2.0.0 --dry-run
#   ./publish-release.sh /path/to/published/curbxlets-release/v2.0.0 --yes
#
# The release directory must come from dev-tools/release-assets.py. The
# script verifies SHA256SUMS and the expected asset categories before it
# calls gh. The default is a dry run; --yes is required to publish.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
GH_REPO="${GH_REPO:-CurbSoftware/desktop-xlets}"
RELEASE=""
TAG=""
PUBLISH=false

while [ "$#" -gt 0 ]; do
    case "$1" in
        --dry-run) PUBLISH=false; shift ;;
        --yes|-y) PUBLISH=true; shift ;;
        --tag)
            [ "$#" -ge 2 ] || { echo "--tag needs a value" >&2; exit 2; }
            TAG="$2"; shift 2 ;;
        --tag=*) TAG="${1#--tag=}"; shift ;;
        --help|-h)
            sed -n '2,10p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
            exit 0 ;;
        -*)
            echo "unknown option: $1" >&2
            exit 2 ;;
        *)
            if [ -z "$RELEASE" ]; then
                RELEASE="$1"
            else
                echo "unexpected argument: $1" >&2
                exit 2
            fi
            shift ;;
    esac
done

if [ -z "$RELEASE" ]; then
    echo "usage: $0 <release-dir> [--dry-run|--yes] [--tag <tag>]" >&2
    exit 2
fi
RELEASE="$(cd "$RELEASE" && pwd)"
[ -f "$RELEASE/SHA256SUMS" ] || {
    echo "missing SHA256SUMS in $RELEASE" >&2
    exit 1
}
[ -f "$RELEASE/release-manifest.json" ] || {
    echo "missing release-manifest.json in $RELEASE" >&2
    exit 1
}

if [ -z "$TAG" ]; then
    version="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["version"])' \
        "$RELEASE/release-manifest.json")"
    TAG="v${version}"
fi

say() { printf '%s\n' "$*"; }
fail() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }

say "Verifying checksums"
(
    cd "$RELEASE"
    sha256sum -c SHA256SUMS >/dev/null
) || fail "checksum verification failed"

mapfile -t assets < <(find "$RELEASE" -maxdepth 1 -type f \
    ! -name 'SHA256SUMS' ! -name 'release-manifest.json' | sort)
[ "${#assets[@]}" -gt 0 ] || fail "release directory has no assets"

required=(
    "core-manifest.json"
    "bundle-manifest.json"
    "CurbXlets-"
)
for pattern in "${required[@]}"; do
    found=false
    for asset in "${assets[@]}"; do
        case "$(basename "$asset")" in
            *"$pattern"*) found=true; break ;;
        esac
    done
    [ "$found" = true ] || fail "missing release asset matching $pattern"
done

appimages=0
core_debs=0
cinnamon_zips=0
gnome_zips=0
kde_archives=0
for asset in "${assets[@]}"; do
    name="$(basename "$asset")"
    case "$name" in
        CurbXlets-*.AppImage) appimages=$((appimages + 1)) ;;
        cinnamon-common_*_all.deb|cinnamon_*_amd64.deb) core_debs=$((core_debs + 1)) ;;
        cinnamon-*.zip) cinnamon_zips=$((cinnamon_zips + 1)) ;;
        gnome-*.zip) gnome_zips=$((gnome_zips + 1)) ;;
        com.curbsoftware.*.tar.gz) kde_archives=$((kde_archives + 1)) ;;
    esac
done
[ "$appimages" -eq 1 ] || fail "expected one AppImage, found $appimages"
[ "$core_debs" -eq 2 ] || fail "expected two core DEBs, found $core_debs"
[ "$cinnamon_zips" -eq 6 ] || fail "expected six Cinnamon ZIPs, found $cinnamon_zips"
[ "$gnome_zips" -eq 6 ] || fail "expected six GNOME ZIPs, found $gnome_zips"
[ "$kde_archives" -eq 6 ] || fail "expected six KDE archives, found $kde_archives"
say "Assets: AppImage 1, core DEBs 2, Cinnamon 6, GNOME 6, KDE 6"

notes="$(mktemp)"
trap 'rm -f "$notes"' EXIT
version="${TAG#v}"
cat >"$notes" <<EOF
CurbXlets ${version}

This release contains the CurbXlets manager AppImage, the Cinnamon
6.6.9 workspace core packages, one installable archive per xlet, the
bundle and core manifests, and SHA256SUMS.

The AppImage is an on-demand manager, not a background service. Each
xlet archive also installs independently. The core packages install
with apt and can be rolled back.

Verify downloads with:

    sha256sum -c SHA256SUMS
EOF

mapfile -t ordered < <(
    printf '%s\n' "$RELEASE/SHA256SUMS" "$RELEASE/release-manifest.json"
    printf '%s\n' "${assets[@]}"
)

if [ "$PUBLISH" = false ]; then
    if gh release view "$TAG" --repo "$GH_REPO" >/dev/null 2>&1; then
        say "Release $TAG exists; missing assets would be uploaded with:"
        for asset in "${ordered[@]}"; do
            say "  gh release upload $TAG $(basename "$asset") --repo $GH_REPO"
        done
    else
        say "Would create release $TAG with:"
        printf '  %s\n' "${ordered[@]}"
        say "  gh release create $TAG --repo $GH_REPO --title \"$TAG\" --notes-file <notes>"
    fi
    say ""
    say "Dry run. Pass --yes to publish."
    exit 0
fi

if gh release view "$TAG" --repo "$GH_REPO" >/dev/null 2>&1; then
    mapfile -t existing < <(gh release view "$TAG" --repo "$GH_REPO" \
        --json assets --jq '.assets[].name')
    for asset in "${ordered[@]}"; do
        name="$(basename "$asset")"
        have=false
        for present in "${existing[@]+"${existing[@]}"}"; do
            if [ "$present" = "$name" ]; then
                have=true
                break
            fi
        done
        if [ "$have" = false ]; then
            gh release upload "$TAG" "$asset" --repo "$GH_REPO"
        else
            say "release $TAG already has $name"
        fi
    done
else
    gh release create "$TAG" "${ordered[@]}" \
        --repo "$GH_REPO" \
        --target main \
        --title "$TAG" \
        --notes-file "$notes"
fi
say "Published $TAG"
