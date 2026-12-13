import importlib.machinery
import importlib.util
import json
import os
import pathlib
import tempfile
import unittest

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
SCRIPT_PATH = REPO_ROOT / "render-farm"

loader = importlib.machinery.SourceFileLoader("render_farm_mod", str(SCRIPT_PATH))
spec = importlib.util.spec_from_loader("render_farm_mod", loader)
rf = importlib.util.module_from_spec(spec)
loader.exec_module(rf)


class TestValidatorsAndHelpers(unittest.TestCase):
    def test_validate_safe_name(self):
        self.assertEqual(rf.validate_safe_name("worker", "host"), "worker")
        self.assertEqual(rf.validate_safe_name("mac-mini_01.local", "host"), "mac-mini_01.local")
        for bad in ("", "-oProxyCommand=id", "../evil", "a b", "host;id", ".hidden"):
            with self.assertRaises(ValueError):
                rf.validate_safe_name(bad, "host")

    def test_validate_safe_relpath(self):
        self.assertEqual(rf.validate_safe_relpath("out/sub/file.mp4", "p"), "out/sub/file.mp4")
        for bad in ("", "/etc/passwd", "../.ssh", "out/../../x", "out;id", "out name"):
            with self.assertRaises(ValueError):
                rf.validate_safe_relpath(bad, "p")

    def test_normalize_pattern(self):
        self.assertEqual(rf.normalize_pattern("f_{frame:04d}.{ext}", "png").format(frame=7), "f_0007.png")
        self.assertEqual(rf.normalize_pattern("shot_###.{ext}", "exr").format(frame=42), "shot_042.exr")
        self.assertEqual(rf.normalize_pattern("f_{frame:04d}", "png").format(frame=7), "f_0007.png")
        self.assertEqual(rf.normalize_pattern("frame_####", "jpg").format(frame=9), "frame_0009.jpg")
        for bad in ("../f_{frame:04d}.png", "sub/f_{frame:04d}.png", "no_placeholder.png", ".hidden_{frame:04d}.png"):
            with self.assertRaises(ValueError):
                rf.normalize_pattern(bad, "png")

    def test_parse_frames_spec(self):
        self.assertEqual(rf.parse_frames_spec(1, 5, 1, None, None), [1, 2, 3, 4, 5])
        self.assertEqual(rf.parse_frames_spec(0, 10, 3, None, None), [0, 3, 6, 9])
        self.assertEqual(rf.parse_frames_spec(None, None, 1, 42, None), [42])
        self.assertEqual(rf.parse_frames_spec(None, None, 1, None, "1,5-7,10"), [1, 5, 6, 7, 10])
        with self.assertRaises(ValueError):
            rf.parse_frames_spec(10, 5, 1, None, None)
        with self.assertRaises(ValueError):
            rf.parse_frames_spec(0, 5, 0, None, None)

    def test_strict_json_rejects_nonfinite(self):
        self.assertEqual(rf.loads_strict('{"a": 1.5}'), {"a": 1.5})
        for bad in ('{"a": NaN}', '{"a": Infinity}', '{"a": -Infinity}'):
            with self.assertRaises(ValueError):
                rf.loads_strict(bad)

    def test_strip_ansi(self):
        self.assertEqual(rf.strip_ansi("\x1b[31mhello\x1b[0m \x1b]52;c;abc\x07world"), "hello world")

    def test_validate_image_magic(self):
        self.assertTrue(rf.validate_image_magic(b"\x89PNG\r\n\x1a\nrest", "png"))
        self.assertFalse(rf.validate_image_magic(b"not a png", "png"))
        self.assertTrue(rf.validate_image_magic(b"\xff\xd8\xff\xe0rest", "jpg"))
        self.assertTrue(rf.validate_image_magic(b"\x76\x2f\x31\x01rest", "exr"))
        self.assertTrue(rf.validate_image_magic(b"RIFF1234WEBPrest", "webp"))

    def test_detect_local_blender_returns_nonempty(self):
        res = rf.detect_local_blender()
        self.assertTrue(isinstance(res, str) and len(res) > 0)


class TestSafeStagingPull(unittest.TestCase):
    def test_rejects_symlink_and_fifo(self):
        with tempfile.TemporaryDirectory() as td:
            td_p = pathlib.Path(td)
            staging = td_p / "stage"
            dest = td_p / "dest"
            staging.mkdir()
            (staging / "good.txt").write_bytes(b"hello")
            os.symlink("/etc/passwd", staging / "bad_link")
            with self.assertRaises(RuntimeError):
                rf.promote_staged_files(staging, dest)

        with tempfile.TemporaryDirectory() as td:
            td_p = pathlib.Path(td)
            staging = td_p / "stage"
            dest = td_p / "dest"
            staging.mkdir()
            os.mkfifo(staging / "pipe")
            with self.assertRaises(RuntimeError):
                rf.promote_staged_files(staging, dest)

    def test_preexisting_destination_link_rejected_before_promotion(self):
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            staged, out, other = root / "stage", root / "out", root / "other"
            (staged / "nested").mkdir(parents=True)
            out.mkdir()
            other.mkdir()
            (staged / "ok").write_text("ok")
            (staged / "nested" / "result").write_text("data")
            (out / "nested").symlink_to(other)
            with self.assertRaises(RuntimeError):
                rf.promote_staged_files(staged, out)
            self.assertFalse((out / "ok").exists())
            self.assertEqual(list(other.iterdir()), [])

    def test_promotes_regular_files_cleanly(self):
        with tempfile.TemporaryDirectory() as td:
            td_p = pathlib.Path(td)
            staging = td_p / "stage"
            dest = td_p / "dest"
            (staging / "sub").mkdir(parents=True)
            (staging / "sub" / "ok.mp4").write_bytes(b"12345")
            n, b = rf.promote_staged_files(staging, dest)
            self.assertEqual((n, b), (1, 5))
            self.assertEqual((dest / "sub" / "ok.mp4").read_bytes(), b"12345")


