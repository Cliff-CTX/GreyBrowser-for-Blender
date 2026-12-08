"""GreyBrowser's shared GPU palette and card layout."""

from dataclasses import dataclass

import bpy
from bpy.props import BoolProperty, FloatVectorProperty, IntProperty


THEME_LABEL = "GreyBrowser Theme"


@dataclass(frozen=True)
class BrowserPalette:
    panel: tuple = (0.055, 0.063, 0.085, 0.99)
    surface: tuple = (0.087, 0.101, 0.135, 1)
    border: tuple = (0.17, 0.19, 0.25, 1)
    text: tuple = (0.93, 0.94, 0.98, 1)
    muted: tuple = (0.61, 0.66, 0.75, 1)
    accent: tuple = (0.46, 0.42, 0.91, 1)
    selected: tuple = (0.23, 0.20, 0.41, 1)
    selected_text: tuple = (0.93, 0.94, 0.98, 1)
    hover: tuple = (0.17, 0.19, 0.25, 1)
    card_icon: tuple = (0.087, 0.101, 0.135, 1)

    @classmethod
    def from_theme(cls, theme):
        menu = theme.wcol_menu_back
        button = theme.wcol_regular
        text = (*menu.text, 1)
        surface = (*menu.inner[:3], 1)
        return cls(panel=surface, surface=(*button.inner[:3], 1), border=tuple(menu.outline), text=text,
                   muted=tuple(.75*a+.25*b for a, b in zip(text, surface)),
                   accent=(*button.inner_sel[:3], 1), selected=(*button.inner_sel[:3], 1),
                   selected_text=(*button.text_sel, 1), hover=tuple(menu.outline))


DEFAULT_PALETTE = BrowserPalette()
COLOR_LABELS = {
    "panel": "Background",
    "surface": "Cards and Controls",
    "border": "Borders",
    "text": "Text",
    "muted": "Secondary Text",
    "accent": "Accent",
    "selected": "Selection",
    "selected_text": "Selected Text",
    "hover": "Hover",
    "card_icon": "Card Icon Background",
}


@dataclass(frozen=True)
class CardLayout:
    gap: int = 2
    radius: int = 0
    padding: int = 0
    caption_size: int = 11
    show_library: bool = True

    def caption_height(self, show_source):
        return 27 + (14 if show_source and self.show_library else 0) + (self.caption_size - 11)


DEFAULT_LAYOUT = CardLayout()
LAYOUT_FIELDS = {
    "gap": ("Card Gap", 0, 20),
    "radius": ("Corner Radius", 0, 24),
    "padding": ("Thumbnail Padding", 0, 24),
    "caption_size": ("Caption Text Size", 9, 20),
}


def palette_from(colors):
    return BrowserPalette(**{
        name: (*getattr(colors, name), getattr(DEFAULT_PALETTE, name)[3]) for name in COLOR_LABELS
    })


def layout_from(colors):
    return CardLayout(**{name: getattr(colors, name) for name in (*LAYOUT_FIELDS, "show_library")})


class GREYBROWSER_ThemeColors(bpy.types.PropertyGroup):
    __annotations__ = {
        name: FloatVectorProperty(name=label, size=3, subtype="COLOR_GAMMA", min=0, max=1,
                                  default=getattr(DEFAULT_PALETTE, name)[:3])
        for name, label in COLOR_LABELS.items()
    }
    __annotations__.update({
        name: IntProperty(name=label, min=low, max=high, default=getattr(DEFAULT_LAYOUT, name))
        for name, (label, low, high) in LAYOUT_FIELDS.items()
    })
    show_library: BoolProperty(name="Show Library Name", default=True)


def save_theme(destination, palette, layout):
    for name in COLOR_LABELS:
        setattr(destination, name, getattr(palette, name)[:3])
    for name in (*LAYOUT_FIELDS, "show_library"):
        setattr(destination, name, getattr(layout, name))
