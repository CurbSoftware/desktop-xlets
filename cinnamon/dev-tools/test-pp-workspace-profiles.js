#!/usr/bin/env gjs
/* global imports, print, printerr */
/**
 * Headless unit tests for the Panel Profiles workspace profile layer:
 * lib/workspaceProfiles.js plus the settings-schema wiring.
 *
 * The Cinnamon workspace keys do not exist on an unpatched core, so every
 * settings interaction is driven through a fake provider with real
 * GLib.Variant values. File storage is an in-memory stub, which keeps the
 * suite independent of ~/.config entirely.
 *
 * Usage: gjs dev-tools/test-pp-workspace-profiles.js
 * Exits non-zero on any failing assertion.
 */

const System = imports.system;

const GLib = imports.gi.GLib;
const Gio = imports.gi.Gio;

const SCRIPT_DIR = GLib.path_get_dirname(
    Gio.File.new_for_commandline_arg(System.programInvocationName).get_path());
const REPO_ROOT = GLib.path_get_dirname(SCRIPT_DIR);
const APPLET_DIR = REPO_ROOT + "/cinnamon-panel-profiles-applet@curbsoftware";

imports.searchPath.unshift(APPLET_DIR + "/lib");
const W = imports.workspaceProfiles;

/* ------------------------------------------------------------------ *
 * Tiny assertion framework
 * ------------------------------------------------------------------ */

let passed = 0;
let failures = [];
let currentSuite = "";

function suite(name) {
    currentSuite = name;
    print("\n== " + name);
}

function check(label, condition, detail) {
    if (condition) {
        passed++;
        print("  PASS " + label);
    } else {
        failures.push(currentSuite + " / " + label +
            (detail ? " -- " + detail : ""));
        print("  FAIL " + label + (detail ? " -- " + detail : ""));
    }
}

function eq(label, actual, expected) {
    const a = JSON.stringify(actual);
    const e = JSON.stringify(expected);
    check(label, a === e, a === e ? null : "got " + a + ", want " + e);
}

/* ------------------------------------------------------------------ *
 * Fixtures
 * ------------------------------------------------------------------ */

function strv(values) {
    return GLib.Variant.new_strv(values);
}

function V(text) {
    return GLib.Variant.parse(null, text, null, null);
}

function makeProvider(initial) {
    const values = {};
    const writes = [];
    Object.keys(initial || {}).forEach(function (key) {
        values[key] = initial[key];
    });
    return {
        get_value: function (key) {
            if (!(key in values))
                throw new Error("unknown key " + key);
            return values[key];
        },
        set_value: function (key, variant) {
            if (!(key in values))
                throw new Error("unknown key " + key);
            writes.push(key);
            values[key] = variant;
        },
        list_keys: function () { return Object.keys(values); },
        _values: values,
        writes: writes
    };
}

function readRows(provider, key) {
    try {
        return provider.get_value(key).get_strv();
    } catch (ignored) {
        return null;
    }
}

const APPLET_ROWS = [
    "ws1:panel1:left:0:menu@cinnamon.org:0",
    "ws1:panel1:center:1:calendar@cinnamon.org:2:scale:1.25",
    "ws2:panel2:right:0:clock@cinnamon.org:3"
];

const DESKLET_ROWS = [
    "ws1:clock@curb:0:100:200",
    "ws2:notes@curb:1:-5:10"
];

function baseProvider() {
    return makeProvider({
        "workspace-ids": strv(["ws1", "ws2"]),
        "workspace-applets": strv(APPLET_ROWS),
        "workspace-desklets": strv(DESKLET_ROWS),
        "enabled-applets": strv([
            "panel1:left:0:menu@cinnamon.org:0",
            "panel1:center:1:calendar@cinnamon.org:2:scale:1.25"
        ]),
        "enabled-desklets": strv(["clock@curb:0:100:200"])
    });
}

function sampleConfig() {
    return {
        uuid: "clock@curb",
        instanceId: "0",
        relativePath: "clock@curb/0.json",
        content: "{\"format\":\"24h\"}"
    };
}

function makeFileOps() {
    const files = {};
    const dirs = {};
    return {
        files: files,
        dirs: dirs,
        ensureDir: function (path) {
            dirs[path] = true;
            return true;
        },
        readText: function (path) {
            return Object.prototype.hasOwnProperty.call(files, path)
                ? files[path] : null;
        },
        writeTextAtomic: function (path, text) {
            files[path] = text;
            return true;
        },
        deleteFile: function (path) {
            if (!Object.prototype.hasOwnProperty.call(files, path))
                return false;
            delete files[path];
            return true;
        },
        listFiles: function (dir) {
            const prefix = dir + "/";
            return Object.keys(files).filter(function (path) {
                return path.indexOf(prefix) === 0 &&
                    path.indexOf("/", prefix.length) === -1;
            }).map(function (path) {
                return path.substring(prefix.length);
            });
        }
    };
}

