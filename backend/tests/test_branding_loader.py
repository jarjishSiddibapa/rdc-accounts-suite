"""The loading mark: lines traced from a made-up drawing, never the company's own logo."""

import base64
import io
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image, ImageDraw

from app.services.branding import loader


def _drawing(folder: Path, draw) -> Path:
    picture = Image.new("RGBA", (200, 100), (255, 255, 255, 255))
    draw(ImageDraw.Draw(picture))
    path = folder / "logo.png"
    picture.save(path)
    return path


class LoaderMarkTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        loader._build.cache_clear()
        self.addCleanup(loader._build.cache_clear)

    def _mark(self, path: Path) -> dict:
        with mock.patch.object(loader, "PLACES", (path,)):
            return loader.loader_mark()

    def test_a_ring_is_traced_outside_and_inside_and_a_bar_to_its_right_later(self):
        def draw(pen):
            pen.ellipse((10, 20, 70, 80), outline=(0, 0, 0, 255), width=8)
            pen.rectangle((150, 40, 190, 60), fill=(0, 0, 0, 255))

        mark = self._mark(_drawing(self.folder, draw))
        self.assertEqual(3, len(mark["strokes"]))  # ring outside, ring inside, bar
        self.assertEqual([0, 0, 3], sorted(stroke["band"] for stroke in mark["strokes"]))
        for stroke in mark["strokes"]:
            self.assertRegex(stroke["d"], r"^M[\d. L]+ Z$")
            numbers = [float(n) for n in re.findall(r"[\d.]+", stroke["d"])]
            self.assertTrue(all(0 <= x <= mark["width"] for x in numbers[::2]))
            self.assertTrue(all(0 <= y <= mark["height"] for y in numbers[1::2]))

    def test_the_picture_keeps_its_size_and_loses_only_the_paper_around_it(self):
        def draw(pen):
            pen.ellipse((10, 20, 70, 80), outline=(0, 0, 0, 255), width=8)

        mark = self._mark(_drawing(self.folder, draw))
        head, data = mark["image"].split(",", 1)
        self.assertEqual("data:image/png;base64", head)
        picture = Image.open(io.BytesIO(base64.b64decode(data))).convert("RGBA")
        self.assertEqual((mark["logoWidth"], mark["logoHeight"]), picture.size)
        self.assertEqual(0, picture.getpixel((0, 0))[3])      # paper around the drawing: see-through
        self.assertEqual(255, picture.getpixel((40, 50))[3])  # paper shut inside the ring: kept

    def test_no_logo_or_an_unusable_one_gives_nothing(self):
        self.assertEqual({}, self._mark(self.folder / "missing.png"))
        self.assertEqual({}, self._mark(_drawing(self.folder, lambda pen: None)))  # blank: no lines
        broken = self.folder / "broken.png"
        broken.write_bytes(b"not a picture")
        self.assertEqual({}, self._mark(broken))


if __name__ == "__main__":
    unittest.main()
