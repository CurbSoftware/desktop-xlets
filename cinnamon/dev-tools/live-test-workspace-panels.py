#!/usr/bin/env python3
"""Live acceptance test for the CurbSoftware workspace panel core.

Run this against a running patched Cinnamon 6.6.9 session. It uses the
org.Cinnamon Eval DBus method, appends its own empty workspaces, and never
removes or reorders a workspace that existed before the run. Settings that
the test touches are captured first and restored in a finally block.

    python3 dev-tools/live-test-workspace-panels.py

Exit codes: 0 pass, 1 failure, 2 not run on a patched core.
"""
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from cinnamon_eval import ev  # noqa: E402

CORE_MARKER = "/usr/share/cinnamon/curb-workspace-panels/VERSION"
SETTINGS_KEYS = (
    "workspace-ids",
    "workspace-applets",
    "workspace-desklets",
    "workspace-global-visibility",
    "enabled-applets",
    "enabled-desklets",
)

passed = 0
failures = []
blocked = []
suite_name = ""


def suite(name):
    global suite_name
    suite_name = name
    print("\n" + name)


def check(label, condition, detail=None):
    global passed
    if detail is not None:
        detail = str(detail)
    if condition:
        passed += 1
        print("  PASS " + label)
    else:
        failures.append("%s / %s%s" % (suite_name, label, " -- " + detail if detail else ""))
        print("  FAIL " + label + (" -- " + detail if detail else ""))


def eq(label, actual, expected):
    check(label, actual == expected, "got %r, want %r" % (actual, expected))


def block(label, detail):
    blocked.append("%s / %s -- %s" % (suite_name, label, detail))
    print("  BLOCKED " + label + " -- " + detail)


def js(code):
    ok, value = ev(code)
    if not ok:
        raise RuntimeError("JS error: " + value)
    return json.loads(value) if value else None


def js_soft(code):
    return ev(code)


def wait_for(predicate, what, timeout=5.0, interval=0.1):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        try:
            last = predicate()
        except Exception as error:
            last = "error: %s" % error
        if last is True:
            return True
        time.sleep(interval)
    check(what, False, "last value %r" % (last,))
    return False


def get_strv(key):
    return js("global.settings.get_strv(%s)" % json.dumps(key))


def set_strv(key, values):
    js("global.settings.set_strv(%s, %s); true"
       % (json.dumps(key), json.dumps(values)))


def workspace_count():
    return js("global.workspace_manager.n_workspaces")


def active_index():
    return js("global.workspace_manager.get_active_workspace_index()")


def activate(index):
    js("global.workspace_manager.get_workspace_by_index(%d)"
       ".activate(global.get_current_time()); true" % index)


def applet_defs():
    return js(
        "imports.ui.appletManager.getDefinitions().map("
        "d => ({ws:d.workspaceId, uuid:d.real_uuid, id:String(d.applet_id), "
        "loaded:!!d.applet, visible:d.applet ? d.applet.actor.visible : null}))")


def desklet_defs():
    return js(
        "imports.ui.deskletManager.getDefinitions().map("
        "d => ({ws:d.workspaceId, uuid:d.uuid, id:String(d.desklet_id), "
        "loaded:!!d.desklet, visible:d.desklet ? d.desklet.actor.visible : null}))")


def next_id(key):
    return js("global.settings.get_int(%s)" % json.dumps(key))


def bump_id(key):
    js("global.settings.set_int(%s, global.settings.get_int(%s) + 1); true"
       % (json.dumps(key), json.dumps(key)))


def defs_for_workspace(items, workspace_id):
    return [item for item in items if item["ws"] == workspace_id]


def visibility(items, workspace_id):
    return {item["uuid"] + ":" + item["id"]: item["visible"]
            for item in items if item["ws"] == workspace_id and item["loaded"]}


def append_workspace():
    before = workspace_count()
    js("global.workspace_manager.append_new_workspace(false, global.get_current_time()); true")
    wait_for(lambda: workspace_count() == before + 1,
             "workspace count grows", timeout=2.0)
    return before


def remove_workspace(index):
    js("let wm=global.workspace_manager;"
       "wm.remove_workspace(wm.get_workspace_by_index(%d), global.get_current_time()); true"
       % index)