function removeTree(path) {
    try {
        const dir = Gio.File.new_for_path(path);
        const names = [];
        const children = dir.enumerate_children("standard::name",
            Gio.FileQueryInfoFlags.NONE, null);
        let info;
        while ((info = children.next_file(null)) !== null)
            names.push(info.get_name());
        children.close(null);
        names.forEach(function (name) {
            const child = dir.get_child(name);
            try {
                if (child.query_file_type(Gio.FileQueryInfoFlags.NONE,
                        null) === Gio.FileType.DIRECTORY)
                    removeTree(child.get_path());
                else
                    child.delete(null);
            } catch (ignored) {
            }
        });
        dir.delete(null);
    } catch (ignored) {
    }
}

/* ------------------------------------------------------------------ *
 * Workspace ids and names
 * ------------------------------------------------------------------ */

suite("workspace ids and names");
(function () {
    eq("id is trimmed", W.normalizeWorkspaceId("  ws-1  "), "ws-1");
    eq("id keeps dots and at signs",
        W.normalizeWorkspaceId("work@home.1"), "work@home.1");
    eq("id rejects empty", W.normalizeWorkspaceId("   "), null);
    eq("id rejects a colon", W.normalizeWorkspaceId("a:b"), null);
    eq("id rejects non-strings", W.normalizeWorkspaceId(7), null);
    eq("id rejects overlong values",
        W.normalizeWorkspaceId(new Array(W.WORKSPACE_ID_MAX + 2).join("x")), null);

    check("validate id reports the colon",
        W.validateWorkspaceId("a:b").error.indexOf("colon") !== -1);
    eq("validate id returns the normalized value",
        W.validateWorkspaceId("  ws-1 ").id, "ws-1");

    eq("name is trimmed", W.normalizeWorkspaceName("  Main  "), "Main");
    eq("name may contain a colon",
        W.normalizeWorkspaceName("Work: one"), "Work: one");
    eq("name rejects control characters",
        W.normalizeWorkspaceName("a\nb"), null);
    eq("name rejects overlong values",
        W.normalizeWorkspaceName(new Array(W.WORKSPACE_NAME_MAX + 2).join("n")),
        null);

    const namesProvider = makeProvider({
        "workspace-names": strv(["  Main  ", "Work: two"])
    });
    const names = W.readWorkspaceNames({
        workspaceNamesProvider: namesProvider
    });
    check("workspace names read", names.ok, names.error);
    eq("workspace names are normalized", names.names, ["Main", "Work: two"]);

    const listed = W.listWorkspaces({
        settingsProvider: baseProvider(),
        workspaceNamesProvider: namesProvider
    });
    check("workspace list reads", listed.ok, listed.error);
    check("workspace support is reported installed", listed.installed);
    eq("workspace list ids", listed.workspaces.map(function (workspace) {
        return workspace.id;
    }), ["ws1", "ws2"]);
    eq("workspace list names", listed.workspaces.map(function (workspace) {
        return workspace.name;
    }), ["Main", "Work: two"]);

    const noIds = W.readWorkspaceIds({
        settingsProvider: makeProvider({})
    });
    check("missing workspace-ids is not installed",
        !noIds.ok && !noIds.available);
    eq("missing workspace-ids message", noIds.error,
        "Cinnamon workspace profile support is not installed");
})();

/* ------------------------------------------------------------------ *
 * Applet entry parsing
 * ------------------------------------------------------------------ */

