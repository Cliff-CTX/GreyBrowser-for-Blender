"""Poly Haven catalog, downloads, and Blender operators."""

from functools import lru_cache
import json
from pathlib import Path
from threading import Event
from types import SimpleNamespace

import bmesh
import bpy
from bpy.props import BoolProperty, StringProperty

from . import asset_actions, asset_records, polyhaven, polyhaven_import

poly_catalog = None
poly_catalog_job = None
poly_manifests = {}
poly_download = None
poly_variants = {}
poly_status = ""
poly_catalog_status = ""
poly_import_job = None
poly_import_plan = None
poly_import_status = ""


def catalog_entries(catalog, preferred, allow_remote):
    entries = []
    online = poly_catalog or {}
    merged = polyhaven.merge(catalog.entries, online, preferred)
    aliases = {}
    for asset in asset_records.attach_source("POLYHAVEN", merged):
        if asset.get("remote") and not allow_remote:
            continue
        for old in asset.get("old_ids", ()):
            if old != asset["id"]:
                aliases[old] = aliases[f"POLYHAVEN:{old}"] = asset["_key"]
        resolution = poly_variants.get((catalog.root, asset["_key"]))
        entries.append(asset_records.exact_variant(asset, resolution) or asset)
    return entries, aliases


def draw_status(layout, show_catalog):
    if poly_catalog_status and show_catalog:
        layout.label(text=poly_catalog_status, translate=False)
    if poly_status:
        row = layout.row(align=True)
        row.label(text=poly_status, translate=False)
        if poly_download:
            received, total, rate = poly_download.progress.snapshot()
            if total:
                layout.progress(factor=min(1.0, received / total), type="BAR",
                                text=f"{polyhaven.format_bytes(received)} / {polyhaven.format_bytes(total)} · "
                                     f"{polyhaven.format_bytes(rate)}/s")
            row.operator("greybrowser.poly_cancel", text="", icon="CANCEL")


def poly_enabled(context):
    from . import preferences

    return bpy.app.online_access and preferences(context).polyhaven_online


@lru_cache(maxsize=1)
def poly_cache():
    return Path(bpy.utils.extension_path_user(__package__, path="polyhaven", create=True))


def watch_poly():
    from . import background

    background.watch(poll_poly, 0.15, persistent=True)


def ensure_poly_catalog(context, refresh=False, *, force=False):
    from . import background, preferences, preview_cache, publish_catalog

    global poly_catalog, poly_catalog_job, poly_catalog_status
    if poly_catalog is None:
        try:
            payload = json.loads((poly_cache() / "assets.json").read_text(encoding="utf-8"))
            poly_catalog = payload if isinstance(payload, dict) else {}
        except (OSError, ValueError):
            poly_catalog = {}
        publish_catalog()
    view = context.window_manager.greybrowser.source
    if (poly_enabled(context) and (force or view == "POLYHAVEN" or preferences(context).polyhaven_in_all)
            and (refresh or not poly_catalog) and poly_catalog_job is None):
        poly_catalog_status = "Loading Poly Haven catalog"
        poly_catalog_job = background.submit(polyhaven.catalog, poly_cache() / "assets.json", previews=True)
        if preview_cache:
            preview_cache.retry_failures("POLYHAVEN")
        watch_poly()


def update_poly_preferences(self, context):
    from . import catalog_source, preview_cache, publish_catalog, redraw, refresh_open_browsers

    if not poly_enabled(context):
        if poly_download:
            poly_download.cancelled.set()
        if preview_cache:
            preview_cache.cancel_downloads("POLYHAVEN")
    if catalog_source in {"POLYHAVEN", "ALL"}:
        ensure_poly_catalog(context)
        publish_catalog()
        refresh_open_browsers()
        redraw()


def update_poly_resolution(self, context):
    poly_variants.clear()
    update_poly_preferences(self, context)


