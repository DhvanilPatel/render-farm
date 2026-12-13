# Setup for people and agents

**Just trying Blender on one computer?** Follow the [local quickstart](README.md#try-it-on-one-machine). The six steps below are for setting up SSH workers. You can also use the [separate paid Modal backend](docs/guide.md#optional-modal-gpus).

Follow steps 1–6 in order, repeating worker checks for each machine. For existing setups, verify what is already in place. Establish which machines the user controls, the intended route (LAN, existing VPN or Tailscale), which tools the job needs, and whether both machines should render. Keep addresses, keys and usernames out of this checkout. Let the owner handle logins, OS permissions, firewall changes, elevated commands and installations requiring interaction.

## Step 1 — Check the controller

Use macOS or Linux with Python 3.9 or newer. The checkout itself is runnable.

```sh
python3 --version
command -v ssh rsync
./render-farm doctor --mode local --json
./install.sh --with-skill   # optional, links this checkout into your home directory
```

Local Blender is required for local frames and for automatically reading settings from a .blend file. With remote-only rendering and explicit frame numbers, the controller can run without Blender. For general commands, use `doctor --mode exec` after SSH is ready.

Use `--host studio` explicitly or set `RENDER_FARM_HOST`. For a persistent default, create `~/.config/render-farm/config.json` with mode `0600` under a private directory (`0700`). Preserve any existing settings. Example content is `{"host": "studio", "remote_workers": 1}`. This changes the default render mode from local to split. Use `--mode local` to stay offline. Keep machine-specific paths in the optional `blender` and `remote_blender` keys or `RENDER_FARM_BLENDER` and `RENDER_FARM_REMOTE_BLENDER` environment variables.

## Step 2 — Prepare each worker

Install Python 3.9+, rsync and an SSH server. Use a dedicated, unprivileged user. The CLI sends its worker over standard input on each run. No repository clone, agent, or background render service is needed on the worker.

- **macOS** — The owner enables Remote Login under System Settings → General → Sharing and limits access to the worker user. Install Blender in Applications or provide its executable path. Use the normal power settings to keep the machine available. Do not silently run `sudo pmset`.
- **Linux** — Use the distribution's OpenSSH server, Python 3 and rsync packages. For Debian or Ubuntu, the owner can install `openssh-server python3 rsync` and enable the `ssh` service. Install the matching Blender version from a trusted source and ensure the `blender` binary is on the noninteractive PATH. Configure the GPU driver for the intended renderer. A CPU-only machine can use `--device cpu`.
- **Both** — Install Blender wherever frames run. Check version, scene compatibility, fonts, add-ons, available disk, RAM and GPU memory. Install FFmpeg with libx264 and ffprobe wherever [encoding](docs/guide.md#recovery-and-encoding) runs. Additional scripts may need their own tools. Verify downloads against the publisher's checksums and signatures. Keep active jobs running on their existing Blender version.

## Step 3 — Choose one network route

For an existing LAN or VPN, identify the worker's private hostname. No Tailscale installation is necessary. For Tailscale, have the owner install and sign in to [Tailscale](https://tailscale.com/download) on each machine. Check `tailscale status` and `tailscale ping -c 2 WORKER_NAME` on the controller. Check direct and relayed routes before measuring transfer speed.

On macOS, use the CLI that matches the active Tailscale installation. When exposing the app's executable from a bin directory, use an executable wrapper containing the following lines. Avoid a bare symlink. Check for an existing command before creating one.

```sh
#!/bin/sh
exec /Applications/Tailscale.app/Contents/MacOS/Tailscale "$@"
```

## Step 4 — Verify one-way access

Allow the controller to initiate TCP 22 to the worker. The render protocol never needs the reverse direction. Use host firewalls or an isolated network to restrict worker access to the controller. Keep Remote Login disabled on the controller unless separately needed. A private overlay does not restrict traffic via a separate physical LAN route.

For Tailscale, review the **existing** [policy and tests](https://tailscale.com/kb/1337/acl-syntax) with the network owner. For example, after defining a controller group and worker tag, the relevant [grant](https://tailscale.com/kb/1538/grants-syntax) can be as small as

```json
{"src":["group:controllers"],"dst":["tag:worker"],"ip":["tcp:22"]}
```

This is a fragment. Preserve unrelated policy. Check for broader grants that allow traffic back, test access in both directions, and have the owner approve any tagging, access or expiry changes. This setup uses regular OpenSSH over the selected route. Do not open a public port just to run render-farm.

## Step 5 — Configure SSH

Use an existing verified SSH alias or create a dedicated key with `ssh-keygen -t ed25519 -f ~/.ssh/render_farm_studio` after confirming that filename is unused. The owner can unlock it in the local SSH agent. Install only the public key for the worker account. Verify the server host key fingerprint through a separate trusted channel before accepting it. Preserve other keys and SSH entries.

Example controller [OpenSSH configuration](https://man.openbsd.org/ssh_config), placed above a general `Host *` block in `~/.ssh/config` (mode `0600`). Substitute the route and account locally.

```sshconfig
Host studio
    HostName WORKER_PRIVATE_NAME
    User WORKER_USER
    IdentityFile ~/.ssh/render_farm_studio
    IdentitiesOnly yes
    StrictHostKeyChecking yes
    ClearAllForwardings yes
    ForwardAgent no
    ForwardX11 no
    Tunnel no
    PermitLocalCommand no
    UpdateHostKeys no
    ControlMaster no
    ControlPath none
    ConnectTimeout 10
    ServerAliveInterval 15
    ServerAliveCountMax 3
```

Check `ssh -G studio` and `ssh -o BatchMode=yes -- studio 'python3 --version && command -v rsync'`. Fix authentication or PATH problems before rendering. Never turn off host key verification.

## Step 6 — Verify the complete route

Run all four checks from the controller. Replace the sample alias. Select `--mode split`, `remote` or `exec` to match the job. Add `--tailscale` to doctor when using Tailscale.

```sh
# 1. Tests from this checkout
python3 -m unittest discover -s tests -v

# 2. Live health check
./render-farm doctor --mode split --host studio

# 3. Check reverse access to the controller on the chosen private route.
# For LAN/VPN, set CONTROLLER_IP to the controller's numeric private IPv4 address.
# For Tailscale, use CONTROLLER_IP=$(tailscale ip -4)
```

Use the following check once the address is set. Run it on each relevant route. Only test machines and ports under your control.

```sh
case "$CONTROLLER_IP" in *[!0-9.]*|'') echo "Expected a numeric IPv4 address" ;;
*) ssh -- studio "sh -s -- $CONTROLLER_IP" <<'CHECK'
command -v nc >/dev/null || { echo "Missing nc on worker"; exit 2; }
flag=-w
[ "$(uname)" = Darwin ] && flag=-G
for port in 22 3306 6379; do
    echo "Checking port $port"
    if nc -n -z -v "$flag" 2 "$1" "$port" 2>&1; then
        echo "Unexpected reachable port $port"
        exit 1
    fi
done
CHECK
;;
esac
```

Inspect the output. An accepted connection fails isolation. A refused connection, missing tool, invalid option or bad route does not establish a firewall rule. Confirm expected timeouts or administrative blocks against the firewall or policy tests. These ports sample the selected route. They cannot establish full isolation on their own.

```sh
# 4. Exercise SSH, the worker, and the return transfer
out=$(mktemp -d)
./render-farm exec --host studio --out "$out" --shell 'printf ok > "$RF_OUT/ok.txt"' &&
  test "$(cat "$out/ok.txt")" = ok && echo "Worker round trip passed"
```

For Blender, also run a one-frame remote proof when the worker is available. Inspect the returned image and report any unverified steps.

```sh
./render-farm run examples/orrery.py --mode remote --host studio --sync-file-only \
  --frame 1 --samples 2 --out "$out/proof" --json
```

## Troubleshooting

| Symptom | First check |
| --- | --- |
| SSH works interactively, doctor fails | Noninteractive login, verified host key, key agent and PATH |
| First GPU frame takes a long time | Shader compilation can take minutes. Test a tiny scene or use CPU. |
| Missing textures or simulations | Pack files or bake caches into a narrow scene directory. Inspect the dry run. |
| Split frames differ visually | Match Blender, add-ons, fonts and settings. Try one backend or one host. |
| A stalled frame has a healthy SSH connection | Set a generous `--frame-timeout` and inspect the worker log. |
| A trusted scene relies on Python drivers | Review the file and only then consider `--enable-autoexec`. |
| Output looks stale | Use a fresh output directory or deliberately add `--overwrite`. |
