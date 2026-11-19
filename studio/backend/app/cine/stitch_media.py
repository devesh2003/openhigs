"""ffmpeg helpers for the cinematic stitcher: frame-exact range extraction, chained cut / crossfade /
prequel joins of rendered clips, and a seam check.

All times are frames at config.FPS. A stitched output is exactly the sum of the kept ranges.

Frame counts are fixed inside the filter graph (trim by frame number) and checked with ffprobe
afterwards, not with `-frames:v`: once a video stream reaches -frames:v, ffmpeg 4.4 closes every
stream of the output and the last ~50 ms of buffered AAC audio is lost.
"""
from __future__ import annotations

import asyncio
import logging
import tempfile
from pathlib import Path
from typing import Any

from PIL import Image, ImageChops, ImageStat

from .. import config, media

log = logging.getLogger("studio.cine.stitch")

FPS = config.FPS
JOINS = ("cut", "crossfade", "prequel")
SAMPLE_RATE = 48000
_AFORMAT = f"aresample={SAMPLE_RATE},aformat=sample_fmts=fltp:sample_rates={SAMPLE_RATE}:channel_layouts=stereo"


def _t(frames: float) -> str:
    return f"{frames / FPS:.6f}"



def _s(seconds: float) -> str:
    return f"{seconds:.6f}"


async def extract_range(src: Path, dst: Path, start_frame: int, n_frames: int, with_audio: bool) -> None:
    """Write frames [start_frame, start_frame + n_frames) of `src` (resampled to 24 fps) to `dst`.

    The audio (when `with_audio` and the source has a track) covers the same time span, padded with
    silence if the source audio is shorter. Raises media.MediaError if the source is too short.
    """
    start_frame, n_frames = int(start_frame), int(n_frames)
    if start_frame < 0 or n_frames < 1:
        raise ValueError(f"bad range: start_frame={start_frame}, n_frames={n_frames}")
    info = await media.probe(src)
    if not info["has_video"]:
        raise media.MediaError(f"{src.name} has no video stream")
    audio = with_audio and info["has_audio"]
    end = start_frame + n_frames
    fc = f"[0:v]fps={FPS},trim=start_frame={start_frame}:end_frame={end},setpts=PTS-STARTPTS[v]"
    if audio:
        dur = _t(n_frames)
        fc += (f";[0:a]{_AFORMAT},atrim=start={_t(start_frame)}:end={_t(end)},asetpts=PTS-STARTPTS,"
               f"apad=whole_dur={dur},atrim=end={dur}[a]")
    cmd = [config.FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-i", str(src),
           "-filter_complex", fc, "-map", "[v]"]
    if audio:
        cmd += ["-map", "[a]", "-c:a", "aac", "-b:a", "192k", "-ar", str(SAMPLE_RATE)]
    cmd += ["-r", str(FPS), "-c:v", "libx264", "-crf", "12",
            "-preset", "medium", "-pix_fmt", "yuv420p", str(dst)]
    await media.run(cmd, timeout=900)
    got = (await media.probe(dst, count_frames=True))["frames"]
    if got != n_frames:
        raise media.MediaError(f"{src.name}: wanted frames {start_frame}..{end - 1}, got {got} frame(s)")


