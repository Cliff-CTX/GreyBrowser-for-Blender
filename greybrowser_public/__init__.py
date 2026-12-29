"""GreyBrowser's Blender interface."""

from time import monotonic
import atexit
import json
import os
import subprocess
from pathlib import Path
from itertools import islice
from threading import Event
import tomllib
from types import SimpleNamespace
from uuid import uuid4

import bpy
import bpy.utils.previews
from bpy.props import BoolProperty, CollectionProperty, EnumProperty, FloatProperty, FloatVectorProperty, IntProperty, PointerProperty, StringProperty

from . import (asset_actions, asset_records, browser_state, generated_tags, source_maps, jobs, library, light_cards, local_sources, material_adjust,
               octane_shader, polyhaven_browser, shader, texture_repair, thumbnail, updates)
from . import backplate_ui, browser_menus, gpu_browser, gizmo_readout, mapping_panel, material_gizmo, materialx_import, theme
from . import popup_layout, settings as settings_ui
from .catalog_lifecycle import CatalogLifecycle, catalog_cache
from .favorite_store import FavoriteStore, STORE_ERRORS
from .preview_runtime import PreviewRuntime, THUMBNAIL_SOURCES, batch_sources, worker_error


LIBRARY_ROOTS = {"QUIXEL": "quixel_folder", "PBR": "pbr_folder", "POLYHAVEN": "polyhaven_folder"}
LIBRARY_LABELS = {"ALL": "All Libraries", "QUIXEL": "Quixel", "PBR": "Custom PBR", "POLYHAVEN": "Poly Haven"}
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


def refresh_open_browsers(notice=None):
    for overlay in gpu_browser.sessions.values():
        if notice:
            overlay.show_material_notice(notice)
        else:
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
    catalog_search.replace(entries, LIBRARY_LABELS if catalog_source == "ALL" else None, {})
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
    return changed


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
    if preferences(bpy.context).scan_policy != "WATCH" or not browser_is_open():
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
    return bool(gpu_browser.sessions)


def browser_closed():
    if not browser_is_open():
        background.stop_watching(warm_search)
        stop_library_refresh()


scanned_once = False


def scan_first_open():
    global scanned_once
    if not scanned_once and preferences(bpy.context).scan_policy == "ONCE" and browser_is_open():
        scanned_once = True
        ensure_index(bpy.context, refresh=True, all_libraries=True, check_online=False)


def auto_rescan_changed(self, context):
    if self.scan_policy != "WATCH":
        stop_library_refresh()
    if browser_is_open():
        schedule_scans(self)


def schedule_scans(prefs):
    if prefs.scan_policy == "WATCH":
        background.watch(poll_library_refresh, .2)
    elif prefs.scan_policy == "ONCE" and not scanned_once:
        background.watch(scan_first_open, .1)


@bpy.app.handlers.persistent
def cancel_file_jobs(_unused):
    global thumbnail_batch, thumbnail_status
    gpu_browser.close_all()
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


def queue_primary_action(context, asset, mode=None, *, projection="", resolution="", on_failure=None):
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
                result = asset_actions.run(current, mode or asset_actions.primary(current).mode, projection, resolution)
            if "CANCELLED" in result:
                failed("The asset action was cancelled. Check the selection and asset files.")
        except RuntimeError as error:
            failed(str(error).strip().removeprefix("Error: "))
        except ReferenceError:
            return

    background.watch(apply, 0.0)


POPUP_FIELDS = ("icon_size", "mapping", "scale", "blend", "rotation", "offset", "advanced")
browser_view = browser_state.BrowserState()
library_sizes = {}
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
    pending_settings.update(view, library_sizes=library_sizes.copy())
    if gpu_browser.saved_layout:
        pending_settings["browser_layout"] = gpu_browser.saved_layout.copy()
    if mapping_panel.saved_layout:
        pending_settings["mapping_layout"] = mapping_panel.saved_layout.copy()
    if popup_layout.layouts:
        pending_settings["native_popup_layouts"] = popup_layout.layouts.copy()
    background.watch(flush_popup_settings, 0.35, persistent=True)


