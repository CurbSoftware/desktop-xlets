#!/usr/bin/env bash
# Install the patched Cinnamon core in a test VM, run the live acceptance
# matrix, and optionally restore the stock packages.
#
# Run this inside a Linux Mint 22.3 VM, not on a development desktop.
#
# Usage:
#   ./vm-workspace-acceptance.sh /path/to/published/curbxlets-release/v2.0.0 --yes
#   ./vm-workspace-acceptance.sh /path/to/release --yes --restore
#
# The release directory must contain the two core DEBs. Without --yes the
# script prints the commands and changes nothing.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
export DBUS_SESSION_BUS_ADDRESS="${DBUS_SESSION_BUS_ADDRESS:-unix:path=/run/user/$(id -u)/bus}"
RELEASE=""
ASSUME_YES=false
RESTORE=false
ALLOW_BARE=false

for argument in "$@"; do
    case "$argument" in
        --yes|-y) ASSUME_YES=true ;;
        --restore) RESTORE=true ;;
        --allow-bare) ALLOW_BARE=true ;;
        --help|-h)
            sed -n '2,12p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
            exit 0
            ;;
        *)
            if [ -z "$RELEASE" ]; then
                RELEASE="$argument"
            else
                echo "unexpected argument: $argument" >&2
                exit 2
            fi
            ;;
    esac
done

if [ -z "$RELEASE" ]; then
    echo "usage: $0 <release-dir> [--yes] [--restore] [--allow-bare]" >&2
    exit 2
fi
RELEASE="$(cd "$RELEASE" && pwd)"

say() { printf '%s\n' "$*"; }
fail() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }

if [ "$ALLOW_BARE" = false ]; then
    virt="$(systemd-detect-virt 2>/dev/null || echo unknown)"
    if [ "$virt" = "none" ] || [ "$virt" = "unknown" ]; then
        fail "this script must run in a VM; pass --allow-bare only if you are certain"
    fi
    say "Virtualization: $virt"
fi

. /etc/os-release
if [ "${ID:-}" != "linuxmint" ] || [ "${VERSION_ID:-}" != "22.3" ]; then
    fail "expected Linux Mint 22.3, found ${PRETTY_NAME:-unknown}"
fi
cinnamon_version="$(cinnamon --version 2>/dev/null || true)"
case "$cinnamon_version" in
    *6.6.9*) ;;
    *) fail "expected Cinnamon 6.6.9, found '${cinnamon_version:-unknown}'" ;;
esac
say "System: $PRETTY_NAME"
say "Cinnamon: $cinnamon_version"

COMMON_DEB="$(find "$RELEASE" -maxdepth 1 -name 'cinnamon-common_*_all.deb' | head -1)"
CINNAMON_DEB="$(find "$RELEASE" -maxdepth 1 -name 'cinnamon_*_amd64.deb' | head -1)"
[ -n "$COMMON_DEB" ] || fail "missing cinnamon-common DEB in $RELEASE"
[ -n "$CINNAMON_DEB" ] || fail "missing cinnamon DEB in $RELEASE"
say "Core packages:"
say "  $(basename "$COMMON_DEB")"
say "  $(basename "$CINNAMON_DEB")"

STOCK_DIR="${STOCK_DIR:-$HOME/.cache/curbxlets/core/stock}"
mkdir -p "$STOCK_DIR"

install_core() {
    sudo apt-get install --allow-downgrades -y "$COMMON_DEB" "$CINNAMON_DEB"
}

restart_cinnamon() {
    if [ -z "${DISPLAY:-}" ]; then
        say "No DISPLAY; restart Cinnamon manually, then rerun the live test."
        return 1
    fi
    say "Restarting Cinnamon"
    nohup cinnamon --replace > /tmp/curb-cinnamon-acceptance.log 2>&1 &
    for _ in $(seq 1 30); do
        sleep 1
        if gdbus call --session --dest org.Cinnamon --object-path /org/Cinnamon \
            --method org.Cinnamon.Eval "1" >/dev/null 2>&1; then
            say "Cinnamon is up"
            return 0
        fi
    done
    say "Cinnamon did not answer on org.Cinnamon; see /tmp/curb-cinnamon-acceptance.log"
    return 1
}

restore_stock() {
    local stock_common stock_cinnamon
    stock_common="$(find "$STOCK_DIR" -maxdepth 1 -name 'cinnamon-common_*_all.deb' ! -name '*curb*' | head -1)"
    stock_cinnamon="$(find "$STOCK_DIR" -maxdepth 1 -name 'cinnamon_*_amd64.deb' ! -name '*curb*' | head -1)"
    if [ -n "$stock_common" ] && [ -n "$stock_cinnamon" ]; then
        say "Reinstalling cached stock packages"
        sudo apt-get install --allow-downgrades -y "$stock_common" "$stock_cinnamon"
        restart_cinnamon || true
    else
        say "No cached stock packages in $STOCK_DIR; restore the VM snapshot."
    fi
}

if [ "$ASSUME_YES" = false ]; then
    say ""
    say "Would run:"
    say "  (cd $STOCK_DIR && apt-get download cinnamon cinnamon-common)"
    say "  sudo apt-get install --allow-downgrades -y $(basename "$COMMON_DEB") $(basename "$CINNAMON_DEB")"
    say "  cinnamon --replace"
    say "  python3 $HERE/live-test-workspace-panels.py"
    [ "$RESTORE" = true ] && say "  restore cached stock packages"
    say ""
    say "Nothing changed. Pass --yes to continue."
    exit 0
fi

if [ -z "$(find "$STOCK_DIR" -maxdepth 1 -name 'cinnamon-common_*_all.deb' -print -quit)" ]; then
    say "Caching stock packages in $STOCK_DIR"
    (
        cd "$STOCK_DIR"
        apt-get download cinnamon cinnamon-common
    ) || fail "could not download stock packages"
fi

say "Installing the patched core"
install_core
marker="$(cat /usr/share/cinnamon/curb-workspace-panels/VERSION 2>/dev/null || true)"
[ "$marker" = "1.0.0" ] || fail "core marker is missing or wrong: '${marker:-none}'"
say "Core marker: $marker"

restart_cinnamon || fail "Cinnamon did not restart"
sleep 2

say "Running the live acceptance matrix"
if python3 "$HERE/live-test-workspace-panels.py"; then
    acceptance=0
else
    acceptance=$?
fi

if [ "$RESTORE" = true ]; then
    restore_stock
fi

if [ "$acceptance" -eq 0 ]; then
    say "ACCEPTANCE PASSED"
else
    say "ACCEPTANCE FAILED (exit $acceptance)"
fi
exit "$acceptance"
