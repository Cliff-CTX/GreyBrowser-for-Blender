"""Shared settings sections, native dialogs, and portable GreyBrowser preferences."""

import atexit
import json
import math
from pathlib import Path
import sys
from uuid import uuid4

import bpy
from bpy.props import StringProperty
from bpy_extras.io_utils import ExportHelper, ImportHelper

SECTIONS = {
    "libraries": ("Libraries", ("scan_policy",)),
    "search": ("Search", ("show_chips", "hide_rules", "generated_tag_file", "excluded_tags")),
    "render": ("Rendering", ("material_renderer", "cycles_displacement", "octane_model")),
    "interface": ("Interface", ("viewport_menu", "experimental_floating", "browser_style", "mapping_panel_style")),
    "gizmo": ("Gizmo", ("mapping_gizmo_style", "mapping_gizmo_size", "mapping_gizmo_lock_size")),
    "thumbnails": ("Thumbnails", ("shared_size", "trim_margins", "thumbnail_scope", "thumbnail_style",
                                  "thumbnail_hdr", "thumbnail_overwrite")),
    "maintenance": ("Maintenance", ("automatic_update_checks",)),
}
LIBRARIES = {
    "QUIXEL": ("quixel_folder", "quixel_resolution"),
    "PBR": ("pbr_folder", "pbr_folder_mode"),
    "POLYHAVEN": ("polyhaven_folder", "polyhaven_tabs", "polyhaven_resolution", "polyhaven_threads",
                  "polyhaven_online", "polyhaven_in_all"),
}
EXTRA = {"maintenance": "repair updates import export cache", "interface": "theme shortcuts keyboard",
         "search": "exclusions tags wildcard", "thumbnails": "generate size", "libraries": "folders paths rescan"}
LABELS = {"cycles_displacement": "Cycles displacement", "octane_model": "Octane shader",
          "material_renderer": "Renderer", "mapping_panel_style": "Controls appearance"}


def browser():
    return sys.modules[__package__]


restoring = False
pending = None


def after(callback):
    def update(owner, context):
        if not restoring:
            callback(owner, context)
            changed(owner, context)
    return update


def changed(_owner, context):
    global pending
    app = browser()
    if restoring or not app.popup_path or not app.background or app.background.closed:
        return
    context.preferences.is_dirty = True
    # Local sizes live in popup-settings.json. Exports still include them.
    pending = snapshot(context, export=False)
    app.background.watch(flush, .35, persistent=True)
    app.refresh_open_browsers()
    app.redraw()


def flush():
    global pending
    if pending is None:
        return
    app = browser()
    path = app.popup_path.with_name("preferences.json")
    try:
        payload = json.dumps(pending, ensure_ascii=False)
        app.library.atomic_write(path.parent, path, lambda p: p.write_text(payload, encoding="utf-8"))
    except OSError as error:
        print(f"GreyBrowser could not save preferences: {error}")
        return
    pending = None


def initialize():
    global restoring
    app = browser()
    atexit.register(flush)
    path = app.popup_path.with_name("preferences.json")
    if pending is None and path.is_file():
        restoring = True
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            apply_config(bpy.context, data)
        except (OSError, ValueError, TypeError, KeyError, OverflowError, RuntimeError) as error:
            print(f"GreyBrowser could not restore preferences: {error}")
        finally:
            restoring = False
    app.restore_popup()


def shutdown():
    flush()
    atexit.unregister(flush)


def fields(section):
    if section in LIBRARIES:
        return LIBRARIES[section]
    return SECTIONS[section][1]


def matches(section, prefs, query):
    if not query.strip():
        return True
    label = browser().LIBRARY_LABELS[section] if section in LIBRARIES else SECTIONS[section][0]
    names = [LABELS.get(k, prefs.bl_rna.properties[k].name) for k in fields(section)]
    return query.strip().casefold() in " ".join([label, *names, EXTRA.get(section, "")]).casefold()


def visible(prefs, query):
    for section in SECTIONS:
        if matches(section, prefs, query) or (section == "libraries" and any(
                matches(source, prefs, query) for source in LIBRARIES)):
            yield section


