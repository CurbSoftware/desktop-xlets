# CurbSoftware Cinnamon core

This directory carries the patched Cinnamon core that backs
workspace-scoped panels, applets, and desklets.

## Supported versions

| Cinnamon | Linux Mint | Status | Core package version |
| --- | --- | --- | --- |
| 6.6.9 | 22.3 Zena | Supported | `6.6.9+zena+curb1` |
| other 6.6.x | 22.x | Not built | none |
| 6.4.x and older | 22.2 and older | Unsupported | none |
| 6.8.x and newer | later releases | Unsupported | none |

The matrix is deliberately small for v1. Each supported Cinnamon version
gets its own `core/cinnamon-<version>/` patch series, Debian packages, and
`core-manifest.json` entry. Do not install a core package built for a
different Cinnamon version.

The package version appends `+curbN` to the installed stock version. On
Linux Mint 22.3 that is `6.6.9+zena+curb1`. This keeps Debian version
ordering above `6.6.9+zena`; `6.6.9-curb1` sorts lower and apt treats it as
a downgrade.

## Components

- `cinnamon-common_<version>_all.deb` carries the Cinnamon JS, settings
  schema, and Cinnamon Settings modules.
- `cinnamon_<version>_amd64.deb` carries the binary package that depends on
  the matching common package.
- `cinnamon/core-manifest.json` records the release asset names, hashes,
  minimum AppImage version, and download URLs.
- Xlet archives install without the core and without the AppImage.

## Testing

Do not install the core on a development desktop. Use a virtual machine:

1. Create a Linux Mint 22.3 VM and take a snapshot.
2. Copy the release assets into the VM.
3. Follow `cinnamon-6.6.9/ACCEPTANCE.md`.
4. Restore the snapshot or the cached stock packages when finished.

Headless checks run anywhere:

```bash
bash -n core/cinnamon-6.6.9/build-deb.sh
bash -n core/cinnamon-6.6.9/apply.sh
cd apps/desktop-xlets  # repository root
gjs cinnamon/dev-tools/test-workspace-actions.js
gjs cinnamon/dev-tools/test-pp-workspace-profiles.js
python3 cinnamon/dev-tools/test-curbxlets.py
python3 cinnamon/dev-tools/test-bundle-installer.py
```

GNOME and KDE workspace parity is out of scope for this core. Those
desktops keep their native xlet types in the AppImage.
