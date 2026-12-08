"""Poly Haven photo picker and Blender World backplate operators."""

from pathlib import Path
from threading import Event

import bpy
from bpy.props import BoolProperty, EnumProperty, StringProperty

from . import backplate_assets, backplates, polyhaven, shader

catalogs = {}


def renderer(scene):
    return {"octane": "OCTANE", "CYCLES": "CYCLES"}.get(scene.render.engine)


def available(asset):
    return asset and asset.get("section") == "hdris" and asset.get("_source") == "POLYHAVEN" and asset.get("polyhaven_slug")


def draw_action(layout, asset):
    if slug := available(asset):
        layout.operator("greybrowser.backplates", text="Backplates…", icon="IMAGE_DATA").slug = slug


class BackplateJob:
    def begin(self, context, function, *args):
        from . import background

        self.window = context.window
        self.scene_uid = context.scene.session_uid
        self.world_uid = context.scene.world.session_uid if context.scene.world else 0
        self.engine = renderer(context.scene)
        self.cancelled = Event()
        self.timer = context.window_manager.event_timer_add(.2, window=self.window)
        self.future = background.submit(function, *args, self.cancelled)
        context.window_manager.modal_handler_add(self)
        return {"RUNNING_MODAL"}

    def cancel(self, context):
        self.cancelled.set()
        if self.timer is not None:
            context.window_manager.event_timer_remove(self.timer)
            self.timer = None

    def modal(self, context, event):
        world_uid = context.scene.world.session_uid if context.scene.world else 0
        if (event.type == "ESC" or context.scene.session_uid != self.scene_uid or world_uid != self.world_uid
                or renderer(context.scene) != self.engine):
            self.cancel(context)
            return {"CANCELLED"}
        if event.type != "TIMER" or not self.future.done():
            return {"PASS_THROUGH"}
        self.cancel(context)
        try:
            return self.finish(context, self.future.result())
        except (OSError, RuntimeError, ValueError) as error:
            self.report({"WARNING"}, str(error))
            return {"CANCELLED"}


class GREYBROWSER_OT_Backplates(BackplateJob, bpy.types.Operator):
    bl_idname = "greybrowser.backplates"
    bl_label = "Poly Haven Backplates"
    bl_options = {"INTERNAL"}
    slug: StringProperty(options={"SKIP_SAVE"})

    def invoke(self, context, event):
        return self.execute(context)

    def execute(self, context):
        from .polyhaven_browser import poly_cache, poly_enabled

        if not renderer(context.scene):
            self.report({"WARNING"}, "Switch the scene to Cycles or Octane to use a backplate")
            return {"CANCELLED"}
        self.report({"INFO"}, "Looking up Poly Haven backplates. Esc to cancel")
        return self.begin(context, backplate_assets.list_photos, self.slug, poly_cache() / "backplate-previews",
                          poly_enabled(context))

    def finish(self, context, rows):
        if not rows:
            from .polyhaven_browser import poly_enabled

            message = ("Poly Haven has no backplates for this HDRI" if poly_enabled(context)
                       else "No cached backplates. Enable Poly Haven online access to look up photos")
            self.report({"INFO"}, message)
            return {"CANCELLED"}
        catalogs[self.slug] = rows
        bpy.ops.greybrowser.backplate_picker("INVOKE_DEFAULT", slug=self.slug)
        return {"FINISHED"}


def choices(self, _context):
    return getattr(self, "items", ())


