#!/usr/bin/python3
"""Workspace profile management for the Panel Profiles applet settings.

Lists the workspaces announced by the patched Cinnamon core in the
org.cinnamon workspace-ids key, shows how many applets and desklets each
workspace owns, and lists the saved workspace profiles assigned to it.

The widget writes workspace profile JSON files and the org.cinnamon
workspace keys directly. It never talks to the running applet: there is no
bridge, so changes appear the next time the applet or this widget reloads.

This widget needs the Cinnamon workspace profile patch. When workspace-ids
is absent it says so instead of guessing at an unpatched core.

File format and rules live in lib/workspaceProfiles.js. This file is the
settings-process twin of that library and deliberately stays dependency
free apart from Gio, GLib, Gtk and xapp.
"""

import json
import os
import re
import tempfile
import uuid as uuidlib
from datetime import datetime, timezone

import gi
gi.require_version("Gtk", "3.0")
from gi.repository import Gio, GLib, Gtk

from xapp.SettingsWidgets import SettingsWidget, SettingsLabel

SCHEMA_VERSION = 1
WORKSPACE_IDS_KEY = "workspace-ids"
WORKSPACE_APPLETS_KEY = "workspace-applets"
WORKSPACE_DESKLETS_KEY = "workspace-desklets"
ENABLED_APPLETS_KEY = "enabled-applets"
ENABLED_DESKLETS_KEY = "enabled-desklets"
WORKSPACE_NAMES_KEY = "workspace-names"

WORKSPACE_ID_MAX = 128
WORKSPACE_NAME_MAX = 80
PROFILE_NAME_MAX = 80
ZONES = ("left", "center", "right")

UUID_RE = re.compile(r"^[A-Za-z0-9._+@-]+$")
INSTANCE_ID_RE = re.compile(r"^[0-9]+$")
PROFILE_ID_RE = re.compile(r"^[A-Za-z0-9._-]+$")
NUMBER_RE = re.compile(r"^-?[0-9]+$")
PANEL_RE = re.compile(r"^panel([0-9]+)$")
CONFIG_RELATIVE_PATH_RE = re.compile(
    r"^[A-Za-z0-9._+@-]+/[A-Za-z0-9._+@-]+\.json$")

PROFILE_DIR = os.path.join(
    GLib.get_user_config_dir(),
    "cinnamon-panel-profiles",
    "workspace-profiles")


# ----------------------------------------------------------------------
# Small validators and parsers
# ----------------------------------------------------------------------

def _has_control_chars(text):
    for char in text:
        if ord(char) < 32 or ord(char) == 127:
            return True
    return False


def _normalize_workspace_id(value):
    if not isinstance(value, str):
        return None
    trimmed = value.strip()
    if not trimmed or len(trimmed) > WORKSPACE_ID_MAX:
        return None
    if ":" in trimmed or _has_control_chars(trimmed):
        return None
    return trimmed


def _normalize_workspace_name(value):
    if not isinstance(value, str):
        return None
    trimmed = value.strip()
    if not trimmed or len(trimmed) > WORKSPACE_NAME_MAX:
        return None
    if _has_control_chars(trimmed):
        return None
    return trimmed


def _normalize_profile_name(value):
    if not isinstance(value, str):
        return None
    trimmed = value.strip()
    if not trimmed or len(trimmed) > PROFILE_NAME_MAX:
        return None
    if _has_control_chars(trimmed):
        return None
    return trimmed


def _valid_profile_id(value):
    return (isinstance(value, str) and
            PROFILE_ID_RE.fullmatch(value) is not None and
            value not in (".", ".."))


def _normalize_overrides(value):
    if value is None or value == "":
        return None
    if isinstance(value, list):
        if not all(isinstance(item, str) for item in value):
            return None
        text = ":".join(value)
    elif isinstance(value, str):
        text = value
    else:
        return None
    if not text or _has_control_chars(text):
        return None
    return text


