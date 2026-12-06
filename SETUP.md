# Setup Guide (Human & AI Agent Runbook)

This guide walks through setting up a **strictly one-directional** `controller (macOS or Linux) -> worker (remote macOS or Linux)` setup for `render-farm` from scratch.

If you are an AI agent setting this up for a user, follow Steps 1–7 in order. Never guess passwords, bypass OS/browser auth, or modify files outside what the user approves; ask the user to complete GUI/sudo/sign-in steps and verify each step before moving on.

---

## Before You Start (Ask the User)

Collect 3 facts up front:
1. **Worker SSH alias & username** (e.g., alias `worker`, macOS username `worker`) and how to reach it initially (LAN hostname like `my-mini.local` or Tailscale MagicDNS name).
2. **Desired workloads:** Blender only, or also FFmpeg / Python / Whisper / general CLI jobs?
3. **Network scope:** Home LAN only, or also away from home (cafe/travel via Tailscale)? *(Tailscale is recommended either way — it upgrades to direct LAN peer-to-peer at home and works identically away.)*

---

## Step 1 — Install `render-farm` on the Controller Mac

```bash
./install.sh              # Symlinks ./render-farm -> ~/.local/bin/render-farm
./install.sh --with-skill # Also symlinks skills/render-farm into ~/.agents/skills/ (and ~/.claude/skills/ if present)
```

Create the local-only config (never commit this):
```bash
mkdir -p ~/.config/render-farm && chmod 700 ~/.config/render-farm
cat <<'EOF' > ~/.config/render-farm/config.json
{
  "host": "<worker-alias>",
  "blender": "/Applications/Blender.app/Contents/MacOS/Blender",
  "remote_blender": "/Applications/Blender.app/Contents/MacOS/Blender"
}
EOF
chmod 600 ~/.config/render-farm/config.json
```

---

## Step 2 — Prepare the Worker Mac

On the **worker** Mac:
1. **Enable Remote Login (SSH):** *System Settings → General → Sharing → Remote Login → On*.
2. **Prevent sleep & auto-restart after power loss:**
   ```bash
   sudo pmset -a sleep 0 disksleep 0 autorestart 1 networkoversleep 1
   ```
3. **Install CLI tools:** `ffmpeg`, `python3` (plus `numpy` if running Python image/audio scripts), and `rsync` (built into macOS).
4. **Match Blender versions (for `--mode split`):**
   - Both Macs **must** run the exact same Blender version (major/minor differences cause Cycles/AgX frame-to-frame flicker or API errors).
   - Always verify the official SHA256 checksum from `download.blender.org/release/` and Apple code signature (`codesign --verify --deep --strict` + Blender Foundation Team ID `68UA947AUU`) before replacing `/Applications/Blender.app`.
   - Ensure no Blender process is running before upgrading `/Applications/Blender.app`.
   - **First-run Metal warmup:** The very first Cycles Metal render on a newly installed Blender version takes ~60–150s to compile Metal shader kernels (`MTLCompilerService`), then caches permanently on disk. Warm both Macs once with a tiny 4-sample cube before benchmarking.
5. **Security hygiene on the worker:**
   - Keep **Remote Login OFF** on the *controller* laptop and **macOS Firewall ON** (*System Settings → Network → Firewall*).
   - Avoid signing the worker into your primary Apple ID (Universal Clipboard, AirDrop, Handoff, and iCloud Drive bypass Tailscale and firewalls).

### Alternative: Using a Linux Worker (e.g. NVIDIA / AMD GPU Box)

`render-farm` works identically with a Linux worker (Ubuntu/Debian/Arch/etc.) — even when controlled from a macOS laptop:

1. **Install base packages & enable SSH:**
   ```bash
   sudo apt update && sudo apt install -y openssh-server rsync ffmpeg python3 python3-numpy
   sudo systemctl enable --now ssh
   ```
