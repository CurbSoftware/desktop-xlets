# CurbSoftware Desktop Widgets

One AppImage that installs CurbSoftware widgets for the desktop you
are running: Cinnamon desklets, applets, and extensions, GNOME Shell
extensions, and KDE Plasma plasmoids.

Open it to manage them. The window detects your OS and desktop, lists
only the matching variants, and can install or remove files, add or
drop instances on the panel or the desktop, and update itself from
GitHub Releases.

Each installed xlet also has Enable and Disable actions. For Cinnamon
applets and desklets, Enable adds an instance and Disable removes all
instances. For Cinnamon and GNOME extensions, the actions edit the
desktop's enabled-extensions list. KDE widgets keep their add and
remove instance actions.

On Cinnamon, a second tab manages the patched Cinnamon core that backs
the workspace-aware panel and desklet layout. It shows the installed
Cinnamon version, the core state, the installed package versions, and
the core marker. The actions are Install, Update, Repair, Rollback,
Hold, and Unhold. Rollback restores the stock packages cached before
the first core install. Package changes run through pkexec and are
never applied without the polkit prompt.

The core manifest lives at `payload/core-manifest.json` and uses schema
version 1. Without that file the core tab reports that the bundle has
no core manifest and the rest of the manager keeps working.

Command line use:

```bash
./CurbXlets-2.0.0-x86_64.AppImage status --desktop cinnamon
./CurbXlets-2.0.0-x86_64.AppImage core-status
./CurbXlets-2.0.0-x86_64.AppImage core-install --dry-run
./CurbXlets-2.0.0-x86_64.AppImage core-install
./CurbXlets-2.0.0-x86_64.AppImage core-install --core-dir /path/to/core/debs
./CurbXlets-2.0.0-x86_64.AppImage core-rollback --dry-run
./CurbXlets-2.0.0-x86_64.AppImage core-hold
./CurbXlets-2.0.0-x86_64.AppImage core-unhold
```

Every core action accepts `--dry-run` and prints the exact commands it
would run. The test suite never downloads packages and never asks for
root. `--core-dir` installs from local DEBs and verifies each hash
against the core manifest, which is useful in an offline VM before the
GitHub release is published.

The core packages install standard Debian packages and are also
published beside the AppImage. Install them directly when you do not
want the manager:

```bash
sudo apt install ./cinnamon-common_6.6.9+zena+curb1_all.deb ./cinnamon_6.6.9+zena+curb1_amd64.deb
```

Download the latest AppImage from this repository's Releases page. The
same release carries the AppImage, the two Cinnamon core packages, one
installable archive per xlet, the bundle and core manifests, and a
SHA256SUMS file.

If you only want one widget, use the per-desktop repos instead
(`gnome-world-clock`, `kde-world-clock`, and the rest), or install its
archive from the release:

- Cinnamon applet or desklet ZIP: System Settings > Applets or Desklets
  > Add from file
- GNOME Shell ZIP: `gnome-extensions install <uuid>.zip`
- KDE Plasma tarball: `kpackagetool6 -t <type> -i <package>.tar.gz`

The AppImage is the all-in-one path. It is an on-demand manager, not a
background service.

This tree is generated from
[CurbSoftware/cinnamon-monorepo](https://github.com/CurbSoftware/cinnamon-monorepo).
Do not edit it by hand.