suite("workspace applet entries");
(function () {
    const raw = "ws1:panel2:right:3:clock@curb:7";
    const parsed = W.parseWorkspaceAppletEntry(raw);
    check("entry parses", parsed.ok, parsed.error);
    eq("entry fields", [
        parsed.entry.workspaceId,
        parsed.entry.panelId,
        parsed.entry.zone,
        parsed.entry.order,
        parsed.entry.uuid,
        parsed.entry.instanceId,
        parsed.entry.overrides
    ], ["ws1", 2, "right", 3, "clock@curb", "7", null]);
    eq("entry serializes back", W.serializeWorkspaceAppletEntry(parsed.entry),
        raw);

    const withOverrides = "ws1:panel1:left:0:menu@cinnamon.org:1:scale:1.25";
    const overrideParsed = W.parseWorkspaceAppletEntry(withOverrides);
    check("overrides parse", overrideParsed.ok, overrideParsed.error);
    eq("override tail keeps colons", overrideParsed.entry.overrides,
        "scale:1.25");
    eq("overrides round-trip", W.serializeWorkspaceAppletEntry(
        overrideParsed.entry), withOverrides);
    eq("mirror form drops the workspace",
        W.serializeWorkspaceAppletMirrorEntry(overrideParsed.entry),
        "panel1:left:0:menu@cinnamon.org:1:scale:1.25");

    eq("an empty override array means no overrides",
        W.serializeWorkspaceAppletEntry({
            workspaceId: "ws1",
            panelId: 1,
            zone: "left",
            order: 0,
            uuid: "menu@cinnamon.org",
            instanceId: "0",
            overrides: []
        }), "ws1:panel1:left:0:menu@cinnamon.org:0");

    eq("an empty override tail is dropped",
        W.parseWorkspaceAppletEntry(
            "ws1:panel1:left:0:menu@cinnamon.org:0:").entry.overrides, null);

    const bad = [
        "ws1:panel1:left:0:menu@cinnamon.org",
        "ws1:1:left:0:menu@cinnamon.org:1",
        "ws1:panel1:up:0:menu@cinnamon.org:1",
        "ws1:panel1:left:x:menu@cinnamon.org:1",
        "ws1:panel1:left:0::1",
        "ws1:panel1:left:0:menu@cinnamon.org:x",
        "ws1:panel1:left:0:menu cinnamon:1"
    ];
    bad.forEach(function (raw, index) {
        check("malformed applet entry " + (index + 1) + " is rejected",
            !W.parseWorkspaceAppletEntry(raw).ok);
    });

    const parsedAll = W.parseWorkspaceAppletEntries(APPLET_ROWS);
    eq("all rows parse", parsedAll.entries.length, 3);
    eq("all rows are clean", parsedAll.malformed.length, 0);

    const onlyWs2 = W.parseWorkspaceAppletEntries(APPLET_ROWS, "ws2");
    eq("workspace filter keeps one row", onlyWs2.entries.length, 1);
    eq("workspace filter keeps the right row", onlyWs2.entries[0].uuid,
        "clock@cinnamon.org");

    const withJunk = W.parseWorkspaceAppletEntries(
        APPLET_ROWS.concat(["junk"]), "ws1");
    eq("junk is reported as malformed", withJunk.malformed.length, 1);
    eq("junk is not an entry", withJunk.entries.length, 2);
})();

/* ------------------------------------------------------------------ *
 * Desklet entry parsing
 * ------------------------------------------------------------------ */

suite("workspace desklet entries");
(function () {
    const raw = "ws1:clock@curb:0:-10:20";
    const parsed = W.parseWorkspaceDeskletEntry(raw);
    check("desklet parses", parsed.ok, parsed.error);
    eq("desklet fields", [
        parsed.entry.workspaceId,
        parsed.entry.uuid,
        parsed.entry.instanceId,
        parsed.entry.x,
        parsed.entry.y
    ], ["ws1", "clock@curb", "0", -10, 20]);
    eq("desklet serializes back", W.serializeWorkspaceDeskletEntry(
        parsed.entry), raw);
    eq("desklet mirror form drops the workspace",
        W.serializeWorkspaceDeskletMirrorEntry(parsed.entry),
        "clock@curb:0:-10:20");

    check("four fields are rejected",
        !W.parseWorkspaceDeskletEntry("ws1:clock@curb:0:10").ok);
    check("non-numeric coordinates are rejected",
        !W.parseWorkspaceDeskletEntry("ws1:clock@curb:0:x:10").ok);

    const parsedAll = W.parseWorkspaceDeskletEntries(DESKLET_ROWS, "ws2");
    eq("desklet filter keeps one row", parsedAll.entries.length, 1);
    eq("desklet filter keeps negative coordinates",
        [parsedAll.entries[0].x, parsedAll.entries[0].y], [-5, 10]);
})();

/* ------------------------------------------------------------------ *
 * Capture
 * ------------------------------------------------------------------ */