def flag(section):
    return "prefs_" + section.lower() + "_open"


def draw_section(layout, context, section, query=""):
    app = browser()
    prefs = app.preferences(context)
    layout.operator_context = "INVOKE_DEFAULT"
    layout.use_property_decorate = False
    if section == "libraries":
        app.draw_library_refresh(layout, prefs)
        for source in LIBRARIES:
            if query and not (matches(section, prefs, query) or matches(source, prefs, query)):
                continue
            box = layout.box()
            row = box.row(align=True)
            row.use_property_split = False
            row.alignment = "LEFT"
            opened = bool(query) or getattr(prefs, flag(source))
            row.prop(prefs, flag(source), text="", emboss=False,
                     icon="TRIA_DOWN" if opened else "TRIA_RIGHT")
            enabled = source in prefs.enabled_libraries
            row.operator("greybrowser.toggle_library", text="", emboss=False,
                         icon="CHECKBOX_HLT" if enabled else "CHECKBOX_DEHLT").source = source
            row.prop(prefs, flag(source), text=app.LIBRARY_LABELS[source], emboss=False, toggle=True)
            if opened:
                draw_section(box, context, source)
        return
    if section in LIBRARIES:
        app.draw_library_folder(layout, prefs, section)
        prefs.draw_source_options(layout, section)
        return
    if section == "search":
        layout.prop(prefs, "show_chips")
        prefs.draw_search(layout)
    elif section == "thumbnails":
        layout.prop(context.window_manager.greybrowser, "icon_size", slider=True)
        layout.prop(prefs, "shared_size")
        layout.prop(prefs, "trim_margins")
        prefs.draw_thumbnails(layout)
    elif section == "maintenance":
        app.texture_repair.draw_actions(layout)
        layout.operator("greybrowser.open_cache", icon="FILE_FOLDER")
        row = layout.row(align=True)
        row.operator("greybrowser.export_settings", icon="EXPORT")
        row.operator("greybrowser.import_settings", icon="IMPORT")
        layout.prop(prefs, "automatic_update_checks")
        layout.operator("greybrowser.check_update", text=f"GreyBrowser {app.VERSION} · Check for Updates")
        app.draw_update_offer(layout, context, in_preferences=True)
    else:
        for key in fields(section):
            layout.prop(prefs, key, text=LABELS.get(key, prefs.bl_rna.properties[key].name),
                        slider=key == "mapping_gizmo_size")
        if section == "interface":
            layout.operator("greybrowser.shortcuts", icon="KEYINGSET")
    if section in {"render", "gizmo", "interface", "search", "thumbnails"}:
        layout.operator("greybrowser.reset_section", text="Reset " + SECTIONS[section][0],
                        icon="LOOP_BACK").section = section


class ChooseLibrary(bpy.types.Operator):
    bl_idname = "greybrowser.choose_library"
    bl_label = "Choose Library Folder"
    source: StringProperty(options={"HIDDEN", "SKIP_SAVE"})
    directory: StringProperty(subtype="DIR_PATH", options={"SKIP_SAVE"})

    def invoke(self, context, event):
        if self.source not in LIBRARIES:
            return {"CANCELLED"}
        self.directory = getattr(browser().preferences(context), LIBRARIES[self.source][0])
        context.window_manager.fileselect_add(self)
        return {"RUNNING_MODAL"}

    def execute(self, context):
        app = browser()
        if self.source not in LIBRARIES or not self.directory.strip():
            return {"CANCELLED"}
        prefs = app.preferences(context)
        setattr(prefs, LIBRARIES[self.source][0], self.directory)
        app.ensure_index(context, republish=True)
        return {"FINISHED"}


class Shortcuts(bpy.types.Operator):
    bl_idname = "greybrowser.shortcuts"
    bl_label = "Keyboard Shortcuts"

    def invoke(self, context, event):
        bpy.ops.screen.userpref_show("INVOKE_DEFAULT", section="KEYMAP")
        for window in context.window_manager.windows:
            for area in window.screen.areas:
                if area.type == "PREFERENCES":
                    area.spaces.active.filter_type = "NAME"
                    area.spaces.active.filter_text = "GreyBrowser"
                    area.tag_redraw()
        return {"FINISHED"}


