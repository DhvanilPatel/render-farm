"""Offline black-box tests. No network, user config, GPU or cloud account.

The SSH stand-in executes the real worker and rsync server under separate
temporary homes. It accepts only the fixture aliases and opens no TCP port.
"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "render-farm"
HAS_VIDEO = shutil.which("ffmpeg") and shutil.which("ffprobe")
HAS_RSYNC = shutil.which("rsync")

SSH = r"""#!/bin/sh
set -eu
while [ "$#" -gt 0 ]; do
    case "$1" in
        -o) shift 2 ;;
        -G) printf 'hostname %s\n' "$3"; exit ;;
        -*) shift ;;
        *) break ;;
    esac
done
case "$1" in
    east|west) export HOME="$RF_TEST/$1" ;;
    *) exit 88 ;;
esac
mkdir -p "$HOME"
cd "$HOME"
echo "$1" >> "$RF_TEST/connections"
shift
exec /bin/sh -c "$*"
"""

# A subprocess with Blender's CLI shape. Produce different valid 16px PNGs
# with the standard library, so even the real FFmpeg path can be exercised.
BLENDER = r"""#!/usr/bin/env python3
import os, pathlib, struct, sys, time, zlib
if "--version" in sys.argv:
    print("Blender " + ("4.3.0" if os.environ.get("OLD") == pathlib.Path.home().name else "5.0.0"))
    sys.exit(0)
if os.environ.get("FAIL_BUILD"):
    sys.exit(1)
scene = pathlib.Path(sys.argv[sys.argv.index("-P") + 1])
assert scene.is_file(), scene
out = pathlib.Path(os.environ["RF_OUT"])
assert str(out) in sys.argv
if os.environ.get("SLOW") or os.environ.get("STALL") == pathlib.Path.home().name:
    (pathlib.Path(os.environ["RF_TEST"]) / "child").write_text(str(os.getpid()))
    time.sleep(60)
def chunk(tag, data):
    return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag+data))
for frame in map(int, os.environ["RF_FRAMES"].split(",")):
    time.sleep(.04)
    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 16, 16, 8, 2, 0, 0, 0))
    png += chunk(b"IDAT", zlib.compress((b"\0"+bytes((frame, 90, 200))*16)*16)) + chunk(b"IEND", b"")
    dest = out / os.environ["RF_PATTERN"].format(frame=frame)
    dest.write_bytes(b"bad" if os.environ.get("BAD_HEADER") else png)