suite("capture");
(function () {
    const provider = baseProvider();
    const applets = W.captureWorkspaceApplets("ws1",
        { settingsProvider: provider });
    check("applets capture", applets.ok, applets.error);
    eq("applets capture count", applets.entries.length, 2);
    check("capture only keeps the target workspace",
        applets.entries.every(function (entry) {
            return entry.workspaceId === "ws1";
        }));

    const desklets = W.captureWorkspaceDesklets("ws2",
        { settingsProvider: provider });
    check("desklets capture", desklets.ok, desklets.error);
    eq("desklets capture count", desklets.entries.length, 1);

    const missing = makeProvider({
        "workspace-ids": strv(["ws1"])
    });
    const unavailable = W.captureWorkspaceApplets("ws1",
        { settingsProvider: missing });
    check("missing key is reported as unavailable",
        !unavailable.ok && !unavailable.available);
    check("missing key names the applet key",
        unavailable.error.indexOf("workspace-applets") !== -1,
        unavailable.error);

    const badId = W.captureWorkspaceApplets("bad:id",
        { settingsProvider: provider });
    check("invalid workspace id is rejected", !badId.ok);

    const mirrorOnly = makeProvider({
        "workspace-ids": strv(["ws1", "ws2"]),
        "enabled-applets": strv(["panel1:left:0:menu@cinnamon.org:0"]),
        "enabled-desklets": strv(["clock@curb:0:1:2"])
    });
    const fallback = W.captureWorkspaceApplets("ws1",
        { settingsProvider: mirrorOnly });
    check("first workspace falls back to the enabled mirror", fallback.ok,
        fallback.error);
    eq("fallback source is the enabled list", fallback.source,
        "enabled-applets");
    eq("fallback entry count", fallback.entries.length, 1);
    eq("fallback entry gains the workspace id",
        fallback.entries[0].workspaceId, "ws1");

    const fallbackDesklets = W.captureWorkspaceDesklets("ws1",
        { settingsProvider: mirrorOnly });
    check("desklet fallback works", fallbackDesklets.ok,
        fallbackDesklets.error);
    eq("desklet fallback source", fallbackDesklets.source,
        "enabled-desklets");

    const emptyWorkspaceKeys = makeProvider({
        "workspace-ids": strv(["ws1", "ws2"]),
        "workspace-applets": strv([]),
        "workspace-desklets": strv([]),
        "enabled-applets": strv(["panel1:left:0:menu@cinnamon.org:0"]),
        "enabled-desklets": strv(["clock@curb:0:1:2"])
    });
    const emptyFallback = W.captureWorkspaceApplets("ws1",
        { settingsProvider: emptyWorkspaceKeys });
    check("first workspace reads the mirror when the workspace key is empty",
        emptyFallback.ok, emptyFallback.error);
    eq("empty-key fallback source", emptyFallback.source, "enabled-applets");
    eq("empty-key fallback count", emptyFallback.entries.length, 1);
    const emptyDeskletFallback = W.captureWorkspaceDesklets("ws1",
        { settingsProvider: emptyWorkspaceKeys });
    eq("empty-key desklet fallback source", emptyDeskletFallback.source,
        "enabled-desklets");
    const emptySecond = W.captureWorkspaceApplets("ws2",
        { settingsProvider: emptyWorkspaceKeys });
    check("a non-first workspace can be empty", emptySecond.ok,
        emptySecond.error);
    eq("a non-first empty workspace has no entries", emptySecond.entries.length, 0);

    const noSecondFallback = W.captureWorkspaceApplets("ws2",
        { settingsProvider: mirrorOnly });
    check("only the first workspace has a mirror fallback",
        !noSecondFallback.ok);
})();

/* ------------------------------------------------------------------ *
 * Profile building and validation
 * ------------------------------------------------------------------ */

suite("profile building");
(function () {
    let clock = "2026-01-01T00:00:00+00:00";
    const ids = ["generated-1", "generated-2", "generated-3"];
    W.setDependencies({
        now: function () { return clock; },
        newId: function () { return ids.shift() || "generated-fallback"; }
    });

    const provider = baseProvider();
    const captured = W.captureWorkspaceApplets("ws1",
        { settingsProvider: provider });

    const built = W.buildAppletProfile({
        id: "app-main",
        name: "  Main applets  ",
        workspaceId: "ws1",
        entries: captured.entries,
        configs: [sampleConfig()]
    });
    check("applet profile builds", built.ok, built.errors.join("; "));
    eq("profile name is trimmed", built.profile.name, "Main applets");
    eq("profile schema version", built.profile.schemaVersion, 1);
    eq("profile type", built.profile.type, "applet");
    eq("profile workspace", built.profile.workspaceId, "ws1");
    eq("profile entry count", built.profile.entries.length, 2);
    eq("profile config count", built.profile.configs.length, 1);
    eq("profile timestamps match the injected clock",
        [built.profile.createdAt, built.profile.updatedAt],
        [clock, clock]);

    const generated = W.buildAppletProfile({
        name: "Generated",
        workspaceId: "ws1",
        entries: []
    });
    check("generated profile builds", generated.ok,
        generated.errors.join("; "));
    eq("generated profile gets an id", generated.profile.id, "generated-1");

    const desklet = W.buildDeskletProfile({
        id: "desk-main",
        name: "Main desklets",
        workspaceId: "ws2",
        entries: W.captureWorkspaceDesklets("ws2",
            { settingsProvider: provider }).entries
    });
    check("desklet profile builds", desklet.ok, desklet.errors.join("; "));
    eq("desklet profile type", desklet.profile.type, "desklet");
    eq("desklet profile entry count", desklet.profile.entries.length, 1);

    const noName = W.buildAppletProfile({
        id: "no-name",
        workspaceId: "ws1",
        entries: []
    });
    check("missing name is rejected", !noName.ok);

    const composed = W.captureWorkspaceProfile("applet", "ws1", {
        settingsProvider: provider,
        id: "composed-1",
        name: "Composed"
    });
    check("capture and build compose", composed.ok,
        composed.errors.join("; "));
    eq("composed profile entries", composed.profile.entries.length, 2);
    eq("composed profile source", composed.source, "workspace-applets");

    const composedConfig = W.captureWorkspaceProfile("applet", "ws1", {
        settingsProvider: provider,
        id: "composed-2",
        name: "Composed config",
        captureConfigs: function () { return [sampleConfig()]; }
    });
    check("config capture hook runs", composedConfig.ok,
        composedConfig.errors.join("; "));
    eq("captured config is stored", composedConfig.profile.configs.length, 1);

    const mismatch = W.buildAppletProfile({
        id: "mismatch",
        name: "Mismatch",
        workspaceId: "ws1",
        entries: [captured.entries[0], {
            workspaceId: "ws2",
            panelId: 2,
            zone: "right",
            order: 0,
            uuid: "clock@cinnamon.org",
            instanceId: "3",
            overrides: null
        }]
    });
    check("cross-workspace entry is rejected", !mismatch.ok);
    check("cross-workspace error is specific",
        mismatch.errors.join("; ").indexOf("another workspace") !== -1);

    W.resetDependencies();
})();

