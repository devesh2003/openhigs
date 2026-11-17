import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import builder  # noqa: E402


def links(g):
    """Every [node_id, slot] reference in the graph."""
    for nid, node in g.items():
        for key, value in node["inputs"].items():
            if isinstance(value, list) and len(value) == 2 and isinstance(value[0], str):
                yield nid, key, value


def base(**kw):
    p = {"prompt": "A lighthouse keeper climbs the stairs at dusk.", "enhance": False, "frames": 124,
         "width": 1344, "height": 768, "aspect": "16:9", "steps": 20, "quality": "standard", "seed": 1234,
         "music": "auto", "creativity": "balanced", "shots": "auto", "images": [], "videos": [], "audios": [],
         "start_frame": None, "end_frame": None, "output_prefix": "h3studio/j_test"}
    p.update(kw)
    return p


class BuilderTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        env = Path(self.tmp.name) / ".env"
        env.write_text("LLM_API_KEY=sk-test\nLLM_MODEL=qwen3.8-27b-abliterated\n"
                       "LLM_BASE_URL=http://127.0.0.1:8000/v1\n")
        self.user_dir = Path(self.tmp.name) / "user"
        self._env = {k: os.environ.get(k) for k in ("H3STUDIO_ENV_FILE", "H3STUDIO_COMFY_USER_DIR")}
        os.environ["H3STUDIO_ENV_FILE"] = str(env)
        os.environ["H3STUDIO_COMFY_USER_DIR"] = str(self.user_dir)

    def tearDown(self):
        for k, v in self._env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.tmp.cleanup()

    def assertWellFormed(self, g, out):
        for nid, key, (src, slot) in links(g):
            self.assertIn(src, g, f"node {nid}.{key} points at missing node {src}")
            self.assertIsInstance(slot, int)
        for value in out.values():
            if value is not None:
                self.assertIn(value, g)
        json.dumps(g)