def main():
    if not os.path.isfile(CORE_MARKER):
        print("BLOCKED this session does not have the CurbSoftware core marker")
        print("Install the core packages, restart Cinnamon, then rerun.")
        return 2

    ok, value = js_soft("typeof imports.ui.main.getWorkspaceIds === 'function'")
    if not ok or json.loads(value) is not True:
        print("BLOCKED the running Cinnamon has no Main.getWorkspaceIds")
        return 2

    original = {
        "count": workspace_count(),
        "active": active_index(),
        "ids": js("imports.ui.main.getWorkspaceIds()"),
        "names": js("Array.from({length: global.workspace_manager.n_workspaces},"
                    " (_, i) => imports.ui.main.getWorkspaceName(i))"),
    }
    for key in SETTINGS_KEYS:
        original[key] = get_strv(key)

    added_count = 0
    test_ids = []
    applet_entry = None
    desklet_entry = None
    global_entry = None

    try:
        suite("stable workspace IDs")
        count = workspace_count()
        ids = js("imports.ui.main.getWorkspaceIds()")
        eq("one id per workspace", len(ids), count)
        check("all ids are unique", len(set(ids)) == len(ids), ids)
        check("all ids use the ws- prefix", all(i.startswith("ws-") for i in ids), ids)
        eq("workspace-ids setting matches the live list", get_strv("workspace-ids"), ids)
        eq("workspace id by index", js("imports.ui.main.getWorkspaceId(0)"), ids[0])
        eq("active-workspace-id tracks the active workspace",
           js("global.settings.get_string('active-workspace-id')"),
           ids[active_index()])

        suite("workspace applet and desklet isolation")
        append_workspace()
        added_count += 1
        workspace_b = js("imports.ui.main.getWorkspaceId(%d)" % (count))
        test_ids.append(workspace_b)
        activate(count)
        wait_for(lambda: active_index() == count, "switched to the appended workspace")
        eq("active id follows the switch",
           js("global.settings.get_string('active-workspace-id')"), workspace_b)

        applet_uuid = "calendar@cinnamon.org"
        applet_available = js(
            "imports.ui.extension.getExtension(%s) != null" % json.dumps(applet_uuid))
        if applet_available:
            applet_id = next_id("next-applet-id")
            applet_entry = "%s:panel1:right:0:%s:%d" % (workspace_b, applet_uuid, applet_id)
            entries = get_strv("workspace-applets")
            set_strv("workspace-applets", entries + [applet_entry])
            bump_id("next-applet-id")
            wait_for(lambda: any(d["ws"] == workspace_b and d["uuid"] == applet_uuid
                                 and d["id"] == str(applet_id) and d["loaded"]
                                 for d in applet_defs()),
                     "appended applet loads", timeout=6.0)
            vis = visibility(applet_defs(), workspace_b)
            check("appended applet is visible on its workspace",
                  vis.get(applet_uuid + ":" + str(applet_id)) is True, vis)
        else:
            block("applet isolation", "calendar@cinnamon.org is not installed")

        first_id = ids[0]
        first_applets = [d for d in applet_defs()
                         if d["ws"] == first_id and d["loaded"]]
        if first_applets:
            vis = visibility(applet_defs(), first_id)
            non_global = {key: value for key, value in vis.items()
                          if not key.startswith("systray@cinnamon.org:")}
            check("first-workspace applets are hidden on the appended workspace",
                  all(value is False for value in non_global.values()), non_global)
            tray_key = next((key for key in vis
                             if key.startswith("systray@cinnamon.org:")), None)
            check("the global tray stays visible on the appended workspace",
                  tray_key is not None and vis[tray_key] is True, vis)
        else:
            block("first-workspace applet hiding", "no first-workspace applets are loaded")

        first_desklets = [d for d in desklet_defs() if d["ws"] == first_id]
        if first_desklets:
            source = first_desklets[0]
            desklet_id = next_id("next-desklet-id")
            desklet_entry = "%s:%s:%d:%d:%d" % (workspace_b, source["uuid"], desklet_id, 120, 120)
            entries = get_strv("workspace-desklets")
            set_strv("workspace-desklets", entries + [desklet_entry])
            bump_id("next-desklet-id")
            wait_for(lambda: any(d["ws"] == workspace_b and d["uuid"] == source["uuid"]
                                 and d["id"] == str(desklet_id) and d["loaded"]
                                 for d in desklet_defs()),
                     "cloned desklet loads", timeout=6.0)
            vis_b = visibility(desklet_defs(), workspace_b)
            check("workspace desklet is visible on its workspace",
                  vis_b.get(source["uuid"] + ":" + str(desklet_id)) is True, vis_b)
            vis_first = visibility(desklet_defs(), first_id)
            check("first-workspace desklets are hidden on the appended workspace",
                  all(value is False for value in vis_first.values()), vis_first)
        else:
            block("desklet isolation", "no desklet is installed in the first workspace")

        suite("global applet visibility")
        tray = [d for d in applet_defs()
                if d["ws"] == first_id and d["uuid"] == "systray@cinnamon.org"]
        if tray:
            tray_id = tray[0]["id"]
            check("global tray is visible on the appended workspace",
                  tray[0]["visible"] is True, tray[0])
            global_entry = "%s:systray@cinnamon.org:%s:hidden" % (workspace_b, tray_id)
            entries = get_strv("workspace-global-visibility")
            set_strv("workspace-global-visibility", entries + [global_entry])
            activate(original["active"])
            wait_for(lambda: active_index() == original["active"],
                     "left the appended workspace")
            activate(count)
            wait_for(lambda: active_index() == count,
                     "returned to the appended workspace")
            tray_now = [d for d in applet_defs()
                        if d["ws"] == first_id and d["uuid"] == "systray@cinnamon.org"]
            check("per-workspace hide applies to the global tray",
                  bool(tray_now) and tray_now[0]["visible"] is False, tray_now)
            set_strv("workspace-global-visibility", original["workspace-global-visibility"])
        else:
            block("global applet visibility", "systray@cinnamon.org is not present")

        suite("workspace reorder keeps ids and names")
        append_workspace()
        added_count += 1
        second_extra = js("imports.ui.main.getWorkspaceId(%d)" % (count + 1))
        test_ids.append(second_extra)
        ids_before = js("imports.ui.main.getWorkspaceIds()")
        first_index = len(ids_before) - 2
        second_index = len(ids_before) - 1
        js("imports.ui.main.setWorkspaceName(%d, %s); true"
           % (first_index, json.dumps("Curb Test A")))
        js("imports.ui.main.setWorkspaceName(%d, %s); true"
           % (second_index, json.dumps("Curb Test B")))
        time.sleep(0.3)
        names_before = [js("imports.ui.main.getWorkspaceName(%d)" % i)
                        for i in (first_index, second_index)]
        eq("test workspaces carry explicit names", names_before,
           ["Curb Test A", "Curb Test B"])
        check("reorder returns true", js("imports.ui.main.reorderWorkspace(%d, %d)"
                                          % (first_index, second_index)) is True)
        time.sleep(0.4)
        ids_after = js("imports.ui.main.getWorkspaceIds()")
        eq("ids follow the reordered workspaces",
           ids_after[-2:], [ids_before[-1], ids_before[-2]])
        names_after = [js("imports.ui.main.getWorkspaceName(%d)" % i)
                       for i in (first_index, second_index)]
        eq("names follow the reordered workspaces",
           names_after, [names_before[1], names_before[0]])
        check("reorder is reversible",
              js("imports.ui.main.reorderWorkspace(%d, %d)"
                 % (second_index, first_index)) is True)
        time.sleep(0.4)
        eq("ids are back in order",
           js("imports.ui.main.getWorkspaceIds()")[-2:], [ids_before[-2], ids_before[-1]])

        suite("active workspace state")
        activate(original["active"])
        wait_for(lambda: active_index() == original["active"],
                 "returned to the original workspace")
        eq("active id returns to the original",
           js("global.settings.get_string('active-workspace-id')"), original["ids"][original["active"]])
    finally:
        suite("cleanup")
        try:
            if applet_entry is not None:
                set_strv("workspace-applets",
                         [e for e in get_strv("workspace-applets") if e != applet_entry])
            if desklet_entry is not None:
                set_strv("workspace-desklets",
                         [e for e in get_strv("workspace-desklets") if e != desklet_entry])
            if global_entry is not None:
                set_strv("workspace-global-visibility",
                         [e for e in get_strv("workspace-global-visibility")
                          if e != global_entry])
            set_strv("enabled-applets", original["enabled-applets"])
            set_strv("enabled-desklets", original["enabled-desklets"])
            for workspace_id in reversed(test_ids):
                try:
                    index = js("imports.ui.main.getWorkspaceIndexById(%s)"
                               % json.dumps(workspace_id))
                    if isinstance(index, int) and index >= 0:
                        remove_workspace(index)
                        time.sleep(0.25)
                except Exception as error:
                    print("could not remove test workspace %s: %s"
                          % (workspace_id, error))
            js("let s=new imports.gi.Gio.Settings({schema_id:"
               "'org.cinnamon.desktop.wm.preferences'});"
               "s.set_strv('workspace-names', %s); true"
               % json.dumps(original["names"]))
            if workspace_count() > 0:
                activate(min(original["active"], workspace_count() - 1))
            time.sleep(0.3)
            eq("workspace count restored", workspace_count(), original["count"])
            eq("workspace ids restored",
               js("imports.ui.main.getWorkspaceIds()")[:original["count"]],
               original["ids"])
            eq("workspace names restored",
               js("Array.from({length: global.workspace_manager.n_workspaces},"
                  " (_, i) => imports.ui.main.getWorkspaceName(i))"),
               original["names"])
            eq("workspace applets restored", get_strv("workspace-applets"),
               original["workspace-applets"])
            eq("workspace desklets restored", get_strv("workspace-desklets"),
               original["workspace-desklets"])
            eq("enabled applets restored", get_strv("enabled-applets"),
               original["enabled-applets"])
            eq("enabled desklets restored", get_strv("enabled-desklets"),
               original["enabled-desklets"])
        except Exception as error:
            check("cleanup restored the session", False, str(error))
            print("CLEANUP ERROR: " + str(error))
            print("Original values: " + json.dumps(original, indent=2))

    print("\n" + "=" * 60)
    if failures:
        print("%d passed, %d FAILED, %d blocked" % (passed, len(failures), len(blocked)))
        for failure in failures:
            print("  - " + failure)
        for item in blocked:
            print("  BLOCKED " + item)
        return 1
    print("All %d assertions passed (%d blocked)." % (passed, len(blocked)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
