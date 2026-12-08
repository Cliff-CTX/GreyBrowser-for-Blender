"""Adapt browser results to Blender's scrollable sidebar views."""

from functools import lru_cache

import bpy
from bpy.props import StringProperty


_results = None
_owner = None
_view = None
_indices = {}


class GREYBROWSER_SidebarItem(bpy.types.PropertyGroup):
    asset_id: StringProperty(options={"SKIP_SAVE"})


def select_row(state, context):
    from . import browser_state, browser_view, by_id

    index = state.sidebar_index
    if not browser_view.loading and _owner == state.as_pointer() and 0 <= index < len(state.sidebar_items):
        browser_state.select(state, state.sidebar_items[index].asset_id, by_id)


def refresh():
    from . import browser_state, browser_view, catalog_source, matches_current_view, redraw

    global _results, _owner, _view, _indices
    context = bpy.context
    state = context.window_manager.greybrowser
    if state.source != catalog_source:
        return
    matches = matches_current_view(context)
    owner = state.as_pointer()
    view = browser_state.view_key(state)
    empty_index = min(-1, state.sidebar_index)
    if view != _view or owner != _owner:
        # Blender scrolls to the top when its active index changes to an unselected
        # value. Alternate negative indices even when both result sets have no selection.
        empty_index = -2 if state.sidebar_index == -1 else -1
    with browser_view.batch():
        if matches is not _results or _owner != owner or len(state.sidebar_items) != len(matches):
            state.sidebar_items.clear()
            _indices = {}
            for index, asset in enumerate(matches):
                item = state.sidebar_items.add()
                item.asset_id = asset["_key"]
                item.name = asset["name"]
                _indices[item.asset_id] = index
            _results, _owner = matches, owner
        _view = view
        state.sidebar_index = _indices.get(state.selected, empty_index)
    redraw()


def draw(layout, state, matches, rows, *, grid=False):
    from . import background

    ready = _results is matches and _owner == state.as_pointer() and len(state.sidebar_items) == len(matches)
    if not ready or state.sidebar_index != _indices.get(state.selected, min(-1, state.sidebar_index)):
        background.watch(refresh, 0.0)
    if ready:
        list_type = GREYBROWSER_UL_GridRows if grid else GREYBROWSER_UL_Assets
        layout.template_list(list_type.bl_idname, "sidebar_assets",
                             state, "sidebar_items", state, "sidebar_index", rows=1, maxrows=rows,
                             sort_lock=grid)
    else:
        layout.label(text="Loading Results…", icon="TIME")


def reset():
    global _results, _owner, _view
    _results = _owner = _view = None
    _indices.clear()


class GREYBROWSER_UL_Assets(bpy.types.UIList):
    bl_idname = "GREYBROWSER_UL_assets"

    def draw_item(self, context, layout, data, item, icon, active_data, active_propname, index=0, flt_flag=0):
        from . import action, by_id, draw_card_info, preview_for

        asset = by_id.get(item.asset_id)
        if not asset:
            return
        row = layout.row(align=True)
        row.operator_context = "INVOKE_DEFAULT"
        row.context_string_set("greybrowser_card", item.asset_id)
        preview = preview_for(asset)
        icon = {"icon_value": preview.icon_id} if preview else {"icon": "IMAGE_DATA"}
        action(row, item.name, "SELECT", item.asset_id, translate=False, emboss=False, **icon)
        draw_card_info(row, asset)


def grid_geometry(context):
    from . import preferences

    prefs = preferences(context)
    width = max(44, context.region.width / context.preferences.system.ui_scale - 18)
    columns = prefs.compact_columns or max(1, int(width / (prefs.compact_thumbnail_size + 44)))
    return width, min(columns, max(1, int(width / 44))), prefs.compact_thumbnail_size


@lru_cache(maxsize=24)
def grid_row_flags(count, columns, selected, visible_flag):
    flags = [visible_flag if index % columns == 0 else 0 for index in range(count)]
    # Keep the active asset visible to UIList so its row is scrolled into view.
    if 0 <= selected < count and selected % columns:
        flags[selected - selected % columns] = 0
        flags[selected] = visible_flag
    return flags


class GREYBROWSER_UL_GridRows(bpy.types.UIList):
    bl_idname = "GREYBROWSER_UL_grid_rows"

    def filter_items(self, context, data, propname):
        _, columns, _ = grid_geometry(context)
        return grid_row_flags(len(data.sidebar_items), columns, data.sidebar_index, self.bitflag_filter_item), []

    def draw_filter(self, context, layout):
        layout.label(text="Use Search above the grid")

    def draw_item(self, context, layout, data, item, icon, active_data, active_propname, index=0, flt_flag=0):
        from . import draw_card

        width, columns, thumbnail_size = grid_geometry(context)
        icon_scale = min(thumbnail_size, max(16, width / columns - 20)) / 20
        name_width = max(8, min(42, int((width / columns - 20) / 7)))
        start = index - index % columns
        row = layout.row(align=True)
        assets = _results[start:start + columns]
        for asset in assets:
            draw_card(row.column(align=True), asset, icon_scale, data, name_width)
        for _ in range(columns - len(assets)):
            spacer = row.column()
            spacer.ui_units_x = icon_scale
            spacer.label(text=" ")
