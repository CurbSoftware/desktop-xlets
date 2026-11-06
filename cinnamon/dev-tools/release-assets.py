#!/usr/bin/env python3
"""Stage every artifact for one CurbXlets GitHub Release.

The release contains the CurbXlets AppImage, the patched Cinnamon core
Debian packages, one installable archive per xlet, the bundle manifest,
the core manifest, and a SHA256SUMS file. Every xlet archive is also
installable on its own, without the AppImage:

    Cinnamon applet/desklet ZIPs: System Settings > Applets/Desklets >
        Add from file
    GNOME Shell ZIPs: gnome-extensions install <uuid>.zip
    KDE Plasma tarballs: kpackagetool6 -t <type> -i <package>.tar.gz

The script does not publish anything. It builds or collects the artifacts
into a release directory so a human can attach them to one GitHub Release.

Usage:
    ./dev-tools/release-assets.py
    ./dev-tools/release-assets.py --appimage dist/ports/CurbXlets-2.0.0-x86_64.AppImage
    ./dev-tools/release-assets.py --output-dir /tmp/opencode/release-v2.0.0
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parent.parent
WORKSPACE = ROOT.parent.parent.parent
APPIMAGE_VERSION = ROOT / "dev-tools" / "appimage" / "VERSION"
CORE_MANIFEST = ROOT / "core-manifest.json"
CORE_PACKAGE_DIR = WORKSPACE / "published" / "curbxlets-core" / "6.6.9"
PORTS_OUTPUT = ROOT / "dist" / "ports"
CORE_VERSION = "6.6.9"


def _load_spices_release():
    path = Path(__file__).resolve().parent / "spices-release.py"
    spec = importlib.util.spec_from_file_location("spices_release", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


SR = _load_spices_release()


def say(message: str = "") -> None:
    print(message, flush=True)


def display(path: Path) -> str:
    try:
        return str(path.relative_to(WORKSPACE))
    except ValueError:
        return str(path)


def bundle_version() -> str:
    return APPIMAGE_VERSION.read_text(encoding="utf-8").strip()


def run(command: list[str]) -> None:
    say("  RUN " + " ".join(command))
    result = subprocess.run(command, cwd=ROOT)
    if result.returncode != 0:
        raise SystemExit("command failed: " + " ".join(command))


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def copy(source: Path, destination: Path) -> Path:
    if not source.is_file():
        raise SystemExit("missing release artifact: " + str(source))
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, destination)
    say("  ADD  " + destination.name)
    return destination


def read_core_manifest() -> dict:
    if not CORE_MANIFEST.is_file():
        raise SystemExit(
            "missing cinnamon/core-manifest.json; build the core packages first "
            "with core/cinnamon-6.6.9/build-deb.sh")
    payload = json.loads(CORE_MANIFEST.read_text(encoding="utf-8"))
    releases = payload.get("cinnamon")
    if not isinstance(releases, dict) or CORE_VERSION not in releases:
        raise SystemExit("core manifest has no Cinnamon " + CORE_VERSION + " release")
    return payload


def verify_core_packages(payload: dict) -> list[Path]:
    release = payload["cinnamon"][CORE_VERSION]
    found: list[Path] = []
    for package in release.get("packages", []):
        name = str(package.get("file") or "")
        expected = str(package.get("sha256") or "")
        if not name or not expected:
            raise SystemExit("core manifest package is missing file or sha256")
        path = CORE_PACKAGE_DIR / name
        if not path.is_file():
            raise SystemExit("missing core package: " + str(path))
        actual = sha256(path)
        if actual.lower() != expected.lower():
            raise SystemExit(
                "core package checksum mismatch for %s: manifest %s, file %s"
                % (name, expected, actual))
        found.append(path)
    if not found:
        raise SystemExit("core manifest lists no packages")
    return found


def bundle_manifest_path(appimage: Path) -> Path | None:
    candidate = PORTS_OUTPUT / "curb-desktop-widgets.AppDir" / "payload" / "manifest.json"
    if candidate.is_file():
        return candidate
    return None


def collect_cinnamon_zips(destination: Path) -> None:
    """Zip every shipped Cinnamon xlet, including non-Spices releases.

    The Spices builder rejects xlets that are deliberately not submissions,
    such as Command Launcher. Direct install only needs the runtime tree, so
    build the ZIP from the same runtime files the AppImage payload uses.
    """
    for item in SR.EXTENSIONS:
        source = ROOT / item["source"]
        uuid = item["uuid"]
        with tempfile.TemporaryDirectory(prefix="curbxlets-zip-") as temp:
            stage = Path(temp) / uuid
            for relative in SR.runtime_files(source):
                target = stage / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source / relative, target)
            archive = destination / (uuid + ".zip")
            SR.deterministic_zip(stage, archive)
            say("  ADD  " + archive.name)


def collect_port_archives(destination: Path) -> None:
    for archive in sorted((PORTS_OUTPUT / "gnome").glob("*.zip")):
        copy(archive, destination / archive.name)
    for archive in sorted((PORTS_OUTPUT / "kde").glob("*.tar.gz")):
        copy(archive, destination / archive.name)


def find_appimage(explicit: Path | None) -> Path:
    if explicit is not None:
        path = explicit.resolve()
        if not path.is_file():
            raise SystemExit("AppImage not found: " + str(path))
        return path
    name = "CurbXlets-%s-x86_64.AppImage" % bundle_version()
    path = PORTS_OUTPUT / name
    if not path.is_file():
        raise SystemExit(
            "AppImage not found: " + str(path) +
            "\nRun dev-tools/ports-release.py bundle first.")
    return path


def write_release_manifest(
    output_dir: Path,
    artifacts: list[Path],
    core_payload: dict,
    version: str,
) -> Path:
    entries = []
    for path in sorted(artifacts):
        entries.append({
            "file": path.name,
            "size": path.stat().st_size,
            "sha256": sha256(path),
        })
    payload = {
        "product": "CurbXlets",
        "version": version,
        "cinnamonCore": core_payload["cinnamon"][CORE_VERSION]["version"],
        "artifacts": entries,
    }
    path = output_dir / "release-manifest.json"
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n",
                    encoding="utf-8")
    return path


def write_checksums(output_dir: Path, artifacts: list[Path]) -> Path:
    lines = []
    for path in sorted(artifacts):
        lines.append("%s  %s" % (sha256(path), path.name))
    target = output_dir / "SHA256SUMS"
    target.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return target


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description=__doc__)
    result.add_argument("--output-dir", type=Path,
                        help="release directory (default: published/curbxlets-release/v<version>)")
    result.add_argument("--appimage", type=Path,
                        help="use an existing AppImage instead of running the bundle build")
    result.add_argument("--skip-bundle", action="store_true",
                        help="do not run ports-release.py bundle")
    result.add_argument("--skip-xlet-build", action="store_true",
                        help="reuse existing archives in dist/spices and dist/ports")
    return result


def main() -> int:
    args = parser().parse_args()
    version = bundle_version()
    output_dir = args.output_dir
    if output_dir is None:
        output_dir = WORKSPACE / "published" / "curbxlets-release" / ("v" + version)
    output_dir = output_dir.resolve()

    say("CurbXlets release " + version)
    core_payload = read_core_manifest()
    core_packages = verify_core_packages(core_payload)

    if not args.skip_xlet_build:
        run([sys.executable, "dev-tools/ports-release.py", "build"])

    appimage: Path | None = None
    if args.appimage is not None:
        appimage = args.appimage.resolve()
    elif not args.skip_bundle:
        run([sys.executable, "dev-tools/ports-release.py", "bundle"])

    if output_dir.exists():
        shutil.rmtree(output_dir)
    output_dir.mkdir(parents=True)

    artifacts: list[Path] = []
    if appimage is not None:
        artifacts.append(copy(appimage, output_dir / appimage.name))
    else:
        artifact = find_appimage(None)
        artifacts.append(copy(artifact, output_dir / artifact.name))

    for package in core_packages:
        artifacts.append(copy(package, output_dir / package.name))

    collect_cinnamon_zips(output_dir)
    collect_port_archives(output_dir)

    for path in sorted(output_dir.glob("*")):
        if path.is_file() and path.name not in {"SHA256SUMS", "release-manifest.json"}:
            artifacts.append(path)

    artifacts.append(copy(CORE_MANIFEST, output_dir / CORE_MANIFEST.name))

    manifest = bundle_manifest_path(appimage or find_appimage(None))
    if manifest is not None:
        artifacts.append(copy(manifest, output_dir / "bundle-manifest.json"))

    artifacts = sorted(set(artifacts))
    release_manifest = write_release_manifest(
        output_dir, artifacts, core_payload, version)
    checksums = write_checksums(output_dir, artifacts + [release_manifest])

    say("")
    say("release staged in " + display(output_dir))
    for path in sorted(output_dir.iterdir()):
        say("  %12d  %s" % (path.stat().st_size, path.name))
    say("checksums: " + display(checksums))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