def poly_target(context, mode):
    from . import material_renderer

    scene = context.scene
    identity = (scene.session_uid, material_renderer(context))
    if mode == "WORLD":
        return (*identity, scene.world.session_uid if scene.world else 0)
    if mode == "REPLACE_WORLD":
        world = scene.world
        node = world.node_tree.nodes.active if world and world.node_tree else None
        return (*identity, world.session_uid if world else 0, node.name if node else "")
    obj = context.object
    if not obj:
        return (*identity, None)
    material = obj.active_material
    faces = ()
    if obj.type == "MESH" and obj.mode == "EDIT":
        bm = bmesh.from_edit_mesh(obj.data)
        bm.faces.index_update()
        bm.verts.index_update()
        faces = tuple((face.index, face.material_index, tuple(v.index for v in face.verts))
                      for face in bm.faces if face.select and not face.hide)
    state = context.window_manager.greybrowser
    return (*identity, obj.session_uid, obj.data.session_uid if obj.data else 0, obj.mode,
            obj.active_material_index, material.session_uid if material else 0, faces,
            state.mapping, state.scale, state.blend, tuple(state.offset), tuple(state.rotation))


def finish_poly_download(job):
    from . import refresh_downloaded_library

    global poly_status
    try:
        completed, error = job.future.result()
    except Exception as error:
        poly_status = f"Poly Haven download failed: {error}"
        return
    if job.cancelled.is_set():
        poly_status = f"Download cancelled · {len(completed)} resolutions ready"
    elif error:
        poly_status = f"Poly Haven download failed: {error}"
    elif completed:
        poly_status = f'Downloaded {completed[-1][0]["name"]} ({", ".join(size.upper() for _, size in completed)})'
    else:
        poly_status = "All available resolutions are already on disk"
    if not completed:
        return
    variants = {(job.root, asset["_key"]): resolution for asset, resolution in completed
                if job.mode or len(completed) == 1}
    if not refresh_downloaded_library(job.root, [asset for asset, _ in completed], variants):
        return
    asset, resolution = completed[-1]
    if job.cancelled.is_set() or not job.mode or not poly_enabled(bpy.context):
        return
    from . import by_id
    current = by_id.get(asset["_key"])
    if not current or current.get("remote"):
        return
    try:
        if (job.window not in bpy.context.window_manager.windows[:] or job.window.screen != job.screen
                or job.area not in job.screen.areas[:]
                or job.area.type != job.area_type or job.region not in job.area.regions[:]):
            return
        with bpy.context.temp_override(window=job.window, area=job.area, region=job.region):
            if poly_target(bpy.context, job.mode) != job.target:
                return
            asset_actions.run(current, job.mode, job.projection, resolution=resolution, allow_download=False)
    except (ReferenceError, RuntimeError):
        return


def poll_poly():
    from . import active_sources, catalog_source, gallery_ui, publish_catalog, redraw, refresh_downloaded_library, refresh_open_browsers

    global poly_catalog, poly_catalog_job, poly_catalog_status, poly_download
    global poly_import_job, poly_import_plan, poly_import_status
    changed = False
    if poly_catalog_job and poly_catalog_job.done():
        try:
            poly_catalog = poly_catalog_job.result()
            poly_catalog_status = ""
            if "POLYHAVEN" in active_sources(catalog_source):
                publish_catalog()
        except (OSError, ValueError) as error:
            poly_catalog_status = f"Poly Haven catalog unavailable: {error}"
        poly_catalog_job = None
        changed = True
    if poly_download and poly_download.future.done():
        job, poly_download = poly_download, None
        finish_poly_download(job)
        changed = True
    if poly_import_job and poly_import_job.future.done():
        job, poly_import_job = poly_import_job, None
        try:
            result = job.future.result()
            if not job.cancelled:
                poly_import_plan = result
                poly_import_status = "Review detected Poly Haven downloads"
            else:
                copied, skipped, errors = result
                poly_import_status = f"Copied {copied} · Skipped {skipped} · Errors {len(errors)}"
                if errors:
                    poly_import_status += f" · {errors[0]}"
                if copied:
                    refresh_downloaded_library(job.destination, resolved=True)
        except (OSError, ValueError) as error:
            poly_import_status = str(error)
        changed = True
    if changed:
        refresh_open_browsers()
        for gallery in gallery_ui.galleries.values():
            gallery_ui.refresh_gallery(gallery)
        redraw()
    elif poly_download:
        progress = poly_download.progress.snapshot()[:2]
        if progress != getattr(poly_download, "last_progress", None):
            poly_download.last_progress = progress
            refresh_open_browsers()
            for window in bpy.context.window_manager.windows:
                for area in window.screen.areas:
                    if area.type in {"VIEW_3D", "NODE_EDITOR"}:
                        for region in area.regions:
                            if region.type == "UI":
                                region.tag_redraw()
    return 0.15 if poly_catalog_job or poly_download or poly_import_job else None