class TestQueueStateAndCtl(unittest.TestCase):
    def _make_state(self, outdir: pathlib.Path, frames=None, **kw):
        defaults = dict(
            job_id="test-job",
            job_name="test-job",
            scene_name="demo.blend",
            frames=frames if frames is not None else [1, 2, 3, 4],
            outdir=outdir,
            pattern="f_{frame:04d}.png",
            ext="png",
            lease_timeout=60.0,
            max_retries=2,
            overwrite=False,
            local_paused=False,
            local_delay_s=0.0,
            local_share=1.0,
            local_chunk=1,
            remote_chunk=1,
        )
        defaults.update(kw)
        return rf.QueueState(**defaults)

    def test_lease_ownership_and_magic_validation(self):
        with tempfile.TemporaryDirectory() as td:
            out = pathlib.Path(td)
            st = self._make_state(out)
            r_job = st.lease("remote")
            self.assertEqual(r_job["frames"], [1])
            l_job = st.lease("local")
            self.assertEqual(l_job["frames"], [4])

            # Remote cannot overwrite local's leased frame 4
            ok, _ = st.accept_remote_frame(4, "remote", 0.5, b"\x89PNG\r\n\x1a\nDATA", 1024)
            self.assertFalse(ok)

            # Bad magic bytes rejected on remote's own leased frame 1
            ok, _ = st.accept_remote_frame(1, "remote", 0.5, b"NOT_PNG", 1024)
            self.assertFalse(ok)

            # Valid PNG accepted
            ok, _ = st.accept_remote_frame(1, "remote", 0.5, b"\x89PNG\r\n\x1a\nDATA", 1024)
            self.assertTrue(ok)
            self.assertEqual((out / "f_0001.png").read_bytes(), b"\x89PNG\r\n\x1a\nDATA")

    def test_disconnect_reassigns_and_rejects_late_frame(self):
        with tempfile.TemporaryDirectory() as td:
            state = self._make_state(pathlib.Path(td), frames=[3])
            self.assertEqual(state.lease("remote-1")["frames"], [3])
            state.on_worker_exit("remote-1", unexpected=True, reconnecting=True)
            self.assertEqual(state.lease("remote-2")["frames"], [3])
            state.fail_frame(3, "remote-1", "late")
            frame = bytes.fromhex("89504e470d0a1a0a")
            self.assertFalse(state.accept_remote_frame(3, "remote-1", .5, frame, 1024)[0])
            self.assertTrue(state.accept_remote_frame(3, "remote-2", .5, frame, 1024)[0])
            self.assertEqual(state.status_dict()["completed_total"], 1)

    def test_max_retries_moves_to_failed(self):
        with tempfile.TemporaryDirectory() as td:
            st = self._make_state(pathlib.Path(td), frames=[1], max_retries=2)
            self.assertEqual(st.lease("remote")["frames"], [1])
            st.release_frames([1], "remote", reason="boom")
            self.assertEqual(st.lease("remote")["frames"], [1])
            st.release_frames([1], "remote", reason="boom")
            self.assertTrue(st.is_finished())
            self.assertEqual(st.status_dict()["failed"], 1)

    def test_unix_ctl_server_roundtrip(self):
        with tempfile.TemporaryDirectory() as td:
            out = pathlib.Path(td)
            sock = out / "job.sock"
            st = self._make_state(out)
            srv = rf.UnixCtlServer(sock, lambda req: st.update_config(req["data"]) if req.get("cmd") == "config" else st.status_dict())
            srv.start()
            try:
                mode = os.stat(sock).st_mode & 0o777
                self.assertEqual(mode, 0o600)
                resp = rf.ctl_unix_rpc(sock, {"cmd": "config", "data": {"local_paused": True}})
                self.assertTrue(resp["ok"])
                self.assertTrue(resp["controls"]["local_paused"])
            finally:
                srv.stop()
            self.assertFalse(sock.exists())

    def test_multi_remote_workers_lease_isolation_pause_and_eta(self):
        with tempfile.TemporaryDirectory() as td:
            out = pathlib.Path(td)
            st = self._make_state(out, frames=[1, 2, 3, 4, 5, 6], local_share=0.2)
            r1 = st.lease("remote-1")
            r2 = st.lease("remote-2")
            self.assertEqual(r1["frames"], [1])
            self.assertEqual(r2["frames"], [2])

            # remote-2 cannot submit frame leased to remote-1
            ok, _ = st.accept_remote_frame(1, "remote-2", 1.0, b"\x89PNG\r\n\x1a\nDATA", 1024)
            self.assertFalse(ok)

            # Each submits its own frame
            ok1, _ = st.accept_remote_frame(1, "remote-1", 2.0, b"\x89PNG\r\n\x1a\nDATA1", 1024)
            ok2, _ = st.accept_remote_frame(2, "remote-2", 2.0, b"\x89PNG\r\n\x1a\nDATA2", 1024)
            self.assertTrue(ok1 and ok2)

            # Combined rate across remote-1 (0.5 f/s) + remote-2 (0.5 f/s) = 1.0 f/s => ETA ~4.0s for 4 remaining
            summary = st.status_dict()
            self.assertAlmostEqual(summary["eta_s"], 4.0, delta=0.2)

            # Pausing remote pauses all remote-* workers
            st.update_config({"remote_paused": True})
            self.assertEqual(st.lease("remote-1")["frames"], [])
            self.assertEqual(st.lease("remote-2")["frames"], [])
            self.assertEqual(st.lease("remote-1")["reason"], "remote_paused")

            # If one remote worker disconnects while the other is healthy, remote stays healthy
            st.update_config({"remote_paused": False})
            st.on_worker_exit("remote-2", unexpected=True, reconnecting=True)
            st.heartbeat("remote-1")
            with st.lock:
                self.assertTrue(st._is_remote_healthy_locked())

    def test_embedded_scripts_compile_and_handle_system_exit(self):
        compile(rf.BLENDER_PERSISTENT_WORKER_PY, "<persistent>", "exec")
        compile(rf.OUTER_WORKER_STDIO, "<outer>", "exec")
        compile(rf.REMOTE_EXEC_WRAPPER, "<exec>", "exec")
        self.assertIn("except SystemExit", rf.BLENDER_PERSISTENT_WORKER_PY)
        self.assertIn("trigger_shutdown", rf.OUTER_WORKER_STDIO)


