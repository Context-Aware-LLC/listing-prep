"""Run with ComfyUI's Python: python -m unittest test_prep_worker -v"""

from pathlib import Path
from tempfile import TemporaryDirectory
import json
import subprocess
import sys
import unittest

from PIL import Image, ImageDraw

import prep_worker

HERE = Path(__file__).parent


class StubEngine:
    """A mask that is white in one rectangle, or empty."""

    def __init__(self, rect=(300, 300, 500, 500)):
        self.rect = rect
        self.calls = []

    def get_mask(self, name, photo, resolution):
        self.calls.append((name, resolution))
        mask = Image.new("L", photo.size, 0)
        if self.rect:
            left, top, right, bottom = self.rect
            ImageDraw.Draw(mask).rectangle((left, top, right - 1, bottom - 1), fill=255)
        return mask


class PrepWorkerTest(unittest.TestCase):
    def setUp(self):
        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.dir = Path(scratch.name)
        self.photo = self.dir / "photo.jpg"
        Image.new("RGB", (1000, 800), (40, 90, 140)).save(self.photo)

    def request(self, **changes):
        return {"id": "a", "photo": str(self.photo), "mask": str(self.dir / "mask.png"), "out": str(self.dir / "out.png"),
                "model": "BiRefNet", "refine": False, "manual": False, "crop": None} | changes

    def test_suggests_and_exports(self):
        engine = StubEngine()
        answer = prep_worker.handle(self.request(), engine)
        self.assertTrue(answer["ok"], answer)
        self.assertEqual(answer["id"], "a")
        self.assertEqual(answer["crop"], answer["suggested"])
        self.assertEqual(answer["crop"], [284, 284, 516, 516])
        self.assertEqual(engine.calls, [("BiRefNet", 1024)])
        with Image.open(self.dir / "out.png") as out:
            self.assertEqual((out.format, out.mode, out.size), ("PNG", "RGB", (1280, 1280)))
            self.assertEqual(out.getpixel((0, 0)), (255, 255, 255))
            self.assertNotEqual(out.getpixel((640, 640)), (255, 255, 255))
        self.assertEqual(sorted(path.name for path in self.dir.iterdir()), ["mask.png", "out.png", "photo.jpg"])

    def test_manual_crop_is_kept(self):
        answer = prep_worker.handle(self.request(manual=True, crop=[200, 200, 600, 600]), StubEngine())
        self.assertEqual(answer["crop"], [200, 200, 600, 600])
        self.assertEqual(answer["suggested"], [284, 284, 516, 516])
        self.assertEqual(answer["note"], "")

    def test_manual_whole_photo_is_kept(self):
        answer = prep_worker.handle(self.request(manual=True, crop=None), StubEngine())
        self.assertTrue(answer["ok"], answer)
        self.assertIsNone(answer["crop"])

    def test_manual_crop_across_the_item_is_flagged(self):
        answer = prep_worker.handle(self.request(manual=True, crop=[400, 200, 600, 600]), StubEngine())
        self.assertEqual(answer["note"], "Manual crop crosses detected foreground. Check the export.")

    def test_mask_file_is_reused(self):
        engine = StubEngine()
        prep_worker.handle(self.request(), engine)
        prep_worker.handle(self.request(manual=True, crop=[200, 200, 600, 600]), engine)
        self.assertEqual(len(engine.calls), 1)

    def test_nothing_found(self):
        answer = prep_worker.handle(self.request(), StubEngine(rect=None))
        self.assertFalse(answer["ok"])
        self.assertTrue(answer["error"])
        self.assertFalse((self.dir / "out.png").exists())

    def lines(self, command, request):
        run = subprocess.run(command, input=json.dumps(request) + "\n", capture_output=True, text=True,
                             encoding="utf-8", cwd=HERE, timeout=60)
        self.assertEqual(run.returncode, 0, run.stderr)
        return [json.loads(line) for line in run.stdout.splitlines()]

    def test_stdout_is_only_json(self):
        broken = self.dir / "broken é.jpg"
        broken.write_text("not a photo")
        ready, answer = self.lines([sys.executable, "-u", str(HERE / "prep_worker.py"), str(self.dir)],
                                   self.request(photo=str(broken)))
        self.assertEqual(ready, {"ready": True})
        self.assertFalse(answer["ok"])

    def test_library_output_stays_off_stdout(self):
        noisy = ("import os, sys, prep_worker, test_prep_worker as t\n"
                 "class Noisy(t.StubEngine):\n"
                 "    def get_mask(self, *a):\n"
                 "        print('python chatter'); os.write(1, b'native chatter'); os.system('echo child chatter')\n"
                 "        return super().get_mask(*a)\n"
                 "prep_worker.serve(Noisy())\n")
        ready, answer = self.lines([sys.executable, "-u", "-c", noisy], self.request())
        self.assertEqual(ready, {"ready": True})
        self.assertTrue(answer["ok"], answer)


if __name__ == "__main__":
    unittest.main()
