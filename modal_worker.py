#!/usr/bin/env python3
"""
modal_worker.py — Serverless multi-GPU Blender 5.3.0 (NVIDIA OptiX) backend for render-farm.

Deploy once (builds & caches the official Blender 5.3.0 Linux x64 image with SHA256 verification):
  ~/.local/share/render-farm-modal/.venv/bin/modal deploy modal_worker.py

Then invoke through `render-farm run ... --mode modal`:
  render-farm run scene.blend --out ./frames --mode modal --gpu L40S --modal-workers 8 --encode shot.mp4 --no-pull-frames

Or invoke directly as a CLI driver:
  ~/.local/share/render-farm-modal/.venv/bin/python modal_worker.py render --config job.json
"""

from __future__ import annotations

import argparse
import concurrent.futures
import datetime
import json
import math
import os
import pathlib
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Any

import modal

APP_NAME = "render-farm-blender"
VOL_NAME = "render-farm-vol"
VOL_MOUNT = "/rf_vol"
BUDGET_CAP_VOL_PATH = "budget/monthly_cap_usd.txt"
BUDGET_EXCEEDED_EXIT_CODE = 42
BUDGET_ROLLUP_NAME = "_rollup.json"
BUDGET_COST_RE = re.compile(r"-c(\d{1,12})-")
BUDGET_COST_SCALE = 100_000.0  # 1 unit = $0.00001 (0.001 cent)

BLENDER_VERSION = "5.3.0"
BLENDER_URL = "https://download.blender.org/release/Blender5.3/blender-5.3.0-linux-x64.tar.xz"
BLENDER_SHA256 = "dacb8264197a3f7fda6001285a5a506fc97ee943881261c2c3bd63c882f22e05"

# Approximate Modal per-second rates (GPU + 4 CPU + 16 GiB RAM) for live cost estimates & real-time ledger
GPU_RATE_PER_SEC: dict[str, float] = {
    "T4": 0.000164 + 0.00009,
    "L4": 0.000222 + 0.00009,
    "A10G": 0.000306 + 0.00009,
    "A10": 0.000306 + 0.00009,
    "L40S": 0.000542 + 0.00009,
    "A100": 0.000583 + 0.00009,
    "A100-40GB": 0.000583 + 0.00009,
    "A100-80GB": 0.000694 + 0.00009,
    "H100": 0.001097 + 0.00009,
    "H200": 0.001261 + 0.00009,
    "B200": 0.001736 + 0.00009,
}


def _utc_month_key() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m")


def _gpu_rate_per_sec(gpu: str) -> float:
    base = (gpu or "L40S").split(":")[0].upper()
    return GPU_RATE_PER_SEC.get(base, GPU_RATE_PER_SEC.get(base.split("-")[0], 0.000632))


def _parse_cost_from_filename(name: str) -> float | None:
    m = BUDGET_COST_RE.search(name)
    if not m:
        return None
    return int(m.group(1)) / BUDGET_COST_SCALE


def _container_read_budget_state(month_key: str) -> tuple[float | None, float, int]:
    """Read monthly cap and real-time ledger spend from mounted Modal Volume inside container."""
    cap_path = pathlib.Path(f"{VOL_MOUNT}/{BUDGET_CAP_VOL_PATH}")
    cap_usd: float | None = None
    if cap_path.exists():
        try:
            raw = cap_path.read_text(encoding="utf-8").strip()
            if raw and raw.lower() != "none":
                val = float(raw)
                if math.isfinite(val) and val > 0:
                    cap_usd = val
        except Exception:
            cap_usd = None

    ledger_dir = pathlib.Path(f"{VOL_MOUNT}/budget/{month_key}")
    spent_usd = 0.0
    entries = 0
    if ledger_dir.is_dir():
        for fp in ledger_dir.iterdir():
            name = fp.name
            if not name.endswith(".json") or name.startswith("."):
                continue
            if name == BUDGET_ROLLUP_NAME:
                try:
                    rec = json.loads(fp.read_text(encoding="utf-8"))
                    spent_usd += float(rec.get("rollup_usd", 0.0))
                    entries += int(rec.get("rollup_slices", 0))
                except Exception:
                    pass
                continue
            fast_cost = _parse_cost_from_filename(name)
            if fast_cost is not None:
                spent_usd += fast_cost
                entries += 1
                continue
            try:
                rec = json.loads(fp.read_text(encoding="utf-8"))
                spent_usd += float(rec.get("est_usd", 0.0))
                entries += 1
            except Exception:
                continue
    return cap_usd, spent_usd, entries


def _container_record_spend(
    month_key: str,
    job_id: str,
    slice_idx: int,
    gpu: str,
    elapsed_s: float,
    frames_ok: int,
) -> float:
    """Write an atomic per-slice spend record to Modal Volume (lock-free, O(1) cost in filename)."""
    # Add 10% buffer over inner elapsed_s to account for container startup/teardown billing
    est_usd = max(0.0, elapsed_s) * _gpu_rate_per_sec(gpu) * 1.10
    cost_units = max(0, int(round(est_usd * BUDGET_COST_SCALE)))
    ledger_dir = pathlib.Path(f"{VOL_MOUNT}/budget/{month_key}")
    ledger_dir.mkdir(parents=True, exist_ok=True)
    rec_name = f"{job_id}-s{slice_idx:03d}-c{cost_units:08d}-{os.getpid()}-{int(time.time() * 1000)}.json"
    rec_path = ledger_dir / rec_name
    tmp_path = ledger_dir / f".{rec_name}.tmp"
    payload = {
        "job_id": job_id,
        "slice_idx": slice_idx,
        "gpu": gpu,
        "elapsed_s": round(elapsed_s, 3),
        "est_usd": round(est_usd, 6),
        "frames_ok": frames_ok,
        "ts": round(time.time(), 3),
    }
    tmp_path.write_text(json.dumps(payload), encoding="utf-8")
    os.replace(tmp_path, rec_path)
    return est_usd

DEFAULT_EXCLUDES = {
    ".git",
    "__pycache__",
    "node_modules",
    ".venv",
    ".next",
    ".DS_Store",
    ".modal.toml",
    ".env",
    ".ssh",
    ".aws",
}

app = modal.App(APP_NAME)
vol = modal.Volume.from_name(VOL_NAME, create_if_missing=True)