"""


class Sandbox(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory(prefix="rft-", dir="/tmp")
        self.addCleanup(td.cleanup)
        self.root = Path(td.name)
        self.home = self.root / "controller"
        self.home.mkdir()
        self.env = {k: v for k, v in os.environ.items()
                    if not k.startswith(("RENDER_FARM_", "MODAL_", "RF_", "BLENDER_"))}
        self.env.update(HOME=str(self.home), PYTHONDONTWRITEBYTECODE="1", RF_TEST=str(self.root),
                        PATH=str(self.root) + os.pathsep + os.environ["PATH"])
        for name, body in (("ssh", SSH), ("fake blender", BLENDER)):
            file = self.root / name
            file.write_text(body)
            file.chmod(0o755)
        self.blender = str(self.root / "fake blender")
        self.scene = self.root / "project" / "test scene.py"
        self.scene.parent.mkdir()
        self.scene.write_text("# CLI fixture")
        self.out = self.root / "my frames"
        self.movie = self.root / "video" / "proof.mp4"

    def invoke(self, *args, rc=0):
        proc = subprocess.run([sys.executable, CLI, *args], env=self.env, cwd=self.root,
                              text=True, capture_output=True, timeout=40)
        self.assertEqual(proc.returncode, rc, proc.stdout + proc.stderr)
        return proc

    def render(self, *args, rc=0):
        proc = self.invoke("run", self.scene, "--out", self.out, "--blender", self.blender,
                           "--remote-blender", self.blender, "--json", *args, rc=rc)
        report = json.loads(proc.stdout)
        self.assertEqual(report["ok"], rc == 0)
        self.assertEqual(report["exit_code"], rc)
        return report

    def count_frames(self):
        return int(subprocess.check_output([
            "ffprobe", "-v", "error", "-select_streams", "v:0", "-count_frames",
            "-show_entries", "stream=nb_read_frames", "-of", "csv=p=0", self.movie,
        ]))


class TestOfflineCLI(Sandbox):
    def test_parse_error_produces_json(self):
        r = self.invoke("run", self.scene, "--json", "--mode", "typo", rc=2)
        self.assertFalse(json.loads(r.stdout)["ok"])

    def test_install_idempotence_and_conflict(self):
        skill = self.home / ".agents/skills/render-farm"
        binary = self.home / ".local/bin/render-farm"
        skill.mkdir(parents=True)
        cmd = [ROOT / "install.sh", "--with-skill"]
        r = subprocess.run(cmd, env=self.env, capture_output=True)
        self.assertNotEqual(r.returncode, 0)
        self.assertFalse(binary.exists())
        self.assertEqual(list(skill.iterdir()), [])
        skill.rmdir()
        for _ in range(2):
            subprocess.run(cmd, env=self.env, capture_output=True, check=True)
        self.assertEqual(binary.resolve(), CLI)
        self.assertEqual(skill.resolve(), ROOT / "skills/render-farm")

    def test_plans_never_execute_or_create_output(self):
        for mode in ("local", "remote", "split", "modal"):
            result = self.render("--mode", mode, "--dry-run", "--frames", "1,4,8")
            self.assertEqual(result["paid"], mode == "modal")
            self.assertFalse(result["probed"])
            self.assertEqual(result["total"], 3)
        self.assertFalse(self.out.exists())
        self.assertFalse((self.root / "connections").exists())
        self.assertEqual(list(self.home.iterdir()), [])

    def test_blend_plan_does_not_invent_metadata(self):
        self.scene = self.scene.with_suffix(".blend")
        self.scene.write_bytes(b"")
        self.assertIsNone(self.render("--dry-run")["total"])
        self.assertEqual(self.render("--dry-run", "--frame", "3")["total"], 1)

    def test_unconfigured_machine_defaults_to_local(self):
        report = self.render("--frame", "3")
        self.assertEqual((report["mode"], report["done"]), ("local", 1))
        self.assertFalse((self.root / "connections").exists())
        self.assertFalse(list(self.home.rglob("*.sock")))

    def test_doctor_is_offline_and_actionable(self):
        r = self.invoke("doctor", "--json", "--blender", "nonexistent-blender", rc=1)
        self.assertTrue(json.loads(r.stdout)["issues"])
        r = self.invoke("doctor", "--json", "--blender", self.blender)
        self.assertTrue(json.loads(r.stdout)["ok"])
        self.assertFalse((self.root / "connections").exists())

    def test_refuse_invalid_requests_before_side_effects(self):
        for args in (("--host", "east", "--host", "east"),
                     ("--host", "east", "--host", "west", "--mode", "remote",
                      "--no-pull-frames", "--encode", self.movie),
                     ("--mode", "local", "--no-pull-frames"), ("--fps", "0"),
                     ("--pattern", "{frame.__class__}"), ("--max-frame-mb", "-1")):
            self.assertIn("error", self.render(*args, rc=1))
        self.assertFalse(self.out.exists())
        self.assertFalse((self.root / "connections").exists())

    def test_resume_replaces_bad_headers_and_preserves_good_output(self):
        self.render("--frames", "2,3")
        good = self.out / "f_0003.png"
        timestamp = good.stat().st_mtime_ns
        (self.out / "f_0002.png").write_bytes(b"interrupted")
        r = self.render("--frames", "2,3", "--args-template", "--out {out}")
        self.assertEqual((r["skipped"], r["done"]), (1, 1))
        self.assertEqual(good.stat().st_mtime_ns, timestamp)

    @unittest.skipUnless(HAS_VIDEO, "requires FFmpeg and ffprobe")
    def test_sparse_encode_and_all_skipped_reencode(self):
        args = ("--frames", "1,3,7", "--pattern", "shot ###.png")
        self.render(*args, "--encode", self.movie)
        self.assertEqual(self.count_frames(), 3)
        self.movie.unlink()
        r = self.render(*args, "--encode", self.movie)
        self.assertEqual(r["skipped"], 3)
        self.assertEqual(self.count_frames(), 3)

    def test_cancel_stops_child_and_removes_socket(self):
        self.env["SLOW"] = "1"
        p = subprocess.Popen([sys.executable, CLI, "run", self.scene, "--out", self.out,
                              "--blender", self.blender, "--job", "slow", "--json"],
                             env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            path = self.root / "child"
            for _ in range(150):
                if path.exists() and path.stat().st_size:
                    break
                time.sleep(.05)
            pid = int(path.read_text())
            self.invoke("ctl", "cancel", "--job", "slow", "--json")
            out, err = p.communicate(timeout=15)
            self.assertEqual(p.returncode, 130, err)
            self.assertFalse(json.loads(out)["ok"])
            self.assertFalse(list(self.home.rglob("*.sock")))
            with self.assertRaises(ProcessLookupError):
                os.kill(pid, 0)
        finally:
            if p.poll() is None:
                p.terminate()
                p.communicate(timeout=15)


@unittest.skipUnless(HAS_RSYNC, "requires system rsync")
class TestWorkerTransport(Sandbox):
    def test_remote_doctor_finds_system_tools(self):
        r = self.invoke("doctor", "--mode", "remote", "--host", "east", "--json",
                        "--remote-blender", self.blender)
        self.assertIn("rsync", json.loads(r.stdout)["remote_tools"].split())

    def test_worker_version_mismatch_prevents_sync(self):
        self.env["OLD"] = "west"
        result = self.render("--host", "east", "--host", "west", "--mode", "remote", rc=2)
        self.assertIn("versions", result["error"])
        self.assertFalse((self.root / "east/render-farm-jobs").exists())

    def test_two_hosts_share_queue_and_cleanup(self):
        r = self.render("--mode", "remote", "--host", "east", "--host", "west",
                        "--remote-chunk", "1", "--frames", "1-16", "--sync-file-only")
        self.assertEqual(r["completed_total"], 16)
        self.assertEqual(set(r["worker_hosts"].values()), {"east", "west"})
        self.assertTrue(all(w["frames_done"] for w in r["workers"].values()))
        self.assertEqual(len(list(self.out.glob("*.png"))), 16)
        for host in ("east", "west"):
            self.assertFalse(list((self.root / host / "render-farm-jobs").iterdir()))

    def test_split_over_ssh_stdio(self):
        r = self.render("--host", "east", "--frames", "1-12", "--local-chunk", "1", "--remote-chunk", "1")
        self.assertEqual(r["mode"], "split")
        self.assertEqual(set(r["workers"]), {"remote", "local"})
        self.assertEqual(r["completed_total"], 12)

    def test_stalled_worker_is_stopped_and_lease_reassigned(self):
        self.env["STALL"] = "west"
        result = self.render("--mode", "remote", "--host", "west", "--host", "east",
                             "--frames", "1-12", "--remote-chunk", "1",
                             "--frame-timeout", "1.5", "--max-retries", "1")
        self.assertEqual(result["completed_total"], 12)
        self.assertEqual(result["workers"]["remote-2"]["frames_done"], 12)
        pid = int((self.root / "child").read_text())
        with self.assertRaises(ProcessLookupError):
            os.kill(pid, 0)

    def test_cli_exec_propagates_timeout(self):
        self.invoke("exec", "--host", "east", "--timeout", "0.3", "--shell", "sleep 30", rc=124)

    def test_live_handoff_from_local(self):
        cmd = [sys.executable, CLI, "run", self.scene, "--mode", "local", "--host", "east",
               "--blender", self.blender, "--remote-blender", self.blender, "--job", "shift",
               "--out", self.out, "--frames", "1-20", "--local-chunk", "1", "--local-delay", "0.5",
               "--sync-file-only", "--json"]
        p = subprocess.Popen(cmd, env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            for _ in range(150):
                if list(self.out.glob("*.png")):
                    break
                time.sleep(.05)
            ack = self.invoke("ctl", "offload", "--job", "shift", "--json")
            self.assertTrue(json.loads(ack.stdout)["controls"]["local_paused"])
            out, err = p.communicate(timeout=30)
            self.assertEqual(p.returncode, 0, err)
            result = json.loads(out)
            self.assertEqual(result["hosts"], ["east"])
            self.assertTrue(result["sync"]["file_only"])
            self.assertEqual(result["completed_total"], 20)
            self.assertGreater(result["workers"]["local"]["frames_done"], 0)
            self.assertGreater(result["workers"]["remote"]["frames_done"], 0)
        finally:
            if p.poll() is None:
                p.terminate()
                p.communicate(timeout=15)

    def test_bad_upload_releases_lease(self):
        self.env["BAD_HEADER"] = "1"
        r = self.render("--host", "east", "--mode", "remote", "--frame", "1", "--max-retries", "1", rc=1)
        self.assertEqual(r["failed"], 1)
        self.assertFalse(list(self.out.glob("*.png")))

    def test_startup_failure_has_bounded_retries(self):
        self.env["FAIL_BUILD"] = "1"
        r = self.render("--mode", "remote", "--host", "east", "--script-mode", "build",
                        "--max-retries", "1", "--frame", "1", rc=1)
        self.assertFalse(r["ok"])

    @unittest.skipUnless(HAS_VIDEO, "requires FFmpeg and ffprobe")
    def test_remote_only_encode_real_mp4(self):
        self.render("--mode", "remote", "--host", "east", "--frames", "2,4,8",
                    "--pattern", "frame_######", "--no-pull-frames", "--encode", self.movie)
        self.assertEqual(self.count_frames(), 3)
        self.assertFalse(self.out.exists())

    def test_exec_with_real_rsync_pull(self):
        self.invoke("exec", "--host", "east", "--in", self.scene, "--out", self.out,
                    "--shell", 'cp "test scene.py" "$RF_OUT/result"')
        self.assertEqual((self.out / "result").read_bytes(), self.scene.read_bytes())