class DraftRawTests(BuilderTestCase):
    def test_text_only_uses_fl2va_image_to_video(self):
        g, out = builder.build_draft(base())
        self.assertWellFormed(g, out)
        self.assertEqual(out, {"video": "18", "brief": "19"})
        self.assertEqual(g["1"]["inputs"]["unet_name"], builder.DIT_FL2VA)
        self.assertNotIn("5", g)
        self.assertNotIn("7", g)
        self.assertNotIn("8", g)
        self.assertEqual(g["6"]["class_type"], "MiniMaxH3ImageToVideo")
        self.assertEqual((g["6"]["inputs"]["width"], g["6"]["inputs"]["height"], g["6"]["inputs"]["length"]),
                         (1344, 768, 124))
        self.assertNotIn("first_frame", g["6"]["inputs"])
        self.assertEqual(g["12"]["inputs"]["conditioning"], ["6", 0])
        self.assertEqual(g["15"]["inputs"]["latent_image"], ["6", 1])
        self.assertEqual(g["13"]["inputs"]["sampler_name"], "euler")
        self.assertEqual(g["14"]["inputs"]["scheduler"], "beta")
        self.assertEqual(g["14"]["inputs"]["steps"], 20)
        self.assertEqual(g["11"]["inputs"]["noise_seed"], 1234)
        self.assertEqual(g["18"]["inputs"]["filename_prefix"], "h3studio/j_test")
        self.assertEqual(g["18"]["inputs"]["format"], "video/h264-mp4")
        self.assertEqual(g["18"]["inputs"]["audio"], ["17", 0])
        self.assertEqual(g["19"]["inputs"]["text"], ["9", 0])
        self.assertEqual(g["9"]["inputs"]["value"], base()["prompt"])
        # standard quality: no turbo LoRA, model goes straight from the loader
        self.assertNotIn("10", g)
        self.assertEqual(g["12"]["inputs"]["model"], ["1", 0])
        self.assertEqual(g["14"]["inputs"]["model"], ["1", 0])

    def test_refs_use_ref2va_and_h3_tags(self):
        p = base(prompt='@bottle sits next to @Hero_2 while @clip plays and @song hums. @hero_2 @speaks("Hi there.") @nobody',
                 frames=243,
                 images=[{"file": "u_1.png", "name": "bottle"}, {"file": "u_2.png", "name": "hero_2"}],
                 videos=[{"file": "u_3.mp4", "name": "clip", "audio": True}],
                 audios=[{"file": "u_4.wav", "name": "song"}])
        g, out = builder.build_draft(p)
        self.assertWellFormed(g, out)
        self.assertEqual(g["1"]["inputs"]["unet_name"], builder.DIT_REF2VA)
        self.assertNotIn("6", g)
        cond = g["5"]["inputs"]
        self.assertEqual(cond["length"], 243)
        self.assertEqual(cond["ref_images.ref_image_0"], ["100", 0])
        self.assertEqual(cond["ref_images.ref_image_1"], ["101", 0])
        self.assertEqual(cond["ref_videos.ref_video_0"], ["120", 0])
        self.assertEqual(cond["ref_video_audios.ref_video_audio_0"], ["120", 2])
        self.assertEqual(cond["ref_audios.ref_audio_0"], ["140", 0])
        self.assertEqual(g["100"]["inputs"]["image"], "u_1.png")
        self.assertEqual(g["120"]["class_type"], "VHS_LoadVideo")
        self.assertEqual(g["120"]["inputs"]["force_rate"], 24)
        self.assertEqual(g["140"]["class_type"], "LoadAudio")
        # the clip's soundtrack is <Audio 1>, so the standalone song is <Audio 2>
        self.assertEqual(g["9"]["inputs"]["value"],
                         '<Picture 1> sits next to <Picture 2> while <Video 1> plays and <Audio 2> hums. '
                         '<Picture 2> "Hi there." @nobody')
        self.assertEqual(g["12"]["inputs"]["conditioning"], ["5", 0])
        self.assertEqual(g["15"]["inputs"]["latent_image"], ["5", 1])

    def test_video_without_audio_numbers_standalone_audio_first(self):
        p = base(prompt="@a with @b", videos=[{"file": "v.mp4", "name": "a"}], audios=[{"file": "s.wav", "name": "b"}])
        g, _ = builder.build_draft(p)
        self.assertEqual(g["9"]["inputs"]["value"], "<Video 1> with <Audio 1>")
        self.assertNotIn("ref_video_audios.ref_video_audio_0", g["5"]["inputs"])

    def test_start_and_end_frames(self):
        g, out = builder.build_draft(base(start_frame="s.png", end_frame="e.png"))
        self.assertWellFormed(g, out)
        self.assertEqual(g["1"]["inputs"]["unet_name"], builder.DIT_FL2VA)
        self.assertEqual(g["6"]["inputs"]["first_frame"], ["7", 0])
        self.assertEqual(g["6"]["inputs"]["last_frame"], ["8", 0])
        self.assertEqual(g["7"]["inputs"]["image"], "s.png")
        self.assertEqual(g["8"]["inputs"]["image"], "e.png")

    def test_start_frame_only(self):
        g, out = builder.build_draft(base(start_frame="s.png"))
        self.assertWellFormed(g, out)
        self.assertEqual(g["6"]["inputs"]["first_frame"], ["7", 0])
        self.assertNotIn("last_frame", g["6"]["inputs"])
        self.assertNotIn("8", g)

    def test_frames_with_refs_refused(self):
        with self.assertRaises(ValueError):
            builder.build_draft(base(start_frame="s.png", images=[{"file": "a.png", "name": "a"}]))

    def test_edit_is_one_shot(self):
        g, _ = builder.build_draft(base(enhance=True, frames=141, videos=[{"file": "v.mp4", "name": "clip", "role": "edit_source"}],
                                        images=[{"file": "a.png", "name": "a", "role": "replacement_subject"}]))
        self.assertEqual(g["3"]["inputs"]["shots"], "1")
        tray = __import__("json").loads(g["2"]["inputs"]["tray"])
        self.assertEqual([s["role"] for s in tray], ["replacement_subject", "edit_source"])

    def test_fast_quality_with_refs_uses_the_ref2v_turbo(self):
        g, _ = builder.build_draft(base(quality="fast", steps=None, images=[{"file": "a.png", "name": "a"}]))
        self.assertEqual(g["10"]["inputs"]["lora_name"], builder.TURBO_LORA_REF2VA)

    def test_fast_quality_adds_turbo_lora(self):
        g, out = builder.build_draft(base(quality="fast", steps=None))
        self.assertWellFormed(g, out)
        self.assertEqual(g["10"]["class_type"], "LoraLoaderModelOnly")
        self.assertEqual(g["10"]["inputs"]["lora_name"], builder.TURBO_LORA_FL2VA)
        self.assertEqual(g["10"]["inputs"]["strength_model"], 1.0)
        self.assertEqual(g["10"]["inputs"]["model"], ["1", 0])
        self.assertEqual(g["12"]["inputs"]["model"], ["10", 0])
        self.assertEqual(g["14"]["inputs"]["steps"], 8)

    def test_frames_snap_to_grid_and_portrait(self):
        g, _ = builder.build_draft(base(frames=130, width=768, height=1344, aspect="9:16"))
        self.assertEqual(g["6"]["inputs"]["length"], 141)
        self.assertEqual((g["6"]["inputs"]["width"], g["6"]["inputs"]["height"]), (768, 1344))

    def test_template_is_not_mutated(self):
        builder.build_draft(base(prompt="first"))
        g, _ = builder.build_draft(base(prompt="second"))
        self.assertEqual(g["9"]["inputs"]["value"], "second")
        self.assertIn("10", builder._template("draft_raw.json"))

    def test_bad_params(self):
        for bad in (dict(quality="ultra"), dict(shots=11), dict(output_prefix=""), dict(prompt=""),
                    dict(prompt='@speaks("unclosed'), dict(images=[{"file": f"{i}.png"} for i in range(10)])):
            with self.assertRaises(ValueError, msg=str(bad)):
                builder.build_draft(base(**bad))


