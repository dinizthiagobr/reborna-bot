"""Extract the detailed Classic radar atlas from the installed client."""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import struct
from dataclasses import dataclass
from pathlib import Path

try:
    from PIL import Image
except ImportError:
    Image = None

ROOT = Path(__file__).resolve().parents[1]
DOWNLOADS_DIRECTORY = ROOT / ".l2c1" / "downloads"
RADAR_MAP_PATH = DOWNLOADS_DIRECTORY / "c1-radar-map-classic.png"
RADAR_MAP_METADATA_PATH = DOWNLOADS_DIRECTORY / "c1-radar-map-classic.json"
RADAR_MAP_SIZE = (5120, 4096)
RADAR_WORLD_UNITS_PER_PIXEL = 128
# Calibrated against the client radar and the southwest Elven Village bridge.
RADAR_MAP_ORIGIN = (-313088, -248896)
RADAR_MAP_BOUNDS = (
    *RADAR_MAP_ORIGIN,
    RADAR_MAP_ORIGIN[0] + RADAR_MAP_SIZE[0] * RADAR_WORLD_UNITS_PER_PIXEL,
    RADAR_MAP_ORIGIN[1] + RADAR_MAP_SIZE[1] * RADAR_WORLD_UNITS_PER_PIXEL,
)
RADAR_TILE_SIZE = 1024
RADAR_TILE_COLUMNS = 5
RADAR_TILE_COUNT = 20
RADAR_CACHE_VERSION = 1
_PACKAGE_TAG = 0x9E2A83C1
_CLASSIC_TILE = re.compile(r"^radarmap_(\d+)_classic$", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class _Export:
    name: str
    serial_size: int
    serial_offset: int


class _Reader:
    def __init__(self, data: bytes | bytearray, offset: int = 0) -> None:
        self.data = data
        self.offset = offset

    def read(self, size: int) -> bytes:
        end = self.offset + size
        if size < 0 or end > len(self.data):
            raise ValueError("Unexpected end of Unreal package.")

        value = bytes(self.data[self.offset:end])
        self.offset = end

        return value

    def byte(self) -> int:
        return self.read(1)[0]

    def uint16(self) -> int:
        return struct.unpack("<H", self.read(2))[0]

    def int32(self) -> int:
        return struct.unpack("<i", self.read(4))[0]

    def uint32(self) -> int:
        return struct.unpack("<I", self.read(4))[0]

    def compact_index(self) -> int:
        first = self.byte()
        negative = bool(first & 0x80)
        value = first & 0x3F
        shift = 6

        if first & 0x40:
            while True:
                current = self.byte()
                value |= (current & 0x7F) << shift
                shift += 7

                if not current & 0x80:
                    break

                if shift > 34:
                    raise ValueError("Invalid Unreal compact index.")

        return -value if negative else value


def radar_package_path() -> Path:
    system = Path(os.environ.get("C1BOT_CLIENT_DIRECTORY", ROOT / "Legacy" / "system"))

    return system.parent / "SysTextures" / "L2_RadarMap.utx"


def ensure_radar_map() -> Path:
    """Generate the cached atlas when it is missing or its source changed."""
    source = radar_package_path()
    metadata = _read_metadata()

    if RADAR_MAP_PATH.is_file() and _cache_matches_source(metadata, source):
        return RADAR_MAP_PATH

    if not source.is_file():
        raise FileNotFoundError(f"Detailed radar package not found: {source}")

    if Image is None:
        raise OSError("Install Pillow to generate the detailed radar map.")

    atlas = extract_classic_radar_atlas(source)
    DOWNLOADS_DIRECTORY.mkdir(parents=True, exist_ok=True)
    pending_image = RADAR_MAP_PATH.with_suffix(".tmp.png")
    pending_metadata = RADAR_MAP_METADATA_PATH.with_suffix(".tmp.json")
    source_stat = source.stat()
    source_digest = _sha256(source)
    cache_metadata = {
        "version": RADAR_CACHE_VERSION,
        "variant": "Classic",
        "source": str(source.resolve()),
        "source_size": source_stat.st_size,
        "source_mtime_ns": source_stat.st_mtime_ns,
        "source_sha256": source_digest,
        "image_size": list(RADAR_MAP_SIZE),
        "world_bounds": list(RADAR_MAP_BOUNDS),
        "world_units_per_pixel": RADAR_WORLD_UNITS_PER_PIXEL,
    }

    try:
        atlas.save(pending_image, format="PNG", optimize=True)
        pending_metadata.write_text(json.dumps(cache_metadata, indent=2) + "\n", encoding="utf-8")
        pending_image.replace(RADAR_MAP_PATH)
        pending_metadata.replace(RADAR_MAP_METADATA_PATH)
    finally:
        pending_image.unlink(missing_ok=True)
        pending_metadata.unlink(missing_ok=True)

    return RADAR_MAP_PATH


def extract_classic_radar_atlas(source: Path) -> Image.Image:
    """Decode a Lineage2Ver121 package and stitch its twenty Classic tiles."""
    if Image is None:
        raise OSError("Install Pillow to generate the detailed radar map.")

    package = _decode_lineage_121(source)
    names, exports = _package_tables(package)
    tile_exports = {}

    for export in exports:
        match = _CLASSIC_TILE.fullmatch(export.name)
        if match is None:
            continue

        tile_number = int(match.group(1))
        if not 1 <= tile_number <= RADAR_TILE_COUNT:
            continue

        tile_exports[tile_number] = export

    missing = sorted(set(range(1, RADAR_TILE_COUNT + 1)) - tile_exports.keys())
    if missing:
        raise ValueError(f"Radar package is missing Classic tiles: {missing}")

    atlas = Image.new("RGB", RADAR_MAP_SIZE)
    for tile_number, export in tile_exports.items():
        column = (tile_number - 1) % RADAR_TILE_COLUMNS
        row = (tile_number - 1) // RADAR_TILE_COLUMNS
        with _extract_dxt1_texture(package, names, export) as tile:
            atlas.paste(tile, (column * RADAR_TILE_SIZE, row * RADAR_TILE_SIZE))

    return atlas


def _decode_lineage_121(source: Path) -> bytearray:
    encrypted = source.read_bytes()
    header = "Lineage2Ver121".encode("utf-16le")
    if not encrypted.startswith(header) or len(encrypted) < len(header) + 20:
        raise ValueError("L2_RadarMap.utx is not a Lineage2Ver121 package.")

    filename = source.name.encode("ascii")
    key = sum(byte + 32 if 65 <= byte <= 90 else byte for byte in filename) & 0xFF
    translation = bytes(value ^ key for value in range(256))

    return bytearray(encrypted[len(header):-20].translate(translation))


def _package_tables(package: bytearray) -> tuple[list[str], list[_Export]]:
    reader = _Reader(package)
    if reader.uint32() != _PACKAGE_TAG:
        raise ValueError("Decoded radar file is not an Unreal package.")

    version = reader.uint32() & 0xFFFF
    if version != 123:
        raise ValueError(f"Unsupported radar package version: {version}")

    reader.uint32()
    name_count, name_offset = reader.int32(), reader.int32()
    export_count, export_offset = reader.int32(), reader.int32()
    reader.int32()
    reader.int32()
    names = _read_names(package, name_count, name_offset)
    exports = _read_exports(package, names, export_count, export_offset)

    return names, exports


def _read_names(package: bytearray, count: int, offset: int) -> list[str]:
    reader = _Reader(package, offset)
    names = []

    for _ in range(count):
        length = reader.compact_index()
        if length > 0:
            value = reader.read(length).rstrip(b"\0").decode("latin-1")
        elif length < 0:
            value = reader.read(-length * 2).decode("utf-16le").rstrip("\0")
        else:
            value = ""

        reader.uint32()
        names.append(value)

    return names


def _read_exports(package: bytearray, names: list[str], count: int, offset: int) -> list[_Export]:
    reader = _Reader(package, offset)
    exports = []

    for _ in range(count):
        try:
            reader.compact_index()
            reader.compact_index()
            reader.int32()
            name_index = reader.compact_index()
            reader.uint32()
            serial_size = reader.compact_index()
            serial_offset = reader.compact_index() if serial_size else 0
        except ValueError:
            # This client advertises two trailing exports whose table records are absent.
            if reader.offset == len(package):
                break

            raise

        if not 0 <= name_index < len(names):
            raise ValueError("Radar package contains an invalid export name.")

        exports.append(_Export(names[name_index], serial_size, serial_offset))

    return exports


def _extract_dxt1_texture(package: bytearray, names: list[str], export: _Export) -> Image.Image:
    reader = _Reader(package, export.serial_offset)
    export_end = export.serial_offset + export.serial_size
    _skip_properties(reader, names)
    mip_count = reader.compact_index()
    if mip_count < 1:
        raise ValueError(f"Radar texture {export.name} has no mipmaps.")

    reader.int32()
    data_size = reader.compact_index()
    texture_data = reader.read(data_size)
    width, height = reader.int32(), reader.int32()
    reader.byte()
    reader.byte()

    if reader.offset > export_end:
        raise ValueError(f"Radar texture {export.name} exceeds its export bounds.")

    if (width, height) != (RADAR_TILE_SIZE, RADAR_TILE_SIZE):
        raise ValueError(f"Unexpected radar tile size for {export.name}: {width}x{height}")

    expected_size = width * height // 2
    if data_size != expected_size:
        raise ValueError(f"Radar texture {export.name} is not DXT1.")

    with Image.open(io.BytesIO(_dds_dxt1(width, height, texture_data))) as texture:
        return texture.convert("RGB")


def _skip_properties(reader: _Reader, names: list[str]) -> None:
    while True:
        name_index = reader.compact_index()
        if not 0 <= name_index < len(names):
            raise ValueError("Radar texture contains an invalid property name.")

        if names[name_index].casefold() == "none":
            return

        info = reader.byte()
        property_type = info & 0x0F
        is_array = bool(info & 0x80)

        if property_type == 10:
            reader.compact_index()

        size_code = (info >> 4) & 7
        if size_code == 0:
            data_size = 1
        elif size_code == 1:
            data_size = 2
        elif size_code == 2:
            data_size = 4
        elif size_code == 3:
            data_size = 12
        elif size_code == 4:
            data_size = 16
        elif size_code == 5:
            data_size = reader.byte()
        elif size_code == 6:
            data_size = reader.uint16()
        else:
            data_size = reader.int32()

        if property_type != 3 and is_array:
            _read_array_index(reader)

        if property_type != 3:
            reader.read(data_size)


def _read_array_index(reader: _Reader) -> int:
    first = reader.byte()
    if first < 128:
        return first

    second = reader.byte()
    if first & 0x40:
        third, fourth = reader.byte(), reader.byte()

        return ((first << 24) | (second << 16) | (third << 8) | fourth) & 0x3FFFFF

    return ((first << 8) | second) & 0x3FFF


def _dds_dxt1(width: int, height: int, data: bytes) -> bytes:
    flags = 0x000A1007
    pixel_format = struct.pack("<II4sIIIII", 32, 4, b"DXT1", 0, 0, 0, 0, 0)
    header = struct.pack("<IIIIIII11I", 124, flags, height, width, len(data), 0, 1, *([0] * 11))
    caps = struct.pack("<IIIII", 0x1000, 0, 0, 0, 0)

    return b"DDS " + header + pixel_format + caps + data


def _read_metadata() -> dict | None:
    try:
        value = json.loads(RADAR_MAP_METADATA_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return None

    return value if isinstance(value, dict) else None


def _cache_matches_source(metadata: dict | None, source: Path) -> bool:
    if metadata is None or metadata.get("version") != RADAR_CACHE_VERSION:
        return False

    try:
        image_size = tuple(metadata.get("image_size", ()))
        world_bounds = tuple(metadata.get("world_bounds", ()))
    except TypeError:
        return False

    if image_size != RADAR_MAP_SIZE:
        return False

    if world_bounds != RADAR_MAP_BOUNDS:
        return False

    if not source.is_file():
        return True

    source_stat = source.stat()

    return (metadata.get("source_size") == source_stat.st_size
            and metadata.get("source_mtime_ns") == source_stat.st_mtime_ns)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()

    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)

    return digest.hexdigest()