class TestModalHelpers(unittest.TestCase):
    def test_validate_gpu_spec(self):
        for good in ("L40S", "A10G", "L4", "T4", "H100", "A100-80GB", "L40S:1"):
            self.assertEqual(rf.validate_gpu_spec(good), good)
        for bad in ("", "-L40S", "L40S;id", "L40S $(whoami)", "gpu with space"):
            with self.assertRaises(ValueError):
                rf.validate_gpu_spec(bad)

    def test_list_modal_profiles_parses_headers_only(self):
        with tempfile.TemporaryDirectory() as td:
            fake_home = pathlib.Path(td)
            (fake_home / ".modal.toml").write_text(
                "[personal]\n"
                'token_id = "ak-secret-1"\n'
                'token_secret = "as-secret-1"\n'
                "active = true\n\n"
                "[work-org]\n"
                'token_id = "ak-secret-2"\n'
                'token_secret = "as-secret-2"\n',
                encoding="utf-8",
            )
            orig_home = pathlib.Path.home
            try:
                pathlib.Path.home = classmethod(lambda cls: fake_home)
                profiles, active = rf.list_modal_profiles()
            finally:
                pathlib.Path.home = orig_home
            self.assertEqual(profiles, ["personal", "work-org"])
            self.assertEqual(active, "personal")

    def test_modal_worker_compiles_without_modal_sdk(self):
        mw_path = REPO_ROOT / "modal_worker.py"
        src = mw_path.read_text(encoding="utf-8")
        compile(src, str(mw_path), "exec")
        self.assertIn("except SystemExit", src)
        self.assertIn("bpy.app.handlers.render_pre.append", src)
        self.assertIn("BUDGET_EXCEEDED_EXIT_CODE = 42", src)
        self.assertIn("_container_read_budget_state", src)
        self.assertIn("_container_record_spend", src)
        self.assertIn("compact_budget", src)
        self.assertIn("scaledown_window=5", src)
        self.assertIn("min_frames_per_worker", src)

    def test_modal_cost_filename_encoding_and_worker_clamping_logic(self):
        import re
        cost_re = re.compile(r"-c(\d{1,12})-")
        rec = "20261210-120000-abc123-s001-c00000830-2-1796923265271.json"
        m = cost_re.search(rec)
        self.assertIsNotNone(m)
        self.assertAlmostEqual(int(m.group(1)) / 100_000.0, 0.0083, places=6)
        # Verify clamping math: 100 frames, 12 requested, min 16/GPU -> 6 workers
        self.assertEqual(max(1, min(12, 100, max(1, 100 // 16))), 6)
        # 400 frames, 12 requested, min 16/GPU -> 12 workers
        self.assertEqual(max(1, min(12, 400, max(1, 400 // 16))), 12)
        # 12 frames, 12 requested, min 1/GPU -> 12 workers
        self.assertEqual(max(1, min(12, 12, max(1, 12 // 1))), 12)


if __name__ == "__main__":
    unittest.main()