blender_image = (
    modal.Image.debian_slim(python_version="3.12")
    .apt_install(
        "ca-certificates",
        "curl",
        "ffmpeg",
        "fonts-dejavu-core",
        "libegl1",
        "libgl1",
        "libglu1-mesa",
        "libgomp1",
        "libsm6",
        "libwayland-client0",
        "libx11-6",
        "libxfixes3",
        "libxi6",
        "libxkbcommon0",
        "libxrender1",
        "libxxf86vm1",
        "xz-utils",
    )
    .run_commands(
        f"curl -fsSL {BLENDER_URL} -o /tmp/blender.tar.xz",
        f"echo '{BLENDER_SHA256}  /tmp/blender.tar.xz' | sha256sum -c -",
        "mkdir -p /opt/blender",
        "tar -xf /tmp/blender.tar.xz -C /opt/blender --strip-components=1",
        "rm -f /tmp/blender.tar.xz",
        "ln -sf /opt/blender/blender /usr/local/bin/blender",
        "blender --version",
    )
    .env(
        {
            "OPTIX_CACHE_PATH": f"{VOL_MOUNT}/optix_cache",
            "CYCLES_OPTIX_CACHE_DIR": f"{VOL_MOUNT}/optix_cache",
            "NVIDIA_DRIVER_CAPABILITIES": "all",
        }
    )
)


# Embedded persistent Blender script for .blend or RENDER_FARM_BUILD_ONLY .py files
MODAL_PERSISTENT_BPY = r'''
import json, os, shutil, sys, time
import bpy

cfg = json.loads(os.environ["RF_MODAL_CFG"])
scene_path = cfg["scene_path"]
scene_cwd = cfg["scene_cwd"]
is_blend = cfg["is_blend"]
frames = cfg["frames"]
out_dir = cfg["out_dir"]
pattern = cfg["pattern"]
ext = cfg["ext"]
samples = cfg["samples"]
engine_override = cfg.get("engine")
no_denoise = cfg.get("no_denoise", False)
no_persistent = cfg.get("no_persistent", False)

if scene_cwd and os.path.isdir(scene_cwd):
    os.chdir(scene_cwd)

if is_blend:
    bpy.ops.wm.open_mainfile(filepath=scene_path)
else:
    os.environ["RENDER_FARM_BUILD_ONLY"] = "1"
    sys.path.insert(0, os.path.dirname(os.path.abspath(scene_path)))
    ns = {"__file__": scene_path, "__name__": "__main__"}
    try:
        with open(scene_path, "r", encoding="utf-8") as f:
            exec(compile(f.read(), scene_path, "exec"), ns)
    except SystemExit as exc:
        if exc.code not in (None, 0):
            raise

scn = bpy.context.scene
if engine_override:
    scn.render.engine = engine_override

if scn.render.engine == "CYCLES":
    prefs = bpy.context.preferences.addons["cycles"].preferences
    chosen = None
    for dev_type in ("OPTIX", "CUDA"):
        try:
            prefs.compute_device_type = dev_type
            prefs.get_devices()
            devs = [d for d in prefs.devices if d.type == dev_type]
            if devs:
                for d in prefs.devices:
                    d.use = (d.type == dev_type)
                chosen = (dev_type, devs[0].name)
                break
        except Exception:
            continue
    scn.cycles.device = "GPU" if chosen else "CPU"
    print(f"@@MODAL_GPU@@ {chosen}", flush=True)
    if samples is not None and samples > 0:
        scn.cycles.samples = int(samples)
    if no_denoise:
        scn.cycles.use_denoising = False
    else:
        scn.cycles.use_denoising = True
        try:
            scn.cycles.denoiser = "OPENIMAGEDENOISE"
        except Exception:
            pass
    if no_persistent:
        scn.render.use_persistent_data = False
    elif not is_blend:
        scn.render.use_persistent_data = True

fmt_map = {"png": "PNG", "jpg": "JPEG", "exr": "OPEN_EXR", "webp": "WEBP"}
if ext in fmt_map:
    scn.render.image_settings.file_format = fmt_map[ext]

def resolve_written(expected):
    if os.path.exists(expected) and os.path.getsize(expected) > 0:
        return expected
    cands = [f"{expected}.{ext}"]
    if ext == "jpg":
        cands.append(f"{expected}.jpeg")
    for c in cands:
        if os.path.exists(c) and os.path.getsize(c) > 0:
            return c
    return expected

os.makedirs(out_dir, exist_ok=True)
for f in frames:
    fname = pattern.format(frame=f)
    out_path = os.path.join(out_dir, fname)
    t0 = time.time()
    scn.frame_set(f)
    scn.render.filepath = out_path
    bpy.ops.render.render(write_still=True)
    written = resolve_written(out_path)
    if written != out_path and os.path.exists(written):
        os.replace(written, out_path)
    dt = time.time() - t0
    print(f"@@MODAL_FRAME@@ {f} {dt:.3f}", flush=True)
'''


# Shim for CLI-mode .py scripts (like macOS scripts calling METAL -> auto-promoted to OPTIX GPU-only!)
MODAL_CLI_SHIM_BPY = r'''
import json, os, sys
import bpy

cfg = json.loads(os.environ["RF_MODAL_CLI_SHIM"])
scene_path = cfg["scene_path"]
engine_override = cfg.get("engine")
samples_override = cfg.get("samples")
no_persistent = cfg.get("no_persistent", False)
no_denoise = cfg.get("no_denoise", False)

_configured = {"done": False}

def _force_optix(scn, *_):
    if engine_override:
        scn.render.engine = engine_override
    if scn.render.engine != "CYCLES":
        return
    if not _configured["done"]:
        prefs = bpy.context.preferences.addons["cycles"].preferences
        chosen = None
        for dev_type in ("OPTIX", "CUDA"):
            try:
                prefs.compute_device_type = dev_type
                prefs.get_devices()
                devs = [d for d in prefs.devices if d.type == dev_type]
                if devs:
                    for d in prefs.devices:
                        d.use = (d.type == dev_type)
                    chosen = (dev_type, devs[0].name)
                    break
            except Exception:
                continue
        scn.cycles.device = "GPU" if chosen else "CPU"
        print(f"@@MODAL_GPU@@ {chosen}", flush=True)
        _configured["done"] = True
    if not no_persistent:
        scn.render.use_persistent_data = True
    if samples_override is not None and samples_override > 0:
        scn.cycles.samples = int(samples_override)
    if no_denoise:
        scn.cycles.use_denoising = False

bpy.app.handlers.render_pre.append(_force_optix)

sys.path.insert(0, os.path.dirname(os.path.abspath(scene_path)))
ns = {"__file__": scene_path, "__name__": "__main__"}
try:
    with open(scene_path, "r", encoding="utf-8") as fp:
        exec(compile(fp.read(), scene_path, "exec"), ns)
except SystemExit as exc:
    if exc.code not in (None, 0):
        raise
'''


