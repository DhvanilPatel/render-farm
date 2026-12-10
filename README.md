# render-farm

A zero-dependency, strictly one-directional (outbound-only SSH) runner for offloading and dynamically splitting **Blender**, **FFmpeg**, **Python**, and general CLI workloads from a laptop (macOS or Linux) to a dedicated worker machine (**macOS Apple Silicon** or **Linux NVIDIA/AMD GPU**) over **Tailscale** or LAN — plus optional **Modal serverless multi-GPU NVIDIA OptiX** fan-out (`--mode modal`).

## Set Up With an AI Agent (Fastest)

Clone this repo on your controller Mac and tell Claude Code, Codex, or Antigravity:

> **"Read `SETUP.md` and `AGENTS.md` in this repo and help me set up `render-farm` with my remote Mac or Linux machine."**

The repo ships with:
- [`SETUP.md`](SETUP.md) — complete step-by-step setup & verification runbook for macOS and Linux workers (Tailscale one-way ACLs, dedicated SSH hardening, Blender matching, and troubleshooting).
- [`AGENTS.md`](AGENTS.md) (`CLAUDE.md` symlinked) — agent instructions & security invariants.
- [`skills/render-farm/SKILL.md`](skills/render-farm/SKILL.md) — portable skill so any coding agent can use `render-farm` from any project.

## Quick Install

```bash
./install.sh --with-skill
```

This symlinks `./render-farm` into `~/.local/bin/render-farm` and wires `skills/render-farm` into `~/.agents/skills/` (and `~/.claude/skills/` if present).

Then configure your default worker SSH alias in `~/.config/render-farm/config.json` (`chmod 600`):

```json
{
  "host": "worker",
  "blender": "/Applications/Blender.app/Contents/MacOS/Blender",
  "remote_blender": "/Applications/Blender.app/Contents/MacOS/Blender",
  "remote_workers": 1
}
```

See [`SETUP.md`](SETUP.md) for the full Tailscale one-way firewall + hardened SSH setup.

---

## Why This Design
- **Zero third-party dependencies:** Single pure Python 3 stdlib executable — zero PyPI/npm supply-chain surface.
- **Strictly one-directional (zero inbound ports):** Your laptop opens **zero** TCP listening sockets. Remote Blender frame leasing and uploads run purely over the outbound SSH stdin/stdout pipe, and live mid-render control (`render-farm ctl`) uses per-job `0600` Unix domain sockets (`~/.cache/render-farm/jobs/<id>.sock`). Works seamlessly even when Tailscale ACLs completely block `worker -> laptop`.
- **Safe remote pulls:** Uses `rsync -rt --max-size` (dropping symlinks, FIFOs, devices, remote exec bits, and gzip bombs) into a `0700` staging directory validated via `os.lstat` before atomic promotion.
- **Orphan-proof & reconnect-resilient:** Child processes run in dedicated process groups with a stdin-EOF watchdog (and `caffeinate -dims -w <pid>` on macOS) so `Ctrl-C` or Wi-Fi drops never orphan GPU-burning Blender/FFmpeg processes. Remote workers reconnect automatically with exponential backoff.
- **Project-agnostic & travel-friendly:** Auto-inherits `.blend` frame range/samples/format, supports custom `.py` templates, persistent `--workspace` incremental syncs, and `--encode out.mp4 --no-pull-frames` so slow travel Wi-Fi downloads only the finished `.mp4`.

---

## Everyday Usage

### Health check
```bash
render-farm doctor
render-farm doctor --json
```