suite("profile validation");
(function () {
    const provider = baseProvider();
    const profile = W.buildAppletProfile({
        id: "valid-1",
        name: "Valid",
        workspaceId: "ws1",
        entries: W.captureWorkspaceApplets("ws1",
            { settingsProvider: provider }).entries,
        configs: [sampleConfig()]
    }).profile;

    check("valid profile passes", W.validateWorkspaceProfile(profile).ok);

    function clone() {
        return JSON.parse(JSON.stringify(profile));
    }

    const newer = clone();
    newer.schemaVersion = 2;
    check("newer schema is rejected", !W.validateWorkspaceProfile(newer).ok);

    const wrongType = clone();
    wrongType.type = "panel";
    check("unknown type is rejected",
        !W.validateWorkspaceProfile(wrongType).ok);

    const wrongWorkspace = clone();
    wrongWorkspace.entries[0].workspaceId = "ws2";
    check("foreign entry is rejected",
        !W.validateWorkspaceProfile(wrongWorkspace).ok);

    const badName = clone();
    badName.name = "   ";
    check("empty name is rejected", !W.validateWorkspaceProfile(badName).ok);

    const badConfig = clone();
    badConfig.configs = [{ uuid: "clock@curb" }];
    check("bad config is rejected",
        !W.validateWorkspaceProfile(badConfig).ok);

    const foreignConfigPath = clone();
    foreignConfigPath.configs[0].relativePath = "other@curb/0.json";
    check("config path must be owned by its uuid",
        !W.validateWorkspaceProfile(foreignConfigPath).ok);

    const badSha = clone();
    badSha.configs[0].sha256 = "not-a-digest";
    check("bad config digest is rejected",
        !W.validateWorkspaceProfile(badSha).ok);

    const duplicate = clone();
    duplicate.entries = [profile.entries[0], profile.entries[0]];
    const duplicateResult = W.validateWorkspaceProfile(duplicate);
    check("duplicate entries only warn", duplicateResult.ok);
    eq("duplicate warning count", duplicateResult.warnings.length, 1);

    const missingTimestamp = clone();
    missingTimestamp.createdAt = "";
    check("missing timestamp is rejected",
        !W.validateWorkspaceProfile(missingTimestamp).ok);
})();

/* ------------------------------------------------------------------ *
 * Modified detection
 * ------------------------------------------------------------------ */

suite("modified detection");
(function () {
    const provider = baseProvider();
    const capture = W.captureWorkspaceApplets("ws1",
        { settingsProvider: provider });
    const profile = W.buildAppletProfile({
        id: "modified-1",
        name: "Current",
        workspaceId: "ws1",
        entries: capture.entries
    }).profile;

    check("same entries are not modified",
        !W.isWorkspaceProfileModified(profile, capture.entries));
    check("order does not matter", !W.isWorkspaceProfileModified(profile,
        capture.entries.slice().reverse()));
    check("a capture result object is accepted",
        !W.isWorkspaceProfileModified(profile, { entries: capture.entries }));

    const extra = capture.entries.concat([{
        workspaceId: "ws1",
        panelId: 2,
        zone: "center",
        order: 0,
        uuid: "weather@curb",
        instanceId: "9",
        overrides: null
    }]);
    check("an added entry is modified",
        W.isWorkspaceProfileModified(profile, extra));
    const added = W.compareWorkspaceEntries("applet", profile.entries, extra);
    eq("added entry is listed", added.added.length, 1);
    eq("nothing is listed as removed", added.removed.length, 0);

    const removed = W.compareWorkspaceEntries("applet", profile.entries,
        [capture.entries[0]]);
    check("a removed entry is modified", removed.modified);
    eq("removed entry is listed", removed.removed.length, 1);

    const otherWorkspace = capture.entries.concat([{
        workspaceId: "ws2",
        panelId: 2,
        zone: "right",
        order: 0,
        uuid: "clock@cinnamon.org",
        instanceId: "3",
        overrides: null
    }]);
    check("other workspaces are ignored",
        !W.isWorkspaceProfileModified(profile, otherWorkspace));

    const duplicate = W.compareWorkspaceEntries("applet", profile.entries,
        capture.entries.concat([capture.entries[0]]));
    check("a duplicate is an addition", duplicate.modified &&
        duplicate.added.length === 1);
})();

