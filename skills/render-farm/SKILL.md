---
name: render-farm
description: Render Blender scenes locally, share animation frames across macOS or Linux SSH workers, manage live render jobs, or offload FFmpeg and CLI tasks. Use for render-farm setup, job planning, troubleshooting, and optional explicitly authorized Modal GPU runs.
---

# render-farm

Use the shell. No MCP server is required. Run `./render-farm` in the checkout or `render-farm` after installation. Keep the requested output and machine scope explicit. Follow the project’s local instructions about compute, costs and active jobs.

## First use

1. Read the checkout's AGENTS.md. For SSH setup, read SETUP.md fully, follow steps 1–6 and verify the actual round trip. Let the owner handle sign-in, OS permissions and privileged steps.
2. Use `render-farm doctor --mode local --json` for one machine. For each authorized worker, use `render-farm doctor --mode split --host ALIAS --json` or substitute `remote` or `exec`. SSH and rsync are sufficient over an existing private route with Python and the workload tools installed. Do not silently change VPNs, sleep settings or authentication.
3. Before uploading, use `run --dry-run --json` with the intended flags. Check hosts, sync source, workspace mirroring and the paid flag. A plan does not open Blender or connect. Specify `--sync-file-only` for packed or standalone scenes. Scripts are executable code.
4. Proceed with a trusted, authorized scene and a fresh output folder. For a first local proof in the checkout:

```sh
./render-farm run examples/orrery.py --mode local --frame 1 --samples 4 --out proof --json
```

## Jobs

```sh
render-farm run shot.blend --mode split --host studio --host tower --out frames --job take1 --json
render-farm run shot.blend --mode remote --host studio --out frames --encode shot.mp4 --no-pull-frames --json
render-farm exec --host studio --in input.mov --out results --shell 'ffmpeg -i input.mov "$RF_OUT/proxy.mp4"'
```

Use the requested mode. Local uses this computer only. Remote uses SSH workers. Split shares frames with the controller and needs matching Blender versions. One still uses one worker. MP4-only SSH runs require one worker host. For procedural Python, choose `--script-mode build` for scripts that construct a scene and leave rendering to the farm. CLI scripts render their own frame ranges. Use `--device cpu` for Cycles on a CPU-only build. Reserve time for shader compilation if using `--frame-timeout`.

Use `ctl list --json` then target the right job ID. Use `ctl status --job ID --json`, `ctl logs --job ID --worker local`, `ctl offload --job ID`, `ctl throttle 5 --job ID`, `ctl local-share 0.2 --job ID` or `ctl resume --job ID`. Offload can upload the scene and start SSH work. Resume can start local Blender. Avoid touching unrelated jobs. Only cancel a job the user intends to stop.

Check exit status, the final JSON object and actual files. For an MP4 use ffprobe to verify frames, dimensions and fps. Repeat the same command to resume missing frames with unchanged inputs. Existing files are checked by header only. Use new output paths for changed scenes. Do not reuse a workspace across concurrent jobs.

## Optional paid backend

Use Modal only when the user explicitly authorizes cloud upload and spending. Confirm profile, budget, GPU and count. Start with `render-farm modal-budget --modal-profile NAME --json` and a dry run. See docs/guide.md. Billing checks can lag. Verify cloud work has stopped separately. Never silently fall back to paid compute.
