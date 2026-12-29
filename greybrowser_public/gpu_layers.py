"""Transient GPU menus. The browser owns input, dismissal and all hit regions."""

from functools import partial
from math import degrees, radians, isfinite
import sys

import bpy

from . import asset_actions as actions, backplate_ui, polyhaven, polyhaven_browser as ph, settings
from .gallery_ui import Inspector, clamp


def app():
    return sys.modules[__package__]


class Menu:
    def __init__(self, title, rows, point, pie=False):
        self.title, self.rows, self.point = title, rows, point
        self.pie = pie
        self.offset = self.maximum = 0
        self.bounds = (0, 0, 0, 0)
        self.drag = self.edit = None
        self.buffer = ""
        self.held = pie

    def draw(self, c):
        s, p = c.scale, c.palette
        x, y, w, h = c.bounds
        mx, my = self.point or (x+w/2, y+h/2)
        c.hits.clear()
        if self.pie and w >= 474*s and h >= 250*s:
            # Blender's transform pie directions, clamped within the active canvas.
            cx = clamp(mx, x+235*s, x+w-235*s)
            cy = clamp(my, y+118*s, y+h-118*s)
            self.bounds = (cx-233*s, cy-115*s, 466*s, 230*s)
            c.rect(c.bounds, (*p.panel[:3], .94), 22*s)
            c.rect((cx-5*s, cy-5*s, 10*s, 10*s), p.accent, 5*s)
            slots = [(-149, 0), (149, 0), (0, -89), (0, 89), (-149, 52),
                     (149, 52), (-149, -52), (149, -52)]
            for i, (label, action, *_) in enumerate(self.rows):
                dx, dy = slots[i]
                c.button((cx+(dx-79)*s, cy+(dy-16)*s, 158*s, 32*s), label, "menu_item", i)
            return
        step = 31*s
        width = min(w-16*s, 340*s)
        count = max(1, int((h-68*s)/step))
        self.maximum = max(0, len(self.rows)-count)
        self.offset = clamp(self.offset, 0, self.maximum)
        height = min(len(self.rows), count)*step+49*s
        left = clamp(mx-24*s, x+8*s, x+w-width-8*s)
        bottom = clamp(my-height+14*s, y+8*s, y+h-height-8*s)
        self.bounds = (left, bottom, width, height)
        top = bottom+height
        c.rect((left-4*s, bottom-6*s, width+8*s, height+8*s), (0, 0, 0, .35), 12*s)
        c.rect(self.bounds, p.border, 9*s)
        c.rect((left+s, bottom+s, width-2*s, height-2*s), (*p.panel[:3], 1.), 8*s)
        c.label(left+15*s, top-25*s, self.title, 13, p.text, width-62*s)
        c.button((left+width-36*s, top-31*s, 27*s, 23*s), "×", "menu_close")
        for i in range(self.offset, min(self.offset+count, len(self.rows))):
            label, action, *active = self.rows[i]
            ypos = top-38*s-step*(1+i-self.offset)
            rect = (left+9*s, ypos, width-18*s, step-3*s)
            if isinstance(action, tuple):
                label += "     "+(self.buffer+"|" if self.edit == i else f"{self.number(action):.4g}")
                c.button(rect, label, "menu_number", i, active=self.edit == i)
            elif action:
                c.button(rect, label, "menu_item", i, active=bool(active and active[0]))
            else:
                c.label(left+14*s, ypos+9*s, label, 11, p.muted, width-26*s)
        if self.maximum:
            c.rect((left+width-5*s, top-38*s-count*step*(self.offset+count)/len(self.rows),
                    3*s, count*step*count/len(self.rows)), p.accent, s)

    @staticmethod
    def number(action, value=None):
        state = bpy.context.window_manager.greybrowser
        key, index = action
        if index is None:
            if value is not None:
                setattr(state, key, value)
            return getattr(state, key)
        vector = getattr(state, key)
        if value is not None:
            vector[index] = radians(value) if key == "rotation" else value
        return degrees(vector[index]) if key == "rotation" else vector[index]

    def handle(self, c, event, x, y, hit):
        from .gpu_input import inside
        command, i = hit or ("", None)
        if event.type == "MOUSEMOVE":
            if self.drag:
                action, start, base, index = self.drag
                if abs(x-start) >= 2 or self.edit is not None:
                    speed = {"scale": .01, "rotation": .5}.get(action[0], .005)
                    self.number(action, base+(x-start)*speed*(.1 if event.shift else 1))
                    self.edit = -1
            return
        release = event.value == "RELEASE"
        if release and event.type == "LEFTMOUSE" and self.drag:
            self.edit = self.drag[3] if self.edit is None else None
            self.buffer = ""
            self.drag = None
            return
        if release and event.type == "RIGHTMOUSE" and self.held:
            self.held = False
            if command != "menu_item" or (self.point and max(abs(x-self.point[0]), abs(y-self.point[1])) < 6):
                return
        elif event.value != "PRESS":
            return
        if self.edit is not None and self.edit >= 0:
            if event.type == "ESC":
                self.edit = None
                return
            if event.type == "BACK_SPACE":
                self.buffer = self.buffer[:-1]
                return
            if event.type not in {"RET", "NUMPAD_ENTER", "LEFTMOUSE"}:
                if event.unicode and event.unicode in "-.0123456789" and len(self.buffer) < 14:
                    self.buffer += event.unicode
                return
            if self.buffer:
                try:
                    value = float(self.buffer)
                    if isfinite(value):
                        self.number(self.rows[self.edit][1], value)
                except ValueError:
                    return
            self.edit = None
            if event.type != "LEFTMOUSE":
                return
        if event.type in {"WHEELDOWNMOUSE", "WHEELUPMOUSE"}:
            self.offset = clamp(self.offset+(1 if event.type == "WHEELDOWNMOUSE" else -1), 0, self.maximum)
        elif event.type == "ESC" or (event.type == "RIGHTMOUSE" and not release):
            c.dismiss_menu()
        elif event.type == "LEFTMOUSE" or (event.type == "RIGHTMOUSE" and release):
            if command == "menu_number":
                action = self.rows[i][1]
                self.drag = action, x, self.number(action), i
            elif command == "menu_item":
                c.dismiss_menu()
                self.rows[i][1]()
            elif command == "menu_close" or not inside(self.bounds, x, y):
                c.dismiss_menu()


