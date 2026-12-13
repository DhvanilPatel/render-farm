# Render guide

## What runs where

`render-farm` keeps the frame queue on the controller. Each worker requests a lease over an SSH stdin/stdout stream, renders, then hands back the image. Persistent workers keep one Blender process alive. Remote workers take frames from the start and the controller takes them from the end. Faster workers naturally take more frames. There is no shared filesystem requirement.

The controller initiates every network connection. SSH workers need an SSH server. Live control runs through per-job Unix sockets in `~/.cache/render-farm/jobs/`. No render service listens on a TCP port. LAN, an existing VPN and Tailscale all work with a normal SSH alias.

Use `--mode` explicitly in automation. Without it, a fresh checkout defaults to local. Supplying `--host`, a config host or `RENDER_FARM_HOST` selects split. Repeat `--host` to pool distinct machines. `--remote-workers 2` starts two processes **per host**, which can exhaust memory. Try one first. For one frame, split mode uses only the first SSH worker. Jobs accept up to 16 processes per host and 64 total remote processes.

## Scene inputs

- **.blend** files inherit the scene's frame range, frame step, integer fps and supported output format when local Blender can probe the file. Cycles uses the scene's sample setting unless overridden. Without a local Blender probe, specify `--frame`, `--frames` or both range endpoints. Supply step, fps and format explicitly if needed. Pack external textures and bake simulations first.
- **Scene-building Python** should leave a camera and a scene ready to render. Use `--script-mode build` or exit cleanly at the build hook in [orrery.py](../examples/orrery.py). The runner sets the frame and calls Blender. Cycles tries Metal, OptiX, CUDA, HIP, oneAPI and finally CPU. Use `--device cpu` for headless testing or GPU trouble. Blender add-ons, fonts and GPU drivers must be available on each rendering machine.
- **Python scripts with their own render loop** use `--script-mode cli`. By default Blender receives `-- OUT SAMPLES START END`. Override with `--args-template "--out {out} --start {start} --end {end} --samples {samples}"`. The process also gets `RF_OUT`, `RF_START`, `RF_END`, `RF_FRAMES`, `RF_SAMPLES`, `RF_EXT`, `RF_PATTERN`, `RF_WORKER` and `RF_JOB_ID`. Write the exact expected files in `RF_OUT`. Append extra arguments after `--`. The script selects its own device.

For Python, specify frame numbers or the default is 0 through 239. Choose `--frame 1`, `--frames 1,4,8-12` or `--start 1 --end 96 --step 2`. A filename such as `--pattern "shot_######.png"` controls padding. Supported image extensions are png, jpg, webp and exr. The default is `f_{frame:04d}.{ext}`.

## Plans, status and results

```sh
./render-farm doctor --mode remote --host studio --json
./render-farm run scene.blend --mode remote --host studio --out frames --dry-run --json
./render-farm run scene.blend --mode remote --host studio --out frames --job take1 --json > result.json
```

A dry run reads local paths and options only. It reports the sync source, selected hosts, paid flag and frame selection. It never opens a scene, connects, spends money or creates output. `probed` is false. An inherited frame count can be null. Use `doctor` separately to check installed tools.

For `run --json`, stdout carries a single final JSON object. Progress and diagnostics go to stderr. Check the exit status and `ok`. Successful local and SSH jobs include `total`, `done`, `skipped`, `completed_total`, `outdir`, `pattern`, `encode` and per-worker counts. A plan describes intent. Only a completed run can confirm success. Check the file too.

| Exit | Meaning for run |
| --- | --- |
| 0 | Successful plan or completed job |
| 1 | Validation, worker or output error |
| 2 | Argument parsing error or Blender version mismatch |
| 42 | Modal budget check stopped the request |
| 130 | Interrupted or cancelled |

The Modal subprocess can return other nonzero codes. `exec` passes through the remote command's status, including 124 on timeout.

```sh
./render-farm ctl list --json
./render-farm ctl status --job take1 --json
./render-farm ctl logs --job take1 --worker remote
./render-farm ctl local-share 0.2 --job take1
./render-farm ctl throttle 5 --job take1
./render-farm ctl offload --job take1
./render-farm ctl resume --job take1
./render-farm ctl cancel --job take1
```

Target a job ID when names overlap. `throttle` inserts a delay in seconds between local chunks. `local-share` approximates a share of recent frames while the remote is healthy. `offload` lets in-flight work finish and moves future work to SSH. On a local job this can start a sync to the configured worker. `resume` can start local Blender during a remote render. MP4-only remote jobs must stay remote. Modal has separate scheduling and does not support `ctl`.

## Recovery and encoding

A disconnect releases leases. Reconnection backs off and stops after `--max-retries` consecutive failures without progress. `--lease-timeout` detects missing heartbeats. Use `--frame-timeout 900` to stop a hung Blender startup, frame or CLI chunk even if the SSH process keeps sending heartbeats. It is off by default. Allow time for shader compilation.

Rerunning skips existing regular files with matching image signatures. This checks headers only. It cannot detect all damage or changes to your scene. Use `--overwrite` or a fresh output folder for a new take. Logs are in `~/.cache/render-farm/logs/`.

`--encode output.mp4` assembles exactly the selected frames in ascending order, at the requested fps, with no gaps. FFmpeg needs libx264 and ffprobe. Multi-host, split, local and partially resumed jobs encode locally. A fresh single-host remote job encodes there. `--no-pull-frames` transfers only the movie and rerenders every requested frame. Temporary raw frames on the worker go away at cleanup. Do not rely on that mode for resumability.

Use `--workspace my-project` for incremental transfers. Give each active job a distinct workspace. SSH folder sync mirrors the source with rsync deletion, so edits made only inside that remote workspace may disappear. Inspect stale jobs with `./render-farm cleanup --older-than 24h --dry-run --host studio`. Check for active renders before removing anything.

## General compute

```sh
./render-farm exec --host studio --in input.mov --out results \
  --shell 'ffmpeg -i input.mov -vf scale=640:-2 "$RF_OUT/preview.mp4"'
./render-farm exec --host studio --in scripts --out results -- python3 scripts/main.py
```

Use a dedicated input directory, or map inputs with `--in "local folder:assets"`. The command runs in `RF_JOB_DIR` and writes files inside `RF_OUT`. Set `--timeout` in seconds if useful. Install the selected program and its dependencies on the worker. SSH disconnects trigger a process-group cleanup attempt. Check worker state after a failure.

## Optional Modal GPUs

This is a **paid** cloud path. Local and SSH modes never fall back to it. Keep the Modal SDK in a separate environment. Review [modal_worker.py](../modal_worker.py), including its pinned Blender download, before deploying.

```sh
python3 -m venv ~/.local/share/render-farm-modal/.venv
~/.local/share/render-farm-modal/.venv/bin/python -m pip install modal
~/.local/share/render-farm-modal/.venv/bin/modal token new
./render-farm modal-deploy
./render-farm modal-budget --set 50
./render-farm modal-budget --json
./render-farm run examples/orrery.py --mode modal --start 1 --end 96 --out frames \
  --sync-file-only --gpu L40S --modal-workers 2 --encode movie.mp4 --no-pull-frames --dry-run --json
```

The example budget is monthly USD. Check the profile and spending authorization before any billable action. Use `--modal-profile NAME` consistently for multiple accounts. The last line is only a plan. Remove `--dry-run` only after review. The SDK, deployment, GPU time and storage are separate from the core CLI. Monthly checks rely on reported and estimated usage. Concurrent work and billing delays can overshoot a limit. A stopped local client does not guarantee stopped cloud containers. Verify in the provider dashboard.