async def stitch(segments: list[dict], dst: Path, crossfade_frames: int = 5,
                 audio_crossfade_s: float = 0.1) -> dict[str, Any]:
    """Join kept ranges of clips into one h264/aac mp4; returns {frames, duration_s, seams}.

    Each segment is {path, keep_start, keep_end, join}; `join` attaches it to the previous one:
      'start'      the first segment.
      'cut'        hard concat.
      'crossfade'  B starts mid-shot: B[keep_start - X, keep_start) repeats A's last X kept frames
                   and is faded over them (audio: acrossfade of `audio_crossfade_s`).
      'prequel'    A runs on: A[keep_end, keep_end + X) repeats B's first X kept frames and is
                   faded into them (audio: A's tail runs `audio_crossfade_s` into B).
    X = crossfade_frames, clamped to the frames available; a join with X = 0 becomes a cut.
    Every segment is scaled to the first segment's size; a segment without audio gets silence.
    seams: [{atS, kind: 'cut'|'crossfade'}] with atS the output time where B's keep_start lands.
    """
    if not segments:
        raise ValueError("nothing to stitch")
    infos = await asyncio.gather(*(media.probe(Path(s["path"]), count_frames=True) for s in segments))
    segs = []
    for i, (seg, info) in enumerate(zip(segments, infos)):
        name = Path(seg["path"]).name
        join = seg.get("join") or ("start" if i == 0 else None)
        if i == 0 and join != "start":
            raise ValueError(f"segment 0 must have join 'start', got {join!r}")
        if i and join not in JOINS:
            raise ValueError(f"segment {i} join must be one of {list(JOINS)}, got {join!r}")
        if not info["has_video"] or not info["frames"]:
            raise media.MediaError(f"segment {i} ({name}) has no video frames")
        try:
            s, e = int(seg["keep_start"]), int(seg["keep_end"])
        except (KeyError, TypeError, ValueError):
            raise ValueError(f"segment {i} needs integer keep_start / keep_end") from None
        if s < info["frames"] < e:
            log.warning("segment %d (%s) keeps [%d, %d) but has %d frames; cutting at its end", i, name, s, e, info["frames"])
            e = info["frames"]
        if not 0 <= s < e <= info["frames"]:
            raise ValueError(f"segment {i} ({name}) keeps [{s}, {e}) but has {info['frames']} frames")
        segs.append({"path": Path(seg["path"]), "s": s, "e": e, "join": join, "frames": info["frames"],
                     "has_audio": info["has_audio"]})
    width, height = infos[0]["width"], infos[0]["height"]

    # Overlaps per join: X video frames and D audio seconds; 0 means a plain cut.
    kept_before = 0
    for i, seg in enumerate(segs):
        seg["x"], seg["d"], seg["at"] = 0, 0.0, kept_before
        kept = seg["e"] - seg["s"]
        if seg["join"] == "crossfade":
            seg["x"] = max(0, min(int(crossfade_frames), seg["s"], kept_before - 1))
            seg["d"] = max(0.0, min(float(audio_crossfade_s), seg["s"] / FPS))
        elif seg["join"] == "prequel":
            prev = segs[i - 1]
            seg["x"] = max(0, min(int(crossfade_frames), prev["frames"] - prev["e"], kept))
            seg["d"] = max(0.0, min(float(audio_crossfade_s), kept / FPS))
        if not seg["x"]:
            seg["d"] = 0.0
        kept_before += kept
    total = kept_before

    parts: list[str] = []
    for i, seg in enumerate(segs):
        nxt = segs[i + 1] if i + 1 < len(segs) else None
        pre_x = nxt["x"] if nxt and nxt["join"] == "prequel" else 0
        pre_d = nxt["d"] if nxt and nxt["join"] == "prequel" else 0.0
        own_x = seg["x"] if seg["join"] == "crossfade" else 0
        own_d = seg["d"] if seg["join"] == "crossfade" else 0.0
        vs, ve = seg["s"] - own_x, seg["e"] + pre_x
        a0, a1 = seg["s"] / FPS - own_d, seg["e"] / FPS + pre_d
        parts.append(f"[{i}:v]fps={FPS},trim=start_frame={vs}:end_frame={ve},settb=1/{FPS},"
                     f"setpts=N/({FPS}*TB),scale={width}:{height},setsar=1,format=yuv420p[v{i}]")
        dur = _s(a1 - a0)
        if seg["has_audio"]:
            parts.append(f"[{i}:a]{_AFORMAT},atrim=start={_s(a0)}:end={_s(a1)},asetpts=PTS-STARTPTS,"
                         f"apad=whole_dur={dur},atrim=end={dur}[a{i}]")
        else:
            parts.append(f"anullsrc=channel_layout=stereo:sample_rate={SAMPLE_RATE},"
                         f"atrim=end={dur},asetpts=PTS-STARTPTS[a{i}]")

    vr, ar = "v0", "a0"
    length = segs[0]["e"] - segs[0]["s"] + (segs[1]["x"] if len(segs) > 1 and segs[1]["join"] == "prequel" else 0)
    seams = []
    for i in range(1, len(segs)):
        seg = segs[i]
        x, d = seg["x"], seg["d"]
        kept = seg["e"] - seg["s"]
        vo, ao = f"vj{i}", f"aj{i}"
        if not x:
            parts.append(f"[{vr}][v{i}]concat=n=2:v=1:a=0,settb=1/{FPS}[{vo}]")
            added = kept
        else:
            offset = length - x
            # xfade leaves fractional timestamps; re-timing to whole frames keeps the next xfade's offset exact
            parts.append(f"[{vr}][v{i}]xfade=transition=fade:duration={_t(x)}:offset={_t(offset)},"
                         f"settb=1/{FPS},setpts=N/({FPS}*TB)[{vo}]")
            # crossfade: B' = X + kept; prequel: B = kept, the X overlap already sits in A's tail
            added = kept if seg["join"] == "crossfade" else kept - x
        if d:
            parts.append(f"[{ar}][a{i}]acrossfade=d={_s(d)}[{ao}]")
        else:
            parts.append(f"[{ar}][a{i}]concat=n=2:v=0:a=1[{ao}]")
        length += added
        nxt = segs[i + 1] if i + 1 < len(segs) else None
        if nxt and nxt["join"] == "prequel":
            length += nxt["x"]
        seams.append({"atS": round(seg["at"] / FPS, 6), "kind": "crossfade" if x else "cut"})
        vr, ar = vo, ao
    assert length == total, (length, total)
    parts.append(f"[{vr}]trim=end_frame={total}[vout]")
    parts.append(f"[{ar}]atrim=end={_t(total)}[aout]")

    dst.parent.mkdir(parents=True, exist_ok=True)
    cmd = [config.FFMPEG, "-hide_banner", "-loglevel", "error", "-y"]
    for seg in segs:
        cmd += ["-i", str(seg["path"])]
    cmd += ["-filter_complex", ";".join(parts), "-map", "[vout]", "-map", "[aout]",
            "-r", str(FPS), "-c:v", "libx264", "-crf", "16", "-preset", "medium",
            "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", "-ar", str(SAMPLE_RATE),
            "-movflags", "+faststart", str(dst)]
    await media.run(cmd, timeout=3600)
    got = (await media.probe(dst, count_frames=True))["frames"]
    if got != total:
        raise media.MediaError(f"stitched {got} frame(s), expected {total}")
    return {"frames": total, "duration_s": round(total / FPS, 6), "seams": seams}


async def frame_diff(path: Path, at_s: float) -> float:
    """Mean absolute RGB difference (0-255) between the frames just before and just after `at_s`."""
    k = max(1, round(at_s * FPS))
    with tempfile.TemporaryDirectory(prefix="seam-") as tmp:
        pattern = Path(tmp) / "f%d.png"
        cmd = [config.FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-i", str(path),
               "-vf", f"select=between(n\\,{k - 1}\\,{k})", "-vsync", "0", "-frames:v", "2", str(pattern)]
        await media.run(cmd, timeout=300)
        a, b = Path(tmp) / "f1.png", Path(tmp) / "f2.png"
        if not b.exists():
            raise media.MediaError(f"{path.name} has no frames around {at_s:.3f}s")
        return await asyncio.to_thread(_mean_diff, a, b)


def _mean_diff(a: Path, b: Path) -> float:
    with Image.open(a) as ia, Image.open(b) as ib:
        diff = ImageChops.difference(ia.convert("RGB"), ib.convert("RGB"))
        return float(sum(ImageStat.Stat(diff).mean) / 3)