/* ------------------------------------------------------------------ *
 * Apply
 * ------------------------------------------------------------------ */

suite("apply");
(function () {
    W.resetDependencies();

    const provider = baseProvider();
    const profile = W.buildAppletProfile({
        id: "apply-1",
        name: "Apply me",
        workspaceId: "ws1",
        entries: W.captureWorkspaceApplets("ws1",
            { settingsProvider: provider }).entries
    }).profile;

    const result = W.applyWorkspaceProfile(profile,
        { settingsProvider: provider });
    check("apply succeeds", result.ok, result.error);
    eq("both keys are written", result.writtenKeys.sort(),
        ["enabled-applets", "workspace-applets"]);

    const rows = readRows(provider, "workspace-applets");
    eq("first workspace rows leave the workspace key", rows.length, 1);
    check("the other workspace is preserved",
        rows.indexOf("ws2:panel2:right:0:clock@cinnamon.org:3") !== -1);
    check("first workspace entries are not duplicated in the workspace key",
        rows.every(row => !row.startsWith("ws1:")), rows);

    eq("the first workspace mirror is rewritten",
        readRows(provider, "enabled-applets"),
        ["panel1:left:0:menu@cinnamon.org:0",
            "panel1:center:1:calendar@cinnamon.org:2:scale:1.25"]);

    const ws2Provider = baseProvider();
    const beforeMirror = readRows(ws2Provider, "enabled-applets");
    const ws2Profile = W.buildAppletProfile({
        id: "apply-2",
        name: "Second",
        workspaceId: "ws2",
        entries: W.captureWorkspaceApplets("ws2",
            { settingsProvider: ws2Provider }).entries
    }).profile;
    const ws2Result = W.applyWorkspaceProfile(ws2Profile,
        { settingsProvider: ws2Provider });
    check("second workspace applies", ws2Result.ok, ws2Result.error);
    eq("second workspace leaves the mirror alone",
        readRows(ws2Provider, "enabled-applets"), beforeMirror);
    check("second workspace does not write the mirror key",
        ws2Provider.writes.indexOf("enabled-applets") === -1);

    const deskletProvider = baseProvider();
    const deskletProfile = W.buildDeskletProfile({
        id: "apply-3",
        name: "Desklets",
        workspaceId: "ws1",
        entries: W.captureWorkspaceDesklets("ws1",
            { settingsProvider: deskletProvider }).entries
    }).profile;
    const deskletResult = W.applyWorkspaceProfile(deskletProfile,
        { settingsProvider: deskletProvider });
    check("desklet profile applies", deskletResult.ok,
        deskletResult.error);
    eq("desklet mirror is rewritten",
        readRows(deskletProvider, "enabled-desklets"),
        ["clock@curb:0:100:200"]);

    const junkProvider = makeProvider({
        "workspace-ids": strv(["ws1", "ws2"]),
        "workspace-applets": strv([
            "garbage",
            "ws1:panel1:left:0:menu@cinnamon.org:0",
            "ws2:panel2:right:0:clock@cinnamon.org:3"
        ]),
        "enabled-applets": strv(["panel1:left:0:menu@cinnamon.org:0"])
    });
    const junkProfile = W.buildAppletProfile({
        id: "apply-4",
        name: "One",
        workspaceId: "ws1",
        entries: [{
            workspaceId: "ws1",
            panelId: 1,
            zone: "left",
            order: 0,
            uuid: "menu@cinnamon.org",
            instanceId: "0",
            overrides: null
        }]
    }).profile;
    const junkResult = W.applyWorkspaceProfile(junkProfile,
        { settingsProvider: junkProvider });
    check("apply with a malformed row succeeds", junkResult.ok,
        junkResult.error);
    eq("malformed row is preserved at the front",
        readRows(junkProvider, "workspace-applets")[0], "garbage");

    const clearProvider = baseProvider();
    const clearResult = W.clearWorkspaceEntries("applet", "ws1",
        { settingsProvider: clearProvider });
    check("clear succeeds", clearResult.ok, clearResult.error);
    eq("clear keeps the other workspace",
        readRows(clearProvider, "workspace-applets"),
        ["ws2:panel2:right:0:clock@cinnamon.org:3"]);
    eq("clear empties the first workspace mirror",
        readRows(clearProvider, "enabled-applets"), []);

    const missingProvider = makeProvider({
        "workspace-ids": strv(["ws1"])
    });
    const missingResult = W.applyWorkspaceProfile(profile,
        { settingsProvider: missingProvider });
    check("apply without the workspace key fails", !missingResult.ok);
    check("apply failure names the key",
        missingResult.error.indexOf("workspace-applets") !== -1,
        missingResult.error);

    const noIdsProvider = makeProvider({
        "workspace-applets": strv(APPLET_ROWS),
        "enabled-applets": strv([])
    });
    const explicitIndex = W.applyWorkspaceProfile(profile, {
        settingsProvider: noIdsProvider,
        workspaceIndex: 0
    });
    check("explicit workspace index applies", explicitIndex.ok,
        explicitIndex.error);
    eq("explicit index updates the mirror",
        readRows(noIdsProvider, "enabled-applets").length, 2);
    eq("explicit index removes first workspace rows from the workspace key",
        readRows(noIdsProvider, "workspace-applets"),
        ["ws2:panel2:right:0:clock@cinnamon.org:3"]);

    const missingEntries = W.applyWorkspaceEntries("applet", "ws1",
        undefined, { settingsProvider: baseProvider() });
    check("apply requires an entries array", !missingEntries.ok);
})();