class DraftIRTests(BuilderTestCase):
    def test_text_only(self):
        g, out = builder.build_draft(base(enhance=True, music="none", creativity="bold", shots=3, frames=243))
        self.assertWellFormed(g, out)
        self.assertEqual(out, {"video": "18", "brief": "19"})
        setup = g["1"]["inputs"]
        self.assertEqual(setup["llm_url"], "http://127.0.0.1:8000/v1")
        self.assertEqual(setup["llm_model"], "qwen3.8-27b-abliterated")
        self.assertEqual(setup["reference_model"], builder.DIT_REF2VA)
        self.assertEqual(setup["frames_model"], builder.DIT_FL2VA)
        self.assertEqual(setup["text_encoder"], "qwen3vl_32b_minimax_h3_int8_convrot.safetensors")
        self.assertEqual(setup["video_vae"], "minimax_h3_video_vae_fp16.safetensors")
        self.assertEqual(setup["audio_vae"], "minimax_h3_audio_vae_fp32.safetensors")
        self.assertNotIn("sk-test", json.dumps(g))
        main = g["3"]["inputs"]
        self.assertEqual(main["seconds"] * 24, 243)
        self.assertEqual((main["aspect"], main["megapixels"]), ("16:9", 0.0))
        self.assertEqual((main["silent"], main["creativity"], main["shots"]), (True, "bold", "3"))
        self.assertEqual(json.loads(g["2"]["inputs"]["tray"]), [])
        self.assertEqual(g["19"]["inputs"]["text"], ["3", 5])
        self.assertEqual(g["15"]["inputs"]["latent_image"], ["3", 2])
        self.assertEqual(g["16"]["inputs"]["vae"], ["3", 3])
        self.assertEqual(g["17"]["inputs"]["vae"], ["3", 4])
        self.assertNotIn("10", g)
        self.assertEqual(g["12"]["inputs"]["model"], ["3", 0])
        # the key goes to OpenH3-IR's credential store, not into the graph
        store = json.loads((self.user_dir / "openh3ir" / "llm" / "keys.json").read_text())
        self.assertEqual(store, {"http://127.0.0.1:8000/v1": "sk-test"})

    def test_refs_become_tray_slots(self):
        p = base(enhance=True, prompt="@the_bottle on a table, @Clip in the back, @music plays. @speaks(\"Look.\")",
                 images=[{"file": "u_1.png", "name": "the_bottle"}],
                 videos=[{"file": "u_2.mp4", "name": "Clip", "audio": True}],
                 audios=[{"file": "u_3.wav", "name": "music"}])
        g, out = builder.build_draft(p)
        self.assertWellFormed(g, out)
        tray = json.loads(g["2"]["inputs"]["tray"])
        self.assertEqual([(s["kind"], s["label"], s["file"], s["soundtrack"]) for s in tray],
                         [("picture", "the-bottle", "u_1.png", "off"), ("video", "Clip", "u_2.mp4", "paired"),
                          ("sound", "music", "u_3.wav", "off")])
        self.assertEqual(g["3"]["inputs"]["intent"],
                         '@the-bottle on a table, @Clip in the back, @music plays. @speaks("Look.")')

    def test_start_end_frames_are_anchor_slots(self):
        g, _ = builder.build_draft(base(enhance=True, start_frame="s.png", end_frame="e.png"))
        tray = json.loads(g["2"]["inputs"]["tray"])
        self.assertEqual([(s["role"], s["file"]) for s in tray],
                         [("frame_anchor_first", "s.png"), ("frame_anchor_last", "e.png")])

    def test_fast_quality(self):
        g, out = builder.build_draft(base(enhance=True, quality="fast", steps=8))
        self.assertWellFormed(g, out)
        self.assertEqual(g["10"]["inputs"]["model"], ["3", 0])
        self.assertEqual(g["12"]["inputs"]["model"], ["10", 0])
        self.assertEqual(g["14"]["inputs"]["model"], ["10", 0])
        self.assertEqual(g["14"]["inputs"]["steps"], 8)

    def test_default_style_adds_director(self):
        g, out = builder.build_draft(base(enhance=True))
        self.assertWellFormed(g, out)
        self.assertEqual(g["3"]["inputs"]["director"], [builder._IR_DIRECTOR, 0])
        node = g[builder._IR_DIRECTOR]
        self.assertEqual(node["class_type"], "OpenH3IRDirector")
        profile = json.loads(node["inputs"]["profile"])
        self.assertEqual(profile["name"], "Premium commercial")
        self.assertIn("Push In", profile["notes"])

    def test_style_choice_and_none(self):
        g, _ = builder.build_draft(base(enhance=True, style="luxury"))
        self.assertEqual(json.loads(g[builder._IR_DIRECTOR]["inputs"]["profile"])["name"], "Luxury & beauty")
        g, _ = builder.build_draft(base(enhance=True, style="none"))
        self.assertNotIn(builder._IR_DIRECTOR, g)
        self.assertNotIn("director", g["3"]["inputs"])
        with self.assertRaises(ValueError):
            builder.build_draft(base(enhance=True, style="nope"))

    def test_style_notes_follow_openh3ir_rules(self):
        styles = builder.styles()
        self.assertEqual(len({s["id"] for s in styles}), len(styles))
        for s in styles:
            notes = s["notes"]
            self.assertLessEqual(len(notes), 5000, s["id"])
            self.assertNotIn("[Shot", notes, s["id"])
            self.assertNotRegex(notes, r"\d\d:\d\d", s["id"])
            self.assertNotIn('"', notes, s["id"])

    def test_auto_shots_scale_with_length(self):
        for frames, shots in ((124, "3"), (192, "4"), (243, "5"), (294, "6"), (362, "6")):
            g, _ = builder.build_draft(base(enhance=True, frames=frames))
            self.assertEqual(g["3"]["inputs"]["shots"], shots, frames)
            self.assertGreaterEqual(frames / 24 / int(shots), 1.2)
        g, _ = builder.build_draft(base(enhance=True, shots="writer"))
        self.assertEqual(g["3"]["inputs"]["shots"], "auto")
        g, _ = builder.build_draft(base(enhance=True, start_frame="s.png", end_frame="e.png"))
        self.assertEqual(g["3"]["inputs"]["shots"], "1")
        g, _ = builder.build_draft(base(enhance=False, shots="writer"))
        self.assertWellFormed(g, _)

    def test_non_native_canvases_pin_megapixels(self):
        sizes = {"21:9": (1504, 640), "16:9": (1344, 768), "4:3": (1152, 864), "1:1": (992, 992),
                 "3:4": (864, 1152), "9:16": (768, 1344)}
        for aspect, (w, h) in sizes.items():
            g, _ = builder.build_draft(base(enhance=True, aspect=aspect, width=w, height=h))
            mp = g["3"]["inputs"]["megapixels"]
            self.assertEqual(builder._canvas_for(aspect, round(mp, 2) if mp else None), (w, h), aspect)
        with self.assertRaises(ValueError):
            builder.build_draft(base(enhance=True, aspect="16:9", width=768, height=1344))


