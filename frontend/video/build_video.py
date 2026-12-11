"""Builds the showcase video from the recorded clips:  video-out/amber_computer_showcase.mp4

  1. cut each scene from its clip (scenes 3-4 by the marks record.rec.ts wrote), sped up where needed
  2. crossfade the 6 scenes (0.5 s)
  3. audio: the voiceover per scene + a soft music bed (synthesised here, so no licensing) + quiet whooshes,
     with the music ducking under the voice
  4. H.264 + AAC, 1920x1080, ready to upload

Needs ffmpeg: `pip install imageio-ffmpeg` (or ffmpeg on PATH). Run from anywhere:
    python frontend/video/build_video.py
"""
import json
import shutil
import subprocess
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "video-out"
RAW, MARKS, VO, WORK = OUT / "raw", OUT / "marks", OUT / "vo", OUT / "work"
FPS, XF = 25, 0.5  # frames per second, crossfade seconds

try:
    import imageio_ffmpeg
    FF = imageio_ffmpeg.get_ffmpeg_exe()
except ImportError:
    FF = shutil.which("ffmpeg") or "ffmpeg"


def ff(*args: str) -> None:
    subprocess.run([FF, "-v", "error", "-y", *args], check=True)


def clip(name: str) -> Path:
    return next(RAW.glob(f"record.rec.ts-{name}*")) / "video.webm"


def marks(scene: str) -> dict:
    return json.loads((MARKS / f"{scene}.json").read_text())


def secs(wav: Path) -> float:
    with wave.open(str(wav)) as w:
        return w.getnframes() / w.getframerate()


# (scene, voiceover file, length in the final video)
SCENES = [("s1", "s1_problem", 12.5), ("s2", "s2_intro", 13.0), ("s3", "s3_workflow", 25.0),
          ("s4", "s4_capabilities", 15.5), ("s5", "s5_vision", 12.5), ("s6", "s6_close", 8.0)]


def segments(scene: str) -> list[tuple[str, float, float, float]]:
    """(clip, from, to, seconds in the final video) - a segment longer than its slot is sped up."""
    m = marks(scene)
    if scene == "s3":
        # slot lengths follow the measured voiceover: approval at 13.6 s, replies at 17.8 s (voiceover.json)
        return [("s3-workflow", m["typing"] - 0.8, m["plan_done"], 13.4),       # ask -> plan forms
                ("s3-workflow", m["approvals"] + 0.4, m["approved_one"], 4.4),   # one approval, on camera
                ("s3-workflow", m["journey"] + 0.3, m["replies_end"], 5.2),      # 3 days pass, replies read
                ("s3-workflow", m["report"], m["end"], 2.0 + XF)]                # completed, final report
    if scene == "s4":
        return [("s4-capabilities", m[f"c{i}"] - 0.1, m[f"c{i}"] + 3.0, 3.1 + (XF if i == 4 else 0))
                for i in range(5)]
    length = dict((s, d) for s, _, d in SCENES)[scene]
    names = {"s1": "s1-problem", "s2": "s2-intro", "s5": "s5-vision", "s6": "s6-close"}
    return [(names[scene], m["start"], m["start"] + length + XF, length + XF)]


def build_scene(scene: str) -> Path:
    """One silent mp4 per scene, exactly its slot length (+ the crossfade overlap)."""
    parts = []
    for i, (name, a, b, slot) in enumerate(segments(scene)):
        part = WORK / f"{scene}_{i}.mp4"
        speed = (b - a) / slot
        ff("-ss", f"{max(a, 0):.3f}", "-to", f"{b:.3f}", "-i", str(clip(name)),
           "-vf", f"setpts=PTS/{speed:.4f},fps={FPS},tpad=stop_mode=clone:stop_duration=2,trim=duration={slot:.3f},"
                  "format=yuv420p", "-an", "-c:v", "libx264", "-preset", "medium", "-crf", "16", str(part))
        parts.append(part)
    out = WORK / f"{scene}.mp4"
    if len(parts) == 1:
        parts[0].replace(out)
    else:  # hard cuts inside a scene would jar: a quick 0.25 s dissolve between its parts
        inputs = sum((["-i", str(p)] for p in parts), [])
        lengths = [s[3] for s in segments(scene)]
        chain, prev, t = [], "[0:v]", 0.0
        for i in range(1, len(parts)):
            t += lengths[i - 1] - 0.25  # each 0.25 s dissolve overlaps two parts, so it shortens the scene
            tag = f"[v{i}]"
            chain.append(f"{prev}[{i}:v]xfade=transition=fade:duration=0.25:offset={t:.3f}{tag}")
            prev = tag
        # ...so hold the last frame for those 0.25 s steps: the scene stays exactly its slot length
        chain.append(f"{prev}tpad=stop_mode=clone:stop_duration=2,trim=duration={sum(lengths):.3f}[out]")
        prev = "[out]"
        ff(*inputs, "-filter_complex", ";".join(chain), "-map", prev, "-c:v", "libx264", "-preset", "medium",
           "-crf", "16", "-pix_fmt", "yuv420p", str(out))
    return out


