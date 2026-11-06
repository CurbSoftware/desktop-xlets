/* Panel Profiles workspace profile layer.
 *
 * Standalone support for the patched Cinnamon workspace plan. The core patch
 * adds three org.cinnamon keys:
 *
 *   workspace-ids:     as, one stable id per workspace
 *   workspace-applets: as, workspaceId:panelN:zone:order:uuid:instanceId[:overrides]
 *   workspace-desklets: as, workspaceId:uuid:instanceId:x:y
 *
 * The first workspace stays mirrored in enabled-applets and enabled-desklets.
 * This module never writes the mirror for any other workspace.
 *
 * A workspace profile is a small JSON document:
 *
 *   {
 *     "schemaVersion": 1,
 *     "type": "applet" | "desklet",
 *     "id": "profile file stem",
 *     "name": "Display name",
 *     "workspaceId": "stable workspace id",
 *     "entries": [ parsed entry objects ],
 *     "configs": [ applet/desklet config snapshots ],
 *     "createdAt": "2026-01-01T00:00:00+00:00",
 *     "updatedAt": "2026-01-01T00:00:00+00:00"
 *   }
 *
 * Files live under
 * ~/.config/cinnamon-panel-profiles/workspace-profiles/<id>.json.
 *
 * Everything here is pure except the file helpers and the lazy default
 * settings provider. Settings, logging, the clock, id generation and file IO
 * are all injectable so the dev-tools suite can run headless.
 *
 * No St/Clutter imports and no require() calls: loadable via
 * imports.searchPath like the rest of lib/.
 *
 * Copyright (C) 2026 curbsoftware
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

const GLib = imports.gi.GLib;
const Gio = imports.gi.Gio;
const ByteArray = imports.byteArray;

/* ------------------------------------------------------------------ *
 * Constants
 * ------------------------------------------------------------------ */

var SCHEMA_VERSION = 1;
var TYPE_APPLET = "applet";
var TYPE_DESKLET = "desklet";

var WORKSPACE_IDS_KEY = "workspace-ids";
var WORKSPACE_APPLETS_KEY = "workspace-applets";
var WORKSPACE_DESKLETS_KEY = "workspace-desklets";
var ENABLED_APPLETS_KEY = "enabled-applets";
var ENABLED_DESKLETS_KEY = "enabled-desklets";
var WORKSPACE_NAMES_KEY = "workspace-names";

var WORKSPACE_PROFILES_SUBDIR = "workspace-profiles";
var WORKSPACE_ID_MAX = 128;
var WORKSPACE_NAME_MAX = 80;
var PROFILE_NAME_MAX = 80;

var ZONES = ["left", "center", "right"];

var UUID_RE = /^[A-Za-z0-9._+@-]+$/;
var INSTANCE_ID_RE = /^[0-9]+$/;
var PROFILE_ID_RE = /^[A-Za-z0-9._-]+$/;
var SHA256_RE = /^[0-9a-f]{64}$/;
var CONFIG_RELATIVE_PATH_RE = /^[A-Za-z0-9._+@-]+\/[A-Za-z0-9._+@-]+\.json$/;

/* ------------------------------------------------------------------ *
 * Dependency seam
 * ------------------------------------------------------------------ */

let _deps = null;
let _defaultSettings = null;
let _defaultWorkspaceNamesSettings = null;
let _defaultFileOps = null;

/**
 * setDependencies:
 * @deps (object): optional { settingsProvider, workspaceNamesProvider,
 *   logger, fileOps, workspaceProfilesDir, now, newId }.
 *
 * settingsProvider and workspaceNamesProvider need get_value(), and the
 * settings provider also needs set_value() for apply. fileOps needs
 * ensureDir(), readText(), writeTextAtomic(), deleteFile() and listFiles().
 * now() returns an ISO timestamp string. newId() returns a profile id.
 * Unknown keys are ignored.
 */
function setDependencies(deps) {
    try {
        _deps = (deps && typeof deps === "object") ? deps : null;
    } catch (ignored) {
        _deps = null;
    }
}

/**
 * resetDependencies:
 *
 * Restores every default. Test teardown helper.
 */
function resetDependencies() {
    _deps = null;
    _defaultSettings = null;
    _defaultWorkspaceNamesSettings = null;
    _defaultFileOps = null;
}

function _log(level, msg) {
    try {
        const logger = _deps && _deps.logger;
        if (logger && typeof logger[level] === "function")
            logger[level](msg);
    } catch (ignored) {
        /* logging must never take the caller down */
    }
}

function _settings(provider) {
    if (provider)
        return provider;
    if (_deps && _deps.settingsProvider)
        return _deps.settingsProvider;
    if (!_defaultSettings)
        _defaultSettings = new Gio.Settings({ schema_id: "org.cinnamon" });
    return _defaultSettings;
}

function _workspaceNamesSettings(provider) {
    if (provider)
        return provider;
    if (_deps && _deps.workspaceNamesProvider)
        return _deps.workspaceNamesProvider;
    if (!_defaultWorkspaceNamesSettings) {
        _defaultWorkspaceNamesSettings = new Gio.Settings({
            schema_id: "org.cinnamon.desktop.wm.preferences"
        });
    }
    return _defaultWorkspaceNamesSettings;
}

function _nowIso() {
    try {
        if (_deps && typeof _deps.now === "function")
            return String(_deps.now());
        return GLib.DateTime.new_now_local().format("%Y-%m-%dT%H:%M:%S%:z");
    } catch (e) {
        return "";
    }
}

function _newId() {
    try {
        if (_deps && typeof _deps.newId === "function") {
            const id = _deps.newId();
            return _validProfileId(id) ? id : "";
        }
        return GLib.uuid_string_random();
    } catch (e) {
        _log("warn", "newId failed: " + e);
        return "";
    }
}

/* ------------------------------------------------------------------ *
 * Workspace ids and names
 * ------------------------------------------------------------------ */

function _hasControlChars(value) {
    return /[\x00-\x1f\x7f]/.test(value);
}

function _normalizeLabel(value, maxLength) {
    try {
        if (typeof value !== "string")
            return null;
        const trimmed = value.trim();
        if (trimmed.length === 0 || trimmed.length > maxLength)
            return null;
        if (_hasControlChars(trimmed))
            return null;
        return trimmed;
    } catch (e) {
        return null;
    }
}

/**
 * normalizeWorkspaceId:
 * @value: candidate workspace id.
 *
 * Returns (string|null): trimmed id, or null when it is not a string, empty,
 * too long, contains a colon (the entry separator), or contains control
 * characters.
 */
function normalizeWorkspaceId(value) {
    try {
        if (typeof value !== "string")
            return null;
        const trimmed = value.trim();
        if (trimmed.length === 0 || trimmed.length > WORKSPACE_ID_MAX)
            return null;
        if (trimmed.indexOf(":") !== -1 || _hasControlChars(trimmed))
            return null;
        return trimmed;
    } catch (e) {
        return null;
    }
}

/**
 * validateWorkspaceId:
 * @value: candidate workspace id.
 *
 * Returns (object): {ok, id, error}. id is null on failure.
 */
function validateWorkspaceId(value) {
    const id = normalizeWorkspaceId(value);
    if (id !== null)
        return { ok: true, id: id, error: null };
    if (typeof value !== "string")
        return { ok: false, id: null, error: "workspace id is not a string" };
    if (value.trim().length === 0)
        return { ok: false, id: null, error: "workspace id is empty" };
    if (value.trim().length > WORKSPACE_ID_MAX)
        return { ok: false, id: null,
            error: "workspace id is longer than " + WORKSPACE_ID_MAX + " characters" };
    if (value.indexOf(":") !== -1)
        return { ok: false, id: null, error: "workspace id contains a colon" };
    return { ok: false, id: null, error: "workspace id contains control characters" };
}

