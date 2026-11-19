import asyncio
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import config, media  # noqa: E402
from app.cine import stitch_media  # noqa: E402

FPS = 24
FRAME = 1 / FPS


def make_clip(dst: Path, src: str, size: str, frames: int, freq: int | None, rate: int = 48000) -> None:
    cmd = [config.FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
           "-f", "lavfi", "-i", f"{src}=size={size}:rate={FPS}:duration={frames / FPS:.6f}"]
    if freq:
        cmd += ["-f", "lavfi", "-i", f"sine=frequency={freq}:sample_rate={rate}:duration={frames / FPS:.6f}"]
    cmd += ["-frames:v", str(frames), "-c:v", "libx264", "-preset", "ultrafast", "-crf", "18",
            "-pix_fmt", "yuv420p"]
    if freq:
        cmd += ["-c:a", "aac", "-b:a", "128k"]
    cmd.append(str(dst))
    subprocess.run(cmd, check=True)


def audio_duration(path: Path) -> float:
    out = subprocess.run([config.FFPROBE, "-v", "error", "-select_streams", "a:0", "-show_entries",
                          "stream=duration,sample_rate,channels", "-of", "json", str(path)],
                         check=True, capture_output=True, text=True).stdout
    stream = json.loads(out)["streams"][0]
    return float(stream["duration"]), int(stream["sample_rate"]), int(stream["channels"])


def probe(path: Path) -> dict:
    return asyncio.run(media.probe(path, count_frames=True))


class StitchMediaTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        d = Path(cls.tmp.name)
        cls.a = d / "a.mp4"   # 320x180, 48 kHz audio
        cls.b = d / "b.mp4"   # 256x144, no audio
        cls.c = d / "c.mp4"   # 320x180 bars, 44.1 kHz audio
        make_clip(cls.a, "testsrc2", "320x180", 72, 440)
        make_clip(cls.b, "testsrc2", "256x144", 72, None)
        make_clip(cls.c, "smptebars", "320x180", 72, 880, rate=44100)
        cls.dir = d

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def out(self, name: str) -> Path:
        return self.dir / name

    # ------------------------------------------------------------ extract_range

    def test_extract_range_is_frame_exact(self):
        dst = self.out("range.mp4")
        asyncio.run(stitch_media.extract_range(self.a, dst, 10, 30, with_audio=True))
        info = probe(dst)
        self.assertEqual(info["frames"], 30)
        self.assertTrue(info["has_audio"])
        dur, rate, channels = audio_duration(dst)
        self.assertAlmostEqual(dur, 30 * FRAME, delta=FRAME)
        self.assertEqual((rate, channels), (48000, 2))
        # first and last frames of the extract are source frames 10 and 39
        self.assertAligned(dst, 0, self.a, 10)
        self.assertAligned(dst, 29, self.a, 39)

    def test_extract_range_without_audio(self):
        dst = self.out("range_silent.mp4")
        asyncio.run(stitch_media.extract_range(self.b, dst, 0, 17, with_audio=True))
        info = probe(dst)
        self.assertEqual(info["frames"], 17)
        self.assertFalse(info["has_audio"])
        asyncio.run(stitch_media.extract_range(self.a, dst, 0, 17, with_audio=False))
        self.assertFalse(probe(dst)["has_audio"])

    def test_extract_range_past_the_end(self):
        with self.assertRaises(media.MediaError):
            asyncio.run(stitch_media.extract_range(self.a, self.out("short.mp4"), 60, 30, with_audio=True))
        with self.assertRaises(ValueError):
            asyncio.run(stitch_media.extract_range(self.a, self.out("short.mp4"), 0, 0, with_audio=True))

    # ------------------------------------------------------------ stitch

    def test_cut_crossfade_prequel_chain(self):
        dst = self.out("chain.mp4")
        segments = [
            {"path": self.a, "keep_start": 0, "keep_end": 40, "join": "start"},
            {"path": self.c, "keep_start": 0, "keep_end": 30, "join": "cut"},
            {"path": self.b, "keep_start": 20, "keep_end": 60, "join": "crossfade"},
            {"path": self.a, "keep_start": 10, "keep_end": 40, "join": "prequel"},
        ]
        res = asyncio.run(stitch_media.stitch(segments, dst))
        total = 40 + 30 + 40 + 30
        self.assertEqual(res["frames"], total)
        self.assertAlmostEqual(res["duration_s"], total / FPS, places=5)
        self.assertEqual([s["kind"] for s in res["seams"]], ["cut", "crossfade", "crossfade"])
        for seam, frames in zip(res["seams"], (40, 70, 110)):
            self.assertAlmostEqual(seam["atS"], frames / FPS, places=5)
        info = probe(dst)
        self.assertEqual(info["frames"], total)
        self.assertEqual((info["width"], info["height"]), (320, 180))
        dur, rate, channels = audio_duration(dst)
        self.assertAlmostEqual(dur, total / FPS, delta=FRAME)
        self.assertEqual((rate, channels), (48000, 2))

        # the hard cut from testsrc2 to bars is a big jump; inside a shot frames barely change
        cut = asyncio.run(stitch_media.frame_diff(dst, res["seams"][0]["atS"]))
        inside = asyncio.run(stitch_media.frame_diff(dst, 20 / FPS))
        self.assertIsInstance(cut, float)
        self.assertGreater(cut, 3 * inside + 5)
        # the 256x144 segment was scaled up: its kept frames sit where expected in the output
        self.assertAligned(dst, 90, self.b, 40, scale="320:180")
        # mid-crossfade (output 67 of the 65..69 overlap) is a blend of the bars and b[17]
        self.assertGreater(asyncio.run(self.diff_frames(dst, 67, self.c, 27)), 20)
        self.assertGreater(asyncio.run(self.diff_frames(dst, 67, self.b, 17, "320:180")), 20)
        # the prequel's B (a[10, 40)) starts at output frame 110
        self.assertAligned(dst, 115, self.a, 15)

    def test_chained_crossfades_keep_every_frame(self):
        # several clips that each continue the previous one (clip.join "continue" / continuous mode):
        # xfade timestamps must not drift by a frame per join
        long = self.out("long.mp4")
        if not long.exists():
            make_clip(long, "testsrc2", "160x90", 260, 440)
        dst = self.out("xfades.mp4")
        # the keep windows of the commercial scene whose stitch came out one frame short
        segments = [{"path": long, "keep_start": 0, "keep_end": 228, "join": "start"}]
        segments += [{"path": long, "keep_start": 39, "keep_end": e, "join": "crossfade"} for e in (243, 255, 231)]
        out = asyncio.run(stitch_media.stitch(segments, dst))
        total = 228 + sum(e - 39 for e in (243, 255, 231))
        self.assertEqual(out["frames"], total)
        self.assertEqual(probe(dst)["frames"], total)

    def test_crossfade_and_prequel_of_one_shot_are_seamless(self):
        """Splitting one continuous shot and re-joining it reproduces the shot frame for frame."""
        for join in ("crossfade", "prequel"):
            dst = self.out(f"seamless_{join}.mp4")
            res = asyncio.run(stitch_media.stitch([
                {"path": self.a, "keep_start": 0, "keep_end": 36, "join": "start"},
                {"path": self.a, "keep_start": 36, "keep_end": 72, "join": join},
            ], dst))
            self.assertEqual(res["frames"], 72)
            self.assertEqual(res["seams"], [{"atS": round(36 / FPS, 6), "kind": "crossfade"}])
            self.assertEqual(probe(dst)["frames"], 72)
            for k in (33, 35, 36, 38, 40):
                self.assertAligned(dst, k, self.a, k)
            dur, _, _ = audio_duration(dst)
            self.assertAlmostEqual(dur, 72 / FPS, delta=FRAME)

    def test_overlap_clamps_to_available_frames(self):
        dst = self.out("clamp.mp4")
        res = asyncio.run(stitch_media.stitch([
            {"path": self.b, "keep_start": 0, "keep_end": 30, "join": "start"},
            {"path": self.a, "keep_start": 2, "keep_end": 20, "join": "crossfade"},     # X = 2
            {"path": self.c, "keep_start": 0, "keep_end": 20, "join": "crossfade"},     # nothing before: cut
            {"path": self.a, "keep_start": 0, "keep_end": 20, "join": "prequel"},       # c runs on: X = 8
            {"path": self.b, "keep_start": 0, "keep_end": 10, "join": "prequel"},       # X = 8 of B's 10
        ], dst, crossfade_frames=8))
        self.assertEqual(res["frames"], 30 + 18 + 20 + 20 + 10)
        self.assertEqual([s["kind"] for s in res["seams"]], ["crossfade", "cut", "crossfade", "crossfade"])
        self.assertEqual(probe(dst)["frames"], res["frames"])
        self.assertEqual((probe(dst)["width"], probe(dst)["height"]), (256, 144))
        dur, _, _ = audio_duration(dst)
        self.assertAlmostEqual(dur, res["frames"] / FPS, delta=FRAME)

    def test_single_segment_and_bad_input(self):
        res = asyncio.run(stitch_media.stitch(
            [{"path": self.b, "keep_start": 5, "keep_end": 29, "join": "start"}], self.out("one.mp4")))
        self.assertEqual((res["frames"], res["seams"]), (24, []))
        self.assertTrue(probe(self.out("one.mp4"))["has_audio"])
        # a keep range past the file's end (a take rendered before a recompile) is cut at the end
        res = asyncio.run(stitch_media.stitch(
            [{"path": self.a, "keep_start": 0, "keep_end": 80, "join": "start"}], self.out("long.mp4")))
        self.assertEqual(res["frames"], probe(self.a)["frames"])
        for bad in ([],
                    [{"path": self.a, "keep_start": 90, "keep_end": 99, "join": "start"}],
                    [{"path": self.a, "keep_start": 10, "keep_end": 10, "join": "start"}],
                    [{"path": self.a, "keep_start": 0, "keep_end": 10, "join": "cut"}],
                    [{"path": self.a, "keep_start": 0, "keep_end": 10, "join": "start"},
                     {"path": self.a, "keep_start": 0, "keep_end": 10, "join": "wipe"}]):
            with self.assertRaises(ValueError, msg=str(bad)):
                asyncio.run(stitch_media.stitch(bad, self.out("bad.mp4")))

    def test_frame_diff_returns_a_number(self):
        v = asyncio.run(stitch_media.frame_diff(self.a, 1.0))
        self.assertIsInstance(v, float)
        self.assertTrue(0 <= v <= 255)
        with self.assertRaises(media.MediaError):
            asyncio.run(stitch_media.frame_diff(self.a, 10.0))

    # ------------------------------------------------------------ helpers

    def assertAligned(self, out: Path, k: int, src: Path, ks: int, scale: str | None = None):
        """Output frame k is source frame ks: it matches far better than ks's neighbours
        (re-encode noise alone is ~4 on testsrc2; a one-frame slip roughly doubles it)."""
        same = asyncio.run(self.diff_frames(out, k, src, ks, scale))
        for other in (ks - 1, ks + 1):
            if other >= 0:
                slipped = asyncio.run(self.diff_frames(out, k, src, other, scale))
                self.assertLess(same, 0.75 * slipped, (out.name, k, ks, other))

    async def diff_frames(self, a: Path, ka: int, b: Path, kb: int, scale: str | None = None) -> float:
        """Mean RGB difference between frame ka of `a` and frame kb of `b`."""
        pa, pb = self.dir / f"cmp_{a.stem}_{ka}.png", self.dir / f"cmp_{b.stem}_{kb}.png"
        for src, k, dst, sc in ((a, ka, pa, None), (b, kb, pb, scale)):
            vf = f"select=eq(n\\,{k})" + (f",scale={sc}" if sc else "")
            await media.run([config.FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-i", str(src),
                             "-vf", vf, "-vsync", "0", "-frames:v", "1", str(dst)], timeout=60)
        return stitch_media._mean_diff(pa, pb)


if __name__ == "__main__":
    unittest.main()