def main() -> None:
    WORK.mkdir(parents=True, exist_ok=True)
    files = [build_scene(s) for s, _, _ in SCENES]

    # --- video: crossfade the scenes. Each scene file is its slot + XF long, so scene i starts fading in exactly
    #     at the sum of the earlier slots, and the whole video is the sum of the slots.
    inputs = sum((["-i", str(f)] for f in files), [])
    chain, prev, starts, t = [], "[0:v]", [0.0], 0.0
    for i in range(1, len(files)):
        t += SCENES[i - 1][2]
        starts.append(t)
        chain.append(f"{prev}[{i}:v]xfade=transition=fade:duration={XF}:offset={t:.3f}[x{i}]")
        prev = f"[x{i}]"
    total = sum(d for _, _, d in SCENES)
    chain.append(f"{prev}fade=t=in:st=0:d=0.6,fade=t=out:st={total - 1.2:.3f}:d=1.2,trim=duration={total:.3f}[v]")
    video = WORK / "video.mp4"
    ff(*inputs, "-filter_complex", ";".join(chain), "-map", "[v]", "-c:v", "libx264", "-preset", "slow",
       "-crf", "17", "-pix_fmt", "yuv420p", "-r", str(FPS), str(video))

    # --- audio: voiceover at each scene start (+0.4 s), music bed, whooshes at the transitions
    cues_cfg = json.loads((Path(__file__).with_name("voiceover.json")).read_text(encoding="utf-8"))["scenes"]
    vo_in, vo_mix = [], []
    for i, (scene, vo, length) in enumerate(SCENES):
        cues = cues_cfg[vo]
        for k, (at, text) in enumerate(cues):
            wav = VO / f"{vo}_{k}.wav"
            ends = at + secs(wav)
            limit = cues[k + 1][0] if k + 1 < len(cues) else length + 0.3
            if ends > limit:  # a sentence must never talk over the next one or run past its picture
                raise SystemExit(f"{vo} cue {k} ('{text[:40]}…') ends at {ends:.1f} s, after {limit:.1f} s")
            j = len(vo_in) // 2
            vo_in += ["-i", str(wav)]
            ms = int((starts[i] + at) * 1000)
            vo_mix.append(f"[{j}:a]aresample=48000,adelay={ms}|{ms},apad[vo{j}]")
    n = len(vo_mix)  # voiceover cues
    scenes_n = len(SCENES)
    chord_a = "0.20*sin(2*PI*110*t)+0.13*sin(2*PI*164.81*t)+0.10*sin(2*PI*220*t)+0.08*sin(2*PI*261.63*t)"
    chord_b = "0.20*sin(2*PI*87.31*t)+0.13*sin(2*PI*130.81*t)+0.10*sin(2*PI*174.61*t)+0.08*sin(2*PI*261.63*t)"
    music = (f"aevalsrc='(if(lt(mod(t,16),8),{chord_a},{chord_b}))*(0.75+0.25*sin(2*PI*0.12*t))':s=48000:d={total}"
             ",lowpass=f=900,aecho=0.8:0.7:120|260:0.35|0.25,volume=0.32"
             f",afade=t=in:d=2.5,afade=t=out:st={total - 3:.2f}:d=3[mus]")
    whoosh = []
    for i, s in enumerate(starts[1:], 1):
        ms = int((s - 0.25) * 1000)
        whoosh.append(f"anoisesrc=c=pink:d=0.8:a=0.35,highpass=f=300,lowpass=f=3500,"
                      f"afade=t=in:d=0.35,afade=t=out:st=0.35:d=0.45,volume=0.22,adelay={ms}|{ms},apad[w{i}]")
    mix_vo = "".join(f"[vo{i}]" for i in range(n))
    mix_w = "".join(f"[w{i}]" for i in range(1, scenes_n))  # one whoosh per scene change
    graph = ";".join(vo_mix + [music] + whoosh + [
        f"{mix_vo}amix=inputs={n}:normalize=0,volume=1.6,asplit=2[voice][key]",
        "[mus][key]sidechaincompress=threshold=0.03:ratio=6:attack=20:release=400[ducked]",
        f"[voice][ducked]{mix_w}amix=inputs={2 + scenes_n - 1}:normalize=0,alimiter=limit=0.8,"
        f"atrim=duration={total},aformat=channel_layouts=stereo[a]"])  # stereo: plays centred everywhere
    audio = WORK / "audio.wav"
    ff(*vo_in, "-filter_complex", graph, "-map", "[a]", "-ar", "48000", str(audio))

    final = OUT / "amber_computer_showcase.mp4"
    ff("-i", str(video), "-i", str(audio), "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-shortest",
       "-movflags", "+faststart", str(final))
    print(f"{final}  ({total:.1f} s)")


if __name__ == "__main__":
    main()
