"""Flat and shaded-sphere thumbnails for local PBR files."""

import hashlib
import json
from pathlib import Path
import struct
import zlib

import imbuf
import numpy as np

from . import library, local_sources, material_thumbnail

SIZE = 192
VERSION = 2
PNG_MARKER = b"GreyBrowser\0"


def material_paths(asset, root=None):
    if root is not None and asset.get("sidecar") and asset["id"].startswith("quixel:"):
        _, maps, _, _, _ = local_sources.resolve_bridge(root, asset, 1)
        return {role: path.relative_to(root).as_posix() for role, path in maps.items()}
    return asset.get("files", {})


def source_name(asset):
    if asset["section"] == "materials":
        return material_paths(asset).get("Base Color") or asset.get("source_file") or asset.get("sidecar")
    return asset.get("image")


def destination(cache, asset, style, *, size=SIZE):
    source = source_name(asset)
    if not source or asset.get("preview"):
        return None
    style = style if asset["section"] == "materials" else "FLAT"
    digest = hashlib.sha256(f"{source}:{style}:{size}:{asset['id']}".encode()).hexdigest()[:24]
    return cache / f"generated-v{VERSION}" / f"{style.lower()}-{digest}.png"


def legacy_destination(cache, asset, style):
    if asset["section"] == "materials":
        source = asset.get("files", {}).get("Base Color") or asset.get("source_file")
    else:
        source, style = asset.get("image"), "FLAT"
    if source:
        digest = hashlib.sha256(f"{source}:{style}".encode()).hexdigest()[:24]
        return cache / "generated-v1" / f"{style.lower()}-{digest}.png"
    return None


def source_stamp(root, asset, sphere, maps=None):
    names = {source_name(asset), asset.get("source_file")}
    if asset["section"] == "materials":
        maps = material_paths(asset, root) if maps is None else maps
        names.add(maps.get("Base Color"))
    if sphere:
        names.update(maps.values())
    stamp = []
    for name in sorted(name for name in names if name):
        path = local_sources.local_path(root, name)
        try:
            state = path.stat()
        except FileNotFoundError:
            stamp.append([name, 0, 0])
        else:
            stamp.append([name, state.st_mtime_ns, state.st_size])
    return stamp


def png_metadata(path):
    if path.is_symlink() or path.stat().st_nlink != 1:
        return None
    with path.open("rb") as file:
        header = file.read(37)
        if not header.startswith(b"\x89PNG\r\n\x1a\n"):
            return None
        length = int.from_bytes(header[33:37], "big")
        if not len(PNG_MARKER) <= length <= 65536 or file.read(4) != b"tEXt":
            return None
        payload = file.read(length)
    if not payload.startswith(PNG_MARKER):
        return None
    try:
        metadata = json.loads(payload[len(PNG_MARKER):])
        return metadata if isinstance(metadata, dict) else None
    except ValueError:
        return None


def current(root, asset, output):
    metadata = png_metadata(output)
    return bool(metadata and metadata.get("version") == VERSION
                and metadata.get("inputs") == source_stamp(root, asset, metadata.get("style") == "SPHERE"))


def candidates(libraries, style, allow_hdr, overwrite=False):
    result = []
    errors = []
    for source, root, cache, sections, mode, excluded in libraries:
        try:
            if not root.is_dir():
                raise FileNotFoundError(root)
            entries = library.read_index(cache)
            if entries is None:
                if source == "POLYHAVEN":
                    entries = [*local_sources.pbr_assets(root, poly_haven=True), *local_sources.poly_haven_hdris(root)]
                elif source == "QUIXEL":
                    entries = local_sources.scan(root, cache, source, mode, excluded)
                else:
                    entries = local_sources.pbr_assets(root, mode=mode, excluded=excluded)
            for asset in entries:
                if asset["section"] not in sections:
                    continue
                output = destination(cache, asset, style)
                if not output or (not allow_hdr and source_name(asset).lower().endswith((".exr", ".hdr"))):
                    continue
                if not overwrite:
                    try:
                        if output.is_file() and current(root, asset, output):
                            continue
                    except (OSError, ValueError):
                        pass  # The worker reports unusable inputs per asset.
                result.append((root, cache, asset))
        except (OSError, ValueError):
            errors.append(str(root))
    return result, errors


