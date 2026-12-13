"""Optional end-to-end Cycles smoke test with real Blender, FFmpeg and ffprobe."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

CLI = Path(__file__).resolve().parents[1] / "render-farm"
BLENDER = os.getenv("RENDER_FARM_BLENDER") or shutil.which("blender") or "/Applications/Blender.app/Contents/MacOS/Blender"
BUILD = """
import bpy, os
s = bpy.context.scene
s.render.engine = 'CYCLES'
s.cycles.samples = 1
s.render.resolution_x = s.render.resolution_y = 64
s.frame_start, s.frame_end, s.frame_step = 4, 10, 2
s.render.fps = 12
bpy.ops.wm.save_as_mainfile(filepath=os.environ['RF_TEST_SCENE'])
"""

with tempfile.TemporaryDirectory(dir="/tmp") as directory:
    home = Path(directory)
    scene = home / "example file.blend"
    movie = home / "movie.mp4"
    env = {k: v for k, v in os.environ.items() if not k.startswith(("RENDER_FARM_", "MODAL_"))}
    env.update(HOME=directory, RF_TEST_SCENE=str(scene))
    subprocess.run([BLENDER, "-b", "--factory-startup", "--python-exit-code", "1",
                    "--python-expr", BUILD], env=env, check=True, timeout=90)
    cmd = [sys.executable, CLI, "run", scene, "--mode", "local", "--blender", BLENDER,
           "--out", home / "frames", "--device", "cpu", "--no-denoise", "--encode", movie, "--json"]
    result = json.loads(subprocess.check_output(cmd, env=env, timeout=120))
    assert result["ok"] and result["done"] == 4 and result["first"] == 4 and result["last"] == 10, result
    stream = json.loads(subprocess.check_output([
        "ffprobe", "-v", "error", "-count_frames", "-select_streams", "v:0",
        "-show_entries", "stream=nb_read_frames,r_frame_rate,width,height", "-of", "json", movie,
    ]))["streams"][0]
    assert (stream["nb_read_frames"], stream["r_frame_rate"], stream["width"], stream["height"]) == (
        "4", "12/1", 64, 64), stream
    print("Verified four 64×64 Cycles frames at 12 fps.")