/**
 * normalizeWorkspaceName:
 * @value: candidate display name.
 *
 * Returns (string|null): trimmed name, or null when empty, too long, or
 * containing control characters. Colons are allowed in names; only ids use
 * the colon as a separator.
 */
function normalizeWorkspaceName(value) {
    return _normalizeLabel(value, WORKSPACE_NAME_MAX);
}

/**
 * validateWorkspaceName:
 * @value: candidate display name.
 *
 * Returns (object): {ok, name, error}. name is null on failure.
 */
function validateWorkspaceName(value) {
    const name = normalizeWorkspaceName(value);
    if (name !== null)
        return { ok: true, name: name, error: null };
    if (typeof value !== "string")
        return { ok: false, name: null, error: "workspace name is not a string" };
    if (value.trim().length === 0)
        return { ok: false, name: null, error: "workspace name is empty" };
    if (value.trim().length > WORKSPACE_NAME_MAX)
        return { ok: false, name: null,
            error: "workspace name is longer than " + WORKSPACE_NAME_MAX + " characters" };
    return { ok: false, name: null, error: "workspace name contains control characters" };
}

function normalizeProfileName(value) {
    return _normalizeLabel(value, PROFILE_NAME_MAX);
}

function _validProfileId(id) {
    return typeof id === "string" && PROFILE_ID_RE.test(id) &&
        id !== "." && id !== "..";
}

function _normalizeType(type) {
    if (type === TYPE_APPLET || type === "applets")
        return TYPE_APPLET;
    if (type === TYPE_DESKLET || type === "desklets")
        return TYPE_DESKLET;
    return null;
}

/* ------------------------------------------------------------------ *
 * Small value helpers
 * ------------------------------------------------------------------ */

function _toInteger(value, minimum) {
    let number = null;
    if (typeof value === "number") {
        number = value;
    } else if (typeof value === "string" && /^-?[0-9]+$/.test(value)) {
        number = parseInt(value, 10);
    }
    if (!Number.isFinite(number) || Math.floor(number) !== number)
        return null;
    if (minimum !== undefined && number < minimum)
        return null;
    return number;
}

function _normalizeOverrides(value) {
    try {
        if (value === undefined || value === null || value === "")
            return null;
        let text = null;
        if (Array.isArray(value)) {
            for (let i = 0; i < value.length; i++) {
                if (typeof value[i] !== "string")
                    return null;
            }
            text = value.join(":");
        } else if (typeof value === "string") {
            text = value;
        } else {
            return null;
        }
        if (text.length === 0 || _hasControlChars(text))
            return null;
        return text;
    } catch (e) {
        return null;
    }
}

/* ------------------------------------------------------------------ *
 * Entry parsing and serialization
 * ------------------------------------------------------------------ */

function _parseAppletEntry(raw) {
    try {
        if (typeof raw !== "string")
            return { ok: false, entry: null, error: "entry is not a string" };
        const fields = raw.split(":");
        if (fields.length < 6) {
            return { ok: false, entry: null,
                error: "expected workspaceId:panelN:zone:order:uuid:instanceId" };
        }
        const workspace = validateWorkspaceId(fields[0]);
        if (!workspace.ok)
            return { ok: false, entry: null, error: workspace.error };

        const panelMatch = /^panel([0-9]+)$/.exec(fields[1]);
        if (!panelMatch) {
            return { ok: false, entry: null,
                error: "panel field must be panelN" };
        }
        const panelId = parseInt(panelMatch[1], 10);
        if (!Number.isFinite(panelId) || panelId < 0)
            return { ok: false, entry: null, error: "panel id is invalid" };
        if (ZONES.indexOf(fields[2]) === -1)
            return { ok: false, entry: null, error: "zone is not left, center or right" };
        if (!/^[0-9]+$/.test(fields[3]))
            return { ok: false, entry: null, error: "order is not a non-negative integer" };
        const order = parseInt(fields[3], 10);
        if (!Number.isFinite(order))
            return { ok: false, entry: null, error: "order is not a number" };
        if (!UUID_RE.test(fields[4]))
            return { ok: false, entry: null, error: "uuid is empty or invalid" };
        if (!INSTANCE_ID_RE.test(fields[5]))
            return { ok: false, entry: null, error: "instance id is not numeric" };

        const overrides = fields.length > 6 ? fields.slice(6).join(":") : null;
        if (overrides !== null && _hasControlChars(overrides))
            return { ok: false, entry: null, error: "overrides contain control characters" };

        return {
            ok: true,
            entry: {
                workspaceId: workspace.id,
                panelId: panelId,
                zone: fields[2],
                order: order,
                uuid: fields[4],
                instanceId: fields[5],
                overrides: (overrides === "" ? null : overrides)
            },
            error: null
        };
    } catch (e) {
        return { ok: false, entry: null, error: String(e) };
    }
}

function _parseDeskletEntry(raw) {
    try {
        if (typeof raw !== "string")
            return { ok: false, entry: null, error: "entry is not a string" };
        const fields = raw.split(":");
        if (fields.length !== 5) {
            return { ok: false, entry: null,
                error: "expected workspaceId:uuid:instanceId:x:y" };
        }
        const workspace = validateWorkspaceId(fields[0]);
        if (!workspace.ok)
            return { ok: false, entry: null, error: workspace.error };
        if (!UUID_RE.test(fields[1]))
            return { ok: false, entry: null, error: "uuid is empty or invalid" };
        if (!INSTANCE_ID_RE.test(fields[2]))
            return { ok: false, entry: null, error: "instance id is not numeric" };
        const x = _toInteger(fields[3]);
        const y = _toInteger(fields[4]);
        if (x === null || y === null)
            return { ok: false, entry: null, error: "x and y must be integers" };
        return {
            ok: true,
            entry: {
                workspaceId: workspace.id,
                uuid: fields[1],
                instanceId: fields[2],
                x: x,
                y: y
            },
            error: null
        };
    } catch (e) {
        return { ok: false, entry: null, error: String(e) };
    }
}

/**
 * parseWorkspaceAppletEntry:
 * @raw (string): one workspace-applets entry.
 *
 * Returns (object): {ok, entry, error}. entry is null on failure.
 */
function parseWorkspaceAppletEntry(raw) {
    return _parseAppletEntry(raw);
}

/**
 * parseWorkspaceDeskletEntry:
 * @raw (string): one workspace-desklets entry.
 *
 * Returns (object): {ok, entry, error}. entry is null on failure.
 */
function parseWorkspaceDeskletEntry(raw) {
    return _parseDeskletEntry(raw);
}

function normalizeWorkspaceAppletEntry(entry) {
    try {
        if (!entry || typeof entry !== "object" || Array.isArray(entry))
            return null;
        const workspace = validateWorkspaceId(entry.workspaceId);
        if (!workspace.ok)
            return null;
        const panelId = _toInteger(entry.panelId, 0);
        if (panelId === null || ZONES.indexOf(entry.zone) === -1)
            return null;
        const order = _toInteger(entry.order, 0);
        if (order === null)
            return null;
        if (typeof entry.uuid !== "string" || !UUID_RE.test(entry.uuid))
            return null;
        let instanceId = entry.instanceId;
        if (typeof instanceId === "number")
            instanceId = String(instanceId);
        if (typeof instanceId !== "string" || !INSTANCE_ID_RE.test(instanceId))
            return null;
        const overrides = _normalizeOverrides(entry.overrides);
        const emptyOverrideList = Array.isArray(entry.overrides) &&
            entry.overrides.length === 0;
        if (!emptyOverrideList && entry.overrides !== undefined &&
                entry.overrides !== null && entry.overrides !== "" &&
                overrides === null)
            return null;
        return {
            workspaceId: workspace.id,
            panelId: panelId,
            zone: entry.zone,
            order: order,
            uuid: entry.uuid,
            instanceId: instanceId,
            overrides: overrides
        };
    } catch (e) {
        return null;
    }
}

