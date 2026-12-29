"""GPU-drawn GreyBrowser overlay and floating browser."""

from collections import OrderedDict
from math import ceil, cos, isfinite, pi, sin
import sys
from time import monotonic

import blf
import bpy
import gpu
import numpy as np
from gpu_extras.batch import batch_for_shader

from . import asset_actions, asset_records, browser_state, polyhaven, polyhaven_browser, window_geometry
from .grid_decode import GridDecoder
from .grid_decode_worker import preview_pixels
from .search_field import SearchField
from .settings_page import SettingsPage
from .theme import BrowserPalette, DEFAULT_LAYOUT, DEFAULT_PALETTE, layout_from, palette_from
from .gpu_input import BrowserInput, handle_event, inside

sessions = {}
saved_layout = {}
FLOATING_SCREEN = "greybrowser_floating_screen"
RESIZE_IDLE = .16
THUMBNAIL_DECODE_BUDGET = .0035
THUMBNAIL_IDLE_DECODE_BUDGET = .010
THUMBNAIL_UPLOAD_BUDGET = .004
QUAD = ((0, 0), (1, 0), (1, 1), (0, 1))
SECTION_LABELS = {"materials": "Materials", "textures": "Textures", "hdris": "HDRIs", "lightmaps": "Light Maps"}


def rounded_points(width, height, radius):
    return [(cx+cos(angle)*radius, cy+sin(angle)*radius)
            for quarter, (cx, cy) in enumerate(((width-radius, radius), (width-radius, height-radius),
                                                (radius, height-radius), (radius, radius)))
            for angle in ((quarter-1+part/4)*pi/2 for part in range(5))]


def clip_polygon(points, bounds):
    left, bottom, right, top = bounds
    for axis, edge, sign in ((0, left, 1), (0, right, -1), (1, bottom, 1), (1, top, -1)):
        if not points:
            break
        clipped = []
        previous = points[-1]
        previous_inside = sign*(previous[axis]-edge) >= 0
        for point in points:
            inside = sign*(point[axis]-edge) >= 0
            if inside != previous_inside:
                ratio = (edge-previous[axis])/(point[axis]-previous[axis])
                crossing = tuple(a+(b-a)*ratio for a, b in zip(previous, point))
                clipped.append(crossing)
            if inside:
                clipped.append(point)
            previous, previous_inside = point, inside
        points = clipped
    return points


if sys.platform == "win32":
    from ctypes import c_int, c_short, windll

    mouse_key_state = windll.user32.GetAsyncKeyState
    mouse_key_state.argtypes = [c_int]
    mouse_key_state.restype = c_short
    VK_LBUTTON, VK_RBUTTON, SM_SWAPBUTTON = 0x01, 0x02, 23

    def primary_mouse_down():
        # Windows owns the resize gesture on the window frame.
        key = VK_RBUTTON if windll.user32.GetSystemMetrics(SM_SWAPBUTTON) else VK_LBUTTON
        return mouse_key_state(key) < 0
else:
    def primary_mouse_down():
        return False


def restore_layout(data):
    saved_layout.clear()
    if not isinstance(data, dict):
        return
    for key in ("position", "size"):
        pair = data.get(key)
        if (isinstance(pair, list) and len(pair) == 2
                and all(type(value) in {int, float} and abs(value) <= 10000 and isfinite(value) for value in pair)):
            if key == "position" and all(0 <= value <= 1 for value in pair):
                saved_layout[key] = pair
            elif key == "size" and all(value >= 200 for value in pair):
                saved_layout[key] = pair
    for key in ("info_size", "info_position"):
        pair = data.get(key)
        limit = (200, 10000) if key == "info_size" else (0, 1)
        if (isinstance(pair, (list, tuple)) and len(pair) == 2 and
                all(type(v) in {int, float} and limit[0] <= v <= limit[1] for v in pair)):
            saved_layout[key] = pair
    if isinstance(data.get("pinned"), bool):
        saved_layout["pinned"] = data["pinned"]
    if window_geometry.valid(data.get("floating")):
        saved_layout["floating"] = data["floating"]


def close_window(window):
    def close():
        windows = bpy.context.window_manager.windows[:]
        if len(windows) > 1 and window in windows:
            with bpy.context.temp_override(window=window):
                bpy.ops.wm.window_close()
        return None

    bpy.app.timers.register(close, persistent=True)


def open_floating(context):
    owner = context.window
    for overlay in list(sessions.values()):
        if overlay.target and owner in (overlay.target[0], overlay.floating_window):
            overlay.close()
            return True

    target = owner, context.area, context.region
    previous_windows = window_geometry.windows()
    canvas = create_floating_canvas(context)
    if not canvas:
        return False
    window, area, region = canvas
    with context.temp_override(window=window, area=area, region=region):
        result = bpy.ops.greybrowser.experimental("INVOKE_DEFAULT")
    if "RUNNING_MODAL" not in result:
        close_window(window)
        return False
    overlay = sessions[window.as_pointer()]
    overlay.target = target
    overlay.floating_window = window
    new_windows = window_geometry.windows() - previous_windows
    overlay.floating_hwnd = next(iter(new_windows)) if len(new_windows) == 1 else None
    window_geometry.restore(overlay.floating_hwnd, saved_layout.get("floating"))
    overlay.redraw()
    bpy.app.timers.register(overlay.check_window, first_interval=.5)
    return True


