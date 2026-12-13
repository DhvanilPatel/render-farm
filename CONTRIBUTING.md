# Contributing

Start with a small reproducible scene or a [hardware report](https://github.com/DhvanilPatel/render-farm/issues/new?template=hardware.md). A failed setup is useful too. Describe the controller, workers, Blender versions, frame range and actual output. Keep personal information and private scenes out of reports.

## Local checks

```sh
python3 -W error -m py_compile render-farm modal_worker.py examples/*.py tests/*.py
python3 -m unittest discover -s tests -v
```

The tests use only the standard library and installed command-line tools. The transport fixture substitutes a local shell for SSH, creates isolated worker homes and uses real rsync. It does not need a network, credentials, a GPU or a cloud account. Tests requiring rsync or FFmpeg skip when those tools are missing. Run the full suite with both available.

For an end-to-end render with Blender, FFmpeg and ffprobe installed, run

```sh
python3 tests/blender_smoke.py
```

This builds a tiny scene, renders four nonconsecutive frames on CPU and checks the resulting H.264 movie's frame count, frame rate and dimensions. Set `RENDER_FARM_BLENDER` for a custom installation.

## Pull requests

Explain the observed behavior, expected result and test evidence. Keep changes focused. Add a regression test where practical. Respect [AGENTS.md](AGENTS.md) and [SECURITY.md](SECURITY.md). The core CLI must stay one Python standard-library file. Keep provider-specific imports and credentials out of the core. Avoid flags unavailable on macOS openrsync.

Useful contributions include real hardware pairings, setup fixes for specific Linux distributions, reproducible scene examples and failed-worker recovery tests. If reporting speedups, compare the same scene, samples, output dimensions and frame set. State whether timing includes cold starts, upload, download and encoding.
