"""Review and relink missing local texture images in Blender."""

import json
import os
from pathlib import Path
from threading import Event

import bpy
from bpy.props import BoolProperty, CollectionProperty, EnumProperty, IntProperty, StringProperty

from . import local_sources, polyhaven


def missing_images():
    rows = []
    for image in bpy.data.images:
        if (image.source != "FILE" or not image.filepath or not image.is_editable
                or image.library or image.packed_files):
            continue
        path = Path(bpy.path.abspath(image.filepath))
        if not path.is_file():
            rows.append(dict(uid=image.session_uid, name=image.name, previous=image.filepath, filename=path.name))
    return rows


def verify_image_file(path):
    candidate = bpy.data.images.load(path, check_existing=False)
    try:
        if not all(candidate.size):
            raise ValueError("The replacement image could not be decoded")
    finally:
        bpy.data.images.remove(candidate)


def find_matches(roots, filenames, cancelled):
    matches = {name.casefold(): {} for name in filenames}
    for root in roots:
        for folder, dirs, names in os.walk(root):
            if cancelled.is_set():
                return None
            children = (Path(folder) / name for name in dirs if not name.startswith("."))
            dirs[:] = [path.name for path in children if not path.is_symlink()
                       and not getattr(path, "is_junction", lambda: False)()]
            for name in names:
                paths = matches.get(name.casefold())
                if paths is not None:
                    path = str(Path(folder) / name)
                    paths[os.path.normcase(path)] = path
    return {name: sorted(paths.values(), key=str.casefold) for name, paths in matches.items()}


def material_images(material):
    images = {}
    pending = [material.node_tree] if material and material.node_tree else []
    visited = set()
    while pending:
        tree = pending.pop()
        if tree in visited:
            continue
        visited.add(tree)
        for node in tree.nodes:
            image = getattr(node, "image", None)
            if image:
                images.setdefault(image.session_uid, set()).add(node.label.casefold())
            if node.type == "GROUP" and node.node_tree:
                pending.append(node.node_tree)
    return images


def match_from_file(anchor, rows, cancelled):
    prefix, role, resolution = local_sources.map_name(anchor, poly_haven=True)
    if not anchor.is_file() or anchor.suffix.casefold() not in local_sources.IMAGE_TYPES or not prefix or not role:
        raise ValueError("Choose a named PBR map such as Wood_Roughness_4K.jpg")
    maps = {}
    for path in sorted(anchor.parent.iterdir()):
        if cancelled.is_set():
            return None
        candidate, kind, size = local_sources.map_name(path, poly_haven=True)
        if (kind and candidate.casefold() == prefix.casefold() and size == resolution
                and path.suffix.casefold() in local_sources.IMAGE_TYPES and path.is_file()):
            maps.setdefault(kind, []).append(str(path))
    for row in rows:
        _, kind, _ = local_sources.map_name(Path(row["filename"]), poly_haven=True)
        if not kind:
            roles = {value for value in local_sources.ROLES.values() if value.casefold() in row["labels"]}
            kind = next(iter(roles)) if len(roles) == 1 else ""
        paths = maps.get(kind, [])
        if kind == "Normal" and not paths:
            paths = maps.get("Normal GL", [])
        row["matches"] = paths
    return rows


class GREYBROWSER_TextureRepairRow(bpy.types.PropertyGroup):
    uid: IntProperty()
    name: StringProperty()
    previous: StringProperty()
    matches: StringProperty()
    path: StringProperty(name="Replacement", subtype="FILE_PATH")
    apply: BoolProperty(name="Apply", default=True)
    shared: BoolProperty()


