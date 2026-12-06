# render-farm

A zero-dependency, strictly one-directional (outbound-only SSH) runner for offloading **Blender**, **FFmpeg**, **Python**, and general CLI workloads from a laptop to a dedicated worker machine over **Tailscale** or LAN.

## Why this design
- **Zero third-party dependencies:** Single pure Python 3 stdlib executable — zero PyPI/npm supply-chain surface.
- **Strictly one-directional (zero inbound ports):** Your laptop opens **zero** TCP listening sockets. Remote Blender frame leasing and uploads run purely over the outbound SSH stdin/stdout pipe, and live mid-render control (`render-farm ctl`) uses a local `0600` Unix domain socket (`~/.cache/render-farm/jobs/<id>.sock`). Works seamlessly even when Tailscale ACLs completely block `worker -> laptop`.
- **Safe remote pulls:** Uses `rsync -rt --max-size` (dropping symlinks, FIFOs, devices, remote exec bits, and gzip bombs) into a `0700` staging directory validated via `os.lstat` before atomic promotion.
- **Orphan-proof & reconnect-resilient:** Child processes run in dedicated process groups with a stdin-EOF watchdog (and `caffeinate -dims -w <pid>` on macOS) so `Ctrl-C` or Wi-Fi drops never orphan GPU-burning Blender/FFmpeg processes. Remote workers reconnect automatically with exponential backoff.
- **Project-agnostic & agent-friendly:** Works with any `.blend` file, procedural `.py` Blender script, FFmpeg pipeline, or arbitrary shell command from any directory.

---

## Install

```bash
./install.sh
```

This symlinks `./render-farm` into `~/.local/bin/render-farm`.

Set your default SSH host alias in `~/.config/render-farm/config.json` (or via `RENDER_FARM_HOST`):

```json
{
  "host": "worker",
  "blender": "/Applications/Blender.app/Contents/MacOS/Blender",
  "remote_blender": "/Applications/Blender.app/Contents/MacOS/Blender"
}
```

---

## Recommended One-Way Network & SSH Setup

### 1. Dedicated hardened SSH (`~/.ssh/config`)
Generate a dedicated key for the worker (`ssh-keygen -t ed25519 -f ~/.ssh/id_ed25519_worker`) and put `Host worker` **above** any `Host *` wildcard block (`chmod 600 ~/.ssh/config`):

```sshconfig
Host worker
    HostName worker.your-tailnet.ts.net
    User worker
    IdentityFile ~/.ssh/id_ed25519_worker
    IdentitiesOnly yes
    ClearAllForwardings yes
    ForwardAgent no
    ForwardX11 no
    ForwardX11Trusted no
    Tunnel no
    PermitLocalCommand no
    UpdateHostKeys no
    StrictHostKeyChecking yes
    ControlMaster no
    ControlPersist no
    ConnectTimeout 10
    ServerAliveInterval 15
    ServerAliveCountMax 3
```

### 2. One-way Tailscale policy
Tag your worker machine as `tag:worker` (and disable key expiry on it), then use Tailscale `grants` + built-in `tests` so personal devices can reach `tag:worker`, while `tag:worker` has **zero** grants back to personal devices:

```json
{
  "tagOwners": {
    "tag:worker": ["autogroup:admin"]
  },
  "grants": [
    { "src": ["autogroup:member"], "dst": ["tag:worker"], "ip": ["*"] },
    { "src": ["autogroup:member"], "dst": ["autogroup:member"], "ip": ["*"] },
    { "src": ["autogroup:member"], "dst": ["autogroup:internet"], "ip": ["*"] }
  ],
  "ssh": [],
  "tests": [
    { "src": "you@example.com", "accept": ["tag:worker:22"] },
    { "src": "tag:worker", "deny": ["you@example.com:22", "you@example.com:3306", "you@example.com:6379"] }
  ]
}
```

*(Note: If both machines share a home Wi-Fi LAN, also bind local dev containers like MySQL/Redis to `127.0.0.1` or place the worker on a Guest Wi-Fi / isolated VLAN.)*

---

## Usage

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

# Slow travel Wi-Fi: render + FFmpeg-encode on worker, pull ONLY the MP4
render-farm run path/to/scene.blend --out ./frames --mode remote --encode ./out.mp4 --no-pull-frames

# Fast iterative work with a persistent remote workspace (incremental rsync)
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

### Maintenance & tests
```bash
render-farm cleanup --older-than 24h --dry-run
python3 -m unittest discover -s tests -v
```

### Optional Agent Skill
A ready-to-use skill lives at `skills/render-farm/SKILL.md`. To expose it globally to coding agents (Antigravity, Claude Code, Codex):
```bash
ln -s "$(pwd)/skills/render-farm" ~/.agents/skills/render-farm
```