def create_floating_canvas(context):
    manager = context.window_manager
    existing = set(manager.windows)
    duplicate = bpy.ops.screen.area_dupli
    if not duplicate.poll() or "FINISHED" not in duplicate("INVOKE_DEFAULT"):
        return None
    window = next((window for window in manager.windows if window not in existing), None)
    if not window:
        return None
    if len(window.screen.areas) != 1:
        close_window(window)
        return None
    area = window.screen.areas[0]

    # Give the browser its own canvas without duplicating viewport controls or rendering.
    with context.temp_override(window=window, area=area):
        area.type = "INFO"
        area.spaces.active.show_region_header = False
    region = next((region for region in area.regions if region.type == "WINDOW"), None)
    if not region:
        close_window(window)
        return None

    window.screen[FLOATING_SCREEN] = True
    return window, area, region


@bpy.app.handlers.persistent
def close_restored_windows(_unused=None):
    if not bpy.app.background:
        for window in bpy.context.window_manager.windows:
            if window.screen.get(FLOATING_SCREEN) and window.as_pointer() not in sessions:
                close_window(window)


class Canvas:
    clip = None

    def __init__(self, context):
        self.window = context.window.as_pointer()
        self.area = context.area
        self.area_type = context.area.type
        self.region = context.region
        self.area_id = context.area.as_pointer()
        self.region_id = context.region.as_pointer()
        self.target = None
        self.floating_window = None
        self.bounds = (0, 0, 0, 0)
        self.hits = []
        self.hover = None
        self.search = SearchField()
        self.batches = OrderedDict()
        self.color = None
        self.space_type = type(context.space_data)
        self.handle = self.space_type.draw_handler_add(self.draw, (), "WINDOW", "POST_PIXEL")

    def close(self):
        if self.registry.get(self.window) is self:
            self.registry.pop(self.window)
        if self.handle is not None:
            self.space_type.draw_handler_remove(self.handle, "WINDOW")
            self.handle = None
        self.batches.clear()
        self.redraw()
        if self.floating_window is not None:
            close_window(self.floating_window)
            self.floating_window = None
    def check_window(self):
        if self.floating_window is None:
            return None
        windows = bpy.context.window_manager.windows[:]
        if self.floating_window not in windows:
            self.floating_window = None
            self.close()
            return None
        owner, area, region = self.target
        if (owner not in windows or area not in owner.screen.areas[:]
                or region not in area.regions[:] or area.type != "VIEW_3D"
                or self.area not in self.floating_window.screen.areas[:]
                or self.area.type != self.area_type or self.region not in self.area.regions[:]
                or self.floating_window.scene != owner.scene
                or self.floating_window.view_layer != owner.view_layer):
            self.close()
            return None
        return .5

    def redraw(self):
        try:
            self.region.tag_redraw()
        except ReferenceError:
            pass

    def batch(self, shader, key, vertices):
        if key not in self.batches:
            self.batches[key] = batch_for_shader(shader, "TRI_FAN", vertices())
        batch = self.batches[key]
        self.batches.move_to_end(key)
        if len(self.batches) > 160:
            self.batches.popitem(last=False)
        return batch

    def hit_at(self, point):
        if point is None:
            return None
        return next(((command, value) for rect, command, value in reversed(self.hits) if inside(rect, *point)), None)

    def rect(self, rect, color, radius=0):
        x, y, w, h = rect
        if w <= 0 or h <= 0:
            return
        radius = min(radius, w / 2, h / 2)
        self.color.bind()
        self.color.uniform_float("color", color)
        with gpu.matrix.push_pop():
            gpu.matrix.translate((x, y, 0))
            if clip := self.clip_bounds(rect):
                points = rounded_points(w, h, radius) if radius else [(u*w, v*h) for u, v in QUAD]
                points = clip_polygon(points, clip)
                if len(points) < 3:
                    return
                batch = self.batch(self.color, ("clipped rect", tuple(points)), lambda: {"pos": points})
            elif radius > 0:
                batch = self.batch(self.color, ("rounded", w, h, radius), lambda: {"pos": rounded_points(w, h, radius)})
            else:
                gpu.matrix.scale((w, h, 1))
                batch = self.batch(self.color, ("rect",), lambda: {"pos": QUAD})
            batch.draw(self.color)

    def clip_bounds(self, rect):
        if self.clip is None:
            return None
        x, y, w, h = rect
        left, bottom, right, top = self.clip
        if x < left or y < bottom or x+w > right or y+h > top:
            return left-x, bottom-y, right-x, top-y
        return None

    def label(self, x, y, text, size=12, color=DEFAULT_PALETTE.text, width=None):
        if self.clip is not None:
            left, bottom, right, top = self.clip
            height = size*self.scale
            if x < left or x >= right or y-height*.3 < bottom or y+height > top:
                return
            width = right-x if width is None else min(width, right-x)
        blf.size(0, max(8, round(size * self.scale)))
        if width is not None and blf.dimensions(0, text)[0] > width:
            while text and blf.dimensions(0, text + "…")[0] > width:
                text = text[:-1]
            text += "…"
        blf.color(0, *color)
        blf.position(0, x, y, 0)
        blf.draw(0, text)

    def draw(self):
        context = bpy.context
        if (not context.window or not context.area or not context.region
                or context.window.as_pointer() != self.window or context.area.as_pointer() != self.area_id
                or context.region.as_pointer() != self.region_id):
            return
        browser = sys.modules[__package__]
        if self.color is None:
            self.color = gpu.shader.from_builtin("UNIFORM_COLOR")
        blend = gpu.state.blend_get()
        gpu.state.blend_set("ALPHA")
        try:
            self.draw_panel(context, browser)
        finally:
            gpu.state.blend_set(blend)


