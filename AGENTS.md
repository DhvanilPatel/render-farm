# Agent Instructions for `render-farm`

This repository provides a single-file, zero-dependency Python 3 CLI (`render-farm`) for offloading and dynamically splitting Blender, FFmpeg, Python, and general CLI compute workloads from a macOS/Linux controller to a macOS/Linux remote worker over strictly one-directional outbound SSH.

## When a user asks you to set this up on their machines
1. Read [`SETUP.md`](SETUP.md) from top to bottom and follow Steps 1–6 in order.
2. Never store personal hostnames, Tailscale IPs, emails, or SSH keys in this repository. Personal defaults live exclusively in `~/.config/render-farm/config.json` (`0600`) or environment variables (`RENDER_FARM_HOST`, `RENDER_FARM_BLENDER`, `RENDER_FARM_REMOTE_BLENDER`).
3. Never bypass OS permissions, sudo prompts, or browser logins — ask the user to complete Tailscale Admin Console sign-in, App Store updates, or `sudo pmset` commands, then verify each step live.
4. Always run the full verification block in `SETUP.md` Step 6 (`unittest`, `render-farm doctor`, one-way `nc` isolation check, and `render-farm exec` smoke test) before declaring setup complete.

## When modifying `render-farm` code
Preserve these non-negotiable invariants:
- **Zero third-party dependencies:** pure Python 3 stdlib only.
- **Strictly one-directional (zero inbound TCP ports):** controller initiates all connections; remote Blender workers communicate purely over outbound SSH stdin/stdout; live `ctl` uses per-job `0600` Unix domain sockets under `~/.cache/render-farm/jobs/`.
- **Safe remote pulls:** never add `-a`, `-l`, `-D`, `-p`, or `-z` to remote-to-local `rsync` pulls; keep `-rt` + `umask(0o077)` + `0700` staging + `os.lstat` regular-file verification (`promote_staged_files`).
- **macOS `openrsync` compatibility:** avoid GNU-only rsync flags (`--protect-args`, `--no-links`, `--mkpath`, `--info=progress2`, `--chmod=F0600,...`).
- **Bounded untrusted input:** keep binary bounded `readline()`, `loads_strict()` (reject `NaN`/`Infinity`), pre-decode base64 size checks, lease-ownership validation, image magic-byte checks, and `--` before SSH/rsync targets.
- **Orphan prevention:** keep `start_new_session=True`, stdin-EOF watchdogs (`os.killpg`), and `caffeinate -dims -w <pid>`.

## Running checks
```bash
python3 -W error -m py_compile render-farm tests/test_render_farm.py
python3 -m unittest discover -s tests -v
```