class GREYBROWSER_OT_ReviewTextureRepair(bpy.types.Operator):
    bl_idname = "greybrowser.review_texture_repair"
    bl_label = "Review Texture Link Repair"
    bl_options = {"INTERNAL", "UNDO"}

    payload: StringProperty(options={"HIDDEN", "SKIP_SAVE"})
    rows: CollectionProperty(type=GREYBROWSER_TextureRepairRow, options={"SKIP_SAVE"})
    page: IntProperty(name="Page", default=1, min=1, options={"SKIP_SAVE"})
    show_candidates: BoolProperty(name="Show Matching Paths", options={"SKIP_SAVE"})
    match_method: StringProperty(default="exact", options={"HIDDEN", "SKIP_SAVE"})
    page_size = 8

    def invoke(self, context, event):
        for record in json.loads(self.payload):
            row = self.rows.add()
            row.uid = record["uid"]
            row.name = record["name"]
            row.previous = record["previous"]
            paths = record["matches"]
            row.matches = json.dumps(paths)
            row.path = paths[0] if len(paths) == 1 else ""
            row.shared = record.get("shared", False)
            row.apply = len(paths) == 1 and not row.shared
        return context.window_manager.invoke_props_dialog(self, width=680, confirm_text="Apply Selected Repairs")

    def draw(self, context):
        layout = self.layout
        pages = (len(self.rows) + self.page_size - 1) // self.page_size
        page = min(self.page, pages)
        header = layout.row()
        header.label(text=f"{len(self.rows)} missing images · Page {page} of {pages}")
        if pages > 1:
            header.prop(self, "page", text="")
        header.prop(self, "show_candidates")
        for index in range((page - 1) * self.page_size, min(page * self.page_size, len(self.rows))):
            row = self.rows[index]
            paths = json.loads(row.matches)
            box = layout.box()
            label = "Map-set match" if self.match_method == "anchor" else "Exact match"
            status = label if len(paths) == 1 else f"{len(paths)} matches" if paths else "No match"
            heading = box.row()
            heading.prop(row, "apply", text="")
            heading.label(text=f"{row.name} · {status}", translate=False)
            box.label(text=row.previous, translate=False)
            if row.shared:
                box.label(text="Shared image. Applying changes all its users.", icon="LINKED")
            box.prop(row, "path", text="")
            if self.show_candidates and len(paths) > 1:
                for path in paths[:8]:
                    box.label(text=path, translate=False)
                if len(paths) > 8:
                    box.label(text=f"{len(paths) - 8} more matches")

    def execute(self, context):
        images = {image.session_uid: image for image in bpy.data.images}
        missing = {row["uid"] for row in missing_images()}
        count = skipped = 0
        for row in self.rows:
            if not row.apply:
                continue
            image = images.get(row.uid)
            if (not row.path or not image or row.uid not in missing or image.filepath != row.previous
                    or not Path(bpy.path.abspath(row.path)).is_file()):
                skipped += 1
                continue
            try:
                replacement = bpy.path.abspath(row.path)
                verify_image_file(replacement)
                image.filepath = replacement
                image.reload()
                if not all(image.size):
                    raise ValueError("The replacement image could not be reloaded")
            except (OSError, RuntimeError, ValueError):
                image.filepath = row.previous
                skipped += 1
            else:
                count += 1
        self.report({"INFO"} if count else {"WARNING"}, f"Repaired {count} image links · {skipped} selected rows skipped")
        return {"FINISHED"} if count else {"CANCELLED"}


