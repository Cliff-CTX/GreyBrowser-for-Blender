"""GPU-drawn GreyBrowser overlay and floating browser."""

from collections import OrderedDict
from math import ceil, cos, isfinite, pi, sin
import sys
from time import monotonic

import blf
import bpy
import gpu
import numpy as np
from bpy.props import StringProperty
from gpu_extras.batch import batch_for_shader

from . import asset_actions, asset_records, browser_state, polyhaven, polyhaven_browser, window_geometry
from .grid_decode import GridDecoder
from .grid_decode_worker import preview_pixels
from .search_field import SearchField
from .theme import BrowserPalette, DEFAULT_LAYOUT, DEFAULT_PALETTE, THEME_LABEL, layout_from, palette_from, save_theme
from .theme_editor import ThemeEditor

sessions = {}
saved_layout = {}
FLOATING_SCREEN = "greybrowser_floating_screen"
RESIZE_IDLE = .16
THUMBNAIL_DECODE_BUDGET = .0035
THUMBNAIL_IDLE_DECODE_BUDGET = .010
THUMBNAIL_UPLOAD_BUDGET = .004
QUAD = ((0, 0), (1, 0), (1, 1), (0, 1))
SECTION_LABELS = {"materials": "Materials", "textures": "Textures", "hdris": "HDRIs", "lightmaps": "Light Maps"}


def inside(rect, x, y):
    left, bottom, width, height = rect
    return left <= x < left + width and bottom <= y < bottom + height


def rounded_points(width, height, radius):
    return [(cx+cos(angle)*radius, cy+sin(angle)*radius)
            for quarter, (cx, cy) in enumerate(((width-radius, radius), (width-radius, height-radius),
                                                (radius, height-radius), (radius, radius)))
            for angle in ((quarter-1+part/4)*pi/2 for part in range(5))]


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
            if radius > 0:
                batch = self.batch(self.color, ("rounded", w, h, radius), lambda: {"pos": rounded_points(w, h, radius)})
            else:
                gpu.matrix.scale((w, h, 1))
                batch = self.batch(self.color, ("rect",), lambda: {"pos": QUAD})
            batch.draw(self.color)

    def label(self, x, y, text, size=12, color=DEFAULT_PALETTE.text, width=None):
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


