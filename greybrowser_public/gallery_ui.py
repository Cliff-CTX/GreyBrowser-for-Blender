"""Preview gallery images, window state, and navigation."""

import bpy
import bpy.utils.previews
import numpy as np

galleries = {}


def gallery_image(gallery, file):
    name = str(file.path)
    if name in gallery.previews:
        if gallery.revisions.get(name) == file.revision:
            return gallery.previews[name]
        del gallery.previews[name]
        gallery.revisions.pop(name, None)
    try:
        image = bpy.data.images.load(name, check_existing=False)
    except (OSError, RuntimeError):
        return None
    try:
        width, height = image.size
        if not width or not height:
            return None
        if max(width, height) > gallery.pixel_limit:
            ratio = gallery.pixel_limit / max(width, height)
            image.scale(max(1, round(width * ratio)), max(1, round(height * ratio)))
            width, height = image.size
        pixels = np.empty(width * height * 4, dtype=np.float32)
        image.pixels.foreach_get(pixels)
        preview = gallery.previews.new(name)
        preview.image_size = (width, height)
        preview.image_pixels_float.foreach_set(pixels)
        gallery.revisions[name] = file.revision
        return preview
    finally:
        bpy.data.images.remove(image)


def refresh_gallery(gallery):
    for field in ("region", "full_region"):
        region = getattr(gallery, field, None)
        if region:
            try:
                region.tag_refresh_ui()
            except ReferenceError:
                setattr(gallery, field, None)


def close_gallery(gallery):
    if galleries.get(gallery.window) is gallery:
        del galleries[gallery.window]
    if gallery.previews is not None:
        bpy.utils.previews.remove(gallery.previews)
        gallery.previews = None


def close_galleries():
    for gallery in list(galleries.values()):
        close_gallery(gallery)


def gallery_preview(gallery):
    from . import asset_catalog, asset_preview_ref, by_id, preview_cache

    if gallery.previews is None:
        return None
    current = by_id.get(gallery.asset["_key"])
    if current is None or asset_catalog(current).root != gallery.root:
        return None
    try:
        file = (preview_cache.reference(gallery.generated) if getattr(gallery, "generated", None) else None)
        if file is None:
            file = asset_preview_ref(current)
    except (OSError, ValueError):
        return None
    return gallery_image(gallery, file) if file else None


def gallery_size(context, pixels):
    scale = context.preferences.system.ui_scale
    return max(1, min(pixels / scale, context.window.height / scale - 125,
                      context.window.width / scale - 65))


def invoke_gallery_popup(operator, context, event, size, controls):
    scale = context.preferences.system.ui_scale
    width = int(size + 26)
    height = size + controls
    x = round((context.window.width - width * scale) / 2)
    y = round((context.window.height + height * scale) / 2)
    try:
        context.window.cursor_warp(x, y)
        return context.window_manager.invoke_popup(operator, width=width)
    finally:
        if event:
            context.window.cursor_warp(event.mouse_x, event.mouse_y)