function normalizeWorkspaceDeskletEntry(entry) {
    try {
        if (!entry || typeof entry !== "object" || Array.isArray(entry))
            return null;
        const workspace = validateWorkspaceId(entry.workspaceId);
        if (!workspace.ok)
            return null;
        if (typeof entry.uuid !== "string" || !UUID_RE.test(entry.uuid))
            return null;
        let instanceId = entry.instanceId;
        if (typeof instanceId === "number")
            instanceId = String(instanceId);
        if (typeof instanceId !== "string" || !INSTANCE_ID_RE.test(instanceId))
            return null;
        const x = _toInteger(entry.x);
        const y = _toInteger(entry.y);
        if (x === null || y === null)
            return null;
        return {
            workspaceId: workspace.id,
            uuid: entry.uuid,
            instanceId: instanceId,
            x: x,
            y: y
        };
    } catch (e) {
        return null;
    }
}

/**
 * serializeWorkspaceAppletEntry:
 * @entry (object): structured applet entry.
 *
 * Returns (string|null): the workspace-applets form, or null when the entry
 * is invalid.
 */
function serializeWorkspaceAppletEntry(entry) {
    const normalized = normalizeWorkspaceAppletEntry(entry);
    if (!normalized)
        return null;
    let text = normalized.workspaceId + ":panel" + normalized.panelId + ":" +
        normalized.zone + ":" + normalized.order + ":" + normalized.uuid + ":" +
        normalized.instanceId;
    if (normalized.overrides !== null)
        text += ":" + normalized.overrides;
    return text;
}

/**
 * serializeWorkspaceDeskletEntry:
 * @entry (object): structured desklet entry.
 *
 * Returns (string|null): the workspace-desklets form, or null when invalid.
 */
function serializeWorkspaceDeskletEntry(entry) {
    const normalized = normalizeWorkspaceDeskletEntry(entry);
    if (!normalized)
        return null;
    return normalized.workspaceId + ":" + normalized.uuid + ":" +
        normalized.instanceId + ":" + normalized.x + ":" + normalized.y;
}

/**
 * serializeWorkspaceAppletMirrorEntry:
 * @entry (object): structured applet entry.
 *
 * Returns (string|null): the enabled-applets form (no workspace prefix).
 */
function serializeWorkspaceAppletMirrorEntry(entry) {
    const normalized = normalizeWorkspaceAppletEntry(entry);
    if (!normalized)
        return null;
    let text = "panel" + normalized.panelId + ":" + normalized.zone + ":" +
        normalized.order + ":" + normalized.uuid + ":" + normalized.instanceId;
    if (normalized.overrides !== null)
        text += ":" + normalized.overrides;
    return text;
}

/**
 * serializeWorkspaceDeskletMirrorEntry:
 * @entry (object): structured desklet entry.
 *
 * Returns (string|null): the enabled-desklets form (no workspace prefix).
 */
function serializeWorkspaceDeskletMirrorEntry(entry) {
    const normalized = normalizeWorkspaceDeskletEntry(entry);
    if (!normalized)
        return null;
    return normalized.uuid + ":" + normalized.instanceId + ":" +
        normalized.x + ":" + normalized.y;
}

function _normalizeEntry(type, entry) {
    if (type === TYPE_APPLET)
        return normalizeWorkspaceAppletEntry(entry);
    if (type === TYPE_DESKLET)
        return normalizeWorkspaceDeskletEntry(entry);
    return null;
}

function _serializeEntry(type, entry) {
    if (type === TYPE_APPLET)
        return serializeWorkspaceAppletEntry(entry);
    if (type === TYPE_DESKLET)
        return serializeWorkspaceDeskletEntry(entry);
    return null;
}

/**
 * parseWorkspaceAppletEntries:
 * @strv (array): raw workspace-applets strings.
 * @workspaceId (string, optional): keep only this workspace's entries.
 *
 * Returns (object): {entries, malformed, error}. error is set only when the
 * optional workspaceId filter is invalid.
 */
function parseWorkspaceAppletEntries(strv, workspaceId) {
    const result = { entries: [], malformed: [], error: null };
    try {
        if (!Array.isArray(strv))
            return result;
        let wanted = null;
        if (workspaceId !== undefined && workspaceId !== null) {
            const workspace = validateWorkspaceId(workspaceId);
            if (!workspace.ok) {
                result.error = workspace.error;
                return result;
            }
            wanted = workspace.id;
        }
        strv.forEach(function (raw) {
            const parsed = _parseAppletEntry(raw);
            if (!parsed.ok) {
                result.malformed.push(String(raw));
                return;
            }
            if (wanted === null || parsed.entry.workspaceId === wanted)
                result.entries.push(parsed.entry);
        });
    } catch (e) {
        result.error = String(e);
    }
    return result;
}

/**
 * parseWorkspaceDeskletEntries:
 * @strv (array): raw workspace-desklets strings.
 * @workspaceId (string, optional): keep only this workspace's entries.
 *
 * Returns (object): {entries, malformed, error}.
 */
function parseWorkspaceDeskletEntries(strv, workspaceId) {
    const result = { entries: [], malformed: [], error: null };
    try {
        if (!Array.isArray(strv))
            return result;
        let wanted = null;
        if (workspaceId !== undefined && workspaceId !== null) {
            const workspace = validateWorkspaceId(workspaceId);
            if (!workspace.ok) {
                result.error = workspace.error;
                return result;
            }
            wanted = workspace.id;
        }
        strv.forEach(function (raw) {
            const parsed = _parseDeskletEntry(raw);
            if (!parsed.ok) {
                result.malformed.push(String(raw));
                return;
            }
            if (wanted === null || parsed.entry.workspaceId === wanted)
                result.entries.push(parsed.entry);
        });
    } catch (e) {
        result.error = String(e);
    }
    return result;
}

/* ------------------------------------------------------------------ *
 * String-array settings access
 * ------------------------------------------------------------------ */

function _readProviderArray(key, provider) {
    const result = { ok: false, available: false, values: null, error: null };
    try {
        const variant = provider.get_value(key);
        if (!variant) {
            result.error = key + " is not available";
            return result;
        }
        result.available = true;
        if (variant.get_type_string() !== "as") {
            result.error = key + " is not a string array";
            return result;
        }
        const values = variant.get_strv();
        result.values = Array.isArray(values) ? values : [];
        result.ok = true;
    } catch (e) {
        result.error = key + " is not installed";
    }
    return result;
}

function _writeProviderArray(key, values, provider) {
    provider.set_value(key, GLib.Variant.new_strv(values));
}

/**
 * readWorkspaceIds:
 * @options (object, optional): {settingsProvider}.
 *
 * Returns (object): {ok, available, ids, error}. available is false only
 * when the workspace-ids key itself is absent, which means the Cinnamon
 * workspace patch is not installed.
 */
function readWorkspaceIds(options) {
    const result = { ok: false, available: false, ids: [], error: null };
    try {
        const provider = _settings(options && options.settingsProvider);
        const read = _readProviderArray(WORKSPACE_IDS_KEY, provider);
        result.available = read.available;
        if (!read.available) {
            result.error = "Cinnamon workspace profile support is not installed";
            return result;
        }
        if (!read.ok) {
            result.error = read.error;
            return result;
        }
        read.values.forEach(function (raw) {
            const id = normalizeWorkspaceId(raw);
            if (id !== null)
                result.ids.push(id);
        });
        result.ok = true;
    } catch (e) {
        result.error = String(e);
    }
    return result;
}

/**
 * readWorkspaceNames:
 * @options (object, optional): {workspaceNamesProvider} or
 *   {settingsProvider} used as a fallback provider.
 *
 * Returns (object): {ok, available, names, error}. Names are paired with
 * workspace-ids by index; an invalid name is kept as an empty string so the
 * indexes stay aligned.
 */