class Overlay(Canvas):
    registry = sessions

    def __init__(self, context):
        super().__init__(context)
        self.origin = None
        self.settings_open = False
        self.theme_editor = None
        self.rescan_confirmation = False
        self.palette = self.card_palette = DEFAULT_PALETTE
        self.card_layout = DEFAULT_LAYOUT
        self.gradient_shader = None
        self.drag = None
        self.size = saved_layout.get("size")
        self.position = saved_layout.get("position", (.5, .5))
        self.pinned = saved_layout.get("pinned", False)
        self.floating_hwnd = None
        self.download_was_active = False
        self.download_notice = None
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
        self.thumbnail_decode_time = 0.0
        self.thumbnail_decode_budget = THUMBNAIL_IDLE_DECODE_BUDGET
        self.thumbnail_upload_time = 0.0
        self.thumbnails_deferred = False
        self.image = None

    def button(self, rect, text, command, value=None, *, active=False, card=False):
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

    def draw_search(self, rect, text, placeholder="Search assets", *, field=None, command="search"):
        x, y, w, h = rect
        s = self.scale
        field = self.search if field is None else field
        self.hits.append((rect, command, None))
        self.rect(rect, self.palette.accent if field.focused else self.palette.surface, 6*s)
        if field.focused:
            self.rect((x+s, y+s, w-2*s, h-2*s), self.palette.panel, 5*s)
        field.font = max(8, round(11*s))
        field.text_x = x+10*s
        if not field.focused:
            self.label(field.text_x, y+(h-9*s)/2, text or placeholder, 11, self.palette.text if text else self.palette.muted, w-20*s)
            return
        first, last = field.selection(text)
        caret = field.width(text[:field.caret])
        available = max(1, w-20*s)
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

    def queue_action(self, context, browser, asset, mode=None, projection=""):
        self.material_notice = 0.0
        options = dict(projection=projection, on_failure=self.show_material_notice)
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
            if self.download_was_active:
                self.download_notice = (polyhaven_browser.poly_status, monotonic()+6.0)
                self.download_was_active = False
            if self.download_notice:
                text, until = self.download_notice
                if text and monotonic() < until:
                    self.label(left+3*s, top-17*s, text, 11, self.palette.muted, right-left-8*s)
                    return top-25*s
                self.download_notice = None
            return top
        self.download_was_active = True
        self.download_notice = None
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
            def geometry():
                points = [(a/w, b/h) for a, b in rounded_points(w, h, radius)] if radius else QUAD
                return {"pos": points, "texCoord": tuple((u+a*(1-2*u), v+b*(1-2*v)) for a, b in points)}
            shape = (w, h, radius) if radius else ()
            batch = self.batch(self.image, ("image", u, v, shape), geometry)
            with gpu.matrix.push_pop():
                gpu.matrix.translate((x, y, 0))
                gpu.matrix.scale((w, h, 1))
                batch.draw(self.image)
        finally:
            gpu.state.blend_set("ALPHA")

    @staticmethod
    def upload_thumbnail(preview, prepared):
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
            pixels = np.multiply(pixels, np.float32(1/255), dtype=np.float32)
            height, width = pixels.shape[:2]
            data = gpu.types.Buffer("FLOAT", pixels.size, pixels.ravel())
            texture = gpu.types.GPUTexture((width, height), format="RGBA8", data=data)
        except (RuntimeError, ValueError):
            return None
        return texture, width, height

    def collect_thumbnails(self):
        if self.grid_decoder.collect():
            self.redraw()
        return .008 if self.grid_decoder.pending else None

    def prefetch_grid(self, browser, matches, columns, start, end, reset):
        if reset or self.first_grid_asset != start:
            self.prefetch_forward = reset or start > self.first_grid_asset
        self.first_grid_asset = start
        decoder = self.grid_decoder
        if decoder.disabled or decoder.pending or self.resize_deadline or self.drag:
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
        state = context.window_manager.greybrowser
        prefs = browser.preferences(context)
        themes = context.preferences.themes
        if prefs.browser_style == "BLENDER" and themes:
            self.palette = BrowserPalette.from_theme(themes[0].user_interface)
            self.card_palette = DEFAULT_PALETTE
        else:
            self.palette = self.card_palette = palette_from(prefs.theme_colors)
        self.card_layout = layout_from(prefs.theme_colors)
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
            self.draw_settings(context, prefs, left, right, top)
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
        self.draw_search((search_x, field_y, right-search_x-113*s, 31*s), state.search)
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
        if self.material_notice > monotonic():
            notice_width = min(right-left, 640*s)
            self.rect((left, y+52*s, notice_width, 29*s), self.palette.surface, 5*s)
            self.label(left+9*s, y+62*s, self.material_message,
                       11, self.palette.text, notice_width-18*s)
        self.draw_resize_grip(x, y, width)
        if self.rescan_confirmation:
            self.draw_rescan_confirmation()
            return
        hit = self.hit_at(self.hover)
        if hit and hit[0] == "star":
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

    def draw_settings(self, context, prefs, left, right, top):
        s = self.scale
        state = context.window_manager.greybrowser
        label_width = 106*s
        field_x = left+label_width
        field_width = min(right-field_x, 340*s)
        y = top-79*s
        self.label(left, y+9*s, "Floating Window", color=self.palette.text)
        self.button((field_x, y, 55*s, 26*s), "On" if prefs.experimental_floating else "Off",
                    "floating", active=prefs.experimental_floating)
        hint = "Applies next time you open from the 3D View" if field_width >= 285*s else "Next 3D View open"
        self.label(field_x+63*s, y+9*s, hint, 11,
                   self.palette.muted, field_width-63*s)
        y -= 36*s
        self.label(left, y+9*s, "Appearance", color=self.palette.text)
        styles = (("BLENDER", "Blender Theme"), ("DARK", THEME_LABEL))
        if field_width < 200*s:
            current, alternate = styles if prefs.browser_style == "BLENDER" else styles[::-1]
            self.button((field_x, y, field_width, 26*s), current[1]+"  ↔", "browser_style", alternate[0])
        else:
            half = (field_width-4*s)/2
            for index, (style, label) in enumerate(styles):
                self.button((field_x+index*(half+4*s), y, half, 26*s), label, "browser_style", style,
                            active=prefs.browser_style == style)
        y -= 36*s
        self.button((field_x, y, field_width, 26*s), "Edit GreyBrowser Theme…", "theme_open")
        y -= 36*s
        self.label(left, y+9*s, "Thumbnail Size", color=self.palette.text)
        rect = (field_x, y, field_width, 26*s)
        self.button(rect, f"{state.icon_size} px", "thumbnail_size", rect)
        limits = state.bl_rna.properties["icon_size"]
        fraction = (state.icon_size-limits.hard_min)/(limits.hard_max-limits.hard_min)
        self.rect((field_x+5*s, y+3*s, (field_width-10*s)*fraction, 2*s), self.palette.accent)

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
        scissor = gpu.state.scissor_get()
        viewport_x, viewport_y, viewport_width, viewport_height = gpu.state.viewport_get()
        start = viewport_x+max(0, clip_left)
        end = viewport_x+min(viewport_width, right)
        low = viewport_y+max(0, bottom)
        high = viewport_y+min(viewport_height, top)
        first_hit = len(self.hits)
        # Blender may leave scissor testing disabled for POST_PIXEL drawing.
        gpu.state.scissor_set(start, low, max(0, end-start), max(0, high-low))
        gpu.state.scissor_test_set(True)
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
            gpu.state.scissor_test_set(False)
            gpu.state.scissor_set(*scissor)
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
        actions = asset_actions.footer(asset, renderer)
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

    def choose(self, context, browser, command, value, event):
        state = context.window_manager.greybrowser
        if command == "close":
            self.close()
        elif command == "settings":
            self.settings_open = not self.settings_open
            self.last_click = None
        elif command == "rescan":
            self.rescan_confirmation = True
        elif command in {"rescan_yes", "rescan_no"} and self.rescan_confirmation:
            self.rescan_confirmation = False
            if command == "rescan_yes":
                bpy.ops.greybrowser.rescan("EXEC_DEFAULT")
        elif command == "theme_open":
            self.theme_editor = ThemeEditor(browser.preferences(context).theme_colors)
        elif command == "theme_cancel":
            self.theme_editor = None
        elif command == "theme_save":
            editor = self.theme_editor
            prefs = browser.preferences(context)
            save_theme(prefs.theme_colors, editor.palette, editor.layout)
            prefs.browser_style = "DARK"
            context.preferences.is_dirty = True
            self.theme_editor = None
            browser.refresh_open_browsers()
            browser.redraw()
        elif command == "theme_reset":
            self.theme_editor.reset()
        elif command == "theme_tab":
            self.theme_editor.tab = value
        elif command == "theme_role":
            self.theme_editor.select_role(value)
        elif command == "theme_library":
            self.theme_editor.toggle_library()
        elif command == "theme_drag":
            self.drag = ("theme", value, event.mouse_x, event.mouse_y)
            self.drag_to(event)
        elif command == "theme_hex":
            editor = self.theme_editor
            editor.hex_field.click(editor.search, event.mouse_x-self.region.x, event.shift)
        elif command == "browser_style":
            browser.preferences(context).browser_style = value
            context.preferences.is_dirty = True
        elif command == "floating":
            prefs = browser.preferences(context)
            prefs.experimental_floating = not prefs.experimental_floating
            context.preferences.is_dirty = True
        elif command == "thumbnail_size":
            self.drag = ("thumbnail_size", value, event.mouse_x, event.mouse_y)
            self.drag_to(event)
        elif command == "pin":
            self.pinned = not self.pinned
            self.remember_layout(context, browser)
        elif command == "drag":
            self.drag = ("move", self.bounds, event.mouse_x, event.mouse_y)
        elif command == "resize":
            self.drag = ("resize", self.bounds, event.mouse_x, event.mouse_y)
        elif command == "scrollbar":
            self.drag = ("scroll", value, event.mouse_x, event.mouse_y)
            self.drag_to(event)
        elif command == "search":
            self.search.click(state.search, event.mouse_x-self.region.x, event.shift)
        elif command == "tools":
            bpy.ops.wm.call_menu(name=GREYBROWSER_MT_ExperimentalTools.bl_idname)
        elif command == "libraries":
            context.window_manager.popup_menu(
                lambda menu, ctx: menu.layout.prop(ctx.window_manager.greybrowser, "source", expand=True),
                title="Library")
        elif command == "categories":
            bpy.ops.wm.call_menu(name=browser.GREYBROWSER_MT_Categories.bl_idname)
        elif command == "more_chips":
            bpy.ops.wm.call_menu(name=browser.GREYBROWSER_MT_SearchChips.bl_idname)
        elif command == "mapping":
            bpy.ops.greybrowser.activate_material_mapping("INVOKE_DEFAULT")
        elif command == "cancel_download":
            bpy.ops.greybrowser.poly_cancel()
        elif command == "local":
            state.poly_local_only = not state.poly_local_only
        elif command == "asset_action":
            key, mode = value
            if asset := browser.by_id.get(key):
                if mode in asset_actions.OCTANE_IMAGES:
                    bpy.ops.greybrowser.import_asset("INVOKE_DEFAULT", asset_id=key, mode=mode)
                else:
                    self.queue_action(context, browser, asset, mode)
        elif command == "section":
            state.section = value
        elif command == "favorites":
            state.favorites_only = not state.favorites_only
        elif command == "chip":
            browser.remove_search_chip(state, value)
        elif asset := browser.by_id.get(value):
            if command == "info":
                bpy.ops.greybrowser.preview("INVOKE_DEFAULT", asset_id=value)
            elif command == "download":
                bpy.ops.greybrowser.poly_choose("INVOKE_DEFAULT", asset_id=value, keep_open=True)
            elif command == "actions_menu":
                def draw(menu, draw_context):
                    layout = menu.layout
                    layout.operator_context = "INVOKE_DEFAULT"
                    for action in asset_actions.footer(asset, browser.material_renderer(draw_context)):
                        draw_asset_action(layout, asset, action)

                context.window_manager.popup_menu(draw, title=asset["name"])
            elif command == "star":
                bpy.ops.greybrowser.toggle_favorite(asset_id=value)
            elif command == "card":
                browser_state.select(state, value, browser.by_id)
                self.last_click = asset_actions.next_click(
                    self.last_click, value, event, context.preferences.inputs.mouse_double_click_time)
                if self.last_click is None:
                    self.queue_action(context, browser, asset)

    def scroll_to(self, row):
        row = max(0, min(self.max_scroll, row))
        if row != self.scroll:
            self.scroll = row
            self.scroll_dirty = True
            self.scroll_motion_until = monotonic() + .12

    def drag_to(self, event):
        mode, geometry, start_x, start_y = self.drag
        if mode == "theme":
            control, rect = geometry
            self.theme_editor.drag(control, rect, event.mouse_x-self.region.x, event.mouse_y-self.region.y)
            return
        if mode == "thumbnail_size":
            left, _, width, _ = geometry
            position = (event.mouse_x-self.region.x-left)/width
            state = bpy.context.window_manager.greybrowser
            limits = state.bl_rna.properties["icon_size"]
            state.icon_size = round(limits.hard_min + max(0, min(1, position))*(limits.hard_max-limits.hard_min))
            return
        if mode == "scroll":
            top, rail, thumb = geometry
            progress = (top-(event.mouse_y-self.region.y)-thumb/2)/max(1, rail-thumb)
            self.scroll_to(round(progress*self.max_scroll))
            return
        x, y, w, h = geometry
        dx, dy = event.mouse_x-start_x, event.mouse_y-start_y
        if mode == "move":
            self.origin = (x+dx, y+dy)
        else:
            height = max(330*self.scale, h-dy)
            self.origin = (x, y+h-height)
            self.size = (max(360*self.scale, w+dx)/self.scale, height/self.scale)