def _parse_applet_entry(raw):
    if not isinstance(raw, str):
        return None
    fields = raw.split(":")
    if len(fields) < 6:
        return None
    workspace_id = _normalize_workspace_id(fields[0])
    if workspace_id is None:
        return None
    panel_match = PANEL_RE.fullmatch(fields[1])
    if panel_match is None:
        return None
    if fields[2] not in ZONES:
        return None
    if re.fullmatch(r"[0-9]+", fields[3]) is None:
        return None
    if UUID_RE.fullmatch(fields[4]) is None:
        return None
    if INSTANCE_ID_RE.fullmatch(fields[5]) is None:
        return None
    overrides = ":".join(fields[6:]) if len(fields) > 6 else None
    if overrides is not None and _has_control_chars(overrides):
        return None
    return {
        "workspaceId": workspace_id,
        "panelId": int(panel_match.group(1)),
        "zone": fields[2],
        "order": int(fields[3]),
        "uuid": fields[4],
        "instanceId": fields[5],
        "overrides": overrides if overrides else None,
    }


def _parse_desklet_entry(raw):
    if not isinstance(raw, str):
        return None
    fields = raw.split(":")
    if len(fields) != 5:
        return None
    workspace_id = _normalize_workspace_id(fields[0])
    if workspace_id is None:
        return None
    if UUID_RE.fullmatch(fields[1]) is None:
        return None
    if INSTANCE_ID_RE.fullmatch(fields[2]) is None:
        return None
    if NUMBER_RE.fullmatch(fields[3]) is None:
        return None
    if NUMBER_RE.fullmatch(fields[4]) is None:
        return None
    return {
        "workspaceId": workspace_id,
        "uuid": fields[1],
        "instanceId": fields[2],
        "x": int(fields[3]),
        "y": int(fields[4]),
    }


def _normalize_applet_entry(entry):
    if not isinstance(entry, dict):
        return None
    workspace_id = _normalize_workspace_id(entry.get("workspaceId"))
    if workspace_id is None:
        return None
    panel = entry.get("panelId")
    if isinstance(panel, str) and re.fullmatch(r"[0-9]+", panel):
        panel = int(panel)
    if not isinstance(panel, int) or isinstance(panel, bool) or panel < 0:
        return None
    if entry.get("zone") not in ZONES:
        return None
    order = entry.get("order")
    if isinstance(order, str) and re.fullmatch(r"[0-9]+", order):
        order = int(order)
    if not isinstance(order, int) or isinstance(order, bool) or order < 0:
        return None
    if not isinstance(entry.get("uuid"), str) or \
            UUID_RE.fullmatch(entry["uuid"]) is None:
        return None
    instance_id = entry.get("instanceId")
    if isinstance(instance_id, int) and not isinstance(instance_id, bool):
        instance_id = str(instance_id)
    if not isinstance(instance_id, str) or \
            INSTANCE_ID_RE.fullmatch(instance_id) is None:
        return None
    overrides = _normalize_overrides(entry.get("overrides"))
    raw_overrides = entry.get("overrides")
    empty_override_list = isinstance(raw_overrides, list) and not raw_overrides
    if not empty_override_list and raw_overrides not in (None, "") and \
            overrides is None:
        return None
    return {
        "workspaceId": workspace_id,
        "panelId": panel,
        "zone": entry["zone"],
        "order": order,
        "uuid": entry["uuid"],
        "instanceId": instance_id,
        "overrides": overrides,
    }


