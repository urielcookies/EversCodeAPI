"""
RAW photos in albums. Needs no database: python -m unittest tests.test_raw

The files are made here, in the way a camera builds a DNG: a JPEG preview first, and the sensor data behind it.
"""

import io
import os
import struct
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image

from apps.everspass import services

RED, BLUE = (200, 30, 30), (30, 30, 200)


def make_preview(width: int, height: int) -> bytes:
    """Red on the left and blue on the right, to see which way it is turned."""
    image = Image.new("RGB", (width, height), RED)
    image.paste(BLUE, (width // 2, 0, width, height))
    target = io.BytesIO()
    image.save(target, format="JPEG", quality=95)
    return target.getvalue()


def make_dng(width: int, height: int, orientation: int = 1, preview: bytes | None = None) -> bytes:
    preview = preview or make_preview(width, height)
    sensor = bytes(width * height * 2)
    formats = {1: "B", 2: "s", 3: "H", 4: "I", 5: "II", 10: "ii"}

    def make_directory(start: int, tags: list[tuple[int, int, list | bytes]]) -> bytes:
        entries, extra = b"", b""
        extra_start = start + 2 + 12 * len(tags) + 4
        for tag, kind, values in sorted(tags):
            if isinstance(values, bytes):
                data, count = values, len(values)
            else:
                data = b"".join(struct.pack("<" + formats[kind], *(v if isinstance(v, tuple) else (v,))) for v in values)
                count = len(values)
            if len(data) > 4:
                place = struct.pack("<I", extra_start + len(extra))
                extra += data + b"\0" * (len(data) % 2)
            else:
                place = data.ljust(4, b"\0")
            entries += struct.pack("<HHI", tag, kind, count) + place
        return struct.pack("<H", len(tags)) + entries + struct.pack("<I", 0) + extra

    preview_start = 4096
    sensor_start = preview_start + len(preview) + len(preview) % 2
    first = make_directory(8, [
        (254, 4, [1]), (256, 4, [Image.open(io.BytesIO(preview)).width]), (257, 4, [Image.open(io.BytesIO(preview)).height]),
        (258, 3, [8, 8, 8]), (259, 3, [7]), (262, 3, [6]), (271, 2, b"Test\0"), (272, 2, b"Camera\0"),
        (273, 4, [preview_start]), (274, 3, [orientation]), (277, 3, [3]), (279, 4, [len(preview)]), (330, 4, [2048]),
        (50706, 1, [1, 4, 0, 0]), (50708, 2, b"Test Camera\0"),
        (50721, 10, [(1, 1), (0, 1), (0, 1), (0, 1), (1, 1), (0, 1), (0, 1), (0, 1), (1, 1)]),
        (50728, 5, [(1, 1), (1, 1), (1, 1)]),
    ])
    second = make_directory(2048, [
        (254, 4, [0]), (256, 4, [width]), (257, 4, [height]), (258, 3, [16]), (259, 3, [1]), (262, 3, [32803]),
        (273, 4, [sensor_start]), (277, 3, [1]), (278, 4, [height]), (279, 4, [len(sensor)]),
        (33421, 3, [2, 2]), (33422, 1, [0, 1, 1, 2]),
    ])
    parts = b"II*\0" + struct.pack("<I", 8) + first
    parts = parts.ljust(2048, b"\0") + second
    return (parts.ljust(preview_start, b"\0") + preview).ljust(sensor_start, b"\0") + sensor


class RawTest(unittest.IsolatedAsyncioTestCase):
    async def store(self, content: bytes) -> tuple[dict[str, str], tuple[int, int] | None, dict[str, Image.Image]]:
        pictures: dict[str, Image.Image] = {}

        async def upload(path, key, content_type):
            if content_type == "image/jpeg":
                with Image.open(path) as image:
                    pictures[key] = image.copy()

        with patch.object(services, "_upload", upload):
            keys, size = await services.store_media(io.BytesIO(content), "IMG 1.dng", services.RAW_TYPE, "album")
        return keys, size, pictures

    def test_knows_raw_photos_by_their_start_and_name(self):
        for head, name, expected in (
            (b"II*\0", "a.DNG", services.RAW_TYPE),
            (b"MM\0*", "a.nef", services.RAW_TYPE),
            (b"FUJIFILMCCD-RAW 0201", "a.raf", services.RAW_TYPE),
            (b"\0\0\0\x18ftypcrx ", "a.cr3", services.RAW_TYPE),
            (b"II*\0", "scan.tif", None),
            (b"<html>", "a.dng", None),
            (b"\xff\xd8\xff", "a.dng", "image/jpeg"),
            (b"\0\0\0\x18ftypisom", "a.mp4", "video/mp4"),
        ):
            with self.subTest(name=name, head=head):
                self.assertEqual(services.sniff_type(head.ljust(32, b"\0"), name), expected)

    async def test_shows_the_preview_and_keeps_the_photo(self):
        keys, size, pictures = await self.store(make_dng(1600, 1000))
        self.assertEqual(size, (1600, 1000))
        self.assertTrue(keys["file_key"].endswith("/IMG_1.dng"))
        self.assertTrue(keys["thumb_420_key"].endswith("/420_IMG_1.dng.jpg"))
        self.assertEqual(pictures[keys["thumb_1200_key"]].size, (1200, 750))

    async def test_turns_photos_taken_sideways(self):
        for orientation, is_red_on_top in ((6, True), (8, False)):
            with self.subTest(orientation=orientation):
                keys, size, pictures = await self.store(make_dng(1600, 1000, orientation))
                self.assertEqual(size, (1000, 1600))
                picture = pictures[keys["thumb_420_key"]]
                red, _, blue = picture.getpixel((picture.width // 2, 20))
                self.assertEqual(red > blue, is_red_on_top)

    async def test_leaves_a_preview_that_is_already_upright(self):
        keys, size, pictures = await self.store(make_dng(1600, 1000, 6, make_preview(1000, 1600)))
        self.assertEqual(size, (1000, 1600))

    async def test_keeps_a_photo_without_a_readable_preview(self):
        with self.assertLogs("everspass", "WARNING"):
            keys, size, _ = await self.store(make_dng(1600, 1000)[:3000])
        self.assertEqual(list(keys), ["file_key"])
        self.assertIsNone(size)


if __name__ == "__main__":
    # python -m tests.test_raw big.dng writes one as big as a real camera's
    import sys

    if len(sys.argv) > 1 and sys.argv[1].endswith(".dng"):
        with open(sys.argv[1], "wb") as file:
            file.write(make_dng(6000, 4000))
        print(os.path.getsize(sys.argv[1]), tempfile.gettempdir())
    else:
        unittest.main()