function readWorkspaceNames(options) {
    const result = { ok: false, available: false, names: [], error: null };
    try {
        options = options || {};
        const provider = _workspaceNamesSettings(
            options.workspaceNamesProvider || options.settingsProvider);
        const read = _readProviderArray(WORKSPACE_NAMES_KEY, provider);
        result.available = read.available;
        if (!read.available) {
            result.ok = true;
            return result;
        }
        if (!read.ok) {
            result.error = read.error;
            return result;
        }
        read.values.forEach(function (raw) {
            const name = normalizeWorkspaceName(raw);
            result.names.push(name === null ? "" : name);
        });
        result.ok = true;
    } catch (e) {
        result.error = String(e);
    }
    return result;
}

/**
 * listWorkspaces:
 * @options (object, optional): {settingsProvider, workspaceNamesProvider}.
 *
 * Returns (object): {ok, installed, workspaces, error} with workspaces as
 * [{index, id, name}]. installed is false when workspace-ids is absent.
 */
function listWorkspaces(options) {
    const result = { ok: false, installed: false, workspaces: [], error: null };
    const ids = readWorkspaceIds(options || {});
    result.installed = ids.available;
    if (!ids.ok) {
        result.error = ids.error;
        return result;
    }
    const names = readWorkspaceNames(options || {});
    ids.ids.forEach(function (id, index) {
        const name = (names.ok && names.names[index]) ? names.names[index] : id;
        result.workspaces.push({ index: index, id: id, name: name });
    });
    result.ok = true;
    return result;
}

/* ------------------------------------------------------------------ *
 * Capture
 * ------------------------------------------------------------------ */

/**
 * captureWorkspaceEntries:
 * @type (string): "applet" or "desklet".
 * @workspaceId (string): target workspace.
 * @options (object, optional): {settingsProvider}.
 *
 * Reads workspace-applets or workspace-desklets and keeps the target
 * workspace's entries. When the workspace key is absent but the target is
 * the first workspace, the enabled list is used as a fallback capture
 * source (the first workspace is mirrored there). Malformed rows are
 * reported but do not fail the capture.
 *
 * Returns (object): {ok, available, source, entries, malformed, error}.
 */
function captureWorkspaceEntries(type, workspaceId, options) {
    const result = {
        ok: false,
        available: false,
        source: null,
        entries: [],
        malformed: [],
        error: null
    };
    try {
        options = options || {};
        const normalizedType = _normalizeType(type);
        if (!normalizedType) {
            result.error = "unknown workspace profile type: " + type;
            return result;
        }
        const workspace = validateWorkspaceId(workspaceId);
        if (!workspace.ok) {
            result.error = workspace.error;
            return result;
        }
        const key = normalizedType === TYPE_APPLET
            ? WORKSPACE_APPLETS_KEY : WORKSPACE_DESKLETS_KEY;
        const provider = _settings(options.settingsProvider);
        const read = _readProviderArray(key, provider);
        result.available = read.available;

        const ids = readWorkspaceIds({ settingsProvider: provider });
        const isFirstWorkspace = ids.ok && ids.ids.length > 0 &&
            ids.ids[0] === workspace.id;

        if (read.ok) {
            const parsed = normalizedType === TYPE_APPLET
                ? parseWorkspaceAppletEntries(read.values, workspace.id)
                : parseWorkspaceDeskletEntries(read.values, workspace.id);
            if (parsed.error) {
                result.entries = parsed.entries;
                result.malformed = parsed.malformed;
                result.error = parsed.error;
                return result;
            }
            /* The first workspace normally lives only in enabled-applets or
             * enabled-desklets. An empty workspace key is not an error for
             * that workspace; fall through to the mirror below. */
            if (parsed.entries.length > 0 || parsed.malformed.length > 0 ||
                    !isFirstWorkspace) {
                result.entries = parsed.entries;
                result.malformed = parsed.malformed;
                result.source = key;
                result.ok = true;
                return result;
            }
        } else if (read.available) {
            result.error = read.error;
            return result;
        }

        /* The first workspace is mirrored in the enabled lists. That mirror
         * is a usable capture source when only the partial patch is
         * installed, or when the workspace key stores other workspaces. */
        if (!ids.ok || ids.ids.length === 0 || ids.ids[0] !== workspace.id) {
            result.error = key + " is not installed";
            return result;
        }
        const enabledKey = normalizedType === TYPE_APPLET
            ? ENABLED_APPLETS_KEY : ENABLED_DESKLETS_KEY;
        const enabled = _readProviderArray(enabledKey, provider);
        if (!enabled.ok) {
            result.error = key + " is not installed";
            return result;
        }
        enabled.values.forEach(function (raw) {
            const prefixed = workspace.id + ":" + String(raw);
            const parsed = normalizedType === TYPE_APPLET
                ? _parseAppletEntry(prefixed) : _parseDeskletEntry(prefixed);
            if (parsed.ok) {
                result.entries.push(parsed.entry);
            } else {
                result.malformed.push(String(raw));
            }
        });
        result.available = true;
        result.source = enabledKey;
        result.ok = true;
    } catch (e) {
        result.error = String(e);
    }
    return result;
}

function captureWorkspaceApplets(workspaceId, options) {
    return captureWorkspaceEntries(TYPE_APPLET, workspaceId, options);
}

function captureWorkspaceDesklets(workspaceId, options) {
    return captureWorkspaceEntries(TYPE_DESKLET, workspaceId, options);
}

/* ------------------------------------------------------------------ *
 * Profile building and validation
 * ------------------------------------------------------------------ */

function _normalizeConfigEntry(config) {
    try {
        if (!config || typeof config !== "object" || Array.isArray(config))
            return null;
        if (typeof config.uuid !== "string" || !UUID_RE.test(config.uuid) ||
                config.uuid === "." || config.uuid === "..")
            return null;
        let instanceId = config.instanceId;
        if (instanceId === undefined || instanceId === null)
            instanceId = "";
        if (typeof instanceId === "number")
            instanceId = String(instanceId);
        if (typeof instanceId !== "string")
            return null;
        if (instanceId !== "" && !INSTANCE_ID_RE.test(instanceId))
            return null;
        if (typeof config.relativePath !== "string" ||
                !CONFIG_RELATIVE_PATH_RE.test(config.relativePath) ||
                _hasControlChars(config.relativePath))
            return null;
        const parts = config.relativePath.split("/");
        const expectedInstance = instanceId.length > 0
            ? instanceId + ".json" : "";
        if (parts[0] !== config.uuid ||
                (parts[1] !== config.uuid + ".json" &&
                 parts[1] !== expectedInstance))
            return null;
        if (typeof config.content !== "string")
            return null;
        const entry = {
            uuid: config.uuid,
            instanceId: instanceId,
            relativePath: config.relativePath,
            content: config.content
        };
        if (typeof config.sha256 === "string" && SHA256_RE.test(config.sha256)) {
            entry.sha256 = config.sha256;
        } else if (config.sha256 !== undefined && config.sha256 !== null &&
                config.sha256 !== "") {
            return null;
        }
        return entry;
    } catch (e) {
        return null;
    }
}

function _normalizeEntries(type, workspaceId, entries) {
    const out = { entries: [], errors: [] };
    if (entries === undefined || entries === null)
        return out;
    if (!Array.isArray(entries)) {
        out.errors.push("entries is not an array");
        return out;
    }
    entries.forEach(function (raw, index) {
        const entry = _normalizeEntry(type, raw);
        if (!entry) {
            out.errors.push("entries[" + index + "] is invalid");
            return;
        }
        if (entry.workspaceId !== workspaceId) {
            out.errors.push("entries[" + index + "] belongs to another workspace");
            return;
        }
        out.entries.push(entry);
    });
    return out;
}