def _normalize_desklet_entry(entry):
    if not isinstance(entry, dict):
        return None
    workspace_id = _normalize_workspace_id(entry.get("workspaceId"))
    if workspace_id is None:
        return None
    if not isinstance(entry.get("uuid"), str) or \
            UUID_RE.fullmatch(entry["uuid"]) is None:
        return None
    instance_id = entry.get("instanceId")
    if isinstance(instance_id, int) and not isinstance(instance_id, bool):
        instance_id = str(instance_id)
    if not isinstance(instance_id, str) or \
            INSTANCE_ID_RE.fullmatch(instance_id) is None:
        return None
    x = entry.get("x")
    y = entry.get("y")
    if isinstance(x, str) and NUMBER_RE.fullmatch(x):
        x = int(x)
    if isinstance(y, str) and NUMBER_RE.fullmatch(y):
        y = int(y)
    if not isinstance(x, int) or isinstance(x, bool):
        return None
    if not isinstance(y, int) or isinstance(y, bool):
        return None
    return {
        "workspaceId": workspace_id,
        "uuid": entry["uuid"],
        "instanceId": instance_id,
        "x": x,
        "y": y,
    }


def _normalize_entry(profile_type, entry):
    if profile_type == "applet":
        return _normalize_applet_entry(entry)
    if profile_type == "desklet":
        return _normalize_desklet_entry(entry)
    return None


def _serialize_applet_entry(entry, include_workspace=True):
    entry = _normalize_applet_entry(entry)
    if entry is None:
        return None
    prefix = entry["workspaceId"] + ":" if include_workspace else ""
    text = (prefix + "panel" + str(entry["panelId"]) + ":" +
            entry["zone"] + ":" + str(entry["order"]) + ":" +
            entry["uuid"] + ":" + entry["instanceId"])
    if entry["overrides"] is not None:
        text += ":" + entry["overrides"]
    return text


def _serialize_desklet_entry(entry, include_workspace=True):
    entry = _normalize_desklet_entry(entry)
    if entry is None:
        return None
    prefix = entry["workspaceId"] + ":" if include_workspace else ""
    return (prefix + entry["uuid"] + ":" + entry["instanceId"] + ":" +
            str(entry["x"]) + ":" + str(entry["y"]))


def _serialize_entry(profile_type, entry, include_workspace=True):
    if profile_type == "applet":
        return _serialize_applet_entry(entry, include_workspace)
    if profile_type == "desklet":
        return _serialize_desklet_entry(entry, include_workspace)
    return None


def _normalize_config_entry(config):
    if not isinstance(config, dict):
        return None
    if not isinstance(config.get("uuid"), str) or \
            UUID_RE.fullmatch(config["uuid"]) is None or \
            config["uuid"] in (".", ".."):
        return None
    instance_id = config.get("instanceId", "")
    if instance_id is None:
        instance_id = ""
    if isinstance(instance_id, int) and not isinstance(instance_id, bool):
        instance_id = str(instance_id)
    if not isinstance(instance_id, str):
        return None
    if instance_id and INSTANCE_ID_RE.fullmatch(instance_id) is None:
        return None
    relative_path = config.get("relativePath")
    content = config.get("content")
    if not isinstance(relative_path, str) or \
            CONFIG_RELATIVE_PATH_RE.fullmatch(relative_path) is None or \
            _has_control_chars(relative_path):
        return None
    parts = relative_path.split("/")
    expected_instance = instance_id + ".json" if instance_id else ""
    if parts[0] != config["uuid"] or \
            parts[1] not in (config["uuid"] + ".json", expected_instance):
        return None
    if not isinstance(content, str):
        return None
    result = {
        "uuid": config["uuid"],
        "instanceId": instance_id,
        "relativePath": relative_path,
        "content": content,
    }
    sha256 = config.get("sha256")
    if sha256 not in (None, ""):
        if not isinstance(sha256, str) or \
                re.fullmatch(r"[0-9a-f]{64}", sha256) is None:
            return None
        result["sha256"] = sha256
    return result