class GREYBROWSER_OT_BackplatePicker(bpy.types.Operator):
    bl_idname = "greybrowser.backplate_picker"
    bl_label = "Poly Haven Backplates"
    bl_options = {"INTERNAL"}
    slug: StringProperty(options={"SKIP_SAVE"})
    photo: EnumProperty(name="Photo", items=choices, options={"SKIP_SAVE"})
    mode: EnumProperty(name="Action", options={"SKIP_SAVE"}, items=(
        ("ADD", "Add Backplate", "Keep the earlier setup available in World Properties"),
        ("REPLACE", "Replace Backplate", "Swap the active image and keep its framing adjustments"),
    ))

    def invoke(self, context, event):
        self.rows = catalogs.pop(self.slug, [])
        if not self.rows:
            return {"CANCELLED"}
        self.items = [(str(index), name, polyhaven.format_bytes(record["size"]))
                      for index, (name, record, _) in enumerate(self.rows)]
        self.photo = "0"
        self.previews = {}
        self.region = None
        self.jobs = {}
        return context.window_manager.invoke_props_dialog(self, width=530, confirm_text="Apply Backplate")

    def preview_ready(self):
        if not self.region:
            return None
        if any(future.done() for path, future in self.jobs.items() if path not in self.previews):
            for path, future in self.jobs.items():
                if future.done():
                    self.previews[path] = not future.cancelled() and future.exception() is None
            try:
                self.region.tag_refresh_ui()
            except ReferenceError:
                self.region = None
        return .25 if any(not future.done() for future in self.jobs.values()) else None

    def draw(self, context):
        from .polyhaven_browser import poly_enabled
        from . import background, load_preview

        self.region = context.region_popup
        layout = self.layout
        layout.prop(self, "photo")
        name, record, path = self.rows[int(self.photo)]
        preview = load_preview(path) if path.is_file() else None
        if preview:
            layout.template_icon(icon_value=preview.icon_id, scale=12)
        elif poly_enabled(context):
            if path not in self.jobs:
                self.jobs[path] = background.submit(backplate_assets.fetch_preview, self.slug, name, record, path,
                                                     previews=True)
                background.watch(self.preview_ready, .25)
            layout.label(text="Loading preview…" if path not in self.previews else "Preview unavailable")
        layout.label(text=f"Full photo · {polyhaven.format_bytes(record['size'])}")
        layout.label(text="Powered by Poly Haven")
        world = context.scene.world
        plate = None
        if world and world.use_nodes:
            try:
                engine = renderer(context.scene)
                plate = backplates.active_photo(backplates.target(world.node_tree, context.scene, engine), engine)
            except ValueError as error:
                layout.label(text=str(error), icon="INFO")
        if plate:
            layout.prop(self, "mode", expand=True)
        if context.scene.render.film_transparent:
            layout.label(text="Film Transparent hides the camera background", icon="INFO")

    def cancel(self, context):
        from . import background

        if hasattr(self, "jobs"):
            for future in self.jobs.values():
                future.cancel()
            background.stop_watching(self.preview_ready)
            self.region = None

    def execute(self, context):
        if not hasattr(self, "rows"):
            return {"CANCELLED"}
        name, record, _ = self.rows[int(self.photo)]
        self.cancel(context)
        bpy.ops.greybrowser.download_backplate("INVOKE_DEFAULT", slug=self.slug, digest=record["md5"],
            replace=self.mode == "REPLACE", name=name, url=record["url"], size=str(record["size"]))
        return {"FINISHED"}


class GREYBROWSER_OT_DownloadBackplate(BackplateJob, bpy.types.Operator):
    bl_idname = "greybrowser.download_backplate"
    bl_label = "Download Backplate"
    bl_options = {"INTERNAL"}
    slug: StringProperty(options={"SKIP_SAVE"})
    name: StringProperty(options={"SKIP_SAVE"})
    url: StringProperty(options={"SKIP_SAVE"})
    digest: StringProperty(options={"SKIP_SAVE"})
    size: StringProperty(options={"SKIP_SAVE"})
    replace: BoolProperty(options={"SKIP_SAVE"})

    def execute(self, context):
        from .polyhaven_browser import poly_enabled
        from . import folder_path, preferences

        root = folder_path(preferences(context).polyhaven_folder)
        if root is None:
            self.report({"WARNING"}, "Set a Poly Haven folder in Library Folders")
            return {"CANCELLED"}
        try:
            record = {"url": self.url, "md5": self.digest, "size": int(self.size)}
        except ValueError:
            return {"CANCELLED"}
        online = poly_enabled(context)
        progress = polyhaven.DownloadProgress()
        progress.total = record["size"]
        self.report({"INFO"}, "Preparing backplate photo. Esc to cancel")

        # Capture ordinary Python values for the worker. Blender RNA stays on the main thread.
        slug, name = self.slug, self.name
        return self.begin(context, lambda cancelled: backplate_assets.download(
            root, slug, name, record, cancelled, online, progress))

    def finish(self, context, path):
        return bpy.ops.greybrowser.apply_backplate("EXEC_DEFAULT", True, filepath=str(path), replace=self.replace)