/* ------------------------------------------------------------------ *
 * Profile files
 * ------------------------------------------------------------------ */

suite("profile files");
(function () {
    const DIR = "/virtual/config/cinnamon-panel-profiles/workspace-profiles";
    const ops = makeFileOps();
    let clock = "2026-02-01T00:00:00+00:00";
    const ids = ["copy-1", "copy-2"];
    W.setDependencies({
        workspaceProfilesDir: DIR,
        fileOps: ops,
        now: function () { return clock; },
        newId: function () { return ids.shift() || "generated"; }
    });

    eq("profile directory is injectable", W.workspaceProfilesDir(), DIR);
    eq("profile path is id based", W.workspaceProfilePath("p1"),
        DIR + "/p1.json");
    eq("unsafe ids do not get a path", W.workspaceProfilePath("../p1"), null);
    eq("dot ids do not get a path", W.workspaceProfilePath(".."), null);

    const provider = baseProvider();
    const profile = W.buildAppletProfile({
        id: "p1",
        name: "Saved",
        workspaceId: "ws1",
        entries: W.captureWorkspaceApplets("ws1",
            { settingsProvider: provider }).entries
    }).profile;

    const saved = W.saveWorkspaceProfile(profile);
    check("profile saves", saved.ok, saved.error);
    eq("file lands under the profile directory", saved.path,
        DIR + "/p1.json");
    check("file contents are JSON", (function () {
        try {
            return JSON.parse(ops.files[DIR + "/p1.json"]) !== null;
        } catch (ignored) {
            return false;
        }
    })());

    const loaded = W.loadWorkspaceProfile("p1");
    check("profile loads", loaded.ok, loaded.error);
    eq("loaded name", loaded.profile.name, "Saved");
    eq("loaded entries", loaded.profile.entries.length, 2);

    const listed = W.listWorkspaceProfiles();
    eq("listing finds one profile", listed.length, 1);
    check("listing marks it valid", listed[0].valid);

    ops.files[DIR + "/broken.json"] = "{not json";
    const brokenList = W.listWorkspaceProfiles();
    eq("broken files are listed too", brokenList.length, 2);
    const broken = brokenList.filter(function (entry) {
        return entry.id === "broken";
    })[0];
    check("broken file is marked invalid", broken && !broken.valid);
    delete ops.files[DIR + "/broken.json"];

    clock = "2026-02-02T00:00:00+00:00";
    const copied = W.copyWorkspaceProfile("p1", "Copy");
    check("copy succeeds", copied.ok, copied.error);
    eq("copy gets a new id", copied.profile.id, "copy-1");
    eq("copy gets the new name", copied.profile.name, "Copy");
    eq("copy gets fresh timestamps", copied.profile.createdAt, clock);
    eq("copy keeps entries", copied.profile.entries.length, 2);
    eq("original name is untouched", W.loadWorkspaceProfile("p1").profile.name,
        "Saved");

    clock = "2026-02-03T00:00:00+00:00";
    const renamed = W.renameWorkspaceProfile("p1", "Renamed");
    check("rename succeeds", renamed.ok, renamed.error);
    eq("rename keeps the id", renamed.profile.id, "p1");
    eq("rename changes the name", renamed.profile.name, "Renamed");
    eq("rename refreshes updatedAt", renamed.profile.updatedAt, clock);
    eq("rename keeps createdAt", renamed.profile.createdAt,
        "2026-02-01T00:00:00+00:00");
    check("rename does not create another file",
        Object.keys(ops.files).filter(function (path) {
            return path.indexOf(DIR + "/") === 0;
        }).length === 2);

    const deleted = W.deleteWorkspaceProfile("copy-1");
    check("delete succeeds", deleted.ok, deleted.error);
    check("deleted file is gone",
        !Object.prototype.hasOwnProperty.call(ops.files, DIR + "/copy-1.json"));
    check("deleting again fails", !W.deleteWorkspaceProfile("copy-1").ok);

    const invalidSave = W.saveWorkspaceProfile({ schemaVersion: 1 });
    check("invalid profiles do not save", !invalidSave.ok);

    W.resetDependencies();
})();