class UpscaleTests(BuilderTestCase):
    def up(self, **kw):
        p = {"video": "j_1_w0.mp4", "brief": "A lighthouse at dusk.", "resolution": "2k", "width": 1344,
             "height": 768, "seed": 99, "output_prefix": "h3studio/j_1_up"}
        p.update(kw)
        return builder.build_upscale(p)

    def assertTargets(self, g, draft, target):
        self.assertEqual((g["2"]["inputs"]["target_width"], g["2"]["inputs"]["target_height"]), draft)
        for nid in ("11", "14"):
            self.assertEqual((g[nid]["inputs"]["width"], g[nid]["inputs"]["height"]), target)

    def test_landscape_2k(self):
        g, out = self.up()
        self.assertWellFormed(g, out)
        self.assertEqual(out, {"video": "23"})
        self.assertTargets(g, (1344, 768), (2560, 1440))
        self.assertEqual(g["1"]["inputs"]["video"], "j_1_w0.mp4")
        self.assertEqual(g["10"]["inputs"]["caption"], "A lighthouse at dusk.")
        self.assertEqual(g["17"]["inputs"]["noise_seed"], 99)
        self.assertEqual(g["23"]["inputs"]["filename_prefix"], "h3studio/j_1_up")
        self.assertEqual([g[n]["inputs"]["lora_name"] for n in ("6", "7", "8")],
                         ["minimax_h3_hyperflow_8step_v1.0_comfyui_pruned_bf16.safetensors",
                          "minimax_h3_lms_v1.0_r64.safetensors",
                          "minimax_h3_open_regenerate_2k_ic_comfy_bf16.safetensors"])
        self.assertEqual([g[n]["inputs"]["strength_model"] for n in ("6", "7", "8")], [1.0, 1.0, 1.0])
        self.assertEqual(g["16"]["inputs"]["sampler"], "up3")
        self.assertEqual(g["19"]["inputs"]["sampler_name"], "euler")
        self.assertTrue(g["15"]["inputs"]["pin_audio"])
        self.assertEqual(g["22"]["inputs"]["audio"], ["2", 1])
        self.assertEqual(g["23"]["inputs"]["audio"], ["22", 1])

    def test_landscape_1080p(self):
        g, _ = self.up(resolution="1080p")
        self.assertTargets(g, (1344, 768), (1920, 1088))
        self.assertTrue(g["22"]["inputs"]["crop"].startswith("auto"))

    def test_portrait(self):
        g, _ = self.up(width=768, height=1344, resolution="2k")
        self.assertTargets(g, (768, 1344), (1440, 2560))
        g, _ = self.up(width=768, height=1344, resolution="1080p")
        self.assertTargets(g, (768, 1344), (1088, 1920))

    def test_square_and_others(self):
        for (w, h), res, target in (((992, 992), "2k", (1440, 1440)), ((992, 992), "1080p", (1088, 1088)),
                                    ((1152, 864), "2k", (1920, 1440)), ((864, 1152), "1080p", (1088, 1440)),
                                    ((1504, 640), "1080p", (2560, 1088))):
            g, _ = self.up(width=w, height=h, resolution=res)
            self.assertTargets(g, (w, h), target)

    def test_bad_resolution(self):
        with self.assertRaises(ValueError):
            self.up(resolution="4k")
        with self.assertRaises(ValueError):
            self.up(video="")


