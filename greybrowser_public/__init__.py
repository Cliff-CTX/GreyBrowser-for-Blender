"""GreyBrowser's Blender interface."""

from time import monotonic
import atexit
import json
import os
import subprocess
from pathlib import Path
from itertools import islice
import textwrap
from threading import Event
import tomllib
from types import SimpleNamespace
from uuid import uuid4

import bpy
import bpy.utils.previews
from bpy.props import BoolProperty, CollectionProperty, EnumProperty, FloatProperty, FloatVectorProperty, IntProperty, PointerProperty, StringProperty

from . import (asset_actions, asset_records, browser_state, generated_tags, image_info, jobs, library, light_cards, local_sources, material_adjust,
               octane_shader, polyhaven_browser, shader, texture_repair, thumbnail, updates)
from . import gallery_ui, backplate_ui, experimental_browser, gizmo_readout, mapping_panel, material_gizmo, materialx_import, native_list, theme
from .catalog_lifecycle import CatalogLifecycle, catalog_cache
from .favorite_store import FavoriteStore, STORE_ERRORS
from .preview_runtime import PreviewRuntime, THUMBNAIL_SOURCES

last_card_click = None

LIBRARY_ROOTS = {"QUIXEL": "quixel_folder", "PBR": "pbr_folder", "POLYHAVEN": "polyhaven_folder"}
LIBRARY_LABELS = {"ALL": "All Libraries", "QUIXEL": "Quixel",
                  "PBR": "Custom PBR", "POLYHAVEN": "Poly Haven"}
SOURCE_ITEMS = [(key, label, "", 0, number) for number, (key, label) in enumerate(LIBRARY_LABELS.items(), start=1)]
LIBRARY_TOGGLES = [(key, LIBRARY_LABELS[key], "", 0, 1 << index) for index, key in enumerate(LIBRARY_ROOTS)]
enabled_sources = set(LIBRARY_ROOTS)
tag_index = {}
tag_overrides = {}
tag_error = ""
excluded_search_tags = set()
POLYHAVEN_TABS = {"ALL": ("materials", "hdris"), "MATERIALS": ("materials",), "HDRIS": ("hdris",)}
PACKAGE = __package__
VERSION = tomllib.loads(Path(__file__).with_name("blender_manifest.toml").read_text(encoding="utf-8"))["version"]
assets = []
asset_sections = set()
by_id = {}
shared_favorites = FavoriteStore()
shared_favorite_aliases = {}
shared_favorite_snapshot = None
catalog_lifecycle = CatalogLifecycle()
catalogs = catalog_lifecycle.catalogs
custom_image_sections = {}
preview_cache = None
status = ""
catalog_source = None
thumbnail_batch = None
thumbnail_status = ""
background = None
update_task = None
update_available = None
update_status = ""
update_check_after = 0
LEGACY_ICON_SIZES = {"COMPACT": 90, "MEDIUM": 130, "LARGE": 190}
keymaps = []


def preferences(context):
    return context.preferences.addons[PACKAGE].preferences


def start_update_check(context, *, manual=False):
    global update_task, update_status, update_check_after
    if not bpy.app.online_access or update_task:
        return False
    if not manual and (not preferences(context).automatic_update_checks or monotonic() < update_check_after
                       or update_available):
        return False
    update_check_after = monotonic() + 3600
    update_status = "Checking GitHub for updates…" if manual else ""
    update_task = ("CHECK", background.submit(updates.check, VERSION), manual)
    watch_update()
    return True


def watch_update():
    background.watch(poll_update, 0.2, persistent=True)


def installed_repo(context):
    parts = PACKAGE.split(".")
    if len(parts) == 3 and parts[0] == "bl_ext":
        return next((repo.module for repo in context.preferences.extensions.repos
                     if repo.module == parts[1] and repo.enabled), None)
    return None


def install_downloaded_update(path, repo):
    global update_status
    if polyhaven_browser.poly_download or polyhaven_browser.poly_import_job or thumbnail_batch or catalog_lifecycle.pending:
        update_status = "GreyBrowser is busy. Finish its current jobs before installing."
        refresh_open_browsers()
        redraw()
        return
    preferences_now = bpy.context.preferences
    if not any(item.module == repo and item.enabled for item in preferences_now.extensions.repos):
        update_status = "The GreyBrowser extension repository is unavailable"
        return
    try:
        result = bpy.ops.extensions.package_install_files(
            "EXEC_DEFAULT", filepath=str(path), repo=repo, enable_on_install=True)
        if "FINISHED" not in result:
            update_status = "The Blender installer did not complete"
    except RuntimeError as error:
        update_status = str(error)
    redraw()


def poll_update():
    global update_task, update_available, update_status
    if not update_task:
        return None
    kind, future, option = update_task
    if not future.done():
        return 0.2
    update_task = None
    try:
        result = future.result()
        if kind == "CHECK":
            update_available = result
            update_status = "" if result or not option else f"GreyBrowser {VERSION} is up to date"
        else:
            update_status = "Installing the verified update…"
            background.watch(lambda: install_downloaded_update(result, option), 0.0)
    except Exception as error:
        update_status = f"GreyBrowser update failed: {error}" if kind == "DOWNLOAD" or option else ""
    refresh_open_browsers()
    redraw()
    return None


class GREYBROWSER_OT_CheckUpdate(bpy.types.Operator):
    bl_idname = "greybrowser.check_update"
    bl_label = "Check for Updates"
    bl_options = {"INTERNAL"}

    def execute(self, context):
        if not bpy.app.online_access:
            self.report({"INFO"}, "Enable Blender's Allow Online Access setting to check GitHub")
            return {"CANCELLED"}
        return {"FINISHED"} if start_update_check(context, manual=True) else {"CANCELLED"}


class GREYBROWSER_OT_InstallUpdate(bpy.types.Operator):
    bl_idname = "greybrowser.install_update"
    bl_label = "Download & Install"
    bl_description = "Download the verified GreyBrowser release and run Blender’s extension installer"
    bl_options = {"INTERNAL"}

    def execute(self, context):
        global update_task, update_status
        if not update_available or update_task or not bpy.app.online_access:
            return {"CANCELLED"}
        repo = installed_repo(context)
        if not repo:
            self.report({"INFO"}, "Install GreyBrowser as a Blender extension to use automatic updates")
            return {"CANCELLED"}
        folder = Path(bpy.utils.extension_path_user(PACKAGE, path="updates", create=True))
        future = background.submit(updates.download, folder, update_available)
        update_task = ("DOWNLOAD", future, repo)
        update_status = f"Downloading GreyBrowser {update_available.version}…"
        watch_update()
        refresh_open_browsers()
        redraw()
        return {"FINISHED"}


def draw_update_offer(layout, context, *, in_preferences=False):
    if update_available and not update_task and bpy.app.online_access:
        row = layout.row(align=True)
        row.label(text=f"GreyBrowser {update_available.version} is available")
        row.operator("greybrowser.install_update", icon="IMPORT")
    if update_status and (in_preferences or update_task and update_task[0] == "DOWNLOAD"):
        layout.label(text=update_status, translate=False)


def redraw():
    for window in bpy.context.window_manager.windows:
        for area in window.screen.areas:
            for region in area.regions:
                region.tag_redraw()


def refresh_open_browsers():
    for overlay in experimental_browser.sessions.values():
        overlay.redraw()


def sync_shared_favorites(*, migrate=False):
    global shared_favorite_snapshot
    if migrate:
        try:
            shared_favorites.seed(shared_favorite_aliases[key] for key in browser_view.favorites
                                  if key in shared_favorite_aliases)
        except STORE_ERRORS:
            pass  # Keep the existing local favorites usable if the shared file is unavailable.
    states = shared_favorites.read()
    if not migrate and states is shared_favorite_snapshot:
        return False
    shared_favorite_snapshot = states
    if not states:
        return False
    previous = browser_view.favorites.copy()
    for key, portable in shared_favorite_aliases.items():
        if portable in states:
            if states[portable]:
                browser_view.favorites.add(key)
            else:
                browser_view.favorites.discard(key)
    return previous != browser_view.favorites


def poll_shared_favorites():
    if not browser_is_open():
        return None
    if sync_shared_favorites():
        refresh_open_browsers()
        redraw()
    return 1.5


def set_assets(entries):
    global assets, by_id, shared_favorite_aliases
    if preview_cache:
        preview_cache.invalidate_paths()
    catalog_search.replace(entries, LIBRARY_LABELS if catalog_source == "ALL" else None)
    assets = entries
    asset_sections.clear()
    asset_sections.update(asset["section"] for asset in entries)
    by_id = {asset["_key"]: asset for asset in assets}
    shared_favorite_aliases = {
        asset["_key"]: key for asset in assets if asset["_source"] in {"QUIXEL", "POLYHAVEN"}
        and (key := generated_tags.portable_key(generated_tags.keys(asset, None)[0]))
    }
    sync_shared_favorites(migrate=True)


def asset_catalog(asset):
    return catalogs[asset.get("_catalog", asset["_source"])]


def active_sources(source):
    return tuple(key for key in LIBRARY_ROOTS if key in enabled_sources and source in {"ALL", key})


def folder_path(value):
    return Path(os.path.abspath(bpy.path.abspath(value))) if value.strip() else None


def library_folders(prefs, source):
    path = folder_path(getattr(prefs, LIBRARY_ROOTS[source]))
    if path and source == "QUIXEL":
        path = local_sources.bridge_root(path)
    if source != "PBR":
        return [(source, path, "AUTO", ())]
    unique = {}
    if path:
        unique[path] = (source, prefs.pbr_folder_mode)
    for folder in prefs.pbr_folders:
        path = folder_path(folder.directory)
        if path and path not in unique:
            unique[path] = ("PBR:" + folder.identifier, folder.mode)
    return [(slot, path, mode, tuple(sorted(other for other in unique
                                           if other != path and other.is_relative_to(path))))
            for path, (slot, mode) in unique.items()]


def source_items(self, context):
    return [item for item in SOURCE_ITEMS if item[0] == "ALL" or item[0] in enabled_sources]


def sync_enabled_libraries(context):
    enabled_sources.clear()
    enabled_sources.update(preferences(context).enabled_libraries)


def update_enabled_libraries(self, context):
    state = context.window_manager.greybrowser
    source = state.source
    sync_enabled_libraries(context)
    if source not in enabled_sources | {"ALL"}:
        state.source = "ALL"
    else:
        ensure_index(context, republish=True)
    refresh_open_browsers()
    redraw()


def update_tag_search(context):
    excluded_search_tags.clear()
    excluded_search_tags.update(preferences(context).excluded_tags.casefold().replace(",", " ").split())
    catalog_search.set_tags(tag_index, excluded_search_tags, tag_overrides)
    refresh_open_browsers()
    redraw()


def update_tag_index(self, context):
    global tag_index, tag_overrides, tag_error
    folder = generated_tags.shared_folder()
    custom = getattr(self, "generated_tag_file", "")
    index = Path(bpy.path.abspath(custom)) if custom else folder / "generated-tags.json"
    values, errors = [], []
    for path, read, required in ((index, generated_tags.read, bool(custom)),
                                 (folder / "tag-overrides.json", generated_tags.read_overrides, False)):
        try:
            values.append(read(path))
        except (OSError, ValueError) as error:
            values.append({})
            if required or not isinstance(error, FileNotFoundError):
                errors.append(str(error))
    changed = values != [tag_index, tag_overrides]
    tag_index, tag_overrides = values if changed else (tag_index, tag_overrides)
    tag_error = " · ".join(errors)
    if changed:
        update_tag_search(context)


def update_catalog_status():
    global status
    visible = [catalog for catalog in catalogs.values() if catalog.source in active_sources(catalog_source)]
    messages = ["Scanning Library"] if any(c.job and (c.requested_scan or not c.has_index) for c in visible) else []
    missing = [c.root.name or str(c.root) if c.source == "PBR" and c.root else LIBRARY_LABELS[c.source]
               for c in visible if c.error == "Files Unreachable"]
    if missing:
        messages.append("Files Unreachable" + (": " + ", ".join(missing) if catalog_source in {"ALL", "PBR"} else ""))
    messages.extend(c.error for c in visible if c.error and c.error != "Files Unreachable")
    if not enabled_sources:
        messages.append("Enable a library in Library Folders")
    elif not any(c.root for c in visible):
        messages.append("Set a folder in Library Folders")
    status = " · ".join(messages)


def publish_catalog():
    state = bpy.context.window_manager.greybrowser
    entries = []
    remapped_view = False
    for source in active_sources(catalog_source):
        if source != "POLYHAVEN":
            for catalog in catalogs.values():
                if catalog.source == source:
                    items = catalog.entries
                    if source == "PBR" and custom_image_sections:
                        items = asset_records.custom_image_view(catalog, custom_image_sections)
                    entries.extend(items)
            continue
        catalog = catalogs[source]
        prefs = preferences(bpy.context)
        allow_remote = polyhaven_browser.poly_enabled(bpy.context) and (catalog_source == "POLYHAVEN" or prefs.polyhaven_in_all)
        items, aliases = polyhaven_browser.catalog_entries(catalog, int(prefs.polyhaven_resolution), allow_remote)
        entries.extend(items)
        if aliases:
            remapped_view = browser_view.remap_keys(state, aliases)
    if catalog_source in {"ALL", "PBR"}:
        entries.sort(key=lambda asset: (asset["name"].casefold(), asset["_source"], asset["id"]))
    set_assets(entries)
    reconcile_asset_tab(state, bpy.context)
    if remapped_view:
        remember_popup(state, bpy.context)
    update_catalog_status()