### Blender rendering (`.blend` or `.py`)
```bash
# Split dynamically across laptop + remote worker (inherits frame range, samples, format from .blend)
render-farm run path/to/scene.blend --out ./frames --mode split

# Offload 100% to remote worker (laptop stays cool & quiet)
render-farm run path/to/scene.blend --out ./frames --mode remote

# Saturate high-RAM remote GPUs on fast frames with 2 concurrent Blender workers
render-farm run path/to/scene.blend --out ./frames --mode remote --remote-workers 2

# Slow travel Wi-Fi: render + FFmpeg-encode on worker, pull ONLY the MP4
render-farm run path/to/scene.blend --out ./frames --mode remote --encode ./out.mp4 --no-pull-frames

# Serverless cloud multi-GPU burst on Modal (NVIDIA OptiX, pulls ONLY the MP4 + manifest)
render-farm run path/to/scene.blend --out ./frames --mode modal --gpu L40S --modal-workers 8 \
  --encode ./out.mp4 --crf 10 --no-pull-frames

# Switch between multiple Modal accounts/workspaces (e.g. personal vs work profile in ~/.modal.toml)
render-farm run path/to/scene.blend --out ./frames --mode modal --modal-profile work \
  --gpu L40S --modal-workers 8 --encode ./out.mp4 --no-pull-frames

# Fast iterative work with a persistent remote workspace (incremental rsync / Modal Volume)
render-farm run path/to/scene.blend --out ./frames --mode split --workspace my-project

# Procedural .py script with custom pattern & CLI args
render-farm run reel.py --out ./frames --start 0 --end 239 --samples 56 \
  --pattern "frame_####.png" \
  --args-template "--out {out} --start {start} --end {end} --samples {samples}"
```

Scripts also receive `RF_OUT`, `RF_START`, `RF_END`, `RF_FRAMES`, `RF_SAMPLES`, `RF_EXT`, `RF_PATTERN`, `RF_WORKER`, and `RF_JOB_ID`. Adding `if os.environ.get("RENDER_FARM_BUILD_ONLY") == "1": sys.exit(0)` right before a script's render loop unlocks persistent single-process mode (zero per-frame Blender startup overhead).

### Live mid-render load shifting
```bash
render-farm ctl list             # Show all active jobs (auto-prunes stale sockets)
render-farm ctl status           # Progress, s/frame per worker, ETA
render-farm ctl offload          # Pause laptop immediately; remote finishes 100%
render-farm ctl local-share 0.2  # Cap laptop to ~20% of frames; remote takes ~80%
render-farm ctl throttle 8       # Add an 8s breather between local frames/chunks
render-farm ctl resume           # Full speed both Macs (lazily spawns local even if started --mode remote)
render-farm ctl logs --worker remote
render-farm ctl cancel
```

### Offload any CLI workload (FFmpeg, Python, Whisper, etc.)
```bash
render-farm exec --in ./frames --in ./audio.wav --out ./final \
  --shell 'ffmpeg -y -framerate 24 -i frames/f_%04d.png -i audio.wav -c:v libx264 -pix_fmt yuv420p "$RF_OUT/reel.mp4"'
```

### Optional: Modal Serverless Multi-GPU Setup (`--mode modal`)
Keep `render-farm` itself zero-dependency by installing the Modal SDK in an isolated venv:
```bash
uv venv --managed-python --python 3.12 ~/.local/share/render-farm-modal/.venv
uv pip install --python ~/.local/share/render-farm-modal/.venv/bin/python modal
ln -sf ~/.local/share/render-farm-modal/.venv/bin/modal ~/.local/bin/modal

# Authenticate your default profile and deploy the SHA256-verified Blender OptiX worker once
modal token new
render-farm modal-deploy

# Optional: add a second Modal workspace/account (e.g. work org) and deploy there too
modal token new --profile work --no-activate
render-farm modal-deploy --modal-profile work

# Optional: enforce a hard monthly USD spend cap (checked client-side + server-side inside every GPU container!)
render-farm modal-budget --set 50 --modal-profile work
render-farm modal-budget --modal-profile work
```
Use `--modal-profile <name>` (or `"modal_profile"` in `~/.config/render-farm/config.json`) to pick which Modal workspace is billed. Monthly caps combine Modal's `Environment.billing.summary()` with a real-time per-slice ledger on the Modal Volume so multi-agent swarms stop immediately if the cap is reached (exit code `42`). Temporary frames are cleaned off the Modal Volume automatically; prune persistent workspaces with `render-farm cleanup --modal --workspace <name>`.

### Maintenance & tests
```bash
render-farm cleanup --older-than 24h --dry-run
render-farm cleanup --workspaces --older-than 48h --dry-run
render-farm cleanup --modal --workspaces --older-than 48h --dry-run
render-farm modal-budget --compact
python3 -m unittest discover -s tests -v
```