@app.function(
    image=blender_image,
    gpu="L40S",
    cpu=4.0,
    memory=16384,
    timeout=1800,
    scaledown_window=5,
    volumes={VOL_MOUNT: vol},
    retries=1,
)
def render_slice(cfg: dict[str, Any]) -> dict[str, Any]:
    """Render a slice of frames on one NVIDIA OptiX GPU container and commit to Modal Volume."""
    t0 = time.time()
    vol.reload()

    month_key = _utc_month_key()
    gpu_spec: str = str(cfg.get("gpu") or "L40S")
    slice_idx: int = int(cfg.get("slice_idx", 0))
    frames: list[int] = [int(x) for x in cfg["frames"]]
    job_id: str = cfg["job_id"]

    # Server-side monthly spend circuit breaker (never trust client check alone in multi-agent swarms)
    vol_cap, vol_spent, _ = _container_read_budget_state(month_key)
    req_cap = cfg.get("budget_cap_usd")
    eff_cap = vol_cap
    if req_cap is not None:
        try:
            rc_val = float(req_cap)
            if math.isfinite(rc_val) and rc_val > 0:
                eff_cap = min(vol_cap, rc_val) if vol_cap is not None else rc_val
        except Exception:
            pass
    if eff_cap is not None and vol_spent >= eff_cap:
        return {
            "ok": False,
            "budget_exceeded": True,
            "rc": BUDGET_EXCEEDED_EXIT_CODE,
            "gpu_name": gpu_spec,
            "frames_ok": [],
            "missing": frames,
            "bytes": 0,
            "elapsed_s": round(time.time() - t0, 2),
            "avg_s_per_frame": 0.0,
            "est_usd": 0.0,
            "log_tail": [f"BUDGET CAP REACHED ({month_key}): ${vol_spent:.2f} >= ${eff_cap:.2f} — aborted before Blender launch."],
        }

    os.makedirs(f"{VOL_MOUNT}/optix_cache", exist_ok=True)
    scene_path = f"{VOL_MOUNT}/{cfg['vol_scene_rel']}"
    scene_cwd = os.path.dirname(scene_path)
    pattern: str = cfg["pattern"]
    ext: str = cfg["ext"]
    script_mode: str = cfg["script_mode"]
    is_blend: bool = bool(cfg["is_blend"])
    extra_args: list[str] = cfg.get("extra_args") or []
    args_template: str | None = cfg.get("args_template")
    enable_autoexec: bool = bool(cfg.get("enable_autoexec"))

    local_out = tempfile.mkdtemp(prefix="rf_m_out_")
    vol_frames_dir = f"{VOL_MOUNT}/jobs/{job_id}/frames"
    os.makedirs(vol_frames_dir, exist_ok=True)

    gpu_name = "unknown"
    try:
        r_gpu = subprocess.run(
            ["nvidia-smi", "--query-gpu=name", "--format=csv,noheader"],
            capture_output=True, text=True, timeout=5,
        )
        if r_gpu.returncode == 0 and r_gpu.stdout.strip():
            gpu_name = r_gpu.stdout.strip().splitlines()[0]
    except Exception:
        pass

    env = os.environ.copy()
    env["RF_OUT"] = local_out
    env["RF_START"] = str(frames[0])
    env["RF_END"] = str(frames[-1])
    env["RF_FRAMES"] = ",".join(str(x) for x in frames)
    env["RF_SAMPLES"] = "" if cfg.get("samples") is None else str(cfg["samples"])
    env["RF_EXT"] = ext
    env["RF_PATTERN"] = pattern
    env["RF_WORKER"] = "modal"
    env["RF_JOB_ID"] = job_id

    ok_frames: list[int] = []
    try:
        if script_mode == "persistent":
            wpath = os.path.join(local_out, "_rf_modal_persistent.py")
            with open(wpath, "w", encoding="utf-8") as fp:
                fp.write(MODAL_PERSISTENT_BPY)
            bcfg = {
                "scene_path": scene_path,
                "scene_cwd": scene_cwd,
                "is_blend": is_blend,
                "frames": frames,
                "out_dir": local_out,
                "pattern": pattern,
                "ext": ext,
                "samples": cfg.get("samples"),
                "engine": cfg.get("engine"),
                "no_denoise": cfg.get("no_denoise", False),
                "no_persistent": cfg.get("no_persistent", False),
            }
            env["RF_MODAL_CFG"] = json.dumps(bcfg)
            cmd = ["blender", "-b"]
            if enable_autoexec:
                cmd.append("--enable-autoexec")
            cmd += ["-P", wpath]
            if extra_args:
                cmd += ["--", *extra_args]
        else:
            shim_path = os.path.join(local_out, "_rf_modal_shim.py")
            with open(shim_path, "w", encoding="utf-8") as fp:
                fp.write(MODAL_CLI_SHIM_BPY)
            env["RF_MODAL_CLI_SHIM"] = json.dumps({
                "scene_path": scene_path,
                "engine": cfg.get("engine"),
                "samples": cfg.get("samples"),
                "no_persistent": cfg.get("no_persistent", False),
                "no_denoise": cfg.get("no_denoise", False),
            })
            cmd = ["blender", "-b"]
            if enable_autoexec:
                cmd.append("--enable-autoexec")
            if args_template:
                formatted = args_template.format(
                    out=local_out,
                    start=frames[0],
                    end=frames[-1],
                    samples=(cfg.get("samples") or 0),
                    ext=ext,
                    frames=",".join(str(x) for x in frames),
                )
                toks = shlex.split(formatted)
                if toks and toks[0] == "--":
                    toks = toks[1:]
                cmd += ["-P", shim_path, "--", *toks, *extra_args]
            else:
                s_arg = str(56 if cfg.get("samples") is None else cfg["samples"])
                cmd += ["-P", shim_path, "--", local_out, s_arg, str(frames[0]), str(frames[-1]), *extra_args]

        proc = subprocess.run(
            cmd,
            cwd=scene_cwd if os.path.isdir(scene_cwd) else None,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        rc = proc.returncode
        log_lines = (proc.stdout or "").splitlines()

        missing: list[int] = []
        total_bytes = 0
        for f in frames:
            fname = pattern.format(frame=f)
            src = os.path.join(local_out, fname)
            if not os.path.exists(src) or os.path.getsize(src) == 0:
                # Check common fallback if script ignored ext
                alt = f"{src}.{ext}"
                if os.path.exists(alt) and os.path.getsize(alt) > 0:
                    src = alt
                else:
                    missing.append(f)
                    continue
            dst = os.path.join(vol_frames_dir, fname)
            tmp_dst = os.path.join(vol_frames_dir, f".{fname}.{os.getpid()}.tmp")
            shutil.copy2(src, tmp_dst)
            os.replace(tmp_dst, dst)
            total_bytes += os.path.getsize(dst)
            ok_frames.append(f)

        elapsed = time.time() - t0
        est_usd = _container_record_spend(month_key, job_id, slice_idx, gpu_spec, elapsed, len(ok_frames))
        vol.commit()
        return {
            "ok": (rc == 0 and len(missing) == 0),
            "rc": rc,
            "gpu_name": gpu_name,
            "frames_ok": ok_frames,
            "missing": missing,
            "bytes": total_bytes,
            "elapsed_s": round(elapsed, 2),
            "avg_s_per_frame": round(elapsed / max(1, len(ok_frames)), 2),
            "est_usd": round(est_usd, 5),
            "log_tail": log_lines[-25:],
        }
    except Exception:
        try:
            _container_record_spend(month_key, job_id, slice_idx, gpu_spec, time.time() - t0, len(ok_frames))
            vol.commit()
        except Exception:
            pass
        raise
    finally:
        shutil.rmtree(local_out, ignore_errors=True)


@app.function(
    image=blender_image,
    cpu=8.0,
    memory=4096,
    timeout=900,
    scaledown_window=60,
    volumes={VOL_MOUNT: vol},
)
def encode_job(
    job_id: str,
    pattern: str,
    frames: list[int],
    fps: int = 24,
    crf: int = 18,
    kind: str = "beauty",
) -> dict[str, Any]:
    """Pack rendered frames on Modal Volume into one MP4 (and verify exact frame count)."""
    t0 = time.time()
    vol.reload()
    frames_dir = pathlib.Path(f"{VOL_MOUNT}/jobs/{job_id}/frames")
    out_mp4 = pathlib.Path(f"{VOL_MOUNT}/jobs/{job_id}/encoded.mp4")

    seq = []
    for f in sorted(frames):
        p = frames_dir / pattern.format(frame=f)
        if not p.exists() or p.stat().st_size == 0:
            raise RuntimeError(f"Missing frame {p.name} on Modal volume")
        seq.append(p)

    ext = seq[0].suffix.lstrip(".").lower() or "png"
    vf_parts = []
    if kind == "matte":
        r_pix = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=pix_fmt", "-of", "default=nw=1:nk=1", str(seq[0])],
            capture_output=True, text=True,
        )
        pix = (r_pix.stdout or "").strip().lower()
        if any(tok in pix for tok in ("rgba", "bgra", "argb", "abgr", "ya", "yuva")):
            vf_parts.append("alphaextract,format=gray")
    vf_parts.append("scale=trunc(iw/2)*2:trunc(ih/2)*2")
    vf = ",".join(vf_parts)

    link_dir = pathlib.Path(tempfile.mkdtemp(prefix="rf_m_enc_"))
    try:
        for i, fp in enumerate(seq):
            os.symlink(fp, link_dir / f"{i:06d}.{ext}")
        subprocess.check_call([
            "ffmpeg", "-y", "-v", "error",
            "-framerate", str(fps),
            "-i", str(link_dir / f"%06d.{ext}"),
            "-vf", vf,
            "-c:v", "libx264", "-preset", "fast", "-crf", str(crf),
            "-pix_fmt", "yuv420p", "-movflags", "+faststart",
            str(out_mp4),
        ])
        r_pr = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "v:0", "-count_packets",
             "-show_entries", "stream=nb_read_packets,width,height", "-of", "json", str(out_mp4)],
            capture_output=True, text=True, check=True,
        )
        info = json.loads(r_pr.stdout)["streams"][0]
        n_out = int(info["nb_read_packets"])
        if n_out != len(seq):
            raise RuntimeError(f"Encoded frame count mismatch: input={len(seq)}, encoded={n_out}")
        vol.commit()
        return {
            "ok": True,
            "count": n_out,
            "width": int(info["width"]),
            "height": int(info["height"]),
            "size_bytes": out_mp4.stat().st_size,
            "vol_mp4_path": f"jobs/{job_id}/encoded.mp4",
            "elapsed_s": round(time.time() - t0, 2),
        }
    finally:
        shutil.rmtree(link_dir, ignore_errors=True)


