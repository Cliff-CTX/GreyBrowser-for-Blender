"""Shared navigation and saved views for GreyBrowser."""

from contextlib import contextmanager
import json


ASSET_TABS = ("materials", "textures", "hdris", "lightmaps")
LIBRARY_FIELDS = ("favorites_only", "poly_local_only")
TAB_DEFAULTS = {"search": "", "category": "", "selected": "",
                "scroll_asset": "", "scroll_index": 0}


def read_library_view(view):
    section = view.get("section")
    preferred = view.get("preferred_section")
    tabs = view.get("tabs")
    if "tabs" not in view and section == "hdris" and isinstance(view.get("category"), str):
        category = view["category"]
        try:
            path = json.loads(category)
        except ValueError:
            path = category.split("_")
        if isinstance(path, list) and path and path[-1] == "Area Light Maps":
            section = preferred = "lightmaps"
    if isinstance(tabs, dict):
        tabs = {key: {k: tab[k] for k in TAB_DEFAULTS if k in tab}
                for key, tab in tabs.items() if key in ASSET_TABS and isinstance(tab, dict)}
    else:
        tabs = {section: {key: view[key] for key in TAB_DEFAULTS if key in view}} if section in ASSET_TABS else {}
    return {**{key: view.get(key, False) for key in LIBRARY_FIELDS},
            "section": section, "preferred_section": preferred, "tabs": tabs}


class BrowserState:
    def __init__(self):
        self.favorites = set()
        self.views = {}
        self.source = "ALL"
        self.section = "materials"
        self.loading = False

    @contextmanager
    def batch(self):
        previous = self.loading
        self.loading = True
        try:
            yield
        finally:
            self.loading = previous

    def save_view(self, state):
        view = self.views.setdefault(self.source, {"tabs": {}})
        view.update(section=self.section, preferred_section=state.preferred_section,
                    **{key: getattr(state, key) for key in LIBRARY_FIELDS})
        view["tabs"][self.section] = {key: getattr(state, key) for key in TAB_DEFAULTS}

    def snapshot(self, state):
        self.save_view(state)
        return dict(source=self.source, libraries=self.views.copy(), favorites=sorted(self.favorites))

    def load_tab(self, state, section):
        with self.batch():
            state.section = self.section = section
            tab = self.views.get(state.source, {}).get("tabs", {}).get(section, {})
            for key, default in TAB_DEFAULTS.items():
                saved = tab.get(key, default)
                setattr(state, key, saved if type(saved) is type(default) else default)
            prefix = state.source + ":"
            for field in ("selected", "scroll_asset"):
                key = getattr(state, field)
                if key and state.source != "ALL" and not key.startswith(prefix):
                    setattr(state, field, prefix + key)

    def load_library(self, state, default_section):
        with self.batch():
            self.source = state.source
            saved = self.views.get(self.source, {})
            section = saved.get("section")
            if section not in ASSET_TABS:
                section = default_section()
            preferred = saved.get("preferred_section")
            state.preferred_section = preferred if preferred in ASSET_TABS else section
            for key in LIBRARY_FIELDS:
                setattr(state, key, bool(saved.get(key)))
            self.load_tab(state, section)

    def restore(self, state, values, sources, enabled, default_section):
        saved_favorites = values.get("favorites")
        self.favorites = {key for key in saved_favorites if isinstance(key, str)} if isinstance(saved_favorites, list) else set()
        saved_views = values.get("libraries")
        self.views = {key: read_library_view(view) for key, view in saved_views.items()
                      if isinstance(view, dict)} if isinstance(saved_views, dict) else {}
        source = values.get("source", "ALL")
        if not isinstance(source, str):
            source = "ALL"
        if source in sources and source not in self.views and "section" in values:
            self.views[source] = read_library_view(values)
        with self.batch():
            state.source = source if source in enabled else "ALL"
            self.load_library(state, default_section)

    def switch_tab(self, state):
        self.save_view(state)
        state.preferred_section = state.section
        self.load_tab(state, state.section)

    def switch_library(self, state, default_section):
        self.save_view(state)
        self.load_library(state, default_section)

    def reconcile_tab(self, state, sections):
        preferred = state.preferred_section or state.section
        target = preferred if preferred in sections else state.section if state.section in sections else sections[0]
        if state.section != target:
            self.save_view(state)
            state.preferred_section = preferred
            self.load_tab(state, target)

    def reset_results(self, state):
        with self.batch():
            state.scroll_asset = state.selected = ""
            state.scroll_index = 0

    def set_category(self, state, value):
        with self.batch():
            self.reset_results(state)
            state.category = value

    def toggle_favorite(self, state, key):
        if key in self.favorites:
            self.favorites.remove(key)
            if state.favorites_only and state.selected == key:
                with self.batch():
                    state.selected = ""
        else:
            self.favorites.add(key)

    def remap_keys(self, state, aliases):
        changed = False
        with self.batch():
            for field in ("selected", "scroll_asset"):
                key = getattr(state, field, "")
                if key in aliases:
                    setattr(state, field, aliases[key])
                    changed = True
            for view in self.views.values():
                for tab in view["tabs"].values():
                    for field in ("selected", "scroll_asset"):
                        if tab.get(field) in aliases:
                            tab[field] = aliases[tab[field]]
                            changed = True
            for key in self.favorites.intersection(aliases):
                self.favorites.remove(key)
                self.favorites.add(aliases[key])
                changed = True
        return changed


def view_key(state):
    return (state.source, state.section, state.category, state.search, state.favorites_only,
            state.poly_local_only, state.show_hidden)


def anchor_index(state, matches):
    key, index = state.scroll_asset, state.scroll_index
    if key and (index >= len(matches) or matches[index]["_key"] != key):
        return next((i for i, asset in enumerate(matches) if asset["_key"] == key), index)
    return index


def selected_asset(state, matches, by_id):
    asset = by_id.get(state.selected)
    return asset if asset and asset in matches else None


def select(state, key, by_id):
    asset = by_id.get(key)
    if asset and state.selected != key:
        state.selected = key
    return asset