/* ------------------------------------------------------------------ *
 * Default file IO (real temp directory, injected path)
 * ------------------------------------------------------------------ */

suite("default file IO");
(function () {
    let dir = null;
    try {
        dir = GLib.dir_make_tmp("pp-workspace-profiles-XXXXXX");
        W.setDependencies({
            workspaceProfilesDir: dir,
            now: function () { return "2026-03-01T00:00:00+00:00"; }
        });
        const profile = W.buildAppletProfile({
            id: "real-1",
            name: "Real",
            workspaceId: "ws1",
            entries: W.captureWorkspaceApplets("ws1",
                { settingsProvider: baseProvider() }).entries
        }).profile;

        const saved = W.saveWorkspaceProfile(profile);
        check("default file ops save", saved.ok, saved.error);
        const path = dir + "/real-1.json";
        check("default file ops create the file",
            Gio.File.new_for_path(path).query_exists(null));
        const info = Gio.File.new_for_path(path).query_info("unix::mode",
            Gio.FileQueryInfoFlags.NONE, null);
        eq("profile file is private",
            info.get_attribute_uint32("unix::mode") & 0o777, 0o600);

        const loaded = W.loadWorkspaceProfile("real-1");
        check("default file ops load", loaded.ok, loaded.error);
        eq("default file ops round-trip entries",
            loaded.profile.entries.length, 2);

        const renamed = W.renameWorkspaceProfile("real-1", "Real renamed");
        check("default file ops rename", renamed.ok, renamed.error);
        eq("default file ops rename persists",
            W.loadWorkspaceProfile("real-1").profile.name, "Real renamed");

        const deleted = W.deleteWorkspaceProfile("real-1");
        check("default file ops delete", deleted.ok, deleted.error);
        check("default file ops remove the file",
            !Gio.File.new_for_path(path).query_exists(null));
    } finally {
        if (dir)
            removeTree(dir);
        W.resetDependencies();
    }
})();

/* ------------------------------------------------------------------ *
 * Integration wiring
 * ------------------------------------------------------------------ */

suite("settings integration");
(function () {
    const decoder = new TextDecoder("utf-8");
    const [schemaOk, schemaBytes] = GLib.file_get_contents(
        APPLET_DIR + "/settings-schema.json");
    let schema = null;
    try {
        schema = schemaOk ? JSON.parse(decoder.decode(schemaBytes)) : null;
    } catch (ignored) {
        schema = null;
    }
    check("settings schema parses", schema !== null);
    const widget = schema ? schema["workspace-profiles"] : null;
    check("workspace widget is registered", !!widget);
    eq("workspace widget file", widget ? widget.file : null,
        "workspaceProfilesWidget.py");
    eq("workspace widget class", widget ? widget.widget : null,
        "WorkspaceProfilesWidget");

    const [appletOk, appletBytes] = GLib.file_get_contents(
        APPLET_DIR + "/applet.js");
    const appletSource = appletOk ? decoder.decode(appletBytes) : "";
    check("menu entry is present",
        appletSource.indexOf("Workspace profiles") !== -1);

    const [widgetOk, widgetBytes] = GLib.file_get_contents(
        APPLET_DIR + "/workspaceProfilesWidget.py");
    const widgetSource = widgetOk ? decoder.decode(widgetBytes) : "";
    check("widget carries the not-installed message",
        widgetSource.indexOf(
            "Cinnamon workspace profile support is not installed") !== -1);
    check("widget offers the four workspace actions",
        ["Capture applets", "Capture desklets", "Apply", "Clear"].every(
            function (label) {
                return widgetSource.indexOf(label) !== -1;
            }));
})();

/* ------------------------------------------------------------------ *
 * Summary
 * ------------------------------------------------------------------ */

print("\n" + passed + " passed, " + failures.length + " failed");
if (failures.length > 0) {
    failures.forEach(function (failure) {
        printerr("FAILED: " + failure);
    });
    System.exit(1);
}
System.exit(0);