def write_png(path, pixels, metadata):
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    height, width = pixels.shape[:2]
    header = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    rows = b"".join(b"\0" + row.tobytes() for row in pixels)
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
                     + chunk(b"tEXt", PNG_MARKER + json.dumps(metadata).encode("ascii"))
                     + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


def thumbnail_pixels(source, target):
    picture = imbuf.load(str(source))
    if picture is None:
        raise ValueError(f"Could not read {source.name}")
    try:
        width, height = picture.size
        if not width or not height or not hasattr(picture, "with_buffer"):
            raise ValueError("This image cannot be read by the Blender preview generator")
        ratio = min(1, target / max(width, height))
        if ratio < 1:
            picture.resize((max(1, round(width * ratio)), max(1, round(height * ratio))), method="BILINEAR")
        picture.convert_buffer_type("BYTE")
        with picture.with_buffer() as buffer:
            return np.asarray(buffer)[::-1].copy()
    finally:
        picture.free()


def generate(root, cache, asset, style, overwrite=False, size=SIZE):
    output = destination(cache, asset, style, size=size)
    if output is None:
        return None
    if (cache.resolve().is_relative_to(root.resolve()) or output.parent.resolve() != output.parent.absolute()):
        raise ValueError("Thumbnail cache is redirected or inside the asset library")
    if output.exists() or output.is_symlink():
        if png_metadata(output) is None:
            raise ValueError("Thumbnail cache entry is not owned by GreyBrowser")
        if not overwrite and current(root, asset, output):
            return None

    relative = source_name(asset)
    source = local_sources.local_path(root, relative)
    sphere = style == "SPHERE" and asset["section"] == "materials"
    params = asset.get("meta", {}).get("params") or {}
    material = asset["section"] == "materials"
    maps = material_paths(asset, root) if material else {}
    inputs = source_stamp(root, asset, sphere, maps)
    pixels = None
    if not material or "Base Color" in maps:
        try:
            if material:
                source = local_sources.local_path(root, maps["Base Color"])
            pixels = thumbnail_pixels(source, 2*size if sphere else size)
        except (OSError, RuntimeError, ValueError):
            if not material:
                raise
    if pixels is None:
        values = params.get("standard_surface") or {}
        color = values.get("base_color", (.5, .5, .5))
        if isinstance(color, dict):
            color = [color.get(channel, .5) for channel in "rgb"]
        linear = np.clip(color[:3], 0, 1)
        srgb = np.where(linear <= .0031308, 12.92*linear, 1.055*linear**(1/2.4)-.055)
        pixels = np.empty((1 if sphere else size, 1 if sphere else size, 4), dtype=np.uint8)
        pixels[..., :3] = np.rint(255*srgb)
        pixels[..., 3] = 255
    if sphere:
        roles = {"Roughness", "Metallic", "Normal", "Normal GL", "Normal DX", "Height", "Coat Weight",
                 "Coat Tint", "Coat Roughness", "Coat Normal", "Sheen Weight", "Sheen Tint", "Sheen Roughness",
                 "Transmission Weight", "Transmission Color", "Subsurface Weight", "Subsurface Color"}
        images = {}
        for role, name in maps.items():
            if role in roles:
                try:
                    images[role] = thumbnail_pixels(local_sources.local_path(root, name), 2*size)
                except (OSError, RuntimeError, ValueError):
                    continue
        pixels = material_thumbnail.render(pixels, images, params, size)
    if inputs != source_stamp(root, asset, sphere, maps):
        raise ValueError("The material inputs changed during thumbnail generation")
    output.parent.mkdir(parents=True, exist_ok=True)
    metadata = {"source": relative, "inputs": inputs, "style": "SPHERE" if sphere else "FLAT", "version": VERSION}
    library.atomic_write(output.parent, output, lambda temp: write_png(temp, pixels, metadata))
    return output
