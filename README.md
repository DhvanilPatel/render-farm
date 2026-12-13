# render-farm

**Give your coding agent a Blender render farm.** Start on one laptop. Add spare Macs and Linux boxes over SSH. Ask your agent to hand off the remaining frames when you need your laptop back.

[![Tests](https://github.com/DhvanilPatel/render-farm/actions/workflows/test.yml/badge.svg)](https://github.com/DhvanilPatel/render-farm/actions/workflows/test.yml) · [MIT](LICENSE) · [Setup](SETUP.md) · [Agent skill](skills/render-farm/SKILL.md) · [How it works](docs/guide.md)

<p align="center">
  <img src="docs/orrery.gif" width="480" height="360" alt="A brass orrery with porcelain and teal moons orbiting a glowing orange sun">
</p>

<p align="center"><a href="examples/orrery.py">Brass &amp; Eclipse</a> · 96 frames rendered in Blender · 12 fps preview</p>

The core is [one Python file](render-farm). No pip, npm, MCP server, Blender add-on, or render daemon. Any agent that can run shell commands can plan a job, read JSON progress, change the workload, and check the result.

## Try it on one machine

Use macOS or Linux with Python 3.9+ and Blender. The example uses Blender 4.x or 5.x. No account or SSH setup needed.

```sh
git clone https://github.com/DhvanilPatel/render-farm.git
cd render-farm
./render-farm doctor --mode local
./render-farm run examples/orrery.py --mode local --frame 1 --out ./proof --samples 4
```

Open `proof/f_0001.png`. For the full four-second loop, install FFmpeg with ffprobe and run

```sh
./render-farm run examples/orrery.py --mode local --out ./loop --start 1 --end 96 \
  --samples 14 --encode orrery.mp4 --job eclipse
```

Interrupt and rerun the same command to pick up missing frames. Use a new output directory when changing the scene or quality. Add `--device cpu` for a CPU-only Cycles render.

## Or paste this into your agent

> In this checkout, read AGENTS.md. Check local Blender with `./render-farm doctor --mode local --json`. Plan a local render of frame 1 of examples/orrery.py with four samples using `--dry-run --json`. Render it in a fresh output directory and show me the PNG. Stay local. If I give you SSH aliases later, check SETUP.md and show me exactly which directory would be synced before uploading anything.

Works through the terminal in Codex, Claude Code, Antigravity, or your own scripts. `./install.sh --with-skill` optionally links the CLI and the [portable instructions](skills/render-farm/SKILL.md) into your home directory. Keep the checkout in place.

## Put spare machines to work

Each Blender worker needs Python 3, rsync, Blender and an existing SSH login. The controller needs the SSH client and rsync. Match Blender versions when sharing frames. [Set up a worker](SETUP.md) on your LAN, VPN or Tailscale network.

```sh
# Inspect a two-worker plan without running Blender or opening a connection.
./render-farm run examples/orrery.py --out ./shared --start 1 --end 96 \
  --mode split --host studio --host tower --sync-file-only --dry-run --json

# Run it. The laptop joins the two SSH workers.
./render-farm run examples/orrery.py --out ./shared --start 1 --end 96 \
  --mode split --host studio --host tower --sync-file-only --job orbit --json
```

While it runs, open a second terminal or ask your agent to do it.

```sh
./render-farm ctl status --job orbit --json
./render-farm ctl offload --job orbit     # Finish current local work, then stop taking frames
./render-farm ctl resume --job orbit      # Let the laptop help again
```

Workers request frames as they become available. If a worker disconnects, unfinished frames go back in the queue. The controller coordinates the job and must stay awake. A single still goes to one worker. A faster machine helps most on long animations with independent frames.

| Goal | Use |
| --- | --- |
| Keep everything on this computer | `--mode local` |
| Keep rendering off the laptop | `--mode remote --host studio` |
| Share frames across machines | `--mode split --host studio --host tower` |
| Download only an MP4 over slow Wi-Fi | `--mode remote --host studio --encode film.mp4 --no-pull-frames` |
| Rent NVIDIA GPUs on Modal | [Optional paid backend](docs/guide.md#optional-modal-gpus) with separate SDK and credentials |
| Run FFmpeg, HyperFrames, Remotion or another CLI | [`render-farm exec`](#beyond-blender) |

**Know what leaves your machine.** SSH and Modal jobs normally send the scene's parent directory, subject to exclusions. Use `--sync-file-only` for standalone scenes. Scripts can execute code. Use trusted inputs and workers. [Read the security notes](SECURITY.md).

## Beyond Blender

Use [`render-farm exec`](docs/guide.md#general-compute) to transcode video with **FFmpeg**, render a [HyperFrames](https://github.com/heygen-com/hyperframes/blob/main/docs/guides/rendering.mdx) or [Remotion](https://www.remotion.dev/docs/render) project, transcribe audio with **Whisper**, or run a **Python** script. No Blender installation needed.

For example, make a smaller preview of the loop above on your SSH worker.

```sh
./render-farm exec --host studio --in orrery.mp4 --out ./previews \
  --shell 'ffmpeg -i orrery.mp4 -vf scale=320:-2 "$RF_OUT/preview.mp4"'
```

`exec` sends your inputs to one worker, runs the whole command there, and brings files from `$RF_OUT` back to your laptop. Install the tool and its dependencies on the worker first. Automatic frame splitting is specific to Blender.

## Help test a new setup

[Share a hardware report](https://github.com/DhvanilPatel/render-farm/issues/new?template=hardware.md) with the controller and worker OS, Blender versions, device, and a reproducible result. Native Windows and mixed-version renders are unverified. See [Contributing](CONTRIBUTING.md) for offline tests and a real Blender smoke test.

The standalone CLI and original project code are [MIT licensed](LICENSE). Blender is a separate installation under [Blender's license](https://www.blender.org/about/license/). The example and embedded worker scripts use its Python API. This repository does not bundle Blender.