def restore_thumbnail_sizes(state, prefs, sizes, fallback):
    prop = state.bl_rna.properties["icon_size"]
    library_sizes.clear()
    if isinstance(sizes, dict):
        library_sizes.update((key, size) for key, size in sizes.items()
                             if key in LIBRARY_LABELS and type(size) is int
                             and prop.hard_min <= size <= prop.hard_max)
    if type(fallback) is not int:
        fallback = prop.default
    state.icon_size = fallback if prefs.shared_size else library_sizes.get(state.source, fallback)


def shared_size_changed(prefs, context):
    state = context.window_manager.greybrowser
    if prefs.shared_size:
        library_sizes[state.source] = state.icon_size
    else:
        with browser_view.batch():
            state.icon_size = library_sizes.get(state.source, state.icon_size)
    remember_popup(state, context)


def update_browser_thumbnail_size(state, context):
    if not browser_view.loading and not preferences(context).shared_size:
        library_sizes[state.source] = state.icon_size
    remember_popup(state, context)
    refresh_open_browsers()


@bpy.app.handlers.persistent
def restore_popup(_unused=None):
    background.forget_reset_timers()
    state = bpy.context.window_manager.greybrowser
    previous_source = state.source
    try:
        prefs = preferences(bpy.context)
        if prefs.auto_rescan_libraries and not prefs.is_property_set("scan_policy"):
            prefs.scan_policy = "WATCH"
        sync_enabled_libraries(bpy.context)
        if not update_tag_index(prefs, bpy.context):
            update_tag_search(bpy.context)
    except KeyError:
        return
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
    gpu_view = saved_interfaces.get("GPU") if isinstance(saved_interfaces, dict) else None
    if not isinstance(gpu_view, dict) and isinstance(saved_interfaces, dict):
        gpu_view = saved_interfaces.get("NATIVE")
    gpu_browser.restore_layout(values.get("browser_layout", values.get("experimental_layout")))
    mapping_panel.restore_layout(values.get("mapping_layout"))
    popup_layout.restore(values.get("native_popup_layouts"))
    if "icon_size" not in values:
        values["icon_size"] = LEGACY_ICON_SIZES.get(values.get("zoom"), 130)
    with browser_view.batch():
        view = {**values, **gpu_view} if isinstance(gpu_view, dict) else values
        browser_view.restore(state, view, LIBRARY_LABELS, enabled_sources | {"ALL"},
                             lambda: configured_sections(bpy.context)[0])
        restore_thumbnail_sizes(state, prefs, values.get("library_sizes"), values["icon_size"])
        for key in POPUP_FIELDS:
            if key != "icon_size" and key in values:
                try:
                    setattr(state, key, values[key])
                except (TypeError, ValueError):
                    continue
    ensure_allowed_section(state, bpy.context)
    if assets:
        ensure_index(bpy.context)
        set_assets(assets)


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
    if not preferences(context).shared_size:
        library_sizes[browser_view.source] = state.icon_size
        with browser_view.batch():
            state.icon_size = library_sizes.get(state.source, state.icon_size)
    browser_view.switch_library(state, lambda: configured_sections(context)[0])
    ensure_index(context)
    remember_popup(state, context)
    redraw()
    refresh_open_browsers()


def configured_sections(context):
    source = context.window_manager.greybrowser.source
    if source in {"ALL", "PBR"}:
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
    directory: StringProperty(name="Folder", subtype="DIR_PATH", update=settings_ui.changed)
    mode: EnumProperty(name="Folder Type", items=PBR_FOLDER_MODES, default="AUTO", update=settings_ui.changed)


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
        settings_ui.changed(prefs, context)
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
    row.prop(prefs, "scan_policy", text="Library scanning")
    rescan = row.row(align=True)
    rescan.enabled = any(path for source in prefs.enabled_libraries
                         for _, path, _, _ in library_folders(prefs, source))
    rescan.operator("greybrowser.rescan", text="Rescan All", icon="FILE_REFRESH").all_libraries = True


def preference_section(layout, prefs, prop, title):
    box = layout.box()
    expanded = getattr(prefs, prop)
    header = box.row()
    header.use_property_split = False
    header.alignment = "LEFT"
    header.prop(prefs, prop, text=title, icon="TRIA_DOWN" if expanded else "TRIA_RIGHT",
                emboss=False, toggle=True)
    return box.column() if expanded else None