def draw_asset_action(layout, asset, action):
    if action.mode in asset_actions.OCTANE_IMAGES:
        asset_actions.draw(layout, asset, action)
        return
    label = f"Download & {action.label}" if asset.get("remote") else action.label
    op = layout.operator("greybrowser.grid_asset_action", text=label, icon=action.icon)
    op.asset_id, op.mode, op.projection = asset["_key"], action.mode, action.projection


class GREYBROWSER_OT_GridAssetAction(bpy.types.Operator):
    bl_idname = "greybrowser.grid_asset_action"
    bl_label = "GreyBrowser Asset Action"
    bl_options = {"INTERNAL"}

    asset_id: StringProperty()
    mode: StringProperty()
    projection: StringProperty()

    def execute(self, context):
        browser = sys.modules[__package__]
        overlay = sessions.get(context.window.as_pointer()) if context.window else None
        asset = browser.by_id.get(self.asset_id)
        if not overlay or not asset:
            return {"CANCELLED"}
        overlay.queue_action(context, browser, asset, self.mode, self.projection)
        return {"FINISHED"}


class GREYBROWSER_MT_ExperimentalTools(bpy.types.Menu):
    bl_idname = "GREYBROWSER_MT_experimental_tools"
    bl_label = "GreyBrowser Tools"

    def draw(self, context):
        browser = sys.modules[__package__]
        layout = self.layout
        state = context.window_manager.greybrowser
        layout.operator_context = "INVOKE_DEFAULT"
        layout.operator("greybrowser.library_folders", icon="FILE_FOLDER")
        layout.operator("preferences.addon_show", text="Preferences", icon="PREFERENCES").module = browser.PACKAGE
        if browser.preferences(context).hide_rules.strip():
            layout.prop(state, "show_hidden", text="Show Hidden Assets")
        if state.source in browser.THUMBNAIL_SOURCES or state.source == "ALL":
            layout.separator()
            browser.draw_thumbnail_action(layout, source=state.source)
        if state.section == "materials":
            layout.separator()
            layout.prop(state, "mapping")
            browser.draw_mapping(layout, state, panel=True)
        browser.draw_update_offer(layout, context)