@app.function(
    image=modal.Image.debian_slim(python_version="3.12"),
    cpu=2.0,
    memory=512,
    timeout=120,
    scaledown_window=10,
    volumes={VOL_MOUNT: vol},
)
def compact_budget(month_key: str) -> dict[str, Any]:
    """Compact legacy budget slice files on mounted POSIX volume into one _rollup.json (<0.1s)."""
    vol.reload()
    ledger_dir = pathlib.Path(f"{VOL_MOUNT}/budget/{month_key}")
    if not ledger_dir.is_dir():
        return {"ok": True, "compacted": 0, "rollup_usd": 0.0, "rollup_slices": 0}

    rollup_path = ledger_dir / BUDGET_ROLLUP_NAME
    rollup_usd = 0.0
    rollup_slices = 0
    if rollup_path.exists():
        try:
            prev = json.loads(rollup_path.read_text(encoding="utf-8"))
            rollup_usd = float(prev.get("rollup_usd", 0.0))
            rollup_slices = int(prev.get("rollup_slices", 0))
        except Exception:
            pass

    to_delete: list[pathlib.Path] = []
    for fp in ledger_dir.iterdir():
        name = fp.name
        if not name.endswith(".json") or name.startswith(".") or name == BUDGET_ROLLUP_NAME:
            continue
        # Compact legacy files (no -c cost tag) and older tagged files (>5 min old) to keep directory tiny
        fast_cost = _parse_cost_from_filename(name)
        is_legacy = fast_cost is None
        is_old = False
        try:
            is_old = (time.time() - fp.stat().st_mtime) > 300
        except OSError:
            pass
        if not is_legacy and not is_old:
            continue
        try:
            val = fast_cost if fast_cost is not None else float(json.loads(fp.read_text(encoding="utf-8")).get("est_usd", 0.0))
            rollup_usd += val
            rollup_slices += 1
            to_delete.append(fp)
        except Exception:
            continue

    if to_delete:
        tmp_p = ledger_dir / f".{BUDGET_ROLLUP_NAME}.{os.getpid()}.tmp"
        tmp_p.write_text(
            json.dumps({"rollup_usd": round(rollup_usd, 6), "rollup_slices": rollup_slices, "updated_ts": round(time.time(), 2)}),
            encoding="utf-8",
        )
        os.replace(tmp_p, rollup_path)
        for fp in to_delete:
            try:
                fp.unlink()
            except OSError:
                pass
        vol.commit()

    return {
        "ok": True,
        "compacted": len(to_delete),
        "rollup_usd": round(rollup_usd, 4),
        "rollup_slices": rollup_slices,
    }