class OpenCache(bpy.types.Operator):
    bl_idname = "greybrowser.open_cache"
    bl_label = "Open Preview Cache Folder"

    def execute(self, context):
        path = bpy.utils.extension_path_user(__package__, path="catalog", create=True)
        return bpy.ops.wm.path_open(filepath=path)


class ResetSection(bpy.types.Operator):
    bl_idname = "greybrowser.reset_section"
    bl_label = "Reset Section to Defaults"
    section: StringProperty(options={"SKIP_SAVE"})

    def invoke(self, context, event):
        return context.window_manager.invoke_confirm(self, event)

    def execute(self, context):
        prefs = browser().preferences(context)
        if self.section not in SECTIONS or self.section in {"libraries", "maintenance"}:
            return {"CANCELLED"}
        for k in fields(self.section):
            setattr(prefs, k, prefs.bl_rna.properties[k].default)
        if self.section == "thumbnails":
            state = context.window_manager.greybrowser
            state.icon_size = state.bl_rna.properties["icon_size"].default
            browser().library_sizes.clear()
            browser().remember_popup(state, context)
        context.preferences.is_dirty = True
        browser().redraw()
        return {"FINISHED"}


def snapshot(context, *, export=True):
    app = browser()
    prefs = app.preferences(context)
    keys = [k for _, group in SECTIONS.values() for k in group]
    keys.extend(k for group in LIBRARIES.values() for k in group)
    keys.extend(flag(section) for section in (*SECTIONS, *LIBRARIES))
    values = {k: getattr(prefs, k) for k in keys}
    colors = prefs.theme_colors
    theme = {k: list(getattr(colors, k)) if k in app.theme.COLOR_LABELS else getattr(colors, k)
             for k in (*app.theme.COLOR_LABELS, *app.theme.LAYOUT_FIELDS, "show_library")}
    data = dict(format="GreyBrowser Settings 1", preferences=values, theme=theme,
                enabled=sorted(prefs.enabled_libraries), folders=[[f.directory, f.mode] for f in prefs.pbr_folders])
    data["folder_ids"] = [f.identifier for f in prefs.pbr_folders]
    if export:
        data.update(size=context.window_manager.greybrowser.icon_size, library_sizes=app.library_sizes.copy())
    return data


def restore_folders(app, prefs, data):
    # Asset keys include the folder ID. Never change it for a retained root,
    # even when an import reorders the list or changes the folder's mode.
    existing = {app.folder_path(f.directory): f.identifier for f in prefs.pbr_folders}
    saved = data.get("folder_ids")
    used = set(existing.values())
    prefs.pbr_folders.clear()
    for index, (path, mode) in enumerate(data["folders"]):
        identifier = existing.pop(app.folder_path(path), None)
        if not identifier and isinstance(saved, list) and index < len(saved):
            candidate = saved[index]
            if (isinstance(candidate, str) and len(candidate) == 32 and candidate not in used
                    and all(c in "0123456789abcdef" for c in candidate)):
                identifier = candidate
        folder = prefs.pbr_folders.add()
        folder.identifier = identifier or uuid4().hex
        used.add(folder.identifier)
        folder.directory, folder.mode = path, mode


def validate(owner, key, value):
    prop = owner.bl_rna.properties[key]
    if prop.type == "ENUM":
        valid = isinstance(value, str) and value in prop.enum_items.keys()
    elif prop.type == "INT":
        valid = type(value) is int and prop.hard_min <= value <= prop.hard_max
    elif prop.type == "FLOAT" and prop.is_array:
        valid = isinstance(value, list) and len(value) == prop.array_length and all(
            type(x) in (float, int) and math.isfinite(x) and prop.hard_min <= x <= prop.hard_max for x in value)
    elif prop.type == "STRING":
        valid = isinstance(value, str) and "\x00" not in value
    else:
        valid = type(value) is bool
    if not valid:
        raise ValueError(f"Invalid value for {key}")


