"""GPU browser theme editor and its isolated draft."""

from colorsys import hsv_to_rgb, rgb_to_hsv
from dataclasses import replace

import numpy as np

from . import theme
from .search_field import SearchField


def fraction(value):
    return max(0.0, min(1.0, value))


def hex_color(rgb):
    return "#" + "".join(f"{round(channel*255):02X}" for channel in rgb[:3])


class ThemeEditor:
    def __init__(self, colors):
        self.palette = theme.palette_from(colors)
        self.layout = theme.layout_from(colors)
        self.tab = "COLORS"
        self.role = "panel"
        self.hex_field = SearchField()
        self.swatches = ()
        self.swatch_size = 0
        self.select_role(self.role)

    def select_role(self, role):
        self.role = role
        self.hsv = rgb_to_hsv(*getattr(self.palette, role)[:3])
        self.blur_hex()

    def blur_hex(self):
        self.hex_field.blur()
        self.search = hex_color(getattr(self.palette, self.role))

    def reset(self):
        self.palette, self.layout = theme.DEFAULT_PALETTE, theme.DEFAULT_LAYOUT
        self.select_role(self.role)

    def toggle_library(self):
        self.layout = replace(self.layout, show_library=not self.layout.show_library)

    def set_rgb(self, rgb):
        self.palette = replace(self.palette, **{self.role: (*rgb, getattr(self.palette, self.role)[3])})

    def accept_hex(self):
        value = self.search.strip().removeprefix("#")
        if len(value) != 6 or any(char not in "0123456789ABCDEFabcdef" for char in value):
            return
        rgb = tuple(int(value[index:index+2], 16)/255 for index in (0, 2, 4))
        hue, sat, brightness = rgb_to_hsv(*rgb)
        self.hsv = (hue if sat else self.hsv[0], sat, brightness)
        self.set_rgb(rgb)

    def drag(self, control, rect, x, y):
        left, bottom, width, height = rect
        value = fraction((x-left)/width)
        hue, sat, light = self.hsv
        if control == "sv":
            self.hsv = (hue, value, fraction((y-bottom)/height))
        elif control == "hue":
            self.hsv = (value, sat, light)
        elif control == "saturation":
            self.hsv = (hue, value, light)
        elif control == "value":
            self.hsv = (hue, sat, value)
        else:
            _, low, high = theme.LAYOUT_FIELDS[control]
            self.layout = replace(self.layout, **{control: round(low + value*(high-low))})
            return
        self.set_rgb(hsv_to_rgb(*self.hsv))
        self.blur_hex()

    def draw(self, overlay, left, right, top, bottom):
        s = overlay.scale
        save_y = bottom+14*s
        overlay.button((right-68*s, save_y, 68*s, 27*s), "Save", "theme_save", active=True)
        overlay.button((right-144*s, save_y, 68*s, 27*s), "Cancel", "theme_cancel")
        overlay.button((left, save_y, 65*s, 27*s), "Reset", "theme_reset")
        if right-left < 465*s or top-bottom < 400*s:
            overlay.label(left, top-75*s, "Enlarge the browser to edit the theme.", color=overlay.palette.muted)
            return
        width = min(320*s, (right-left)*.46)
        y = top-72*s
        for index, (tab, label) in enumerate((("COLORS", "Colors"), ("LAYOUT", "Layout & Captions"))):
            overlay.button((left+index*83*s, y, (79 if index == 0 else 126)*s, 24*s), label, "theme_tab", tab,
                           active=tab == self.tab)
        y -= 32*s
        if self.tab == "COLORS":
            self.draw_colors(overlay, left, y, width, bottom)
        else:
            self.draw_layout(overlay, left, y, width)
        self.draw_sample(overlay, left+width+16*s, right, top-48*s, save_y+41*s)

    def draw_colors(self, overlay, left, y, width, bottom):
        s = overlay.scale
        column = (width-4*s)/2
        for index, (role, label) in enumerate(theme.COLOR_LABELS.items()):
            row, col = divmod(index, 2)
            x = left+col*(column+4*s)
            floor = y-row*24*s
            overlay.button((x, floor, column, 22*s), "", "theme_role", role, active=role == self.role)
            overlay.rect((x+5*s, floor+4*s, 14*s, 14*s), getattr(self.palette, role), 3*s)
            overlay.label(x+23*s, floor+7*s, label, 10, overlay.palette.text, column-25*s)
        y -= 5*24*s
        hex_y = bottom+49*s
        sliders_y = hex_y+29*s
        picker_y = sliders_y+66*s
        picker = (left, picker_y, width, min(145*s, y-picker_y))
        if picker[3] < 20*s:
            return
        hue, sat, value = self.hsv
        x, floor, w, h = picker
        for i in range(12):
            low, high = i/12, (i+1)/12
            overlay.gradient((x, floor+low*h, w, (high-low)*h), (
                (*hsv_to_rgb(hue, 0, low), 1), (*hsv_to_rgb(hue, 1, low), 1),
                (*hsv_to_rgb(hue, 1, high), 1), (*hsv_to_rgb(hue, 0, high), 1),
            ))
        overlay.hits.append((picker, "theme_drag", ("sv", picker)))
        self.marker(overlay, x+sat*w, floor+value*h)
        for index, (control, label, amount) in enumerate((
                ("hue", f"Hue  {round(hue*360)}°", hue),
                ("saturation", f"Saturation  {round(sat*100)}%", sat),
                ("value", f"Value  {round(value*100)}%", value))):
            slider_y = sliders_y+(2-index)*21*s
            rect = (left, slider_y, width, 19*s)
            overlay.button(rect, label, "theme_drag", (control, rect))
            self.draw_slider_track(overlay, rect, control, amount)
        overlay.label(left, hex_y+7*s, "Hex", color=overlay.palette.muted)
        overlay.draw_search((left+33*s, hex_y, width-33*s, 23*s), self.search, "#RRGGBB",
                            field=self.hex_field, command="theme_hex")

    def draw_slider_track(self, overlay, rect, control, amount):
        left, y, width, _ = rect
        s = overlay.scale
        x, width = left+4*s, width-8*s
        bottom = y+2*s
        hue, sat, _ = self.hsv
        if control == "hue":
            steps = tuple((*hsv_to_rgb(i/6, 1, 1), 1) for i in range(7))
        elif control == "saturation":
            steps = ((1, 1, 1, 1), (*hsv_to_rgb(hue, 1, 1), 1))
        else:
            steps = ((0, 0, 0, 1), (*hsv_to_rgb(hue, sat, 1), 1))
        step_width = width/(len(steps)-1)
        for i, (low, high) in enumerate(zip(steps, steps[1:])):
            overlay.gradient((x+i*step_width, bottom, step_width, 3*s), (low, high, high, low))
        overlay.rect((x+amount*width-s, bottom, 2*s, 5*s), (1, 1, 1, 1))

    @staticmethod
    def marker(overlay, x, y):
        s = overlay.scale
        overlay.rect((x-5*s, y-5*s, 10*s, 10*s), (0, 0, 0, 1), 5*s)
        overlay.rect((x-4*s, y-4*s, 8*s, 8*s), (1, 1, 1, 1), 4*s)

    def draw_layout(self, overlay, left, y, width):
        s = overlay.scale
        for name, (label, low, high) in theme.LAYOUT_FIELDS.items():
            value = getattr(self.layout, name)
            rect = (left, y-25*s, width, 23*s)
            overlay.label(left, y+5*s, label, color=overlay.palette.text)
            overlay.button(rect, str(value), "theme_drag", (name, rect))
            overlay.rect((left, rect[1], width*(value-low)/(high-low), 2*s), overlay.palette.accent)
            y -= 54*s
        overlay.button((left, y-22*s, width, 24*s), "Show Library Name", "theme_library",
                       active=self.layout.show_library)

    def draw_sample(self, overlay, left, right, top, bottom):
        s = overlay.scale
        p = self.palette
        width = right-left
        overlay.label(left, top-13*s, "Live Preview", color=overlay.palette.text)
        top -= 23*s
        overlay.rect((left, bottom, width, top-bottom), p.border, 9*s)
        overlay.rect((left+s, bottom+s, width-2*s, top-bottom-2*s), (*p.panel[:3], 1), 8*s)
        x = left+9*s
        overlay.rect((x, top-24*s, 3*s, 14*s), p.accent, 1.5*s)
        overlay.label(x+8*s, top-22*s, "GreyBrowser", 13, p.text)
        overlay.rect((x, top-55*s, width-18*s, 23*s), p.surface, 4*s)
        overlay.label(x+6*s, top-47*s, "Search assets", 10, p.muted)
        overlay.rect((x, top-81*s, 68*s, 20*s), p.selected, 4*s)
        overlay.label(x+6*s, top-74*s, "Materials", 10, p.selected_text)
        gap = self.layout.gap
        card_width = (width-18*s-2*gap)/3
        caption = self.layout.caption_height(True)*s
        card_top = top-88*s
        height = min(card_width+caption, card_top-bottom-9*s)
        size = 1024 if card_width > 512 else 512
        if size > self.swatch_size:
            self.swatches = tuple(overlay.upload_thumbnail(None, material_sample(tint, size))
                                  for tint in ((186, 196, 209), (203, 140, 99), (131, 175, 166)))
            self.swatch_size = size
        for index, name in enumerate(("Concrete", "Copper", "Ceramic")):
            rect = (x+index*(card_width+gap), card_top-height, card_width, height)
            thumb, radius = overlay.card_background(rect, caption, p, self.layout, index == 1, index == 2)
            if self.swatches[index] and thumb[2] > 0 and thumb[3] > 0:
                overlay.draw_thumbnail(self.swatches[index], thumb, radius)
            overlay.card_caption(rect, caption, name, "Sample", p, self.layout, index == 1)
            if card_width >= 48*s:
                overlay.draw_card_icon((rect[0]+4*s, card_top-22*s, 18*s, 18*s),
                                       "★" if index == 1 else "☆", p, active=index == 1,
                                       text_color=p.accent if index == 1 else None)
                overlay.draw_card_icon((rect[0]+card_width-22*s, card_top-22*s, 18*s, 18*s), "i", p)


def material_sample(tint, size):
    axis = np.linspace(-1, 1, size, dtype=np.float32)/.86
    y, x = axis[:, None], axis[None, :]
    r2 = x*x+y*y
    z = np.sqrt(np.maximum(0, 1-r2))
    light = np.maximum(0, -.42*x+.48*y+.77*z)
    shade = .24+.69*light+.28*light**24
    pixels = np.zeros((size, size, 4), dtype=np.uint8)
    alpha = np.clip((1-r2)*size*.22+.5, 0, 1)
    pixels[..., :3] = np.clip((shade*alpha)[..., None]*tint, 0, 255).astype(np.uint8)
    pixels[..., 3] = np.rint(alpha*255).astype(np.uint8)
    return size, size, pixels.tobytes()