class GREYBROWSER_OT_PolyStart(bpy.types.Operator):
    bl_idname = "greybrowser.poly_start"
    bl_label = "Download from Poly Haven"
    bl_options = {"INTERNAL"}
    asset_id: StringProperty()
    resolution: StringProperty()
    mode: StringProperty()
    projection: StringProperty()

    def execute(self, context):
        from . import asset_catalog, background, by_id, preferences, redraw, refresh_open_browsers

        global poly_download, poly_status
        asset = by_id.get(self.asset_id)
        if not asset or not asset.get("online") or not poly_enabled(context):
            return {"CANCELLED"}
        if poly_download:
            self.report({"INFO"}, "A Poly Haven download is already running")
            return {"CANCELLED"}
        catalog = asset_catalog(asset)
        if not catalog.root or not catalog.root.is_dir():
            self.report({"WARNING"}, "Set an existing Poly Haven library folder in Preferences")
            return {"CANCELLED"}
        if self.mode in {"APPLY", "PASTE"} and not context.object:
            self.report({"WARNING"}, "Select an object to apply the material")
            return {"CANCELLED"}
        resolution = self.resolution or preferences(context).polyhaven_resolution + "k"
        if resolution != "ALL" and not polyhaven.SIZE.fullmatch(resolution):
            return {"CANCELLED"}
        if self.mode and resolution == "ALL":
            return {"CANCELLED"}
        window, area = context.window, context.area
        region = next((region for region in area.regions if region.type == "WINDOW"), None) if area else None
        if self.mode and (not window or not area or not region):
            return {"CANCELLED"}
        target = poly_target(context, self.mode) if self.mode else None
        cancelled = Event()
        progress = polyhaven.DownloadProgress()
        future = background.submit(polyhaven.download_batch, catalog.root, asset, resolution, cancelled,
                                 poly_manifests.get(asset["polyhaven_slug"]), progress,
                                 preferences(context).polyhaven_threads, bool(self.resolution))
        poly_download = SimpleNamespace(future=future, cancelled=cancelled, root=catalog.root,
                                        window=window, screen=window.screen if window else None, area=area,
                                        area_type=area.type if area else None, region=region, target=target,
                                        mode=self.mode, projection=self.projection, progress=progress)
        poly_status = f'Downloading {asset["name"]} from Poly Haven…'
        watch_poly()
        refresh_open_browsers()
        redraw()
        return {"FINISHED"}


class GREYBROWSER_OT_PolyCancel(bpy.types.Operator):
    bl_idname = "greybrowser.poly_cancel"
    bl_label = "Cancel Download"
    bl_options = {"INTERNAL"}

    def execute(self, context):
        global poly_status
        if not poly_download:
            return {"CANCELLED"}
        poly_download.cancelled.set()
        poly_status = "Cancelling Poly Haven download…"
        return {"FINISHED"}