function _normalizeConfigs(configs) {
    const out = { configs: [], errors: [] };
    if (configs === undefined || configs === null)
        return out;
    if (!Array.isArray(configs)) {
        out.errors.push("configs is not an array");
        return out;
    }
    configs.forEach(function (raw, index) {
        const config = _normalizeConfigEntry(raw);
        if (!config) {
            out.errors.push("configs[" + index + "] is invalid");
            return;
        }
        out.configs.push(config);
    });
    return out;
}

/**
 * buildWorkspaceProfile:
 * @type (string): "applet" or "desklet".
 * @input (object): {name, workspaceId, entries, configs, id, createdAt,
 *   updatedAt}.
 *
 * Returns (object): {ok, profile, errors, warnings}. A missing id gets a
 * fresh uuid. Missing timestamps use the injected clock or local time.
 * Configs default to an empty array.
 */
function buildWorkspaceProfile(type, input) {
    const errors = [];
    const warnings = [];
    let profile = null;
    try {
        input = input || {};
        const normalizedType = _normalizeType(type);
        if (!normalizedType)
            errors.push("unknown workspace profile type: " + type);

        const workspace = validateWorkspaceId(input.workspaceId);
        if (!workspace.ok)
            errors.push(workspace.error);

        const name = normalizeProfileName(input.name);
        if (name === null) {
            errors.push("name is empty, not a string, or longer than " +
                PROFILE_NAME_MAX + " characters");
        }

        let id = null;
        if (input.id === undefined || input.id === null || input.id === "") {
            id = _newId();
            if (!id)
                errors.push("could not allocate a profile id");
        } else if (_validProfileId(input.id)) {
            id = input.id;
        } else {
            errors.push("id is not a valid profile id");
        }

        let entries = [];
        let configs = [];
        if (normalizedType && workspace.ok) {
            const normalizedEntries = _normalizeEntries(normalizedType,
                workspace.id, input.entries);
            entries = normalizedEntries.entries;
            errors.push.apply(errors, normalizedEntries.errors);
            const normalizedConfigs = _normalizeConfigs(input.configs);
            configs = normalizedConfigs.configs;
            errors.push.apply(errors, normalizedConfigs.errors);
        }

        const now = _nowIso();
        const createdAt = (typeof input.createdAt === "string" &&
            input.createdAt.length > 0) ? input.createdAt : now;
        const updatedAt = (typeof input.updatedAt === "string" &&
            input.updatedAt.length > 0) ? input.updatedAt : createdAt;

        profile = {
            schemaVersion: SCHEMA_VERSION,
            type: normalizedType,
            id: id,
            name: name,
            workspaceId: workspace.id,
            entries: entries,
            configs: configs,
            createdAt: createdAt,
            updatedAt: updatedAt
        };

        if (errors.length)
            return { ok: false, profile: profile, errors: errors, warnings: warnings };

        const validation = validateWorkspaceProfile(profile);
        if (!validation.ok) {
            return {
                ok: false,
                profile: profile,
                errors: validation.errors,
                warnings: validation.warnings
            };
        }
        return {
            ok: true,
            profile: profile,
            errors: [],
            warnings: validation.warnings
        };
    } catch (e) {
        errors.push("buildWorkspaceProfile failed: " + e);
        return { ok: false, profile: profile, errors: errors, warnings: warnings };
    }
}

function buildAppletProfile(input) {
    return buildWorkspaceProfile(TYPE_APPLET, input);
}

function buildDeskletProfile(input) {
    return buildWorkspaceProfile(TYPE_DESKLET, input);
}

/**
 * captureWorkspaceProfile:
 * @type (string): "applet" or "desklet".
 * @workspaceId (string): workspace to capture.
 * @options (object): {settingsProvider, name, id, configs, captureConfigs,
 *   createdAt, updatedAt}.
 *
 * Convenience composition of capture and build. captureConfigs is called
 * with {type, workspaceId, entries} and must return a config array; any
 * throw is reported as a build failure.
 *
 * Returns (object): the build result plus {available, source, malformed}.
 */
function captureWorkspaceProfile(type, workspaceId, options) {
    options = options || {};
    const captured = captureWorkspaceEntries(type, workspaceId, options);
    if (!captured.ok) {
        return {
            ok: false,
            profile: null,
            available: captured.available,
            source: captured.source,
            malformed: captured.malformed,
            errors: [captured.error],
            warnings: [],
            error: captured.error
        };
    }
    let configs = [];
    try {
        if (Array.isArray(options.configs)) {
            configs = options.configs;
        } else if (typeof options.captureConfigs === "function") {
            const capturedConfigs = options.captureConfigs({
                type: _normalizeType(type),
                workspaceId: workspaceId,
                entries: captured.entries
            });
            if (Array.isArray(capturedConfigs))
                configs = capturedConfigs;
        }
    } catch (e) {
        return {
            ok: false,
            profile: null,
            available: captured.available,
            source: captured.source,
            malformed: captured.malformed,
            errors: ["config capture failed: " + e],
            warnings: [],
            error: "config capture failed: " + e
        };
    }
    const built = buildWorkspaceProfile(type, {
        id: options.id,
        name: options.name,
        workspaceId: workspaceId,
        entries: captured.entries,
        configs: configs,
        createdAt: options.createdAt,
        updatedAt: options.updatedAt
    });
    built.available = captured.available;
    built.source = captured.source;
    built.malformed = captured.malformed;
    return built;
}

function captureAppletProfile(workspaceId, options) {
    return captureWorkspaceProfile(TYPE_APPLET, workspaceId, options);
}

function captureDeskletProfile(workspaceId, options) {
    return captureWorkspaceProfile(TYPE_DESKLET, workspaceId, options);
}

/**
 * validateWorkspaceProfile:
 * @profile: parsed workspace profile JSON (foreign input).
 *
 * Returns (object): {ok, errors, warnings}. Duplicate entries and
 * non-canonical names only warn.
 */
function validateWorkspaceProfile(profile) {
    const errors = [];
    const warnings = [];
    try {
        if (!profile || typeof profile !== "object" || Array.isArray(profile)) {
            errors.push("profile is not an object");
            return { ok: false, errors: errors, warnings: warnings };
        }

        if (profile.schemaVersion !== SCHEMA_VERSION) {
            if (typeof profile.schemaVersion !== "number")
                errors.push("schemaVersion is missing or not a number");
            else if (profile.schemaVersion < SCHEMA_VERSION)
                errors.push("unsupported schemaVersion " + profile.schemaVersion);
            else
                errors.push("schemaVersion " + profile.schemaVersion +
                    " is newer than supported " + SCHEMA_VERSION);
        }

        const type = _normalizeType(profile.type);
        if (!type)
            errors.push("type must be applet or desklet");
        else if (profile.type !== type)
            warnings.push("type was normalized to " + type);

        if (!_validProfileId(profile.id))
            errors.push("id is not a valid profile id");

        const name = normalizeProfileName(profile.name);
        if (name === null)
            errors.push("name is empty, not a string, or longer than " +
                PROFILE_NAME_MAX + " characters");
        else if (name !== profile.name)
            warnings.push("name has surrounding whitespace");

        const workspace = validateWorkspaceId(profile.workspaceId);
        if (!workspace.ok)
            errors.push(workspace.error);

        if (!Array.isArray(profile.entries)) {
            errors.push("entries is not an array");
        } else if (type && workspace.ok) {
            const seen = {};
            profile.entries.forEach(function (raw, index) {
                const entry = _normalizeEntry(type, raw);
                if (!entry) {
                    errors.push("entries[" + index + "] is invalid");
                    return;
                }
                if (entry.workspaceId !== workspace.id) {
                    errors.push("entries[" + index + "] belongs to another workspace");
                    return;
                }
                const key = _serializeEntry(type, entry);
                if (seen[key])
                    warnings.push("entries[" + index + "] duplicates another entry");
                seen[key] = true;
            });
        }

        if (!Array.isArray(profile.configs)) {
            errors.push("configs is not an array");
        } else {
            profile.configs.forEach(function (config, index) {
                if (!_normalizeConfigEntry(config))
                    errors.push("configs[" + index + "] is invalid");
            });
        }

        ["createdAt", "updatedAt"].forEach(function (field) {
            if (typeof profile[field] !== "string" || profile[field].length === 0)
                errors.push(field + " is missing or not a string");
        });
    } catch (e) {
        errors.push("validateWorkspaceProfile failed: " + e);
    }
    return { ok: errors.length === 0, errors: errors, warnings: warnings };
}