def clip(**kw):
    p = {"brief": "[Shot 1] A lighthouse keeper climbs the stairs at dusk. @hero <Picture 1>", "mode": "fl2va",
         "width": 1344, "height": 768, "frames": 124, "steps": 20, "turbo": False, "seed": 77,
         "output_prefix": "cine/p1/c1", "images": [], "videos": [], "audios": [], "guides": []}
    p.update(kw)
    return p


class ClipTests(BuilderTestCase):
    def build(self, **kw):
        g, out = builder.build_clip(clip(**kw))
        self.assertWellFormed(g, out)
        self.assertEqual(out, {"video": "18", "brief": "19"})
        return g

    def test_ref2va_with_image_video_audio(self):
        g = self.build(mode="ref2va", frames=240, width=1350, height=760, ref_image_size="max",
                       images=[{"file": "a.png"}, {"file": "b.png"}],
                       videos=[{"file": "v.mp4", "audio": True}], audios=[{"file": "s.wav"}])
        self.assertEqual(g["1"]["inputs"]["unet_name"], builder.DIT_REF2VA)
        for nid in ("6", "7", "8"):
            self.assertNotIn(nid, g)
        cond = g["5"]["inputs"]
        self.assertEqual((cond["width"], cond["height"], cond["length"]), (1344, 768, 243))
        self.assertEqual(cond["ref_image_size"], "max")
        self.assertEqual(cond["ref_images.ref_image_0"], ["100", 0])
        self.assertEqual(cond["ref_images.ref_image_1"], ["101", 0])
        self.assertEqual(cond["ref_videos.ref_video_0"], ["120", 0])
        self.assertEqual(cond["ref_video_audios.ref_video_audio_0"], ["120", 2])
        self.assertEqual(cond["ref_audios.ref_audio_0"], ["140", 0])
        self.assertEqual(g["120"]["inputs"]["video"], "v.mp4")
        self.assertEqual(g["140"]["inputs"]["audio"], "s.wav")
        self.assertEqual(g["12"]["inputs"]["conditioning"], ["5", 0])
        self.assertEqual(g["15"]["inputs"]["latent_image"], ["5", 1])
        self.assertNotIn("10", g)
        self.assertEqual(g["12"]["inputs"]["model"], ["1", 0])
        self.assertEqual(g["14"]["inputs"]["steps"], 20)
        self.assertEqual(g["11"]["inputs"]["noise_seed"], 77)
        self.assertEqual(g["18"]["inputs"]["filename_prefix"], "cine/p1/c1")

    def test_fl2va_text_only(self):
        g = self.build(steps=12)
        self.assertEqual(g["1"]["inputs"]["unet_name"], builder.DIT_FL2VA)
        for nid in ("5", "7", "8"):
            self.assertNotIn(nid, g)
        c = g["6"]["inputs"]
        self.assertEqual((c["width"], c["height"], c["length"]), (1344, 768, 124))
        self.assertNotIn("first_frame", c)
        self.assertNotIn("last_frame", c)
        self.assertEqual(g["12"]["inputs"]["conditioning"], ["6", 0])
        self.assertEqual(g["15"]["inputs"]["latent_image"], ["6", 1])
        self.assertEqual(g["14"]["inputs"]["steps"], 12)
        self.assertFalse([n for n in g.values() if n["class_type"] == "MiniMaxH3AddGuide"])

    def test_fl2va_tail_and_image_guides(self):
        g = self.build(frames=243, guides=[
            {"file": "prev_tail.mp4", "kind": "video", "frame_idx": 0, "frames": 22, "audio": True},
            {"file": "end.png", "kind": "image", "frame_idx": -1}])
        tail, img = g["160"], g["161"]
        self.assertEqual(tail["class_type"], "VHS_LoadVideo")
        self.assertEqual(tail["inputs"], {"video": "prev_tail.mp4", "force_rate": 24, "custom_width": 0,
                                          "custom_height": 0, "frame_load_cap": 22, "skip_first_frames": 0,
                                          "select_every_nth": 1, "format": "None"})
        self.assertEqual(img, {"class_type": "LoadImage", "_meta": img["_meta"], "inputs": {"image": "end.png"}})
        first, second = g["180"]["inputs"], g["181"]["inputs"]
        self.assertEqual(g["180"]["class_type"], "MiniMaxH3AddGuide")
        self.assertEqual(first, {"positive": ["6", 0], "vae": ["3", 0], "latent": ["6", 1], "image": ["160", 0],
                                 "frame_idx": 0, "audio_vae": ["4", 0], "audio": ["160", 2]})
        self.assertEqual(second, {"positive": ["180", 0], "vae": ["3", 0], "latent": ["6", 1],
                                  "image": ["161", 0], "frame_idx": -1})
        self.assertEqual(g["12"]["inputs"]["conditioning"], ["181", 0])
        self.assertEqual(g["15"]["inputs"]["latent_image"], ["6", 1])

    def test_video_guide_without_audio(self):
        g = self.build(guides=[{"file": "t.mp4", "kind": "video", "frame_idx": -22, "frames": 22}])
        self.assertNotIn("audio", g["180"]["inputs"])
        self.assertNotIn("audio_vae", g["180"]["inputs"])
        self.assertEqual(g["12"]["inputs"]["conditioning"], ["180", 0])

    def test_ref2va_with_guide(self):
        g = self.build(mode="ref2va", images=[{"file": "hero.png"}],
                       guides=[{"file": "tail.mp4", "kind": "video", "frame_idx": 0, "frames": 5, "audio": False}])
        self.assertEqual(g["1"]["inputs"]["unet_name"], builder.DIT_REF2VA)
        self.assertEqual(g["180"]["inputs"]["positive"], ["5", 0])
        self.assertEqual(g["180"]["inputs"]["latent"], ["5", 1])
        self.assertEqual(g["12"]["inputs"]["conditioning"], ["180", 0])
        self.assertEqual(g["15"]["inputs"]["latent_image"], ["5", 1])
        self.assertEqual(g["5"]["inputs"]["ref_images.ref_image_0"], ["100", 0])

    def test_turbo_rules(self):
        g = self.build(turbo=True, steps=4)
        self.assertEqual(g["10"]["inputs"]["strength_model"], builder.TURBO_LORA_STRENGTH)
        self.assertEqual(g["10"]["inputs"]["lora_name"], builder.TURBO_LORA_FL2VA)
        self.assertEqual(g["10"]["inputs"]["model"], ["1", 0])
        self.assertEqual(g["12"]["inputs"]["model"], ["10", 0])
        self.assertEqual(g["14"]["inputs"]["model"], ["10", 0])
        self.assertEqual(g["14"]["inputs"]["steps"], 4)
        ref = builder.build_clip(clip(turbo=True, steps=8, mode="ref2va", images=[{"file": "a.png"}]))[0]
        self.assertEqual(ref["10"]["inputs"]["lora_name"], builder.TURBO_LORA_FL2VA)
        self.assertEqual(ref["14"]["class_type"], "ManualSigmas")
        self.assertEqual(set(ref["14"]["inputs"]), {"sigmas"})
        self.assertEqual(ref["15"]["inputs"]["sigmas"], ["14", 0])
        with self.assertRaises(ValueError):
            builder.build_clip(clip(turbo=True, guides=[{"file": "e.png", "kind": "image", "frame_idx": 0}]))

    def test_links_point_at_existing_nodes(self):
        for kw in (dict(), dict(turbo=True),
                   dict(mode="ref2va", images=[{"file": f"{i}.png"} for i in range(9)],
                        videos=[{"file": "v.mp4", "audio": True}], audios=[{"file": "s.wav"}],
                        guides=[{"file": "g.png", "kind": "image", "frame_idx": 10},
                                {"file": "t.mp4", "kind": "video", "frame_idx": -30, "frames": 22, "audio": True}])):
            g, _ = builder.build_clip(clip(**kw))
            for nid, key, (src, slot) in links(g):
                self.assertIn(src, g, f"{kw}: node {nid}.{key} points at missing node {src}")

    def test_brief_is_verbatim(self):
        brief = '@maya @speaks("Hi.") <Picture 1> [Shot 2] keeps @mentions as typed'
        g = self.build(mode="ref2va", brief=brief, images=[{"file": "maya.png", "name": "maya"}])
        self.assertEqual(g["9"]["inputs"]["value"], brief)
        self.assertEqual(g["19"]["inputs"]["text"], ["9", 0])

    def test_template_is_not_mutated(self):
        self.build(guides=[{"file": "e.png", "kind": "image", "frame_idx": 0}])
        self.assertNotIn("180", builder._template("draft_raw.json"))
        self.assertIn("10", builder._template("draft_raw.json"))

    def test_bad_params(self):
        img = [{"file": "a.png"}]
        for bad in (dict(brief=""), dict(brief=None), dict(mode="t2v"), dict(mode=None), dict(steps=0),
                    dict(steps=None), dict(output_prefix="../x"), dict(width=None),
                    dict(mode="ref2va"),
                    dict(images=img),
                    dict(mode="ref2va", images=[{"file": f"{i}.png"} for i in range(10)]),
                    dict(mode="ref2va", images=[{"file": f"{i}.png"} for i in range(9)],
                         videos=[{"file": "v.mp4", "audio": True}], audios=[{"file": "s.wav"}, {"file": "t.wav"}]),
                    dict(ref_image_size="huge"),
                    dict(guides=[{"file": "x", "kind": "audio", "frame_idx": 0}]),
                    dict(guides=[{"file": "", "kind": "image", "frame_idx": 0}]),
                    dict(guides=[{"file": "x.png", "kind": "image"}]),
                    dict(guides=[{"file": "x.png", "kind": "image", "frame_idx": 0, "audio": True}]),
                    dict(guides=[{"file": "x.mp4", "kind": "video", "frame_idx": 0}]),
                    dict(guides=[{"file": "x.mp4", "kind": "video", "frame_idx": 0, "frames": 0}]),
                    dict(guides=[{"file": "x.mp4", "kind": "video", "frame_idx": 110, "frames": 22}]),
                    dict(guides=[{"file": "x.mp4", "kind": "video", "frame_idx": -10, "frames": 22}]),
                    dict(guides=[{"file": "x.mp4", "kind": "video", "frame_idx": -130, "frames": 22}]),
                    dict(guides=[{"file": "x.png", "kind": "image", "frame_idx": 124}]),
                    dict(guides=[{"file": "x.png", "kind": "image", "frame_idx": -125}])):
            with self.assertRaises(ValueError, msg=str(bad)):
                builder.build_clip(clip(**bad))
        # the fit check runs against the snapped length (130 -> 141)
        g = self.build(frames=130, guides=[{"file": "x.mp4", "kind": "video", "frame_idx": 119, "frames": 22}])
        self.assertEqual(g["6"]["inputs"]["length"], 141)
        self.build(guides=[{"file": "x.png", "kind": "image", "frame_idx": -123},
                           {"file": "y.png", "kind": "image", "frame_idx": 123}])


