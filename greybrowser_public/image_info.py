"""Read dimensions and precision from local image headers."""

import re
import struct


SOF_MARKERS = {192, 193, 194, 195, 197, 198, 199, 201, 202, 203, 205, 206, 207}


def dimensions(data, suffix):
    if data.startswith(b"\x89PNG\r\n\x1a\n") and data[12:16] == b"IHDR":
        width, height, bits, mode = struct.unpack_from(">IIBB", data, 16)
        return width, height, f"{bits}-bit " + ("index" if mode == 3 else "per channel")
    if data.startswith(b"\xff\xd8"):
        offset = 2
        while offset + 4 <= len(data) and data[offset] == 255:
            marker = data[offset + 1]
            if marker == 255:
                offset += 1
                continue
            length = int.from_bytes(data[offset + 2:offset + 4], "big")
            if length < 2 or marker == 218:
                break
            if marker in SOF_MARKERS:
                bits, height, width = struct.unpack_from(">BHH", data, offset + 4)
                return width, height, f"{bits}-bit per channel"
            offset += 2 + length
    if data.startswith(b"\x76\x2f\x31\x01"):
        return exr_dimensions(data)
    if data.startswith((b"#?RADIANCE", b"#?RGBE")):
        size = re.search(rb"(?m)^[+-]Y (\d+) [+-]X (\d+)\r?$", data)
        if size:
            return int(size[2]), int(size[1]), "RGBE"
    if data[:4] in {b"II*\x00", b"MM\x00*"}:
        return tiff_dimensions(data)
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return webp_dimensions(data)
    if suffix == ".tga":
        width, height, bits = struct.unpack_from("<HHB", data, 12)
        return width, height, f"{bits}-bit per pixel"
    return None, None, ""


def exr_dimensions(data):
    offset = 8
    width = height = None
    precision = set()
    while offset < len(data) and data[offset]:
        end = data.index(0, offset)
        name = data[offset:end]
        offset = data.index(0, end + 1) + 1
        size, = struct.unpack_from("<I", data, offset)
        offset += 4
        field = data[offset:offset + size]
        if len(field) != size:
            break
        if name == b"dataWindow":
            xmin, ymin, xmax, ymax = struct.unpack("<4i", field)
            width, height = xmax - xmin + 1, ymax - ymin + 1
        elif name == b"channels":
            channel = 0
            while channel < size and field[channel]:
                channel = field.index(0, channel) + 1
                pixel_type, = struct.unpack_from("<i", field, channel)
                label = {0: "32-bit uint", 1: "16-bit float", 2: "32-bit float"}.get(pixel_type)
                if label:
                    precision.add(label)
                channel += 16
        offset += size
    return width, height, ", ".join(sorted(precision))


def tiff_dimensions(data, stream=None):
    endian = "<" if data[:2] == b"II" else ">"
    offset, = struct.unpack_from(endian + "I", data, 4)

    def read(address, size):
        if address + size <= len(data):
            return data[address:address + size]
        if stream:
            stream.seek(address)
            return stream.read(size)
        return b""

    count, = struct.unpack(endian + "H", read(offset, 2))
    if count > 4096:
        return None, None, ""
    fields = read(offset + 2, count * 12)
    values = {}
    for entry in range(count):
        start = 12 * entry
        if start + 12 > len(fields):
            break
        tag, kind, length = struct.unpack_from(endian + "HHI", fields, start)
        if tag not in {256, 257, 258, 339} or kind not in {3, 4} or not length:
            continue
        size = 2 if kind == 3 else 4
        packed = fields[start + 8:start + 8 + size]
        if length * size > 4:
            address, = struct.unpack_from(endian + "I", fields, start + 8)
            packed = read(address, size)
        if len(packed) == size:
            values[tag], = struct.unpack(endian + ("H" if kind == 3 else "I"), packed)
    bits = values.get(258)
    detail = "float" if values.get(339) == 3 else "per channel"
    return values.get(256), values.get(257), f"{bits}-bit {detail}" if bits else ""


def webp_dimensions(data):
    kind = data[12:16]
    if kind == b"VP8X" and len(data) >= 30:
        return (int.from_bytes(data[24:27], "little") + 1,
                int.from_bytes(data[27:30], "little") + 1, "8-bit per channel")
    if kind == b"VP8L" and len(data) >= 25 and data[20] == 47:
        size = int.from_bytes(data[21:25], "little")
        return (size & 16383) + 1, ((size >> 14) & 16383) + 1, "8-bit per channel"
    if kind == b"VP8 " and data[23:26] == b"\x9d\x01\x2a":
        width, height = struct.unpack_from("<HH", data, 26)
        return width & 16383, height & 16383, "8-bit per channel"
    return None, None, ""


def inspect(path):
    unknown = "-"
    try:
        size = path.stat().st_size
        with path.open("rb") as stream:
            data = stream.read(65_536)
            try:
                if data[:4] in {b"II*\x00", b"MM\x00*"}:
                    width, height, bits = tiff_dimensions(data, stream)
                else:
                    width, height, bits = dimensions(data, path.suffix.lower())
            except (ValueError, struct.error):
                width, height, bits = None, None, None
    except OSError:
        return path.name, unknown, unknown, "Unavailable"
    disk = f"{size / 1048576:.2f} MiB" if size >= 1048576 else f"{size / 1024:.1f} KiB"
    return path.name, f"{width} x {height}" if width and height else unknown, bits or unknown, disk
