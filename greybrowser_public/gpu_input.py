"""GPU browser event routing, drag operations and asset commands."""

import sys
from functools import partial
from time import monotonic

import bpy

from . import asset_actions, browser_menus, browser_state
from .gpu_layers import BrowserLayers
from .theme import save_theme
from .theme_editor import ThemeEditor


def inside(rect, x, y):
    left, bottom, width, height = rect
    return left <= x < left + width and bottom <= y < bottom + height


class BrowserInput(BrowserLayers):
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
        elif command.startswith("prefs_"):
            self.settings_page.choose(self, context, command, value, event)
        elif command == "clear_search" and self.settings_open:
            self.settings_page.field.clear(self.settings_page)
            self.settings_page.offset = 0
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
        elif command == "clear_search":
            self.search.clear(state)
        elif command == "tools":
            self.mapping_menu(tools=True)
        elif command == "libraries":
            self.open_menu("Library", [(label, partial(setattr, state, "source", key), key == state.source)
                                       for key, label, *_ in browser.source_items(state, context)])
        elif command == "categories":
            self.last_click = None
            search = browser.catalog_search
            self.category_menu = browser_menus.CategoryMenu(
                state, search.section(state.section)[1],
                browser.matches_current_view(context, count_categories=True), search.replacements)
        elif command == "more_chips":
            self.open_menu("Remove Filter", [(label, partial(browser.remove_search_chip, state, token))
                                             for token, label in browser.search_chips(state)])
        elif command == "mapping":
            bpy.ops.greybrowser.activate_material_mapping("INVOKE_DEFAULT")
        elif command == "cancel_download":
            bpy.ops.greybrowser.poly_cancel()
        elif command == "local":
            state.poly_local_only = not state.poly_local_only
        elif command == "asset_action":
            key, mode = value
            if asset := browser.by_id.get(key):
                self.do_action(asset, asset_actions.Action(mode, asset_actions.OCTANE_IMAGES.get(mode, ("",))[0]))
        elif command == "section":
            state.section = value
        elif command == "favorites":
            state.favorites_only = not state.favorites_only
        elif command == "chip":
            browser.remove_search_chip(state, value)
        elif asset := browser.by_id.get(value):
            if command == "info":
                self.open_info(asset)
            elif command == "download":
                self.resolutions(asset)
            elif command == "actions_menu":
                self.open_menu(asset["name"], self.action_rows(asset))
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
        if mode in {"prefs_slider", "prefs_scroll"}:
            self.settings_page.drag(self, event)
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


def handle_event(overlay, context, event):
    browser = sys.modules[__package__]
    if overlay.registry.get(overlay.window) is not overlay:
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

    over_panel = inside(overlay.bounds, x, y)
    manager = context.window_manager
    editor = overlay.theme_editor
    field, target = (editor.hex_field, editor) if editor is not None else (overlay.search, manager.greybrowser)
    if overlay.settings_open and editor is None:
        field, target = overlay.settings_page.field, overlay.settings_page
    if event.type == "WINDOW_DEACTIVATE":
        overlay.category_menu = None
        overlay.dismiss_menu()
        if overlay.inspector:
            overlay.inspector.drag = None
        overlay.drag = None
        if editor:
            editor.blur_hex()
        else:
            field.blur()
        overlay.redraw()
        return {"PASS_THROUGH"}
    if overlay.menu or overlay.inspector:
        if (event.type.startswith("TIMER") or event.type in {"WINDOW_ACTIVATE", "INBETWEEN_MOUSEMOVE"}
                or (event.type == "Z" and (event.ctrl or event.oskey) and not overlay.menu)):
            return {"PASS_THROUGH"}
        before = overlay.hit_at(overlay.hover)
        overlay.hover = (x, y) if over_panel else None
        hit = overlay.hit_at((x, y))
        try:
            with context.temp_override(area=overlay.area, region=overlay.region):
                if overlay.menu:
                    overlay.menu.handle(overlay, event, x, y, hit)
                else:
                    overlay.inspector.handle(context, event, x, y, hit)
        except (ValueError, RuntimeError, ReferenceError, OSError, KeyError) as error:
            overlay.dismiss_menu()
            overlay.show_material_notice(str(error))
        if (event.type != "MOUSEMOVE" or before != hit or (overlay.menu and overlay.menu.drag)
                or (overlay.inspector and overlay.inspector.drag)):
            overlay.redraw()
        return {"RUNNING_MODAL"}
    if overlay.category_menu and event.type != "MOUSEMOVE":
        if event.value == "PRESS" or (event.type == "LEFTMOUSE" and event.value == "RELEASE"):
            overlay.category_menu.handle(overlay, context, browser, event, overlay.hit_at((x, y)))
            overlay.redraw()
            return {"RUNNING_MODAL"}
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
        if target is overlay.settings_page:
            target.offset = 0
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
            page = overlay.settings_page
            if editor is None:
                page.offset = max(0, min(page.maximum, page.offset + (2 if event.type == "WHEELDOWNMOUSE" else -2)))
                overlay.redraw()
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
    elif not hit or hit[0] not in {"search", "prefs_search", "clear_search"}:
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
                overlay.hover = (x, y)
                overlay.asset_pie(asset)
    overlay.redraw()
    return {"RUNNING_MODAL"} if overlay.handle is not None else {"FINISHED"}
