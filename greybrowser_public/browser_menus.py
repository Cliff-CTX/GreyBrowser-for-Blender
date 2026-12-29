"""Blender menus and filter actions used by the GPU browser."""

from functools import lru_cache
import sys

import bpy
from bpy.props import StringProperty

from . import asset_records


def apply_category(browser, context, key):
    browser.browser_view.set_category(context.window_manager.greybrowser, key)
    browser.remember_popup(context.window_manager.greybrowser, context)
    browser.refresh_open_browsers()
    browser.redraw()


class GREYBROWSER_OT_BrowseAction(bpy.types.Operator):
    bl_idname = "greybrowser.browse_action"
    bl_label = "Browse GreyBrowser"
    bl_options = {"INTERNAL"}

    action: StringProperty()
    value: StringProperty()

    def execute(self, context):
        state = context.window_manager.greybrowser
        browser = sys.modules[__package__]
        if self.action == "CATEGORY":
            apply_category(browser, context, self.value)
        elif self.action == "REMOVE_SEARCH_CHIP":
            browser.remove_search_chip(state, self.value)
        else:
            return {"CANCELLED"}
        return {"FINISHED"}


classes = (GREYBROWSER_OT_BrowseAction,)


@lru_cache(maxsize=4)
def category_children(paths):
    children = {}
    for path in paths:
        children.setdefault(path[:-1], []).append(path)
    for items in children.values():
        items.sort(key=lambda path: path[-1].casefold())
    return children


class CategoryMenu:
    """One bounded list per browser. Never create a Blender popup region."""

    def __init__(self, state, members, matches, replacements):
        self.source = state.source, state.section
        self.members = members
        visible = {asset["_key"] for asset in matches}
        if state.source == "ALL" and asset_records.duplicate_query(state.section, state.search):
            replacements = {}
        self.counts = {(): len(asset_records.visible_keys(visible, replacements))}
        self.children = category_children(tuple(members))
        for path, entries in members.items():
            keys = {asset["_key"] for asset in entries if asset["_key"] in visible}
            self.counts[path] = len(asset_records.visible_keys(keys, replacements))
        self.path = ()
        self.offset = self.maximum = 0
        self.history = []
        self.held = True

    def valid(self, state, members):
        return self.source == (state.source, state.section) and self.members is members

    def navigate(self, path):
        if path == self.path[:-1] and self.path:
            self.offset = self.history.pop()
        else:
            self.history.append(self.offset)
            self.offset = 0
        self.path = path

    def draw(self, canvas, active, left, top, bottom):
        s = canvas.scale
        width = min(288*s, canvas.bounds[2]-32*s)
        step = 26*s
        items = self.children.get(self.path, ())
        count = min(len(items), max(1, int((top-bottom-12*s)/step)-1))
        self.maximum = len(items)-count
        self.offset = min(self.offset, self.maximum)
        height = step*(count+1)+10*s
        top = max(top, bottom+height)
        palette = canvas.palette
        canvas.rect((left-1, top-height-1, width+2, height+2), palette.border, 7*s)
        canvas.rect((left, top-height, width, height), (*palette.panel[:3], 1), 6*s)
        x, y = left+5*s, top-5*s-step
        if self.path:
            canvas.button((x, y, step, step-2*s), "←", "category_back", self.path[:-1])
            x += step+2*s
        label = "All "+self.path[-1] if self.path else "All Categories"
        canvas.button((x, y, left+width-x-step-7*s, step-2*s), label, "category_pick",
                      self.path, active=active == self.path, count=self.counts[self.path])
        canvas.button((left+width-step-5*s, y, step, step-2*s), "×", "category_close")
        if self.maximum:
            rail = step*count
            thumb = max(10*s, rail*count/len(items))
            canvas.rect((left+width-5*s, y-thumb-(rail-thumb)*self.offset/self.maximum,
                         3*s, thumb), palette.accent, s)
        for child in items[self.offset:self.offset+count]:
            y -= step
            if child in self.children:
                canvas.button((left+5*s, y, step, step-2*s), "▸", "category_next", child)
            canvas.button((left+7*s+step, y, width-15*s-step, step-2*s), child[-1], "category_pick",
                          child, active=active[:len(child)] == child, count=self.counts[child])

    def handle(self, canvas, context, browser, event, hit):
        if event.type in {"WHEELUPMOUSE", "WHEELDOWNMOUSE"}:
            delta = 1 if event.type == "WHEELDOWNMOUSE" else -1
            self.offset = max(0, min(self.maximum, self.offset+delta))
            return
        if event.type in {"ESC", "RIGHTMOUSE", "MIDDLEMOUSE"}:
            canvas.category_menu = None
            return
        if event.type != "LEFTMOUSE":
            return
        command, path = hit or (None, None)
        if event.value == "RELEASE":
            if not self.held:
                return
            self.held = False
            if command not in {"category_pick", "category_next"}:
                return
        if command in {"category_next", "category_back"}:
            self.navigate(path)
            canvas.hits.clear()
            return
        canvas.category_menu = None
        if command == "category_pick":
            state = context.window_manager.greybrowser
            if self.valid(state, browser.catalog_search.section(state.section)[1]):
                apply_category(browser, context, asset_records.category_key(path))