class GREYBROWSER_OT_TextureRepair(bpy.types.Operator):
    bl_idname = "greybrowser.texture_repair"
    bl_label = "Texture Link Repair"
    bl_description = "Find missing images and review replacement paths"
    bl_options = {"INTERNAL"}

    directory: StringProperty(name="Additional Search Folder", subtype="DIR_PATH", options={"SKIP_SAVE"})
    anchor: StringProperty(name="Reference Map", subtype="FILE_PATH", options={"SKIP_SAVE"})
    mode: EnumProperty(name="Method", items=(
        ("LOCAL", "Exact Filenames", "Search configured folders"),
        ("ANCHOR", "Match From One File", "Find maps for the active material from one reference file"),
        ("ONLINE", "Poly Haven Recovery", "Look up missing exact maps online"),
        ("DOWNLOAD", "Download", "Download a reviewed plan"),
    ), options={"HIDDEN", "SKIP_SAVE"})
    plan: StringProperty(options={"HIDDEN", "SKIP_SAVE"})
    reviewed_root: StringProperty(options={"HIDDEN", "SKIP_SAVE"})

    def invoke(self, context, event):
        return context.window_manager.invoke_props_dialog(self, width=470, confirm_text="Find Missing Textures")

    def draw(self, context):
        if self.mode == "ANCHOR":
            self.layout.label(text="Choose one map from the intended set for the active material.")
            self.layout.prop(self, "anchor")
        elif self.mode == "ONLINE":
            self.layout.label(text="Check Poly Haven for exact missing filenames, formats, and resolutions.")
            self.layout.label(text="Powered by Poly Haven")
        else:
            self.layout.label(text="Search the configured libraries for missing image filenames.")
            self.layout.prop(self, "directory")

    def execute(self, context):
        from .polyhaven_browser import poly_enabled
        from . import LIBRARY_ROOTS, background, library_folders, preferences

        self.rows = missing_images()
        if not self.rows:
            self.report({"INFO"}, "No missing local image links")
            return {"CANCELLED"}
        self.cancelled = Event()
        self.filepath = bpy.data.filepath
        self.progress = None
        prefs = preferences(context)
        if self.mode == "ANCHOR":
            obj = context.object
            material = obj.active_material if obj else None
            scoped = material_images(material)
            images = {image.session_uid: image for image in bpy.data.images}
            self.rows = [dict(row, labels=sorted(scoped[row["uid"]]), shared=images[row["uid"]].users > 1)
                         for row in self.rows if row["uid"] in scoped]
            if not self.rows or not self.anchor:
                self.report({"WARNING"}, "Select a material with missing maps and choose a reference image")
                return {"CANCELLED"}
            self.future = background.submit(match_from_file, Path(bpy.path.abspath(self.anchor)),
                                            self.rows, self.cancelled)
        elif self.mode in {"ONLINE", "DOWNLOAD"}:
            if not poly_enabled(context) or not prefs.polyhaven_folder:
                self.report({"WARNING"}, "Enable Poly Haven online access and set its library folder")
                return {"CANCELLED"}
            root = Path(bpy.path.abspath(prefs.polyhaven_folder))
            self.root = root
            if self.mode == "ONLINE":
                self.future = background.submit(polyhaven.exact_texture_plan, root,
                                                [row["previous"] for row in self.rows], self.cancelled)
            else:
                if str(root) != self.reviewed_root:
                    self.report({"WARNING"}, "The Poly Haven library changed. Review the download again")
                    return {"CANCELLED"}
                self.progress = polyhaven.DownloadProgress()
                plan = json.loads(self.plan)
                self.progress.total = sum(entry[3]["size"] for entry in plan)
                self.future = background.submit(polyhaven.recover_textures, root, plan,
                                                self.cancelled, self.progress)
        else:
            roots = {path for source in LIBRARY_ROOTS for _, path, _, _ in library_folders(prefs, source) if path}
            if self.directory:
                roots.add(Path(bpy.path.abspath(self.directory)))
            roots = sorted(roots, key=lambda root: (len(root.parts), str(root).casefold()))
            roots = [root for index, root in enumerate(roots) if not any(root.is_relative_to(parent)
                                                                       for parent in roots[:index])]
            self.future = background.submit(find_matches, roots, [row["filename"] for row in self.rows], self.cancelled)
        self.timer = context.window_manager.event_timer_add(.2, window=context.window)
        self.area = context.area
        context.window_manager.modal_handler_add(self)
        self.report({"INFO"}, "Press Esc to cancel texture recovery")
        return {"RUNNING_MODAL"}

    def cancel(self, context):
        self.cancelled.set()
        if self.timer is not None:
            context.window_manager.event_timer_remove(self.timer)
            self.timer = None
        if self.area and self.progress:
            self.area.header_text_set(None)

    def modal(self, context, event):
        if event.type == "ESC" or bpy.data.filepath != self.filepath:
            self.cancel(context)
            return {"CANCELLED"}
        if event.type != "TIMER":
            return {"PASS_THROUGH"}
        if not self.future.done():
            if self.area and self.progress:
                received, total, _ = self.progress.snapshot()
                self.area.header_text_set(f"Recovering textures · {polyhaven.format_bytes(received)} / "
                                          f"{polyhaven.format_bytes(total)} · Esc to cancel")
            return {"PASS_THROUGH"}
        self.cancel(context)
        try:
            result = self.future.result()
        except (OSError, RuntimeError, ValueError) as error:
            self.report({"ERROR"}, str(error))
            return {"CANCELLED"}
        if self.mode == "ONLINE":
            if not result:
                self.report({"INFO"}, "No exact published Poly Haven matches found")
                return {"CANCELLED"}
            bpy.ops.greybrowser.confirm_texture_recovery(
                "INVOKE_DEFAULT", payload=json.dumps(result), reviewed_root=str(self.root))
        elif self.mode == "DOWNLOAD":
            paths, failures = result
            if failures:
                self.report({"WARNING"}, f"{len(failures)} maps could not be recovered. {failures[0]}")
            matches = {polyhaven.exact_texture_request(path): path for path in paths}
            rows = []
            for row in self.rows:
                path = matches.get(polyhaven.exact_texture_request(row["previous"]))
                if path:
                    rows.append(dict(row, matches=[path]))
            if rows:
                bpy.ops.greybrowser.review_texture_repair("INVOKE_DEFAULT", payload=json.dumps(rows))
        elif result is not None:
            if self.mode == "LOCAL":
                for row in self.rows:
                    row["matches"] = result[row["filename"].casefold()]
            bpy.ops.greybrowser.review_texture_repair("INVOKE_DEFAULT", payload=json.dumps(self.rows),
                                                      match_method="anchor" if self.mode == "ANCHOR" else "exact")
        return {"FINISHED"}