/* ------------------------------------------------------------------ *
 * Modified detection
 * ------------------------------------------------------------------ */

function _entryKeys(type, entries, errors) {
    const keys = [];
    if (!Array.isArray(entries)) {
        if (errors)
            errors.push("entries is not an array");
        return keys;
    }
    entries.forEach(function (raw, index) {
        const entry = _normalizeEntry(type, raw);
        const key = entry ? _serializeEntry(type, entry) : null;
        if (key === null) {
            if (errors)
                errors.push("entries[" + index + "] is invalid");
            return;
        }
        keys.push(key);
    });
    return keys;
}

/**
 * compareWorkspaceEntries:
 * @type (string): "applet" or "desklet".
 * @storedEntries (array): profile entries.
 * @currentEntries (array): live captured entries.
 *
 * Order-insensitive multiset comparison. Duplicate entries are counted, so
 * losing one copy is a modification.
 *
 * Returns (object): {modified, added, removed, error}. added and removed
 * hold serialized entries.
 */
function compareWorkspaceEntries(type, storedEntries, currentEntries) {
    const result = { modified: false, added: [], removed: [], error: null };
    try {
        const normalizedType = _normalizeType(type);
        if (!normalizedType) {
            result.modified = true;
            result.error = "unknown workspace profile type: " + type;
            return result;
        }
        const errors = [];
        const stored = _entryKeys(normalizedType, storedEntries, errors);
        const current = _entryKeys(normalizedType, currentEntries, errors);
        if (errors.length) {
            result.modified = true;
            result.error = errors[0];
            return result;
        }

        const storedCounts = {};
        const currentCounts = {};
        stored.forEach(function (key) {
            storedCounts[key] = (storedCounts[key] || 0) + 1;
        });
        current.forEach(function (key) {
            currentCounts[key] = (currentCounts[key] || 0) + 1;
        });

        const keys = {};
        Object.keys(storedCounts).concat(Object.keys(currentCounts))
            .forEach(function (key) { keys[key] = true; });
        Object.keys(keys).sort().forEach(function (key) {
            const have = storedCounts[key] || 0;
            const want = currentCounts[key] || 0;
            let i;
            for (i = 0; i < want - have; i++)
                result.added.push(key);
            for (i = 0; i < have - want; i++)
                result.removed.push(key);
        });
        result.modified = result.added.length > 0 || result.removed.length > 0;
    } catch (e) {
        result.modified = true;
        result.error = String(e);
    }
    return result;
}

/**
 * isWorkspaceProfileModified:
 * @profile (object): a workspace profile.
 * @currentEntries (array|object): live entries or a capture result with an
 *   entries array.
 *
 * Returns (boolean): true when the profile is invalid or its entries differ
 * from the current ones. A missing capture also counts as modified.
 */
function isWorkspaceProfileModified(profile, currentEntries) {
    try {
        const validation = validateWorkspaceProfile(profile);
        if (!validation.ok)
            return true;
        let entries = currentEntries;
        if (entries && !Array.isArray(entries) &&
                Array.isArray(entries.entries))
            entries = entries.entries;
        if (!Array.isArray(entries))
            return true;
        const filtered = [];
        entries.forEach(function (raw) {
            const entry = _normalizeEntry(profile.type, raw);
            if (entry && entry.workspaceId === profile.workspaceId)
                filtered.push(entry);
        });
        return compareWorkspaceEntries(profile.type, profile.entries,
            filtered).modified;
    } catch (e) {
        return true;
    }
}

/* ------------------------------------------------------------------ *
 * Apply
 * ------------------------------------------------------------------ */

function _workspaceIndex(workspaceId, options, provider) {
    try {
        if (options && options.workspaceIndex !== undefined &&
                options.workspaceIndex !== null) {
            const index = _toInteger(options.workspaceIndex, 0);
            return index === null ? -1 : index;
        }
        if (options && typeof options.firstWorkspaceId === "string") {
            return options.firstWorkspaceId === workspaceId ? 0 : -1;
        }
        const ids = readWorkspaceIds({ settingsProvider: provider });
        if (ids.ok)
            return ids.ids.indexOf(workspaceId);
    } catch (e) {
        _log("warn", "workspace index lookup failed: " + e);
    }
    return -1;
}

function _mirrorRows(type, entries) {
    const rows = [];
    for (let i = 0; i < entries.length; i++) {
        const row = type === TYPE_APPLET
            ? serializeWorkspaceAppletMirrorEntry(entries[i])
            : serializeWorkspaceDeskletMirrorEntry(entries[i]);
        if (row === null)
            return null;
        rows.push(row);
    }
    return rows;
}

function _applyEntries(type, workspaceId, entries, options) {
    const result = {
        ok: false,
        warnings: [],
        writtenKeys: [],
        error: null
    };
    try {
        options = options || {};
        const normalizedType = _normalizeType(type);
        if (!normalizedType) {
            result.error = "unknown workspace profile type: " + type;
            return result;
        }
        const workspace = validateWorkspaceId(workspaceId);
        if (!workspace.ok) {
            result.error = workspace.error;
            return result;
        }
        if (!Array.isArray(entries)) {
            result.error = "entries is not an array";
            return result;
        }
        const normalizedEntries = _normalizeEntries(normalizedType,
            workspace.id, entries);
        if (normalizedEntries.errors.length) {
            result.error = normalizedEntries.errors[0];
            return result;
        }

        const provider = _settings(options.settingsProvider);
        const key = normalizedType === TYPE_APPLET
            ? WORKSPACE_APPLETS_KEY : WORKSPACE_DESKLETS_KEY;
        const read = _readProviderArray(key, provider);
        if (!read.ok) {
            result.error = read.available
                ? read.error : key + " is not installed";
            return result;
        }

        /* Other workspaces stay byte-for-byte as they were. Malformed rows
         * are also preserved: they may belong to another workspace and this
         * layer has no way to prove otherwise. */
        const kept = [];
        read.values.forEach(function (raw) {
            const parsed = normalizedType === TYPE_APPLET
                ? _parseAppletEntry(raw) : _parseDeskletEntry(raw);
            if (!parsed.ok || parsed.entry.workspaceId !== workspace.id)
                kept.push(raw);
        });

        /* The first workspace lives only in the enabled mirror. Writing its
         * rows into the workspace key as well would duplicate every entry
         * for the core and for the AppImage manager. */
        const workspaceIndex = _workspaceIndex(workspace.id, options, provider);
        const firstUsesMirror = workspaceIndex === 0 && options.mirror !== false;
        const next = kept.slice();
        if (!firstUsesMirror) {
            for (let i = 0; i < normalizedEntries.entries.length; i++) {
                const row = _serializeEntry(normalizedType,
                    normalizedEntries.entries[i]);
                if (row === null) {
                    result.error = "could not serialize an entry";
                    return result;
                }
                next.push(row);
            }
        }

        try {
            _writeProviderArray(key, next, provider);
        } catch (e) {
            result.error = "could not write " + key + ": " + e;
            return result;
        }
        result.writtenKeys.push(key);

        /* The first workspace is mirrored in the enabled lists. Explicit
         * options win; otherwise the mirror is only updated when the live
         * workspace-ids key confirms the index. */
        const knownNotFirst = (typeof options.firstWorkspaceId === "string" &&
            options.firstWorkspaceId !== workspace.id) || workspaceIndex > 0;
        if (firstUsesMirror) {
            const mirrorKey = normalizedType === TYPE_APPLET
                ? ENABLED_APPLETS_KEY : ENABLED_DESKLETS_KEY;
            const mirror = _mirrorRows(normalizedType, normalizedEntries.entries);
            if (mirror === null) {
                result.error = "could not serialize a mirror entry";
                return result;
            }
            try {
                _writeProviderArray(mirrorKey, mirror, provider);
                result.writtenKeys.push(mirrorKey);
            } catch (e) {
                if (options.requireMirror === true) {
                    result.error = "could not update " + mirrorKey + ": " + e;
                    return result;
                }
                result.warnings.push("could not update " + mirrorKey +
                    ": " + e);
            }
        } else if (workspaceIndex === -1 && !knownNotFirst &&
                options.mirror !== false) {
            result.warnings.push("workspace is not first or is not listed " +
                "in " + WORKSPACE_IDS_KEY + "; the enabled mirror was not updated");
        }

        result.ok = true;
    } catch (e) {
        result.error = "applyWorkspaceEntries failed: " + e;
    }
    return result;
}