class GREYBROWSER_OT_PolyChoose(bpy.types.Operator):
    bl_idname = "greybrowser.poly_choose"
    bl_label = "Download…"
    bl_description = "Choose an available Poly Haven resolution"
    bl_options = {"INTERNAL"}
    asset_id: StringProperty()
    keep_open: BoolProperty(options={"HIDDEN", "SKIP_SAVE"})

    def invoke(self, context, event):
        from . import background, by_id

        self.asset = by_id.get(self.asset_id)
        if not self.asset or not self.asset.get("polyhaven_slug"):
            return {"CANCELLED"}
        self.slug = slug = self.asset["polyhaven_slug"]
        self.region = None
        self.error = ""
        if self.slug not in poly_manifests and self.asset.get("online") and poly_enabled(context):
            future = background.submit(polyhaven.manifest, self.slug)

            def update():
                if not future.done():
                    return 0.15
                try:
                    poly_manifests[slug] = future.result()
                except (OSError, ValueError) as error:
                    try:
                        self.error = str(error)
                    except ReferenceError:
                        return None
                try:
                    if self.region:
                        self.region.tag_refresh_ui()
                except ReferenceError:
                    pass
                return None

            background.watch(update, 0.15)
        if self.keep_open:
            return context.window_manager.invoke_props_dialog(
                self, width=430, title="Poly Haven Resolutions", confirm_text="Close")
        return context.window_manager.invoke_popup(self, width=430)

    def execute(self, context):
        return {"FINISHED"}

    def draw(self, context):
        from . import by_id

        self.region = context.region_popup
        self.layout.label(text=self.asset["name"], translate=False)
        asset = by_id.get(self.asset_id, self.asset)
        local = asset.get("local_variants", {})
        can_download = asset.get("online") and poly_enabled(context)
        index = poly_manifests.get(self.slug) if can_download else None
        choices = polyhaven.resolutions(index, asset["section"]) if index else ()
        missing = {}
        for choice in sorted(set(local) | set(choices), key=lambda size: int(size[:-1])):
            row = self.layout.row(align=True)
            row.operator_context = "INVOKE_DEFAULT"
            row.label(text=choice.upper())
            if choice in local:
                row.label(text="On Disk", icon="CHECKMARK")
                info = row.operator("greybrowser.asset_info", text="", icon="INFO")
                info.asset_id, info.resolution = self.asset_id, choice
                row.operator_context = "EXEC_DEFAULT"
                asset_actions.draw(row, asset, asset_actions.primary(asset), resolution=choice)
                continue
            try:
                records = polyhaven.map_records(index, asset["section"], choice)
                size = polyhaven.plan_size(records)
            except (ValueError, TypeError, KeyError):
                row.label(text="Unavailable")
                continue
            row.label(text=polyhaven.format_bytes(size))
            info = row.operator("greybrowser.poly_download_files", text="", icon="INFO")
            info.asset_id, info.resolution = self.asset_id, choice
            row.operator_context = "EXEC_DEFAULT"
            if choice in polyhaven.DOWNLOAD_RESOLUTIONS:
                missing[choice] = size
            op = row.operator("greybrowser.poly_start", text="Download", icon="IMPORT")
            op.asset_id = self.asset_id
            op.resolution = choice
            op.mode = ""
            op.projection = ""
        if can_download and index is None:
            self.layout.label(text=self.error or "Checking available resolutions…", translate=False)
        elif not local and not choices:
            self.layout.label(text="No resolution information")
        if len(missing) > 1:
            op = self.layout.operator("greybrowser.poly_start",
                                      text=f"Download All Missing · {polyhaven.format_bytes(sum(missing.values()))}",
                                      icon="IMPORT")
            op.asset_id = self.asset_id
            op.resolution = "ALL"
            op.mode = ""
            op.projection = ""


class GREYBROWSER_OT_PolyDownloadFiles(bpy.types.Operator):
    bl_idname = "greybrowser.poly_download_files"
    bl_label = "Download Files"
    bl_options = {"INTERNAL"}
    asset_id: StringProperty()
    resolution: StringProperty()

    def invoke(self, context, event):
        from . import by_id

        asset = by_id.get(self.asset_id)
        if not asset or not asset.get("polyhaven_slug"):
            return {"CANCELLED"}
        index = poly_manifests.get(asset["polyhaven_slug"])
        try:
            self.records = polyhaven.map_records(index or {}, asset["section"], self.resolution)
        except (ValueError, KeyError, TypeError):
            return {"CANCELLED"}
        self.name = asset["name"]
        return context.window_manager.invoke_popup(self, width=560)

    def draw(self, context):
        self.layout.label(text=f"{self.name} · {self.resolution.upper()}", translate=False)
        for role, (name, record) in self.records.items():
            row = self.layout.row(align=True)
            row.label(text=role)
            row.label(text=name, translate=False)
            row.label(text=polyhaven.format_bytes(record["size"]))