def apply_config(context, data):
    app = browser()
    prefs = app.preferences(context)
    state = context.window_manager.greybrowser
    current = snapshot(context)
    if not isinstance(data, dict) or data.get("format") != current["format"]:
        raise ValueError("Choose a GreyBrowser settings file")
    # Settings exported through 0.1.202 may include the retired sidebar browser.
    if isinstance(data.get("preferences"), dict):
        retired = {"browser_mode", "compact_grid", "compact_view", "compact_thumbnail_size",
                   "compact_columns", "compact_rows", "compact_list_rows"}
        data = dict(data, preferences={k: v for k, v in data["preferences"].items() if k not in retired})
    for group, owner in (("preferences", prefs), ("theme", prefs.theme_colors)):
        if not isinstance(data[group], dict) or not data[group].keys() <= current[group].keys():
            raise ValueError("Incompatible GreyBrowser settings")
        data[group] = {**current[group], **data[group]}
        for key, value in data[group].items():
            validate(owner, key, value)
    if not isinstance(data["enabled"], list) or not set(data["enabled"]) <= LIBRARIES.keys():
        raise ValueError("Unknown library")
    if restoring or ("size" not in data and "library_sizes" not in data):
        data = dict(data, size=current["size"], library_sizes=current["library_sizes"])
    if not isinstance(data["folders"], list) or not isinstance(data["library_sizes"], dict):
        raise ValueError("Invalid folders or thumbnail sizes")
    for item in data["folders"]:
        if not isinstance(item, list) or len(item) != 2:
            raise ValueError("Invalid Custom PBR folder")
        path, mode = item
        validate(prefs, "pbr_folder", path)
        validate(prefs, "pbr_folder_mode", mode)
    validate(state, "icon_size", data["size"])
    for source, size in data["library_sizes"].items():
        if source not in app.LIBRARY_LABELS:
            raise ValueError("Unknown library")
        validate(state, "icon_size", size)
    for group, owner in (("preferences", prefs), ("theme", prefs.theme_colors)):
        for key, value in data[group].items():
            if value != current[group][key]:
                setattr(owner, key, value)
    if data["folders"] != current["folders"]:
        restore_folders(app, prefs, data)
    if prefs.enabled_libraries != set(data["enabled"]):
        prefs.enabled_libraries = set(data["enabled"])
    if restoring:
        return
    app.restore_thumbnail_sizes(state, prefs, data["library_sizes"], data["size"])
    app.remember_popup(state, context)
    app.ensure_index(context, republish=True)
    changed(prefs, context)
    app.redraw()


class ExportSettings(bpy.types.Operator, ExportHelper):
    bl_idname = "greybrowser.export_settings"
    bl_label = "Export Settings"
    filename_ext = ".json"
    filter_glob: StringProperty(default="*.json", options={"HIDDEN"})

    def execute(self, context):
        try:
            path = Path(self.filepath)
            payload = json.dumps(snapshot(context), indent=2, ensure_ascii=False)
            browser().library.atomic_write(path.parent, path, lambda p: p.write_text(payload, encoding="utf-8"))
        except OSError as error:
            self.report({"ERROR"}, str(error))
            return {"CANCELLED"}
        return {"FINISHED"}


class ImportSettings(bpy.types.Operator, ImportHelper):
    bl_idname = "greybrowser.import_settings"
    bl_label = "Import Settings"
    filter_glob: StringProperty(default="*.json", options={"HIDDEN"})

    def execute(self, context):
        try:
            apply_config(context, json.loads(Path(self.filepath).read_text(encoding="utf-8")))
        except (OSError, ValueError, TypeError, KeyError, OverflowError, RuntimeError) as error:
            self.report({"ERROR"}, str(error))
            return {"CANCELLED"}
        return {"FINISHED"}


classes = (ChooseLibrary, Shortcuts, OpenCache, ResetSection, ExportSettings, ImportSettings)