class GREYBROWSER_OT_LibraryFolders(bpy.types.Operator, popup_layout.PopupLayout):
    popup_layout_key = "library_folders"
    bl_idname = "greybrowser.library_folders"
    bl_label = "Library Folders"
    bl_description = "Manage library paths, enabled libraries, and rescans"
    bl_options = {"INTERNAL"}

    def invoke(self, context, event):
        self.load_popup_layout()
        return self.invoke_saved_popup(context, event, 650, 330)

    def execute(self, context):
        return {"FINISHED"}

    def draw(self, context):
        self.draw_popup_layout(self.layout)
        settings_ui.draw_section(self.layout, context, "libraries")


def draw_library_folder(box, prefs, source):
    prop = LIBRARY_ROOTS[source]
    enabled = source in prefs.enabled_libraries
    header = box.row(align=True)
    header.label(text="Library folder")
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
        ("OCTANE", "Octane", "Build materials with the selected Octane shader", 1)), default="SCENE", update=settings_ui.changed)
    octane_model: EnumProperty(name="Octane Shader", items=octane_shader.MODEL_ITEMS, default="UNIVERSAL", update=settings_ui.changed)
    cycles_displacement: EnumProperty(name="Displacement for New Materials", items=(
        ("BUMP", "Bump Only", "Use the height map for shader bump"),
        ("DISPLACEMENT", "Displacement Only", "Use true displacement on sufficiently subdivided geometry"),
        ("BOTH", "Displacement and Bump", "Use true displacement with bump for finer detail"),
    ), default="BUMP", update=settings_ui.changed)

    bl_idname = PACKAGE
    automatic_update_checks: BoolProperty(name="Check for Updates When Opening GreyBrowser", default=True, update=settings_ui.changed)
    scan_policy: EnumProperty(name="Library Scanning", items=(
        ("MANUAL", "Manual only", "Rescan when requested"),
        ("ONCE", "On first open per session", "Check enabled local libraries once per Blender session"),
        ("WATCH", "When folders change", "Watch enabled libraries while browsing")),
        default="MANUAL", update=settings_ui.after(auto_rescan_changed))
    show_chips: BoolProperty(name="Show Search Chips", default=True, update=settings_ui.changed)
    shared_size: BoolProperty(name="Use Same Thumbnail Size for All Libraries", default=True,
                              update=settings_ui.after(shared_size_changed))
    trim_margins: BoolProperty(name="Trim Transparent Thumbnail Margins", update=settings_ui.changed)
    settings_query: StringProperty(name="Search settings", options={"SKIP_SAVE", "TEXTEDIT_UPDATE"})
    auto_rescan_libraries: BoolProperty(
        name="Auto Rescan", description="Check enabled library folders in the background while the browser popup is open",
        default=False, update=auto_rescan_changed)
    enabled_libraries: EnumProperty(name="Enabled Libraries", items=LIBRARY_TOGGLES,
                                    options={"ENUM_FLAG"}, default=set(LIBRARY_ROOTS),
                                    update=settings_ui.after(update_enabled_libraries))
    generated_tag_file: StringProperty(name="Generated Tag Index", subtype="FILE_PATH", update=settings_ui.after(lambda self, context: update_tag_index(self, context)))
    excluded_tags: StringProperty(name="Tags Excluded from Name Search",
                                  description="Space-separated tags excluded from ordinary search. tag: still finds them",
                                  update=settings_ui.after(lambda self, context: update_tag_search(context)))
    quixel_folder: StringProperty(name="Quixel Bridge Library", subtype="DIR_PATH",
                                  description="Bridge library root containing Downloaded/assetsData.json", update=settings_ui.changed)
    pbr_folder: StringProperty(name="Custom PBR Library", subtype="DIR_PATH",
                               description="Root containing loose or nested PBR texture maps", update=settings_ui.changed)
    pbr_folder_mode: EnumProperty(name="Folder Type", items=PBR_FOLDER_MODES, default="AUTO", update=settings_ui.changed)
    pbr_folders: CollectionProperty(type=GREYBROWSER_CustomFolder)
    polyhaven_folder: StringProperty(name="Poly Haven Library", subtype="DIR_PATH",
                                     description="Root containing the Textures and HDRIs subfolders", update=settings_ui.changed)
    polyhaven_tabs: EnumProperty(name="Poly Haven Tabs", items=[
        ("ALL", "Materials and HDRIs", "Show both asset types"), ("MATERIALS", "Materials", "Show only materials"),
        ("HDRIS", "HDRIs", "Show only HDRIs"),
    ], default="ALL", update=settings_ui.after(polyhaven_tabs_changed))
    polyhaven_online: BoolProperty(name="Browse Poly Haven Online", default=True, update=settings_ui.after(polyhaven_browser.update_poly_preferences))
    polyhaven_in_all: BoolProperty(name="Include Online Poly Haven Assets in All Libraries",
                                   update=settings_ui.after(polyhaven_browser.update_poly_preferences))
    polyhaven_resolution: EnumProperty(name="Poly Haven Resolution", items=[
        (str(size), f"{size}K", "") for size in (1, 2, 4, 8, 16)], default="4", update=settings_ui.after(polyhaven_browser.update_poly_resolution))
    polyhaven_threads: IntProperty(name="Poly Haven Download Threads", default=6, min=1, max=10, update=settings_ui.changed)
    thumbnail_scope: EnumProperty(name="Generate For", items=[
        ("ALL", "Custom PBR, Poly Haven, and Quixel", "Generate for these local libraries"),
        ("PBR", "Custom PBR", "Generate for the Custom PBR library"),
        ("QUIXEL", "Quixel", "Generate for the local Quixel library"),
        ("POLYHAVEN", "Poly Haven", "Generate for Poly Haven materials and HDRIs"),
        ("POLY_MATERIALS", "Poly Haven Materials", "Generate for Poly Haven materials"),
        ("POLY_HDRIS", "Poly Haven HDRIs", "Generate flat previews for Poly Haven HDRIs"),
    ], default="ALL", update=settings_ui.changed)
    thumbnail_style: EnumProperty(name="PBR Thumbnail Style", items=[
        ("FLAT", "Flat Swatch", "Use a downscaled image"),
        ("SPHERE", "Shaded Sphere", "Use local material maps and authored shading values"),
    ], default="SPHERE", update=settings_ui.changed)
    thumbnail_hdr: BoolProperty(name="Include EXR and HDR",
                                description="Large HDR images can pause Blender while each file decodes", update=settings_ui.changed)
    thumbnail_overwrite: BoolProperty(name="Regenerate Cached Thumbnails",
                                      description="Refresh thumbnails generated by GreyBrowser for this style", update=settings_ui.changed)
    quixel_resolution: EnumProperty(name="Quixel Resolution", items=tuple(
        (str(size), f"{size}K", f"Prefer {size}K maps when available") for size in (1, 2, 4, 8)), default="4", update=settings_ui.changed)
    hide_rules: StringProperty(name="Hide Assets Matching",
                               description="Case-insensitive name rules, one per line or separated by commas", update=settings_ui.changed)
    experimental_floating: BoolProperty(
        name="Floating Window",
        description="Open the browser in a separate Blender window from the 3D View",
        default=True,
        update=settings_ui.changed)
    browser_style: EnumProperty(
        name="Browser Appearance",
        items=(("BLENDER", "Blender Theme", "Use the active Blender theme for the browser frame and controls"),
               ("DARK", theme.THEME_LABEL, "Use the colors configured in the GreyBrowser Theme editor")),
        default="DARK", update=settings_ui.changed,
    )
    mapping_panel_style: EnumProperty(
        name="Material Mapping Style",
        items=(("BLENDER", "Blender Theme", "Use the colors and rounding from the active Blender theme"),
               ("DARK", theme.THEME_LABEL, "Use the colors configured in the GreyBrowser Theme editor")),
        default="BLENDER", update=settings_ui.changed,
    )
    theme_colors: PointerProperty(type=theme.GREYBROWSER_ThemeColors)
    mapping_gizmo_style: EnumProperty(
        name="Gizmo Style",
        items=(("FLAT", "2D", "Draw mapping handles in screen space"),
               ("SPATIAL", "3D", "Use Blender’s native gizmos aligned to the mapping axes")),
        default="FLAT", update=settings_ui.changed,
    )
    mapping_gizmo_size: IntProperty(
        name="Mapping Gizmo Size (%)", description="Size of GreyBrowser’s viewport handles relative to their default",
        default=100, min=25, max=250, update=settings_ui.changed,
    )
    mapping_gizmo_lock_size: BoolProperty(
        name="Lock Gizmo Size", description="Keep the mapping gizmo the same size on screen when zooming",
        default=True, update=settings_ui.changed,
    )
    viewport_menu: BoolProperty(name="Show GreyBrowser in 3D View Header",
                               description="Show a GreyBrowser menu in the 3D View header",
                               default=False, update=settings_ui.changed)

    prefs_libraries_open: BoolProperty(name="Libraries", default=True, update=settings_ui.changed)
    prefs_quixel_open: BoolProperty(name="Quixel", update=settings_ui.changed)
    prefs_polyhaven_open: BoolProperty(name="Poly Haven", update=settings_ui.changed)
    prefs_search_open: BoolProperty(name="Search", update=settings_ui.changed)
    prefs_render_open: BoolProperty(name="Rendering", update=settings_ui.changed)
    prefs_pbr_open: BoolProperty(name="Custom PBR", update=settings_ui.changed)
    prefs_interface_open: BoolProperty(name="Interface", update=settings_ui.changed)
    prefs_gizmo_open: BoolProperty(name="Gizmo", update=settings_ui.changed)
    prefs_maintenance_open: BoolProperty(name="Maintenance", update=settings_ui.changed)
    prefs_thumbnails_open: BoolProperty(name="Thumbnails", update=settings_ui.changed)

    def draw(self, context):
        layout = self.layout
        layout.use_property_split = True
        layout.use_property_decorate = False

        layout.prop(self, "settings_query", text="", icon="VIEWZOOM", placeholder="Search settings")
        sections = list(settings_ui.visible(self, self.settings_query))
        if not sections:
            layout.label(text="No matching settings")
        for key in sections:
            title = settings_ui.SECTIONS[key][0]
            if self.settings_query:
                panel = layout.box()
                panel.label(text=title)
            else:
                panel = preference_section(layout, self, settings_ui.flag(key), title)
            if panel:
                settings_ui.draw_section(panel, context, key, self.settings_query)

    def draw_source_options(self, layout, source):
        if source == "QUIXEL":
            quixel = layout
            quixel.prop(self, "quixel_resolution", text="Material Resolution")
        if source == "POLYHAVEN":
            poly = layout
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
        preview_cache.retry_failures(None if self.all_libraries else self.source or None)
        ensure_index(context, refresh=True, source_filter=self.source, all_libraries=self.all_libraries)
        return {"FINISHED"}


