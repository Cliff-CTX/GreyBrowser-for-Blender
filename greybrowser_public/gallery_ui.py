"""The browser's GPU image inspector. Files are decoded outside the user's scene."""

from collections import OrderedDict
from threading import Event

import bpy

from . import asset_actions, asset_records, backplate_assets, backplate_ui, backplates
from . import polyhaven, polyhaven_browser as ph, source_maps
from .grid_decode import DetailRequest


def clamp(x, low, high):
    return min(max(low, x), max(low, high))


class Inspector:
    def __init__(self, canvas, app, asset, resolution="", photos=False):
        self.c, self.app = canvas, app
        self.key = asset["_key"]
        self.resolution = resolution
        self.root = app.asset_catalog(asset).root
        layout = app.gpu_browser.saved_layout
        self.size = layout.get("info_size", (962, 680))
        self.position = layout.get("info_position", (.5, .5))
        self.focus = False
        self.photos = photos
        self.cancelled = Event()
        self.requests = {}
        self.textures = OrderedDict()
        self.bounds = self.list_rect = self.view = (0, 0, 0, 0)
        self.count = 0
        self.drag = self.last_click = self.generated = None
        self.retry = app.preview_cache.retry_revision
        self.refresh(asset)

    def refresh(self, asset):
        self.asset = asset
        self.files = []
        self.folder = None
        self.index = self.offset = 0
        self.fit()
        self.note = ""
        self.last_click = None
        self.references = {}
        self.pending = None
        self.photo_rows = []
        selected = asset_records.exact_variant(asset, self.resolution)
        if self.photos:
            self.pending = self.app.background.submit(
                backplate_assets.list_photos, asset["polyhaven_slug"], ph.poly_cache() / "backplate-previews",
                ph.poly_enabled(bpy.context), self.cancelled)
        elif not selected:
            self.note = "Resolution no longer available"
        elif asset.get("remote"):
            self.note = "Available to download"
        else:
            resolution = int(self.app.preferences(bpy.context).quixel_resolution)
            self.pending = self.app.background.submit(source_maps.inspect, self.app.asset_catalog(asset),
                                                      selected, resolution)
        if self.pending:
            self.app.background.watch(self.collect, .04)

    def collect(self):
        if self.cancelled.is_set():
            return
        if self.pending and self.pending.done():
            try:
                result = self.pending.result()
                if self.photos:
                    self.photo_rows = result
                    self.note = "Powered by Poly Haven" if result else "No available backplates"
                    self.files = [(path, (name, "", "", polyhaven.format_bytes(record["size"])))
                                  for name, record, path in result]
                else:
                    self.folder, self.note, rows = result
                    self.files = [(row.path, details) for row, details in rows]
                    self.labels = [row.role for row, _ in rows]
            except Exception as error:
                self.note = str(error) or "Files unreachable"
            self.pending = None
            self.c.redraw()
        for path, future in list(self.requests.items()):
            if future and future.done():
                self.requests[path] = None
                if not future.cancelled() and future.exception() is None:
                    self.references.pop(path, None)
                self.c.redraw()
        if self.pending or any(self.requests.values()):
            return .09

    def close(self):
        self.cancelled.set()
        for job in [self.pending, *self.requests.values()]:
            if job:
                job.cancel()
        self.app.background.stop_watching(self.collect)
        self.textures.clear()
        self.c.inspector = None
        self.c.hits.clear()
        self.c.last_click = None
        self.c.redraw()

    def fit(self):
        self.zoom = 1.
        self.pan = (0, 0)

    def select(self, index):
        self.index = index
        self.fit()
        if index:
            self.offset = clamp(self.offset, index-self.count, index-1)
        else:
            self.offset = 0

    def reference(self, index):
        cache = self.app.preview_cache
        if index == 0:
            try:
                file = ((cache.reference(self.generated) if self.generated else None)
                        or self.app.asset_preview_ref(self.asset))
                if not file and self.files and self.asset["section"] != "materials" and not self.photos:
                    return self.reference(1)
                return file
            except (OSError, ValueError):
                return None
        path, _ = self.files[index-1]
        if path not in self.references:
            self.references[path] = cache.reference(path)
            if (self.photos and not self.references[path] and path not in self.requests
                    and ph.poly_enabled(bpy.context)):
                name, record, _ = self.photo_rows[index-1]
                self.requests[path] = self.app.background.submit(backplate_assets.fetch_preview,
                    self.asset["polyhaven_slug"], name, record, path, previews=True)
                self.app.background.watch(self.collect, .12)
        return self.references[path]

    def picture(self, index, rect, large=False):
        c, p, s = self.c, self.c.palette, self.c.scale
        file = self.reference(index)
        x, y, w, h = rect
        c.rect(rect, c.card_palette.panel, 5*s)
        decoder = c.grid_decoder
        cached = None
        waiting = False
        if file:
            req = DetailRequest(file.path, file.stamp, 1536 if large else 128)
            cached = self.textures.get(req)
            if cached:
                self.textures.move_to_end(req)
            elif pixels := decoder.ready.pop(req, None):
                cached = c.upload_thumbnail(None, pixels, trim=False)
                if cached:
                    self.textures[req] = cached
                    while sum(k.edge == req.edge for k in self.textures) > (2 if large else 24):
                        del self.textures[next(k for k in self.textures if k.edge == req.edge)]
                else:
                    decoder.failed.add(req)
            elif not decoder.disabled and req not in decoder.failed:
                self.wanted.append(req)
                waiting = True
            if cached is None:
                cached = (self.textures.get(DetailRequest(file.path, file.stamp, 128 if large else 1536))
                          or c.textures.get(file))
        if not cached:
            if large:
                cache = self.app.preview_cache
                loading = waiting or (not file and (self.pending or any(self.requests.values())
                          or cache.local_batch or cache.local_queue or cache.downloads))
                c.label(x+12*s, y+h/2, "Loading preview…" if loading else "Preview unavailable", 12, p.muted, w-20*s)
            return
        _, iw, ih = cached
        factor = min(w/iw, h/ih) * (self.zoom if large else 1)
        dw, dh = iw*factor, ih*factor
        dx = dy = 0
        if large:
            dx, dy = self.pan = tuple(clamp(v, -max(0, d)/2, max(0, d)/2)
                                     for v, d in zip(self.pan, (dw-w, dh-h)))
        previous = c.clip
        c.clip = (x, y, x+w, y+h)
        try:
            c.draw_thumbnail(cached, (x+(w-dw)/2+dx, y+(h-dh)/2+dy, dw, dh))
        finally:
            c.clip = previous

    def draw(self, context):
        c, app, a = self.c, self.app, self.asset
        current = app.by_id.get(self.key)
        if not current or app.asset_catalog(current).root != self.root:
            self.close()
            c.show_material_notice("Asset is no longer in this library")
            return
        if current is not a or self.retry != app.preview_cache.retry_revision:
            self.retry = app.preview_cache.retry_revision
            self.refresh(current)
            a = current
        self.wanted = []
        s, p = c.scale, c.palette
        bx, by, bw, bh = c.bounds
        w = min(bw-14*s, max(480, self.size[0])*s)
        h = min(bh-14*s, max(322, self.size[1])*s)
        x = bx+7*s+(bw-w-14*s)*self.position[0]
        y = by+7*s+(bh-h-14*s)*self.position[1]
        self.bounds = x, y, w, h
        right, top = x+w, y+h
        c.hits.clear()
        c.rect(c.bounds, (0, 0, 0, .66), 9*s)
        c.rect(self.bounds, p.border, 12*s)
        c.rect((x+s, y+s, w-2*s, h-2*s), p.panel, 11*s)
        c.hits.append(((x, top-44*s, w, 44*s), "info_drag", None))
        c.rect((x+14*s, top-30*s, 3*s, 16*s), p.accent, s)
        title = a["name"] + ("   /   Backplates" if self.photos else "")
        c.label(x+25*s, top-28*s, title, 15, p.text, w-157*s)
        c.button((right-39*s, top-35*s, 28*s, 26*s), "×", "info_close")
        c.button((right-102*s, top-35*s, 58*s, 26*s), "Split" if self.focus else "Expand", "info_focus")
        side = 0 if self.focus else min(264*s, max(135*s, w*.40))
        self.view = (x+11*s, y+51*s, w-side-22*s, h-97*s)
        c.hits.append((self.view, "info_pan", None))
        self.picture(self.index, self.view, True)
        if side:
            self.sidebar(right-side, right-11*s, top-46*s, y+51*s)
        else:
            self.list_rect = (0, 0, 0, 0)
        if self.index and self.focus:
            c.label(x+13*s, top-42*s, self.files[self.index-1][1][0], 10, p.muted, w-30*s)
        if self.zoom != 1:
            c.button((x+18*s, y+58*s, 90*s, 25*s), f"{self.zoom:.1f}×   Fit", "info_fit")
        if self.wanted and not c.grid_decoder.pending:
            c.grid_decoder.submit(bpy.app.binary_path, self.wanted[:1 if self.wanted[0].edge > 128 else 2])
            if c.grid_decoder.pending:
                app.background.watch(c.collect_thumbnails, .025)
        self.footer(context, x+11*s, right-28*s, y+11*s)
        c.hits.append(((right-22*s, y, 22*s, 22*s), "info_size", None))
        c.label(right-17*s, y+9*s, "◢", 10, p.muted)
        hit = c.hit_at(c.hover)
        if not c.menu and hit and hit[0] == "info_row" and hit[1]:
            details = self.files[hit[1]-1][1]
            self.tip(details[0], "  ·  ".join(filter(None, details[1:])))
        elif not c.menu and hit and hit[0] == "info_note":
            self.tip(self.note, "")

    def tip(self, title, detail):
        c, s = self.c, self.c.scale
        left, bottom, w, h = self.bounds
        width = min(w-14*s, (max(len(title), len(detail))*7+24)*s, 620*s)
        x = clamp(c.hover[0]-width+20*s, left+6*s, left+w-width-6*s)
        y = c.hover[1]-58*s
        if y < bottom:
            y += 72*s
        c.rect((x, y, width, 47*s), c.card_palette.surface, 6*s)
        c.label(x+10*s, y+28*s, title, 11, c.card_palette.text, width-20*s)
        c.label(x+10*s, y+10*s, detail, 11, c.card_palette.muted, width-20*s)

    def sidebar(self, x, right, top, bottom):
        c, a = self.c, self.asset
        s, p, w = c.scale, c.palette, right-x
        c.label(x+3*s, top-14*s, self.app.LIBRARY_LABELS[a["_source"]]+"   /   "+a["section"].upper(),
                11, p.muted, w-4*s)
        header = "Loading…" if self.pending else self.note
        if not header and self.files:
            header = "   ·   ".join(self.files[max(0, self.index-1)][1][1:3])
        if self.resolution:
            header = self.resolution.upper()+"   "+header
        if self.photos and bpy.context.scene.render.film_transparent:
            header = "Film Transparent hides the backplate"
        c.label(x+3*s, top-33*s, header, 11, p.text, w-5*s)
        if self.note:
            c.hits.append(((x, top-39*s, w, 20*s), "info_note", None))
        start = top-44*s
        step = min(50*s, (start-bottom)/2)
        self.count = max(1, int((start-bottom)/step)-1)
        self.offset = clamp(self.offset, 0, len(self.files)-self.count)
        self.list_rect = (x, bottom, w, top-bottom)
        if start-bottom < step:
            return
        for row, index in enumerate([0]+list(range(1+self.offset, 1+self.offset+self.count))):
            if index > len(self.files):
                break
            y = start-(row+1)*step
            rect = (x, y, w-5*s, step-3*s)
            hover = c.hover and x <= c.hover[0] < right and y <= c.hover[1] < y+step
            active = index == self.index
            c.rect(rect, p.selected if active or hover else p.surface, 5*s)
            c.hits.append((rect, "info_row", index))
            edge = step-11*s
            self.picture(index, (x+4*s, y+4*s, edge, edge))
            if index:
                details = self.files[index-1][1]
                label = details[0] if self.photos else self.labels[index-1]
                sub = details[3] if self.photos else details[1]+"  ·  "+details[0].rsplit(".", 1)[-1].upper()
            else:
                label = "Preview" if a["section"] != "materials" else "Material"
                sub = f"{len(self.files)} "+("photos" if self.photos else "source files")
            compact = step < 43*s
            c.label(x+step, y+(step/2-5*s if compact else 27*s), label, 12,
                    p.selected_text if active or hover else p.text, w-step-11*s)
            if not compact:
                c.label(x+step, y+10*s, sub, 10, p.selected_text if active or hover else p.muted, w-step-11*s)
        if len(self.files) > self.count > 0:
            rail = step*self.count
            self.rail = (start-step, rail, max(10*s, rail*self.count/len(self.files)))
            origin, rail, thumb = self.rail
            pos = self.offset/(len(self.files)-self.count)
            c.rect((right-3*s, origin-thumb-pos*(rail-thumb), 3*s, thumb), p.accent, s)
            c.hits.append(((right-7*s, origin-rail, 8*s, rail), "info_scroll", None))

    def footer(self, context, x, right, y):
        c, a = self.c, self.asset
        s, p = c.scale, c.palette
        fav = self.key in self.app.browser_view.favorites
        c.button((x, y, 31*s, 28*s), "★" if fav else "☆", "info_star", active=fav)
        x += 36*s
        c.button((right-39*s, y, 39*s, 28*s), "…", "info_more")
        right -= 44*s
        if self.photos:
            if self.index:
                w = min(144*s, right-x)
                c.button((right-w, y, w, 28*s), "Apply Backplate", "info_plate", active=True)
            return
        if a["section"] == "materials" and self.index:
            primary = "Insert Image Node"
        else:
            primary = asset_actions.primary(a).label
            if a.get("remote"):
                primary = "Download & "+primary
        width = min(right-x, (24+6.6*len(primary))*s)
        right -= width
        c.button((right, y, width, 28*s), primary, "info_primary", active=True)
        if right-x > 113*s and a["section"] == "materials" and not self.index and not a.get("remote"):
            right -= 109*s
            c.button((right, y, 104*s, 28*s), "Add Material", "info_add")
        if right-x > 105*s and self.folder:
            c.button((x, y, 97*s, 28*s), "Open Folder", "info_folder")
            x += 102*s
        if right-x > 90*s:
            tip = "Double-click a map to insert" if a["section"] == "materials" else "Scroll to zoom  ·  Drag to pan"
            c.label(x+6*s, y+9*s, tip, 11, p.muted, right-x-10*s)

    def more(self, context):
        c, a, app = self.c, self.asset, self.app
        rows = [("Fit Image", self.fit)]
        if self.folder:
            rows.append(("Open Folder", self.open_folder))
        if self.photos:
            rows.append(("Back to HDRI", lambda: c.open_info(a)))
        else:
            rows += c.action_rows(a, self.resolution)
            if a.get("polyhaven_slug"):
                rows.append(("Resolutions…", lambda: c.resolutions(a)))
            if backplate_ui.available(a):
                rows.append(("Backplates…", lambda: c.open_info(a, photos=True)))
            if app.material_preview_job(a, app.asset_catalog(a))[0]:
                rows.append(("Regenerate Material Preview", self.regenerate))
            if a["_source"] == "PBR" and a.get("image") and a["section"] in app.CUSTOM_IMAGE_LABELS:
                def choose(section):
                    bpy.ops.greybrowser.show_under(asset_id=self.key, section=section)
                for key, label in [("AUTO", "Automatic"), *app.CUSTOM_IMAGE_LABELS.items()]:
                    current = a["section"] if "_detected_section" in a else "AUTO"
                    rows.append(("Show under  /  "+label, lambda k=key: choose(k), key == current))
        c.open_menu("Image & Asset", rows)

    def open_folder(self):
        if not self.folder or not self.folder.is_dir():
            self.c.show_material_notice("Files unreachable")
            return
        bpy.ops.wm.path_open(filepath=str(self.folder))

    def regenerate(self):
        path, job = self.app.material_preview_job(self.asset, self.app.asset_catalog(self.asset))
        if path:
            self.generated = path
            self.select(0)
            self.app.preview_cache.failed_local.discard(path)
            self.app.preview_cache.queue_local(path, job)
            self.c.show_material_notice("Generating preview…")

    def apply_photo(self, context):
        engine = backplate_ui.renderer(context.scene)
        if not engine:
            self.c.show_material_notice("Switch the scene to Cycles or Octane to use a backplate")
            return
        name, record, _ = self.photo_rows[self.index-1]
        def apply(replace):
            bpy.ops.greybrowser.download_backplate("EXEC_DEFAULT", slug=self.asset["polyhaven_slug"],
                name=name, digest=record["md5"], url=record["url"], size=str(record["size"]), replace=replace)
        rows = [("Add Backplate", lambda: apply(False))]
        world = context.scene.world
        if world and world.use_nodes:
            try:
                target = backplates.target(world.node_tree, context.scene, engine)
                if backplates.active_photo(target, engine):
                    rows.append(("Replace Current Backplate", lambda: apply(True)))
            except ValueError as exc:
                rows.append((str(exc), None))
        if context.scene.render.film_transparent:
            rows.append(("Film Transparent hides the background", None))
        self.c.open_menu("Photo  ·  "+polyhaven.format_bytes(record["size"]), rows)

    def insert(self):
        path, details = self.files[self.index-1]
        key, resolution, c = self.key, self.resolution, self.c
        uid = asset_actions.texture_target(bpy.context).session_uid

        def add():
            if asset_actions.texture_target(bpy.context).session_uid != uid:
                raise ValueError("The shader tree changed. Select the image again")
            result = bpy.ops.greybrowser.insert_map("EXEC_DEFAULT", True, asset_id=key, filepath=str(path),
                                                    resolution=resolution)
            if "FINISHED" in result:
                c.show_material_notice("Inserted  ·  "+details[0])
            return result
        c.defer(add)

    def remember(self):
        layout = self.app.gpu_browser.saved_layout
        layout.update(info_size=self.size, info_position=self.position)
        self.app.remember_popup(bpy.context.window_manager.greybrowser, bpy.context)

    def move(self, x, y):
        kind, mx, my, bounds, pan = self.drag
        left, bottom, w, h = bounds
        bx, by, bw, bh = self.c.bounds
        s = self.c.scale
        gap = 7*s
        dx, dy = x-mx, y-my
        if kind == "info_scroll":
            top, rail, thumb = self.rail
            fraction = clamp((top-y-thumb/2)/max(1, rail-thumb), 0, 1)
            self.offset = round(fraction*max(0, len(self.files)-self.count))
            return
        if kind == "info_pan":
            self.pan = pan[0]+dx, pan[1]+dy
            return
        if kind == "info_size":
            w = min(bx+bw-left-gap, max(480*s, w+dx))
            nh = min(bottom+h-by-gap, max(322*s, h-dy))
            bottom += h-nh
            h = nh
            self.size = (w/s, h/s)
        else:
            left += dx
            bottom += dy
        self.position = tuple(clamp(pos/room, 0, 1) if room > .1 else .5
                              for pos, room in ((left-bx-gap, bw-w-2*gap), (bottom-by-gap, bh-h-2*gap)))

    def handle(self, context, event, x, y, hit):
        from .gpu_input import inside
        c, a = self.c, self.asset
        if event.type == "MOUSEMOVE":
            if self.drag:
                self.move(x, y)
            return
        if event.value == "RELEASE" and event.type in {"LEFTMOUSE", "MIDDLEMOUSE"} and self.drag:
            if self.drag[0] in {"info_drag", "info_size"}:
                self.remember()
            self.drag = None
            return
        if event.value not in {"PRESS", "DOUBLE_CLICK"}:
            return
        command, value = hit or ("", None)
        if command != "info_row":
            self.last_click = None
        if event.type == "ESC" or (event.type in {"LEFTMOUSE", "RIGHTMOUSE"} and not inside(self.bounds, x, y)):
            self.close()
        elif event.type in {"LEFT_ARROW", "RIGHT_ARROW", "UP_ARROW", "DOWN_ARROW"}:
            step = 1 if event.type in {"RIGHT_ARROW", "DOWN_ARROW"} else -1
            self.select((self.index+step) % (1+len(self.files)))
        elif event.type in {"WHEELUPMOUSE", "WHEELDOWNMOUSE"}:
            step = 1 if event.type == "WHEELUPMOUSE" else -1
            if inside(self.list_rect, x, y):
                self.offset = clamp(self.offset-step, 0, len(self.files)-self.count)
            elif inside(self.view, x, y):
                l, b, w, h = self.view
                zoom = clamp(self.zoom*1.25**step, 1, 16)
                self.pan = tuple(coord+(old-coord)*zoom/self.zoom for old, coord in
                                 zip(self.pan, (x-l-w/2, y-b-h/2)))
                self.zoom = zoom
        elif event.type == "RIGHTMOUSE":
            self.more(context)
        elif event.type == "MIDDLEMOUSE" and command == "info_pan":
            self.drag = command, x, y, self.bounds, self.pan
        elif event.type == "LEFTMOUSE":
            if command in {"info_pan", "info_drag", "info_size", "info_scroll"}:
                self.drag = command, x, y, self.bounds, self.pan
                if command == "info_scroll":
                    self.move(x, y)
            elif command == "info_row":
                self.select(value)
                self.last_click = asset_actions.next_click(self.last_click, value, event,
                                                          context.preferences.inputs.mouse_double_click_time)
                if value and not self.last_click and a["section"] == "materials":
                    self.insert()
            elif command == "info_close":
                self.close()
            elif command == "info_star":
                bpy.ops.greybrowser.toggle_favorite(asset_id=self.key)
            elif command == "info_fit":
                self.fit()
            elif command == "info_focus":
                self.focus = not self.focus
                self.fit()
            elif command == "info_more":
                self.more(context)
            elif command == "info_folder":
                self.open_folder()
            elif command == "info_plate":
                self.apply_photo(context)
            elif command == "info_primary" and self.index and a["section"] == "materials":
                self.insert()
            elif command in {"info_primary", "info_add"}:
                action = asset_actions.ADD if command == "info_add" else asset_actions.primary(a)
                c.do_action(a, action, self.resolution)
