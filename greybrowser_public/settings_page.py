"""Scrollable preferences for the GPU browser."""

import bpy

from . import settings
from .search_field import SearchField


class SettingsPage:
    def __init__(self):
        self.search = ""
        self.field = SearchField()
        self.offset = self.maximum = 0

    def rows(self, prefs):
        app = settings.browser()
        query = self.search.strip()
        for section in settings.visible(prefs, query):
            yield "section", section
            if not query and not getattr(prefs, settings.flag(section)):
                continue
            if section == "thumbnails":
                yield "size", None
            for key in settings.fields(section):
                yield "field", (section, key)
            if section == "libraries":
                yield "action", ("Rescan All", "all")
                for source in settings.LIBRARIES:
                    if query and not (settings.matches(section, prefs, query) or settings.matches(source, prefs, query)):
                        continue
                    yield "library", source
                    if query or getattr(prefs, settings.flag(source)):
                        for key in settings.fields(source):
                            yield "field", (source, key)
                        yield "source", source
            if section == "interface":
                yield "action", ("Edit GreyBrowser Theme…", "theme")
                yield "action", ("Keyboard Shortcuts…", "shortcuts")
            if section == "maintenance":
                yield "action", ("Import Settings…", "import_settings")
                yield "action", ("Export Settings…", "export_settings")
                yield "action", ("Texture Repair, Cache and Updates in Blender Preferences…", section)
            if section == "thumbnails":
                yield "action", ("Cancel Generation" if app.thumbnail_batch else "Generate Thumbnails", "generate")
                if app.thumbnail_status:
                    yield "status", app.thumbnail_status
                if app.preview_cache and app.preview_cache.last_error:
                    yield "status", app.preview_cache.last_error
            if section == "search":
                yield "action", ("Search Exclusions and Tags in Blender Preferences…", section)
            if section not in {"maintenance", "libraries"}:
                yield "reset", section

    def draw(self, canvas, context, prefs, left, right, top):
        app = settings.browser()
        s = canvas.scale
        canvas.draw_search((left, top-81*s, right-left, 30*s), self.search, "Search settings",
                           field=self.field, command="prefs_search", clear=True)
        rows = list(self.rows(prefs))
        step = 34*s
        y = top-90*s
        height = y-canvas.bounds[1]-14*s
        count = max(1, int(height/step))
        self.maximum = max(0, len(rows)-count)
        self.offset = min(self.offset, self.maximum)
        if self.maximum:
            thumb = max(18*s, height*count/len(rows))
            canvas.rect((right-4*s, y-height, 4*s, height), canvas.palette.surface, 2*s)
            canvas.rect((right-4*s, y-thumb-(height-thumb)*self.offset/self.maximum, 4*s, thumb),
                        canvas.palette.accent, 2*s)
            canvas.hits.append(((right-10*s, y-height, 12*s, height), "prefs_scroll", (y, height, thumb)))
            right -= 15*s
        if not rows:
            canvas.label(left, y-23*s, "No matching settings", 12, canvas.palette.muted)
        for kind, value in rows[self.offset:self.offset+count]:
            y -= step
            h = 29*s
            x = left if kind == "section" else left+12*s
            width = right-x
            if kind in {"section", "library"}:
                library = kind == "library"
                title = app.LIBRARY_LABELS[value] if library else settings.SECTIONS[value][0]
                opened = bool(self.search.strip()) or getattr(prefs, settings.flag(value))
                if library:
                    enabled = value in prefs.enabled_libraries
                    width -= 84*s
                    canvas.button((right-80*s, y, 80*s, h), "Enabled" if enabled else "Disabled",
                                  "prefs_library", value, active=enabled)
                canvas.button((x, y, width, h), ("▾  " if opened else "▸  ")+title,
                              "prefs_toggle", value, active=opened and not library)
            elif kind == "source":
                canvas.button((x, y, width*.64, h), "Folders and Options…", "prefs_action", value)
                canvas.button((x+width*.64+4*s, y, width*.36-4*s, h), "Rescan", "prefs_scan", value)
            elif kind == "action":
                label, action = value
                canvas.button((x, y, width, h), label, "theme_open" if action == "theme" else "prefs_action", action)
            elif kind == "reset":
                canvas.button((x, y, min(width, 180*s), h), "Reset "+settings.SECTIONS[value][0], "prefs_reset", value)
            elif kind == "status":
                canvas.label(x, y+9*s, value, 11, canvas.palette.muted, width)
            else:
                owner = context.window_manager.greybrowser if kind == "size" else prefs
                section, key = ("thumbnails", "icon_size") if kind == "size" else value
                prop = owner.bl_rna.properties[key]
                current = getattr(owner, key)
                split = min(width*.48, 260*s)
                rect = (x+split, y, width-split, h)
                label = settings.LABELS.get(key, prop.name)
                canvas.label(x+6*s, y+9*s, label, 11, canvas.palette.text, split-10*s)
                if prop.type == "BOOLEAN":
                    canvas.button(rect, "On" if current else "Off", "prefs_toggle_field", key, active=current)
                elif prop.type == "ENUM":
                    canvas.button(rect, prop.enum_items[current].name+"  ▾", "prefs_enum", key)
                elif prop.type == "INT":
                    canvas.button(rect, str(current), "prefs_slider", (key, rect))
                    fraction = (current-prop.hard_min)/(prop.hard_max-prop.hard_min)
                    if fraction:
                        canvas.rect((rect[0]+5*s, y+3*s, (rect[2]-10*s)*fraction, 2*s), canvas.palette.accent)
                elif prop.subtype == "DIR_PATH":
                    canvas.button(rect, current or "Choose folder…", "prefs_folder", section)
                else:
                    canvas.button(rect, current.replace("\n", ", ") or "Choose…", "prefs_action", section)

    def choose(self, canvas, context, command, value, event):
        app = settings.browser()
        prefs = app.preferences(context)
        if command == "prefs_search":
            self.field.click(self.search, event.mouse_x-canvas.region.x, event.shift)
        elif command == "prefs_toggle":
            key = settings.flag(value)
            setattr(prefs, key, not getattr(prefs, key))
            context.preferences.is_dirty = True
        elif command == "prefs_library":
            bpy.ops.greybrowser.toggle_library(source=value)
        elif command == "prefs_folder":
            bpy.ops.greybrowser.choose_library("INVOKE_DEFAULT", source=value)
        elif command == "prefs_scan":
            canvas.confirm("Rescan this library?", lambda: bpy.ops.greybrowser.rescan(source=value), "Rescan")
        elif command == "prefs_enum":
            canvas.enum_menu(prefs, value)
        elif command == "prefs_toggle_field":
            setattr(prefs, value, not getattr(prefs, value))
            context.preferences.is_dirty = True
        elif command in {"prefs_slider", "prefs_scroll"}:
            canvas.drag = (command, value, event.mouse_x, event.mouse_y)
            self.drag(canvas, event)
        elif command == "prefs_reset":
            canvas.confirm("Reset "+settings.SECTIONS[value][0]+" to defaults?",
                           lambda: bpy.ops.greybrowser.reset_section("EXEC_DEFAULT", section=value), "Reset")
        elif command == "prefs_action":
            if value == "all":
                canvas.confirm("Rescan all libraries?", lambda: bpy.ops.greybrowser.rescan(all_libraries=True), "Rescan")
            elif value == "generate":
                if app.thumbnail_batch:
                    bpy.ops.greybrowser.cancel_thumbnails()
                else:
                    canvas.thumbnails(prefs.thumbnail_scope)
            elif value in {"shortcuts", "import_settings", "export_settings"}:
                getattr(bpy.ops.greybrowser, value)("INVOKE_DEFAULT")
            else:
                if value in settings.LIBRARIES:
                    canvas.folder_menu(value)
                else:
                    canvas.blender_preferences(value)

    def drag(self, canvas, event):
        mode, geometry, _, _ = canvas.drag
        if mode == "prefs_scroll":
            top, height, thumb = geometry
            fraction = (top-event.mouse_y+canvas.region.y-thumb/2)/max(1, height-thumb)
            self.offset = round(self.maximum*min(1, max(0, fraction)))
            return
        key, (x, _, width, _) = geometry
        owner = bpy.context.window_manager.greybrowser if key == "icon_size" else settings.browser().preferences(bpy.context)
        prop = owner.bl_rna.properties[key]
        fraction = min(1, max(0, (event.mouse_x-canvas.region.x-x)/width))
        setattr(owner, key, round(prop.hard_min+fraction*(prop.hard_max-prop.hard_min)))
        if key != "icon_size":
            bpy.context.preferences.is_dirty = True
