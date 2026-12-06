---
name: render-farm
description: Offload or split heavy Blender (.blend or .py), FFmpeg, Python, or CLI compute jobs to the configured remote worker Mac over one-directional outbound SSH using `render-farm`. Use when rendering Blender animations/stills, offloading heavy FFmpeg/shader/audio pipelines, or live-shifting load mid-render ("offload more to remote", "throttle local", "check render status").
---

# `render-farm` Offload & Split Runner

Use the global `render-farm` CLI (`~/.local/bin/render-farm`) whenever a job benefits from offloading to the remote worker Mac or splitting across both Macs.

## Check health first (when unsure)
```bash
render-farm doctor --json
```

## Offload or split Blender renders
- **100% offloaded (keeps laptop cool & fast):**
  ```bash
  render-farm run <scene.blend|script.py> --out <dir> --mode remote
  ```
- **Dynamic split across both Macs (requires matching Blender versions):**
  ```bash
  render-farm run <scene.blend|script.py> --out <dir> --mode split
  ```
- **Travel / slow Wi-Fi (render + encode remotely, pull only MP4):**
  ```bash
  render-farm run <scene.blend|script.py> --out <dir> --mode remote --encode <out.mp4> --no-pull-frames
  ```
- **Fast iteration:** pass `--workspace <project-name>` for incremental `rsync`.
- For new procedural `.py` scripts, exit early when `os.environ.get("RENDER_FARM_BUILD_ONLY") == "1"` right before the render loop so `render-farm` runs a single persistent Blender process with zero per-frame startup cost.

## Live mid-render load control
When the user says their laptop feels slow (or wants to shift load mid-render):
```bash
render-farm ctl status --json
render-farm ctl offload          # Pause local immediately; remote finishes 100%
render-farm ctl local-share 0.2  # Local takes ~20%, remote takes ~80%
render-farm ctl throttle 8       # 8s breather between local frames/chunks
render-farm ctl resume           # Full speed both Macs (lazily spawns local if started --mode remote)
render-farm ctl cancel           # Cleanly stop job & remote process group
```

## Offload FFmpeg, Python shaders, Whisper, or arbitrary CLI jobs
```bash
render-farm exec --in <input_path> --out <local_out_dir> \
  --shell '<command writing outputs into "$RF_OUT">'
```
- `$RF_OUT` and `$RF_JOB_DIR` are exported inside `--shell`.
- Outputs are pulled back safely without symlinks, FIFOs, devices, or remote executable bits.