class GREYBROWSER_OT_PolyImportPick(bpy.types.Operator):
    bl_idname = "greybrowser.poly_import_pick"
    bl_label = "Import Existing Downloads…"
    directory: StringProperty(subtype="DIR_PATH")

    def invoke(self, context, event):
        context.window_manager.fileselect_add(self)
        return {"RUNNING_MODAL"}

    def execute(self, context):
        from . import background, preferences

        global poly_import_job, poly_import_plan, poly_import_status
        folder = preferences(context).polyhaven_folder
        if not folder or not self.directory or poly_import_job:
            return {"CANCELLED"}
        destination = Path(bpy.path.abspath(folder))
        poly_import_plan = None
        poly_import_status = "Scanning existing Poly Haven downloads…"
        poly_import_job = SimpleNamespace(
            future=background.submit(polyhaven_import.plan, Path(self.directory), destination),
            cancelled=None, destination=destination)
        watch_poly()
        return {"FINISHED"}


class GREYBROWSER_OT_PolyImportReview(bpy.types.Operator):
    bl_idname = "greybrowser.poly_import_review"
    bl_label = "Review Existing Downloads"

    def invoke(self, context, event):
        self.plan = poly_import_plan
        if not self.plan:
            return {"CANCELLED"}
        return context.window_manager.invoke_props_dialog(self, width=470, confirm_text="Copy into Library")

    def draw(self, context):
        plan = self.plan
        materials = sum(path.parts[0] == "Textures" for path, _ in plan.groups)
        self.layout.label(text=f"Ready to copy · {materials} material variants · {len(plan.groups) - materials} HDRI files")
        self.layout.label(text=f"Already on disk · {len(plan.existing)}")
        self.layout.label(text=f"Unrecognized files · {plan.unrecognized}")
        self.layout.label(text=f"Conflicts to skip · {len(plan.conflicts)}")
        for path in plan.conflicts[:5]:
            self.layout.label(text=path.as_posix(), translate=False)

    def execute(self, context):
        from . import background, preferences

        global poly_import_job, poly_import_plan, poly_import_status
        plan = getattr(self, "plan", None)
        folder = preferences(context).polyhaven_folder
        if not plan or not plan.groups or not folder or poly_import_job:
            return {"CANCELLED"}
        if Path(bpy.path.abspath(folder)).resolve() != plan.destination:
            self.report({"WARNING"}, "The Poly Haven folder changed. Scan again")
            return {"CANCELLED"}
        cancelled = Event()
        poly_import_job = SimpleNamespace(future=background.submit(polyhaven_import.copy_plan, plan, cancelled),
                                          cancelled=cancelled, destination=plan.destination)
        poly_import_plan = None
        poly_import_status = "Copying existing Poly Haven downloads…"
        watch_poly()
        return {"FINISHED"}


class GREYBROWSER_OT_PolyImportCancel(bpy.types.Operator):
    bl_idname = "greybrowser.poly_import_cancel"
    bl_label = "Cancel Copy"

    def execute(self, context):
        if not poly_import_job or not poly_import_job.cancelled:
            return {"CANCELLED"}
        poly_import_job.cancelled.set()
        return {"FINISHED"}


def cancel_downloads():
    if poly_download:
        poly_download.cancelled.set()
    if poly_import_job and poly_import_job.cancelled:
        poly_import_job.cancelled.set()


def reset():
    global poly_catalog, poly_catalog_job, poly_download, poly_import_job, poly_import_plan
    global poly_catalog_status, poly_status, poly_import_status
    poly_catalog = poly_catalog_job = poly_download = poly_import_job = poly_import_plan = None
    poly_catalog_status = poly_status = poly_import_status = ""
    poly_manifests.clear()
    poly_variants.clear()
    poly_cache.cache_clear()


classes = (GREYBROWSER_OT_PolyStart,
           GREYBROWSER_OT_PolyCancel,
           GREYBROWSER_OT_PolyChoose,
           GREYBROWSER_OT_PolyDownloadFiles,
           GREYBROWSER_OT_PolyImportPick,
           GREYBROWSER_OT_PolyImportReview,
           GREYBROWSER_OT_PolyImportCancel)