2. **Install official Tailscale:** follow `https://tailscale.com/download/linux`, run `sudo tailscale up`, enable auto-updates (`sudo tailscale set --auto-update`), and tag it `tag:worker` + disable key expiry in Step 4 just like a Mac worker.
3. **Install the exact same Blender version as your controller** (verify SHA256 from `download.blender.org/release/`, unpack to `/opt/blender`, symlink `/usr/local/bin/blender -> /opt/blender/blender`):
   - `render-farm` automatically detects `blender` on Linux (no `--remote-blender` flag needed unless it's in a custom path).
   - Cycles GPU selection automatically picks **OPTIX → CUDA → HIP → ONEAPI → CPU** (with `OPENIMAGEDENOISE` on both sides so mixed macOS + Linux `--mode split` renders stay consistent).
4. **Prevent sleep on headless Linux workers:**
   ```bash
   sudo systemctl mask sleep.target suspend.target hibernate.target hybrid-sleep.target
   ```
   *(On Linux, `caffeinate` is skipped cleanly without error.)*
5. **Security hygiene:** run the worker under a dedicated non-root user with no passwordless `sudo` and no access to your primary machine's SSH keys.

---

## Step 3 — Set Up Clean Tailscale on Both Macs

Install the **official macOS Tailscale app** (`/Applications/Tailscale.app`, standalone `.pkg` from `pkgs.tailscale.com/stable/` or Mac App Store) on **both** Macs — do **not** run Homebrew's `tailscale` CLI formula alongside `/Applications/Tailscale.app`, or the CLI and app daemon will drift in version.

If Homebrew `tailscale` is installed:
```bash
brew uninstall --force tailscale
```

Expose the app's own matching CLI on `PATH` using an **`exec` wrapper script** (do **not** use a plain symlink — macOS `Tailscale` checks `argv[0]` for its app bundle identifier and crashes with `Fatal error: The current bundleIdentifier is unknown to the registry` if symlinked):

```bash
cat <<'EOF' > /opt/homebrew/bin/tailscale
#!/bin/sh
exec /Applications/Tailscale.app/Contents/MacOS/Tailscale "$@"
EOF
chmod +x /opt/homebrew/bin/tailscale
tailscale version
```

Bring Tailscale up on both Macs, enable **Launch at Login** and **Auto-Update** (`tailscale set --auto-update` on standalone macOS), and verify a direct peer-to-peer tunnel:
```bash
tailscale status
tailscale ping -c 2 <worker-magicdns>.ts.net
```
*(At home on the same router, `tailscale ping` should show `via 192.168.x.x:41641` — full LAN speed.)*

---

## Step 4 — Enforce One-Way Isolation in Tailscale Admin Console

In the Tailscale Admin Console (`https://console.tailscale.com/admin/acls/file`):

1. **Save the one-way policy** (using modern `grants`, disabling Tailscale SSH, and adding automated `tests` verified on every save):
   ```json
   {
     "tagOwners": {
       "tag:worker": ["autogroup:admin"]
     },
     "grants": [
       // Personal devices -> worker (SSH, dev web UIs, Screen Sharing, etc.)
       { "src": ["autogroup:member"], "dst": ["tag:worker"], "ip": ["*"] },
       // Personal devices <-> personal devices
       { "src": ["autogroup:member"], "dst": ["autogroup:member"], "ip": ["*"] },
       // Optional: allow personal devices to use worker as an exit node
       { "src": ["autogroup:member"], "dst": ["autogroup:internet"], "ip": ["*"] }
     ],
     "ssh": [],
     "tests": [
       { "src": "<your-tailnet-email>", "accept": ["tag:worker:22"] },
       {
         "src": "tag:worker",
         "deny": [
           "<your-tailnet-email>:22",
           "<your-tailnet-email>:3306",
           "<your-tailnet-email>:6379",
           "<your-tailnet-email>:443"
         ]
       }
     ]
   }
   ```
   *(If you want even tighter scope, restrict the first grant to `"ip": ["tcp:22", "icmp"]`.)*

2. **Tag the worker machine:**
   - Go to **Machines → `<worker>` → `...` → Convert to tagged machine…** → assign `tag:worker` → **Save**.
   - *(Once tagged, the worker loses user ownership and no longer matches `autogroup:member`, so it gets zero grants back to your laptop.)*
3. **Disable key expiry on the worker:**
   - Converting an existing machine may retain its prior expiry timer. Open **Machines → `<worker>` → `...` → Disable key expiry** so it shows `No expiry` and never drops offline during travel.

> **Physical home-LAN note:** Tailscale ACLs only filter Tailscale (`100.x.y.z`) traffic, not physical home Wi-Fi (`192.168.x.x`). On your controller laptop, bind any local dev services (e.g., Docker MySQL/Redis) to `127.0.0.1:<port>:<port>` instead of `0.0.0.0`, and optionally place the worker on a Guest Wi-Fi / isolated VLAN.

---

## Step 5 — Configure Dedicated Hardened SSH

1. **Generate a dedicated keypair on the controller laptop:**
   ```bash
   ssh-keygen -t ed25519 -N "" -C "controller-to-worker" -f ~/.ssh/id_ed25519_<worker-alias>
   chmod 600 ~/.ssh/id_ed25519_<worker-alias>
   ```
2. **Authorize ONLY that public key on the worker** (`~/.ssh/authorized_keys`, `chmod 600`).
3. **Remove the worker's public key from the controller laptop's `~/.ssh/authorized_keys`** (if present) so the worker can never SSH back even if Remote Login is temporarily turned on later.
4. **Verify the worker's ED25519 host key fingerprint** via `ssh-keyscan -t ed25519 <worker-magicdns>.ts.net | ssh-keygen -lf -` and confirm it matches the worker's real host key before adding it to `~/.ssh/known_hosts`.
5. **Add `Host <worker-alias>` ABOVE any `Host *` block** in `~/.ssh/config` (OpenSSH is first-match-wins!) and lock permissions to `0600`:
   ```sshconfig
   Host <worker-alias>
       HostName <worker-magicdns>.ts.net
       User <worker-user>
       IdentityFile ~/.ssh/id_ed25519_<worker-alias>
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
   ```bash
   chmod 600 ~/.ssh/config
   ssh -G <worker-alias> | grep -E "^(hostname|identitiesonly|clearallforwardings|forwardagent|updatehostkeys|stricthostkeychecking) "
   ```

---

## Step 6 — Verify Everything End-to-End

Run these checks on the controller laptop:

```bash
# 1. Unit tests (pure Python stdlib)
python3 -m unittest discover -s tests -v

# 2. Health check (Tailscale ping, SSH, matching Blender versions, remote tools)
render-farm doctor

# 3. Prove one-way Tailscale isolation (every port MUST time out / be blocked!)
LOCAL_TS_IP=$(tailscale ip -4)
ssh <worker-alias> "for p in 22 3306 6379; do nc -zv -G 2 $LOCAL_TS_IP \$p 2>&1 || echo PORT_\${p}_BLOCKED; done"

# 4. Smoke test general remote execution + safe pull
TMP_OUT=$(mktemp -d /tmp/rf_smoke.XXXXXX)
render-farm exec --out "$TMP_OUT" --shell 'echo "ok from $(hostname)" > "$RF_OUT/ok.txt"'
cat "$TMP_OUT/ok.txt" && rm -rf "$TMP_OUT"
```

---

## Troubleshooting & Known macOS Gotchas

| Symptom | Cause | Fix |
|---|---|---|
| `Tailscale/BundleIdentifiers.swift:49: Fatal error` | Symlinking `/Applications/Tailscale.app/Contents/MacOS/Tailscale` | Use the 2-line `exec` wrapper script in Step 3 instead of a symlink. |
| `Warning: client version X != tailscaled server version Y` | Duplicate Homebrew `tailscale` formula alongside `Tailscale.app` | `brew uninstall --force tailscale` and use the `exec` wrapper. |
| First Blender render takes 1–2 min then future frames take ~2s | One-time Cycles Metal shader kernel compilation (`MTLCompilerService`) | Wait for the first frame to finish; kernels cache on disk afterward. |
| `ssh <alias>` still offers all agent keys | `Host *` is placed *above* `Host <alias>` in `~/.ssh/config` | Move `Host *` to the bottom of `~/.ssh/config` and set `IdentitiesOnly yes`. |
| `rsync: --chmod=... invalid argument` | macOS `/usr/bin/rsync` is `openrsync` (protocol 29), not GNU rsync | `render-farm` already uses portable `-rt` + `umask(0o077)` + `os.lstat` staging. |
| `.blend` renders pink textures on worker | External textures live outside `--scene-dir` | Pack textures into the `.blend` or pass a wider `--scene-dir`. |
| `.blend` Python drivers don't animate on worker | Blender disables autoexec in headless `-b` on untrusted paths | Pass `--enable-autoexec` to `render-farm run`. |
| Worker machine expires after 180 days | Converting an existing machine to `tag:worker` kept old expiry | Explicitly click **Disable key expiry** on the worker in Tailscale Admin Console. |