def watch_catalog_jobs():
    if catalog_lifecycle.pending:
        background.watch(finish_scan, 0.2, persistent=True)


def finish_scan():
    completed, changed = catalog_lifecycle.complete(LIBRARY_LABELS)
    visible = set(active_sources(catalog_source))
    if changed & visible:
        publish_catalog()
    elif completed:
        update_catalog_status()
    if completed:
        refresh_open_browsers()
        redraw()
    return .2 if catalog_lifecycle.pending else None


def refresh_downloaded_library(root, entries=(), variants=None, *, resolved=False):
    configured = folder_path(preferences(bpy.context).polyhaven_folder)
    if configured is None or (configured.resolve() if resolved else configured) != root:
        return False
    if not catalog_lifecycle.accept_download("POLYHAVEN", configured, entries):
        return False
    if variants:
        polyhaven_browser.poly_variants.update(variants)
    if "POLYHAVEN" in active_sources(catalog_source):
        publish_catalog()
    watch_catalog_jobs()
    return True


def ensure_index(context, refresh=False, republish=False, source_filter="", *, all_libraries=False,
                 check_online=True):
    global catalog_source
    view = context.window_manager.greybrowser.source
    prefs = preferences(context)
    if refresh:
        update_tag_index(prefs, context)
    if refresh and preview_cache:
        preview_cache.invalidate_paths()
    changed = view != catalog_source or republish
    catalog_source = view
    visible_sources = active_sources(view)
    sources = active_sources("ALL") if all_libraries else visible_sources
    if source_filter and source_filter not in sources:
        sources = (*sources, source_filter)
    folders = [(source, *item) for source in sources for item in library_folders(prefs, source)]
    if folders or catalogs:
        base = Path(bpy.utils.extension_path_user(PACKAGE, path="catalog", create=True))
        changed |= catalog_lifecycle.configure(folders, sources, base, refresh=refresh,
                                              source_filter=source_filter)
        watch_catalog_jobs()
    if changed:
        publish_catalog()
    elif refresh:
        update_catalog_status()
    if refresh:
        redraw()
        refresh_open_browsers()
    if check_online and "POLYHAVEN" in (sources if all_libraries else visible_sources):
        polyhaven_browser.ensure_poly_catalog(context, refresh and not source_filter, force=refresh and all_libraries)
    background.watch(poll_shared_favorites, 1.5)


def poll_library_refresh():
    if not preferences(bpy.context).auto_rescan_libraries or not browser_is_open():
        stop_library_refresh()
        return None
    ensure_index(bpy.context, all_libraries=True, check_online=False)
    changed, started, delay = catalog_lifecycle.poll_refresh(enabled_sources, monotonic())
    watch_catalog_jobs()
    if changed:
        publish_catalog()
        refresh_open_browsers()
        redraw()
    elif started:
        update_catalog_status()
        refresh_open_browsers()
        redraw()
    return delay


def stop_library_refresh():
    catalog_lifecycle.stop_refresh()
    background.stop_watching(poll_library_refresh)


def browser_is_open():
    if experimental_browser.sessions:
        return True
    context = bpy.context
    addon = context.preferences.addons.get(PACKAGE)
    if not context.window_manager or not addon or not (addon.preferences.browser_mode == "NATIVE"
                                                       or addon.preferences.compact_grid):
        return False
    return any(region.type == "UI" and region.active_panel_category == "GreyBrowser"
               for window in context.window_manager.windows
               for area in window.screen.areas if area.type in {"VIEW_3D", "NODE_EDITOR"}
               and area.spaces.active.show_region_ui
               for region in area.regions)


def browser_closed():
    if not browser_is_open():
        stop_library_refresh()


def auto_rescan_changed(self, context):
    if self.auto_rescan_libraries and browser_is_open():
        background.watch(poll_library_refresh, 0.2)
    elif not self.auto_rescan_libraries:
        stop_library_refresh()


@bpy.app.handlers.persistent
def cancel_file_jobs(_unused):
    global thumbnail_batch, thumbnail_status, last_card_click
    last_card_click = None
    native_list.reset()
    background.stop_watching(native_list.refresh)
    experimental_browser.close_all()
    mapping_panel.close_all()
    gizmo_readout.clear()
    material_adjust.mapping_feedback.clear()
    material_adjust.last_gizmo_click = None
    preview_cache.clear_session()
    stop_library_refresh()
    polyhaven_browser.cancel_downloads()
    if thumbnail_batch:
        thumbnail_batch.cancelled.set()
        thumbnail_batch.future.cancel()
        if thumbnail_batch.work:
            thumbnail_batch.work.cancel()
        background.stop_watching(generate_next_thumbnail)
        thumbnail_batch = None
        thumbnail_status = ""
    gallery_ui.close_galleries()


class GREYBROWSER_OT_ExportTaggingSample(bpy.types.Operator):
    bl_idname = "greybrowser.export_tagging_sample"
    bl_label = "Export Tagging Sample…"
    filepath: StringProperty(subtype="FILE_PATH")
    filter_glob: StringProperty(default="*.json", options={"HIDDEN"})

    def invoke(self, context, event):
        self.filepath = "greybrowser-tagging-sample.json"
        context.window_manager.fileselect_add(self)
        return {"RUNNING_MODAL"}

    def execute(self, context):
        matches = matches_current_view(context)
        if not matches:
            self.report({"INFO"}, "Open a browser tab with matching assets")
            return {"CANCELLED"}
        rows = {}
        for asset in matches:
            key = generated_tags.keys(asset, asset_catalog(asset).root)[0]
            row = {"key": key, "name": asset["name"], "kind": {"hdris": "hdri", "lightmaps": "hdri", "materials": "material",
                                                               "textures": "texture"}[asset["section"]],
                   "categories": ["/".join(path) for path in asset_categories(asset)],
                   "tags": asset.get("polyhaven_tags") or asset.get("meta", {}).get("tags", ""),
                   "attributes": asset.get("polyhaven_attributes", {})}
            source = asset["_source"]
            if source == "QUIXEL" and asset.get("sidecar"):
                row["relative_path"] = asset["sidecar"]
            elif source == "POLYHAVEN" and asset.get("polyhaven_slug"):
                row["relative_path"] = asset["polyhaven_slug"]
            try:
                path = asset_preview_path(asset, fetch=False)
                if path and path.is_file():
                    row["preview"] = str(path)
            except (OSError, ValueError):
                pass
            rows.setdefault(key, row)
        try:
            with Path(bpy.path.ensure_ext(self.filepath, ".json")).open("x", encoding="utf-8") as output:
                json.dump({"format": generated_tags.SAMPLE_FORMAT, "assets": list(rows.values())},
                          output, ensure_ascii=False, indent=2)
        except OSError as error:
            self.report({"WARNING"}, str(error))
            return {"CANCELLED"}
        self.report({"INFO"}, f"Exported {len(rows)} assets")
        return {"FINISHED"}


def queue_primary_action(context, asset, mode=None, *, projection="", on_failure=None):
    # Run outside the card click operator so Blender records the scene action's Undo step.
    window, area = context.window, context.area
    region = next((item for item in area.regions if item.type == "WINDOW"), None) if area else None
    if not window or not area or not region:
        return
    screen = window.screen
    window_scene = window.scene

    def failed(message):
        if on_failure:
            on_failure(message)

    def apply():
        try:
            if (window not in bpy.context.window_manager.windows[:] or window.screen != screen
                    or window.scene != window_scene or area not in screen.areas[:] or region not in area.regions[:]):
                failed("The source editor changed. Reopen GreyBrowser and try again.")
                return
            current = by_id.get(asset["_key"])
            if current is None:
                failed("This asset is no longer in the current library.")
                return
            with bpy.context.temp_override(window=window, area=area, region=region):
                result = asset_actions.run(current, mode or asset_actions.primary(current).mode, projection)
            if "CANCELLED" in result:
                failed("The asset action was cancelled. Check the selection and asset files.")
        except RuntimeError as error:
            failed(str(error).strip().removeprefix("Error: "))
        except ReferenceError:
            return

    background.watch(apply, 0.0)


def draw_poly_download(layout, asset, icon_only=False):
    row = layout.row(align=True)
    row.operator_context = "INVOKE_DEFAULT"
    row.operator("greybrowser.poly_choose", text="" if icon_only else "Download…",
                 icon="IMPORT", emboss=not icon_only).asset_id = asset["_key"]


def draw_card_info(layout, asset):
    row = layout.row(align=True)
    row.alignment = "LEFT"
    row.operator_context = "INVOKE_DEFAULT"
    row.operator("greybrowser.preview", text="", icon="INFO", emboss=False).asset_id = asset["_key"]
    if asset.get("remote"):
        op = row.operator("greybrowser.poly_start", text="", icon="IMPORT", emboss=False)
        op.asset_id = asset["_key"]
        op.mode = op.projection = op.resolution = ""


POPUP_FIELDS = ("icon_size", "mapping", "scale", "blend", "rotation", "offset", "advanced")
browser_view = browser_state.BrowserState()
active_browser_mode = "GPU"
interface_views = {}
popup_path = None
custom_image_path = None
pending_settings = None


def flush_popup_settings():
    global pending_settings
    if pending_settings is not None:
        payload = json.dumps(pending_settings, ensure_ascii=False)
        library.atomic_write(popup_path.parent, popup_path,
                             lambda path: path.write_text(payload, encoding="utf-8"))
        pending_settings = None
    return None


def remember_popup(state, _context):
    global pending_settings
    if browser_view.loading or popup_path is None:
        return
    pending_settings = {key: list(getattr(state, key)) if key in ("rotation", "offset")
                        else getattr(state, key) for key in POPUP_FIELDS}
    view = browser_view.snapshot(state)
    interface_views[active_browser_mode] = {key: view[key] for key in ("source", "libraries")}
    pending_settings.update(view, interfaces=interface_views.copy())
    if experimental_browser.saved_layout:
        pending_settings["experimental_layout"] = experimental_browser.saved_layout.copy()
    if mapping_panel.saved_layout:
        pending_settings["mapping_layout"] = mapping_panel.saved_layout.copy()
    background.watch(flush_popup_settings, 0.35, persistent=True)


def update_browser_thumbnail_size(state, context):
    remember_popup(state, context)
    refresh_open_browsers()


