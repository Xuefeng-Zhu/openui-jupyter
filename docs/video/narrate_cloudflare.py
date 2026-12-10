"""Re-voice the demo with Cloudflare Workers AI Deepgram Aura-2 and remux it.

Usage: python docs/video/narrate_cloudflare.py [--speaker apollo]
Needs CLOUDFLARE_ACCOUNT_ID (or --account) and an API token on the request
(the sandbox proxy injects it). The video stream is copied unchanged.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
DURATION = 65.0
RATE = 24000


def run(*args: str) -> str:
    return subprocess.run(args, check=True, capture_output=True, text=True).stderr


def duration(path: Path) -> float:
    return float(subprocess.check_output([
        "ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)
    ]))


def seconds(stamp: str) -> float:
    minutes, rest = stamp.split(":")
    return 60 * int(minutes) + float(rest)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--account", default=os.environ.get("CLOUDFLARE_ACCOUNT_ID", "62694a02d05e9f529bba1664135adc2f"))
    parser.add_argument("--model", default="@cf/deepgram/aura-2-en")
    parser.add_argument("--speaker", default="apollo")
    parser.add_argument("--video", type=Path, default=HERE / "openui-jupyter-demo.mp4")
    parser.add_argument("--output", type=Path, default=HERE / "openui-jupyter-demo.mp4")
    args = parser.parse_args()

    slots = re.findall(
        r"^\| (\d\d:\d\d\.\d\d) \| (\d\d:\d\d\.\d\d) \| [^|]+ \| ([^|]+) \|$",
        (HERE / "script.md").read_text(), re.MULTILINE,
    )
    url = f"https://api.cloudflare.com/client/v4/accounts/{args.account}/ai/run/{args.model}"
    work = Path(tempfile.mkdtemp(prefix="cf-voice-"))
    inputs, filters = [], []
    for index, (start_text, end_text, line) in enumerate(slots):
        start, end = seconds(start_text), seconds(end_text)
        clip = work / f"{index}.mp3"
        # curl: the sandbox proxy injects the Cloudflare token on proxied requests.
        subprocess.run([
            "curl", "-s", "-X", "POST", url, "-H", "Content-Type: application/json",
            "-d", json.dumps({"text": line.strip(), "speaker": args.speaker}), "-o", str(clip),
        ], check=True)
        if clip.stat().st_size < 2000:
            raise SystemExit(f"TTS failed for line {index}: {clip.read_text(errors='ignore')[:300]}")
        length = duration(clip)
        tempo = max(1.0, length / (end - start))
        if tempo > 1.35:
            raise SystemExit(f"Line {index} too long for its slot ({length:.2f}s > {end - start:.2f}s)")
        inputs += ["-i", str(clip)]
        filters.append(
            f"[{index}:a]aresample={RATE},atempo={tempo:.3f},adelay={round(start * 1000)}:all=1[s{index}]"
        )
        print(f"{start_text}  {length:.2f}s x{tempo:.2f}  {line.strip()}", flush=True)
    mix = "".join(f"[s{i}]" for i in range(len(slots)))
    filters.append(f"{mix}amix=inputs={len(slots)}:normalize=0,apad,atrim=end={DURATION}[n]")
    wav = work / "narration.wav"
    run("ffmpeg", "-y", "-loglevel", "error", *inputs, "-filter_complex", ";".join(filters),
        "-map", "[n]", "-ar", str(RATE), str(wav))

    loud = "loudnorm=I=-16:TP=-2:LRA=7"
    report = run("ffmpeg", "-i", str(wav), "-af", loud + ":print_format=json", "-f", "null", "-")
    m = json.loads(re.search(r"\{[^{}]+\}", report).group())
    levels = (f"measured_I={m['input_i']}:measured_TP={m['input_tp']}:measured_LRA={m['input_lra']}"
              f":measured_thresh={m['input_thresh']}:offset={m['target_offset']}:linear=true")
    temp = work / "out.mp4"
    run("ffmpeg", "-y", "-loglevel", "error", "-i", str(args.video), "-i", str(wav),
        "-map", "0:v", "-map", "1:a", "-c:v", "copy", "-af", f"{loud}:{levels}",
        "-c:a", "aac", "-b:a", "128k", "-ar", "48000", "-t", str(DURATION),
        "-movflags", "+faststart", str(temp))
    shutil.move(str(temp), str(args.output))
    print(f"{args.output}: {duration(args.output):.2f}s", flush=True)


if __name__ == "__main__":
    main()
