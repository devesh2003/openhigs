"""ffmpeg / ffprobe / Pillow helpers."""
from __future__ import annotations

import asyncio
import json
import logging
import textwrap
from fractions import Fraction
from pathlib import Path
from typing import Any

from PIL import Image, ImageOps

from . import config

log = logging.getLogger("studio.media")

THUMB_MAX = 640


class MediaError(Exception):
    pass


async def run(cmd: list[str], timeout: float | None = None) -> str:
    """Run a command; return stdout. Kills the process if the awaiting task is cancelled."""
    log.debug("exec: %s", " ".join(cmd))
    proc = await asyncio.create_subprocess_exec(
        *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout)
    except (asyncio.CancelledError, asyncio.TimeoutError):
        if proc.returncode is None:
            proc.kill()
            try:
                await asyncio.wait_for(proc.wait(), 5)
            except Exception:
                pass
        raise
    if proc.returncode != 0:
        tail = err.decode(errors="replace").strip().splitlines()[-8:]
        raise MediaError(f"{Path(cmd[0]).name} failed (exit {proc.returncode}): " + " | ".join(tail))
    return out.decode(errors="replace")


def _fps(rate: str | None) -> float | None:
    try:
        f = Fraction(rate)  # type: ignore[arg-type]
        return float(f) if f else None
    except (TypeError, ValueError, ZeroDivisionError):
        return None


async def probe(path: Path, count_frames: bool = False) -> dict[str, Any]:
    cmd = [config.FFPROBE, "-v", "error", "-show_streams", "-show_format", "-of", "json"]
    if count_frames:
        cmd.append("-count_packets")
    cmd.append(str(path))
    data = json.loads(await run(cmd, timeout=120))
    streams = data.get("streams", [])
    fmt = data.get("format", {})
    vstreams = [
        s for s in streams
        if s.get("codec_type") == "video" and not (s.get("disposition") or {}).get("attached_pic")
    ]
    astreams = [s for s in streams if s.get("codec_type") == "audio"]
    info: dict[str, Any] = {
        "format": fmt.get("format_name", ""),
        "has_video": bool(vstreams),
        "has_audio": bool(astreams),
        "width": None, "height": None, "fps": None, "frames": None,
        "video_codec": None,
        "duration": None,
    }
    try:
        info["duration"] = float(fmt["duration"])
    except (KeyError, TypeError, ValueError):
        pass
    if vstreams:
        v = vstreams[0]
        info["width"], info["height"] = v.get("width"), v.get("height")
        info["video_codec"] = v.get("codec_name")
        info["fps"] = _fps(v.get("avg_frame_rate")) or _fps(v.get("r_frame_rate"))
        frames = v.get("nb_read_packets") or v.get("nb_frames")
        try:
            info["frames"] = int(frames) if frames else None
        except ValueError:
            info["frames"] = None
        if info["duration"] is None:
            try:
                info["duration"] = float(v["duration"])
            except (KeyError, TypeError, ValueError):
                pass
        if info["frames"] is None and info["duration"] and info["fps"]:
            info["frames"] = round(info["duration"] * info["fps"])
    elif astreams and info["duration"] is None:
        try:
            info["duration"] = float(astreams[0]["duration"])
        except (KeyError, TypeError, ValueError):
            pass
    return info


def image_thumb_sync(src: Path, dst: Path) -> tuple[int, int]:
    """Write a JPG thumbnail; return the (EXIF-corrected) full image size."""
    with Image.open(src) as im:
        im = ImageOps.exif_transpose(im)
        size = im.size
        im.thumbnail((THUMB_MAX, THUMB_MAX))
        if im.mode != "RGB":
            if im.mode in ("RGBA", "LA", "P"):
                im = im.convert("RGBA")
                bg = Image.new("RGB", im.size, (20, 20, 20))
                bg.paste(im, mask=im.split()[-1])
                im = bg
            else:
                im = im.convert("RGB")
        im.save(dst, "JPEG", quality=85)
    return size


async def video_thumb(src: Path, dst: Path, at: float = 0.0) -> None:
    vf = f"scale='min({THUMB_MAX},iw)':-2"
    cmd = [config.FFMPEG, "-hide_banner", "-loglevel", "error", "-y"]
    if at > 0:
        cmd += ["-ss", f"{at:.3f}"]
    cmd += ["-i", str(src), "-frames:v", "1", "-vf", vf, "-q:v", "3", str(dst)]
    try:
        await run(cmd, timeout=60)
    except MediaError:
        if at <= 0:
            raise
        await video_thumb(src, dst, 0.0)
    if not dst.exists():
        raise MediaError("thumbnail was not written")


# ---------------------------------------------------------------- upscale windows

def plan_windows(frames: int, window: int = config.UPSCALE_WINDOW,
                 min_frames: int = config.UPSCALE_MIN_FRAMES) -> list[dict[str, int]]:
    """Split `frames` into upscaler windows.

    Each entry: start/end (source frames, end exclusive), pad (frames of last-frame hold appended
    so the window reaches `window`), drop (leading frames overlapping the previous window), and
    keep (frames this window contributes to the final video, taken after `drop`).
    """
    if frames <= 0:
        raise ValueError("video has no frames")
    if frames <= window:
        pad = window - frames if frames < min_frames else 0
        return [{"start": 0, "end": frames, "pad": pad, "drop": 0, "keep": frames}]
    plans: list[dict[str, int]] = []
    start = 0
    while start + window < frames:
        plans.append({"start": start, "end": start + window, "pad": 0, "drop": 0, "keep": window})
        start += window
    last_start = frames - window
    drop = plans[-1]["end"] - last_start
    plans.append({"start": last_start, "end": frames, "pad": 0, "drop": drop, "keep": window - drop})
    assert sum(p["keep"] for p in plans) == frames
    return plans


