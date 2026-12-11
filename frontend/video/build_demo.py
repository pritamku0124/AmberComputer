"""Builds the 5-MINUTE DEMO video:  video-out/amber_computer_demo.mp4  (must stay under 5:00)

Input (from `npx playwright test -c playwright.demo.config.ts`):
  video-out/demo-raw/.../video.webm   one real-time recording per chapter
  video-out/demo-marks/<chapter>.json when each narration line started, and which stretches to cut
  video-out/demo-vo/<line>.wav        the narration (make_voiceover.ps1 -Config demo_voiceover.json -Out demo-vo)

1. per chapter: keep the recording minus its cuts (hard cuts, like any screen demo)
2. crossfade the chapters (0.5 s)
3. audio: each line exactly where the robot said it + the music bed and whooshes of the promo, music ducked
4. H.264 + AAC 1920x1080

Run from anywhere:  python frontend/video/build_demo.py
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from build_video import FPS, OUT, XF, ff, secs  # noqa: E402  (same ffmpeg setup as the promo)

RAW, MARKS, VO, WORK = OUT / "demo-raw", OUT / "demo-marks", OUT / "demo-vo", OUT / "demo-work"
CHAPTERS = ["c1", "c2", "c3", "c4", "c5", "c6"]
LIMIT = 300.0  # the brief: at most 5 minutes


def clip(chapter: str) -> Path:
    return next(RAW.glob(f"demo.demo.ts-{chapter}-*")) / "video.webm"


def kept(data: dict) -> list[tuple[float, float]]:
    """The stretches of the recording to keep: from just before the first line to just after the last, minus cuts."""
    vo = data["vo"]
    start = max(0.0, vo[0]["at"] - 0.5)
    end = data.get("marks", {}).get("end") or max(v["at"] + secs(VO / f"{v['id']}.wav") for v in vo) + 0.9
    pieces, t = [], start
    for a, b in sorted(data["cuts"]):
        if a > t:
            pieces.append((t, a))
        t = max(t, b)
    pieces.append((t, end))
    return [(a, b) for a, b in pieces if b - a > 0.05]


def to_output(t: float, pieces: list[tuple[float, float]]) -> float:
    """Recording time -> time in the edited chapter."""
    out = 0.0
    for a, b in pieces:
        if a <= t <= b:
            return out + t - a
        out += b - a
    raise SystemExit(f"a narration line starts at {t:.2f} s, inside a cut")


def build_chapter(chapter: str, pieces: list[tuple[float, float]]) -> Path:
    chain = [f"[0:v]trim=start={a:.3f}:end={b:.3f},setpts=PTS-STARTPTS[p{i}]" for i, (a, b) in enumerate(pieces)]
    chain.append("".join(f"[p{i}]" for i in range(len(pieces))) + f"concat=n={len(pieces)}:v=1:a=0,fps={FPS},format=yuv420p[v]")
    out = WORK / f"{chapter}.mp4"
    ff("-i", str(clip(chapter)), "-filter_complex", ";".join(chain), "-map", "[v]", "-c:v", "libx264",
       "-preset", "medium", "-crf", "16", str(out))
    return out


def main() -> None:
    WORK.mkdir(parents=True, exist_ok=True)
    files, lengths, cues = [], [], []  # cues: (chapter index, seconds into the edited chapter, wav)
    for i, ch in enumerate(CHAPTERS):
        data = json.loads((MARKS / f"{ch}.json").read_text())
        pieces = kept(data)
        files.append(build_chapter(ch, pieces))
        lengths.append(sum(b - a for a, b in pieces))
        cues += [(i, to_output(v["at"], pieces), VO / f"{v['id']}.wav") for v in data["vo"]]
        print(f"{ch}: {lengths[-1]:6.1f} s  ({len(data['vo'])} lines, {len(data['cuts'])} cuts)")

    starts = [sum(lengths[:i]) - i * XF for i in range(len(files))]  # each crossfade overlaps two chapters
    total = sum(lengths) - (len(files) - 1) * XF
    if total >= LIMIT:
        raise SystemExit(f"the demo is {total:.1f} s; it must stay under {LIMIT:.0f} s")

    # --- video
    inputs = sum((["-i", str(f)] for f in files), [])
    chain, prev = [], "[0:v]"
    for i in range(1, len(files)):
        chain.append(f"{prev}[{i}:v]xfade=transition=fade:duration={XF}:offset={starts[i]:.3f}[x{i}]")
        prev = f"[x{i}]"
    chain.append(f"{prev}fade=t=in:st=0:d=0.6,fade=t=out:st={total - 1.2:.3f}:d=1.2,trim=duration={total:.3f}[v]")
    video = WORK / "video.mp4"
    ff(*inputs, "-filter_complex", ";".join(chain), "-map", "[v]", "-c:v", "libx264", "-preset", "slow",
       "-crf", "18", "-pix_fmt", "yuv420p", "-r", str(FPS), str(video))

    # --- audio: lines may never overlap (the recorder waits, this double-checks)
    placed = sorted((starts[c] + at, wav) for c, at, wav in cues)
    for (t1, w1), (t2, _) in zip(placed, placed[1:]):
        if t1 + secs(w1) > t2:
            raise SystemExit(f"{w1.name} still plays when the next line starts ({t1 + secs(w1):.1f} > {t2:.1f} s)")
    vo_in, vo_mix = [], []
    for j, (t, wav) in enumerate(placed):
        vo_in += ["-i", str(wav)]
        ms = int(t * 1000)
        vo_mix.append(f"[{j}:a]aresample=48000,adelay={ms}|{ms},apad[vo{j}]")
    n = len(vo_mix)
    chord_a = "0.20*sin(2*PI*110*t)+0.13*sin(2*PI*164.81*t)+0.10*sin(2*PI*220*t)+0.08*sin(2*PI*261.63*t)"
    chord_b = "0.20*sin(2*PI*87.31*t)+0.13*sin(2*PI*130.81*t)+0.10*sin(2*PI*174.61*t)+0.08*sin(2*PI*261.63*t)"
    music = (f"aevalsrc='(if(lt(mod(t,16),8),{chord_a},{chord_b}))*(0.75+0.25*sin(2*PI*0.12*t))':s=48000:d={total}"
             ",lowpass=f=900,aecho=0.8:0.7:120|260:0.35|0.25,volume=0.22"  # quieter than the promo: 5 min of it
             f",afade=t=in:d=2.5,afade=t=out:st={total - 3:.2f}:d=3[mus]")
    whoosh = []
    for i, s in enumerate(starts[1:], 1):
        ms = int((s - 0.25 + XF / 2) * 1000)
        whoosh.append(f"anoisesrc=c=pink:d=0.8:a=0.35,highpass=f=300,lowpass=f=3500,"
                      f"afade=t=in:d=0.35,afade=t=out:st=0.35:d=0.45,volume=0.2,adelay={ms}|{ms},apad[w{i}]")
    mix_w = "".join(f"[w{i}]" for i in range(1, len(files)))
    graph = ";".join(vo_mix + [music] + whoosh + [
        "".join(f"[vo{i}]" for i in range(n)) + f"amix=inputs={n}:normalize=0,volume=1.6,asplit=2[voice][key]",
        "[mus][key]sidechaincompress=threshold=0.03:ratio=6:attack=20:release=400[ducked]",
        f"[voice][ducked]{mix_w}amix=inputs={2 + len(files) - 1}:normalize=0,alimiter=limit=0.8,"
        f"atrim=duration={total},aformat=channel_layouts=stereo[a]"])
    audio = WORK / "audio.wav"
    ff(*vo_in, "-filter_complex", graph, "-map", "[a]", "-ar", "48000", str(audio))

    final = OUT / "amber_computer_demo.mp4"
    ff("-i", str(video), "-i", str(audio), "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-shortest",
       "-movflags", "+faststart", str(final))
    print(f"{final}  ({int(total // 60)}:{total % 60:04.1f})")


if __name__ == "__main__":
    main()