class GREYBROWSER_OT_ApplyBackplate(bpy.types.Operator):
    bl_idname = "greybrowser.apply_backplate"
    bl_label = "Apply Poly Haven Backplate"
    bl_options = {"INTERNAL", "UNDO"}
    filepath: StringProperty(subtype="FILE_PATH", options={"SKIP_SAVE"})
    replace: BoolProperty(options={"SKIP_SAVE"})

    def execute(self, context):
        engine = renderer(context.scene)
        if not engine or not context.scene.is_editable:
            return {"CANCELLED"}
        path = Path(self.filepath)
        try:
            bitmap = shader.image(path, color_space="sRGB")
            backplates.place(context.scene, bitmap, path.stem, engine, replace=self.replace)
        except (OSError, RuntimeError, ValueError) as error:
            self.report({"WARNING"}, str(error))
            return {"CANCELLED"}
        self.report({"INFO"}, "Replaced camera backplate" if self.replace else "Added camera backplate")
        return {"FINISHED"}


class GREYBROWSER_OT_ActivateBackplate(bpy.types.Operator):
    bl_idname = "greybrowser.activate_backplate"
    bl_label = "Activate Saved Backplate"
    bl_options = {"INTERNAL", "UNDO"}
    photo: StringProperty(options={"SKIP_SAVE"})

    def execute(self, context):
        engine = renderer(context.scene)
        if not engine or not context.scene.is_editable:
            return {"CANCELLED"}
        try:
            backplates.activate(context.scene, self.photo, engine)
        except (RuntimeError, ValueError) as error:
            self.report({"WARNING"}, str(error))
            return {"CANCELLED"}
        return {"FINISHED"}


class GREYBROWSER_PT_Backplates(bpy.types.Panel):
    bl_label = "GreyBrowser Backplates"
    bl_space_type = "PROPERTIES"
    bl_region_type = "WINDOW"
    bl_context = "world"

    @classmethod
    def poll(cls, context):
        world = context.scene.world
        return bool(world and world.use_nodes and renderer(context.scene)
                    and backplates.retained_photos(world.node_tree, renderer(context.scene)))

    def draw(self, context):
        layout = self.layout
        scene = context.scene
        engine = renderer(scene)
        tree = scene.world.node_tree
        try:
            active = backplates.active_photo(backplates.target(tree, scene, engine), engine)
        except ValueError as error:
            layout.label(text=str(error), icon="INFO")
            return
        for photo in backplates.retained_photos(tree, engine):
            layout.operator("greybrowser.activate_backplate", text=photo.label,
                            depress=photo == active).photo = photo.name
        if active:
            mapping = backplates.source(active.inputs["UV transform" if engine == "OCTANE" else "Vector"])
            if mapping and mapping.parent == active.parent:
                for name, label in (("Translation" if engine == "OCTANE" else "Location", "Offset"),
                                    ("Scale", "Scale"), ("Rotation", "Rotation")):
                    if socket := mapping.inputs.get(name):
                        layout.prop(socket, "default_value", text=label)


classes = (GREYBROWSER_OT_Backplates, GREYBROWSER_OT_BackplatePicker, GREYBROWSER_OT_DownloadBackplate,
           GREYBROWSER_OT_ApplyBackplate, GREYBROWSER_OT_ActivateBackplate, GREYBROWSER_PT_Backplates)