/**
 * applyWorkspaceEntries:
 * @type (string): "applet" or "desklet".
 * @workspaceId (string): target workspace.
 * @entries (array): structured entries to write.
 * @options (object, optional): {settingsProvider, workspaceIndex,
 *   firstWorkspaceId, mirror, requireMirror}.
 *
 * Replaces only the target workspace's rows. Rows for every other
 * workspace, and malformed rows, are preserved in place. When the target is
 * the first workspace, enabled-applets or enabled-desklets is rewritten to
 * the matching mirror form.
 *
 * Returns (object): {ok, warnings, writtenKeys, error}.
 */
function applyWorkspaceEntries(type, workspaceId, entries, options) {
    return _applyEntries(type, workspaceId, entries, options);
}

/**
 * applyWorkspaceProfile:
 * @profile (object): validated workspace profile.
 * @options (object, optional): same as applyWorkspaceEntries.
 *
 * Returns (object): {ok, warnings, writtenKeys, errors, error}.
 */
function applyWorkspaceProfile(profile, options) {
    const validation = validateWorkspaceProfile(profile);
    if (!validation.ok) {
        return {
            ok: false,
            warnings: validation.warnings,
            writtenKeys: [],
            errors: validation.errors,
            error: validation.errors[0] || "invalid workspace profile"
        };
    }
    const applied = _applyEntries(profile.type, profile.workspaceId,
        profile.entries, options || {});
    applied.warnings = validation.warnings.concat(applied.warnings);
    return applied;
}

/**
 * clearWorkspaceEntries:
 * @type (string): "applet" or "desklet".
 * @workspaceId (string): workspace to empty.
 * @options (object, optional): same as applyWorkspaceEntries.
 *
 * Removes every entry of the target workspace while preserving other
 * workspaces. The enabled mirror is updated for the first workspace.
 *
 * Returns (object): {ok, warnings, writtenKeys, error}.
 */
function clearWorkspaceEntries(type, workspaceId, options) {
    return _applyEntries(type, workspaceId, [], options || {});
}

/* ------------------------------------------------------------------ *
 * File paths and file IO
 * ------------------------------------------------------------------ */

/**
 * workspaceProfilesDir:
 *
 * Returns (string): the directory that holds workspace profile files.
 */
function workspaceProfilesDir() {
    try {
        if (_deps && typeof _deps.workspaceProfilesDir === "string" &&
                _deps.workspaceProfilesDir.length > 0)
            return _deps.workspaceProfilesDir;
        return GLib.build_filenamev([
            GLib.get_user_config_dir(),
            "cinnamon-panel-profiles",
            WORKSPACE_PROFILES_SUBDIR
        ]);
    } catch (e) {
        return "";
    }
}

/**
 * workspaceProfilePath:
 * @id (string): profile id.
 *
 * Returns (string|null): the profile file path, or null for an unsafe id.
 */
function workspaceProfilePath(id) {
    if (!_validProfileId(id))
        return null;
    const dir = workspaceProfilesDir();
    if (!dir)
        return null;
    return GLib.build_filenamev([dir, id + ".json"]);
}

function _atomicModule() {
    try {
        return imports.atomicFile;
    } catch (ignored) {
        return null;
    }
}

let _tmpCounter = 0;

function _fallbackEnsureDir(path) {
    try {
        const dir = Gio.File.new_for_path(path);
        try {
            dir.make_directory_with_parents(null);
        } catch (e) {
            if (!e.matches(Gio.IOErrorEnum, Gio.IOErrorEnum.EXISTS))
                throw e;
        }
        const info = new Gio.FileInfo();
        info.set_attribute_uint32("unix::mode", 0o700);
        dir.set_attributes_from_info(info, Gio.FileQueryInfoFlags.NONE, null);
        return true;
    } catch (e) {
        _log("warn", "ensureDir failed: " + e);
        return false;
    }
}

function _fallbackWriteTextAtomic(path, text) {
    let tempPath = path + ".tmp-" + GLib.get_monotonic_time() + "-" +
        (++_tmpCounter);
    try {
        const dest = Gio.File.new_for_path(path);
        const parent = dest.get_parent();
        if (parent && !_fallbackEnsureDir(parent.get_path()))
            return false;
        const temp = Gio.File.new_for_path(tempPath);
        try {
            temp.delete(null);
        } catch (ignored) {
        }
        const stream = temp.create(Gio.FileCreateFlags.NONE, null);
        const info = new Gio.FileInfo();
        info.set_attribute_uint32("unix::mode", 0o600);
        temp.set_attributes_from_info(info, Gio.FileQueryInfoFlags.NONE, null);
        stream.write_bytes(new GLib.Bytes(String(text)), null);
        stream.close(null);
        temp.move(dest, Gio.FileCopyFlags.OVERWRITE, null, null);
        return true;
    } catch (e) {
        _log("warn", "writeTextAtomic failed: " + e);
        try {
            Gio.File.new_for_path(tempPath).delete(null);
        } catch (ignored) {
        }
        return false;
    }
}

function _fallbackReadText(path) {
    try {
        const [ok, contents] = GLib.file_get_contents(path);
        if (!ok)
            return null;
        let text = ByteArray.toString(contents);
        const nul = text.indexOf("\0");
        if (nul !== -1)
            text = text.substring(0, nul);
        return text;
    } catch (e) {
        return null;
    }
}

function _makeDefaultFileOps() {
    return {
        ensureDir: function (path) {
            try {
                const atomic = _atomicModule();
                if (atomic && typeof atomic.ensurePrivateDir === "function")
                    return atomic.ensurePrivateDir(path);
            } catch (ignored) {
            }
            return _fallbackEnsureDir(path);
        },
        readText: function (path) {
            try {
                const atomic = _atomicModule();
                if (atomic && typeof atomic.readTextFile === "function")
                    return atomic.readTextFile(path);
            } catch (ignored) {
            }
            return _fallbackReadText(path);
        },
        writeTextAtomic: function (path, text) {
            try {
                const atomic = _atomicModule();
                if (atomic && typeof atomic.writePrivateFileAtomic === "function")
                    return atomic.writePrivateFileAtomic(path, text);
            } catch (ignored) {
            }
            return _fallbackWriteTextAtomic(path, text);
        },
        deleteFile: function (path) {
            try {
                return Gio.File.new_for_path(path).delete(null);
            } catch (e) {
                return false;
            }
        },
        listFiles: function (dir) {
            const names = [];
            try {
                const file = Gio.File.new_for_path(dir);
                if (!file.query_exists(null))
                    return names;
                const children = file.enumerate_children(
                    "standard::name,standard::type",
                    Gio.FileQueryInfoFlags.NONE, null);
                let info;
                while ((info = children.next_file(null)) !== null) {
                    if (info.get_file_type() === Gio.FileType.REGULAR)
                        names.push(info.get_name());
                }
                children.close(null);
            } catch (e) {
                _log("warn", "listFiles failed: " + e);
            }
            return names;
        }
    };
}