class GREYBROWSER_OT_ConfirmTextureRecovery(bpy.types.Operator):
    bl_idname = "greybrowser.confirm_texture_recovery"
    bl_label = "Download Missing Poly Haven Maps"
    bl_options = {"INTERNAL"}

    payload: StringProperty(options={"HIDDEN", "SKIP_SAVE"})
    reviewed_root: StringProperty(options={"HIDDEN", "SKIP_SAVE"})

    def invoke(self, context, event):
        self.plan = json.loads(self.payload)
        return context.window_manager.invoke_props_dialog(self, width=520, confirm_text="Download Maps")

    def draw(self, context):
        total = sum(entry[3]["size"] for entry in self.plan)
        self.layout.label(text=f"{len(self.plan)} exact matches · Up to {polyhaven.format_bytes(total)}")
        self.layout.label(text=str(Path(self.reviewed_root) / polyhaven.RECOVERED_TEXTURES), translate=False)
        for _, _, name, record in self.plan[:8]:
            self.layout.label(text=f'{name} · {polyhaven.format_bytes(record["size"])}', translate=False)
        if len(self.plan) > 8:
            self.layout.label(text=f"{len(self.plan) - 8} more maps")

    def execute(self, context):
        status = bpy.ops.greybrowser.texture_repair(
            "EXEC_DEFAULT", mode="DOWNLOAD", plan=self.payload, reviewed_root=self.reviewed_root)
        return {"FINISHED"} if "RUNNING_MODAL" in status else {"CANCELLED"}


def draw_actions(layout):
    controls = layout.column(align=True)
    controls.operator_context = "INVOKE_DEFAULT"
    controls.operator("greybrowser.texture_repair", icon="FILE_REFRESH").mode = "LOCAL"
    controls.operator("greybrowser.texture_repair", text="Recover Poly Haven Maps", icon="IMPORT").mode = "ONLINE"


classes = (GREYBROWSER_TextureRepairRow, GREYBROWSER_OT_ReviewTextureRepair, GREYBROWSER_OT_TextureRepair,
           GREYBROWSER_OT_ConfirmTextureRecovery)
