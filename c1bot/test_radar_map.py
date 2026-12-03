import io
import struct
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from PIL import Image

from .radar_map import (_cache_matches_source, _dds_dxt1, _decode_lineage_121, _Reader,
                        RADAR_CACHE_VERSION, RADAR_MAP_BOUNDS, RADAR_MAP_ORIGIN, RADAR_MAP_SIZE,
                        RADAR_WORLD_UNITS_PER_PIXEL)


class RadarMapTests(unittest.TestCase):
    def test_atlas_bounds_preserve_calibrated_origin_and_scale(self):
        left, top, right, bottom = RADAR_MAP_BOUNDS

        self.assertEqual(RADAR_MAP_ORIGIN, (-313088, -248896))
        self.assertEqual((left, top), RADAR_MAP_ORIGIN)
        self.assertEqual(right - left, RADAR_MAP_SIZE[0] * RADAR_WORLD_UNITS_PER_PIXEL)
        self.assertEqual(bottom - top, RADAR_MAP_SIZE[1] * RADAR_WORLD_UNITS_PER_PIXEL)

    def test_lineage_121_decoder_uses_case_insensitive_filename_key(self):
        plaintext = struct.pack("<I", 0x9E2A83C1) + b"decoded package"

        with TemporaryDirectory() as directory:
            source = Path(directory) / "L2_RadarMap.utx"
            filename = source.name.lower().encode("ascii")
            key = sum(filename) & 0xFF
            encrypted = bytes(value ^ key for value in plaintext)
            source.write_bytes("Lineage2Ver121".encode("utf-16le") + encrypted + bytes(20))

            self.assertEqual(_decode_lineage_121(source), plaintext)

    def test_dxt1_payload_opens_as_expected_color(self):
        block = struct.pack("<HHI", 0xF800, 0, 0)

        with Image.open(io.BytesIO(_dds_dxt1(4, 4, block))) as image:
            self.assertEqual(image.size, (4, 4))
            self.assertEqual(image.convert("RGB").getpixel((0, 0)), (255, 0, 0))

    def test_cache_matches_unchanged_source(self):
        with TemporaryDirectory() as directory:
            source = Path(directory) / "L2_RadarMap.utx"
            source.write_bytes(b"package")
            source_stat = source.stat()
            metadata = {
                "version": RADAR_CACHE_VERSION,
                "source_size": source_stat.st_size,
                "source_mtime_ns": source_stat.st_mtime_ns,
                "image_size": list(RADAR_MAP_SIZE),
                "world_bounds": list(RADAR_MAP_BOUNDS),
            }

            self.assertTrue(_cache_matches_source(metadata, source))
            source.write_bytes(b"changed package")
            self.assertFalse(_cache_matches_source(metadata, source))

    def test_compact_index_reads_positive_and_negative_values(self):
        positive = _Reader(bytes((0x41, 0x01)))
        negative = _Reader(bytes((0xC1, 0x01)))

        self.assertEqual(positive.compact_index(), 65)
        self.assertEqual(negative.compact_index(), -65)


if __name__ == "__main__":
    unittest.main()