def _valid_profile(profile, profile_id):
    if not isinstance(profile, dict):
        return False
    if profile.get("schemaVersion") != SCHEMA_VERSION:
        return False
    profile_type = profile.get("type")
    if profile_type not in ("applet", "desklet"):
        return False
    if profile.get("id") != profile_id or not _valid_profile_id(profile_id):
        return False
    if _normalize_profile_name(profile.get("name")) is None:
        return False
    workspace_id = _normalize_workspace_id(profile.get("workspaceId"))
    if workspace_id is None:
        return False
    entries = profile.get("entries")
    if not isinstance(entries, list):
        return False
    for entry in entries:
        normalized = _normalize_entry(profile_type, entry)
        if normalized is None or normalized["workspaceId"] != workspace_id:
            return False
    configs = profile.get("configs")
    if not isinstance(configs, list):
        return False
    for config in configs:
        if _normalize_config_entry(config) is None:
            return False
    for field in ("createdAt", "updatedAt"):
        if not isinstance(profile.get(field), str) or not profile[field]:
            return False
    return True


# ----------------------------------------------------------------------
# Settings and file helpers
# ----------------------------------------------------------------------

def _schema_has_key(settings, key):
    """GLib aborts the process on a missing key, so probe the schema first."""
    if settings is None:
        return False
    try:
        schema = settings.props.settings_schema
        if schema is not None:
            return bool(schema.has_key(key))
    except Exception:
        pass
    try:
        return key in list(settings.list_keys())
    except Exception:
        return False


def _read_strv(settings, key):
    if settings is None or not _schema_has_key(settings, key):
        return None
    try:
        value = settings.get_value(key)
    except Exception:
        return None
    try:
        if value.get_type_string() != "as":
            return None
        return list(value.get_strv())
    except Exception:
        return None


def _write_strv(settings, key, values):
    if not _schema_has_key(settings, key):
        raise RuntimeError(key + " is not installed")
    settings.set_value(key, GLib.Variant("as", list(values)))


def _read_json(path):
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            return json.load(handle)
    except Exception:
        return None


