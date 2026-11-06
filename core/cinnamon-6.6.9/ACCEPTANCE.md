# Cinnamon 6.6.9 workspace core acceptance

Run this matrix only in a Linux Mint 22.3 VM. Do not install the core on a
development desktop. Take a VM snapshot before starting.

## Prerequisites

- Linux Mint 22.3, Cinnamon 6.6.9, X11 session.
- The release directory containing the AppImage, the two core DEBs, and
  `core-manifest.json`.
- The `apps/desktop-xlets` checkout for the test scripts.
- Network is not required when you install the DEBs directly.

## Install

From the release directory inside the VM:

```bash
sudo apt-get install --allow-downgrades -y \
    ./cinnamon-common_6.6.9+zena+curb1_all.deb \
    ./cinnamon_6.6.9+zena+curb1_amd64.deb
cat /usr/share/cinnamon/curb-workspace-panels/VERSION
cinnamon --version
```

The marker must print `1.0.0` and `cinnamon --version` must print `6.6.9`.

Restart the shell:

```bash
cinnamon --replace > /tmp/cinnamon-workspace-test.log 2>&1 &
sleep 8
```

The AppImage path is the same packages through the manager:

```bash
./CurbXlets-2.0.0-x86_64.AppImage core-status
./CurbXlets-2.0.0-x86_64.AppImage core-install --dry-run
./CurbXlets-2.0.0-x86_64.AppImage core-install
```

`core-install` uses the GitHub release assets by default. In an offline VM,
point it at the release directory instead. The manager verifies each hash
against `core-manifest.json`:

```bash
./CurbXlets-2.0.0-x86_64.AppImage core-install --core-dir .
```

The `apt-get install` form above remains the simplest path when you only
need the core.

## Automated live test

```bash
cd apps/desktop-xlets/cinnamon
python3 dev-tools/live-test-workspace-panels.py
```

The VM helper installs the core, caches the stock packages, restarts
Cinnamon, and runs the same test. Pass `--restore` to reinstall the cached
stock packages when it finishes:

```bash
./dev-tools/vm-workspace-acceptance.sh /path/to/release --yes --restore
```

It refuses to run unless it detects a VM. Use `--allow-bare` only on a
throwaway machine.

Expected: `All 26 assertions passed (0 blocked)`.

The script appends and removes its own workspaces by stable ID, restores
the settings it touches, and does not remove or reorder a pre-existing
workspace.

## Manual matrix

| Check | Steps | Expected |
| --- | --- | --- |
| First workspace keeps the old layout | Log in and go to workspace 1 | Existing applets and desklets are present |
| New workspace starts empty | Add a workspace, switch to it | No applets or desklets from workspace 1 appear |
| Per-workspace applet | Settings > Applets, choose workspace 2, add Calendar | Calendar appears on workspace 2 only; switching back hides it instantly |
| Per-workspace desklet | AppImage or Settings > Desklets, choose workspace 2, add Workspace Grid | Desklet appears on workspace 2 only; workspace 1 keeps its own set |
| Panel geometry stays global | Change panel height, autohide, and zone size | Every workspace uses the same geometry; only contents differ |
| Global tray | Switch workspaces | `systray@cinnamon.org` stays visible |
| Global tray hide override | Right-click the tray, open "Workspace visibility", switch off one workspace, switch away and back | Tray hides only on that workspace; the same submenu restores it |
| Global tray override key | Add `<workspaceId>:systray@cinnamon.org:<instanceId>:hidden` to `org.cinnamon workspace-global-visibility` | Equivalent to the menu switch; useful for scripted checks |
| Last visible tray is protected | Try to hide the tray on every workspace | The last visible workspace refuses to hide, so the tray stays reachable |
| Workspace reorder | Workspace Grid context menu > Move left/right, or long-press drag | Names and stable IDs move with the workspace; applet and desklet sets follow |
| Workspace removal | Remove an empty test workspace | Remaining workspace IDs stay unchanged |
| Restart persistence | `cinnamon --replace`, wait, inspect | Workspace IDs, applet sets, and desklet sets survive |
| Panel Profiles capture | Panel Profiles > Configure > Workspace profiles, capture applets on workspace 1 | Profile lists the captured applet count |
| Panel Profiles apply | Apply that profile to workspace 2 | Workspace 2 receives the entries; other workspaces are unchanged |
| Panel Profiles clear | Clear workspace 2 | Workspace 2 becomes empty; other workspaces are unchanged |
| Workspace Grid drag handle | Press and hold a tile for 350 ms | Drag handle and ghost appear |
| Workspace Grid immediate drag | Press and drag immediately | The desklet moves; no reorder starts |
| Cinnamon Settings workspace selector | Open Applets and Desklets pages | A workspace selector lists the live workspace names |
| AppImage core tab | Open the AppImage on Cinnamon | Cinnamon Core tab shows version, state, package versions, and actions |
| AppImage workspace add | `add-instance --workspace <id>` with a desklet | Entry lands in `workspace-desklets`, not `enabled-desklets` |
| AppImage rollback | `core-rollback --dry-run` | Uses `pkexec apt install -y --allow-downgrades` with the cached stock packages |

## Inspect state

```bash
gsettings get org.cinnamon workspace-ids
gsettings get org.cinnamon workspace-applets
gsettings get org.cinnamon workspace-desklets
gsettings get org.cinnamon active-workspace-id
gsettings get org.cinnamon enabled-applets
gsettings get org.cinnamon enabled-desklets
```

First workspace entries stay in `enabled-applets` and `enabled-desklets`.
Other workspaces use the `workspace-*` keys. `workspace-applets` and
`workspace-desklets` should not contain first-workspace entries.

## Restore stock Cinnamon

Use the VM snapshot, or reinstall the stock packages cached before the
first core install:

```bash
sudo apt-get install --allow-downgrades -y \
    ./cinnamon-common_6.6.9+zena_all.deb \
    ./cinnamon_6.6.9+zena_amd64.deb
cinnamon --replace > /tmp/cinnamon-stock.log 2>&1 &
```

The marker file and `/usr/share/cinnamon/js/ui/workspaceState.js` must be
gone. `core-status` must report `not installed`.
