#!/usr/bin/env python3
"""Install and manage CurbSoftware desktop widgets for the running desktop.

Desktop shells load widgets from fixed user directories, so this bundle
is an installer rather than a runtime. It detects the desktop, installs
the matching variants from the bundled payload, and can add or remove
instances on the panel or the desktop.

Everything is HOME scoped. No root needed, and running under sudo is
refused unless --allow-root is passed. The Cinnamon core actions are
the exception: they request root through pkexec for apt and apt-mark,
and every one of them accepts --dry-run.

Actions:
    gui         GTK manager (default when $DISPLAY is set and no action)
    install     install files and place a default instance
    uninstall   disable and remove them again
    status      show what is installed, with versions
    add-instance / remove-instance
    update-check / update
    core-status / core-install / core-update / core-repair
    core-rollback / core-hold / core-unhold

Cinnamon applets, desklets, and extensions are supported along with the
GNOME and KDE ports. On patched Cinnamon cores the manager also writes
the workspace-applets and workspace-desklets keys when they exist.

Exit codes: 0 ok, 1 action failed, 2 unsupported environment,
3 a required tool is missing and no fallback applies.
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_UNSUPPORTED = 2
EXIT_MISSING_TOOL = 3

DESKTOPS = ("cinnamon", "gnome", "kde")
DEFAULT_DESKLET_POSITION = (100, 100)
DESKLET_OFFSET = 40
PANEL_ALIASES = {"workspace-names", "command-launcher", "panel-profiles"}
GITHUB_RELEASES = (
    "https://api.github.com/repos/CurbSoftware/curb-desktop-widgets/releases/latest"
)
CORE_MANIFEST_NAME = "core-manifest.json"
CORE_MARKER_PATH = Path("/usr/share/cinnamon/curb-workspace-panels/VERSION")
CORE_PACKAGES = ("cinnamon", "cinnamon-common")
CORE_NOT_INSTALLED = "not installed"
CORE_INSTALLED = "installed"
CORE_UPDATE = "update available"
CORE_REPAIR = "repair needed"
CORE_UNSUPPORTED = "unsupported version"
def _shipped_asset_name(origin: Path | None = None) -> str:
    """Name of this bundle's AppImage.

    In the source tree the version lives next to the script. Inside the
    AppImage the script sits in usr/bin, so the version comes from the
    packed payload manifest instead. Pass origin to check either layout.
    """
    here = (origin or Path(__file__)).resolve()
    version_file = here.parent / "appimage" / "VERSION"
    if version_file.is_file():
        version = version_file.read_text(encoding="utf-8").strip()
        return "CurbXlets-%s-x86_64.AppImage" % version
    for base in (here.parent, *here.parents):
        manifest = base / "payload" / "manifest.json"
        if not manifest.is_file():
            continue
        try:
            data = json.loads(manifest.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            break
        version = str((data.get("bundle") or {}).get("version") or "2.0.0")
        return "CurbXlets-%s-x86_64.AppImage" % version
    return "CurbXlets-2.0.0-x86_64.AppImage"


ASSET_NAME = _shipped_asset_name()
USER_AGENT = "curb-desktop-widgets"


# ---------------------------------------------------------------- logging

def _tty() -> bool:
    return sys.stdout.isatty()


def log(message: str = "") -> None:
    print(message, flush=True)


def ok(message: str) -> None:
    prefix = "\033[1;32mOK\033[0m   " if _tty() else "OK    "
    print(prefix + message, flush=True)


def warn(message: str) -> None:
    prefix = "\033[1;33m!!\033[0m   " if _tty() else "!!    "
    print(prefix + message, flush=True)


def err(message: str) -> None:
    prefix = "\033[1;31mERR\033[0m  " if _tty() else "ERR   "
    print(prefix + message, file=sys.stderr, flush=True)


# ---------------------------------------------------------------- payload

def payload_root() -> Path | None:
    override = os.environ.get("CURB_BUNDLE_PAYLOAD")
    if override:
        candidate = Path(override)
        return candidate if (candidate / "manifest.json").is_file() else None
    here = Path(__file__).resolve()
    for base in [here.parent, *here.parents]:
        if (base / "payload" / "manifest.json").is_file():
            return base / "payload"
    return None


def load_manifest(root: Path) -> dict:
    return json.loads((root / "manifest.json").read_text(encoding="utf-8"))


def bundle_version(manifest: dict) -> str:
    return str((manifest.get("bundle") or {}).get("version") or "0.0.0")


# ---------------------------------------------------------------- detection

def detect_desktop(override: str | None = None, env: dict[str, str] | None = None) -> str | None:
    if override:
        return override
    environ = env if env is not None else os.environ

    def match(text: str) -> str | None:
        tokens = [token.strip().lower() for token in text.split(":") if token.strip()]
        for token in tokens:
            if "cinnamon" in token:
                return "cinnamon"
            if "kde" in token or "plasma" in token:
                return "kde"
            if "gnome" in token:
                return "gnome"
        return None

    found = match(environ.get("XDG_CURRENT_DESKTOP", ""))
    if found:
        return found
    found = match(environ.get("XDG_SESSION_DESKTOP", ""))
    if found:
        return found
    if env is None:
        for name, binary in (("cinnamon", "cinnamon"), ("kde", "plasmashell"), ("gnome", "gnome-shell")):
            if shutil.which(binary):
                return name
    return None


def session_type(env: dict[str, str] | None = None) -> str:
    environ = env if env is not None else os.environ
    return environ.get("XDG_SESSION_TYPE", "unknown")


def parse_os_release(text: str) -> str:
    values: dict[str, str] = {}
    for line in text.splitlines():
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        values[key] = value.strip().strip('"')
    return values.get("PRETTY_NAME") or values.get("NAME") or "Linux"


def os_label(path: Path | None = None) -> str:
    target = path or Path("/etc/os-release")
    if not target.is_file():
        return "Linux"
    try:
        return parse_os_release(target.read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return "Linux"


def environment_label(desktop: str, session: str | None = None, release_path: Path | None = None) -> str:
    return "%s · %s · %s" % (os_label(release_path), desktop.capitalize(), session or session_type())


def surface_for_alias(alias: str) -> str:
    return "panel" if alias in PANEL_ALIASES else "desktop"


def entry_surface(entry: dict) -> str:
    surface = entry.get("surface")
    if surface in ("desktop", "panel"):
        return surface
    if entry.get("kind") == "applet":
        return "panel"
    if entry.get("kind") == "desklet":
        return "desktop"
    return surface_for_alias(str(entry.get("alias") or ""))


def entry_key(entry: dict) -> str:
    return str(entry.get("alias") or entry.get("uuid") or entry.get("package_id") or "")


def entry_matches(entry: dict, selector: str) -> bool:
    needle = selector.lower()
    for key in ("alias", "uuid", "package_id"):
        value = entry.get(key)
        if value and str(value).lower() == needle:
            return True
    return False


def filter_entries(entries: list[dict], only: list[str] | None) -> list[dict]:
    if not only:
        return list(entries)
    selected: list[dict] = []
    for selector in only:
        matches = [entry for entry in entries if entry_matches(entry, selector)]
        if not matches:
            raise ValueError("unknown widget: " + selector)
        for entry in matches:
            if entry not in selected:
                selected.append(entry)
    return selected


# ---------------------------------------------------------------- versions / github

def parse_version(text: str) -> tuple[int, int, int]:
    value = text.strip()
    if value[:1] in "vV":
        value = value[1:]
    parts: list[int] = []
    for chunk in value.split("."):
        digits = ""
        for char in chunk:
            if char.isdigit():
                digits += char
            else:
                break
        parts.append(int(digits) if digits else 0)
    while len(parts) < 3:
        parts.append(0)
    return (parts[0], parts[1], parts[2])


def version_newer(remote: str, local: str) -> bool:
    return parse_version(remote) > parse_version(local)


def latest_release_from_json(payload: dict, asset_name: str = ASSET_NAME) -> dict:
    tag = str(payload.get("tag_name") or "")
    url = None
    for asset in payload.get("assets") or []:
        if asset.get("name") == asset_name:
            url = asset.get("browser_download_url")
            break
    return {"tag": tag, "url": url}


def fetch_latest_release(url: str = GITHUB_RELEASES) -> dict:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    with urllib.request.urlopen(request, timeout=10) as response:
        payload = json.loads(response.read().decode("utf-8"))
    return latest_release_from_json(payload)


def appimage_path() -> Path | None:
    value = os.environ.get("APPIMAGE")
    if not value:
        return None
    path = Path(value)
    return path if path.is_file() else None


# ---------------------------------------------------------------- helpers

def run(command: list[str], dry: bool = False, cwd: Path | None = None) -> tuple[bool, str]:
    if dry:
        prefix = "  would run: "
        if cwd is not None:
            prefix += "cd %s && " % cwd
        log(prefix + " ".join(command))
        return True, ""
    result = subprocess.run(command, capture_output=True, text=True, cwd=cwd)
    output = (result.stdout or "").strip()
    if result.returncode != 0 and result.stderr:
        output = (output + "\n" + result.stderr.strip()).strip()
    return result.returncode == 0, output


def which(tool: str) -> bool:
    return shutil.which(tool) is not None


def replace_tree(source: Path, target: Path, dry: bool) -> bool:
    if dry:
        log("  would copy: %s -> %s" % (source, target))
        return True
    if target.is_symlink() or target.is_file():
        target.unlink()
    elif target.is_dir():
        shutil.rmtree(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(source, target)
    return True


def extract_zip(zip_path: Path, target: Path, dry: bool) -> bool:
    if dry:
        log("  would unzip: %s -> %s" % (zip_path, target))
        return True
    if target.is_dir():
        shutil.rmtree(target)
    target.mkdir(parents=True)
    with zipfile.ZipFile(zip_path) as archive:
        archive.extractall(target)
    return True


def gsettings_get(schema: str, key: str) -> list[str] | None:
    if not which("gsettings"):
        return None
    success, output = run(["gsettings", "get", schema, key])
    if not success:
        return None
    try:
        value = ast.literal_eval(output)
    except (ValueError, SyntaxError):
        return None
    if isinstance(value, list) and all(isinstance(item, str) for item in value):
        return value
    return None


def gsettings_set_strv(schema: str, key: str, items: list[str], dry: bool) -> bool:
    if not which("gsettings"):
        return False

    def quote(text: str) -> str:
        return "'" + text.replace("\\", "\\\\").replace("'", "\\'") + "'"

    serialized = "[" + ", ".join(quote(item) for item in items) + "]"
    success, output = run(["gsettings", "set", schema, key, serialized], dry)
    if not success and output:
        warn(output)
    return success


def gsettings_append_unique(schema: str, key: str, item: str, dry: bool) -> bool:
    current = gsettings_get(schema, key)
    if current is None:
        return False
    if item in current:
        return True
    current.append(item)
    return gsettings_set_strv(schema, key, current, dry)


def gsettings_remove_all(schema: str, key: str, item: str, dry: bool) -> bool:
    current = gsettings_get(schema, key)
    if current is None:
        return False
    kept = [entry for entry in current if entry != item]
    if len(kept) == len(current):
        return True
    return gsettings_set_strv(schema, key, kept, dry)


# ---------------------------------------------------------------- cinnamon

def cinnamon_key(kind: str) -> str:
    if kind == "applet":
        return "enabled-applets"
    if kind == "extension":
        return "enabled-extensions"
    return "enabled-desklets"


def cinnamon_target(kind: str, uuid: str) -> Path:
    if kind == "extension":
        area = "extensions"
    elif kind == "desklet":
        area = "desklets"
    else:
        area = "applets"
    return Path.home() / ".local" / "share" / "cinnamon" / area / uuid


def cinnamon_workspace_key(kind: str) -> str | None:
    if kind == "applet":
        return "workspace-applets"
    if kind == "desklet":
        return "workspace-desklets"
    return None


def cinnamon_workspace_ids() -> list[str] | None:
    """Workspace ids from the patched core, or None on stock Cinnamon."""
    current = gsettings_get("org.cinnamon", "workspace-ids")
    if not current:
        return None
    return [str(item) for item in current if str(item)]


def cinnamon_workspace_mode(kind: str) -> bool:
    key = cinnamon_workspace_key(kind)
    if key is None or cinnamon_workspace_ids() is None:
        return False
    return gsettings_get("org.cinnamon", key) is not None


def cinnamon_workspace_entry_uuid(kind: str, entry: str) -> str | None:
    parts = entry.split(":")
    if kind == "applet":
        return parts[4] if len(parts) >= 6 else None
    return parts[1] if len(parts) >= 5 else None


def cinnamon_entry_has_uuid(entry: str, uuid: str) -> bool:
    """Match the legacy uuid:panel:position form and the panel form."""
    parts = entry.split(":")
    if parts and parts[0] == uuid:
        return True
    return len(parts) >= 5 and parts[0].startswith("panel") and parts[3] == uuid


def cinnamon_enabled_entries(kind: str, uuid: str) -> list[str]:
    if kind == "extension":
        current = gsettings_get("org.cinnamon", "enabled-extensions") or []
        return [uuid] if uuid in current else []
    key = cinnamon_key(kind)
    current = gsettings_get("org.cinnamon", key) or []
    workspace_key = cinnamon_workspace_key(kind)
    if workspace_key is not None and cinnamon_workspace_mode(kind):
        workspace = gsettings_get("org.cinnamon", workspace_key) or []
        matches = [
            entry for entry in workspace
            if cinnamon_workspace_entry_uuid(kind, entry) == uuid
        ]
        if matches:
            return matches
    return [entry for entry in current if cinnamon_entry_has_uuid(entry, uuid)]


def cinnamon_next_desklet_entry(
    uuid: str,
    current: list[str],
    position: tuple[int, int] = DEFAULT_DESKLET_POSITION,
) -> str:
    ids = []
    for existing in current:
        parts = existing.split(":")
        if parts and parts[0] == uuid and len(parts) == 4 and parts[1].isdigit():
            ids.append(int(parts[1]))
    instance = max(ids) + 1 if ids else 1
    x, y = position
    x += DESKLET_OFFSET * len(ids)
    return "%s:%d:%d:%d" % (uuid, instance, x, y)


def cinnamon_next_applet_entry(uuid: str, current: list[str], panel: str = "1") -> str:
    positions = []
    instances = []
    panel_name = panel if str(panel).startswith("panel") else "panel" + str(panel)
    for entry in current:
        parts = entry.split(":")
        if len(parts) >= 5 and parts[0] == panel_name:
            if parts[2].lstrip("-").isdigit():
                positions.append(int(parts[2]))
            if parts[4].isdigit():
                instances.append(int(parts[4]))
    position = max(positions) + 1 if positions else 0
    instance = max(instances) + 1 if instances else 0
    return "%s:right:%d:%s:%d" % (panel_name, position, uuid, instance)


def cinnamon_next_workspace_applet_entry(
    workspace_id: str,
    uuid: str,
    current: list[str],
    panel: str = "panel1",
    zone: str = "right",
    legacy: list[str] | None = None,
) -> str:
    orders = []
    instances = []
    for entry in current:
        parts = entry.split(":")
        if len(parts) >= 6:
            if parts[5].isdigit():
                instances.append(int(parts[5]))
            if parts[0] == workspace_id and parts[1] == panel and parts[2] == zone:
                if parts[3].isdigit():
                    orders.append(int(parts[3]))
    for entry in legacy or []:
        parts = entry.split(":")
        if len(parts) >= 5 and parts[4].isdigit():
            instances.append(int(parts[4]))
    order = max(orders) + 1 if orders else 0
    instance = max(instances) + 1 if instances else 0
    return "%s:%s:%s:%d:%s:%d" % (workspace_id, panel, zone, order, uuid, instance)


def cinnamon_next_workspace_desklet_entry(
    workspace_id: str,
    uuid: str,
    current: list[str],
    position: tuple[int, int] = DEFAULT_DESKLET_POSITION,
    legacy: list[str] | None = None,
) -> str:
    ids = []
    offset = 0
    for entry in current:
        parts = entry.split(":")
        if len(parts) >= 5 and parts[1] == uuid and parts[2].isdigit():
            ids.append(int(parts[2]))
            if parts[0] == workspace_id:
                offset += 1
    for entry in legacy or []:
        parts = entry.split(":")
        if len(parts) >= 2 and parts[0] == uuid and parts[1].isdigit():
            ids.append(int(parts[1]))
    instance = max(ids) + 1 if ids else 1
    x, y = position
    x += DESKLET_OFFSET * offset
    return "%s:%s:%d:%d:%d" % (workspace_id, uuid, instance, x, y)


def cinnamon_workspace_selector(workspace: str | None) -> str | None:
    ids = cinnamon_workspace_ids()
    if not ids:
        return None
    if workspace is None:
        return ids[0]
    value = str(workspace)
    if value in ids:
        return value
    if value.isdigit():
        index = int(value)
        if 1 <= index <= len(ids):
            return ids[index - 1]
        if 0 <= index < len(ids):
            return ids[index]
    warn("unknown workspace: " + value)
    return None


def cinnamon_without_one(uuid: str, current: list[str], all_instances: bool = False) -> list[str]:
    if all_instances:
        return [entry for entry in current if not cinnamon_entry_has_uuid(entry, uuid)]
    kept: list[str] = []
    removed = False
    for entry in reversed(current):
        if not removed and cinnamon_entry_has_uuid(entry, uuid):
            removed = True
            continue
        kept.append(entry)
    kept.reverse()
    return kept


def cinnamon_without_workspace_instance(
    kind: str,
    uuid: str,
    current: list[str],
    all_instances: bool = False,
) -> list[str]:
    if all_instances:
        return [
            entry for entry in current
            if cinnamon_workspace_entry_uuid(kind, entry) != uuid
        ]
    kept: list[str] = []
    removed = False
    for entry in reversed(current):
        if not removed and cinnamon_workspace_entry_uuid(kind, entry) == uuid:
            removed = True
            continue
        kept.append(entry)
    kept.reverse()
    return kept


def cinnamon_enable_extension(uuid: str, dry: bool) -> bool:
    current = gsettings_get("org.cinnamon", "enabled-extensions")
    if current is None:
        warn("gsettings unavailable; enable %s manually in System Settings" % uuid)
        return False
    if uuid in current:
        ok("already enabled: %s" % uuid)
        return True
    if gsettings_set_strv("org.cinnamon", "enabled-extensions", current + [uuid], dry):
        if not dry:
            ok("enabled: %s" % uuid)
        return True
    warn("could not enable %s; turn it on in System Settings" % uuid)
    return False


def cinnamon_remove_extension(uuid: str, dry: bool) -> bool:
    current = gsettings_get("org.cinnamon", "enabled-extensions")
    if current is None:
        return False
    kept = [entry for entry in current if entry != uuid]
    if kept == current:
        warn("already disabled: %s" % uuid)
        return False
    if gsettings_set_strv("org.cinnamon", "enabled-extensions", kept, dry):
        if not dry:
            ok("disabled: %s" % uuid)
        return True
    return False


def cinnamon_add_workspace_instance(
    kind: str,
    uuid: str,
    workspace_id: str,
    dry: bool,
) -> bool:
    key = cinnamon_workspace_key(kind)
    if key is None:
        return False

    ids = cinnamon_workspace_ids() or []
    if ids and workspace_id == ids[0]:
        legacy_key = cinnamon_key(kind)
        legacy = gsettings_get("org.cinnamon", legacy_key)
        if legacy is None:
            return False
        if kind == "applet":
            legacy_entry = cinnamon_next_applet_entry(uuid, legacy)
        else:
            legacy_entry = cinnamon_next_desklet_entry(uuid, legacy)
        if not gsettings_append_unique("org.cinnamon", legacy_key, legacy_entry, dry):
            warn("could not enable %s in %s" % (uuid, legacy_key))
            return False
        if not dry:
            ok("enabled: %s" % legacy_entry)
        return True

    current = gsettings_get("org.cinnamon", key)
    if current is None:
        warn("gsettings unavailable; enable %s manually in System Settings" % uuid)
        return False
    legacy = gsettings_get("org.cinnamon", cinnamon_key(kind)) or []
    if kind == "applet":
        entry = cinnamon_next_workspace_applet_entry(
            workspace_id, uuid, current, legacy=legacy)
    else:
        entry = cinnamon_next_workspace_desklet_entry(
            workspace_id, uuid, current, legacy=legacy)
    if not gsettings_append_unique("org.cinnamon", key, entry, dry):
        warn("could not enable %s; add it in System Settings" % uuid)
        return False
    if not dry:
        ok("enabled: %s" % entry)
    return True


def cinnamon_enable(kind: str, uuid: str, dry: bool) -> bool:
    if kind == "extension":
        return cinnamon_enable_extension(uuid, dry)
    if cinnamon_enabled_entries(kind, uuid):
        ok("already enabled: %s" % uuid)
        return True
    return cinnamon_add_instance(kind, uuid, dry)


def cinnamon_add_instance(
    kind: str,
    uuid: str,
    dry: bool,
    workspace: str | None = None,
) -> bool:
    if kind == "extension":
        return cinnamon_enable_extension(uuid, dry)
    if cinnamon_workspace_mode(kind):
        workspace_id = cinnamon_workspace_selector(workspace)
        if workspace_id is None:
            return False
        return cinnamon_add_workspace_instance(kind, uuid, workspace_id, dry)
    key = cinnamon_key(kind)
    current = gsettings_get("org.cinnamon", key)
    if current is None:
        warn("gsettings unavailable; enable %s manually in System Settings" % uuid)
        return False
    if kind == "applet":
        entry = cinnamon_next_applet_entry(uuid, current)
    else:
        entry = cinnamon_next_desklet_entry(uuid, current)
    if gsettings_append_unique("org.cinnamon", key, entry, dry) and not dry:
        ok("enabled: %s" % entry)
        return True
    if dry:
        return True
    warn("could not enable %s; add it in System Settings" % uuid)
    return False


def cinnamon_remove_instance(kind: str, uuid: str, dry: bool, all_instances: bool = False) -> bool:
    if kind == "extension":
        return cinnamon_remove_extension(uuid, dry)
    key = cinnamon_key(kind)
    if cinnamon_workspace_mode(kind):
        workspace_key = cinnamon_workspace_key(kind)
        current = gsettings_get("org.cinnamon", workspace_key)
        if current is None:
            return False
        kept = cinnamon_without_workspace_instance(
            kind, uuid, current, all_instances=all_instances)
        workspace_changed = kept != current
        legacy = gsettings_get("org.cinnamon", key)
        legacy_changed = False
        if legacy is not None:
            legacy_kept = cinnamon_without_one(uuid, legacy, all_instances=all_instances)
            if legacy_kept != legacy:
                if not gsettings_set_strv("org.cinnamon", key, legacy_kept, dry):
                    return False
                legacy_changed = True
        if workspace_changed:
            if not gsettings_set_strv("org.cinnamon", workspace_key, kept, dry):
                return False
        if not workspace_changed and not legacy_changed:
            warn("no instance to remove: %s" % uuid)
            return False
        return True
    current = gsettings_get("org.cinnamon", key)
    if current is None:
        return False
    kept = cinnamon_without_one(uuid, current, all_instances=all_instances)
    if kept == current:
        warn("no instance to remove: %s" % uuid)
        return False
    return gsettings_set_strv("org.cinnamon", key, kept, dry)


def cinnamon_disable(kind: str, uuid: str, dry: bool) -> bool:
    if kind == "extension":
        return cinnamon_remove_extension(uuid, dry)
    return cinnamon_remove_instance(kind, uuid, dry, all_instances=True)


def install_cinnamon(entry: dict, root: Path, dry: bool) -> bool:
    uuid = entry["uuid"]
    source = root / entry["dir"]
    if not source.is_dir():
        err("payload missing: " + str(source))
        return False
    if not replace_tree(source, cinnamon_target(entry["kind"], uuid), dry) and not dry:
        return False
    ok("installed: %s/%s" % (entry["kind"], uuid))
    cinnamon_enable(entry["kind"], uuid, dry)
    return True


def uninstall_cinnamon(entry: dict, dry: bool) -> bool:
    uuid = entry["uuid"]
    target = cinnamon_target(entry["kind"], uuid)
    if dry:
        log("  would remove: %s" % target)
    elif target.is_dir() or target.is_symlink():
        shutil.rmtree(target, ignore_errors=True)
        ok("removed: %s" % target)
    else:
        warn("not installed: %s" % target)
    cinnamon_disable(entry["kind"], uuid, dry)
    return True


def files_installed_cinnamon(entry: dict) -> bool:
    return cinnamon_target(entry["kind"], entry["uuid"]).is_dir()


def status_cinnamon(entry: dict) -> None:
    target = cinnamon_target(entry["kind"], entry["uuid"])
    version = read_version(target / "metadata.json")
    enabled = cinnamon_enabled_entries(entry["kind"], entry["uuid"])
    if entry["kind"] == "extension":
        extra = "enabled" if enabled else "disabled"
    else:
        extra = "enabled, %d instance(s)" % len(enabled) if enabled else "disabled"
    describe(entry, version, extra=extra)


def add_instance_cinnamon(entry: dict, surface: str, dry: bool) -> bool:
    if entry["kind"] == "extension":
        return cinnamon_enable("extension", entry["uuid"], dry)
    wanted = "desktop" if entry["kind"] == "desklet" else "panel"
    if surface != wanted:
        warn("%s belongs on the %s" % (entry.get("name") or entry["uuid"], wanted))
    return cinnamon_add_instance(entry["kind"], entry["uuid"], dry)


def remove_instance_cinnamon(entry: dict, dry: bool, all_instances: bool = False) -> bool:
    return cinnamon_remove_instance(entry["kind"], entry["uuid"], dry, all_instances=all_instances)


def enable_entry_cinnamon(entry: dict, dry: bool) -> bool:
    return cinnamon_enable(entry["kind"], entry["uuid"], dry)


def disable_entry_cinnamon(entry: dict, dry: bool) -> bool:
    return cinnamon_disable(entry["kind"], entry["uuid"], dry)


# ---------------------------------------------------------------- cinnamon core

def load_core_manifest(root: Path) -> dict | None:
    """Load payload/core-manifest.json for the patched Cinnamon core."""
    path = root / CORE_MANIFEST_NAME
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict):
        return None
    try:
        schema = int(payload.get("schemaVersion"))
    except (TypeError, ValueError):
        return None
    if schema != 1 or not isinstance(payload.get("cinnamon"), dict):
        return None
    return payload


def core_manifest_data(manifest: dict | None) -> dict:
    if not isinstance(manifest, dict):
        return {}
    nested = manifest.get("core")
    if isinstance(nested, dict) and isinstance(nested.get("cinnamon"), dict):
        return nested
    return manifest


def core_releases(manifest: dict | None) -> dict[str, dict]:
    cinnamon = core_manifest_data(manifest).get("cinnamon")
    if not isinstance(cinnamon, dict):
        return {}
    return {
        str(version): release
        for version, release in cinnamon.items()
        if isinstance(release, dict)
    }


def core_release(manifest: dict | None, version: str | None) -> dict | None:
    releases = core_releases(manifest)
    if not version:
        return None
    if version in releases:
        return releases[version]
    normalized = parse_cinnamon_version(str(version))
    return releases.get(normalized) if normalized else None


def parse_cinnamon_version(text: str) -> str | None:
    match = re.search(r"(\d+\.\d+(?:\.\d+)?)", text or "")
    return match.group(1) if match else None


def detect_cinnamon_version() -> str | None:
    commands = (
        ["cinnamon", "--version"],
        ["dpkg-query", "-W", "-f=${Version}", "cinnamon"],
    )
    for command in commands:
        success, output = run(command)
        if not success:
            continue
        version = parse_cinnamon_version(output)
        if version:
            return version
    return None


def core_package_versions(names: tuple[str, ...] = CORE_PACKAGES) -> dict[str, str | None]:
    versions: dict[str, str | None] = {}
    for name in names:
        success, output = run(["dpkg-query", "-W", "-f=${Version}", name])
        value = output.strip() if success else ""
        versions[name] = value or None
    return versions


def read_core_marker(path: Path | None = None) -> str | None:
    target = path or CORE_MARKER_PATH
    if not target.is_file():
        return None
    try:
        return target.read_text(encoding="utf-8").strip() or None
    except OSError:
        return None


def core_status(
    manifest: dict | None,
    version: str | None = None,
    marker: str | None = None,
    packages: dict[str, str | None] | None = None,
) -> dict:
    """Classify the installed core against the bundled core manifest."""
    detected = version or detect_cinnamon_version()
    release = core_release(manifest, detected)
    installed_marker = marker if marker is not None else read_core_marker()
    installed = packages if packages is not None else core_package_versions()
    result = {
        "state": CORE_UNSUPPORTED,
        "version": detected,
        "release": release,
        "targetVersion": release.get("version") if release else None,
        "marker": installed_marker,
        "expectedMarker": release.get("marker") if release else None,
        "packages": installed,
    }
    if detected is None or release is None:
        return result
    if not installed_marker:
        result["state"] = CORE_NOT_INSTALLED
        return result

    expected = str(release.get("marker") or "")
    if expected and installed_marker != expected:
        if version_newer(expected, installed_marker):
            result["state"] = CORE_UPDATE
        else:
            result["state"] = CORE_INSTALLED
        return result

    missing = [name for name in CORE_PACKAGES if not installed.get(name)]
    target = str(release.get("version") or "")
    drifted = []
    for name, value in installed.items():
        if not value:
            continue
        plain = value.split(":", 1)[-1]
        if detected and parse_version(plain) != parse_version(detected):
            drifted.append(name)
        elif target and not plain.startswith(target):
            drifted.append(name)
    result["state"] = CORE_REPAIR if missing or drifted else CORE_INSTALLED
    return result


def print_core_status(manifest: dict | None) -> None:
    info = core_status(manifest)
    log("  Cinnamon version: %s" % (info["version"] or "unknown"))
    log("  Core status: %s" % info["state"])
    if info["release"] is not None:
        log("  Core package: %s" % info["targetVersion"])
        log("  Core marker: installed %s, bundle %s"
            % (info["marker"] or "none", info["expectedMarker"] or "none"))
    for name in CORE_PACKAGES:
        log("  %-16s %s" % (name, (info["packages"] or {}).get(name) or "not installed"))


def core_cache_root() -> Path:
    return Path.home() / ".cache" / "curbxlets" / "core"


def core_stock_dir() -> Path:
    return core_cache_root() / "stock"


def core_download_dir(version: str) -> Path:
    return core_cache_root() / version


def core_stock_packages() -> list[Path]:
    stock = core_stock_dir()
    if not stock.is_dir():
        return []
    found: list[Path] = []
    for name in CORE_PACKAGES:
        found.extend(sorted(stock.glob(name + "_*.deb")))
    return found


def core_package_url(release: dict, package: dict) -> str | None:
    for key in ("url", "download", "browser_download_url"):
        value = package.get(key)
        if value:
            return str(value)
    filename = package.get("file")
    if filename and str(filename).startswith(("http://", "https://")):
        return str(filename)
    for key in ("assetBaseUrl", "baseUrl", "releaseUrl"):
        base = release.get(key)
        if base and filename:
            return str(base).rstrip("/") + "/" + str(filename)
    return None


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def download_core_package(
    url: str,
    target: Path,
    expected_sha256: str,
    dry: bool = False,
) -> bool:
    if dry:
        log("  would download: %s -> %s" % (url, target))
        log("  would verify sha256: %s" % expected_sha256)
        return True
    target.parent.mkdir(parents=True, exist_ok=True)
    incoming = target.with_name(target.name + ".part")
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            incoming.write_bytes(response.read())
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        err("could not download %s: %s" % (url, error))
        if incoming.exists():
            incoming.unlink()
        return False
    actual = sha256_file(incoming)
    if actual.lower() != expected_sha256.strip().lower():
        err("checksum mismatch for %s: expected %s, got %s"
            % (target.name, expected_sha256, actual))
        incoming.unlink()
        return False
    os.replace(incoming, target)
    return True


def run_in_dir(command: list[str], dry: bool, cwd: Path) -> tuple[bool, str]:
    """Run a command in cwd, printing the directory in dry-run output."""
    if dry:
        log("  in: %s" % cwd)
        return run(command, True)
    return run(command, False, cwd=cwd)


def cache_stock_packages(dry: bool = False) -> bool:
    """Cache the currently installed stock debs before replacing them."""
    found: dict[str, int] = {name: 0 for name in CORE_PACKAGES}
    for path in core_stock_packages():
        for name in CORE_PACKAGES:
            if path.name.startswith(name + "_"):
                found[name] += 1
    if all(count for count in found.values()):
        log("  stock packages already cached in %s" % core_stock_dir())
        return True
    command = ["apt", "download", *CORE_PACKAGES]
    if dry:
        run_in_dir(command, True, core_stock_dir())
        return True
    core_stock_dir().mkdir(parents=True, exist_ok=True)
    success, output = run_in_dir(command, False, core_stock_dir())
    if not success:
        err("could not cache stock packages: " + (output or "apt download failed"))
        return False
    return True


def pkexec_core(arguments: list[str], dry: bool = False, cwd: Path | None = None) -> bool:
    if cwd is None:
        success, output = run(["pkexec", *arguments], dry)
    else:
        success, output = run_in_dir(["pkexec", *arguments], dry, cwd)
    if not success and output:
        err(output)
    return success


def verify_local_core_package(path: Path, expected_sha256: str, dry: bool) -> bool:
    if not path.is_file():
        err("missing local core package: " + str(path))
        return False
    if dry:
        log("  would use local package: " + str(path))
        log("  would verify sha256: " + expected_sha256)
        return True
    actual = sha256_file(path)
    if actual.lower() != expected_sha256.strip().lower():
        err("checksum mismatch for %s: expected %s, got %s"
            % (path.name, expected_sha256, actual))
        return False
    return True


def core_install(
    manifest: dict | None,
    version: str | None = None,
    dry: bool = False,
    package_dir: Path | None = None,
) -> bool:
    release = core_release(manifest, version or detect_cinnamon_version())
    if release is None:
        err("this Cinnamon version is not supported by the bundle")
        return False
    packages = release.get("packages") or []
    if not packages:
        err("the core manifest lists no packages for this version")
        return False
    target_version = str(release.get("version") or version or "core")
    destination = core_download_dir(target_version)
    local_dir = Path(package_dir).resolve() if package_dir is not None else None
    staged: list[Path] = []
    for package in packages:
        if not isinstance(package, dict):
            err("the core manifest has an invalid package entry")
            return False
        name = str(package.get("name") or "")
        filename = str(package.get("file") or "")
        digest = str(package.get("sha256") or "")
        if not name or not filename or not digest:
            err("the core manifest package is missing name, file, or sha256")
            return False
        if local_dir is not None:
            target = local_dir / Path(filename).name
            if not verify_local_core_package(target, digest, dry):
                return False
            staged.append(target)
            continue
        url = core_package_url(release, package)
        if not url:
            err("no download URL for core package " + name)
            return False
        target = destination / Path(filename).name
        if not download_core_package(url, target, digest, dry):
            return False
        staged.append(target)
    if not cache_stock_packages(dry):
        return False
    if local_dir is not None:
        install = ["apt", "install", "-y", "--allow-downgrades"] + [
            str(path) for path in staged]
        install_cwd = local_dir
    else:
        install = ["apt", "install", "-y", "--allow-downgrades"] + [
            "./" + path.name for path in staged]
        install_cwd = destination
    if not pkexec_core(install, dry, cwd=install_cwd):
        return False
    return core_hold(dry)


def core_rollback(dry: bool = False) -> bool:
    stock = core_stock_packages()
    if not stock:
        err("no cached stock packages; install once while stock Cinnamon is present")
        return False
    install = ["apt", "install", "-y", "--allow-downgrades"] + ["./" + path.name for path in stock]
    if not pkexec_core(install, dry, cwd=core_stock_dir()):
        return False
    return core_unhold(dry)


def core_hold(dry: bool = False) -> bool:
    return pkexec_core(["apt-mark", "hold", *CORE_PACKAGES], dry)


def core_unhold(dry: bool = False) -> bool:
    return pkexec_core(["apt-mark", "unhold", *CORE_PACKAGES], dry)


# ---------------------------------------------------------------- gnome

def gnome_target(uuid: str) -> Path:
    return Path.home() / ".local" / "share" / "gnome-shell" / "extensions" / uuid


def gnome_enable(uuid: str, dry: bool) -> bool:
    if which("gnome-extensions"):
        success, output = run(["gnome-extensions", "enable", uuid], dry)
        if success or dry:
            ok("enabled: %s" % uuid)
            return True
        warn(output or "could not enable %s; enable it in the Extensions app" % uuid)
        return False
    if gsettings_append_unique("org.gnome.shell", "enabled-extensions", uuid, dry) and not dry:
        ok("enabled: %s" % uuid)
        return True
    if dry:
        return True
    warn("could not enable %s; enable it in the Extensions app" % uuid)
    return False


def gnome_disable(uuid: str, dry: bool) -> bool:
    if which("gnome-extensions"):
        success, _ = run(["gnome-extensions", "disable", uuid], dry)
        return success or dry
    return gsettings_remove_all("org.gnome.shell", "enabled-extensions", uuid, dry)


def install_gnome(entry: dict, root: Path, dry: bool) -> bool:
    uuid = entry["uuid"]
    archive = root / entry["zip"]
    if not archive.is_file():
        err("payload missing: " + str(archive))
        return False

    if which("gnome-extensions"):
        success, output = run(["gnome-extensions", "install", "--force", str(archive)], dry)
        if not success and not dry:
            warn(output or "gnome-extensions install failed")
            return False
        ok("installed: %s" % uuid)
        gnome_enable(uuid, dry)
    else:
        warn("gnome-extensions not found; falling back to direct copy")
        if not extract_zip(archive, gnome_target(uuid), dry):
            return False
        ok("installed: %s" % uuid)
        gnome_enable(uuid, dry)

    if session_type() == "wayland":
        log("  note: on Wayland the extension loads after your next login")
    else:
        log("  note: on X11 press Alt+F2, type r, press Enter to reload the shell")
    return True


def uninstall_gnome(entry: dict, dry: bool) -> bool:
    uuid = entry["uuid"]
    if which("gnome-extensions"):
        run(["gnome-extensions", "disable", uuid], dry)
        success, _ = run(["gnome-extensions", "uninstall", uuid], dry)
        if success or dry:
            ok("removed: %s" % uuid)
            return True
    target = gnome_target(uuid)
    if dry:
        log("  would remove: %s" % target)
    elif target.is_dir():
        shutil.rmtree(target, ignore_errors=True)
        gsettings_remove_all("org.gnome.shell", "enabled-extensions", uuid, dry)
        ok("removed: %s" % target)
    else:
        warn("not installed: %s" % target)
    return True


def files_installed_gnome(entry: dict) -> bool:
    return gnome_target(entry["uuid"]).is_dir()


def uuid_enabled_gnome(uuid: str) -> bool:
    enabled = gsettings_get("org.gnome.shell", "enabled-extensions") or []
    return uuid in enabled


def status_gnome(entry: dict) -> None:
    target = gnome_target(entry["uuid"])
    version = read_version(target / "metadata.json")
    enabled = uuid_enabled_gnome(entry["uuid"])
    describe(entry, version, extra="enabled" if enabled else "disabled")


def add_instance_gnome(entry: dict, surface: str, dry: bool) -> bool:
    wanted = entry_surface(entry)
    if surface != wanted:
        warn("%s belongs on the %s" % (entry.get("name") or entry["uuid"], wanted))
    if uuid_enabled_gnome(entry["uuid"]):
        ok("already enabled: %s" % entry["uuid"])
        return True
    return gnome_enable(entry["uuid"], dry)


def remove_instance_gnome(entry: dict, dry: bool, all_instances: bool = False) -> bool:
    if gnome_disable(entry["uuid"], dry):
        ok("disabled: %s" % entry["uuid"])
        return True
    return False


def enable_entry_gnome(entry: dict, dry: bool) -> bool:
    if uuid_enabled_gnome(entry["uuid"]):
        ok("already enabled: %s" % entry["uuid"])
        return True
    return gnome_enable(entry["uuid"], dry)


def disable_entry_gnome(entry: dict, dry: bool) -> bool:
    if gnome_disable(entry["uuid"], dry):
        if not dry:
            ok("disabled: %s" % entry["uuid"])
        return True
    return False


# ---------------------------------------------------------------- kde

def kde_target(package_id: str) -> Path:
    return Path.home() / ".local" / "share" / "plasma" / "plasmoids" / package_id


def kde_add_script(package_id: str, surface: str) -> str:
    if surface == "panel":
        return (
            "var p = panels();\n"
            "if (p.length) { p[p.length - 1].addWidget(\"%s\"); }\n" % package_id
        )
    return (
        "var d = desktops();\n"
        "if (d.length) { d[0].addWidget(\"%s\"); }\n" % package_id
    )


def kde_remove_script(package_id: str, surface: str | None = None, all_instances: bool = False) -> str:
    all_flag = "true" if all_instances else "false"
    package = json.dumps(package_id)
    if surface == "panel":
        lists = "panels()"
    elif surface == "desktop":
        lists = "desktops()"
    else:
        lists = None
    drop = (
        "function drop(list, all) {\n"
        "  var removed = 0;\n"
        "  for (var i = 0; i < list.length; i++) {\n"
        "    var widgets = list[i].widgets();\n"
        "    for (var j = widgets.length - 1; j >= 0; j--) {\n"
        "      if (widgets[j].type === %s) {\n"
        "        widgets[j].remove();\n"
        "        removed += 1;\n"
        "        if (!all) return removed;\n"
        "      }\n"
        "    }\n"
        "  }\n"
        "  return removed;\n"
        "}\n" % package
    )
    if lists:
        return drop + "drop(%s, %s);\n" % (lists, all_flag)
    return (
        drop
        + "var n = drop(desktops(), %s);\n" % all_flag
        + "if (%s || n === 0) { drop(panels(), %s); }\n" % (all_flag, all_flag)
    )


def kde_eval(script: str, dry: bool) -> tuple[bool, str]:
    if which("qdbus"):
        return run(
            ["qdbus", "org.kde.plasmashell", "/PlasmaShell",
             "org.kde.PlasmaShell.evaluateScript", script],
            dry,
        )
    if which("qdbus6"):
        return run(
            ["qdbus6", "org.kde.plasmashell", "/PlasmaShell",
             "org.kde.PlasmaShell.evaluateScript", script],
            dry,
        )
    if which("gdbus"):
        return run(
            ["gdbus", "call", "--session",
             "--dest", "org.kde.plasmashell",
             "--object-path", "/PlasmaShell",
             "--method", "org.kde.PlasmaShell.evaluateScript",
             script],
            dry,
        )
    return False, "qdbus/gdbus not found"


def kde_add_instance(package_id: str, surface: str, dry: bool) -> bool:
    success, output = kde_eval(kde_add_script(package_id, surface), dry)
    if success or dry:
        ok("placed %s on the %s" % (package_id, surface))
        return True
    warn(output or "could not place %s; add it from Add Widgets" % package_id)
    return False


def kde_remove_instance(package_id: str, dry: bool, surface: str | None = None, all_instances: bool = False) -> bool:
    success, output = kde_eval(
        kde_remove_script(package_id, surface=surface, all_instances=all_instances),
        dry,
    )
    if success or dry:
        ok("removed instance: %s" % package_id)
        return True
    warn(output or "could not remove %s from the desktop or panel" % package_id)
    return False


def install_kde(entry: dict, root: Path, dry: bool) -> bool:
    package_id = entry["package_id"]
    source = root / entry["dir"]
    if not source.is_dir():
        err("payload missing: " + str(source))
        return False

    if which("kpackagetool6"):
        success, output = run(
            ["kpackagetool6", "--type=Plasma/Applet", "--install", str(source)], dry)
        if not success and not dry and "already exists" in output.lower():
            success, output = run(
                ["kpackagetool6", "--type=Plasma/Applet", "--upgrade", str(source)], dry)
        if not success and not dry:
            warn(output or "kpackagetool6 failed")
            return False
        ok("installed: %s" % package_id)
    else:
        warn("kpackagetool6 not found; falling back to direct copy")
        if not replace_tree(source, kde_target(package_id), dry):
            return False
        ok("installed: %s" % package_id)

    if not kde_add_instance(package_id, entry_surface(entry), dry):
        log("  note: right-click the panel or desktop, choose Add Widgets, and place it")
    return True


def uninstall_kde(entry: dict, dry: bool) -> bool:
    package_id = entry["package_id"]
    kde_remove_instance(package_id, dry, all_instances=True)
    if which("kpackagetool6"):
        success, _ = run(
            ["kpackagetool6", "--type=Plasma/Applet", "--remove", package_id], dry)
        if success or dry:
            ok("removed: %s" % package_id)
            return True
    target = kde_target(package_id)
    if dry:
        log("  would remove: %s" % target)
    elif target.is_dir():
        shutil.rmtree(target, ignore_errors=True)
        ok("removed: %s" % target)
    else:
        warn("not installed: %s" % target)
    return True


def files_installed_kde(entry: dict) -> bool:
    return kde_target(entry["package_id"]).is_dir()


def status_kde(entry: dict) -> None:
    target = kde_target(entry["package_id"])
    metadata = target / "metadata.json"
    version = None
    if metadata.is_file():
        try:
            version = json.loads(metadata.read_text(encoding="utf-8")).get("KPlugin", {}).get("Version")
        except Exception:
            version = None
    describe(entry, version)


def add_instance_kde(entry: dict, surface: str, dry: bool) -> bool:
    return kde_add_instance(entry["package_id"], surface, dry)


def remove_instance_kde(entry: dict, dry: bool, all_instances: bool = False) -> bool:
    return kde_remove_instance(entry["package_id"], dry, all_instances=all_instances)


# ---------------------------------------------------------------- shared

def read_version(metadata_path: Path) -> str | None:
    if not metadata_path.is_file():
        return None
    try:
        value = json.loads(metadata_path.read_text(encoding="utf-8")).get("version")
        return str(value) if value is not None else None
    except Exception:
        return None


def describe(entry: dict, installed_version: str | None, extra: str | None = None) -> None:
    name = entry.get("name") or entry.get("uuid") or entry.get("package_id")
    if installed_version is None:
        state = "not installed"
    elif installed_version == str(entry.get("version")):
        state = "installed, version %s" % installed_version
    else:
        state = "installed, version %s (bundle has %s)" % (installed_version, entry.get("version"))
    if extra:
        state += ", " + extra
    log("  %-24s %s" % (name, state))


INSTALLERS = {
    "cinnamon": install_cinnamon,
    "gnome": install_gnome,
    "kde": install_kde,
}

UNINSTALLERS = {
    "cinnamon": uninstall_cinnamon,
    "gnome": uninstall_gnome,
    "kde": uninstall_kde,
}

STATUS = {
    "cinnamon": status_cinnamon,
    "gnome": status_gnome,
    "kde": status_kde,
}

ADD_INSTANCE = {
    "cinnamon": add_instance_cinnamon,
    "gnome": add_instance_gnome,
    "kde": add_instance_kde,
}

REMOVE_INSTANCE = {
    "cinnamon": remove_instance_cinnamon,
    "gnome": remove_instance_gnome,
    "kde": remove_instance_kde,
}

ENABLE = {
    "cinnamon": enable_entry_cinnamon,
    "gnome": enable_entry_gnome,
}

DISABLE = {
    "cinnamon": disable_entry_cinnamon,
    "gnome": disable_entry_gnome,
}


def entry_enabled(desktop: str, entry: dict) -> bool | None:
    if desktop == "cinnamon":
        return bool(cinnamon_enabled_entries(entry["kind"], entry["uuid"]))
    if desktop == "gnome":
        return uuid_enabled_gnome(entry["uuid"])
    return None

FILES_INSTALLED = {
    "cinnamon": files_installed_cinnamon,
    "gnome": files_installed_gnome,
    "kde": files_installed_kde,
}


def resolve_entries(manifest: dict, desktop: str, only: list[str] | None) -> list[dict]:
    entries = manifest.get("desktops", {}).get(desktop, [])
    return filter_entries(entries, only)


# ---------------------------------------------------------------- update

def update_status(manifest: dict) -> dict:
    local = bundle_version(manifest)
    try:
        latest = fetch_latest_release()
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as error:
        return {"local": local, "error": str(error)}
    tag = latest.get("tag") or ""
    return {
        "local": local,
        "tag": tag,
        "url": latest.get("url"),
        "newer": bool(tag and latest.get("url") and version_newer(tag, local)),
    }


def apply_appimage_update(url: str, dry: bool = False) -> tuple[bool, str]:
    current = appimage_path()
    if current is None:
        return False, "not running from an AppImage; download " + url
    if dry:
        log("  would download %s over %s" % (url, current))
        return True, ""
    incoming = current.with_name(current.name + ".new")
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            incoming.write_bytes(response.read())
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        return False, str(error)
    incoming.chmod(0o755)
    os.replace(incoming, current)
    os.execv(str(current), [str(current)])
    return False, "failed to restart the updated AppImage"


# ---------------------------------------------------------------- gtk ui

def launch_gui(manifest: dict, desktop: str, root: Path) -> int:
    try:
        import gi
        gi.require_version("Gtk", "3.0")
        from gi.repository import GLib, Gtk
    except Exception:
        err("the manager UI needs python3-gi (GTK 3). Falling back to CLI.")
        err("Install python3-gi, or pass install, uninstall, or status.")
        return EXIT_MISSING_TOOL

    class Manager(Gtk.Window):
        def __init__(self) -> None:
            Gtk.Window.__init__(self, title="CurbSoftware Desktop Widgets")
            self.set_default_size(720, 520)
            self.connect("destroy", Gtk.main_quit)
            self.root = root
            self.desktop = desktop
            self.manifest = manifest
            self.entries = resolve_entries(manifest, desktop, None)
            self.core_manifest = load_core_manifest(root)
            self._core_status = None
            self.core_page = None

            layout = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
            layout.set_border_width(12)
            self.add(layout)

            self.header = Gtk.Label(xalign=0)
            self.header.set_text(environment_label(desktop))
            layout.pack_start(self.header, False, False, 0)

            self.update_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            self.update_label = Gtk.Label(xalign=0)
            self.update_button = Gtk.Button(label="Update")
            self.update_button.connect("clicked", self.on_update)
            self.update_box.pack_start(self.update_label, True, True, 0)
            self.update_box.pack_start(self.update_button, False, False, 0)
            layout.pack_start(self.update_box, False, False, 0)
            self.update_box.set_no_show_all(True)
            self.update_box.hide()
            self._update = None

            self.notebook = Gtk.Notebook()
            layout.pack_start(self.notebook, True, True, 0)
            self.notebook.append_page(self.build_xlet_page(), Gtk.Label(label="Xlets"))
            if self.desktop == "cinnamon":
                self.core_page = self.build_core_page()
                self.notebook.append_page(self.core_page, Gtk.Label(label="Cinnamon Core"))

            bottom = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            close_button = Gtk.Button(label="Close")
            close_button.connect("clicked", lambda *_: self.destroy())
            bottom.pack_end(close_button, False, False, 0)
            layout.pack_start(bottom, False, False, 0)

            self.refresh()
            if self.core_page is not None:
                self.refresh_core()
            GLib.idle_add(self.check_update)

        def build_xlet_page(self) -> Gtk.Box:
            page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
            scroller = Gtk.ScrolledWindow()
            scroller.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
            page.pack_start(scroller, True, True, 0)
            self.list_box = Gtk.ListBox()
            self.list_box.set_selection_mode(Gtk.SelectionMode.NONE)
            scroller.add(self.list_box)

            buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            install_all = Gtk.Button(label="Install all")
            install_all.connect("clicked", lambda *_: self.run_all("install"))
            uninstall_all = Gtk.Button(label="Uninstall all")
            uninstall_all.connect("clicked", lambda *_: self.run_all("uninstall"))
            buttons.pack_start(install_all, False, False, 0)
            buttons.pack_start(uninstall_all, False, False, 0)
            page.pack_start(buttons, False, False, 0)
            return page

        def build_core_page(self) -> Gtk.Box:
            page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
            page.set_border_width(12)
            self.core_version_label = Gtk.Label(xalign=0)
            self.core_state_label = Gtk.Label(xalign=0)
            self.core_package_label = Gtk.Label(xalign=0)
            self.core_marker_label = Gtk.Label(xalign=0)
            self.core_packages_label = Gtk.Label(xalign=0)
            self.core_packages_label.set_line_wrap(True)
            for label in (
                self.core_version_label,
                self.core_state_label,
                self.core_package_label,
                self.core_marker_label,
                self.core_packages_label,
            ):
                page.pack_start(label, False, False, 0)

            self.core_buttons = {}
            actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            for name, action in (
                ("Install", "install"),
                ("Update", "update"),
                ("Repair", "repair"),
                ("Rollback", "rollback"),
                ("Hold", "hold"),
                ("Unhold", "unhold"),
            ):
                button = Gtk.Button(label=name)
                button.connect("clicked", lambda *_e, item=action: self.on_core_action(item))
                self.core_buttons[name] = button
                actions.pack_start(button, False, False, 0)
            page.pack_start(actions, False, False, 0)
            workspace_button = Gtk.Button(label="Workspace profiles")
            workspace_button.connect("clicked", lambda *_: self.open_workspace_profiles())
            page.pack_start(workspace_button, False, False, 0)
            return page

        def open_workspace_profiles(self) -> None:
            """Open the applet settings page that hosts Panel Profiles."""
            if which("cinnamon-settings") is None:
                err("cinnamon-settings is not available")
                return
            try:
                subprocess.Popen(["cinnamon-settings", "applets"])
            except OSError as error:
                err("could not open cinnamon-settings: " + str(error))

        def refresh_core(self) -> None:
            if self.core_page is None:
                return
            if self.core_manifest is None:
                self.core_version_label.set_text("Cinnamon version: unknown")
                self.core_state_label.set_text("Core status: no core manifest in this bundle")
                self.core_package_label.set_text("")
                self.core_marker_label.set_text("")
                self.core_packages_label.set_text("")
                for button in self.core_buttons.values():
                    button.set_sensitive(False)
                return
            info = core_status(self.core_manifest)
            self._core_status = info
            self.core_version_label.set_text(
                "Cinnamon version: %s" % (info["version"] or "unknown"))
            self.core_state_label.set_text("Core status: %s" % info["state"])
            self.core_package_label.set_text(
                "Core package: %s" % (info["targetVersion"] or "not in this bundle"))
            self.core_marker_label.set_text(
                "Core marker: installed %s, bundle %s"
                % (info["marker"] or "none", info["expectedMarker"] or "none"))
            packages = info["packages"] or {}
            self.core_packages_label.set_text(
                "Packages: " + ", ".join(
                    "%s %s" % (name, packages.get(name) or "not installed")
                    for name in CORE_PACKAGES
                ))
            state = info["state"]
            self.core_buttons["Install"].set_sensitive(state == CORE_NOT_INSTALLED)
            self.core_buttons["Update"].set_sensitive(state == CORE_UPDATE)
            self.core_buttons["Repair"].set_sensitive(state == CORE_REPAIR)
            self.core_buttons["Rollback"].set_sensitive(bool(core_stock_packages()))
            held = state in (CORE_INSTALLED, CORE_UPDATE, CORE_REPAIR)
            self.core_buttons["Hold"].set_sensitive(held)
            self.core_buttons["Unhold"].set_sensitive(held)

        def on_core_action(self, action: str) -> None:
            info = self._core_status or {}
            release = info.get("release") or {}
            min_appimage = release.get("minAppImage")
            if (action in ("install", "update", "repair") and min_appimage and
                    version_newer(str(min_appimage), bundle_version(self.manifest))):
                err("this core needs CurbXlets %s or newer; this bundle is %s"
                    % (min_appimage, bundle_version(self.manifest)))
                return
            if action in ("install", "update", "repair"):
                core_install(self.core_manifest, info.get("version"), False)
            elif action == "rollback":
                core_rollback(False)
            elif action == "hold":
                core_hold(False)
            elif action == "unhold":
                core_unhold(False)
            self.refresh_core()

        def refresh(self) -> None:
            for child in list(self.list_box.get_children()):
                self.list_box.remove(child)
            for entry in self.entries:
                self.list_box.add(self.row_for(entry))
            self.list_box.show_all()

        def row_for(self, entry: dict) -> Gtk.ListBoxRow:
            installed = FILES_INSTALLED[self.desktop](entry)
            surface = entry_surface(entry)
            kind = entry.get("kind")
            name = entry.get("name") or entry_key(entry)
            version = entry.get("version") or ""
            enabled = entry_enabled(self.desktop, entry) if installed else None
            state = "installed" if installed else "not installed"
            if installed and self.desktop == "cinnamon" and kind != "extension":
                count = len(cinnamon_enabled_entries(kind, entry["uuid"]))
                state = "%s, %d instance(s)" % (state, count)
            elif installed and enabled is not None:
                state = "%s, %s" % (state, "enabled" if enabled else "disabled")

            row = Gtk.ListBoxRow()
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            box.set_border_width(8)
            title = Gtk.Label(xalign=0)
            title.set_markup("<b>%s</b>  %s  (%s)" % (name, version, state))
            box.pack_start(title, False, False, 0)

            actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            install = Gtk.Button(label="Install")
            install.set_sensitive(not installed)
            install.connect("clicked", lambda *_e, item=entry: self.install_entry(item))
            uninstall = Gtk.Button(label="Uninstall")
            uninstall.set_sensitive(installed)
            uninstall.connect("clicked", lambda *_e, item=entry: self.uninstall_entry(item))
            widgets = [install]
            if kind != "extension":
                add_desktop = Gtk.Button(label="Add to desktop")
                add_panel = Gtk.Button(label="Add to panel")
                add_desktop.set_sensitive(
                    installed and (self.desktop == "kde" or surface == "desktop"))
                add_panel.set_sensitive(
                    installed and (self.desktop == "kde" or surface == "panel"))
                add_desktop.connect("clicked", lambda *_e, item=entry: self.place_entry(item, "desktop"))
                add_panel.connect("clicked", lambda *_e, item=entry: self.place_entry(item, "panel"))
                widgets.extend([add_desktop, add_panel])
            if self.desktop in ENABLE:
                enable = Gtk.Button(label="Enable")
                enable.set_sensitive(installed and not enabled)
                enable.connect("clicked", lambda *_e, item=entry: self.enable_entry(item))
                disable = Gtk.Button(label="Disable")
                disable.set_sensitive(installed and bool(enabled))
                disable.connect("clicked", lambda *_e, item=entry: self.disable_entry(item))
                widgets.extend([enable, disable])
            if kind != "extension":
                remove = Gtk.Button(label="Remove instance")
                remove.set_sensitive(installed)
                remove.connect("clicked", lambda *_e, item=entry: self.remove_entry(item))
                widgets.append(remove)
            widgets.append(uninstall)
            for widget in widgets:
                actions.pack_start(widget, False, False, 0)
            box.pack_start(actions, False, False, 0)
            row.add(box)
            return row

        def install_entry(self, entry: dict) -> None:
            INSTALLERS[self.desktop](entry, self.root, False)
            self.refresh()

        def uninstall_entry(self, entry: dict) -> None:
            UNINSTALLERS[self.desktop](entry, False)
            self.refresh()

        def place_entry(self, entry: dict, surface: str) -> None:
            # Not named do_add: PyGObject treats do_* as GTK virtual methods,
            # and do_add replaces Gtk.Container.add, so the window never
            # receives its child and opens blank.
            ADD_INSTANCE[self.desktop](entry, surface, False)
            self.refresh()

        def remove_entry(self, entry: dict) -> None:
            REMOVE_INSTANCE[self.desktop](entry, False)
            self.refresh()

        def enable_entry(self, entry: dict) -> None:
            handler = ENABLE.get(self.desktop)
            if handler is not None:
                handler(entry, False)
                self.refresh()

        def disable_entry(self, entry: dict) -> None:
            handler = DISABLE.get(self.desktop)
            if handler is not None:
                handler(entry, False)
                self.refresh()

        def run_all(self, action: str) -> None:
            for entry in self.entries:
                if action == "install":
                    INSTALLERS[self.desktop](entry, self.root, False)
                else:
                    UNINSTALLERS[self.desktop](entry, False)
            self.refresh()

        def check_update(self) -> bool:
            info = update_status(self.manifest)
            self._update = info
            if info.get("newer"):
                self.update_box.set_no_show_all(False)
                self.update_label.set_text(
                    "Version %s is available (you have %s)."
                    % (info.get("tag"), info.get("local"))
                )
                self.update_box.show_all()
            elif info.get("error"):
                self.update_box.set_no_show_all(False)
                self.update_label.set_text("Could not check for updates: " + info["error"])
                self.update_button.set_sensitive(False)
                self.update_box.show_all()
            return False

        def on_update(self, _button) -> None:
            info = self._update or {}
            url = info.get("url")
            if not url:
                return
            success, message = apply_appimage_update(url, False)
            if not success:
                dialog = Gtk.MessageDialog(
                    parent=self,
                    flags=0,
                    message_type=Gtk.MessageType.WARNING,
                    buttons=Gtk.ButtonsType.OK,
                    text=message,
                )
                dialog.run()
                dialog.destroy()

    window = Manager()
    window.show_all()
    if not window.update_box.get_visible():
        window.update_box.hide()
    Gtk.main()
    return EXIT_OK


# ---------------------------------------------------------------- main

def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    result.add_argument(
        "action",
        nargs="?",
        default=None,
        choices=[
            "gui", "install", "uninstall", "status",
            "add-instance", "remove-instance", "update-check", "update",
            "core-status", "core-install", "core-update", "core-repair",
            "core-rollback", "core-hold", "core-unhold",
        ],
    )
    result.add_argument("--desktop", choices=DESKTOPS,
                        help="override desktop detection")
    result.add_argument("--dry-run", action="store_true",
                        help="print what would happen without changing anything")
    result.add_argument("--list", action="store_true",
                        help="list the bundle contents for every desktop and exit")
    result.add_argument("--yes", "-y", action="store_true",
                        help="skip the confirmation prompt")
    result.add_argument("--allow-root", action="store_true",
                        help="permit running under sudo (installs are per-user)")
    result.add_argument(
        "--only",
        action="append",
        default=[],
        help="limit install/uninstall/status to this alias, uuid or package id (repeatable)",
    )
    result.add_argument(
        "--surface",
        choices=("desktop", "panel"),
        help="placement for add-instance (defaults to the widget's usual surface)",
    )
    result.add_argument(
        "--all",
        action="store_true",
        help="remove every instance of the widget (remove-instance)",
    )
    result.add_argument(
        "--workspace",
        help="workspace id or 1-based index for add-instance on patched Cinnamon",
    )
    result.add_argument(
        "--core-dir",
        type=Path,
        help="install core packages from a local directory instead of GitHub",
    )
    result.add_argument("widget", nargs="?", help="alias for add-instance or remove-instance")
    return result


def confirm(action: str, desktop: str, args) -> bool:
    if args.dry_run or args.yes:
        return True
    if not sys.stdin.isatty():
        err("non-interactive shell: pass --yes to proceed")
        return False
    try:
        reply = input("\n%s %s for %s? [y/N] " % ("Proceed with", action, desktop))
    except EOFError:
        return False
    return reply.strip().lower() in ("y", "yes")


def want_gui(args) -> bool:
    if args.action == "gui":
        return True
    if args.action is not None or args.list or args.dry_run:
        return False
    return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


def main() -> int:
    # Optional positionals (action, widget) otherwise get dropped when a
    # flag sits between them, so `add-instance --desktop cinnamon clock`
    # was rejected as an unrecognized argument.
    args = parser().parse_intermixed_args()

    if os.geteuid() == 0 and not args.allow_root and not args.list and args.action not in (
        "status", "update-check", "core-status",
    ):
        err("running as root; everything this installer touches is per-user. "
            "Run it as your own account, or pass --allow-root to override")
        return EXIT_FAILED

    root = payload_root()
    if root is None:
        err("could not locate the bundled payload (payload/manifest.json)")
        return EXIT_UNSUPPORTED
    manifest = load_manifest(root)

    if args.list:
        bundle = manifest.get("bundle", {})
        log("%s version %s" % (bundle.get("name", "bundle"), bundle.get("version", "?")))
        for desktop in DESKTOPS:
            log("\n%s:" % desktop)
            for entry in manifest.get("desktops", {}).get(desktop, []):
                log("  %-24s version %s (%s)"
                    % (entry.get("name"), entry.get("version"), entry_surface(entry)))
        core = load_core_manifest(root)
        if core is not None:
            log("\ncinnamon core:")
            for version, release in core_releases(core).items():
                log("  %-24s version %s (marker %s)"
                    % (version, release.get("version"), release.get("marker")))
        return EXIT_OK

    desktop = detect_desktop(args.desktop)
    if desktop is None:
        err("could not detect the desktop; pass --desktop=%s" % "|".join(DESKTOPS))
        return EXIT_UNSUPPORTED

    if args.action and args.action.startswith("core-"):
        if desktop != "cinnamon":
            err("Cinnamon core actions only apply to the Cinnamon desktop")
            return EXIT_UNSUPPORTED
        core = load_core_manifest(root)
        if core is None:
            err("the bundle has no core-manifest.json")
            return EXIT_UNSUPPORTED
        log("Detected desktop: %s" % desktop)
        log(environment_label(desktop))
        if args.action == "core-status":
            log("")
            print_core_status(core)
            return EXIT_OK
        release = core_release(core, detect_cinnamon_version())
        min_appimage = release.get("minAppImage") if release else None
        current_bundle = bundle_version(manifest)
        if (args.action in ("core-install", "core-update", "core-repair") and
                min_appimage and current_bundle and
                version_newer(str(min_appimage), current_bundle)):
            err("this core needs CurbXlets %s or newer; this bundle is %s"
                % (min_appimage, current_bundle))
            return EXIT_FAILED
        if not confirm(args.action.replace("core-", ""), desktop, args):
            log("Aborted.")
            return EXIT_OK
        log("")
        if args.action in ("core-install", "core-update", "core-repair"):
            passed = core_install(core, None, args.dry_run, package_dir=args.core_dir)
        elif args.action == "core-rollback":
            passed = core_rollback(args.dry_run)
        elif args.action == "core-hold":
            passed = core_hold(args.dry_run)
        else:
            passed = core_unhold(args.dry_run)
        if not passed:
            err("core action failed")
            return EXIT_FAILED
        if args.dry_run:
            ok("Dry run complete, nothing changed")
            return EXIT_OK
        ok("%s complete" % args.action.replace("core-", ""))
        return EXIT_OK

    if want_gui(args):
        code = launch_gui(manifest, desktop, root)
        if code != EXIT_MISSING_TOOL:
            return code
        args.action = "status"

    action = args.action or "install"
    only = list(args.only)
    if args.widget and action in ("install", "uninstall", "status"):
        only.append(args.widget)

    try:
        entries = resolve_entries(manifest, desktop, only or None)
    except ValueError as error:
        err(str(error))
        return EXIT_FAILED

    if not entries and action not in ("update-check", "update"):
        err("the bundle ships nothing for " + desktop)
        return EXIT_UNSUPPORTED

    log("Detected desktop: %s" % desktop)
    log(environment_label(desktop))

    if action == "update-check":
        info = update_status(manifest)
        if info.get("error"):
            err("could not check for updates: " + info["error"])
            return EXIT_FAILED
        if info.get("newer"):
            ok("update available: %s (running %s)" % (info.get("tag"), info.get("local")))
            if info.get("url"):
                log("  " + info["url"])
            return EXIT_OK
        ok("up to date (%s)" % info.get("local"))
        return EXIT_OK

    if action == "update":
        info = update_status(manifest)
        if info.get("error"):
            err("could not check for updates: " + info["error"])
            return EXIT_FAILED
        if not info.get("newer"):
            ok("already on %s" % info.get("local"))
            return EXIT_OK
        success, message = apply_appimage_update(info["url"], args.dry_run)
        if args.dry_run:
            ok("Dry run complete, nothing changed")
            return EXIT_OK
        if not success:
            err(message)
            return EXIT_FAILED
        return EXIT_OK

    if action in ("add-instance", "remove-instance"):
        widget = args.widget
        if not widget:
            err("%s needs a widget alias" % action)
            return EXIT_FAILED
        try:
            chosen = filter_entries(entries, [widget])
        except ValueError as error:
            err(str(error))
            return EXIT_FAILED
        entry = chosen[0]
        if action == "add-instance":
            surface = args.surface or entry_surface(entry)
            if desktop == "cinnamon" and args.workspace is not None:
                ok_flag = cinnamon_add_instance(
                    entry["kind"], entry["uuid"], args.dry_run, workspace=args.workspace)
            else:
                ok_flag = ADD_INSTANCE[desktop](entry, surface, args.dry_run)
        else:
            ok_flag = REMOVE_INSTANCE[desktop](entry, args.dry_run, all_instances=args.all)
        return EXIT_OK if ok_flag else EXIT_FAILED

    needs_confirm = action in ("install", "uninstall")
    if needs_confirm and not confirm(action, desktop, args):
        log("Aborted.")
        return EXIT_OK

    failed = False
    if action == "status":
        log("")
        for entry in entries:
            STATUS[desktop](entry)
        return EXIT_OK

    for entry in entries:
        if action == "install":
            failed = not INSTALLERS[desktop](entry, root, args.dry_run) or failed
        else:
            failed = not UNINSTALLERS[desktop](entry, args.dry_run) or failed

    log("")
    if args.dry_run:
        ok("Dry run complete, nothing changed")
    elif failed:
        err("Completed with failures")
        return EXIT_FAILED
    else:
        ok("%s complete" % action)
    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
