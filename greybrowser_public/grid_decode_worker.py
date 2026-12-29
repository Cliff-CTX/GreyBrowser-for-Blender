"""Decode Blender previews for the GPU grid in a background process."""

import json
from pathlib import Path
import struct
import sys
from time import monotonic, sleep

import bpy.utils.previews
import numpy as np
import imbuf

HEADER = struct.Struct("<II")
MAX_EDGE = 384


def preview_pixels(preview, edge=MAX_EDGE):
    width, height = preview.image_size
    if not width or not height:
        return None
    packed = np.empty(width*height, dtype=np.int32)
    preview.image_pixels.foreach_get(packed)
    step = max(1, (max(width, height)+edge-1)//edge)
    return packed.view(np.uint8).reshape(height, width, 4)[::step, ::step]


def decode_source(path, edge, stream, previews):
    picture = None
    try:
        picture = imbuf.load(path)
        w, h = picture.size
        scale = min(1, edge / max(w, h))
        if scale < 1:
            picture.resize((max(1, round(w*scale)), max(1, round(h*scale))), method="BILINEAR")
        picture.convert_buffer_type("BYTE")
        with picture.with_buffer() as data:
            # ImBuf is top-down. GPU texture coordinates start at the bottom.
            pixels = np.asarray(data)[::-1]
            h, w, channels = pixels.shape
            if channels != 4 or pixels.dtype != np.uint8:
                raise ValueError("Unsupported buffer")
            stream.write(HEADER.pack(w, h))
            stream.write(pixels.tobytes())
    except (RuntimeError, ValueError, OSError, TypeError, AttributeError, ZeroDivisionError):
        # Blender versions without ImBuf.with_buffer still expose preview pixels.
        decode(path, stream, previews, edge)
    finally:
        if picture:
            picture.free()


def decode(path, stream, previews, edge=MAX_EDGE):
    try:
        pixels = preview_pixels(previews.load(path, path, "IMAGE"), edge)
        if pixels is not None:
            height, width = pixels.shape[:2]
            stream.write(HEADER.pack(width, height))
            stream.write(pixels.tobytes())
            return
    except (OSError, RuntimeError, ValueError):
        pass
    finally:
        if path in previews:
            del previews[path]
    stream.write(HEADER.pack(0, 0))


def main(root):
    request = root / "request.json"
    response = root / "pixels"
    draft = response.with_suffix(".tmp")
    previews = bpy.utils.previews.new()
    idle_deadline = monotonic() + 8
    try:
        while monotonic() < idle_deadline:
            if not request.is_file():
                sleep(.004 if idle_deadline - monotonic() > 7.75 else .04)
                continue
            paths = json.loads(request.read_text(encoding="utf-8"))
            request.unlink()
            with draft.open("wb") as stream:
                for path in paths:
                    if isinstance(path, list):
                        decode_source(*path, stream, previews)
                    else:
                        decode(path, stream, previews)
            draft.replace(response)
            idle_deadline = monotonic() + 8
    finally:
        bpy.utils.previews.remove(previews)


if __name__ == "__main__":
    main(Path(sys.argv[-1]))
