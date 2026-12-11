# Showcase video (about 86 s, 1920×1080)

The video is **built from the real app**. A browser robot (Playwright) uses Amber on a throwaway copy of the sample data and records the screen. The title scenes are HTML/CSS in the app's own colours and logo. Nothing is mocked: the plan steps, approvals, replies and report are what Amber really does.

Output: `video-out/amber_computer_showcase.mp4` (project root; git-ignored).

## Rebuild it (from the project folder)
```powershell
# once: a portable ffmpeg (any Python 3.12+)
py -m pip install imageio-ffmpeg

# 1. voiceover: one WAV per sentence, Windows' built-in voice (Zira)
powershell -ExecutionPolicy Bypass -File frontend\video\make_voiceover.ps1

# 2. record the clips: starts its own backend + app on ports 8001/5174, about 3 minutes
cd frontend
npx playwright test -c playwright.video.config.ts
cd ..

# 3. cut, crossfade, mix, encode: about 1 minute
py frontend\video\build_video.py
```

| File | What it does |
|---|---|
| `voiceover.json` | The narration: each sentence with the second it starts in its scene |
| `make_voiceover.ps1` | Speaks each sentence into `video-out\vo\<scene>_<n>.wav` |
| `scenes.html` | Scenes 1, 2, 5 and 6 (`?s=1` … `?s=6`): the problem, meet Amber, impact, closing |
| `record.rec.ts` | Records every scene; scenes 3 and 4 drive the real app and save time marks for the cuts |
| `../playwright.video.config.ts` | Recording setup: 1920×1080, its own servers, throwaway database |
| `build_video.py` | Cuts by the marks, crossfades, adds the voice, a synthesised music bed and soft whooshes; refuses to build if a sentence would overlap the next |

## Use your own voice (recommended)
The built-in Windows voice is clear but sounds robotic. To replace it:
1. Record each sentence from `voiceover.json`, one file per sentence. Keep each one about as long as the robot's version (the build checks this).
2. Save them over the files in `video-out\vo\` with the same names (`s3_workflow_1.wav`, …).
3. Run only step 3 (`build_video.py`).

## If you change the app
Re-run steps 2–3. The clips always show the app as it is now.