function _fileOps() {
    if (_deps && _deps.fileOps)
        return _deps.fileOps;
    if (!_defaultFileOps)
        _defaultFileOps = _makeDefaultFileOps();
    return _defaultFileOps;
}

/* ------------------------------------------------------------------ *
 * Profile files
 * ------------------------------------------------------------------ */

/**
 * saveWorkspaceProfile:
 * @profile (object): complete workspace profile.
 *
 * Validates, then writes <id>.json atomically (0600, 0700 directory).
 *
 * Returns (object): {ok, path, error}.
 */
function saveWorkspaceProfile(profile) {
    const result = { ok: false, path: null, error: null };
    try {
        const validation = validateWorkspaceProfile(profile);
        if (!validation.ok) {
            result.error = validation.errors[0] || "invalid workspace profile";
            return result;
        }
        const path = workspaceProfilePath(profile.id);
        if (!path) {
            result.error = "profile id cannot be used as a filename";
            return result;
        }
        const ops = _fileOps();
        if (typeof ops.ensureDir !== "function" ||
                !ops.ensureDir(workspaceProfilesDir())) {
            result.error = "could not create the workspace profile directory";
            return result;
        }
        const text = JSON.stringify(profile, null, 2) + "\n";
        if (!ops.writeTextAtomic(path, text)) {
            result.error = "could not write the workspace profile";
            return result;
        }
        result.ok = true;
        result.path = path;
    } catch (e) {
        result.error = "saveWorkspaceProfile failed: " + e;
    }
    return result;
}

/**
 * loadWorkspaceProfile:
 * @id (string): profile id (filename stem).
 *
 * Returns (object): {ok, profile, error}. profile is null on failure.
 */
function loadWorkspaceProfile(id) {
    const result = { ok: false, profile: null, error: null };
    try {
        const path = workspaceProfilePath(id);
        if (!path) {
            result.error = "invalid profile id";
            return result;
        }
        const text = _fileOps().readText(path);
        if (text === null) {
            result.error = "profile file is unreadable or missing";
            return result;
        }
        let profile = null;
        try {
            profile = JSON.parse(text);
        } catch (e) {
            result.error = "invalid JSON: " + e;
            return result;
        }
        if (profile && typeof profile === "object" &&
                profile.id !== undefined && profile.id !== id) {
            result.error = "profile id does not match its filename";
            return result;
        }
        const validation = validateWorkspaceProfile(profile);
        if (!validation.ok) {
            result.error = validation.errors[0] || "invalid workspace profile";
            return result;
        }
        result.ok = true;
        result.profile = profile;
    } catch (e) {
        result.error = "loadWorkspaceProfile failed: " + e;
    }
    return result;
}

/**
 * listWorkspaceProfiles:
 *
 * Scans the workspace profile directory. Broken files are listed with
 * valid:false so the UI can still show them.
 *
 * Returns (array): [{id, name, type, workspaceId, updatedAt, valid, error}].
 */
function listWorkspaceProfiles() {
    const out = [];
    try {
        const dir = workspaceProfilesDir();
        if (!dir)
            return out;
        const ops = _fileOps();
        if (typeof ops.ensureDir === "function")
            ops.ensureDir(dir);
        const names = (typeof ops.listFiles === "function"
            ? ops.listFiles(dir) : []) || [];
        names.forEach(function (name) {
            if (typeof name !== "string" || name.length <= 5 ||
                    name.substr(name.length - 5) !== ".json")
                return;
            const id = name.substr(0, name.length - 5);
            if (!_validProfileId(id))
                return;
            const loaded = loadWorkspaceProfile(id);
            if (loaded.ok && loaded.profile) {
                out.push({
                    id: id,
                    name: loaded.profile.name,
                    type: loaded.profile.type,
                    workspaceId: loaded.profile.workspaceId,
                    updatedAt: loaded.profile.updatedAt,
                    valid: true,
                    error: null
                });
            } else {
                out.push({
                    id: id,
                    name: id,
                    type: null,
                    workspaceId: null,
                    updatedAt: null,
                    valid: false,
                    error: loaded.error
                });
            }
        });
        out.sort(function (a, b) {
            const aw = a.workspaceId || "";
            const bw = b.workspaceId || "";
            if (aw !== bw)
                return aw < bw ? -1 : 1;
            const at = a.type || "";
            const bt = b.type || "";
            if (at !== bt)
                return at < bt ? -1 : 1;
            return String(a.name).localeCompare(String(b.name));
        });
    } catch (e) {
        _log("warn", "listWorkspaceProfiles failed: " + e);
    }
    return out;
}

/**
 * copyWorkspaceProfile:
 * @id (string): source profile id.
 * @newName (string): display name for the copy.
 *
 * Returns (object): {ok, profile, path, error}. The copy gets a new id and
 * fresh created/updated timestamps.
 */
function copyWorkspaceProfile(id, newName) {
    const result = { ok: false, profile: null, path: null, error: null };
    try {
        const loaded = loadWorkspaceProfile(id);
        if (!loaded.ok) {
            result.error = loaded.error;
            return result;
        }
        const name = normalizeProfileName(newName);
        if (name === null) {
            result.error = "copy name is empty, not a string, or too long";
            return result;
        }
        const copy = JSON.parse(JSON.stringify(loaded.profile));
        copy.id = _newId();
        if (!_validProfileId(copy.id)) {
            result.error = "could not allocate a profile id";
            return result;
        }
        const now = _nowIso();
        copy.name = name;
        copy.createdAt = now;
        copy.updatedAt = now;
        const saved = saveWorkspaceProfile(copy);
        if (!saved.ok) {
            result.error = saved.error;
            return result;
        }
        result.ok = true;
        result.profile = copy;
        result.path = saved.path;
    } catch (e) {
        result.error = "copyWorkspaceProfile failed: " + e;
    }
    return result;
}

/**
 * renameWorkspaceProfile:
 * @id (string): profile id.
 * @newName (string): new display name.
 *
 * Renames in place: the id and filename stay the same.
 *
 * Returns (object): {ok, profile, path, error}.
 */
function renameWorkspaceProfile(id, newName) {
    const result = { ok: false, profile: null, path: null, error: null };
    try {
        const loaded = loadWorkspaceProfile(id);
        if (!loaded.ok) {
            result.error = loaded.error;
            return result;
        }
        const name = normalizeProfileName(newName);
        if (name === null) {
            result.error = "new name is empty, not a string, or too long";
            return result;
        }
        loaded.profile.name = name;
        loaded.profile.updatedAt = _nowIso();
        const saved = saveWorkspaceProfile(loaded.profile);
        if (!saved.ok) {
            result.error = saved.error;
            return result;
        }
        result.ok = true;
        result.profile = loaded.profile;
        result.path = saved.path;
    } catch (e) {
        result.error = "renameWorkspaceProfile failed: " + e;
    }
    return result;
}

/**
 * deleteWorkspaceProfile:
 * @id (string): profile id.
 *
 * Returns (object): {ok, error}.
 */
function deleteWorkspaceProfile(id) {
    const result = { ok: false, error: null };
    try {
        const path = workspaceProfilePath(id);
        if (!path) {
            result.error = "invalid profile id";
            return result;
        }
        if (!_fileOps().deleteFile(path)) {
            result.error = "profile file is missing or could not be deleted";
            return result;
        }
        result.ok = true;
    } catch (e) {
        result.error = "deleteWorkspaceProfile failed: " + e;
    }
    return result;
}