class BrowserLayers:
    menu = inspector = None

    def dismiss_menu(self):
        self.menu = None
        self.hits.clear()

    def open_menu(self, title, rows, pie=False):
        self.last_click = None
        if self.inspector:
            self.inspector.drag = None
            self.inspector.last_click = None
        self.menu = Menu(title, rows, self.hover, pie)
        self.hits.clear()
        self.redraw()

    def confirm(self, title, callback, label="Confirm"):
        self.open_menu(title, [(label, callback), ("Cancel", lambda: None)])

    def open_info(self, asset, resolution="", photos=False):
        if self.inspector:
            self.inspector.close()
        self.last_click = None
        self.hits.clear()
        current = app().by_id.get(asset["_key"])
        if not current:
            self.show_material_notice("Asset is no longer in this library")
            return
        self.inspector = Inspector(self, app(), current, resolution, photos)
        self.redraw()

    def defer(self, fn):
        # A separate event gives Blender an undo boundary even when the browser stays open.
        ctx = bpy.context
        window, area, region = self.target or (ctx.window, self.area, self.region)
        scene, screen = window.scene, window.screen
        def execute():
            try:
                if (window not in ctx.window_manager.windows[:] or window.scene != scene or window.screen != screen
                        or area not in screen.areas[:] or region not in area.regions[:]):
                    raise ValueError("Source editor changed. Reopen GreyBrowser")
                with ctx.temp_override(window=window, area=area, region=region):
                    if "CANCELLED" in (fn() or ()):
                        self.show_material_notice("Action cancelled. Check your selection and library")
            except (RuntimeError, ValueError, ReferenceError, OSError) as exc:
                self.show_material_notice(str(exc).strip().removeprefix("Error: "))
        app().background.watch(execute, 0.)

    def do_action(self, asset, action, resolution=""):
        if action.mode in actions.OCTANE_IMAGES:
            try:
                uid = actions.texture_target(bpy.context).session_uid
            except ValueError as exc:
                self.show_material_notice(str(exc))
                return
            def insert(treatment):
                if actions.texture_target(bpy.context).session_uid != uid:
                    raise ValueError("The shader tree changed. Reopen Add Image")
                return bpy.ops.greybrowser.import_asset("EXEC_DEFAULT", True, asset_id=asset["_key"],
                    mode=action.mode, color_treatment=treatment, resolution=resolution)
            self.open_menu(action.label, [(label, lambda k=k: self.defer(partial(insert, k))) for k, label in
                                         (("AUTO", "Automatic"), ("COLOR", "Color"), ("DATA", "Non-Color"))])
        else:
            self.queue_action(bpy.context, app(), asset, action.mode, action.projection, resolution)

    def action_rows(self, a, resolution=""):
        ctx = bpy.context
        return [(("Download & " if a.get("remote") else "")+act.label,
                 partial(self.do_action, a, act, resolution))
                for act in actions.footer(a, app().material_renderer(ctx), context=ctx)]

    def asset_pie(self, a):
        ctx = bpy.context
        def item(action, title=None):
            return title or action.label, partial(self.do_action, a, action)
        info = ("Info & Maps", partial(self.open_info, a))
        if a["section"] == "materials":
            left = info
            if app().material_renderer(ctx) == "OCTANE":
                def octane():
                    self.open_menu("Octane Projection", [info]+[item(act) for act in actions.OCTANE_PROJECTION_ACTIONS])
                left = ("Octane & Info…", octane)
            rows = [left, item(actions.COPY_NODES, "Copy to Clipboard"), ("Mapping Settings", self.mapping_menu)]
            rows.extend(item(act, label) for act, label in zip(actions.MATERIAL_PIE,
                        ("Apply UV", "Add Material", "Paste into Active", "Object Triplanar", "Shared Triplanar")))
        elif a["section"] == "textures":
            rows = self.action_rows(a)+[info]
        else:
            rows = [item(act) for act in actions.ENVIRONMENT_PIE]
            if a.get("area_light"):
                rows = rows[2:]
                if action := actions.light_action(ctx, a):
                    rows.append(item(action))
            else:
                spheres = actions.sphere_actions(ctx, a)
                if spheres:
                    rows[-1] = (item(spheres[0]) if len(spheres) == 1 else
                                ("Sphere…", lambda: self.open_menu("HDRI Sphere", [item(act) for act in spheres])))
            rows.append(("Info", partial(self.open_info, a)))
            if backplate_ui.available(a):
                rows.append(("Backplates…", partial(self.open_info, a, photos=True)))
        self.open_menu(a["name"], rows, pie=True)

    def enum_menu(self, owner, key, after=None):
        prop = owner.bl_rna.properties[key]
        def choose(value):
            setattr(owner, key, value)
            bpy.context.preferences.is_dirty = True
            if after:
                after()
        self.open_menu(prop.name, [(item.name, partial(choose, item.identifier), item.identifier == getattr(owner, key))
                                   for item in prop.enum_items])

    def mapping_menu(self, tools=False):
        state = bpy.context.window_manager.greybrowser
        reopen = partial(self.mapping_menu, tools)
        def toggle(key):
            setattr(state, key, not getattr(state, key))
            reopen()
        rows = []
        prefs = app().preferences(bpy.context)
        if tools:
            rows += [("Library Folders…", self.folder_menu), ("Browser Preferences", partial(self.open_settings, "")),
                     ("Blender Preferences…", self.blender_preferences)]
            if prefs.hide_rules.strip():
                rows.append(("Show Hidden Assets", partial(toggle, "show_hidden"), state.show_hidden))
            if state.source in app().THUMBNAIL_SOURCES or state.source == "ALL":
                rows.append(("Generate Thumbnails…", partial(self.thumbnails, state.source)))
            if app().update_available and not app().update_task and bpy.app.online_access:
                rows.append(("Install "+str(app().update_available.version), lambda:
                             self.confirm("Install GreyBrowser update?", bpy.ops.greybrowser.install_update)))
        if not tools or state.section == "materials":
            if tools:
                label = state.bl_rna.properties["mapping"].enum_items[state.mapping].name
                rows.append(("Projection    "+label+"   ▾", partial(self.enum_menu, state, "mapping", reopen)))
            rows += [("Import Size", ("scale", None)), ("Blend", ("blend", None)),
                     ("Advanced   "+("▾" if state.advanced else "▸"), partial(toggle, "advanced"), state.advanced)]
            if state.advanced:
                rows += [(label+" "+axis, (key, i)) for key, label in (("rotation", "Rotation °"), ("offset", "Offset"))
                         for i, axis in enumerate("XYZ")]
            rows.append(("Drag to adjust  ·  Click to type", None))
        self.open_menu("GreyBrowser Tools" if tools else "Mapping Settings", rows)

    def open_settings(self, section):
        self.settings_open = True
        self.settings_page.search = ""
        self.settings_page.offset = 0
        if section:
            prefs = app().preferences(bpy.context)
            setattr(prefs, settings.flag(section), True)
            self.settings_page.offset = next((i for i, row in enumerate(self.settings_page.rows(prefs))
                                              if row == ("section", section)), 0)

    def blender_preferences(self, section=None):
        prefs = app().preferences(bpy.context)
        if section in settings.LIBRARIES:
            prefs.prefs_libraries_open = True
        if section:
            prefs.settings_query = ""
            setattr(prefs, settings.flag(section), True)
        bpy.ops.preferences.addon_show("INVOKE_DEFAULT", module=app().PACKAGE)

    def folder_menu(self, source=None):
        prefs = app().preferences(bpy.context)
        if not source:
            rows = [(app().LIBRARY_LABELS[key]+"…", partial(self.folder_menu, key),
                     key in prefs.enabled_libraries) for key in settings.LIBRARIES]
            rows.append(("Add Custom PBR Folder…", lambda: bpy.ops.greybrowser.custom_folder("INVOKE_DEFAULT")))
            self.open_menu("Library Folders", rows)
            return
        enabled = source in prefs.enabled_libraries
        path = getattr(prefs, app().LIBRARY_ROOTS[source])
        def toggle():
            bpy.ops.greybrowser.toggle_library(source=source)
            self.folder_menu(source)
        rows = [("Enabled" if enabled else "Disabled", toggle, enabled),
                (path or "Choose Folder…", lambda: bpy.ops.greybrowser.choose_library("INVOKE_DEFAULT", source=source))]
        if path:
            rows.append(("Open Folder", lambda: bpy.ops.wm.path_open(filepath=path)))
        if source == "PBR":
            rows += [("Main Folder Type…", partial(self.enum_menu, prefs, "pbr_folder_mode")),
                     ("Add Folder…", lambda: bpy.ops.greybrowser.custom_folder("INVOKE_DEFAULT"))]
            def extra(folder):
                def remove():
                    index = next((i for i, f in enumerate(prefs.pbr_folders) if f == folder), -1)
                    if index >= 0:
                        bpy.ops.greybrowser.custom_folder(remove_index=index)
                self.open_menu("Custom PBR", [(folder.directory, None),
                    ("Folder Type…", partial(self.enum_menu, folder, "mode")),
                    ("Remove from Library…", lambda: self.confirm("Remove folder from library?", remove, "Remove"))])
            rows.extend((folder.directory, partial(extra, folder)) for folder in prefs.pbr_folders)
        rows += [("Rescan…", lambda: self.confirm("Rescan this library?",
                  partial(bpy.ops.greybrowser.rescan, source=source), "Rescan")),
                 ("Advanced in Blender Preferences…", partial(self.blender_preferences, source))]
        self.open_menu(app().LIBRARY_LABELS[source], rows)

    def thumbnails(self, scope):
        prefs = app().preferences(bpy.context)
        rows = []
        if app().thumbnail_status:
            rows.append((app().thumbnail_status, None))
        if app().thumbnail_batch:
            rows.append(("Cancel Generation", bpy.ops.greybrowser.cancel_thumbnails))
        else:
            def generate():
                run = partial(bpy.ops.greybrowser.generate_thumbnails, "EXEC_DEFAULT", source=scope)
                if prefs.thumbnail_overwrite:
                    self.confirm("Regenerate existing thumbnails?", run, "Regenerate")
                else:
                    run()
            title = app().LIBRARY_LABELS.get(scope, scope.replace("_", " ").title())
            rows.append(("Generate  ·  "+title, generate))
        rows.append(("Thumbnail Settings…", partial(self.open_settings, "thumbnails")))
        self.open_menu("Local Thumbnails", rows)

    def resolutions(self, asset):
        slug = asset["polyhaven_slug"]
        online = asset.get("online") and ph.poly_enabled(bpy.context)
        if online and slug not in ph.poly_manifests:
            self.open_menu("Poly Haven", [("Checking available resolutions…", None)])
            menu = self.menu
            future = app().background.submit(polyhaven.manifest, slug)
            def loaded():
                if self.menu is not menu or self.handle is None:
                    return
                if not future.done():
                    return .12
                try:
                    ph.poly_manifests[slug] = future.result()
                except Exception as exc:
                    self.size_rows(asset, None, str(exc))
                else:
                    self.size_rows(asset, ph.poly_manifests[slug])
            app().background.watch(loaded, .1)
        else:
            self.size_rows(asset, ph.poly_manifests.get(slug) if online else None)

    def size_rows(self, a, manifest, error=""):
        rows = [(error, None)] if error else []
        local = a.get("local_variants", {})
        choices = polyhaven.resolutions(manifest, a["section"]) if manifest else ()
        sizes = []
        def download(size):
            bpy.ops.greybrowser.poly_start("EXEC_DEFAULT", asset_id=a["_key"], resolution=size, mode="", projection="")
        def files(size, records):
            lines = [("Download "+size.upper(), partial(download, size))]
            for role, (name, record) in records.items():
                lines.append((role+"  ·  "+polyhaven.format_bytes(record["size"])+"  ·  "+name, None))
            self.open_menu("Download Files", lines)
        for size in sorted(set(local) | set(choices), key=lambda k: int(k[:-1])):
            if size in local:
                rows.append((size.upper()+"   On disk  ·  Info & Files", partial(self.open_info, a, size)))
                action = actions.primary(a)
                rows.append((size.upper()+"   "+action.label, partial(self.do_action, a, action, size)))
                continue
            try:
                records = polyhaven.map_records(manifest, a["section"], size)
                total = polyhaven.plan_size(records)
            except (TypeError, KeyError, ValueError):
                continue
            rows.append((size.upper()+"   Download  ·  "+polyhaven.format_bytes(total)+"…",
                         partial(files, size, records)))
            if size in polyhaven.DOWNLOAD_RESOLUTIONS:
                sizes.append(total)
        if len(sizes) > 1:
            rows.append(("Download All Missing  ·  "+polyhaven.format_bytes(sum(sizes)),
                         lambda: self.confirm("Download all missing sizes?", partial(download, "ALL"), "Download")))
        self.open_menu("Poly Haven Resolutions", rows or [("No available resolutions", None)])