def _atomic_write_json(path, obj):
    """Temp sibling, 0600, atomic replace. Mirrors profilesManagerWidget."""
    directory = os.path.dirname(path)
    os.makedirs(directory, mode=0o700, exist_ok=True)
    try:
        os.chmod(directory, 0o700)
    except OSError:
        pass
    fd, tmp = tempfile.mkstemp(dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(obj, handle, indent=2)
            handle.write("\n")
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _now_iso():
    return datetime.now(timezone.utc).astimezone().isoformat(
        timespec="seconds")


def _scan_profiles():
    profiles = []
    try:
        names = os.listdir(PROFILE_DIR)
    except OSError:
        return profiles
    for name in names:
        if not name.endswith(".json"):
            continue
        profile_id = name[:-5]
        if not _valid_profile_id(profile_id):
            continue
        profile = _read_json(os.path.join(PROFILE_DIR, name))
        if _valid_profile(profile, profile_id):
            profiles.append(profile)
    profiles.sort(key=lambda profile: (
        profile.get("workspaceId", ""),
        profile.get("type", ""),
        profile.get("name", "")))
    return profiles


def _list_workspaces(settings, workspace_names_settings):
    ids = _read_strv(settings, WORKSPACE_IDS_KEY)
    if ids is None:
        return None
    names = _read_strv(workspace_names_settings, WORKSPACE_NAMES_KEY) or []
    workspaces = []
    for index, raw_id in enumerate(ids):
        workspace_id = _normalize_workspace_id(raw_id)
        if workspace_id is None:
            continue
        name = ""
        if index < len(names):
            normalized = _normalize_workspace_name(names[index])
            if normalized is not None:
                name = normalized
        if not name:
            name = workspace_id
        workspaces.append({
            "index": index,
            "id": workspace_id,
            "name": name,
        })
    return workspaces


def _entries_for(rows, workspace_id, profile_type):
    entries = []
    parser = (_parse_applet_entry if profile_type == "applet"
              else _parse_desklet_entry)
    for raw in rows or []:
        entry = parser(raw)
        if entry is not None and entry["workspaceId"] == workspace_id:
            entries.append(entry)
    return entries


def _replace_workspace_entries(settings, profile_type, workspace_id, entries):
    """Replace one workspace's rows, preserving every other workspace."""
    key = (WORKSPACE_APPLETS_KEY if profile_type == "applet"
           else WORKSPACE_DESKLETS_KEY)
    mirror_key = (ENABLED_APPLETS_KEY if profile_type == "applet"
                  else ENABLED_DESKLETS_KEY)
    rows = _read_strv(settings, key)
    if rows is None:
        raise RuntimeError(key + " is not installed")

    parser = (_parse_applet_entry if profile_type == "applet"
              else _parse_desklet_entry)
    kept = []
    for raw in rows:
        parsed = parser(raw)
        if parsed is None or parsed["workspaceId"] != workspace_id:
            kept.append(raw)

    add = []
    for entry in entries:
        serialized = _serialize_entry(profile_type, entry)
        if serialized is None:
            raise RuntimeError("profile contains an invalid entry")
        add.append(serialized)
    _write_strv(settings, key, kept + add)

    # The first workspace stays mirrored in the enabled lists.
    ids = _read_strv(settings, WORKSPACE_IDS_KEY) or []
    first_id = _normalize_workspace_id(ids[0]) if ids else None
    if first_id == workspace_id:
        mirror = []
        for entry in entries:
            serialized = _serialize_entry(profile_type, entry,
                                          include_workspace=False)
            if serialized is None:
                raise RuntimeError("profile contains an invalid entry")
            mirror.append(serialized)
        _write_strv(settings, mirror_key, mirror)

    return len(entries)


# ----------------------------------------------------------------------
# Widget
# ----------------------------------------------------------------------

class WorkspaceProfilesWidget(SettingsWidget):
    bind_dir = None

    def __init__(self, info, key, settings):
        super(WorkspaceProfilesWidget, self).__init__()
        self.set_orientation(Gtk.Orientation.VERTICAL)
        self.set_spacing(8)
        self.fill_row()

        self.settings = settings
        self.key = key
        self._cinnamon = None
        try:
            self._cinnamon = Gio.Settings.new("org.cinnamon")
        except Exception:
            self._cinnamon = None
        self._workspace_names = None
        try:
            self._workspace_names = Gio.Settings.new(
                "org.cinnamon.desktop.wm.preferences")
        except Exception:
            self._workspace_names = None
        self._profiles = []
        self._loading = False

        if info.get("description"):
            self.pack_start(SettingsLabel(info["description"]),
                            False, False, 0)

        self._support_label = Gtk.Label(xalign=0)
        self._support_label.set_line_wrap(True)
        self._support_label.get_style_context().add_class("dim-label")
        self.pack_start(self._support_label, False, False, 0)

        self._body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.pack_start(self._body, True, True, 0)

        self.store = Gtk.ListStore(str, str, str, str, str)
        self.tree = Gtk.TreeView(model=self.store)
        columns = (
            ("Workspace", 0),
            ("ID", 1),
            ("Applets", 2),
            ("Desklets", 3),
            ("Profiles", 4),
        )
        for title, column in columns:
            renderer = Gtk.CellRendererText()
            view = Gtk.TreeViewColumn(title, renderer, text=column)
            view.set_resizable(True)
            self.tree.append_column(view)
        self.tree.get_selection().connect(
            "changed", self._on_selection_changed)

        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        scroll.set_min_content_height(160)
        scroll.set_shadow_type(Gtk.ShadowType.IN)
        scroll.add(self.tree)
        self._body.pack_start(scroll, True, True, 0)

        profile_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        profile_row.pack_start(Gtk.Label(label="Profile", xalign=0),
                               False, False, 0)
        self.profile_combo = Gtk.ComboBoxText()
        self.profile_combo.connect("changed", self._on_profile_changed)
        profile_row.pack_start(self.profile_combo, True, True, 0)
        self._body.pack_start(profile_row, False, False, 0)

        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.capture_applets_button = Gtk.Button.new_with_label(
            "Capture applets")
        self.capture_desklets_button = Gtk.Button.new_with_label(
            "Capture desklets")
        self.apply_button = Gtk.Button.new_with_label("Apply")
        self.clear_button = Gtk.Button.new_with_label("Clear")
        self.refresh_button = Gtk.Button.new_with_label("Refresh")

        self.capture_applets_button.connect(
            "clicked", lambda *args: self._capture("applet"))
        self.capture_desklets_button.connect(
            "clicked", lambda *args: self._capture("desklet"))
        self.apply_button.connect("clicked", lambda *args: self._apply())
        self.clear_button.connect("clicked", lambda *args: self._clear())
        self.refresh_button.connect("clicked", lambda *args: self._reload())

        for button in (self.capture_applets_button,
                       self.capture_desklets_button,
                       self.apply_button,
                       self.clear_button,
                       self.refresh_button):
            buttons.pack_start(button, False, False, 0)
        self._body.pack_start(buttons, False, False, 0)

        self.status_label = Gtk.Label(xalign=0)
        self.status_label.set_line_wrap(True)
        self.status_label.get_style_context().add_class("dim-label")
        self._body.pack_start(self.status_label, False, False, 0)

        hint = Gtk.Label(xalign=0)
        hint.set_text("Apply replaces only the selected workspace's entries. "
                      "Clear removes those entries but keeps saved profiles. "
                      "The first workspace stays mirrored in the Cinnamon "
                      "enabled lists.")
        hint.set_line_wrap(True)
        hint.get_style_context().add_class("dim-label")
        self._body.pack_start(hint, False, False, 0)

        if info.get("tooltip"):
            self.set_tooltip_text(info["tooltip"])

        self._reload()

    # ------------------------------------------------------------------

    def _selected_workspace(self):
        model, tree_iter = self.tree.get_selection().get_selected()
        if tree_iter is None:
            return None
        return model.get_value(tree_iter, 1)

    def _workspace_name(self, workspace_id):
        model = self.store
        tree_iter = model.get_iter_first()
        while tree_iter is not None:
            if model.get_value(tree_iter, 1) == workspace_id:
                return model.get_value(tree_iter, 0)
            tree_iter = model.iter_next(tree_iter)
        return workspace_id

    def _selected_profile_id(self):
        profile_id = self.profile_combo.get_active_id()
        return profile_id if profile_id else None

    def _profiles_for(self, workspace_id):
        return [profile for profile in self._profiles
                if profile.get("workspaceId") == workspace_id]

    def _set_status(self, text):
        self.status_label.set_text(text)

    def _reload(self):
        self._loading = True
        try:
            self._profiles = _scan_profiles()
            selected = self._selected_workspace()
            workspaces = _list_workspaces(self._cinnamon,
                                          self._workspace_names)
            if workspaces is None:
                self._support_label.set_text(
                    "Cinnamon workspace profile support is not installed")
                self._support_label.show()
                self._body.hide()
                return
            if not workspaces:
                self._support_label.set_text("No workspaces are defined.")
                self._support_label.show()
                self._body.hide()
                return

            self._support_label.hide()
            self._body.show()

            applet_rows = _read_strv(self._cinnamon,
                                     WORKSPACE_APPLETS_KEY) or []
            desklet_rows = _read_strv(self._cinnamon,
                                      WORKSPACE_DESKLETS_KEY) or []
            names_by_workspace = {}
            for profile in self._profiles:
                names_by_workspace.setdefault(
                    profile.get("workspaceId"), []).append(
                        profile.get("name"))

            self.store.clear()
            for workspace in workspaces:
                workspace_id = workspace["id"]
                applets = len(_entries_for(applet_rows, workspace_id,
                                           "applet"))
                desklets = len(_entries_for(desklet_rows, workspace_id,
                                            "desklet"))
                names = names_by_workspace.get(workspace_id, [])
                names.sort()
                self.store.append((
                    workspace["name"],
                    workspace_id,
                    str(applets),
                    str(desklets),
                    ", ".join(names) if names else "None",
                ))

            selection = self.tree.get_selection()
            target = None
            tree_iter = self.store.get_iter_first()
            while tree_iter is not None:
                if self.store.get_value(tree_iter, 1) == selected:
                    target = tree_iter
                    break
                tree_iter = self.store.iter_next(tree_iter)
            if target is None and self.store.get_iter_first() is not None:
                target = self.store.get_iter_first()
            if target is not None:
                selection.select_iter(target)
            self._fill_profile_combo()
            self._update_buttons()
        finally:
            self._loading = False
        self._update_buttons()

    def _on_selection_changed(self, *args):
        if self._loading:
            return
        self._fill_profile_combo()
        self._update_buttons()

    def _on_profile_changed(self, *args):
        if self._loading:
            return
        self._update_buttons()

    def _fill_profile_combo(self):
        previous = self._selected_profile_id()
        self.profile_combo.remove_all()
        workspace_id = self._selected_workspace()
        if workspace_id is None:
            self.profile_combo.append("", "No workspace selected")
            self.profile_combo.set_active(0)
            return
        profiles = self._profiles_for(workspace_id)
        if not profiles:
            self.profile_combo.append("", "No saved profiles")
            self.profile_combo.set_active(0)
            return
        for profile in profiles:
            label = profile["name"] + " (" + profile["type"] + ")"
            self.profile_combo.append(profile["id"], label)
        if previous:
            self.profile_combo.set_active_id(previous)
        if self.profile_combo.get_active_id() is None:
            self.profile_combo.set_active(0)

    def _update_buttons(self):
        workspace_id = self._selected_workspace()
        has_workspace = workspace_id is not None
        has_applet_key = _read_strv(
            self._cinnamon, WORKSPACE_APPLETS_KEY) is not None
        has_desklet_key = _read_strv(
            self._cinnamon, WORKSPACE_DESKLETS_KEY) is not None
        self.capture_applets_button.set_sensitive(
            has_workspace and has_applet_key)
        self.capture_desklets_button.set_sensitive(
            has_workspace and has_desklet_key)
        self.apply_button.set_sensitive(
            has_workspace and self._selected_profile_id() is not None)
        self.clear_button.set_sensitive(has_workspace)
        self.profile_combo.set_sensitive(
            has_workspace and bool(self._profiles_for(workspace_id or "")))

    # ------------------------------------------------------------------

    def _prompt_name(self, title, default_name):
        while True:
            dialog = Gtk.Dialog(
                transient_for=self.get_toplevel(),
                modal=True)
            dialog.set_title(title)
            dialog.add_buttons(
                Gtk.STOCK_CANCEL, Gtk.ResponseType.CANCEL,
                Gtk.STOCK_OK, Gtk.ResponseType.OK)
            dialog.set_default_response(Gtk.ResponseType.OK)
            entry = Gtk.Entry()
            entry.set_text(default_name)
            entry.set_activates_default(True)
            dialog.get_content_area().add(entry)
            dialog.show_all()
            response = dialog.run()
            text = entry.get_text().strip()
            dialog.destroy()
            if response != Gtk.ResponseType.OK:
                return None
            name = _normalize_profile_name(text)
            if name is not None:
                return name
            self._error_dialog(
                "Profile names must be 1 to " + str(PROFILE_NAME_MAX) +
                " characters.")

    def _confirm(self, title, text, action):
        dialog = Gtk.MessageDialog(
            transient_for=self.get_toplevel(),
            modal=True,
            message_type=Gtk.MessageType.QUESTION,
            buttons=Gtk.ButtonsType.NONE,
            text=text)
        dialog.set_title(title)
        dialog.add_button("Cancel", Gtk.ResponseType.CANCEL)
        dialog.add_button(action, Gtk.ResponseType.OK)
        dialog.set_default_response(Gtk.ResponseType.CANCEL)
        response = dialog.run()
        dialog.destroy()
        return response == Gtk.ResponseType.OK

    def _error_dialog(self, message):
        dialog = Gtk.MessageDialog(
            transient_for=self.get_toplevel(),
            modal=True,
            message_type=Gtk.MessageType.ERROR,
            buttons=Gtk.ButtonsType.CLOSE,
            text=message)
        dialog.run()
        dialog.destroy()

    # ------------------------------------------------------------------

    def _capture(self, profile_type):
        workspace_id = self._selected_workspace()
        if workspace_id is None:
            return
        key = (WORKSPACE_APPLETS_KEY if profile_type == "applet"
               else WORKSPACE_DESKLETS_KEY)
        rows = _read_strv(self._cinnamon, key)
        if rows is None:
            self._set_status(key + " is not installed")
            return

        entries = _entries_for(rows, workspace_id, profile_type)
        workspace_name = self._workspace_name(workspace_id)
        default_name = ("Workspace " + workspace_name +
                        (" applets" if profile_type == "applet"
                         else " desklets"))
        title = ("Capture workspace applets" if profile_type == "applet"
                 else "Capture workspace desklets")
        name = self._prompt_name(title, default_name)
        if name is None:
            return

        existing = None
        for profile in self._profiles:
            if (profile.get("workspaceId") == workspace_id and
                    profile.get("type") == profile_type and
                    profile.get("name") == name):
                existing = profile
                break

        now = _now_iso()
        profile = {
            "schemaVersion": SCHEMA_VERSION,
            "type": profile_type,
            "id": existing["id"] if existing else str(uuidlib.uuid4()),
            "name": name,
            "workspaceId": workspace_id,
            "entries": entries,
            "configs": existing.get("configs", []) if existing else [],
            "createdAt": existing.get("createdAt", now) if existing else now,
            "updatedAt": now,
        }
        try:
            _atomic_write_json(
                os.path.join(PROFILE_DIR, profile["id"] + ".json"), profile)
        except Exception as error:
            self._error_dialog("Could not save the workspace profile: " +
                               str(error))
            return

        self._reload()
        self._set_status(
            "Captured " + str(len(entries)) +
            (" applets" if profile_type == "applet" else " desklets") +
            " into " + name + ".")

    def _apply(self):
        profile_id = self._selected_profile_id()
        workspace_id = self._selected_workspace()
        if profile_id is None or workspace_id is None:
            return
        profile = None
        for candidate in self._profiles:
            if candidate.get("id") == profile_id:
                profile = candidate
                break
        if profile is None:
            self._error_dialog("The selected profile could not be loaded.")
            return
        if profile.get("workspaceId") != workspace_id:
            self._error_dialog(
                "The selected profile belongs to another workspace.")
            return
        try:
            count = _replace_workspace_entries(
                self._cinnamon, profile["type"], workspace_id,
                profile.get("entries", []))
        except Exception as error:
            self._error_dialog("Could not apply the workspace profile: " +
                               str(error))
            return
        self._reload()
        self._set_status(
            "Applied " + profile["name"] + " to " +
            self._workspace_name(workspace_id) + " (" + str(count) +
            " entries).")

    def _clear(self):
        workspace_id = self._selected_workspace()
        if workspace_id is None:
            return
        workspace_name = self._workspace_name(workspace_id)
        if not self._confirm(
                "Clear workspace",
                "Remove the applet and desklet entries for " +
                workspace_name + "? Saved profile files are kept.",
                "Clear"):
            return
        errors = []
        for profile_type in ("applet", "desklet"):
            key = (WORKSPACE_APPLETS_KEY if profile_type == "applet"
                   else WORKSPACE_DESKLETS_KEY)
            if _read_strv(self._cinnamon, key) is None:
                continue
            try:
                _replace_workspace_entries(
                    self._cinnamon, profile_type, workspace_id, [])
            except Exception as error:
                errors.append(str(error))
        self._reload()
        if errors:
            self._error_dialog("Could not clear every workspace entry:\n" +
                               "\n".join(errors))
        else:
            self._set_status("Cleared the entries for " +
                             workspace_name + ".")