class Overlay(BrowserInput, Canvas):
    registry = sessions

    def __init__(self, context):
        super().__init__(context)
        self.origin = None
        from . import preferences, LIBRARY_ROOTS
        prefs = preferences(context)
        self.settings_page = SettingsPage()
        self.settings_open = not (prefs.pbr_folders or any(getattr(prefs, key) for key in LIBRARY_ROOTS.values()))
        self.trim_margins = prefs.trim_margins
        self.theme_editor = None
        self.category_menu = None
        self.rescan_confirmation = False
        self.palette = self.card_palette = DEFAULT_PALETTE
        self.card_layout = DEFAULT_LAYOUT
        self.gradient_shader = None
        self.drag = None
        self.size = saved_layout.get("size")
        self.position = saved_layout.get("position", (.5, .5))
        self.pinned = saved_layout.get("pinned", False)
        self.floating_hwnd = None
        self.material_notice = 0.0
        self.material_message = ""
        self.last_click = None
        self.scroll = self.max_scroll = 0
        self.scroll_dirty = False
        self.scroll_motion_until = 0.0
        self.view = None
        self.matches = None
        self.extent = None
        self.resize_deadline = 0.0
        self.columns = self.rows = 0
        self.card_size = None
        self.grid_offset = 0
        self.preview_keys = OrderedDict()
        self.textures = OrderedDict()
        self.grid_decoder = GridDecoder()
        self.first_grid_asset = 0
        self.prefetch_forward = True
        self.texture_limit = 96
        self.failed_textures = set()
        self.retry_revision = 0
        self.thumbnail_decode_time = 0.0
        self.thumbnail_decode_budget = THUMBNAIL_IDLE_DECODE_BUDGET
        self.thumbnail_upload_time = 0.0
        self.thumbnails_deferred = False
        self.image = None

    def button(self, rect, text, command, value=None, *, active=False, card=False, count=None):
        x, y, w, h = rect
        self.hits.append((rect, command, value))
        over = self.hover is not None and inside(rect, *self.hover)
        if card:
            text_color = self.palette.accent if command == "star" and active else None
            self.draw_card_icon(rect, text, self.card_palette, active=active or over, text_color=text_color)
            return
        palette = self.palette
        self.rect(rect, palette.selected if active or over else palette.surface, 6*self.scale)
        color = palette.selected_text if active or over else palette.text
        if count is not None:
            s = self.scale
            number = str(count)
            blf.size(0, max(8, round(11*s)))
            digits = blf.dimensions(0, number)[0]
            self.label(x+w-digits-9*s, y+(h-9*s)/2, number, 11, color)
            w -= digits+9*s
        self.label(x+9*self.scale, y+(h-9*self.scale)/2, text, 11, color, w-16*self.scale)

    def draw_card_icon(self, rect, text, palette, *, active=False, text_color=None):
        x, y, w, h = rect
        s = self.scale
        background = palette.card_icon
        if active:
            background = tuple(.45*base+.55*selected for base, selected in zip(background, palette.selected))
        self.rect(rect, background, 6*s)
        blf.size(0, max(8, round(11*s)))
        text_width = blf.dimensions(0, text)[0]
        if text_color is None:
            text_color = palette.selected_text if active else palette.text
        self.label(x+(w-text_width)/2, y+(h-9*s)/2, text, 11, text_color)

    def gradient(self, rect, colors):
        x, y, w, h = rect
        if self.gradient_shader is None:
            self.gradient_shader = gpu.shader.from_builtin("SMOOTH_COLOR")
        shader = self.gradient_shader
        shader.bind()
        batch_for_shader(shader, "TRI_FAN", {
            "pos": tuple((x+u*w, y+v*h) for u, v in QUAD), "color": colors,
        }).draw(shader)

    def draw_search(self, rect, text, placeholder="Search assets", *, field=None, command="search", clear=False):
        x, y, w, h = rect
        s = self.scale
        field = self.search if field is None else field
        self.hits.append((rect, command, None))
        self.rect(rect, self.palette.accent if field.focused else self.palette.surface, 6*s)
        if field.focused:
            self.rect((x+s, y+s, w-2*s, h-2*s), self.palette.panel, 5*s)
        field.font = max(8, round(11*s))
        field.text_x = x+10*s
        available = max(1, w-20*s)
        if clear and text and w >= 44*s:
            button = (x+w-24*s, y+4*s, 20*s, h-8*s)
            self.hits.append((button, "clear_search", None))
            over = self.hover is not None and inside(button, *self.hover)
            if over:
                self.rect(button, self.palette.hover, 4*s)
            center = button[0]+button[2]/2
            self.label(center-field.width("×")/2, y+(h-9*s)/2, "×", 11,
                       self.palette.text if over else self.palette.muted)
            available = max(1, available-17*s)
        if not field.focused:
            self.label(field.text_x, y+(h-9*s)/2, text or placeholder, 11,
                       self.palette.text if text else self.palette.muted, available)
            return
        first, last = field.selection(text)
        caret = field.width(text[:field.caret])
        field.offset = min(caret, max(field.offset, caret-available))
        text_left = field.text_x-field.offset
        start = max(field.text_x, text_left+field.width(text[:first]))
        end = min(field.text_x+available, text_left+field.width(text[:last]))
        if end > start:
            self.rect((start, y+5*s, end-start, h-10*s), (*self.palette.selected[:3], .48), 2*s)
        blf.clipping(0, field.text_x, y, field.text_x+available, y+h)
        blf.enable(0, blf.CLIPPING)
        try:
            self.label(text_left, y+(h-9*s)/2, text or placeholder, 11, self.palette.text if text else self.palette.muted)
        finally:
            blf.disable(0, blf.CLIPPING)
        self.rect((text_left+caret, y+7*s, max(1, s), h-14*s), self.palette.text)

    def close(self):
        self.remember_floating_geometry()
        self.dismiss_menu()
        if self.inspector:
            self.inspector.close()
        super().close()
        self.theme_editor = None
        self.textures.clear()
        self.grid_decoder.close()
        self.preview_keys.clear()
        browser = sys.modules[__package__]
        browser.background.stop_watching(self.finish_resize)
        browser.background.stop_watching(self.clear_material_notice)
        browser.background.stop_watching(self.redraw)
        browser.background.stop_watching(self.collect_thumbnails)
        browser.browser_closed()

    def remember_floating_geometry(self):
        geometry = window_geometry.capture(self.floating_hwnd)
        if window_geometry.valid(geometry) and geometry != saved_layout.get("floating"):
            from . import remember_popup

            saved_layout["floating"] = geometry
            context = bpy.context
            remember_popup(context.window_manager.greybrowser, context)

    def check_window(self):
        interval = super().check_window()
        if interval is not None and not primary_mouse_down():
            self.remember_floating_geometry()
        return interval

    def show_material_notice(self, message):
        if self.handle is not None:
            self.material_message = message
            self.material_notice = monotonic()+6.0
            sys.modules[__package__].background.watch(self.clear_material_notice, 6.0)
            self.redraw()

    def queue_action(self, context, browser, asset, mode=None, projection="", resolution=""):
        self.material_notice = 0.0
        options = dict(projection=projection, resolution=resolution, on_failure=self.show_material_notice)
        if self.target:
            if self.check_window() is None:
                return
            window, area, region = self.target
            with context.temp_override(window=window, area=area, region=region):
                browser.queue_primary_action(context, asset, mode, **options)
        else:
            browser.queue_primary_action(context, asset, mode, **options)

    def update_extent(self, browser, width, height):
        extent = (width, height)
        if self.extent is not None and extent != self.extent:
            self.resize_deadline = monotonic()+RESIZE_IDLE
            browser.background.watch(self.finish_resize, RESIZE_IDLE)
        self.extent = extent

    def finish_resize(self):
        remaining = self.resize_deadline-monotonic()
        if remaining > 0:
            return remaining
        if (self.drag and self.drag[0] == "resize") or (self.floating_window and primary_mouse_down()):
            return .05
        self.resize_deadline = 0.0
        self.redraw()
        return None

    def clear_material_notice(self):
        remaining = self.material_notice-monotonic()
        if remaining > 0:
            return remaining
        self.material_notice = 0.0
        self.redraw()
        return None

    def fitted_bounds(self):
        if self.target:
            return (0, 0, self.region.width, self.region.height)
        margin = 12*self.scale
        preferred_width, preferred_height = self.size or (1030, 760)
        width = min(self.region.width-2*margin, preferred_width*self.scale)
        height = min(self.region.height-2*margin, preferred_height*self.scale)
        free_x = max(0, self.region.width-width-2*margin)
        free_y = max(0, self.region.height-height-2*margin)
        origin = self.origin or (margin+free_x*self.position[0], margin+free_y*self.position[1])
        return (max(margin, min(origin[0], margin+free_x)),
                max(margin, min(origin[1], margin+free_y)), width, height)

    def remember_layout(self, context, browser):
        x, y, width, height = self.fitted_bounds()
        margin = 12*self.scale
        free_x = self.region.width-width-2*margin
        free_y = self.region.height-height-2*margin
        ax = (x-margin)/free_x if free_x > 0 else self.position[0]
        ay = (y-margin)/free_y if free_y > 0 else self.position[1]
        self.position = (max(0, min(1, ax)), max(0, min(1, ay)))
        saved_layout.update(position=list(self.position), size=list(self.size or (1030, 760)), pinned=self.pinned)
        browser.remember_popup(context.window_manager.greybrowser, context)

    def draw_download(self, left, right, top):
        download = polyhaven_browser.poly_download
        s = self.scale
        if download is None:
            return top
        received, total, rate = download.progress.snapshot()
        fraction = min(1.0, received / total) if total else 0
        width = right-left-77*s
        bottom = top-33*s
        self.rect((left, bottom, width, 27*s), self.palette.surface, 5*s)
        if fraction:
            self.rect((left, bottom, width*fraction, 27*s), self.palette.selected, 5*s)
        progress = polyhaven_browser.poly_status or "Preparing download…"
        if total and not download.cancelled.is_set():
            progress = f"{fraction:.0%} · {polyhaven.format_bytes(rate)}/s · {progress}"
        self.label(left+9*s, bottom+9*s, progress, 11, self.palette.selected_text if fraction > .6 else self.palette.text, width=width-18*s)
        self.button((right-71*s, bottom, 71*s, 27*s), "Cancel", "cancel_download")
        return bottom-8*s

    def artwork(self, browser, asset, rect, radius=0):
        asset_key = asset["_key"]
        interacting = self.resize_deadline or (self.drag and self.drag[0] == "move")
        if interacting:
            key = self.preview_keys.get(asset_key)
        else:
            try:
                key = browser.asset_preview_ref(asset, grid=True)
            except (OSError, ValueError):
                return
        if key is None or key in self.failed_textures:
            return
        cached = self.textures.get(key)
        if cached is None:
            if interacting:
                return
            prepared = self.grid_decoder.ready.get(key)
            spent = self.thumbnail_upload_time if prepared else self.thumbnail_decode_time
            budget = THUMBNAIL_UPLOAD_BUDGET if prepared else self.thumbnail_decode_budget
            if spent >= budget:
                self.thumbnails_deferred = True
                return
            started = monotonic()
            if prepared:
                del self.grid_decoder.ready[key]
                preview = None
            else:
                preview = browser.preview_cache.icon(key)
            cached = self.upload_thumbnail(preview, prepared)
            if prepared:
                self.thumbnail_upload_time += monotonic() - started
            else:
                self.thumbnail_decode_time += monotonic() - started
            if cached is None:
                if preview is not None and len(self.failed_textures) < 96:
                    self.failed_textures.add(key)
                return
            self.textures[key] = cached
        self.preview_keys[asset_key] = key
        self.preview_keys.move_to_end(asset_key)
        if len(self.preview_keys) > 2*self.texture_limit:
            self.preview_keys.popitem(last=False)
        self.textures.move_to_end(key)
        while len(self.textures) > self.texture_limit:
            self.textures.popitem(last=False)
        self.draw_thumbnail(cached, rect, radius)

    def draw_thumbnail(self, cached, rect, radius=0):
        texture, width, height = cached
        x, y, w, h = rect
        scale = max(w/width, h/height)
        u = round(max(0.0, (1-w/(width*scale))/2), 4)
        v = round(max(0.0, (1-h/(height*scale))/2), 4)
        if self.image is None:
            self.image = gpu.shader.from_builtin("IMAGE")
        self.image.bind()
        self.image.uniform_sampler("image", texture)
        gpu.state.blend_set("ALPHA_PREMULT")
        try:
            radius = min(radius, w/2, h/2)
            clip = self.clip_bounds(rect)
            def geometry():
                points = [(a/w, b/h) for a, b in rounded_points(w, h, radius)] if radius else QUAD
                if clip:
                    left, bottom, right, top = clip
                    points = clip_polygon(points, (left/w, bottom/h, right/w, top/h))
                return {"pos": points, "texCoord": tuple((u+a*(1-2*u), v+b*(1-2*v)) for a, b in points)}
            shape = (w, h, radius) if radius else ()
            if clip:
                clipped = geometry()
                if len(clipped["pos"]) < 3:
                    return
                batch = self.batch(self.image, ("clipped image", u, v, tuple(clipped["pos"])), lambda: clipped)
            else:
                batch = self.batch(self.image, ("image", u, v, shape), geometry)
            with gpu.matrix.push_pop():
                gpu.matrix.translate((x, y, 0))
                gpu.matrix.scale((w, h, 1))
                batch.draw(self.image)
        finally:
            gpu.state.blend_set("ALPHA")

    def upload_thumbnail(self, preview, prepared, *, trim=True):
        if preview is None and prepared is None:
            return None
        try:
            if prepared:
                width, height, stored = prepared
                pixels = np.frombuffer(stored, dtype=np.uint8).reshape(height, width, 4)
            else:
                pixels = preview_pixels(preview)
                if pixels is None:
                    return None
            if trim and self.trim_margins:
                mask = pixels[:, :, 3] > 4
                yy = np.flatnonzero(mask.any(axis=1))
                xx = np.flatnonzero(mask.any(axis=0))
                if len(xx) and len(yy):
                    margin = min(xx[0], yy[0], pixels.shape[1]-1-xx[-1], pixels.shape[0]-1-yy[-1])
                    if margin > 0:
                        pixels = pixels[margin:-margin, margin:-margin]
            pixels = np.multiply(pixels, np.float32(1/255), dtype=np.float32)
            height, width = pixels.shape[:2]
            data = gpu.types.Buffer("FLOAT", pixels.size, pixels.ravel())
            texture = gpu.types.GPUTexture((width, height), format="RGBA8", data=data)
        except (RuntimeError, ValueError):
            return None
        return texture, width, height

    def collect_thumbnails(self):
        if self.grid_decoder.collect() or self.grid_decoder.disabled:
            self.redraw()
        return .008 if self.grid_decoder.pending else None

    def prefetch_grid(self, browser, matches, columns, start, end, reset):
        if reset or self.first_grid_asset != start:
            self.prefetch_forward = reset or start > self.first_grid_asset
        self.first_grid_asset = start
        decoder = self.grid_decoder
        if self.inspector or decoder.disabled or decoder.pending or self.resize_deadline or self.drag:
            return
        if self.prefetch_forward:
            nearby = matches[end:end+columns*4]
        else:
            nearby = reversed(matches[max(0, start-columns*4):start])
        files = []
        for asset in nearby:
            try:
                file = browser.asset_preview_ref(asset, grid=True)
            except (OSError, ValueError):
                continue
            if file and file not in self.textures and file not in self.failed_textures:
                files.append(file)
        decoder.submit(bpy.app.binary_path, files)
        if decoder.pending:
            browser.background.watch(self.collect_thumbnails, .008)

    def draw_panel(self, context, browser):
        hover = self.hover
        if self.menu or self.inspector:
            self.hover = None
        try:
            self.draw_browser(context, browser)
        finally:
            self.hover = hover
        if not self.bounds[2]:
            return
        if self.inspector:
            if self.menu:
                self.hover = None
            try:
                self.inspector.draw(context)
            finally:
                self.hover = hover
        if self.menu:
            self.menu.draw(self)
        if self.material_notice > monotonic():
            x, y, w, h = self.bounds
            s = self.scale
            width = min(w-24*s, 600*s)
            self.rect((x+12*s, y+52*s, width, 29*s), self.palette.surface, 5*s)
            self.label(x+21*s, y+62*s, self.material_message, 11, self.palette.text, width-18*s)

    def draw_browser(self, context, browser):
        cache = browser.preview_cache
        if self.retry_revision != cache.retry_revision:
            self.retry_revision = cache.retry_revision
            for file in self.failed_textures:
                cache.invalidate_icon(file)
            self.failed_textures.clear()
            self.grid_decoder.failed.clear()
            if self.grid_decoder.disabled:
                self.grid_decoder = GridDecoder()
        state = context.window_manager.greybrowser
        prefs = browser.preferences(context)
        themes = context.preferences.themes
        if prefs.browser_style == "BLENDER" and themes:
            self.palette = BrowserPalette.from_theme(themes[0].user_interface)
            self.card_palette = DEFAULT_PALETTE
        else:
            self.palette = self.card_palette = palette_from(prefs.theme_colors)
        self.card_layout = layout_from(prefs.theme_colors)
        if self.trim_margins != prefs.trim_margins:
            self.textures.clear()
            self.trim_margins = prefs.trim_margins
        if self.theme_editor is not None:
            self.palette = DEFAULT_PALETTE
        s = self.scale = context.preferences.system.ui_scale
        x, y, width, height = self.fitted_bounds()
        self.update_extent(browser, width, height)
        if self.target:
            self.rect((0, 0, width, height), self.palette.panel[:3]+(1,))
        if width < 285*s or height < 215*s:
            self.bounds = (0, 0, 0, 0)
            self.hits.clear()
            return
        top = y+height
        self.bounds = (x, y, width, height)
        self.hits.clear()
        if not self.target:
            self.rect((x-4*s, y-7*s, width+8*s, height+8*s), (0, 0, 0, .35), 16*s)
            self.rect(self.bounds, self.palette.border, 14*s)
            self.rect((x+s, y+s, width-2*s, height-2*s), self.palette.panel, 13*s)

        left, right = x+16*s, x+width-16*s
        if not self.target:
            self.hits.append(((x, top-50*s, width, 50*s), "drag", None))
        title_x = left
        if self.settings_open:
            command = "theme_cancel" if self.theme_editor is not None else "settings"
            self.button((left, top-39*s, 28*s, 26*s), "←", command)
            title_x += 35*s
        self.rect((title_x, top-33*s, 4*s, 17*s), self.palette.accent, 2*s)
        title = "Theme Editor" if self.theme_editor is not None else "Browser Settings" if self.settings_open else "GreyBrowser"
        self.label(title_x+13*s, top-32*s, title,
                   19, self.palette.text)
        self.button((right-28*s, top-39*s, 28*s, 26*s), "×", "close")
        if self.theme_editor is not None:
            self.theme_editor.draw(self, left, right, top, y)
            self.draw_resize_grip(x, y, width)
            return
        if self.settings_open:
            self.settings_page.draw(self, context, prefs, left, right, top)
            self.draw_resize_grip(x, y, width)
            return
        if not self.target:
            self.button((right-100*s, top-39*s, 64*s, 26*s), "Pinned" if self.pinned else "Pin", "pin", active=self.pinned)
        if context.object and width >= 480*s:
            self.button((right-(166 if self.target else 238)*s, top-39*s, 130*s, 26*s), "GreyBrowser Controls", "mapping")

        field_y = top-83*s
        lib_width = min(165*s, width*.29)
        category_width = min(162*s, width*.28)
        self.button((left, field_y, lib_width, 31*s), browser.LIBRARY_LABELS[state.source]+"  ▾", "libraries")
        search_x = left+lib_width+7*s
        self.draw_search((search_x, field_y, right-search_x-113*s, 31*s), state.search, clear=True)
        self.button((right-106*s, field_y, 32*s, 31*s), "↻", "rescan")
        self.button((right-69*s, field_y, 32*s, 31*s), "⚙", "settings")
        self.button((right-32*s, field_y, 32*s, 31*s), "…", "tools")
        tabs_y = field_y-36*s
        _, members = browser.catalog_search.section(state.section)
        category = asset_records.category_path(state.category, members)
        self.button((left, tabs_y, category_width, 28*s), (category[-1] if category else "All Categories")+"  ▾", "categories")
        tab_x = left+category_width+7*s
        sections = browser.available_sections(context)
        show_local = state.source == "POLYHAVEN" and polyhaven_browser.poly_enabled(context)
        local_width = 56*s if show_local else 0
        tab_width = min(108*s, max(20*s, (right-tab_x-32*s-local_width)/max(1, len(sections))-4*s))
        for section in sections:
            self.button((tab_x, tabs_y, tab_width, 28*s), SECTION_LABELS[section], "section", section,
                        active=section == state.section)
            tab_x += tab_width+4*s
        self.button((right-28*s, tabs_y, 28*s, 28*s), "★" if state.favorites_only else "☆",
                    "favorites", active=state.favorites_only)
        if show_local:
            self.button((right-84*s, tabs_y, 51*s, 28*s), "Local", "local", active=state.poly_local_only)

        grid_top = self.draw_download(left, right, tabs_y-11*s)
        chips = browser.search_chips(state)
        if chips:
            chip_x = left
            for token, label in chips:
                chip_width = min(120*s, (25+7*len(label))*s)
                if chip_x+chip_width > right-32*s:
                    self.button((chip_x, grid_top-23*s, 31*s, 23*s), "…", "more_chips")
                    break
                self.button((chip_x, grid_top-23*s, chip_width, 23*s), label+" ×", "chip", token, active=True)
                chip_x += chip_width+5*s
            grid_top -= 30*s

        grid_top, grid_bottom = round(grid_top), round(y+53*s)
        grid_height = max(0, grid_top-grid_bottom)
        grid_width = right-left-12*s
        gap = self.card_layout.gap
        target = max(96, state.icon_size+26)*s
        resizing = bool(self.resize_deadline and self.card_size)
        columns = max(1, int((grid_width+gap)/(target+gap)))
        if resizing:
            columns = self.columns
        card_width = (grid_width-gap*(columns-1))/columns
        caption = round(self.card_layout.caption_height(state.source == "ALL")*s)
        card_height = min(round(card_width)+caption, grid_height)
        if resizing:
            card_width, card_height = self.card_size
        stride = card_height+gap
        matches = browser.matches_current_view(context)
        if card_height < 44*s:
            grid_height = 0
        if resizing:
            grid_height = min(grid_height, max(0, self.rows*stride-gap))
        view = browser_state.view_key(state)
        view_changed = self.view != view or self.matches is not matches
        if view_changed:
            self.scroll = browser_state.anchor_index(state, matches)//columns
            self.scroll_dirty = False
            self.last_click = None
            self.view = view
            self.matches = matches
        elif self.columns and columns != self.columns:
            self.scroll = self.scroll*self.columns//columns
        self.columns = columns
        if not resizing:
            self.rows = ceil(grid_height/stride)
            self.card_size = card_width, card_height
        content_height = ceil(len(matches)/columns)*stride-gap
        overflow = max(0, content_height-grid_height) if grid_height else 0
        if resizing and not view_changed:
            offset = self.grid_offset
        else:
            self.max_scroll = ceil(overflow/stride)
            self.scroll = min(self.max_scroll, self.scroll)
            offset = self.grid_offset = min(self.scroll*stride, overflow)
        first_row, end_row = offset//stride, ceil((offset+grid_height)/stride)
        start = first_row*columns
        visible = matches[start:end_row*columns] if grid_height else ()
        if visible and self.scroll_dirty and not self.resize_deadline and not browser.browser_view.loading:
            anchor = min(len(matches)-1, self.scroll*columns)
            browser.remember_grid_position(state, context, matches[anchor]["_key"], anchor)
            self.scroll_dirty = False
        if visible:
            clip = (round(left), grid_top-grid_height, round(left+grid_width), grid_top)
            self.draw_grid(browser, state, visible, columns, left, clip,
                           offset-first_row*stride, card_width, card_height, caption, gap)
            self.prefetch_grid(browser, matches, columns, start, end_row*columns, view_changed)

        if not matches:
            self.label(left+8*s, grid_top-36*s, browser.status or "No matching assets", 13, self.palette.muted)
        if self.max_scroll and grid_height and content_height > 0:
            rail = grid_top-grid_bottom
            self.rect((right-4*s, grid_bottom, 4*s, rail), self.palette.surface, 2*s)
            thumb = min(rail, max(18*s, rail*grid_height/content_height))
            travelled = (rail-thumb)*self.scroll/self.max_scroll
            self.rect((right-4*s, grid_top-thumb-travelled, 4*s, thumb), self.palette.accent, 2*s)
            self.hits.append(((right-10*s, grid_bottom, 15*s, rail), "scrollbar", (grid_top, rail, thumb)))
        selected = browser_state.selected_asset(state, matches, browser.by_id)
        self.draw_footer(context, browser, selected, len(matches), left, right, y)
        self.draw_resize_grip(x, y, width)
        if self.rescan_confirmation:
            self.draw_rescan_confirmation()
            return
        if self.category_menu:
            if self.category_menu.valid(state, members):
                self.category_menu.draw(self, category, left, tabs_y-3*s, y+5*s)
                return
            self.category_menu = None
        hit = self.hit_at(self.hover)
        if not (self.menu or self.inspector) and hit and hit[0] == "star":
            label = "Remove from Favorites" if hit[1] in browser.browser_view.favorites else "Add to Favorites"
            self.draw_card_hint(label)

    def draw_card_hint(self, label):
        x, y = self.hover
        left, bottom, width, _ = self.bounds
        s = self.scale
        blf.size(0, max(8, round(11*s)))
        hint_width = blf.dimensions(0, label)[0] + 16*s
        x = min(x+10*s, left+width-hint_width-6*s)
        y = max(y-32*s, bottom+6*s)
        self.rect((x, y, hint_width, 22*s), self.card_palette.surface, 5*s)
        self.label(x+8*s, y+7*s, label, 11, self.card_palette.text)

    def draw_resize_grip(self, x, y, width):
        if not self.target:
            s = self.scale
            grip = (x+width-24*s, y+3*s, 20*s, 18*s)
            self.hits.append((grip, "resize", None))
            self.label(grip[0]+3*s, grip[1]+4*s, "◢", 10, self.palette.muted)

    def draw_rescan_confirmation(self):
        x, y, width, height = self.bounds
        s = self.scale
        self.hits.clear()
        self.rect(self.bounds, (0, 0, 0, .45), 13*s)
        w, h = min(width-24*s, 260*s), 104*s
        left, bottom = x+(width-w)/2, y+(height-h)/2
        self.rect((left, bottom, w, h), self.palette.border, 9*s)
        self.rect((left+s, bottom+s, w-2*s, h-2*s), (*self.palette.panel[:3], 1), 8*s)
        self.label(left+14*s, bottom+72*s, "Rescan library?", 15, self.palette.text)
        self.button((left+w-146*s, bottom+12*s, 64*s, 27*s), "No", "rescan_no")
        self.button((left+w-76*s, bottom+12*s, 64*s, 27*s), "Yes", "rescan_yes", active=True)

    def draw_grid(self, browser, state, visible, columns, left, clip,
                  offset, card_width, card_height, caption, gap):
        self.thumbnail_decode_time = 0.0
        self.thumbnail_decode_budget = (THUMBNAIL_DECODE_BUDGET if monotonic() < self.scroll_motion_until
                                        else THUMBNAIL_IDLE_DECODE_BUDGET)
        self.thumbnail_upload_time = 0.0
        self.thumbnails_deferred = False
        # A large grid needs enough slots to finish loading every visible card.
        self.texture_limit = max(96, len(visible))
        clip_left, bottom, right, top = clip
        first_hit = len(self.hits)
        previous_clip, self.clip = self.clip, clip
        try:
            for index, asset in enumerate(visible):
                row, col = divmod(index, columns)
                card_top = top+offset-row*(card_height+gap)
                card_y = card_top-card_height
                if card_top <= bottom or card_y >= top:
                    continue
                card_x = round(left+col*(card_width+gap))
                if card_x >= right:
                    continue
                card_right = round(left+(col+1)*(card_width+gap))-gap
                self.draw_card(browser, state, asset, (card_x, card_y, card_right-card_x, card_height), caption)
        finally:
            self.clip = previous_clip
        if self.thumbnails_deferred:
            browser.background.watch(self.redraw, .008)
        for index in range(len(self.hits)-1, first_hit-1, -1):
            (x, y, w, h), command, value = self.hits[index]
            start, end = max(x, clip_left), min(x+w, right)
            low, high = max(y, bottom), min(y+h, top)
            if high <= low or end <= start:
                del self.hits[index]
            elif (start, low, end, high) != (x, y, x+w, y+h):
                self.hits[index] = ((start, low, end-start, high-low), command, value)

    def draw_footer(self, context, browser, asset, count, left, right, bottom):
        s = self.scale
        self.rect((left, bottom+44*s, right-left, s), self.palette.border)
        if asset is None:
            self.label(left, bottom+18*s, f"{count:,} assets", 12, self.palette.muted)
            return
        renderer = browser.material_renderer(context) if asset["section"] == "textures" else "CYCLES"
        actions = asset_actions.footer(asset, renderer, context=context)
        if not (asset.get("remote") or browser.asset_catalog(asset).reachable):
            self.label(left, bottom+18*s, "Files Unreachable", 12, self.palette.muted)
            return
        compact = right-left < 650*s
        labels = {"ADD": "Add", "PASTE": "Paste"} if compact else {}
        buttons = [(labels.get(action.mode, action.label), "asset_action", (asset["_key"], action.mode))
                   for action in actions]
        online = bool(asset.get("online") and polyhaven_browser.poly_enabled(context))
        has_variants = bool(asset.get("polyhaven_slug") and (asset.get("local_variants") or online))
        if has_variants:
            buttons.append(("Sizes…" if compact else "Download…" if online else "Resolutions…",
                            "download", asset["_key"]))
        cursor = right-26*s
        if sum((28+6.3*len(label))*s for label, _, _ in buttons) > cursor-left:
            buttons = [("Actions…", "actions_menu", asset["_key"])]
            if has_variants:
                buttons.append(("Sizes…", "download", asset["_key"]))
        for label, command, value in reversed(buttons):
            width = (23 + 6.3*len(label))*s
            cursor -= width
            self.button((cursor, bottom+10*s, width, 27*s), label, command, value,
                        active=command == "asset_action" and value[1] == "APPLY")
            cursor -= 5*s
        if cursor-left > 40*s:
            self.label(left, bottom+18*s, asset["name"], 12, self.palette.muted, width=cursor-left)

    def draw_card(self, browser, state, asset, rect, caption):
        x, y, w, h = rect
        s = self.scale
        key = asset["_key"]
        active = key == state.selected
        over = self.hover is not None and inside(rect, *self.hover)
        self.hits.append((rect, "card", key))
        palette = self.card_palette
        layout = self.card_layout
        thumb, radius = self.card_background(rect, caption, palette, layout, active, over)
        if thumb[2] > 0 and thumb[3] > 0:
            self.artwork(browser, asset, thumb, radius)
        source = browser.LIBRARY_LABELS[asset["_source"]] if state.source == "ALL" else ""
        self.card_caption(rect, caption, asset["name"], source, palette, layout, active)
        if h > 58*s:
            self.button((x+w-31*s, y+h-29*s, 24*s, 21*s), "i", "info", key, card=True)
            starred = key in browser.browser_view.favorites
            if active or starred or over:
                self.button((x+8*s, y+h-29*s, 24*s, 21*s), "★" if starred else "☆",
                            "star", key, active=starred, card=True)

    def card_background(self, rect, caption, palette, layout, active, over):
        x, y, w, h = rect
        pad, radius = layout.padding, layout.radius
        color = palette.selected if active else palette.hover if over else palette.surface
        self.rect(rect, palette.surface, radius)
        # Preserve the tight default caption and keep rounded corners when requested.
        self.rect((x, y, w, min(h, caption)), color, radius)
        thumb = (x+pad, y+caption+pad, w-2*pad, h-caption-2*pad)
        thumb_radius = max(0, radius-pad)
        return thumb, thumb_radius

    def card_caption(self, rect, caption, title, source, palette, layout, active):
        x, y, w, _ = rect
        s = self.scale
        if active:
            inset = min(layout.radius/2, w/4)
            self.rect((x+inset, y, w-2*inset, max(1, round(2*s))), palette.accent)
        if source and layout.show_library:
            self.label(x+8*s, y+7*s, source, 10, palette.muted, width=w-16*s)
        color = palette.selected_text if active else palette.text
        self.label(x+8*s, y+caption-(layout.caption_size+4)*s, title, layout.caption_size, color, w-16*s)


@bpy.app.handlers.persistent
def close_all(_unused=None):
    for overlay in list(sessions.values()):
        overlay.close()


class GREYBROWSER_OT_GPU(bpy.types.Operator):
    # Keep existing user keymaps working.
    bl_idname = "greybrowser.experimental"
    bl_label = "GreyBrowser GPU"
    bl_options = {"INTERNAL"}

    @classmethod
    def poll(cls, context):
        return bool(context.area and context.region and (
            context.area.type in {"VIEW_3D", "NODE_EDITOR"} or
            (context.area.type == "INFO" and context.screen.get(FLOATING_SCREEN))))

    def invoke(self, context, event):
        from . import auto_rescan_changed, preferences

        key = context.window.as_pointer()
        if existing := sessions.get(key):
            existing.close()
            return {"FINISHED"}
        self.overlay = sessions[key] = Overlay(context)
        context.window_manager.modal_handler_add(self)
        self.overlay.redraw()
        auto_rescan_changed(preferences(context), context)
        return {"RUNNING_MODAL"}

    def cancel(self, _context):
        self.overlay.close()

    def modal(self, context, event):
        return handle_event(self.overlay, context, event)
