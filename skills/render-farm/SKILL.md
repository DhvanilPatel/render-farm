---
name: render-farm
description: Set up or use `render-farm` to offload and dynamically split heavy Blender (.blend or .py), FFmpeg, Python, or CLI compute jobs to a remote macOS/Linux worker over strictly one-directional outbound SSH or to serverless multi-GPU NVIDIA OptiX containers on Modal (`--mode modal`). Use when setting up a second Mac or Linux GPU box as a secure worker, rendering Blender animations/stills locally, remotely, or on Modal GPUs, offloading heavy FFmpeg/shader/audio pipelines, or live-shifting load mid-render ("offload more to worker", "throttle local", "check render status").
---

# `render-farm` — Setup & Offload Skill

## First-Time Setup (Fresh Machine or New Worker)
If `render-farm` is not installed yet or `render-farm doctor` fails:
1. Locate this repo (or clone `render-farm`) and read `SETUP.md` in full.
2. Run `./install.sh --with-skill` and create `~/.config/render-farm/config.json` (`0600`) with `{"host": "<worker-alias>"}`.
3. Follow `SETUP.md` Steps 2–6: clean Tailscale (no duplicate Homebrew formula; use `exec` wrapper, never a plain symlink), one-way Tailscale policy (`tag:worker`, key expiry disabled, `"ssh": []`), hardened dedicated SSH key placed above `Host *` in `~/.ssh/config`, matching Blender versions, and live verification.

## Health Check
```bash
render-farm doctor --json
```

## Blender Rendering (`.blend` or `.py`)
- **100% offloaded (keeps laptop cool & responsive):**
  ```bash
  render-farm run <scene.blend|script.py> --out <dir> --mode remote
  ```
- **Dynamic split across both Macs (requires matching Blender versions):**
  ```bash
  render-farm run <scene.blend|script.py> --out <dir> --mode split
  ```
- **Travel / slow Wi-Fi (render + FFmpeg-encode remotely, pull only the MP4):**
  ```bash
  render-farm run <scene.blend|script.py> --out <dir> --mode remote --encode <out.mp4> --no-pull-frames
  ```
- **Serverless multi-GPU burst on Modal (NVIDIA OptiX, pulls only the MP4 + `.json` manifest):**
  ```bash
  render-farm run <scene.blend|script.py> --out <dir> --mode modal --gpu L40S --modal-workers 8 \
    --encode <out.mp4> --crf 10 --no-pull-frames
  ```
  - Pass `--modal-profile <name>` to bill a specific workspace from `~/.modal.toml` (add new profiles with `modal token new --profile <name> --no-activate` + `render-farm modal-deploy --modal-profile <name>`).
  - Workers are auto-clamped to at least 16 frames per GPU (`--min-frames-per-worker 16`, pass `1` for ultra-heavy short bursts) so short jobs don't over-shard on cold boots.
  - Inspect or set hard monthly spend caps with `render-farm modal-budget [--set <USD>] [--compact] [--modal-profile <name>]` (enforced both client-side via `Environment.billing.summary()` and server-side inside every GPU container; returns exit code `42` when capped).
  - Legacy macOS `.py` scripts calling `METAL` are automatically promoted to NVIDIA `OPTIX` GPU-only via `render_pre` hook.
  - Prune stale workspaces with `render-farm cleanup --workspaces --older-than 48h` (SSH worker) or `render-farm cleanup --modal --workspaces --older-than 48h` (Modal Volume).
- **Fast iteration:** add `--workspace <project-name>` for incremental `rsync`.
- **Saturate high-RAM remote GPUs on fast frames:** pass `--remote-workers 2` (overlaps GPU raytracing with CPU scene-update/PNG-write; configurable as `"remote_workers"` in `~/.config/render-farm/config.json`).
- For procedural `.py` scripts, check `if os.environ.get("RENDER_FARM_BUILD_ONLY") == "1": sys.exit(0)` right before the render loop so `render-farm` keeps one persistent Blender process alive (0s per-frame startup).

## Live Mid-Render Load Control
Whenever the user says their laptop feels slow or wants to rebalance a running render:
```bash
render-farm ctl list --json      # Active jobs across all projects
render-farm ctl status --json    # Progress, s/frame per worker, ETA
render-farm ctl offload          # Pause laptop immediately; remote finishes 100%
render-farm ctl local-share 0.2  # Cap laptop to ~20% of frames; remote takes ~80%
render-farm ctl throttle 8       # Add an 8s breather between local chunks/frames
render-farm ctl resume           # Full speed both Macs (lazily spawns local if started --mode remote)
render-farm ctl logs --worker remote
render-farm ctl cancel           # Cleanly stops job and kills remote process group
```

## Offload FFmpeg, Python, Whisper, or Any CLI Job
```bash
render-farm exec --in <input_path> --out <local_out_dir> \
  --shell '<command writing outputs into "$RF_OUT">'
```
- `$RF_OUT` and `$RF_JOB_DIR` are exported inside `--shell`; pass extra `--in` flags as needed (or `--in src:custom_name`).
- Outputs are pulled back safely without symlinks, FIFOs, devices, or remote executable bits.
