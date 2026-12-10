"""Synthesize the local narration and assemble the demo MP4 with FFmpeg."""

from __future__ import annotations

import argparse
import json
import re
import subprocess
from pathlib import Path

import numpy as np
import onnxruntime as ort
import soundfile as sf
from kokoro_onnx import Kokoro

HERE = Path(__file__).resolve().parent
DURATION = 65.0
SAMPLE_RATE = 24000
TYPING_START = 21.6
TYPING_END = 25.6
RAW_LENGTH = 67.0


def ffmpeg(*args: str) -> str:
    return subprocess.run(
        ["ffmpeg", "-hide_banner", "-nostdin", "-y", *args],
        check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True,
    ).stderr


def seconds(timestamp: str) -> float:
    minutes, remainder = timestamp.split(":")
    return 60 * int(minutes) + float(remainder)


def narrate(models: Path, wav: Path) -> None:
    slots = re.findall(
        r"^\| (\d\d:\d\d\.\d\d) \| (\d\d:\d\d\.\d\d) \| [^|]+ \| ([^|]+) \|$",
        (HERE / "script.md").read_text(),
        re.MULTILINE,
    )
    if not 7 <= len(slots) <= 10:
        raise ValueError("Expected 7–10 narration slots in script.md")
    session_options = ort.SessionOptions()
    session_options.intra_op_num_threads = 2
    session = ort.InferenceSession(
        str(models / "kokoro-v1.0.onnx"), session_options, providers=["CPUExecutionProvider"]
    )
    kokoro = Kokoro.from_session(session, str(models / "voices-v1.0.bin"))
    mix = np.zeros(round(DURATION * SAMPLE_RATE), dtype=np.float32)
    previous_end = 0.0
    for start_text, end_text, line in slots:
        start, end = seconds(start_text), seconds(end_text)
        if not previous_end <= start < end <= DURATION:
            raise ValueError(f"Invalid narration slot {start_text} to {end_text}")
        previous_end = end
        for speed in (1.0, 1.05, 1.1, 1.15, 1.2, 1.25, 1.3, 1.35):
            samples, rate = kokoro.create(line.strip(), voice="am_michael", speed=speed, lang="en-us")
            if rate != SAMPLE_RATE:
                raise ValueError(f"Unexpected Kokoro sample rate {rate}")
            if len(samples) <= round((end - start) * rate):
                break
        else:
            raise ValueError(f"Narration does not fit its slot at {start_text}: {line}")
        offset = round(start * rate)
        mix[offset : offset + len(samples)] = samples
        print(f"{start_text}  {len(samples) / rate:.2f}s at {speed:.2f}×  {line}", flush=True)
    sf.write(wav, mix, SAMPLE_RATE)


def assemble(webm: Path, wav: Path, output: Path) -> None:
    # A full-screen black preroll is the recording time reference. Browser
    # startup and kernel preparation happen before it, outside the final cut.
    capture_length = float(subprocess.check_output([
        "ffprobe", "-v", "error", "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1", str(webm),
    ]))
    start = None
    for window_start, window_length in (
        (max(0.0, capture_length - RAW_LENGTH - 6), 9.0),
        (0.0, capture_length),
    ):
        scan = ffmpeg(
            "-ss", str(window_start), "-i", str(webm), "-t", str(window_length), "-an",
            "-vf", "scale=160:90,blackdetect=d=0.75:pix_th=0.04:pic_th=0.99",
            "-f", "null", "-",
        )
        markers = re.findall(r"black_end:(\d+(?:\.\d+)?)", scan)
        if markers:
            start = window_start + float(markers[-1])
            break
    if start is None:
        raise RuntimeError("No black preroll found in the capture")
    print(f"Title starts at {start:.3f}s in the capture", flush=True)

    loudness = "loudnorm=I=-16:TP=-2:LRA=7"
    report = ffmpeg(
        "-i", str(wav), "-af", loudness + ":print_format=json", "-f", "null", "-"
    )
    measurements = json.loads(re.search(r"\{[^{}]+\}", report).group())
    levels = ":".join(
        f"measured_{target}={measurements[source]}"
        for target, source in (
            ("I", "input_i"), ("TP", "input_tp"), ("LRA", "input_lra"), ("thresh", "input_thresh")
        )
    )
    graph = ";".join(
        [
            "[0:v]setpts=PTS-STARTPTS,split=3[a][b][c]",
            f"[a]trim=end={TYPING_START},setpts=PTS-STARTPTS[before]",
            f"[b]trim=start={TYPING_START}:end={TYPING_END},setpts=(PTS-STARTPTS)/2[typing]",
            f"[c]trim=start={TYPING_END}:end={RAW_LENGTH},setpts=PTS-STARTPTS[after]",
            "[before][typing][after]concat=n=3:v=1:a=0,fps=25,"
            f"tpad=stop_mode=clone:stop_duration=0.2,trim=duration={DURATION},format=yuv420p[v]",
        ]
    )
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = output.with_suffix(".tmp.mp4")
    try:
        ffmpeg(
            "-loglevel", "error", "-ss", str(start), "-i", str(webm), "-i", str(wav),
            "-filter_complex_threads", "2", "-filter_complex", graph, "-map", "[v]", "-map", "1:a",
            "-af", f"{loudness}:{levels}:offset={measurements['target_offset']}:linear=true",
            "-c:v", "libx264", "-crf", "18", "-preset", "veryfast", "-threads", "4",
            "-c:a", "aac", "-b:a", "128k", "-ar", "48000", "-movflags", "+faststart",
            str(temporary),
        )
        probe = subprocess.check_output(
            ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(temporary)]
        )
        media = json.loads(probe)
        video, audio = media["streams"]
        size, duration = temporary.stat().st_size, float(media["format"]["duration"])
        if (video["codec_name"], video["width"], video["height"], audio["codec_name"]) != (
            "h264", 1920, 1080, "aac"
        ) or abs(duration - DURATION) > 0.08 or size >= 25_000_000:
            raise ValueError(f"Unexpected video format, duration ({duration}s) or size ({size} bytes)")
        temporary.replace(output)
        print(f"{output}: {duration:.2f}s, {size:,} bytes", flush=True)
    finally:
        temporary.unlink(missing_ok=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("work", type=Path, help="Scratch directory containing capture.webm")
    parser.add_argument("--models", type=Path, default=Path("/workspace/work/tts"))
    parser.add_argument("--output", type=Path, default=HERE / "openui-jupyter-demo.mp4")
    parser.add_argument("--reuse-wav", action="store_true", help="Use an existing narration.wav")
    args = parser.parse_args()
    wav = args.work / "narration.wav"
    if not args.reuse_wav:
        narrate(args.models, wav)
    assemble(args.work / "capture.webm", wav, args.output)


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as error:
        raise SystemExit(error.stderr or str(error)) from error