# ---------------------------------------------------------------------------
# Local Client Orchestrator (incremental volume upload, fan-out, download, cleanup)
# ---------------------------------------------------------------------------

def _should_exclude(rel_parts: tuple[str, ...], extra_excludes: list[str]) -> bool:
    for part in rel_parts:
        if part in DEFAULT_EXCLUDES:
            return True
        if part.endswith((".blend1", ".lock", ".pem", ".key")) or part.startswith(".env"):
            return True
        for ex in extra_excludes:
            ex_clean = ex.rstrip("/")
            if part == ex_clean:
                return True
            if ex_clean.startswith("*") and part.endswith(ex_clean[1:]):
                return True
    return False


def _upload_workspace(
    volume: modal.Volume,
    scene_path: pathlib.Path,
    scene_dir: pathlib.Path,
    vol_ws_prefix: str,
    sync_file_only: bool,
    excludes: list[str],
    cache_manifest_path: pathlib.Path,
) -> tuple[int, int]:
    """Upload changed files to Modal Volume incrementally using a local size+mtime manifest."""
    prev: dict[str, list[int]] = {}
    if cache_manifest_path.exists():
        try:
            prev = json.loads(cache_manifest_path.read_text(encoding="utf-8"))
        except Exception:
            prev = {}

    to_upload: list[tuple[pathlib.Path, str, list[int]]] = []
    new_manifest: dict[str, list[int]] = dict(prev)

    if sync_file_only:
        st = scene_path.stat()
        sig = [st.st_size, int(st.st_mtime_ns)]
        rel = scene_path.name
        if prev.get(rel) != sig:
            to_upload.append((scene_path, f"{vol_ws_prefix}/{rel}", sig))
    else:
        for p in sorted(scene_dir.rglob("*")):
            if not p.is_file() or p.is_symlink():
                continue
            rel_p = p.relative_to(scene_dir)
            if _should_exclude(rel_p.parts, excludes):
                continue
            st = p.stat()
            sig = [st.st_size, int(st.st_mtime_ns)]
            rel_s = rel_p.as_posix()
            if prev.get(rel_s) != sig:
                to_upload.append((p, f"{vol_ws_prefix}/{rel_s}", sig))

    if not to_upload:
        return 0, 0

    total_bytes = sum(sig[0] for _, _, sig in to_upload)
    with volume.batch_upload(force=True) as batch:
        for local_p, remote_p, sig in to_upload:
            batch.put_file(str(local_p), remote_p)
            rel_key = remote_p[len(vol_ws_prefix) + 1 :]
            new_manifest[rel_key] = sig

    cache_manifest_path.parent.mkdir(parents=True, exist_ok=True)
    cache_manifest_path.write_text(json.dumps(new_manifest), encoding="utf-8")
    return len(to_upload), total_bytes


def _download_volume_file(volume: modal.Volume, remote_path: str, local_dest: pathlib.Path) -> int:
    local_dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = local_dest.with_name(f".{local_dest.name}.{os.getpid()}.tmp")
    n = 0
    try:
        with open(tmp, "wb") as fp:
            for chunk in volume.read_file(remote_path):
                fp.write(chunk)
                n += len(chunk)
        os.replace(tmp, local_dest)
        return n
    except Exception:
        tmp.unlink(missing_ok=True)
        raise