async def extract_window(src: Path, dst: Path, plan: dict[str, int], has_audio: bool,
                         fps: int = config.FPS) -> None:
    s, e, pad = plan["start"], plan["end"], plan["pad"]
    vf = f"trim=start_frame={s}:end_frame={e},setpts=PTS-STARTPTS"
    if pad:
        vf += f",tpad=stop_mode=clone:stop={pad}"
    total = e - s + pad
    fc = f"[0:v]{vf}[v]"
    if has_audio:
        af = f"atrim=start={s / fps:.6f}:end={e / fps:.6f},asetpts=PTS-STARTPTS"
        if pad:
            af += f",apad=whole_dur={total / fps:.6f}"
        fc += f";[0:a]{af}[a]"
    cmd = [config.FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-i", str(src),
           "-filter_complex", fc, "-map", "[v]"]
    if has_audio:
        cmd += ["-map", "[a]", "-c:a", "aac", "-b:a", "192k"]
    cmd += ["-frames:v", str(total), "-r", str(fps), "-c:v", "libx264", "-crf", "10",
            "-preset", "medium", "-pix_fmt", "yuv420p", str(dst)]
    await run(cmd, timeout=900)


async def merge_windows(windows: list[Path], plans: list[dict[str, int]], audio_src: Path,
                        audio_has_stream: bool, dst: Path, total_frames: int,
                        fps: int = config.FPS) -> None:
    """Trim overlaps, concat upscaled windows, remux the original draft audio."""
    first = await probe(windows[0])
    w, h = first["width"], first["height"]
    if not w or not h:
        raise MediaError("upscaled window has no video stream")
    parts = []
    for i, (path, plan) in enumerate(zip(windows, plans)):
        if i:
            info = await probe(path, count_frames=True)
            if info["frames"] is not None and info["frames"] < plan["drop"] + plan["keep"]:
                log.warning("window %d has %s frames, expected >= %d", i, info["frames"],
                            plan["drop"] + plan["keep"])
        parts.append(
            f"[{i}:v]trim=start_frame={plan['drop']}:end_frame={plan['drop'] + plan['keep']},"
            f"setpts=N/({fps}*TB),scale={w}:{h},setsar=1[v{i}]"
        )
    n = len(windows)
    fc = ";".join(parts) + ";" + "".join(f"[v{i}]" for i in range(n)) + f"concat=n={n}:v=1:a=0[vout]"
    cmd = [config.FFMPEG, "-hide_banner", "-loglevel", "error", "-y"]
    for p in windows:
        cmd += ["-i", str(p)]
    cmd += ["-i", str(audio_src), "-filter_complex", fc, "-map", "[vout]"]
    if audio_has_stream:
        cmd += ["-map", f"{n}:a:0", "-c:a", "aac", "-b:a", "192k"]
    cmd += ["-frames:v", str(total_frames), "-r", str(fps), "-c:v", "libx264", "-crf", "16",
            "-preset", "slow", "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(dst)]
    await run(cmd, timeout=3600)


# ---------------------------------------------------------------- mock media

def _escape_path_for_filter(p: Path) -> str:
    return str(p).replace("\\", "\\\\").replace(":", "\\:").replace("'", "\\'")


async def mock_draft_video(dst: Path, width: int, height: int, frames: int, text: str,
                           work: Path, fps: int = config.FPS, freq: int = 440) -> None:
    duration = frames / fps
    work.mkdir(parents=True, exist_ok=True)
    wrap = max(20, int(width / 28))
    lines = textwrap.wrap(" ".join(text.split()), wrap)[:5] or ["(no prompt)"]
    textfile = work / "overlay.txt"
    textfile.write_text("\n".join(lines))
    fontsize = max(16, height // 26)
    vf = [f"drawtext=fontfile={_escape_path_for_filter(Path(config.FONT_FILE))}"
          f":textfile={_escape_path_for_filter(textfile)}:expansion=none"
          f":fontsize={fontsize}:fontcolor=white:line_spacing=6:box=1:boxcolor=black@0.55:boxborderw=12"
          f":x=(w-text_w)/2:y=h-text_h-{fontsize * 2}"]
    if not Path(config.FONT_FILE).exists():
        vf = []
    cmd = [config.FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
           "-f", "lavfi", "-i", f"testsrc2=size={width}x{height}:rate={fps}:duration={duration:.6f}",
           "-f", "lavfi", "-i", f"sine=frequency={freq}:sample_rate=48000:duration={duration:.6f}"]
    if vf:
        cmd += ["-vf", ",".join(vf)]
    cmd += ["-frames:v", str(frames), "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
            "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", str(dst)]
    await run(cmd, timeout=600)


async def mock_upscale_window(src: Path, dst: Path, width: int, height: int, label: str) -> None:
    vf = (f"scale={width}:{height}:force_original_aspect_ratio=increase:flags=lanczos,"
          f"crop={width}:{height},setsar=1")
    if Path(config.FONT_FILE).exists():
        vf += (f",drawtext=fontfile={_escape_path_for_filter(Path(config.FONT_FILE))}:expansion=none"
               f":text='{label}':fontsize={height // 20}:fontcolor=yellow:box=1:boxcolor=black@0.5"
               f":boxborderw=10:x=30:y=30")
    cmd = [config.FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-i", str(src), "-vf", vf,
           "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p",
           "-c:a", "copy", str(dst)]
    await run(cmd, timeout=1800)
