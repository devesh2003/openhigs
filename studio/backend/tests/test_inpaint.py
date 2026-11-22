import base64
import io
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PIL import Image  # noqa: E402

from app import inpaint  # noqa: E402
from app.jobs import ValidationError  # noqa: E402
from workflows import builder  # noqa: E402


def data_url(img: Image.Image) -> str:
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()


class FakeDB:
    def __init__(self, rows):
        self.rows = rows

    def get_upload(self, uid):
        return self.rows.get(uid)


ROWS = {"v": {"id": "v", "kind": "video", "ext": "mp4", "duration_s": 10.0, "width": 1280, "height": 720, "name": "clip"},
        "p": {"id": "p", "kind": "image", "ext": "jpg", "name": "lena", "width": 800, "height": 1000}}


def painted(w=640, h=360):
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    for x in range(100, 200):
        for y in range(50, 300):
            img.putpixel((x, y), (200, 255, 60, 255))
    return img


class PrepareTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        inpaint.MASKS_DIR = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def req(self, **kw):
        return {"video": "v", "start_s": 1.0, "end_s": 6.0, "mask": data_url(painted()), "prompt": "@lena dances",
                "references": [{"upload_id": "p", "name": "lena"}], **kw}

    def test_frames_canvas_and_mask(self):
        out = inpaint.prepare(self.req(), FakeDB(ROWS))
        x = out["extra"]
        self.assertEqual(x["frames"], 107)  # largest 17k+5 within 5 s
        self.assertEqual((x["width"], x["height"]), (1344, 768))
        mask = Image.open(inpaint.MASKS_DIR / f"{x['inpaint']['mask']}.png")
        self.assertEqual(mask.getpixel((150, 100)), 255)
        self.assertEqual(mask.getpixel((10, 10)), 0)
        self.assertEqual(out["params"]["mode"], "inpaint")

    def test_refusals(self):
        db = FakeDB(ROWS)
        with self.assertRaises(ValidationError):
            inpaint.prepare(self.req(end_s=2.0), db)  # 1 s selection
        with self.assertRaises(ValidationError):
            inpaint.prepare(self.req(mask=data_url(Image.new("RGBA", (64, 64), (0, 0, 0, 0)))), db)
        with self.assertRaises(ValidationError):
            inpaint.prepare(self.req(prompt="  "), db)
        with self.assertRaises(ValidationError):
            inpaint.prepare(self.req(references=[{"upload_id": "v"}]), db)
        for junk in ("data:image/png;base64,AAAA", "data:image/png;base64,@@@"):
            with self.assertRaises(ValidationError):
                inpaint.prepare(self.req(mask=junk), db)

    def test_mask_follows_the_crop(self):
        m = Image.new("L", (1280, 720), 0)
        m.paste(255, (0, 0, 640, 720))
        out = inpaint._fit_mask(m, 1280, 720, 768, 768)  # square canvas crops the sides
        self.assertEqual(out.size, (768, 768))
        self.assertEqual(out.getpixel((10, 384)), 255)
        self.assertEqual(out.getpixel((700, 384)), 0)


class BuildTest(unittest.TestCase):
    def test_graph(self):
        g, out = builder.build_inpaint({"video": "s.mp4", "mask": "m.png", "prompt": "@lena dances", "frames": 124,
                                        "width": 832, "height": 480, "images": [{"file": "l.png", "name": "lena"}],
                                        "output_prefix": "x/y", "seed": 1, "keep_audio": True})
        self.assertEqual(g["54"]["class_type"], "MiniMaxH3FunControlNetApply")
        self.assertEqual(g["12"]["inputs"]["model"], ["54", 0])
        self.assertEqual(g["18"]["inputs"]["images"], ["58", 0])
        self.assertEqual(g["18"]["inputs"]["audio"], ["50", 2])
        self.assertEqual(g["1"]["inputs"]["unet_name"], builder.DIT_REF2VA)
        self.assertIn("<Picture 1> dances", g["9"]["inputs"]["value"])

    def test_text_only_uses_frames_model_and_no_composite(self):
        g, _ = builder.build_inpaint({"video": "s.mp4", "mask": "m.png", "prompt": "a robot", "frames": 124,
                                      "width": 832, "height": 480, "output_prefix": "x/y", "keep": False})
        self.assertEqual(g["1"]["inputs"]["unet_name"], builder.DIT_FL2VA)
        self.assertEqual(g["18"]["inputs"]["images"], ["16", 0])
        self.assertNotIn("58", g)


if __name__ == "__main__":
    unittest.main()
