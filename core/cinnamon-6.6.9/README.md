# CurbSoftware Cinnamon 6.6.9 workspace panels core

This tree is a patch series against the Linux Mint Cinnamon 6.6.9 tag.
It adds stable workspace IDs, workspace-scoped applets and desklets, and the
Cinnamon Settings hooks needed to place them on the shared panel geometry.

The first workspace keeps its current applets and desklets. New workspaces
start empty. Panel geometry stays global.

## Apply

```bash
./apply.sh /path/to/cinnamon-6.6.9
```

The target must be a clean checkout of tag `6.6.9`. The script applies every
patch in `series` in order.

## Build Debian packages

```bash
./build-deb.sh
```

The script clones tag `6.6.9` into `build/`, applies the series, adds a
`+curbN` package revision above the installed Linux Mint package version,
adds the version marker, then runs `dpkg-buildpackage`. On Linux Mint 22.3
the stock `6.6.9+zena` version becomes `6.6.9+zena+curb1`. Appending to the
stock version keeps Debian ordering correct; `6.6.9-curb1` sorts below
`6.6.9+zena` and would be treated as a downgrade.

Packages land in `published/curbxlets-core/6.6.9/`. It also writes
`cinnamon/core-manifest.json` with the package hashes and GitHub release
asset URLs.

The asset URLs default to the release tag `v` plus the AppImage version in
`cinnamon/dev-tools/appimage/VERSION`. Override them for a different tag:

```bash
RELEASE_TAG=v2.0.0 ./build-deb.sh
RELEASE_BASE_URL=https://example.invalid/releases/download/test ./build-deb.sh
```

Build dependencies are the normal Cinnamon build dependencies on Linux Mint
22.3. This script does not install them for you.

## What the patches change

- `js/ui/workspaceState.js`: pure parsing, ID, and name-order helpers.
- `js/ui/main.js`: workspace IDs, active workspace ID, reorder helper.
- `js/ui/appletManager.js`: workspace applet definitions, visibility, roles.
- `js/ui/deskletManager.js`: workspace desklet definitions and visibility.
- `js/ui/extension.js`: workspace-scoped applet roles.
- `js/ui/panel.js`: applet DND only considers the active workspace.
- `data/org.cinnamon.gschema.xml`: workspace keys and version marker.
- Cinnamon Settings applet and desklet pages: workspace selector and writes
  to the correct workspace list.

## Tests

```bash
gjs tests/unit/workspace-state.js
```

The test file is in the patched source tree after the series is applied.

Live acceptance needs the patched packages installed and a running
Cinnamon session. Run it only in a Linux Mint 22.3 VM:

```bash
python3 cinnamon/dev-tools/live-test-workspace-panels.py
```

Do not install the core on the development desktop. The full VM matrix is
in `ACCEPTANCE.md`. The live test appends its own workspaces and restores
the settings it touches. It checks stable IDs, applet and desklet
isolation, the global tray override, workspace reorder, and persistence
across a restart.