@bpy.app.handlers.persistent
def close_all(_unused=None):
    for overlay in list(sessions.values()):
        overlay.close()


class GREYBROWSER_OT_Experimental(bpy.types.Operator):
    bl_idname = "greybrowser.experimental"
    bl_label = "Experimental GreyBrowser"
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
        browser = sys.modules[__package__]
        overlay = self.overlay
        if sessions.get(overlay.window) is not overlay:
            return {"FINISHED", "PASS_THROUGH"}
        try:
            if (not context.window or overlay.area not in context.window.screen.areas[:]
                    or overlay.area.type != overlay.area_type or overlay.region not in overlay.area.regions[:]):
                overlay.close()
                return {"FINISHED", "PASS_THROUGH"}
            x, y = event.mouse_x-overlay.region.x, event.mouse_y-overlay.region.y
        except ReferenceError:
            overlay.close()
            return {"FINISHED", "PASS_THROUGH"}
        if overlay.window in browser.gallery_ui.galleries:
            return {"PASS_THROUGH"}

        over_panel = inside(overlay.bounds, x, y)
        manager = context.window_manager
        editor = overlay.theme_editor
        field, target = (editor.hex_field, editor) if editor is not None else (overlay.search, manager.greybrowser)
        if event.type == "WINDOW_DEACTIVATE":
            overlay.drag = None
            if editor:
                editor.blur_hex()
            else:
                field.blur()
            overlay.redraw()
            return {"PASS_THROUGH"}
        if event.type == "MOUSEMOVE":
            previous = overlay.hit_at(overlay.hover)
            overlay.hover = (x, y) if over_panel else None
            if field.dragging:
                field.caret = field.index_at(target.search, x)
                overlay.redraw()
                return {"RUNNING_MODAL"}
            if overlay.drag is not None:
                overlay.drag_to(event)
                overlay.redraw()
                return {"RUNNING_MODAL"}
            if previous != overlay.hit_at(overlay.hover):
                overlay.redraw()
            return {"PASS_THROUGH"}
        if event.type == "LEFTMOUSE" and event.value == "RELEASE" and field.dragging:
            field.dragging = False
            return {"RUNNING_MODAL"}
        if event.type == "LEFTMOUSE" and event.value == "RELEASE" and overlay.drag is not None:
            resizing = overlay.drag[0] == "resize"
            if overlay.drag[0] in {"move", "resize"}:
                overlay.remember_layout(context, browser)
                overlay.origin = None
            overlay.drag = None
            if resizing:
                overlay.resize_deadline = 0.0
                overlay.extent = None
            overlay.redraw()
            return {"RUNNING_MODAL"}
        if event.value != "PRESS":
            return {"PASS_THROUGH"}
        if overlay.rescan_confirmation:
            hit = overlay.hit_at((x, y))
            if event.type == "ESC":
                command = "rescan_no"
            elif event.type in {"RET", "NUMPAD_ENTER"}:
                command = "rescan_yes"
            elif event.type == "LEFTMOUSE" and hit and hit[0] in {"rescan_yes", "rescan_no"}:
                command = hit[0]
            else:
                return {"RUNNING_MODAL"}
            with context.temp_override(area=overlay.area, region=overlay.region):
                overlay.choose(context, browser, command, None, event)
            overlay.redraw()
            return {"RUNNING_MODAL"}
        if field.focused and field.input(target, manager, event):
            if editor:
                editor.accept_hex()
                if not field.focused:
                    editor.blur_hex()
            overlay.redraw()
            return {"RUNNING_MODAL"}
        if event.type == "ESC" and (overlay.target or over_panel or not overlay.pinned):
            if editor is not None:
                overlay.theme_editor = None
                overlay.redraw()
                return {"RUNNING_MODAL"}
            if overlay.settings_open:
                overlay.settings_open = False
                overlay.redraw()
                return {"RUNNING_MODAL"}
            overlay.close()
            return {"FINISHED"}
        if event.type in {"WHEELUPMOUSE", "WHEELDOWNMOUSE"} and over_panel:
            if overlay.settings_open:
                return {"RUNNING_MODAL"}
            overlay.scroll_to(overlay.scroll + (1 if event.type == "WHEELDOWNMOUSE" else -1))
            overlay.last_click = None
            overlay.redraw()
            return {"RUNNING_MODAL"}
        if event.type not in {"LEFTMOUSE", "RIGHTMOUSE"}:
            return {"RUNNING_MODAL"} if overlay.target else {"PASS_THROUGH"}
        hit = overlay.hit_at((x, y))
        if editor is not None:
            if not hit or hit[0] != "theme_hex":
                editor.blur_hex()
        elif not hit or hit[0] != "search":
            field.blur()
        if not over_panel:
            overlay.redraw()
            if overlay.target:
                return {"RUNNING_MODAL"}
            if not overlay.pinned:
                overlay.close()
                return {"FINISHED", "PASS_THROUGH"}
            return {"PASS_THROUGH"}
        with context.temp_override(area=overlay.area, region=overlay.region):
            if hit and event.type == "LEFTMOUSE":
                overlay.choose(context, browser, *hit, event)
            elif event.type == "RIGHTMOUSE" and not (event.ctrl or event.alt or event.oskey):
                key = next((key for rect, command, key in overlay.hits
                            if command == "card" and inside(rect, x, y)), None)
                if asset := browser_state.select(context.window_manager.greybrowser, key, browser.by_id):
                    overlay.last_click = None
                    browser.open_asset_pie(context, event, asset)
        overlay.redraw()
        return {"RUNNING_MODAL"} if overlay.handle is not None else {"FINISHED"}