def draw_thumbnail_action(layout, *, source):
    if thumbnail_batch:
        row = layout.row(align=True)
        row.operator("greybrowser.cancel_thumbnails", text="Cancel", icon="CANCEL")
    else:
        layout.operator("greybrowser.generate_thumbnails", text="Generate Thumbnails",
                        icon="IMAGE_DATA").source = source
    if thumbnail_status:
        layout.label(text=thumbnail_status)
    if preview_cache and preview_cache.last_error:
        layout.label(text=preview_cache.last_error, icon="ERROR")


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
            finish_thumbnails(worker_error(error))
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
        for source in batch_sources(scope, prefs.enabled_libraries):
            for _, path, mode, excluded in library_folders(prefs, source):
                if not path:
                    continue
                sections = {"POLY_MATERIALS": ("materials",), "POLY_HDRIS": ("hdris",)}.get(
                    scope, ("materials", "hdris") if source == "POLYHAVEN" else ("materials", "textures", "hdris", "lightmaps"))
                libraries.append((source, path, catalog_cache(base, source, path, mode, excluded), sections, mode, excluded))
        if not libraries:
            self.report({"WARNING"}, "Enable a library and set its folder in GreyBrowser Preferences")
            return {"CANCELLED"}
        style = prefs.thumbnail_style
        future = background.submit(thumbnail.candidates, libraries, style, prefs.thumbnail_hdr,
                                   prefs.thumbnail_overwrite)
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