def _split_frames(frames: list[int], n_workers: int, min_frames_per_worker: int = 1) -> list[list[int]]:
    min_f = max(1, int(min_frames_per_worker))
    max_sensible = max(1, len(frames) // min_f)
    n_workers = max(1, min(n_workers, len(frames), max_sensible))
    # Contiguous slices keep persistent_data + temporal coherence warm inside each GPU container
    chunks: list[list[int]] = []
    q, r = divmod(len(frames), n_workers)
    idx = 0
    for i in range(n_workers):
        sz = q + (1 if i < r else 0)
        chunks.append(frames[idx : idx + sz])
        idx += sz
    return [c for c in chunks if c]


def _client_read_budget_status(volume: modal.Volume, month_key: str | None = None) -> dict[str, Any]:
    """Combine Modal Environment.billing.summary() + O(1) Volume ledger + Volume monthly cap."""
    mk = month_key or _utc_month_key()
    env_name = "default"
    modal_metered_usd: float | None = None
    try:
        m_env = modal.Environment.from_context()
        env_name = m_env.name or "default"
        summary = m_env.billing.summary(cycle=mk)
        modal_metered_usd = float(summary.metered_cost)
    except Exception:
        modal_metered_usd = None

    cap_usd: float | None = None
    try:
        raw = b"".join(volume.read_file(BUDGET_CAP_VOL_PATH)).decode("utf-8").strip()
        if raw and raw.lower() != "none":
            val = float(raw)
            if math.isfinite(val) and val > 0:
                cap_usd = val
    except Exception:
        cap_usd = None

    ledger_usd = 0.0
    ledger_slices = 0
    legacy_paths: list[str] = []
    has_rollup = False
    try:
        entries = volume.listdir(f"budget/{mk}")
        for e in entries:
            p = e.path.lstrip("/")
            name = os.path.basename(p)
            if not name.endswith(".json") or name.startswith("."):
                continue
            if name == BUDGET_ROLLUP_NAME:
                has_rollup = True
                continue
            fast_cost = _parse_cost_from_filename(name)
            if fast_cost is not None:
                ledger_usd += fast_cost
                ledger_slices += 1
            else:
                legacy_paths.append(p)

        if has_rollup:
            try:
                rec = json.loads(b"".join(volume.read_file(f"budget/{mk}/{BUDGET_ROLLUP_NAME}")).decode("utf-8"))
                ledger_usd += float(rec.get("rollup_usd", 0.0))
                ledger_slices += int(rec.get("rollup_slices", 0))
            except Exception:
                pass

        if legacy_paths:
            # If many legacy untagged files exist, compact them server-side in <1s instead of N network RPCs!
            compacted = False
            if len(legacy_paths) > 12:
                try:
                    fn_compact = modal.Function.from_name(APP_NAME, "compact_budget")
                    cres = fn_compact.remote(mk)
                    if cres and cres.get("ok"):
                        # Re-read fast post-compaction state (1 rollup read + filename parse)
                        ledger_usd = float(cres.get("rollup_usd", 0.0))
                        ledger_slices = int(cres.get("rollup_slices", 0))
                        for e2 in volume.listdir(f"budget/{mk}"):
                            n2 = os.path.basename(e2.path.lstrip("/"))
                            fc2 = _parse_cost_from_filename(n2)
                            if fc2 is not None:
                                ledger_usd += fc2
                                ledger_slices += 1
                        compacted = True
                except Exception:
                    compacted = False
            if not compacted:
                def _read_rec(p: str) -> float:
                    try:
                        data = b"".join(volume.read_file(p))
                        return float(json.loads(data.decode("utf-8")).get("est_usd", 0.0))
                    except Exception:
                        return 0.0
                with concurrent.futures.ThreadPoolExecutor(max_workers=16) as pool:
                    vals = list(pool.map(_read_rec, legacy_paths))
                ledger_usd += sum(vals)
                ledger_slices += len(legacy_paths)
    except Exception:
        pass

    eff_spent = max(ledger_usd, modal_metered_usd or 0.0)
    remaining = None if cap_usd is None else max(0.0, cap_usd - eff_spent)
    return {
        "month": mk,
        "environment": env_name,
        "cap_usd": None if cap_usd is None else round(cap_usd, 2),
        "modal_metered_usd": None if modal_metered_usd is None else round(modal_metered_usd, 4),
        "ledger_usd": round(ledger_usd, 4),
        "ledger_slices": ledger_slices,
        "effective_spent_usd": round(eff_spent, 4),
        "remaining_usd": None if remaining is None else round(remaining, 4),
        "exceeded": bool(cap_usd is not None and eff_spent >= cap_usd),
    }


def _client_set_budget_cap(volume: modal.Volume, cap_usd: float | None) -> None:
    """Persist or clear the monthly USD cap on the Modal Volume."""
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", delete=False) as tf:
        tf.write("none\n" if cap_usd is None else f"{cap_usd:.2f}\n")
        tmp_path = tf.name
    try:
        with volume.batch_upload(force=True) as batch:
            batch.put_file(tmp_path, BUDGET_CAP_VOL_PATH)
    finally:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass


def run_modal_job(job: dict[str, Any]) -> int:
    t_start = time.time()
    job_id = job["job_id"]
    gpu = job.get("gpu", "L40S")
    n_workers = int(job.get("modal_workers", 8))
    min_frames_per_worker = max(1, int(job.get("min_frames_per_worker", 16)))
    frames: list[int] = [int(x) for x in job["frames"]]
    outdir = pathlib.Path(job["outdir"]).resolve()
    scene_path = pathlib.Path(job["scene_path"]).resolve()
    scene_dir = pathlib.Path(job["scene_dir"]).resolve()
    rel_scene = job["rel_scene"]
    pattern = job["pattern"]
    ext = job["ext"]
    sync_file_only = bool(job.get("sync_file_only"))
    workspace = job.get("workspace") or f"job-{job_id}"
    encode_dest = pathlib.Path(job["encode"]).resolve() if job.get("encode") else None
    no_pull_frames = bool(job.get("no_pull_frames"))
    fps = int(job.get("fps", 24))
    crf = int(job.get("crf", 18))
    excludes = list(job.get("excludes") or [])
    keep_remote = bool(job.get("keep_remote"))
    profile = job.get("modal_profile") or os.environ.get("MODAL_PROFILE") or "default"
    safe_profile = re.sub(r"[^A-Za-z0-9._-]", "_", profile)
    req_cap_usd = job.get("budget_cap_usd")

    try:
        fn_render = modal.Function.from_name(APP_NAME, "render_slice")
        fn_encode = modal.Function.from_name(APP_NAME, "encode_job")
    except Exception as e:
        prof_flag = f" --modal-profile {profile}" if profile != "default" else ""
        print(
            f"Error: Modal app '{APP_NAME}' is not deployed on profile '{profile}' yet ({e}).\n"
            f"Run once: render-farm modal-deploy{prof_flag}",
            file=sys.stderr,
        )
        return 1

    volume = modal.Volume.from_name(VOL_NAME, create_if_missing=True)

    # Monthly spend guardrail (authoritative Modal Environment billing + real-time Volume ledger)
    bstat = _client_read_budget_status(volume)
    eff_cap = bstat["cap_usd"]
    if req_cap_usd is not None:
        try:
            rc_val = float(req_cap_usd)
            if math.isfinite(rc_val) and rc_val > 0:
                # Never allow a CLI flag to weaken a lower Volume cap
                eff_cap = min(eff_cap, rc_val) if eff_cap is not None else rc_val
        except Exception:
            pass
    if eff_cap is not None and bstat["effective_spent_usd"] >= eff_cap:
        print(
            f"Error: Modal monthly budget cap reached for profile '{profile}' "
            f"(env={bstat['environment']}, {bstat['month']}): "
            f"${bstat['effective_spent_usd']:.2f} / ${eff_cap:.2f} "
            f"(metered=${bstat['modal_metered_usd'] or 0.0:.2f}, ledger=${bstat['ledger_usd']:.2f}).\n"
            f"Refusing to dispatch GPUs. Check `render-farm modal-budget --modal-profile {profile}`.",
            file=sys.stderr,
        )
        return BUDGET_EXCEEDED_EXIT_CODE

    vol_ws_prefix = f"workspaces/{workspace}"
    vol_scene_rel = f"{vol_ws_prefix}/{scene_path.name if sync_file_only else rel_scene}"

    # Verify workspace still exists on Modal volume if we have a local cache manifest
    cache_dir = pathlib.Path.home() / ".cache" / "render-farm" / "modal-manifests"
    cache_manifest = cache_dir / f"{safe_profile}__{workspace}.json"
    if cache_manifest.exists():
        try:
            entries = volume.listdir(vol_ws_prefix)
            if not entries:
                cache_manifest.unlink(missing_ok=True)
        except Exception:
            cache_manifest.unlink(missing_ok=True)

    t_up = time.time()
    n_up, b_up = _upload_workspace(
        volume, scene_path, scene_dir, vol_ws_prefix, sync_file_only, excludes, cache_manifest
    )
    slices = _split_frames(frames, n_workers, min_frames_per_worker=min_frames_per_worker)
    prof_str = f" profile={profile}" if profile != "default" else ""
    bud_str = (
        f" | budget=${bstat['effective_spent_usd']:.2f}/${eff_cap:.2f}"
        if eff_cap is not None
        else ""
    )
    clamp_str = (
        f" (auto-clamped from {min(n_workers, len(frames))}; min {min_frames_per_worker}f/GPU)"
        if len(slices) < min(n_workers, len(frames))
        else ""
    )
    print(
        f"render-farm modal {job_id}{prof_str} | gpu={gpu} x {len(slices)}{clamp_str} | "
        f"frames={frames[0]}..{frames[-1]} ({len(frames)}f) | "
        f"uploaded {n_up} file(s) ({b_up / (1024**2):.1f} MB) in {time.time() - t_up:.1f}s{bud_str}",
        flush=True,
    )

    slice_cfgs = [
        {
            "job_id": job_id,
            "slice_idx": idx,
            "gpu": gpu,
            "budget_cap_usd": eff_cap,
            "vol_scene_rel": vol_scene_rel,
            "frames": sl,
            "pattern": pattern,
            "ext": ext,
            "script_mode": job["script_mode"],
            "is_blend": job["is_blend"],
            "samples": job.get("samples"),
            "engine": job.get("engine"),
            "no_denoise": job.get("no_denoise", False),
            "no_persistent": job.get("no_persistent", False),
            "extra_args": job.get("extra_args") or [],
            "args_template": job.get("args_template"),
            "enable_autoexec": job.get("enable_autoexec", False),
        }
        for idx, sl in enumerate(slices)
    ]

    configured_render = fn_render.with_options(gpu=gpu, max_containers=len(slices))
    print(f"Dispatching {len(slices)} parallel {gpu} container(s) on Modal...", flush=True)

    t_ren = time.time()
    ok_all: list[int] = []
    missing_all: list[int] = []
    total_gpu_sec = 0.0
    gpu_model_seen = gpu
    budget_hit = False

    try:
        for idx, res in enumerate(configured_render.map(slice_cfgs), start=1):
            ok_f = res.get("frames_ok") or []
            miss_f = res.get("missing") or []
            ok_all.extend(ok_f)
            missing_all.extend(miss_f)
            el = float(res.get("elapsed_s", 0.0))
            total_gpu_sec += el
            gpu_model_seen = res.get("gpu_name") or gpu_model_seen
            if res.get("budget_exceeded"):
                budget_hit = True
            print(
                f"  slice {idx}/{len(slices)} ({gpu_model_seen}): {len(ok_f)}/{len(ok_f) + len(miss_f)} frames "
                f"in {el:.1f}s (avg {res.get('avg_s_per_frame', 0):.2f} s/f, rc={res.get('rc')})",
                flush=True,
            )
            if not res.get("ok"):
                print("  --- slice log tail ---", file=sys.stderr)
                for ln in (res.get("log_tail") or [])[-12:]:
                    print("   ", ln, file=sys.stderr)

        render_wall = time.time() - t_ren
        est_usd = total_gpu_sec * _gpu_rate_per_sec(gpu) * 1.10

        if budget_hit:
            print(
                f"Error: Modal monthly budget cap (${eff_cap:.2f}) hit mid-job; remaining slices aborted.",
                file=sys.stderr,
            )
            return BUDGET_EXCEEDED_EXIT_CODE

        if sorted(ok_all) != sorted(frames) and not missing_all:
            print("Error: Modal returned an incomplete or duplicate frame set", file=sys.stderr)
            return 1

        if missing_all:
            print(f"Error: {len(missing_all)} frame(s) missing: {missing_all[:20]}", file=sys.stderr)
            return 1

        if encode_dest:
            kind = job.get("encode_kind") or (
                "matte" if ("matte" in encode_dest.name.lower() or "matte" in scene_path.name.lower()) else "beauty"
            )
            print(f"Encoding {len(ok_all)} frames on Modal -> {encode_dest.name} (crf={crf}, kind={kind})...", flush=True)
            enc = fn_encode.remote(job_id, pattern, sorted(ok_all), fps=fps, crf=crf, kind=kind)
            sz = _download_volume_file(volume, enc["vol_mp4_path"], encode_dest)
            # Write a manifest for downstream compositors
            s_frames = sorted(ok_all)
            contiguous = s_frames == list(range(s_frames[0], s_frames[0] + len(s_frames)))
            manifest = {
                "video": encode_dest.name,
                "kind": kind,
                "fps": fps,
                "width": enc["width"],
                "height": enc["height"],
                "count": enc["count"],
                "start_frame": s_frames[0],
                "end_frame": s_frames[-1],
                "contiguous": contiguous,
                "frames": None if contiguous else s_frames,
                "packed_bytes": sz,
            }
            encode_dest.with_suffix(".json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
            print(f"Pulled encoded video: {encode_dest} ({sz / (1024**2):.2f} MB) in {enc['elapsed_s']:.1f}s", flush=True)

        if not no_pull_frames:
            outdir.mkdir(parents=True, exist_ok=True)
            t_dl = time.time()
            total_dl = 0
            with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
                futs = []
                for f in sorted(ok_all):
                    fname = pattern.format(frame=f)
                    futs.append(
                        pool.submit(_download_volume_file, volume, f"jobs/{job_id}/frames/{fname}", outdir / fname)
                    )
                for fut in concurrent.futures.as_completed(futs):
                    total_dl += fut.result()
            print(
                f"Downloaded {len(ok_all)} frame(s) ({total_dl / (1024**2):.1f} MB) -> {outdir} in {time.time() - t_dl:.1f}s",
                flush=True,
            )
    finally:
        # Always clean temporary job frames on Modal Volume so cloud storage never accumulates
        try:
            volume.remove_file(f"jobs/{job_id}", recursive=True)
        except Exception:
            pass
        if not job.get("workspace") and not keep_remote:
            try:
                volume.remove_file(vol_ws_prefix, recursive=True)
                cache_manifest.unlink(missing_ok=True)
            except Exception:
                pass

    total_wall = time.time() - t_start
    eff_spf = render_wall / max(1, len(ok_all))
    post_spent = bstat["effective_spent_usd"] + est_usd
    bud_summary = (
        f" | month ≈ ${post_spent:.2f}/${eff_cap:.2f} (${max(0.0, eff_cap - post_spent):.2f} left)"
        if eff_cap is not None
        else ""
    )
    print(
        f"\nDone (Modal {gpu_model_seen} x {len(slices)})! {len(ok_all)}/{len(frames)} frames in {total_wall:.1f}s "
        f"(render wall {render_wall:.1f}s = {eff_spf:.2f} s/frame effective | "
        f"{total_gpu_sec:.0f} GPU-s ≈ ${est_usd:.3f}{bud_summary})",
        flush=True,
    )
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="Modal serverless Blender OptiX worker driver for render-farm")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p_ren = sub.add_parser("render")
    p_ren.add_argument("--config", required=True, help="Path to job JSON config")
    p_cln = sub.add_parser("cleanup")
    p_cln.add_argument("--workspace", default=None, help="Remove a specific workspace (or all jobs/ if omitted)")
    p_cln.add_argument("--workspaces", action="store_true", help="Prune stale workspaces older than --older-than-sec")
    p_cln.add_argument("--older-than-sec", type=float, default=48 * 3600.0, help="Age threshold in seconds for --workspaces")
    p_cln.add_argument("--dry-run", action="store_true", help="Show what would be removed without deleting")
    p_bud = sub.add_parser("budget")
    p_bud.add_argument("--set", dest="set_cap", type=float, default=None, help="Set monthly USD cap on Modal Volume")
    p_bud.add_argument("--unlimited", action="store_true", help="Remove the monthly USD cap from Modal Volume")
    p_bud.add_argument("--compact", action="store_true", help="Compact ledger slice files into _rollup.json on Modal Volume")
    p_bud.add_argument("--month", default=None, help="Month to inspect (YYYY-MM, default current UTC month)")
    p_bud.add_argument("--json", action="store_true", help="Output JSON")
    args = ap.parse_args()

    if args.cmd == "render":
        cfg = json.loads(pathlib.Path(args.config).read_text(encoding="utf-8"))
        return run_modal_job(cfg)
    if args.cmd == "budget":
        volume = modal.Volume.from_name(VOL_NAME, create_if_missing=True)
        if args.set_cap is not None and args.unlimited:
            print("Error: use either --set <USD> or --unlimited, not both.", file=sys.stderr)
            return 1
        if args.set_cap is not None:
            if not math.isfinite(args.set_cap) or args.set_cap <= 0:
                print("Error: --set must be > 0", file=sys.stderr)
                return 1
            _client_set_budget_cap(volume, args.set_cap)
        elif args.unlimited:
            _client_set_budget_cap(volume, None)
        if args.compact:
            mk = args.month or _utc_month_key()
            fn_compact = modal.Function.from_name(APP_NAME, "compact_budget")
            cres = fn_compact.remote(mk)
            if not args.json:
                print(f"Compacted {cres.get('compacted', 0)} ledger file(s) -> _rollup.json (${cres.get('rollup_usd', 0.0):.4f})")
        st = _client_read_budget_status(volume, month_key=args.month)
        if args.json:
            print(json.dumps(st, indent=2))
            return 0
        prof = os.environ.get("MODAL_PROFILE") or "default"
        cap_s = f"${st['cap_usd']:.2f}/mo" if st["cap_usd"] is not None else "unlimited"
        rem_s = f"${st['remaining_usd']:.2f}" if st["remaining_usd"] is not None else "n/a"
        met_s = f"${st['modal_metered_usd']:.4f}" if st["modal_metered_usd"] is not None else "unavailable"
        print(f"=== Modal Budget ({prof} / env={st['environment']} / {st['month']}) ===")
        print(f"Monthly cap:         {cap_s}")
        print(f"Modal metered cost:  {met_s}")
        print(f"Real-time ledger:    ${st['ledger_usd']:.4f} ({st['ledger_slices']} slice(s))")
        print(f"Effective spend:     ${st['effective_spent_usd']:.4f}")
        print(f"Remaining budget:    {rem_s}")
        print(f"Status:              {'BLOCKED (cap reached)' if st['exceeded'] else 'OK'}")
        return BUDGET_EXCEEDED_EXIT_CODE if st["exceeded"] else 0
    if args.cmd == "cleanup":
        volume = modal.Volume.from_name(VOL_NAME, create_if_missing=True)
        profile = os.environ.get("MODAL_PROFILE") or "default"
        safe_profile = re.sub(r"[^A-Za-z0-9._-]", "_", profile)
        cache_dir = pathlib.Path.home() / ".cache" / "render-farm" / "modal-manifests"
        if args.workspaces:
            cutoff = time.time() - max(0.0, float(args.older_than_sec))
            removed = 0
            try:
                entries = volume.listdir("workspaces")
            except Exception:
                entries = []
            for e in entries:
                ws_path = e.path.lstrip("/")
                ws_name = os.path.basename(ws_path)
                mtime = float(getattr(e, "mtime", 0) or 0)
                if mtime > 0 and mtime < cutoff:
                    print(("WOULD REMOVE" if args.dry_run else "REMOVED"), f"modal:{ws_path}")
                    if not args.dry_run:
                        try:
                            volume.remove_file(ws_path, recursive=True)
                        except Exception as ex:
                            print(f"  warning: failed to remove {ws_path}: {ex}", file=sys.stderr)
                            continue
                        for cand in (cache_dir / f"{safe_profile}__{ws_name}.json", cache_dir / f"{ws_name}.json"):
                            cand.unlink(missing_ok=True)
                    removed += 1
            print(f"Total stale Modal workspaces: {removed}")
            return 0
        target = f"workspaces/{args.workspace}" if args.workspace else "jobs"
        if args.dry_run:
            print(f"WOULD REMOVE modal:{target}")
            return 0
        try:
            volume.remove_file(target, recursive=True)
            print(f"Removed Modal volume path: {target}")
        except Exception as e:
            print(f"Nothing removed ({e})")
        if args.workspace:
            for cand in (cache_dir / f"{safe_profile}__{args.workspace}.json", cache_dir / f"{args.workspace}.json"):
                cand.unlink(missing_ok=True)
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