@bpy.app.handlers.persistent
def restore_popup(_unused=None):
    global active_browser_mode
    background.forget_reset_timers()
    state = bpy.context.window_manager.greybrowser
    previous_source = state.source
    try:
        active_browser_mode = preferences(bpy.context).browser_mode
        sync_enabled_libraries(bpy.context)
        update_tag_index(preferences(bpy.context), bpy.context)
        update_tag_search(bpy.context)
    except KeyError:
        pass
    try:
        values = pending_settings if pending_settings is not None else json.loads(
            popup_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        if previous_source not in enabled_sources | {"ALL"}:
            state.source = "ALL"
        return
    if not isinstance(values, dict):
        return
    saved_interfaces = values.get("interfaces", {})
    interface_views.clear()
    if isinstance(saved_interfaces, dict):
        interface_views.update((key, view) for key, view in saved_interfaces.items()
                               if key in {"GPU", "NATIVE"} and isinstance(view, dict))
    if "GPU" not in interface_views and "source" in values:
        interface_views["GPU"] = {key: values[key] for key in ("source", "libraries") if key in values}
    experimental_browser.restore_layout(values.get("experimental_layout"))
    mapping_panel.restore_layout(values.get("mapping_layout"))
    if "icon_size" not in values:
        values["icon_size"] = LEGACY_ICON_SIZES.get(values.get("zoom"), 130)
    with browser_view.batch():
        view = dict(values, **interface_views.get(active_browser_mode, interface_views.get("GPU", {})))
        browser_view.restore(state, view, LIBRARY_LABELS, enabled_sources | {"ALL"},
                             lambda: configured_sections(bpy.context)[0])
        for key in POPUP_FIELDS:
            if key in values:
                try:
                    setattr(state, key, values[key])
                except (TypeError, ValueError):
                    continue
    ensure_allowed_section(state, bpy.context)
    if assets:
        ensure_index(bpy.context)
        set_assets(assets)


def browser_mode_changed(prefs, context):
    global active_browser_mode
    if prefs.browser_mode == active_browser_mode or background is None:
        return
    state = context.window_manager.greybrowser
    remember_popup(state, context)
    active_browser_mode = prefs.browser_mode
    if active_browser_mode == "NATIVE":
        experimental_browser.close_all()
    view = interface_views.get(active_browser_mode, interface_views.get("GPU", {}))
    browser_view.restore(state, dict(view, favorites=list(browser_view.favorites)),
                         LIBRARY_LABELS, enabled_sources | {"ALL"}, lambda: configured_sections(context)[0])
    if catalog_source is not None:
        ensure_index(context)
        ensure_allowed_section(state, context)
    remember_popup(state, context)
    redraw()


def update_search(self, context):
    if browser_view.loading:
        return
    browser_view.reset_results(self)
    sync_shared_favorites()
    remember_popup(self, context)
    if context.region_popup:
        context.region_popup.tag_refresh_ui()
    elif context.region:
        context.region.tag_redraw()
    refresh_open_browsers()


def switch_section(self, context):
    if browser_view.loading:
        return
    browser_view.switch_tab(self)
    remember_popup(self, context)
    refresh_open_browsers()
    redraw()


def switch_library(state, context):
    if browser_view.loading:
        return
    browser_view.switch_library(state, lambda: configured_sections(context)[0])
    ensure_index(context)
    remember_popup(state, context)
    redraw()
    refresh_open_browsers()


def configured_sections(context):
    source = context.window_manager.greybrowser.source
    if source in {"ALL", "PBR", "QUIXEL"}:
        return browser_state.ASSET_TABS
    if source == "POLYHAVEN":
        return POLYHAVEN_TABS[preferences(context).polyhaven_tabs]
    return ("materials", "textures")


def available_sections(context):
    state = context.window_manager.greybrowser
    sections = configured_sections(context)
    if state.source != catalog_source or not assets:
        return sections
    return tuple(section for section in sections if section in asset_sections) or sections


def reconcile_asset_tab(state, context):
    browser_view.reconcile_tab(state, available_sections(context))


def ensure_allowed_section(state, context):
    reconcile_asset_tab(state, context)


def polyhaven_tabs_changed(self, context):
    ensure_allowed_section(context.window_manager.greybrowser, context)
    refresh_open_browsers()
    redraw()


class GREYBROWSER_Settings(bpy.types.PropertyGroup):
    mapping_gizmo_mode: EnumProperty(
        name="Material Mapping",
        items=(("ALL", "All", "Show size, offset, and rotation gizmos together", 3),
               ("SIZE", "Size", "Show only the texture size gizmos", 0),
               ("OFFSET", "Offset", "Show only the texture offset arrows", 1),
               ("ROTATE", "Rotate", "Show only the texture rotation rings", 2)),
        default="ALL", update=lambda _self, _context: redraw(),
    )
    mapping_link_axes: BoolProperty(name="Link Size Axes", default=True, update=lambda _self, _context: redraw())
    size_scope: EnumProperty(name="Texture Size Scope", default="SELECTION", items=(
        ("SELECTION", "Selected Only", "Give selected objects or faces their own mapping when needed"),
        ("SHARED", "All Uses", "Adjust the material everywhere it is used")), update=lambda _self, _context: redraw())
    source: EnumProperty(name="Library", items=source_items, default=1, update=switch_library)
    search: StringProperty(name="Search", options={"TEXTEDIT_UPDATE"}, update=update_search)
    favorites_only: BoolProperty(name="Show Favorites Only", description="Filter this library to starred assets",
                                  update=update_search)
    poly_local_only: BoolProperty(name="Show Local Only", description="Show downloaded Poly Haven assets only",
                                  update=update_search)
    show_hidden: BoolProperty(name="Show Hidden", description="Include assets hidden by your name rules",
                              options={"SKIP_SAVE"}, update=update_search)
    section: EnumProperty(
        name="Asset Type", items=[("materials", "Materials", ""), ("textures", "Textures", ""),
                                  ("hdris", "HDRIs", "", 2), ("lightmaps", "Light Maps", "", 3)],
        update=switch_section)
    preferred_section: StringProperty(options={"HIDDEN"})
    category: StringProperty(update=remember_popup)
    selected: StringProperty(update=remember_popup)
    page: IntProperty(update=remember_popup, min=0)
    sidebar_items: CollectionProperty(type=native_list.GREYBROWSER_SidebarItem, options={"SKIP_SAVE"})
    sidebar_index: IntProperty(default=-1, min=-2, options={"SKIP_SAVE"}, update=native_list.select_row)
    scroll_asset: StringProperty(options={"SKIP_SAVE"})
    scroll_index: IntProperty(min=0, options={"SKIP_SAVE"})
    icon_size: IntProperty(name="Thumbnail Size", description="Preferred thumbnail size in the browser",
                           default=130, min=70, max=300, update=update_browser_thumbnail_size)
    mapping: EnumProperty(update=remember_popup, name="Mapping", items=[
        ("UV", "UV", "Use mesh UV coordinates"),
        ("OBJECT", "Object Triplanar", "Box projection in object space"),
        ("SHARED", "Shared Triplanar", "Box projection with a shared scene reference")])
    scale: FloatProperty(update=remember_popup, name="Texture Size",
                         description="Higher values make the texture appear larger",
                         default=1.0, min=0.001, soft_max=20)
    blend: FloatProperty(update=remember_popup, name="Blend", default=0.2, min=0, max=1)
    rotation: FloatVectorProperty(update=remember_popup, name="Rotation", subtype="EULER")
    offset: FloatVectorProperty(update=remember_popup, name="Offset", subtype="TRANSLATION")
    advanced: BoolProperty(update=remember_popup, name="Advanced Mapping")


def material_renderer(context):
    choice = preferences(context).material_renderer
    if choice == "SCENE":
        return "OCTANE" if context.scene.render.engine == "octane" else "CYCLES"
    return choice


PBR_FOLDER_MODES = (
    ("AUTO", "Automatic", "Group PBR maps and recognize HDRI and light-map folders"),
    ("MATERIALS", "Materials", "Group PBR maps into materials"),
    ("TEXTURES", "Textures", "Browse individual images as textures"),
    ("HDRIS", "HDRIs", "Browse images as World environments"),
    ("LIGHTMAPS", "Light Maps", "Browse images as light-card maps"),
)


class GREYBROWSER_CustomFolder(bpy.types.PropertyGroup):
    identifier: StringProperty(options={"HIDDEN"})
    directory: StringProperty(name="Folder", subtype="DIR_PATH")
    mode: EnumProperty(name="Folder Type", items=PBR_FOLDER_MODES, default="AUTO")


class GREYBROWSER_OT_CustomFolder(bpy.types.Operator):
    bl_idname = "greybrowser.custom_folder"
    bl_label = "Edit Custom PBR Folders"
    bl_description = "Add or remove a folder and automatically recognize supported library layouts"
    bl_options = {"INTERNAL"}

    remove_index: IntProperty(default=-1, options={"HIDDEN", "SKIP_SAVE"})
    directory: StringProperty(subtype="DIR_PATH", options={"SKIP_SAVE"})

    def invoke(self, context, event):
        if self.remove_index != -1:
            return self.execute(context)
        context.window_manager.fileselect_add(self)
        return {"RUNNING_MODAL"}

    def execute(self, context):
        prefs = preferences(context)
        folders = prefs.pbr_folders
        if self.remove_index == -1:
            path = folder_path(self.directory)
            if not path or not path.is_dir():
                self.report({"ERROR"}, "Choose a reachable folder")
                return {"CANCELLED"}
            recognized = local_sources.recognize_library_folder(path)
            if recognized:
                source, root = recognized
                setattr(prefs, LIBRARY_ROOTS[source], str(root))
                self.report({"INFO"}, f"Set the {LIBRARY_LABELS[source]} library folder")
            elif any(path == current for _, current, _, _ in library_folders(prefs, "PBR")):
                self.report({"INFO"}, "This folder is already in Custom PBR")
                return {"CANCELLED"}
            else:
                folder = folders.add()
                folder.identifier = uuid4().hex
                folder.directory = str(path)
        elif 0 <= self.remove_index < len(folders):
            folders.remove(self.remove_index)
        else:
            return {"CANCELLED"}
        context.preferences.is_dirty = True
        ensure_index(context)
        return {"FINISHED"}


class GREYBROWSER_OT_ToggleLibrary(bpy.types.Operator):
    bl_idname = "greybrowser.toggle_library"
    bl_label = "Toggle Library"
    bl_description = "Show or hide this library in GreyBrowser"
    bl_options = {"INTERNAL"}

    source: StringProperty(options={"HIDDEN", "SKIP_SAVE"})

    def execute(self, context):
        if self.source not in LIBRARY_ROOTS:
            return {"CANCELLED"}
        prefs = preferences(context)
        prefs.enabled_libraries = prefs.enabled_libraries ^ {self.source}
        context.preferences.is_dirty = True
        return {"FINISHED"}


def draw_folder_row(layout, owner, prop, path, *, mode=None, index=None):
    row = layout.row(align=True)
    row.prop(owner, prop, text="")
    if mode:
        row.prop(owner, mode, text="")
    action = row.row(align=True)
    action.enabled = path is not None
    action.operator("wm.path_open", text="", icon="FILE_FOLDER").filepath = str(path) if path else ""
    if index is not None:
        row.operator("greybrowser.custom_folder", text="", icon="X").remove_index = index


def draw_library_refresh(layout, prefs):
    row = layout.row(align=True)
    row.prop(prefs, "auto_rescan_libraries")
    rescan = row.row(align=True)
    rescan.enabled = any(path for source in prefs.enabled_libraries
                         for _, path, _, _ in library_folders(prefs, source))
    rescan.operator("greybrowser.rescan", text="Rescan All", icon="FILE_REFRESH").all_libraries = True


def preference_section(layout, prefs, prop, title):
    box = layout.box()
    expanded = getattr(prefs, prop)
    header = box.row()
    header.use_property_split = False
    header.prop(prefs, prop, text=title, icon="TRIA_DOWN" if expanded else "TRIA_RIGHT",
                emboss=False, toggle=True)
    return box.column() if expanded else None


class GREYBROWSER_OT_LibraryFolders(bpy.types.Operator):
    bl_idname = "greybrowser.library_folders"
    bl_label = "Library Folders"
    bl_description = "Manage library paths, enabled libraries, and rescans"
    bl_options = {"INTERNAL"}

    def invoke(self, context, event):
        return context.window_manager.invoke_popup(self, width=650)

    def execute(self, context):
        return {"FINISHED"}

    def draw(self, context):
        prefs = preferences(context)
        draw_library_refresh(self.layout, prefs)
        for source, prop in LIBRARY_ROOTS.items():
            box = self.layout.box()
            header = box.row(align=True)
            enabled = source in prefs.enabled_libraries
            header.operator("greybrowser.toggle_library", text=LIBRARY_LABELS[source], emboss=False,
                            icon="CHECKBOX_HLT" if enabled else "CHECKBOX_DEHLT").source = source
            folders = library_folders(prefs, source)
            configured = [(slot, path, mode, excluded) for slot, path, mode, excluded in folders if path]
            rescan = header.row(align=True)
            rescan.enabled = enabled and bool(configured)
            rescan.operator("greybrowser.rescan", text="Rescan", icon="FILE_REFRESH").source = source
            if source == "PBR":
                draw_folder_row(box, prefs, prop, folder_path(prefs.pbr_folder), mode="pbr_folder_mode")
                for index, folder in enumerate(prefs.pbr_folders):
                    draw_folder_row(box, folder, "directory", folder_path(folder.directory), mode="mode", index=index)
                add = box.row(align=True)
                add.operator_context = "INVOKE_DEFAULT"
                add.operator("greybrowser.custom_folder", text="Add Folder…", icon="ADD").remove_index = -1
            else:
                draw_folder_row(box, prefs, prop, folders[0][1])
            for slot, path, mode, excluded in configured:
                catalog = catalogs.get(slot)
                if (enabled and catalog
                        and (catalog.root, catalog.mode, catalog.excluded) == (path, mode, excluded)):
                    label = "Scanning Library" if catalog.job else catalog.error
                    if label:
                        box.label(text=f"{path.name}: {label}" if source == "PBR" else label,
                                  icon="TIME" if catalog.job else "INFO", translate=False)


class GREYBROWSER_Preferences(bpy.types.AddonPreferences):
    material_renderer: EnumProperty(name="Material Renderer", items=(
        ("SCENE", "Active Scene", "Use Octane in Octane scenes and Principled materials otherwise", 2),
        ("CYCLES", "Cycles", "Build Principled materials", 0),
        ("OCTANE", "Octane", "Build materials with the selected Octane shader", 1)), default="SCENE")
    octane_model: EnumProperty(name="Octane Shader", items=octane_shader.MODEL_ITEMS, default="UNIVERSAL")
    cycles_displacement: EnumProperty(name="Displacement for New Materials", items=(
        ("BUMP", "Bump Only", "Use the height map for shader bump"),
        ("DISPLACEMENT", "Displacement Only", "Use true displacement on sufficiently subdivided geometry"),
        ("BOTH", "Displacement and Bump", "Use true displacement with bump for finer detail"),
    ), default="BUMP")

    bl_idname = PACKAGE
    automatic_update_checks: BoolProperty(name="Check for Updates When Opening GreyBrowser", default=True)
    auto_rescan_libraries: BoolProperty(
        name="Auto Rescan", description="Check enabled library folders in the background while the browser popup is open",
        default=False, update=auto_rescan_changed)
    enabled_libraries: EnumProperty(name="Enabled Libraries", items=LIBRARY_TOGGLES,
                                    options={"ENUM_FLAG"}, default=set(LIBRARY_ROOTS),
                                    update=update_enabled_libraries)
    generated_tag_file: StringProperty(name="Generated Tag Index", subtype="FILE_PATH", update=lambda self, context: update_tag_index(self, context))
    excluded_tags: StringProperty(name="Tags Excluded from Name Search",
                                  description="Space-separated tags excluded from ordinary search. tag: still finds them",
                                  update=lambda self, context: update_tag_search(context))
    quixel_folder: StringProperty(name="Quixel Bridge Library", subtype="DIR_PATH",
                                  description="Bridge library root containing Downloaded/assetsData.json")
    pbr_folder: StringProperty(name="Custom PBR Library", subtype="DIR_PATH",
                               description="Root containing loose or nested PBR texture maps")
    pbr_folder_mode: EnumProperty(name="Folder Type", items=PBR_FOLDER_MODES, default="AUTO")
    pbr_folders: CollectionProperty(type=GREYBROWSER_CustomFolder)
    polyhaven_folder: StringProperty(name="Poly Haven Library", subtype="DIR_PATH",
                                     description="Root containing the Textures and HDRIs subfolders")
    polyhaven_tabs: EnumProperty(name="Poly Haven Tabs", items=[
        ("ALL", "Materials and HDRIs", "Show both asset types"), ("MATERIALS", "Materials", "Show only materials"),
        ("HDRIS", "HDRIs", "Show only HDRIs"),
    ], default="ALL", update=polyhaven_tabs_changed)
    polyhaven_online: BoolProperty(name="Browse Poly Haven Online", default=True, update=polyhaven_browser.update_poly_preferences)
    polyhaven_in_all: BoolProperty(name="Include Online Poly Haven Assets in All Libraries",
                                   update=polyhaven_browser.update_poly_preferences)
    polyhaven_resolution: EnumProperty(name="Poly Haven Resolution", items=[
        (str(size), f"{size}K", "") for size in (1, 2, 4, 8, 16)], default="4", update=polyhaven_browser.update_poly_resolution)
    polyhaven_threads: IntProperty(name="Poly Haven Download Threads", default=6, min=1, max=10)
    thumbnail_scope: EnumProperty(name="Generate For", items=[
        ("ALL", "Custom PBR, Poly Haven, and Quixel", "Generate for these local libraries"),
        ("PBR", "Custom PBR", "Generate for the Custom PBR library"),
        ("QUIXEL", "Quixel", "Generate for the local Quixel library"),
        ("POLYHAVEN", "Poly Haven", "Generate for Poly Haven materials and HDRIs"),
        ("POLY_MATERIALS", "Poly Haven Materials", "Generate for Poly Haven materials"),
        ("POLY_HDRIS", "Poly Haven HDRIs", "Generate flat previews for Poly Haven HDRIs"),
    ], default="ALL")
    thumbnail_style: EnumProperty(name="PBR Thumbnail Style", items=[
        ("FLAT", "Flat Swatch", "Use a downscaled image"),
        ("SPHERE", "Shaded Sphere", "Use local material maps and authored shading values"),
    ], default="SPHERE")
    thumbnail_hdr: BoolProperty(name="Include EXR and HDR",
                                description="Large HDR images can pause Blender while each file decodes")
    thumbnail_overwrite: BoolProperty(name="Regenerate Cached Thumbnails",
                                      description="Refresh thumbnails generated by GreyBrowser for this style")
    quixel_resolution: EnumProperty(name="Quixel Resolution", items=tuple(
        (str(size), f"{size}K", f"Prefer {size}K maps when available") for size in (1, 2, 4, 8)), default="4")
    hide_rules: StringProperty(name="Hide Assets Matching",
                               description="Case-insensitive name rules, one per line or separated by commas")
    browser_mode: EnumProperty(
        name="Browser Interface", default="GPU", update=browser_mode_changed,
        items=(("NATIVE", "Native", "Browse and apply assets in Blender's N-panel", 1),
               ("GPU", "GPU", "Browse assets in the GPU window or overlay", 0)),
    )
    experimental_floating: BoolProperty(
        name="Floating Window",
        description="Open the browser in a separate Blender window from the 3D View",
        default=False,
    )
    browser_style: EnumProperty(
        name="Browser Appearance",
        items=(("BLENDER", "Blender Theme", "Use the active Blender theme for the browser frame and controls"),
               ("DARK", theme.THEME_LABEL, "Use the colors configured in the GreyBrowser Theme editor")),
        default="DARK", update=lambda _self, _context: refresh_open_browsers(),
    )
    mapping_panel_style: EnumProperty(
        name="Material Mapping Style",
        items=(("BLENDER", "Blender Theme", "Use the colors and rounding from the active Blender theme"),
               ("DARK", theme.THEME_LABEL, "Use the colors configured in the GreyBrowser Theme editor")),
        default="BLENDER", update=lambda _self, _context: redraw(),
    )
    theme_colors: PointerProperty(type=theme.GREYBROWSER_ThemeColors)
    mapping_gizmo_style: EnumProperty(
        name="Gizmo Style",
        items=(("FLAT", "2D", "Draw mapping handles in screen space"),
               ("SPATIAL", "3D", "Use Blender’s native gizmos aligned to the mapping axes")),
        default="FLAT", update=lambda _self, _context: redraw(),
    )
    mapping_gizmo_size: IntProperty(
        name="Mapping Gizmo Size (%)", description="Size of GreyBrowser’s viewport handles relative to their default",
        default=100, min=25, max=250, update=lambda _self, _context: redraw(),
    )
    mapping_gizmo_lock_size: BoolProperty(
        name="Lock Gizmo Size", description="Keep the mapping gizmo the same size on screen when zooming",
        default=True, update=lambda _self, _context: redraw(),
    )
    viewport_menu: BoolProperty(name="Show GreyBrowser in 3D View Header",
                               description="Show a GreyBrowser menu in the 3D View header",
                               default=False, update=lambda self, context: redraw())
    compact_grid: BoolProperty(name="Show Compact Grid in N-Panel", default=False)
    compact_view: EnumProperty(
        name="Sidebar View", default="GRID",
        items=(("GRID", "Grid", "Show large thumbnail cards"),
               ("LIST", "List", "Show a compact list with thumbnails and asset names")),
    )
    compact_columns: IntProperty(name="Columns", description="0 fits columns to the N-Panel width",
                                 default=0, min=0, max=12)
    compact_rows: IntProperty(name="Default Rows", default=2, min=1, max=12,
                             description="Number of grid rows before adjusting the resize grip")
    compact_list_rows: IntProperty(name="Default Rows", default=8, min=1, max=24,
                                  description="Number of list rows before adjusting the resize grip")
    compact_thumbnail_size: IntProperty(name="Thumbnail Size", description="Maximum thumbnail size in the N-Panel",
                                        default=64, min=24, max=240)


    prefs_libraries_open: BoolProperty(name="Libraries", default=True)
    prefs_quixel_open: BoolProperty(name="Quixel")
    prefs_polyhaven_open: BoolProperty(name="Poly Haven")
    prefs_search_open: BoolProperty(name="Search")
    prefs_cycles_open: BoolProperty(name="Cycles")
    prefs_octane_open: BoolProperty(name="Octane")
    prefs_thumbnails_open: BoolProperty(name="Thumbnails")
    prefs_repair_open: BoolProperty(name="Texture Link Repair")

    def draw(self, context):
        layout = self.layout
        layout.use_property_split = True
        layout.use_property_decorate = False

        mode = layout.row(align=True)
        mode.use_property_split = False
        mode.prop_enum(self, "browser_mode", "NATIVE", text="Native")
        mode.prop_enum(self, "browser_mode", "GPU", text="GPU")
        interface = layout.column()
        if self.browser_mode == "NATIVE":
            self.draw_native_preferences(interface)
        else:
            self.draw_gpu_preferences(interface, context.window_manager.greybrowser)

        layout.separator()
        layout.prop(self, "mapping_gizmo_size", slider=True)
        layout.prop(self, "mapping_gizmo_style")
        layout.prop(self, "mapping_gizmo_lock_size")
        layout.separator()
        folders = layout.row()
        folders.operator_context = "INVOKE_DEFAULT"
        folders.operator("greybrowser.library_folders", text="Library Folders…", icon="FILE_FOLDER")
        layout.prop(self, "material_renderer", text="Renderer")
        layout.prop(self, "viewport_menu")

        if libraries := preference_section(layout, self, "prefs_libraries_open", "Libraries"):
            self.draw_libraries(libraries)
        if search := preference_section(layout, self, "prefs_search_open", "Search"):
            self.draw_search(search)
        if cycles := preference_section(layout, self, "prefs_cycles_open", "Cycles"):
            cycles.prop(self, "cycles_displacement")
        if octane := preference_section(layout, self, "prefs_octane_open", "Octane"):
            octane.prop(self, "octane_model")
        if thumbnails := preference_section(layout, self, "prefs_thumbnails_open", "Thumbnails"):
            self.draw_thumbnails(thumbnails)

        if repair := preference_section(layout, self, "prefs_repair_open", "Texture Link Repair"):
            texture_repair.draw_actions(repair)

        updates_box = layout.box()
        updates_box.use_property_split = False
        footer = updates_box.row(align=True)
        footer.label(text=f"GreyBrowser {VERSION}", translate=False)
        footer.operator("greybrowser.check_update", text="Check for Updates", icon="FILE_REFRESH")
        updates_box.prop(self, "automatic_update_checks")
        draw_update_offer(updates_box, context, in_preferences=True)

    def draw_libraries(self, layout):
        draw_library_refresh(layout, self)
        if quixel := preference_section(layout, self, "prefs_quixel_open", "Quixel"):
            quixel.prop(self, "quixel_resolution", text="Material Resolution")
        if poly := preference_section(layout, self, "prefs_polyhaven_open", "Poly Haven"):
            poly.prop(self, "polyhaven_tabs", text="Tabs")
            poly.prop(self, "polyhaven_resolution", text="Asset Resolution")
            poly.prop(self, "polyhaven_threads", text="Concurrent Map Downloads")
            toggles = poly.column(align=True)
            toggles.use_property_split = False
            toggles.prop(self, "polyhaven_online")
            all_libraries = toggles.row()
            all_libraries.enabled = self.polyhaven_online
            all_libraries.prop(self, "polyhaven_in_all")
            import_row = poly.row(align=True)
            if polyhaven_browser.poly_import_job and polyhaven_browser.poly_import_job.cancelled:
                import_row.operator("greybrowser.poly_import_cancel", icon="CANCEL")
            elif not polyhaven_browser.poly_import_job:
                import_row.operator("greybrowser.poly_import_pick", icon="FILE_FOLDER")
                if polyhaven_browser.poly_import_plan:
                    import_row.operator("greybrowser.poly_import_review", icon="CHECKMARK")
            if polyhaven_browser.poly_import_status:
                poly.label(text=polyhaven_browser.poly_import_status, translate=False)

    def draw_search(self, layout):
        rules = layout.column(align=True)
        rules.use_property_split = False
        rules.label(text="Search Exclusions")
        if hasattr(rules, "textbox"):
            rules.textbox(self, "hide_rules", initial_visible_lines=4, placeholder="3D Printed Plastic")
        else:
            rules.prop(self, "hide_rules", text="")
        rules.label(text="One rule per line or comma. Use * and ? for wildcards.")
        layout.separator()
        layout.prop(self, "generated_tag_file")
        layout.prop(self, "excluded_tags")
        tags = layout.row(align=True)
        message = f"Local metadata + {len(tag_index):,} shared entries" if tag_index else "Using local metadata"
        tags.label(text=tag_error or message, translate=False)
        tags.operator("greybrowser.export_tagging_sample", icon="EXPORT")

    def draw_gpu_preferences(self, layout, state):
        layout.prop(self, "browser_style", text="Appearance")
        layout.prop(self, "experimental_floating")
        layout.prop(state, "icon_size", slider=True)
        layout.separator()
        layout.prop(self, "mapping_panel_style")

    def draw_native_preferences(self, layout):
        layout.prop(self, "compact_view")
        if self.compact_view == "GRID":
            layout.prop(self, "compact_thumbnail_size", slider=True)
            layout.prop(self, "compact_columns")
            layout.prop(self, "compact_rows")
        else:
            layout.prop(self, "compact_list_rows")

    def draw_thumbnails(self, layout):
        options = layout.column(align=True)
        options.enabled = thumbnail_batch is None
        options.prop(self, "thumbnail_scope")
        options.prop(self, "thumbnail_style")
        options.prop(self, "thumbnail_hdr")
        options.prop(self, "thumbnail_overwrite")
        draw_thumbnail_action(layout, source=self.thumbnail_scope)


class GREYBROWSER_OT_Rescan(bpy.types.Operator):
    bl_idname = "greybrowser.rescan"
    bl_label = "Rescan Library"

    source: StringProperty(options={"HIDDEN", "SKIP_SAVE"})
    all_libraries: BoolProperty(options={"HIDDEN", "SKIP_SAVE"})

    def execute(self, context):
        if self.source and self.source not in LIBRARY_ROOTS:
            return {"CANCELLED"}
        preview_cache.retry_failures()
        ensure_index(context, refresh=True, source_filter=self.source, all_libraries=self.all_libraries)
        return {"FINISHED"}


def draw_thumbnail_action(layout, *, source, icon_only=False):
    if thumbnail_batch:
        row = layout.row(align=True)
        row.operator("greybrowser.cancel_thumbnails", text="" if icon_only else "Cancel", icon="CANCEL")
    else:
        layout.operator("greybrowser.generate_thumbnails", text="" if icon_only else "Generate Thumbnails",
                        icon="IMAGE_DATA").source = source
    if thumbnail_status and not icon_only:
        layout.label(text=thumbnail_status)


def finish_thumbnails(message):
    global thumbnail_batch, thumbnail_status
    thumbnail_batch = None
    thumbnail_status = message
    preview_cache.finish_manual()
    preview_cache.publish()


def generate_next_thumbnail():
    global thumbnail_status
    batch = thumbnail_batch
    if not batch:
        return None
    if batch.iterator is None:
        if not batch.future.done():
            return 0.1
        try:
            entries, batch.skipped = batch.future.result()
        except (OSError, RuntimeError, ValueError) as error:
            finish_thumbnails(str(error))
            return None
        batch.iterator = iter(entries)
        batch.total = len(entries)

    if batch.work:
        if not batch.work.done():
            return .15
        try:
            results = batch.work.result()
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            finish_thumbnails(f"Thumbnail worker failed: {error}")
            return None
        batch.work = None
        for path, error in results:
            if path:
                batch.written += 1
            if error:
                batch.failed += 1
                batch.error = error
        batch.done += len(results)
        refresh_open_browsers()
        redraw()
    if not preview_cache.can_submit_manual():
        return .15
    items = tuple(islice(batch.iterator, 24))
    if not items:
        message = f"{batch.written} thumbnails generated"
        if batch.failed:
            message += f", {batch.failed} failed: {batch.error}"
        if batch.skipped:
            message += f". Files unreachable: {', '.join(batch.skipped)}"
        finish_thumbnails(message)
        return None
    requests = [("generate", (*item, batch.style, batch.overwrite)) for item in items]
    batch.work = preview_cache.submit_manual(requests, batch.cancelled)
    thumbnail_status = f"Thumbnails {batch.done} / {batch.total}"
    return .15


class GREYBROWSER_OT_GenerateThumbnails(bpy.types.Operator):
    bl_idname = "greybrowser.generate_thumbnails"
    bl_label = "Generate Missing Thumbnails"
    bl_description = "Generate local previews for downloaded assets without supplied thumbnails"
    source: StringProperty(options={"HIDDEN", "SKIP_SAVE"})

    def execute(self, context):
        global thumbnail_batch, thumbnail_status
        prefs = preferences(context)
        if thumbnail_batch:
            return {"CANCELLED"}
        base = Path(bpy.utils.extension_path_user(PACKAGE, path="catalog", create=True))
        scope = self.source or prefs.thumbnail_scope
        libraries = []
        sources = ("PBR", "POLYHAVEN", "QUIXEL") if scope == "ALL" else ("POLYHAVEN",) if scope.startswith("POLY_") else (scope,)
        for source in sources:
            if source not in THUMBNAIL_SOURCES:
                continue
            for _, path, mode, excluded in library_folders(prefs, source):
                if not path:
                    continue
                sections = {"POLY_MATERIALS": ("materials",), "POLY_HDRIS": ("hdris",)}.get(
                    scope, ("materials", "hdris") if source == "POLYHAVEN" else ("materials", "textures", "hdris", "lightmaps"))
                libraries.append((source, path, catalog_cache(base, source, path, mode, excluded), sections, mode, excluded))
        if not libraries:
            self.report({"WARNING"}, "Set a library folder in GreyBrowser Preferences")
            return {"CANCELLED"}
        style = prefs.thumbnail_style
        future = background.submit(thumbnail.candidates, libraries, style, prefs.thumbnail_hdr,
                                   overwrite=prefs.thumbnail_overwrite)
        thumbnail_batch = SimpleNamespace(style=style, future=future, cancelled=Event(),
                                          overwrite=prefs.thumbnail_overwrite, iterator=None, work=None,
                                          total=0, done=0, written=0, failed=0, error="")
        thumbnail_status = "Finding missing thumbnails"
        background.watch(generate_next_thumbnail, 0.02)
        refresh_open_browsers()
        redraw()
        return {"FINISHED"}


class GREYBROWSER_OT_CancelThumbnails(bpy.types.Operator):
    bl_idname = "greybrowser.cancel_thumbnails"
    bl_label = "Cancel Thumbnail Generation"

    def execute(self, context):
        if not thumbnail_batch:
            return {"CANCELLED"}
        thumbnail_batch.cancelled.set()
        thumbnail_batch.future.cancel()
        if thumbnail_batch.work:
            thumbnail_batch.work.cancel()
        background.stop_watching(generate_next_thumbnail)
        finish_thumbnails(f"Thumbnail generation cancelled. {thumbnail_batch.written} saved")
        return {"FINISHED"}


class GREYBROWSER_OT_BrowseAction(bpy.types.Operator):
    bl_idname = "greybrowser.browse_action"
    bl_label = "Browse GreyBrowser"
    bl_options = {"INTERNAL"}

    action: StringProperty()
    value: StringProperty()

    @classmethod
    def description(cls, context, properties):
        if properties.action == "REMOVE_SEARCH_CHIP":
            return f"Remove the {properties.value} search filter"
        if properties.action == "SELECT":
            asset = by_id.get(properties.value, {})
            sizes = sorted(asset.get("local_variants", ()), key=lambda size: int(size[:-1]))
            details = (
                "On disk: " + ", ".join(s.upper() for s in sizes) if sizes else "")
            source = LIBRARY_LABELS.get(asset.get("_source"), "")
            return " · ".join(filter(None, (asset.get("name", ""), source, details)))
        return cls.bl_label

    def invoke(self, context, event):
        global last_card_click
        if self.action != "SELECT":
            last_card_click = None
            return self.execute(context)
        target = (context.window.as_pointer(), self.value)
        last_card_click = asset_actions.next_click(
            last_card_click, target, event, context.preferences.inputs.mouse_double_click_time)
        if last_card_click is None:
            asset = browser_state.select(context.window_manager.greybrowser, self.value, by_id)
            if asset:
                queue_primary_action(context, asset)
                return {"FINISHED"}
        return self.execute(context)

    def execute(self, context):
        state = context.window_manager.greybrowser
        if self.action == "CATEGORY":
            browser_view.set_category(state, self.value)
            remember_popup(state, context)
            refresh_open_browsers()
            redraw()
        elif self.action == "PAGE":
            state.page = int(self.value)
        elif self.action == "REMOVE_SEARCH_CHIP":
            remove_search_chip(state, self.value)
        elif self.action != "SELECT" or not browser_state.select(state, self.value, by_id):
            return {"CANCELLED"}
        return {"FINISHED"}


def action(row, label, kind, value, **kwargs):
    op = row.operator("greybrowser.browse_action", text=label, **kwargs)
    op.action = kind
    op.value = str(value)


def favorite_action(layout, asset_id, *, icon_only=False):
    starred = asset_id in browser_view.favorites
    label = "" if icon_only else "Remove Favorite" if starred else "Add Favorite"
    layout.operator("greybrowser.toggle_favorite", text=label, icon="SOLO_ON" if starred else "SOLO_OFF",
                    depress=starred).asset_id = asset_id


class GREYBROWSER_OT_ToggleFavorite(bpy.types.Operator):
    bl_idname = "greybrowser.toggle_favorite"
    bl_label = "Toggle Favorite"
    bl_description = "Add or remove this asset from Favorites"
    bl_options = {"INTERNAL"}
    asset_id: StringProperty()

    def execute(self, context):
        if self.asset_id not in by_id:
            return {"CANCELLED"}
        state = context.window_manager.greybrowser
        key = shared_favorite_aliases.get(self.asset_id)
        if key:
            try:
                was_starred = self.asset_id in browser_view.favorites
                shared_favorites.toggle(key, was_starred=was_starred)
            except STORE_ERRORS as error:
                self.report({"WARNING"}, f"Could not update shared favorites. {error}")
                return {"CANCELLED"}
            sync_shared_favorites()
            if state.favorites_only and state.selected == self.asset_id and self.asset_id not in browser_view.favorites:
                state.selected = ""
        else:
            browser_view.toggle_favorite(state, self.asset_id)
        remember_popup(state, context)
        refresh_open_browsers()
        redraw()
        return {"FINISHED"}


def asset_info_paths(asset, resolution):
    files = asset_records.resolve_files(asset_catalog(asset), asset, resolution)
    return files.folder, files.paths(), files.note


CUSTOM_IMAGE_LABELS = {"textures": "Texture", "hdris": "HDRI", "lightmaps": "Light Map"}


def read_custom_image_sections():
    try:
        values = json.loads(custom_image_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {key: section for key, section in values.items()
            if section in local_sources.CUSTOM_IMAGE_SECTIONS} if isinstance(values, dict) else {}


def draw_show_under(layout, asset):
    if (not asset or asset.get("_source") != "PBR" or not asset.get("image")
            or asset["section"] not in CUSTOM_IMAGE_LABELS):
        return
    row = layout.row(align=True)
    row.label(text="Show Under")
    detected = asset.get("_detected_section", asset["section"])
    current = asset["section"] if "_detected_section" in asset else "AUTO"
    choices = (("AUTO", f"Automatic ({CUSTOM_IMAGE_LABELS[detected]})"), *CUSTOM_IMAGE_LABELS.items())
    for section, label in choices:
        op = row.operator("greybrowser.show_under", text=label, depress=section == current)
        op.asset_id = asset["_key"]
        op.section = section


class GREYBROWSER_OT_ShowUnder(bpy.types.Operator):
    bl_idname = "greybrowser.show_under"
    bl_label = "Show Under"
    bl_description = "Choose which tab shows this Custom PBR image. Automatic uses its folder's classification"
    bl_options = {"INTERNAL"}
    asset_id: StringProperty(options={"SKIP_SAVE"})
    section: EnumProperty(items=(("AUTO", "Automatic", "Use the folder's classification"),
                                 *((key, label, "") for key, label in CUSTOM_IMAGE_LABELS.items())),
                          options={"SKIP_SAVE"})

    def execute(self, context):
        asset = by_id.get(self.asset_id)
        if not asset:
            return {"CANCELLED"}
        key = asset_records.custom_image_key(asset_catalog(asset).root, asset)
        if not key:
            return {"CANCELLED"}
        stored = read_custom_image_sections()
        updated = stored.copy()
        if self.section == "AUTO":
            updated.pop(key, None)
        else:
            updated[key] = self.section
        if updated != stored:
            try:
                library.atomic_write(custom_image_path.parent, custom_image_path,
                                     lambda path: path.write_text(json.dumps(updated, ensure_ascii=False),
                                                                  encoding="utf-8"))
            except OSError as error:
                self.report({"ERROR"}, f"Could not save Show Under setting: {error}")
                return {"CANCELLED"}
        if updated == custom_image_sections:
            return {"FINISHED"}
        custom_image_sections.clear()
        custom_image_sections.update(updated)
        publish_catalog()
        refresh_open_browsers()
        if context.region_popup:
            context.region_popup.tag_refresh_ui()
        redraw()
        return {"FINISHED"}


def matches_current_view(context):
    state = context.window_manager.greybrowser
    prefs = preferences(context)
    hide_rules = "" if state.show_hidden else prefs.hide_rules
    favorites_filter = frozenset(browser_view.favorites) if state.favorites_only else None
    local_only = not polyhaven_browser.poly_enabled(context) or (state.source == "POLYHAVEN" and state.poly_local_only)
    return catalog_search.filtered(state.section, state.category, state.search, hide_rules, favorites_filter, local_only)


class GREYBROWSER_OT_AssetInfo(bpy.types.Operator):
    bl_idname = "greybrowser.asset_info"
    bl_label = "Asset Info"
    bl_description = "Show source file details and open the asset folder"
    bl_options = {"INTERNAL"}
    asset_id: StringProperty()
    resolution: StringProperty(options={"SKIP_SAVE"})

    def execute(self, context):
        return {"FINISHED"}

    def invoke(self, context, event):
        asset = by_id.get(self.asset_id)
        asset = asset_records.exact_variant(asset, self.resolution)
        if not asset:
            return {"CANCELLED"}
        catalog = asset_catalog(asset)
        self.asset_name = asset["name"]
        try:
            folder, files, self.note = asset_info_paths(asset, int(preferences(context).quixel_resolution))
            self.folder = str(folder) if folder.is_dir() else ""
            self.rows = [image_info.inspect(path) for path in dict.fromkeys(files)]
        except (OSError, RuntimeError, ValueError, KeyError) as error:
            self.rows = []
            self.note = str(error)
            self.folder = ""
            if catalog.source == "QUIXEL":
                try:
                    folder = local_sources.local_path(catalog.root, asset["sidecar"]).parent
                    self.folder = str(folder) if folder.is_dir() else ""
                except (OSError, ValueError, KeyError):
                    pass
        return context.window_manager.invoke_popup(self, width=700)

    def draw(self, context):
        header = self.layout.row(align=True)
        header.label(text=self.asset_name, translate=False)
        backplate_ui.draw_action(header, by_id.get(self.asset_id))
        folder_button = header.row(align=True)
        folder_button.enabled = bool(self.folder)
        folder_button.operator("wm.path_open", text="Open Folder", icon="FILE_FOLDER").filepath = self.folder
        draw_show_under(self.layout, by_id.get(self.asset_id))
        if self.note:
            self.layout.label(text=self.note, translate=False)
        if not self.rows:
            self.layout.label(text="No source images listed")
            return
        box = self.layout.box()
        for values in (("Source File", "Dimensions", "Precision", "File Size"), *self.rows):
            row = box.row()
            columns = row.split(factor=.53)
            columns.label(text=values[0], translate=False)
            details = columns.row()
            for value in values[1:]:
                details.label(text=value, translate=False)


def previews_changed():
    refresh_open_browsers()
    for gallery in tuple(gallery_ui.galleries.values()):
        gallery_ui.refresh_gallery(gallery)
    redraw()


def asset_preview_ref(asset, *, fetch=True, grid=False):
    prefs = preferences(bpy.context)
    return preview_cache.resolve(
        asset, asset_catalog(asset), style=prefs.thumbnail_style,
        poly_cache=polyhaven_browser.poly_cache, allow_poly=polyhaven_browser.poly_enabled(bpy.context),
        fetch=fetch, grid=grid)


def asset_preview_path(asset, *, fetch=True, grid=False):
    file = asset_preview_ref(asset, fetch=fetch, grid=grid)
    return file.path if file else None


def grid_preview(asset):
    try:
        file = asset_preview_ref(asset, grid=True)
        return file, preview_cache.icon(file)
    except (OSError, ValueError):
        return None, None


def preview_for(asset):
    return grid_preview(asset)[1]


def load_preview(path):
    return preview_cache.icon(preview_cache.reference(path))


class GREYBROWSER_OT_FullPreview(bpy.types.Operator):
    bl_idname = "greybrowser.full_preview"
    bl_label = "Full Size"
    bl_options = {"INTERNAL"}

    def invoke(self, context, event):
        self.gallery = gallery_ui.galleries.get(context.window.as_pointer())
        preview = gallery_ui.gallery_preview(self.gallery) if self.gallery else None
        if not preview:
            return {"CANCELLED"}
        self.size = gallery_ui.gallery_size(context, max(preview.image_size))
        self.gallery.full_size = True
        result = gallery_ui.invoke_gallery_popup(self, context, event, self.size, 22)
        if "RUNNING_MODAL" not in result:
            self.cancel(context)
        return result

    def draw(self, context):
        self.layout.label(text=self.gallery.asset["name"], translate=False)
        self.gallery.full_region = context.region_popup
        if preview := gallery_ui.gallery_preview(self.gallery):
            self.layout.template_icon(icon_value=preview.icon_id, scale=self.size / 20)

    def cancel(self, context):
        self.gallery.full_size = False
        self.gallery.full_region = None

    def execute(self, context):
        self.cancel(context)
        return {"FINISHED"}


def material_preview_job(asset, catalog):
    if not catalog.cache or not catalog.reachable or asset.get("remote") or asset["section"] != "materials":
        return None, None
    local = dict(asset, preview="")
    path = thumbnail.destination(catalog.cache, local, "SPHERE", size=512)
    return path, ("generate", (catalog.root, catalog.cache, local, "SPHERE", True, 512))


class GREYBROWSER_OT_RegenerateMaterialPreview(bpy.types.Operator):
    bl_idname = "greybrowser.regenerate_material_preview"
    bl_label = "Regenerate Preview"
    bl_description = "Render a 512 × 512 sphere from the downloaded material files"
    bl_options = {"INTERNAL"}

    def execute(self, context):
        gallery = gallery_ui.galleries.get(context.window.as_pointer()) if context.window else None
        asset = by_id.get(gallery.asset["_key"]) if gallery else None
        if asset is None:
            return {"CANCELLED"}
        catalog = asset_catalog(asset)
        path, job = material_preview_job(asset, catalog)
        if not path or gallery.root != catalog.root:
            return {"CANCELLED"}
        gallery.generated = path
        preview_cache.failed_local.discard(path)
        preview_cache.queue_local(path, job)
        gallery_ui.refresh_gallery(gallery)
        return {"FINISHED"}


class GREYBROWSER_OT_Preview(bpy.types.Operator):
    bl_idname = "greybrowser.preview"
    bl_label = "Asset Info and Preview"
    asset_id: StringProperty()

    def invoke(self, context, event):
        asset = by_id.get(self.asset_id)
        if not asset:
            return {"CANCELLED"}
        window = context.window.as_pointer()
        try:
            main_file = asset_preview_ref(asset)
        except (OSError, ValueError):
            main_file = None
        catalog = asset_catalog(asset)
        generated, _ = material_preview_job(asset, catalog)
        if not (main_file or generated or asset.get("online_preview_name")):
            bpy.ops.greybrowser.asset_info("INVOKE_DEFAULT", asset_id=self.asset_id)
            return {"FINISHED"}
        self.gallery = SimpleNamespace(window=window, asset=asset, root=catalog.root,
                                       generated=generated if not asset.get("preview") else None,
                                       region=None, full_region=None, full_size=False,
                                       pixel_limit=max(512, min(context.window.width, context.window.height)),
                                       previews=bpy.utils.previews.new(), revisions={})
        if main_file:
            gallery_ui.gallery_image(self.gallery, main_file)
        self.details = "Available to download" if asset.get("remote") else ""
        if not self.details:
            try:
                _, files, note = asset_info_paths(asset, int(preferences(context).quixel_resolution))
                if files:
                    _, dimensions, precision, _ = image_info.inspect(files[0])
                    self.details = " · ".join(part for part in (note, dimensions, precision) if part and part != "—")
            except (OSError, RuntimeError, ValueError, KeyError):
                pass
        # Keep a stable gallery frame while previews of different sizes are displayed.
        self.size = gallery_ui.gallery_size(context, 512)
        gallery_ui.galleries[window] = self.gallery
        controls = 22 * (1 + bool(self.details))
        if asset_records.custom_image_key(catalog.root, asset):
            controls += 22
        popup = gallery_ui.invoke_gallery_popup(self, context, event, self.size, controls)
        if "RUNNING_MODAL" not in popup:
            self.cancel(context)
        return popup

    def draw(self, context):
        gallery = self.gallery
        gallery.region = context.region_popup
        header = self.layout.row(align=True)
        header.label(text=gallery.asset["name"], translate=False)
        header.label(text=LIBRARY_LABELS[gallery.asset["_source"]], translate=False)
        header.operator_context = "INVOKE_DEFAULT"
        if gallery.asset.get("polyhaven_slug"):
            draw_poly_download(header, gallery.asset)
            backplate_ui.draw_action(header, gallery.asset)
        if not gallery.asset.get("remote"):
            header.operator("greybrowser.asset_info", text="Files", icon="FILE_FOLDER").asset_id = gallery.asset["_key"]
        current = by_id.get(self.asset_id)
        if current and material_preview_job(current, asset_catalog(current))[0]:
            header.operator("greybrowser.regenerate_material_preview", icon="FILE_REFRESH")
        draw_show_under(self.layout, by_id.get(self.asset_id))
        if self.details:
            self.layout.label(text=self.details, translate=False)
        message = ("Loading Preview…" if (preview_cache.downloads or preview_cache.local_queue
                                            or preview_cache.local_batch or preview_cache.manual_batch)
                   else "Preview Unavailable")
        preview = gallery_ui.gallery_preview(gallery)
        if preview:
            if gallery_ui.gallery_size(context, max(preview.image_size)) > self.size:
                header.operator_context = "INVOKE_DEFAULT"
                header.operator("greybrowser.full_preview", icon="FULLSCREEN_ENTER")
        frame = self.layout.column(align=True)
        frame.ui_units_y = self.size / 20
        if preview:
            native_size = max(preview.image_size) / context.preferences.system.ui_scale
            display_size = min(self.size, native_size)
            content_height = display_size
        else:
            content_height = 20
        top_padding = (self.size - content_height) / 2
        if top_padding > 0:
            spacer = frame.row()
            spacer.ui_units_y = top_padding / 20
            spacer.label(text=" ")
        row = frame.row()
        row.alignment = "CENTER"
        if preview:
            row.template_icon(icon_value=preview.icon_id, scale=display_size / 20)
        else:
            row.label(text=message, icon="IMAGE_DATA")
    def cancel(self, context):
        gallery_ui.close_gallery(self.gallery)

    def execute(self, context):
        if hasattr(self, "gallery"):
            self.cancel(context)
            return {"FINISHED"}
        return self.invoke(context, None)


class GREYBROWSER_OT_Import(bpy.types.Operator):
    bl_idname = "greybrowser.import_asset"
    bl_label = "Import Asset"
    bl_options = {"UNDO", "INTERNAL"}
    asset_id: StringProperty()
    mode: StringProperty()
    projection: StringProperty(options={"HIDDEN", "SKIP_SAVE"})
    resolution: StringProperty(options={"HIDDEN", "SKIP_SAVE"})
    color_treatment: EnumProperty(name="Color Treatment", items=(
        ("AUTO", "Automatic", "Use the texture role and image node type"),
        ("COLOR", "Color", "Use sRGB for regular images and linear RGB for HDR and EXR"),
        ("DATA", "Non-Color", "Read the image as raw numeric values"),
    ), options={"SKIP_SAVE"})

    def invoke(self, context, event):
        if self.mode not in asset_actions.OCTANE_IMAGES:
            return self.execute(context)
        try:
            target = asset_actions.texture_target(context)
        except ValueError as error:
            self.report({"ERROR"}, str(error))
            return {"CANCELLED"}
        self.target_id = target.session_uid
        self.target_name = target.name
        return context.window_manager.invoke_props_dialog(
            self, width=350, title=asset_actions.OCTANE_IMAGES[self.mode][0], confirm_text="Add Image")

    def draw(self, context):
        self.layout.label(text=self.target_name, icon="NODETREE", translate=False)
        self.layout.prop(self, "color_treatment")

    def execute(self, context):
        asset = by_id.get(self.asset_id)
        asset = asset_records.exact_variant(asset, self.resolution)
        if not asset or asset.get("remote") or asset["section"] in asset_records.ENVIRONMENT_SECTIONS:
            return {"CANCELLED"}
        supported = asset_actions.TEXTURE_MODES if asset["section"] == "textures" else asset_actions.MATERIAL_MODES
        if self.mode not in supported:
            return {"CANCELLED"}
        catalog = asset_catalog(asset)
        try:
            if hasattr(self, "target_id") and asset_actions.texture_target(context).session_uid != self.target_id:
                raise ValueError("The shader tree changed. Reopen Add Image")
            files = asset_records.resolve_files(catalog, asset, int(preferences(context).quixel_resolution),
                                                for_import=True)
            prefs = preferences(context)
            model = asset_actions.import_asset(context, catalog.root, asset, files, self.mode, self.projection,
                                               material_renderer(context), prefs.octane_model,
                                               color_treatment=self.color_treatment,
                                               cycles_displacement=prefs.cycles_displacement)
        except OSError:
            refresh_failed_import(catalog)
            self.report({"WARNING"}, "Files Unreachable")
            return {"CANCELLED"}
        except (RuntimeError, ValueError, TypeError, KeyError) as error:
            self.report({"ERROR"}, str(error))
            return {"CANCELLED"}
        omitted = ("Anisotropic rotation map skipped"
                   if model == "OPENPBR" and "Anisotropic Rotation" in files.maps else "")
        detail = " · ".join(filter(None, (octane_shader.MODELS[model][0] if model else "", files.note, omitted)))
        self.report({"INFO"}, f'{asset["name"]} ({detail})' if detail else asset["name"])
        return {"FINISHED"}


def draw_mapping(layout, state, *, panel=False):
    controls = layout.column(align=True) if panel else layout.row(align=True)
    if not panel:
        controls.prop(state, "mapping")
    controls.prop(state, "scale", text="Import Size")
    if panel or state.mapping != "UV":
        controls.prop(state, "blend")
    controls.prop(state, "advanced", text="Advanced" if panel else "", icon="PREFERENCES")
    if state.advanced:
        advanced = layout.column()
        advanced.prop(state, "rotation")
        advanced.prop(state, "offset")


class GREYBROWSER_OT_MaterialPie(bpy.types.Operator):
    bl_idname = "greybrowser.material_pie"
    bl_label = "Material Actions"
    bl_options = {"INTERNAL"}

    asset_id: StringProperty()

    def invoke(self, context, event):
        asset = by_id.get(self.asset_id)
        if not asset or asset["section"] != "materials":
            return {"CANCELLED"}

        open_material_pie(context, event, asset)
        return {"FINISHED"}


def refresh_failed_import(catalog):
    if catalog.check_root():
        publish_catalog()
        refresh_open_browsers()
        redraw()


class GREYBROWSER_OT_UseAsWorld(bpy.types.Operator):
    bl_idname = "greybrowser.use_as_world"
    bl_label = "Use as World"
    bl_description = "Use this HDRI for the scene's lighting and background"
    bl_options = {"UNDO", "INTERNAL"}
    asset_id: StringProperty()
    mode: StringProperty(default="WORLD", options={"SKIP_SAVE", "HIDDEN"})
    resolution: StringProperty(options={"SKIP_SAVE", "HIDDEN"})

    def execute(self, context):
        asset = by_id.get(self.asset_id)
        asset = asset_records.exact_variant(asset, self.resolution)
        if not asset or asset.get("remote") or asset["section"] not in asset_records.ENVIRONMENT_SECTIONS or not context.scene.is_editable:
            return {"CANCELLED"}
        if self.mode not in asset_actions.ENVIRONMENT_MODES:
            return {"CANCELLED"}
        catalog = asset_catalog(asset)
        try:
            path = asset_records.environment_path(catalog, asset)
            if not path.is_file():
                raise FileNotFoundError(path)
            asset_actions.apply_environment(context, asset, path, self.mode, material_renderer(context))
        except OSError:
            refresh_failed_import(catalog)
            self.report({"WARNING"}, "Files Unreachable")
            return {"CANCELLED"}
        except (RuntimeError, ValueError) as error:
            self.report({"ERROR"}, str(error))
            return {"CANCELLED"}
        self.report({"INFO"}, asset["name"])
        return {"FINISHED"}


def open_asset_pie(context, event, asset):
    if asset["section"] == "materials":
        open_material_pie(context, event, asset, draw_action=experimental_browser.draw_asset_action)
    elif asset["section"] in asset_records.ENVIRONMENT_SECTIONS:
        def draw(menu, draw_context):
            pie = menu.layout.menu_pie()
            for action in asset_actions.ENVIRONMENT_PIE:
                if action == asset_actions.VISIBLE_CARD and not asset.get("area_light"):
                    continue
                if asset.get("area_light") and action in {asset_actions.WORLD, asset_actions.REPLACE_WORLD}:
                    pie.separator()
                    continue
                experimental_browser.draw_asset_action(pie, asset, action)
            pie.operator_context = "INVOKE_DEFAULT"
            pie.operator("greybrowser.preview", text="Info", icon="INFO").asset_id = asset["_key"]
            backplate_ui.draw_action(pie, asset)
        context.window_manager.popup_menu_pie(event, draw, title=asset["name"])


def open_material_pie(context, event, asset, draw_action=asset_actions.draw):
    def draw(menu, draw_context):
        pie = menu.layout.menu_pie()
        if material_renderer(draw_context) == "OCTANE":
            slot = pie.column(align=True)
            slot.enabled = bool(asset.get("remote") or asset_catalog(asset).reachable)
            for action in asset_actions.OCTANE_PROJECTION_ACTIONS:
                draw_action(slot, asset, action)
        else:
            pie.separator()
        pie.separator()
        box = pie.box()
        box.label(text="Mapping Settings")
        draw_mapping(box, draw_context.window_manager.greybrowser, panel=True)
        for action in asset_actions.MATERIAL_PIE:
            slot = pie.column()
            slot.enabled = asset.get("remote") or asset_catalog(asset).reachable
            draw_action(slot, asset, action)

    context.window_manager.popup_menu_pie(event, draw, title=asset["name"])

def draw_card_context_menu(menu, context):
    asset = by_id.get(getattr(context, "greybrowser_card", None))
    if not asset:
        return
    menu.layout.separator()
    favorite_action(menu.layout, asset["_key"])
    info = menu.layout.row()
    info.operator_context = "INVOKE_DEFAULT"
    info.operator("greybrowser.preview", icon="INFO").asset_id = asset["_key"]
    catalog = asset_catalog(asset)
    if catalog.reachable or asset.get("remote"):
        row = menu.layout.row()
        row.context_string_set("greybrowser_native_asset", asset["_key"])
        row.menu(GREYBROWSER_MT_NativeAssetActions.bl_idname, text="Asset Actions")
    if asset["section"] == "materials":
        menu.layout.operator_context = "INVOKE_DEFAULT"
        menu.layout.operator("greybrowser.material_pie", icon="MATERIAL").asset_id = asset["_key"]
    elif asset["section"] in asset_records.ENVIRONMENT_SECTIONS:
        asset_actions.draw(menu.layout, asset, asset_actions.primary(asset))


def draw_card(card, asset, icon_scale, state, name_width):
    lines = textwrap.wrap(asset["name"], width=name_width, max_lines=2, placeholder="...")
    card = card.box()
    draw_card_info(card, asset)
    # Draw the preview and caption over one native button covering the card.
    artwork = card.column(align=True)
    artwork.ui_units_y = 0.01
    selected = state.selected == asset["_key"]
    starred = asset["_key"] in browser_view.favorites
    preview = preview_for(asset)
    if preview:
        artwork.template_icon(icon_value=preview.icon_id, scale=icon_scale)
    else:
        placeholder = artwork.row()
        placeholder.scale_y = icon_scale
        placeholder.label(text="", icon="IMAGE_DATA")
    for index, line in enumerate((lines + ["", ""])[:2]):
        caption = artwork.row()
        caption.alignment = "CENTER"
        icon = ("CHECKMARK" if selected else "SOLO_ON" if starred else "NONE") if index == 0 else "NONE"
        caption.label(text=line or " ", translate=False, icon=icon)
    if state.source == "ALL":
        caption = artwork.row()
        caption.alignment = "CENTER"
        caption.label(text=LIBRARY_LABELS[asset["_source"]], translate=False)

    hit_area = card.row(align=True)
    hit_area.scale_y = icon_scale + (3 if state.source == "ALL" else 2)
    hit_area.operator_context = "INVOKE_DEFAULT"
    hit_area.context_string_set("greybrowser_card", asset["_key"])
    action(hit_area, "", "SELECT", asset["_key"], emboss=False, depress=state.selected == asset["_key"])


def asset_categories(asset):
    if "categories" in asset:
        return list(map(tuple, asset["categories"]))
    return [(asset["category"],)] if asset.get("category") else []


catalog_search = asset_records.CatalogSearch(asset_categories, asset_catalog)


class GREYBROWSER_MT_Categories(bpy.types.Menu):
    bl_idname = "GREYBROWSER_MT_categories"
    bl_label = "Categories"

    def draw(self, context):
        layout = self.layout
        state = context.window_manager.greybrowser
        _, members = catalog_search.section(state.section)
        active = asset_records.category_path(state.category, members)
        path = asset_records.category_path(getattr(context, "greybrowser_category", ""), members)
        layout.operator_context = "EXEC_DEFAULT"
        label = f"All {path[-1]}" if path else "All Categories"
        action(layout, label, "CATEGORY", asset_records.category_key(path),
               icon="CHECKMARK" if active == path else "NONE", translate=not path)
        children = sorted((child for child in members if child[:-1] == path),
                          key=lambda child: child[-1].casefold())
        if children:
            layout.separator()
        parents = {child[:-1] for child in members}
        for child in children:
            key = asset_records.category_key(child)
            if child in parents:
                row = layout.row()
                row.context_string_set("greybrowser_category", key)
                row.menu(self.bl_idname, text=child[-1], translate=False,
                         icon="CHECKMARK" if active[:len(child)] == child else "NONE")
            else:
                action(layout, child[-1], "CATEGORY", key,
                       icon="CHECKMARK" if active == child else "NONE", translate=False)


def search_chips(state):
    return asset_records.search_chips(state.search)


def remove_search_chip(state, token):
    state.search = asset_records.remove_search_chip(state.search, token)
    redraw()


class GREYBROWSER_MT_SearchChips(bpy.types.Menu):
    bl_idname = "GREYBROWSER_MT_search_chips"
    bl_label = "Search Filters"

    def draw(self, context):
        self.layout.operator_context = "EXEC_DEFAULT"
        for token, label in search_chips(context.window_manager.greybrowser):
            action(self.layout, label, "REMOVE_SEARCH_CHIP", token, icon="X", translate=False)


def draw_search_chips(layout, state, width):
    chips = search_chips(state)
    if not chips:
        return
    row = layout.row(align=True)
    row.alignment = "LEFT"
    row.operator_context = "EXEC_DEFAULT"
    limit = max(1, min(5, int(width // 140)))
    for token, label in chips[:limit]:
        caption = label if len(label) <= 19 else label[:18] + "…"
        action(row, caption, "REMOVE_SEARCH_CHIP", token, icon="X", translate=False)
    if len(chips) > limit:
        row.menu(GREYBROWSER_MT_SearchChips.bl_idname, text="More Filters", icon="DOWNARROW_HLT")


def remember_grid_position(state, context, asset_key, index):
    if (state.scroll_asset, state.scroll_index) == (asset_key, index):
        return
    state.scroll_asset = asset_key
    state.scroll_index = index
    remember_popup(state, context)


def draw_compact_browser(layout, context):
    state = context.window_manager.greybrowser
    prefs = preferences(context)
    if prefs.auto_rescan_libraries:
        background.watch(poll_library_refresh, .2)
    width = context.region.width / context.preferences.system.ui_scale
    list_view = prefs.compact_view == "LIST"
    layout.prop(state, "source", text="Library")
    draw_update_offer(layout, context)
    toolbar = layout.row(align=True)
    toolbar.prop(state, "search", text="", icon="VIEWZOOM")
    toolbar.prop(state, "favorites_only", text="", icon="SOLO_ON" if state.favorites_only else "SOLO_OFF")
    _, members = catalog_search.section(state.section) if catalog_source == state.source else ((), {})
    category = asset_records.category_path(state.category, members)
    filters = layout.row(align=True)
    category_button = filters.row(align=True)
    category_button.context_string_set("greybrowser_category", "")
    category_button.menu(GREYBROWSER_MT_Categories.bl_idname, text=" → ".join(category) or "All Categories",
                         icon="FILTER", translate=not category)
    if state.source == "POLYHAVEN" and polyhaven_browser.poly_enabled(context):
        filters.prop(state, "poly_local_only", text="", icon="FILE_FOLDER")
    if prefs.hide_rules.strip():
        filters.prop(state, "show_hidden", text="", icon="HIDE_OFF" if state.show_hidden else "HIDE_ON")
    display = layout.row(align=True)
    modes = display.row(align=True)
    modes.prop_enum(prefs, "compact_view", "GRID", text="Grid")
    modes.prop_enum(prefs, "compact_view", "LIST", text="List")
    display.prop(prefs, "compact_list_rows" if list_view else "compact_rows")
    if state.source in THUMBNAIL_SOURCES or state.source == "ALL":
        draw_thumbnail_action(toolbar, source=state.source, icon_only=True)
    toolbar.operator("greybrowser.rescan", text="", icon="FILE_REFRESH")
    sections = available_sections(context)
    tabs = layout.grid_flow(row_major=True, columns=2, even_columns=True, align=True) if (
        width < 255 and len(sections) > 2) else layout.row(align=True)
    for section in sections:
        tabs.prop_enum(state, "section", section)
    draw_search_chips(layout, state, width)

    if catalog_source != state.source:
        background.watch(load_native_browser, 0.0)
        layout.label(text="Loading Library…", icon="TIME")
        return
    matches = matches_current_view(context)
    selected = browser_state.selected_asset(state, matches, by_id)
    if matches:
        draw_native_actions(layout, context, selected)
        layout.label(text=f"{len(matches):,} assets")
        rows = prefs.compact_list_rows if list_view else prefs.compact_rows
        native_list.draw(layout, state, matches, rows, grid=not list_view)
    else:
        layout.label(text=status or "No matching assets")

    if selected:
        draw_native_selection(layout, context, selected, width)
    if status and matches:
        layout.label(text=status)
    if "POLYHAVEN" in active_sources(state.source):
        polyhaven_browser.draw_status(layout, state.source == "POLYHAVEN" or prefs.polyhaven_in_all)
    if (state.source in THUMBNAIL_SOURCES or state.source == "ALL") and thumbnail_status:
        layout.label(text=thumbnail_status)


def native_material_target(obj):
    if issue := asset_actions.apply_target_error(obj):
        return issue, "INFO", False
    if obj.type == "MESH" and obj.mode == "EDIT":
        count = obj.data.total_face_sel
        message = f"Apply to {count} selected {'face' if count == 1 else 'faces'}" if count else "Select faces to apply"
        return message, "FACESEL", count > 0
    return "Apply to active object", "OBJECT_DATA", True


def draw_native_selection(layout, context, asset, width):
    details = layout.box()
    for line in textwrap.wrap(asset["name"], max(12, int((width - 24) / 7))):
        details.label(text=line, translate=False)
    details.label(text=LIBRARY_LABELS[asset["_source"]], translate=False)
    if asset["section"] == "materials":
        message, icon, _ = native_material_target(context.object)
        details.label(text=message, icon=icon)


def draw_native_actions(layout, context, asset):
    buttons = layout.row(align=True)
    if asset is None:
        buttons.label(text="Select an asset", icon="INFO")
        return
    catalog = asset_catalog(asset)
    if catalog.reachable or asset.get("remote"):
        primary = buttons.row(align=True)
        primary.enabled = asset["section"] != "materials" or native_material_target(context.object)[2]
        asset_actions.draw(primary, asset, asset_actions.primary(asset))
        menu = buttons.row(align=True)
        menu.context_string_set("greybrowser_native_asset", asset["_key"])
        menu.menu(GREYBROWSER_MT_NativeAssetActions.bl_idname, text="", icon="DOWNARROW_HLT")
        if asset.get("remote"):
            draw_poly_download(buttons, asset, icon_only=True)
    else:
        buttons.label(text="Checking Library…" if catalog.job else "Files Unreachable",
                      icon="TIME" if catalog.job else "ERROR")
    favorite_action(buttons, asset["_key"], icon_only=True)
    info = buttons.row(align=True)
    info.operator_context = "INVOKE_DEFAULT"
    info.operator("greybrowser.preview", text="", icon="INFO").asset_id = asset["_key"]


class GREYBROWSER_MT_NativeAssetActions(bpy.types.Menu):
    bl_idname = "GREYBROWSER_MT_native_asset_actions"
    bl_label = "Asset Actions"

    def draw(self, context):
        asset = by_id.get(getattr(context, "greybrowser_native_asset", ""))
        if asset is None:
            return
        layout = self.layout
        renderer = material_renderer(context)
        can_apply = native_material_target(context.object)[2] if asset["section"] == "materials" else True
        for choice in asset_actions.footer(asset, renderer):
            row = layout.row()
            if choice.mode == "APPLY":
                row.enabled = can_apply
            asset_actions.draw(row, asset, choice)
        if asset["section"] == "materials":
            layout.separator()
            projections = layout.column(align=True)
            projections.enabled = can_apply
            for choice in asset_actions.MATERIAL_PIE:
                if choice.projection:
                    asset_actions.draw(projections, asset, choice)
            if renderer == "OCTANE":
                for choice in asset_actions.OCTANE_PROJECTION_ACTIONS:
                    asset_actions.draw(projections, asset, choice)
            draw_mapping(layout.box(), context.window_manager.greybrowser, panel=True)
        backplate_ui.draw_action(layout, asset)


def load_native_browser():
    context = bpy.context
    ensure_index(context)
    start_update_check(context)
    redraw()


def reveal_native_browser(context):
    window, area = context.window, context.area
    space = area.spaces.active
    space.show_region_ui = True
    area.tag_redraw()
    deadline = monotonic() + 1.0

    def focus_tab():
        try:
            if area not in window.screen.areas[:] or area.spaces.active != space or not space.show_region_ui:
                return None
            sidebar = next((region for region in area.regions if region.type == "UI"), None)
            if sidebar:
                sidebar.active_panel_category = "GreyBrowser"
                sidebar.tag_redraw()
                return None
        except ReferenceError:
            return None
        except (TypeError, ValueError):
            pass
        return .05 if monotonic() < deadline else None

    background.watch(focus_tab, 0.0)
    background.watch(load_native_browser, 0.0)


class GREYBROWSER_OT_Open(bpy.types.Operator):
    bl_idname = "greybrowser.open"
    bl_label = "Open GreyBrowser"

    @classmethod
    def poll(cls, context):
        return bool(context.area and context.area.type in {"VIEW_3D", "NODE_EDITOR"})

    def execute(self, context):
        prefs = preferences(context)
        if prefs.browser_mode == "NATIVE":
            if context.area.type == "NODE_EDITOR" and context.space_data.tree_type != "ShaderNodeTree":
                self.report({"INFO"}, "Open the GreyBrowser sidebar in the 3D View or Shader Editor")
                return {"CANCELLED"}
            reveal_native_browser(context)
            return {"FINISHED"}
        region = next((region for region in context.area.regions if region.type == "WINDOW"), None)
        if not region:
            return {"CANCELLED"}
        ensure_index(context)
        start_update_check(context)
        with context.temp_override(region=region):
            if (context.area.type == "VIEW_3D" and prefs.experimental_floating
                    and experimental_browser.open_floating(context)):
                return {"FINISHED"}
            bpy.ops.greybrowser.experimental("INVOKE_DEFAULT")
        return {"FINISHED"}

    def invoke(self, context, event):
        return self.execute(context)


class BrowserPanel:
    bl_label = "GreyBrowser"
    bl_region_type = "UI"
    bl_category = "GreyBrowser"

    def draw(self, context):
        prefs = preferences(context)
        native = prefs.browser_mode == "NATIVE"
        layout = self.layout
        row = layout.row(align=True)
        if not native:
            row.operator("greybrowser.open", icon="ASSET_MANAGER")
        folders = row.row(align=True)
        folders.operator_context = "INVOKE_DEFAULT"
        folders.operator("greybrowser.library_folders", text="Library Folders" if native else "", icon="FILE_FOLDER")
        if native:
            mapping = row.row(align=True)
            mapping.operator_context = "INVOKE_REGION_WIN"
            mapping.operator("greybrowser.adjust_materials", text="", icon="MATERIAL")
        row.operator("preferences.addon_show", text="", icon="PREFERENCES").module = PACKAGE
        if not native:
            row.operator("greybrowser.review_unused_materials", text="", icon="TRASH")
            layout.prop(prefs, "compact_grid", text="Show Sidebar Browser")
        if native or prefs.compact_grid:
            draw_compact_browser(layout, context)
        tools = layout
        if native:
            header, tools = layout.panel("greybrowser_native_tools", default_closed=True)
            header.label(text="Tools")
            if tools is None:
                return
            tools.operator("greybrowser.review_unused_materials", icon="TRASH")
        else:
            mapping = tools.row()
            mapping.operator_context = "INVOKE_REGION_WIN"
            mapping.operator("greybrowser.activate_material_mapping", icon="MATERIAL")
        if context.object and context.object.active_material:
            repair = tools.row()
            repair.operator_context = "INVOKE_DEFAULT"
            repair.operator("greybrowser.texture_repair", text="Match From One File", icon="FILE_IMAGE").mode = "ANCHOR"
        importer = tools.row()
        importer.operator_context = "INVOKE_DEFAULT"
        importer.operator("greybrowser.import_materialx", icon="FILE_FOLDER")


class GREYBROWSER_PT_Viewport(BrowserPanel, bpy.types.Panel):
    bl_space_type = "VIEW_3D"


class GREYBROWSER_PT_Shader(BrowserPanel, bpy.types.Panel):
    bl_space_type = "NODE_EDITOR"

    @classmethod
    def poll(cls, context):
        return context.space_data.tree_type == "ShaderNodeTree"


class GREYBROWSER_MT_Viewport(bpy.types.Menu):
    bl_idname = "GREYBROWSER_MT_viewport"
    bl_label = "GreyBrowser"

    def draw(self, context):
        layout = self.layout
        layout.operator_context = "INVOKE_REGION_WIN"
        layout.operator("greybrowser.open", icon="ASSET_MANAGER")
        layout.operator("greybrowser.activate_material_mapping", icon="MATERIAL")
        layout.separator()
        layout.operator("greybrowser.library_folders", icon="FILE_FOLDER")
        layout.operator("preferences.addon_show", text="Preferences", icon="PREFERENCES").module = PACKAGE


def draw_viewport_header(header, context):
    if preferences(context).viewport_menu:
        layout = header.layout
        layout.separator_spacer()
        layout.operator("wm.call_menu", text="GreyBrowser", icon="TRIA_DOWN").name = GREYBROWSER_MT_Viewport.bl_idname


classes = (*backplate_ui.classes, materialx_import.GREYBROWSER_OT_ImportMaterialX,
           native_list.GREYBROWSER_SidebarItem, GREYBROWSER_Settings,
           native_list.GREYBROWSER_UL_Assets, native_list.GREYBROWSER_UL_GridRows,
           GREYBROWSER_CustomFolder, theme.GREYBROWSER_ThemeColors, GREYBROWSER_Preferences,
           GREYBROWSER_OT_CustomFolder, GREYBROWSER_OT_Rescan,
           GREYBROWSER_OT_ToggleLibrary, GREYBROWSER_OT_LibraryFolders,
           GREYBROWSER_OT_CheckUpdate, GREYBROWSER_OT_InstallUpdate,
           *polyhaven_browser.classes,
           GREYBROWSER_OT_ExportTaggingSample,
           *light_cards.classes,
           GREYBROWSER_OT_GenerateThumbnails, GREYBROWSER_OT_CancelThumbnails,
           GREYBROWSER_OT_ToggleFavorite, GREYBROWSER_OT_ShowUnder, GREYBROWSER_OT_AssetInfo,
           GREYBROWSER_MT_Categories, GREYBROWSER_MT_SearchChips, GREYBROWSER_MT_NativeAssetActions,
           GREYBROWSER_OT_BrowseAction,
           GREYBROWSER_OT_Preview, GREYBROWSER_OT_FullPreview, GREYBROWSER_OT_RegenerateMaterialPreview,
           GREYBROWSER_OT_Import, GREYBROWSER_OT_MaterialPie, GREYBROWSER_OT_UseAsWorld,
           GREYBROWSER_OT_Open,
           experimental_browser.GREYBROWSER_OT_Experimental, experimental_browser.GREYBROWSER_MT_ExperimentalTools,
           experimental_browser.GREYBROWSER_OT_GridAssetAction,
           *material_adjust.classes, *texture_repair.classes,
           mapping_panel.GREYBROWSER_OT_MappingPanel,
           material_gizmo.GREYBROWSER_OT_ActivateMaterialMapping,
           material_gizmo.GREYBROWSER_GT_MappingLink,
           material_gizmo.GREYBROWSER_GT_MappingPosition,
           material_gizmo.GREYBROWSER_GT_FlatMappingHandle,
           material_gizmo.GREYBROWSER_OT_MoveMappingGizmo,
           material_gizmo.GREYBROWSER_OT_MappingDropdown,
           material_gizmo.GREYBROWSER_GT_MappingDropdowns,
           material_gizmo.GREYBROWSER_GT_LightingSliders,
           material_gizmo.GREYBROWSER_GGT_MaterialMapping,
           material_gizmo.GREYBROWSER_GGT_MappingReadout,
           GREYBROWSER_MT_Viewport, GREYBROWSER_PT_Viewport, GREYBROWSER_PT_Shader)


def register():
    global preview_cache, background
    background = jobs.BackgroundJobs()
    catalog_lifecycle.submit = background.submit
    preview_cache = PreviewRuntime(background, previews_changed)
    for cls in classes:
        bpy.utils.register_class(cls)
    bpy.types.TOPBAR_MT_file_import.append(materialx_import.draw_import_menu)
    bpy.types.VIEW3D_MT_object.append(material_adjust.draw_material_controls_menu)
    bpy.types.VIEW3D_MT_edit_mesh.append(material_adjust.draw_material_controls_menu)
    bpy.types.VIEW3D_HT_header.append(draw_viewport_header)
    bpy.types.VIEW3D_HT_header.prepend(material_gizmo.draw_mode_selector)
    light_cards.register_controls()
    gizmo_readout.register()
    bpy.types.WindowManager.greybrowser = PointerProperty(type=GREYBROWSER_Settings)
    if not bpy.app.background:
        for tool in material_gizmo.tools:
            # Keep the separator outside Blender's Scale flyout.
            bpy.utils.register_tool(tool, after={"builtin.scale_cage", "builtin.scale"}, separator=True, group=True)
    global popup_path, custom_image_path
    popup_path = Path(bpy.utils.extension_path_user(PACKAGE, create=True)) / "popup-settings.json"
    custom_image_path = popup_path.with_name("custom-image-sections.json")
    custom_image_sections.clear()
    custom_image_sections.update(read_custom_image_sections())
    bpy.app.handlers.load_post.append(restore_popup)
    bpy.app.handlers.load_post.append(experimental_browser.close_restored_windows)
    bpy.app.handlers.load_pre.append(cancel_file_jobs)
    background.watch(restore_popup, 0.0)
    background.watch(experimental_browser.close_restored_windows, 0.0)
    atexit.register(flush_popup_settings)
    bpy.types.UI_MT_button_context_menu.append(draw_card_context_menu)
    config = bpy.context.window_manager.keyconfigs.addon
    if config:
        for name, space in (("3D View", "VIEW_3D"), ("Node Editor", "NODE_EDITOR")):
            keymap = config.keymaps.new(name=name, space_type=space)
            item = keymap.keymap_items.new("greybrowser.open", "G", "PRESS", shift=True, alt=True)
            keymaps.append((keymap, item))
            if space == "VIEW_3D":
                item = keymap.keymap_items.new("greybrowser.activate_material_mapping", "F", "PRESS", shift=True, alt=True)
                keymaps.append((keymap, item))


def unregister():
    bpy.types.TOPBAR_MT_file_import.remove(materialx_import.draw_import_menu)
    bpy.types.VIEW3D_MT_object.remove(material_adjust.draw_material_controls_menu)
    bpy.types.VIEW3D_MT_edit_mesh.remove(material_adjust.draw_material_controls_menu)
    bpy.types.VIEW3D_HT_header.remove(draw_viewport_header)
    bpy.types.VIEW3D_HT_header.remove(material_gizmo.draw_mode_selector)
    global catalog_source, thumbnail_batch
    global update_task, update_available, update_status, update_check_after
    light_cards.unregister_controls()
    gizmo_readout.unregister()
    bpy.app.handlers.load_pre.remove(cancel_file_jobs)
    cancel_file_jobs(None)
    background.close()
    polyhaven_browser.reset()
    update_task = update_available = None
    update_status = ""
    update_check_after = 0
    bpy.types.UI_MT_button_context_menu.remove(draw_card_context_menu)
    thumbnail_batch = None
    bpy.app.handlers.load_post.remove(restore_popup)
    bpy.app.handlers.load_post.remove(experimental_browser.close_restored_windows)
    try:
        flush_popup_settings()
    except OSError as error:
        print(f"GreyBrowser could not save popup settings: {error}")
    atexit.unregister(flush_popup_settings)
    catalog_lifecycle.clear()
    catalog_source = None
    set_assets([])
    preview_cache.close()
    for keymap, item in keymaps:
        keymap.keymap_items.remove(item)
    keymaps.clear()
    if not bpy.app.background:
        for tool in reversed(material_gizmo.tools):
            bpy.utils.unregister_tool(tool)
    del bpy.types.WindowManager.greybrowser
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)