CUSTOM_IMAGE_LABELS = {"textures": "Texture", "hdris": "HDRI", "lightmaps": "Light Map"}


def read_custom_image_sections():
    try:
        values = json.loads(custom_image_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {key: section for key, section in values.items()
            if section in local_sources.CUSTOM_IMAGE_SECTIONS} if isinstance(values, dict) else {}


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


def warm_search():
    if browser_is_open():
        section = bpy.context.window_manager.greybrowser.section
        if catalog_search.warm_tags(section):
            return .02


def matches_current_view(context, *, count_categories=False):
    state = context.window_manager.greybrowser
    prefs = preferences(context)
    hide_rules = "" if state.show_hidden else prefs.hide_rules
    favorites_filter = frozenset(browser_view.favorites) if state.favorites_only else None
    local_only = not polyhaven_browser.poly_enabled(context) or (state.source == "POLYHAVEN" and state.poly_local_only)
    if browser_is_open() and catalog_search.warmed.get(state.section, 0) < len(catalog_search.section(state.section)[0]):
        background.watch(warm_search, .05)
    category = "" if count_categories else state.category
    return catalog_search.filtered(state.section, category, state.search, hide_rules, favorites_filter,
                                   local_only, include_replaced=count_categories and bool(catalog_search.replacements))


def previews_changed():
    refresh_open_browsers()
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


def material_preview_job(asset, catalog):
    if not catalog.cache or not catalog.reachable or asset.get("remote") or asset["section"] != "materials":
        return None, None
    local = dict(asset, preview="")
    path = thumbnail.destination(catalog.cache, local, "SPHERE", size=512)
    return path, ("generate", (catalog.root, catalog.cache, local, "SPHERE", True, 512))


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
        message = f'{asset["name"]} ({detail})' if detail else asset["name"]
        if self.mode == asset_actions.COPY_NODES.mode:
            message = f"{message} copied. Paste in the Shader Editor"
        self.report({"INFO"}, message)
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
        if not asset or asset.get("remote") or not context.scene.is_editable:
            return {"CANCELLED"}
        gobo = self.mode == asset_actions.GOBO.mode and asset["section"] == "textures"
        environment = (asset["section"] in asset_records.ENVIRONMENT_SECTIONS
                       and (self.mode in asset_actions.ENVIRONMENT_MODES or
                            self.mode == asset_actions.LIGHT_MAP.mode and
                            (asset["section"] == "lightmaps" or asset.get("area_light"))))
        if not (gobo or environment):
            return {"CANCELLED"}
        catalog = asset_catalog(asset)
        try:
            if gobo:
                resolution = int(preferences(context).quixel_resolution) if catalog.source == "QUIXEL" else 1
                files = asset_records.resolve_files(catalog, asset, resolution)
                path = asset_actions.texture_path(asset, files.images)
            else:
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


def asset_categories(asset):
    if "categories" in asset:
        return list(map(tuple, asset["categories"]))
    return [(asset["category"],)] if asset.get("category") else []


catalog_search = asset_records.CatalogSearch(asset_categories, asset_catalog)


def search_chips(state):
    if not preferences(bpy.context).show_chips:
        return []
    return asset_records.search_chips(state.search, duplicates=state.source == "ALL" and state.section == "materials")


def remove_search_chip(state, token):
    state.search = asset_records.remove_search_chip(state.search, token)
    redraw()


def remember_grid_position(state, context, asset_key, index):
    if (state.scroll_asset, state.scroll_index) == (asset_key, index):
        return
    if preview_cache:
        preview_cache.idle_after = monotonic() + .2
    state.scroll_asset = asset_key
    state.scroll_index = index
    remember_popup(state, context)


class GREYBROWSER_OT_Open(bpy.types.Operator):
    bl_idname = "greybrowser.open"
    bl_label = "Open GreyBrowser"

    @classmethod
    def poll(cls, context):
        return bool(context.area and context.area.type in {"VIEW_3D", "NODE_EDITOR"})

    def execute(self, context):
        prefs = preferences(context)
        region = next((region for region in context.area.regions if region.type == "WINDOW"), None)
        if not region:
            return {"CANCELLED"}
        ensure_index(context)
        start_update_check(context)
        with context.temp_override(region=region):
            if (context.area.type == "VIEW_3D" and prefs.experimental_floating
                    and gpu_browser.open_floating(context)):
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
        layout = self.layout
        row = layout.row(align=True)
        row.operator("greybrowser.open", icon="ASSET_MANAGER")
        folders = row.row(align=True)
        folders.operator_context = "INVOKE_DEFAULT"
        folders.operator("greybrowser.library_folders", text="", icon="FILE_FOLDER")
        row.operator("preferences.addon_show", text="", icon="PREFERENCES").module = PACKAGE
        row.operator("greybrowser.review_unused_materials", text="", icon="TRASH")
        mapping = layout.row()
        mapping.operator_context = "INVOKE_REGION_WIN"
        mapping.operator("greybrowser.activate_material_mapping", icon="MATERIAL")
        if context.object and context.object.active_material:
            repair = layout.row()
            repair.operator_context = "INVOKE_DEFAULT"
            repair.operator("greybrowser.texture_repair", text="Match From One File", icon="FILE_IMAGE").mode = "ANCHOR"
        importer = layout.row()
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


classes = (*settings_ui.classes, *backplate_ui.classes, materialx_import.GREYBROWSER_OT_ImportMaterialX,
           GREYBROWSER_Settings,
           GREYBROWSER_CustomFolder, theme.GREYBROWSER_ThemeColors, GREYBROWSER_Preferences,
           GREYBROWSER_OT_CustomFolder, GREYBROWSER_OT_Rescan,
           GREYBROWSER_OT_ToggleLibrary, GREYBROWSER_OT_LibraryFolders,
           GREYBROWSER_OT_CheckUpdate, GREYBROWSER_OT_InstallUpdate,
           *polyhaven_browser.classes,
           GREYBROWSER_OT_ExportTaggingSample,
           *light_cards.classes,
           GREYBROWSER_OT_GenerateThumbnails, GREYBROWSER_OT_CancelThumbnails,
           GREYBROWSER_OT_ToggleFavorite, GREYBROWSER_OT_ShowUnder, source_maps.GREYBROWSER_OT_InsertMap,
           *browser_menus.classes,
           GREYBROWSER_OT_Import, GREYBROWSER_OT_UseAsWorld,
           GREYBROWSER_OT_Open,
           gpu_browser.GREYBROWSER_OT_GPU,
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


def ensure_mutable_toolbar(tool):
    # Other add-ons can replace the outer toolbar list with a tuple.
    # Blender inserts and removes tools in place. Nested tuples are flyouts.
    from bl_ui.space_toolsystem_toolbar import VIEW3D_PT_tools_active
    modes = VIEW3D_PT_tools_active._tools
    mode = tool.bl_context_mode
    if isinstance(modes[mode], tuple):
        modes[mode] = list(modes[mode])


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
            ensure_mutable_toolbar(tool)
            # Keep the separator outside Blender's Scale flyout.
            bpy.utils.register_tool(tool, after={"builtin.scale_cage", "builtin.scale"}, separator=True, group=True)
    global popup_path, custom_image_path
    popup_path = Path(bpy.utils.extension_path_user(PACKAGE, create=True)) / "popup-settings.json"
    custom_image_path = popup_path.with_name("custom-image-sections.json")
    custom_image_sections.clear()
    custom_image_sections.update(read_custom_image_sections())
    bpy.app.handlers.load_post.append(restore_popup)
    bpy.app.handlers.load_post.append(gpu_browser.close_restored_windows)
    bpy.app.handlers.load_pre.append(cancel_file_jobs)
    background.watch(settings_ui.initialize, 0.0, persistent=True)
    background.watch(gpu_browser.close_restored_windows, 0.0)
    atexit.register(flush_popup_settings)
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
    settings_ui.shutdown()
    background.close()
    polyhaven_browser.reset()
    update_task = update_available = None
    update_status = ""
    update_check_after = 0
    thumbnail_batch = None
    bpy.app.handlers.load_post.remove(restore_popup)
    bpy.app.handlers.load_post.remove(gpu_browser.close_restored_windows)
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
            ensure_mutable_toolbar(tool)
            bpy.utils.unregister_tool(tool)
    del bpy.types.WindowManager.greybrowser
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