if __name__ == "__main__":
    unittest.main()


class StyleLoraTests(BuilderTestCase):
    LORA = {"name": "HMNSFW-Extreme-Realism.safetensors", "strength": 0.8}

    def test_chained_after_turbo_and_alone(self):
        for quality, upstream in (("fast", "10"), ("standard", "1")):
            g, out = builder.build_draft(base(quality=quality, loras=[self.LORA]))
            self.assertWellFormed(g, out)
            self.assertEqual(g["30"]["class_type"], "LoraLoaderModelOnly")
            self.assertEqual(g["30"]["inputs"]["model"], [upstream, 0])
            self.assertEqual(g["30"]["inputs"]["strength_model"], 0.8)
            self.assertEqual(g["12"]["inputs"]["model"], ["30", 0])
            self.assertEqual(g["14"]["inputs"]["model"], ["30", 0])

    def test_clip_and_two_loras(self):
        g, out = builder.build_clip(clip(loras=[self.LORA, {"name": "b.safetensors", "strength": 1}]))
        self.assertWellFormed(g, out)
        self.assertEqual(g["31"]["inputs"]["model"], ["30", 0])
        self.assertEqual(g["12"]["inputs"]["model"], ["31", 0])

    def test_none_and_bad_input(self):
        g, _ = builder.build_draft(base())
        self.assertNotIn("30", g)
        for bad in ([{"name": ""}], [{"name": "a", "strength": 3}], [{"name": "a", "strength": "x"}]):
            with self.assertRaises(ValueError):
                builder.build_draft(base(loras=bad))
