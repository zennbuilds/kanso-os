"""Comprehensive regression tests for Kanso Store, Polkit helper, 3-lane backend, CLI, and UI polish."""
from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tarfile
import tempfile
import threading
import unittest
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "scripts"))
sys.path.insert(0, str(REPO_ROOT / "scripts" / "system"))

import kanso_catalog  # noqa: E402
import kanso_cli  # noqa: E402
import kanso_pkg_helper  # noqa: E402
import kanso_store  # noqa: E402
import kanso_store_backend as backend_mod  # noqa: E402
import speech_to_text  # noqa: E402


class _ChunkedResponse:
    """In-memory streaming HTTP-like response that yields fixed-size chunks."""

    def __init__(self, payload: bytes, *, chunk_cap: int = 16, content_length: int | None = None) -> None:
        self._stream = io.BytesIO(payload)
        self._chunk_cap = chunk_cap
        self.headers = {"Content-Length": str(len(payload) if content_length is None else content_length)}

    def read(self, size: int = -1) -> bytes:
        n = self._chunk_cap if size < 0 else min(size, self._chunk_cap)
        return self._stream.read(n)

    def __enter__(self) -> "_ChunkedResponse":
        return self

    def __exit__(self, *_args: object) -> None:
        self._stream.close()


def _make_paths(tmp_root: Path) -> backend_mod.StorePaths:
    home = tmp_root / "home"
    home.mkdir(parents=True, exist_ok=True)
    return backend_mod.StorePaths.default(home=home, repo_root=REPO_ROOT)


class TestPolkitPackageHelper(unittest.TestCase):
    def test_allowlist_contains_only_official_curated_packages_and_no_aur(self) -> None:
        allowlist = kanso_pkg_helper.load_allowlist()
        for expected in (
            "firefox",
            "zed",
            "obsidian",
            "obs-studio",
            "gimp",
            "libreoffice-fresh",
        ):
            self.assertIn(expected, allowlist)

        # Community AUR packages MUST NEVER appear in the root helper allowlist.
        for forbidden_aur in (
            "claude-desktop-bin",
            "chatgpt-desktop-bin",
            "opencode-desktop-bin",
            "zen-browser-bin",
        ):
            self.assertNotIn(forbidden_aur, allowlist)

    def test_rejects_non_curated_packages_aur_flags_and_shell_injection(self) -> None:
        calls: list[list[str]] = []

        def _fake_runner(argv):
            calls.append(list(argv))
            return subprocess.CompletedProcess(list(argv), 0, stdout="ok", stderr="")

        bad_invocations = [
            ["install", "neofetch"],
            ["install", "zen-browser-bin"],
            ["install", "claude-desktop-bin"],
            ["install", "--overwrite=*", "firefox"],
            ["install", "-U", "/tmp/evil.pkg.tar.zst"],
            ["install", "firefox;rm -rf /"],
            ["install"],
            ["remove", "kanso-settings"],
            ["update-official", "--aur"],
            ["update-official", "firefox"],
            ["aur", "zen-browser-bin"],
            ["yay", "-Syu"],
        ]
        for argv in bad_invocations:
            code, payload = kanso_pkg_helper.execute_helper(argv, runner=_fake_runner)
            self.assertNotEqual(code, 0, f"Expected rejection for {argv}, got {payload}")
            self.assertFalse(payload["ok"], argv)
        self.assertEqual(calls, [], "No subprocess may execute when validation rejects a request")

    def test_root_forbids_untrusted_catalog_override(self) -> None:
        with patch.object(os, "geteuid", return_value=0):
            with self.assertRaises(kanso_pkg_helper.PackageHelperError):
                kanso_pkg_helper.resolve_catalog_path(Path("/tmp/untrusted.json"))

    def test_valid_install_remove_and_official_update_use_literal_argv(self) -> None:
        calls: list[list[str]] = []

        def _fake_runner(argv):
            calls.append(list(argv))
            stdout = "42\n" if argv[0] == "snapper" and "create" in argv else "done\n"
            return subprocess.CompletedProcess(list(argv), 0, stdout=stdout, stderr="")

        code, res = kanso_pkg_helper.execute_helper(["install", "firefox", "zed"], runner=_fake_runner)
        self.assertEqual(code, 0, res)
        self.assertEqual(calls[-1], ["pacman", "-S", "--needed", "--noconfirm", "--", "firefox", "zed"])

        code, res = kanso_pkg_helper.execute_helper(["remove", "firefox"], runner=_fake_runner)
        self.assertEqual(code, 0, res)
        self.assertEqual(calls[-1], ["pacman", "-Rs", "--noconfirm", "--", "firefox"])

        calls.clear()
        code, res = kanso_pkg_helper.execute_helper(
            ["update-official", "--snapshot"],
            runner=_fake_runner,
            which=lambda name: f"/usr/bin/{name}" if name in ("snapper", "pacman") else None,
        )
        self.assertEqual(code, 0, res)
        self.assertTrue(res["snapshot"]["created"])
        self.assertEqual(res["snapshot"]["snapshot_id"], "42")
        self.assertEqual(calls[-1], ["pacman", "-Syu", "--noconfirm"])
        for invoked in calls:
            self.assertNotIn("yay", invoked)
            self.assertNotIn("paru", invoked)


class TestKansoStoreBackendLanes(unittest.TestCase):
    def test_lane1_official_and_aur_opt_in_gate(self) -> None:
        with tempfile.TemporaryDirectory(prefix="kanso-lane1-") as tmp:
            root = Path(tmp)
            calls: list[list[str]] = []

            def _runner(argv, timeout=300):
                calls.append(list(argv))
                if argv[0] == "pacman" and argv[1] == "-Qq":
                    return subprocess.CompletedProcess(list(argv), 0, stdout="firefox\n", stderr="")
                if argv[0] == "pkexec":
                    return subprocess.CompletedProcess(list(argv), 0, stdout=json.dumps({"ok": True}), stderr="")
                return subprocess.CompletedProcess(list(argv), 0, stdout="ok", stderr="")

            backend = backend_mod.KansoStoreBackend(
                paths=_make_paths(root),
                runner=_runner,
                which=lambda n: f"/usr/bin/{n}" if n in ("pacman", "pkexec", "yay") else None,
            )

            # Installing official curated app uses pkexec helper.
            res = backend.install("zed")
            self.assertTrue(res.ok)
            self.assertEqual(res.details["package"], "zed")
            self.assertEqual(calls[-1][0], "pkexec")
            self.assertEqual(calls[-1][-2:], ["install", "zed"])

            # Community AUR entry MUST refuse without allow_aur=True.
            with self.assertRaises(backend_mod.AurOptInRequiredError):
                backend.install("claude:desktop", allow_aur=False)

            # With explicit opt-in, Community AUR runs user-space yay (NEVER pkexec!) + wires ~/.agents/skills/.
            calls.clear()
            aur_res = backend.install("claude:desktop", allow_aur=True)
            self.assertTrue(aur_res.ok)
            self.assertEqual(calls[-1], ["yay", "-S", "--needed", "--", "claude-desktop-bin"])
            self.assertNotEqual(calls[-1][0], "pkexec")
            self.assertTrue(backend.paths.skills_dir.is_dir())
            self.assertGreater(len(aur_res.details["wired_skills"]), 0)

    def test_lane2_streaming_download_sha256_verification_mismatch_cancel_and_delete(self) -> None:
        with tempfile.TemporaryDirectory(prefix="kanso-lane2-") as tmp:
            root = Path(tmp)
            paths = _make_paths(root)
            payload_a = b"kanso-whisper-config-payload" * 4
            payload_b = b"kanso-whisper-weights-chunked" * 16
            sha_a = hashlib.sha256(payload_a).hexdigest()
            sha_b = hashlib.sha256(payload_b).hexdigest()

            url_map = {
                "https://example.invalid/config.json": payload_a,
                "https://example.invalid/model.bin": payload_b,
            }

            def _opener(url: str) -> _ChunkedResponse:
                return _ChunkedResponse(url_map[url], chunk_cap=32)

            backend = backend_mod.KansoStoreBackend(paths=paths, opener=_opener, which=lambda _: None)
            specs = [
                backend_mod.FileDownloadSpec("config.json", "https://example.invalid/config.json", len(payload_a), sha_a),
                backend_mod.FileDownloadSpec("model.bin", "https://example.invalid/model.bin", len(payload_b), sha_b),
            ]

            progress_events: list[backend_mod.DownloadProgress] = []
            res = backend.install("whisper-base-en", progress_cb=progress_events.append, file_specs=specs)
            self.assertTrue(res.ok)
            self.assertTrue(res.details["sha256_verified"])

            # Verify streaming byte progress was monotonic and reached exact total.
            dl_bytes = [p.downloaded_bytes for p in progress_events if p.phase == "downloading"]
            self.assertGreater(len(dl_bytes), 3)
            self.assertEqual(dl_bytes, sorted(dl_bytes))
            self.assertEqual(dl_bytes[-1], len(payload_a) + len(payload_b))

            # Verify model status shows installed, SHA-256 verified, and exact disk size.
            models = {m["id"]: m for m in backend.list_models()}
            self.assertTrue(models["whisper-base-en"]["installed"])
            self.assertTrue(models["whisper-base-en"]["sha256_verified"])
            self.assertGreaterEqual(models["whisper-base-en"]["disk_bytes"], len(payload_a) + len(payload_b))

            # 1-click delete frees disk space cleanly.
            with patch.object(speech_to_text, "notify_daemon_reload"):
                rm_res = backend.remove("whisper-base-en")
            self.assertTrue(rm_res.ok)
            self.assertGreater(rm_res.details["freed_bytes"], 0)
            dest_dir = speech_to_text.model_cache_dir("base.en", home=paths.home)
            self.assertFalse(dest_dir.exists())

            # SHA-256 mismatch MUST fail, never create destination, and leave zero .part files.
            bad_specs = [
                backend_mod.FileDownloadSpec(
                    "model.bin",
                    "https://example.invalid/model.bin",
                    len(payload_b),
                    "0" * 64,
                )
            ]
            with self.assertRaises(backend_mod.ChecksumMismatchError):
                backend.install("whisper-base-en", file_specs=bad_specs)
            self.assertFalse((dest_dir / "model.bin").exists())
            self.assertEqual(list(dest_dir.glob("*.part")), [])

            # Mid-stream cancellation MUST abort cleanly with zero destination or .part files.
            cancel_ev = threading.Event()

            def _cancel_after_first_chunk(_prog: backend_mod.DownloadProgress) -> None:
                cancel_ev.set()

            with self.assertRaises(backend_mod.DownloadCancelledError):
                backend.install(
                    "whisper-base-en",
                    progress_cb=_cancel_after_first_chunk,
                    cancel_event=cancel_ev,
                    file_specs=[specs[1]],
                )
            self.assertFalse((dest_dir / "model.bin").exists())
            self.assertEqual(list(dest_dir.glob("*.part")), [])

    def test_real_shared_model_sync_with_speech_to_text_and_companion_voice(self) -> None:
        """Store installed-state and removal share exact paths with speech_to_text & companion_voice."""
        with tempfile.TemporaryDirectory(prefix="kanso-real-sync-") as tmp:
            root = Path(tmp)
            paths = _make_paths(root)
            backend = backend_mod.KansoStoreBackend(paths=paths, which=lambda _: None)

            # 1. Whisper model installed in speech_to_text's exact Hugging Face cache shows up in Store.
            snap = speech_to_text.model_cache_dir("distil-large-v3", home=paths.home) / "snapshots" / "rev1"
            snap.mkdir(parents=True)
            (snap / "config.json").write_text("{}", encoding="utf-8")
            (snap / "model.bin").write_bytes(b"x" * (1024 * 1024 + 64))
            self.assertTrue(speech_to_text.is_model_installed("distil-large-v3", home=paths.home))

            models = {m["id"]: m for m in backend.list_models()}
            self.assertTrue(models["whisper-distil-large-v3"]["installed"])
            self.assertFalse(models["whisper-base-en"]["installed"])

            # Removing via Store removes it from speech_to_text too!
            with patch.object(speech_to_text, "notify_daemon_reload"):
                backend.remove("whisper-distil-large-v3")
            self.assertFalse(speech_to_text.is_model_installed("distil-large-v3", home=paths.home))
            self.assertFalse({m["id"]: m for m in backend.list_models()}["whisper-distil-large-v3"]["installed"])

            # 2. Kokoro and Phonon share ~/.local/share/kanso/voice cleanly; deleting Phonon preserves Kokoro!
            kokoro_dir = paths.voice_dir / "kokoro"
            (kokoro_dir / "venv" / "bin").mkdir(parents=True)
            (kokoro_dir / "venv" / "bin" / "python").write_text("#!/bin/sh\n", encoding="utf-8")
            (kokoro_dir / "installed.json").write_text("{}", encoding="utf-8")
            (kokoro_dir / "model" / "voices").mkdir(parents=True)
            kokoro_marker = kokoro_dir / "model" / "keep.txt"
            kokoro_marker.write_text("keep", encoding="utf-8")

            (paths.voice_dir / "venv" / "bin").mkdir(parents=True)
            (paths.voice_dir / "venv" / "bin" / "python").write_text("#!/bin/sh\n", encoding="utf-8")
            (paths.voice_dir / "installed.json").write_text("{}", encoding="utf-8")
            (paths.voice_dir / "model").mkdir(parents=True)
            (paths.voice_dir / "model" / "model.q8.gguf").write_bytes(b"abc")

            backend.remove("phonon-31m-tts")
            self.assertFalse((paths.voice_dir / "installed.json").exists())
            self.assertFalse((paths.voice_dir / "model").exists())
            self.assertTrue(kokoro_marker.is_file(), "Deleting Phonon must NEVER delete Kokoro subdir")

            backend.remove("kokoro-82m-tts")
            self.assertFalse(kokoro_dir.exists())

    def test_lane3_harness_cli_runtime_safe_extract_and_skills_wiring(self) -> None:
        with tempfile.TemporaryDirectory(prefix="kanso-lane3-") as tmp:
            root = Path(tmp)
            paths = _make_paths(root)
            npm_calls: list[list[str]] = []

            def _runner(argv, timeout=300):
                npm_calls.append(list(argv))
                return subprocess.CompletedProcess(list(argv), 0, stdout="ok", stderr="")

            backend = backend_mod.KansoStoreBackend(
                paths=paths,
                runner=_runner,
                which=lambda n: f"/usr/bin/{n}" if n == "npm" else None,
            )

            # Agent harness CLI install uses npm --prefix inside ~/.local/share/kanso/runtimes/ + wires skills.
            cli_res = backend.install("antigravity:cli")
            self.assertTrue(cli_res.ok)
            self.assertEqual(npm_calls[-1][:4], ["npm", "install", "--no-audit", "--no-fund"])
            self.assertIn(str(paths.runtimes_dir / "antigravity-cli"), npm_calls[-1])
            self.assertTrue((paths.bin_dir / "agy").is_file())
            self.assertTrue((paths.state_dir / "wired-skills.json").is_file())

            rm_res = backend.remove("antigravity:cli")
            self.assertTrue(rm_res.ok)
            self.assertFalse((paths.runtimes_dir / "antigravity-cli").exists())
            self.assertFalse((paths.bin_dir / "agy").exists())

            # Path-traversal tarball member MUST be rejected.
            evil_tar = root / "evil.tgz"
            with tarfile.open(evil_tar, "w:gz") as tar:
                bad_info = tarfile.TarInfo("../escape.txt")
                bad_info.size = 4
                tar.addfile(bad_info, io.BytesIO(b"evil"))
            with self.assertRaises(backend_mod.StoreError):
                backend_mod.safe_extract_tarball(evil_tar, root / "extract-dest")

    def test_cleanup_stale_downloads_and_failed_runtime_cleanup(self) -> None:
        with tempfile.TemporaryDirectory(prefix="kanso-cleanup-") as tmp:
            root = Path(tmp)
            paths = _make_paths(root)
            old_ts = 1_000_000.0

            # Seed stale artifacts across OpenClaw, .part, Whisper blobs, and staging/backup dirs.
            oc_stale = paths.home / ".local/share/kanso/openclaw/.install-deadbeef"
            oc_stale.mkdir(parents=True)
            (oc_stale / "partial.tgz").write_bytes(b"old")
            part_stale = paths.models_dir / ".kanso-dl-old.part"
            part_stale.parent.mkdir(parents=True, exist_ok=True)
            part_stale.write_bytes(b"old")
            os.utime(part_stale, (old_ts, old_ts))
            part_fresh = paths.models_dir / ".kanso-dl-fresh.part"
            part_fresh.write_bytes(b"live")
            blob_stale = paths.speech_models_dir / "repo/blobs/abc.incomplete"
            blob_stale.parent.mkdir(parents=True, exist_ok=True)
            blob_stale.write_bytes(b"old")
            os.utime(blob_stale, (old_ts, old_ts))
            swap_stale = paths.home / ".local/share/.Antigravity-x64.staging-1234"
            swap_stale.mkdir(parents=True)
            os.utime(swap_stale, (old_ts, old_ts))

            def _failing_runner(argv, timeout=300):
                # Simulate npm creating partial node_modules before failing.
                if argv[0] == "npm" and "--prefix" in argv:
                    prefix = Path(argv[argv.index("--prefix") + 1])
                    (prefix / "node_modules").mkdir(parents=True, exist_ok=True)
                return subprocess.CompletedProcess(list(argv), 1, stdout="", stderr="network error")

            backend = backend_mod.KansoStoreBackend(
                paths=paths,
                runner=_failing_runner,
                which=lambda n: f"/usr/bin/{n}" if n == "npm" else None,
            )
            removed = backend.cleanup_stale_downloads(max_age_seconds=3600.0)
            self.assertGreaterEqual(removed, 4)
            self.assertFalse(oc_stale.exists())
            self.assertFalse(part_stale.exists())
            self.assertTrue(part_fresh.exists(), "Fresh in-flight .part files must not be removed")
            self.assertFalse(blob_stale.exists())
            self.assertFalse(swap_stale.exists())

            # Failed fresh npm runtime install removes partial install_dir cleanly.
            with self.assertRaises(backend_mod.StoreError):
                backend.install("antigravity:cli")
            self.assertFalse((paths.runtimes_dir / "antigravity-cli").exists())

            # Existing receipt-backed runtime is preserved if an update fails.
            existing = paths.runtimes_dir / "antigravity-cli"
            existing.mkdir(parents=True)
            (existing / "receipt.json").write_text('{"schema_version": 1}', encoding="utf-8")
            with self.assertRaises(backend_mod.StoreError):
                backend.install("antigravity:cli")
            self.assertTrue((existing / "receipt.json").is_file())

    def test_split_official_vs_community_aur_honest_errors_and_interactive_detection(self) -> None:
        with tempfile.TemporaryDirectory(prefix="kanso-updates-") as tmp:
            root = Path(tmp)
            mounts = root / "mounts"
            mounts.write_text("/dev/nvme0n1p2 / btrfs rw,relatime,compress=zstd 0 0\n", encoding="utf-8")
            snapper_cfg = root / "snapper-root"
            snapper_cfg.write_text("SUBVOLUME=/\n", encoding="utf-8")

            calls: list[list[str]] = []
            launched: list[list[str]] = []

            def _runner(argv, timeout=300):
                calls.append(list(argv))
                if argv[0] == "checkupdates":
                    out = (
                        "mesa 24.3.0-1 -> 24.3.1-1\n"
                        "kanso-shell 0.1.0-1 -> 0.1.1-1\n"
                        "linux 6.12.1-1 -> 6.12.2-1\n"
                        "kanso-settings 0.1.0-1 -> 0.1.1-1\n"
                    )
                    return subprocess.CompletedProcess(list(argv), 0, stdout=out, stderr="")
                if argv[0] == "pacman" and argv[1] == "-Su":
                    return subprocess.CompletedProcess(list(argv), 0, stdout="https://mirror/pkg.zst\n", stderr="")
                if argv[0] == "yay" and argv[1] == "-Qua":
                    return subprocess.CompletedProcess(
                        list(argv), 0, stdout="zen-browser-bin 1.0-1 -> 1.1-1\n", stderr=""
                    )
                if argv[0] == "yay" and argv[1] == "-Suap":
                    return subprocess.CompletedProcess(list(argv), 0, stdout="", stderr="")
                if argv[0] == "pkexec":
                    return subprocess.CompletedProcess(list(argv), 0, stdout=json.dumps({"ok": True}), stderr="")
                return subprocess.CompletedProcess(list(argv), 0, stdout="updated", stderr="")

            backend = backend_mod.KansoStoreBackend(
                paths=_make_paths(root),
                runner=_runner,
                which=lambda n: f"/usr/bin/{n}" if n in ("checkupdates", "yay", "snapper", "pkexec", "pacman", "kitty") else None,
                launcher=lambda argv, _cwd: launched.append(list(argv)),
                mounts_path=mounts,
                snapper_root_config=snapper_cfg,
            )

            # Official update check NEVER calls yay and places Kanso OS packages first (sorted).
            off = backend.check_official_updates()
            self.assertEqual([u.package for u in off.kanso_updates], ["kanso-settings", "kanso-shell"])
            self.assertEqual([u.package for u in off.system_updates], ["linux", "mesa"])
            self.assertTrue(off.btrfs_safety.is_btrfs_root)
            self.assertTrue(off.btrfs_safety.ready)
            self.assertEqual(calls[0], ["checkupdates", "--nocolor"])
            self.assertEqual(backend_mod.format_size_progress(50 * 1024 * 1024, 100 * 1024 * 1024), "50.0 MB / 100 MB")
            self.assertEqual(backend_mod._parse_size_to_bytes("142.5 MiB"), int(round(142.5 * 1024 * 1024)))

            # Community AUR check without opt-in does NOT invoke yay.
            calls.clear()
            aur_disabled = backend.check_community_aur_updates(opt_in=False)
            self.assertFalse(aur_disabled.opt_in_enabled)
            self.assertEqual(aur_disabled.aur_updates, [])
            self.assertEqual(calls, [])

            # Community AUR check WITH opt-in runs yay -Qua separately.
            aur_enabled = backend.check_community_aur_updates(opt_in=True)
            self.assertTrue(aur_enabled.opt_in_enabled)
            self.assertEqual([u.package for u in aur_enabled.aur_updates], ["zen-browser-bin"])
            self.assertEqual(calls, [["yay", "-Qua", "--color", "never"]])

            # Honest AUR check: if yay fails (exit 1 with stderr, or network error), report error (NEVER "up to date").
            failing_backend = backend_mod.KansoStoreBackend(
                paths=_make_paths(root),
                runner=lambda argv, timeout=300: subprocess.CompletedProcess(
                    list(argv), 1, stdout="", stderr=" -> request failed: AUR RPC unreachable\n"
                ),
                which=lambda n: f"/usr/bin/{n}" if n == "yay" else None,
            )
            aur_err = failing_backend.check_community_aur_updates(opt_in=True)
            self.assertTrue(aur_err.error)
            self.assertIn("AUR RPC unreachable", aur_err.error)

            # Honest AUR check when neither yay nor paru is installed.
            no_helper_backend = backend_mod.KansoStoreBackend(
                paths=_make_paths(root),
                which=lambda _n: None,
            )
            aur_missing = no_helper_backend.check_community_aur_updates(opt_in=True)
            self.assertIn("No Community AUR helper", aur_missing.error)

            # Applying Official updates runs dry-run check then pkexec helper update-official --snapshot.
            calls.clear()
            off_apply = backend.apply_official_updates(with_snapshot=True)
            self.assertTrue(off_apply.ok)
            self.assertEqual(calls[-1][0], "pkexec")
            self.assertIn("update-official", calls[-1])
            self.assertIn("--snapshot", calls[-1])

            # Interactive conflict/replacement detection catches pacman conflicts & hands off to terminal.
            conflict_backend = backend_mod.KansoStoreBackend(
                paths=_make_paths(root),
                runner=lambda argv, timeout=300: subprocess.CompletedProcess(
                    list(argv),
                    1,
                    stdout=":: Replace pkg-old with extra/pkg-new? [Y/n]\n",
                    stderr="error: unresolvable package conflicts detected\n",
                ),
                which=lambda n: f"/usr/bin/{n}" if n in ("pacman", "kitty", "yay") else None,
                launcher=lambda argv, _cwd: launched.append(list(argv)),
            )
            check = conflict_backend.check_interactive_update_needed("official_pacman")
            self.assertTrue(check.needs_interactive)
            self.assertTrue(check.reasons)

            blocked = conflict_backend.apply_official_updates(with_snapshot=True)
            self.assertFalse(blocked.ok)
            self.assertTrue(blocked.details.get("needs_interactive"))

            term_res = conflict_backend.open_interactive_update_terminal("official_pacman")
            self.assertTrue(term_res.ok)
            self.assertEqual(launched[-1][-3:], ["sudo", "pacman", "-Syu"])

            aur_term = conflict_backend.open_interactive_update_terminal("community_aur")
            self.assertTrue(aur_term.ok)
            self.assertEqual(launched[-1][-2:], ["yay", "-Sua"])

    def test_manifest_download_specs_launch_and_symlink_safety(self) -> None:
        with tempfile.TemporaryDirectory(prefix="kanso-safety-") as tmp:
            root = Path(tmp)
            paths = _make_paths(root)
            launched: list[list[str]] = []
            backend = backend_mod.KansoStoreBackend(
                paths=paths,
                which=lambda n: f"/usr/bin/{n}" if n == "gtk-launch" else None,
                launcher=lambda argv, _cwd: launched.append(list(argv)),
            )

            # Kokoro & Phonon download specs inherit exact pinned SHA-256 checksums from manifests.
            for model_id in ("kokoro-82m-tts", "phonon-31m-tts"):
                entry = backend.resolve_target(model_id)
                specs = backend.build_model_download_specs(entry)
                self.assertGreaterEqual(len(specs), 4)
                for spec in specs:
                    self.assertTrue(spec.url.startswith("https://huggingface.co/"))
                    self.assertIsNotNone(spec.sha256)
                    self.assertEqual(len(spec.sha256 or ""), 64)

            # Independent app launch uses literal argv arrays for desktop and CLI slots.
            backend.launch("antigravity:desktop")
            self.assertEqual(launched[-1], ["gtk-launch", "antigravity.desktop"])
            backend.launch("antigravity:cli")
            self.assertEqual(launched[-1][-2:], ["--", "agy"])
            backend.launch("obs-studio")
            self.assertEqual(launched[-1], ["gtk-launch", "com.obsproject.Studio.desktop"])

            # wire_agent_skills refuses a symlinked ~/.agents/skills directory.
            paths.skills_dir.parent.mkdir(parents=True, exist_ok=True)
            decoy = root / "decoy"
            decoy.mkdir()
            paths.skills_dir.symlink_to(decoy)
            with self.assertRaises(backend_mod.StoreError):
                backend.wire_agent_skills()

    def test_aur_parser_handles_yay_age_tags_unicode_arrows_and_user_desktop_detection(self) -> None:
        with tempfile.TemporaryDirectory(prefix="kanso-yay-detect-") as tmp:
            root = Path(tmp)
            paths = _make_paths(root)

            # Simulate user-space manually installed Antigravity & ChatGPT desktop apps.
            ag_bin = paths.home / ".local" / "share" / "Antigravity-x64" / "antigravity"
            ag_bin.parent.mkdir(parents=True, exist_ok=True)
            ag_bin.write_text("#!/bin/sh\n", encoding="utf-8")
            apps_dir = paths.home / ".local" / "share" / "applications"
            apps_dir.mkdir(parents=True, exist_ok=True)
            (apps_dir / "antigravity.desktop").write_text(
                f'[Desktop Entry]\nName=Antigravity\nExec="{ag_bin}" %F\n', encoding="utf-8"
            )
            cg_bin = paths.home / ".local" / "share" / "chatgpt" / "ChatGPT"
            cg_bin.parent.mkdir(parents=True, exist_ok=True)
            cg_bin.write_text("#!/bin/sh\n", encoding="utf-8")
            (apps_dir / "chatgpt.desktop").write_text(
                f'[Desktop Entry]\nName=ChatGPT\nExec="{cg_bin}" %U\n', encoding="utf-8"
            )

            yay_output = (
                "\x1b[1mzen-browser-bin\x1b[0m 1.24.3b-1 -> 1.25b-1 [2d20h]\n"
                "oh-my-posh 33.4.0-1 → 33.4.1-1 [1d15h]\n"
                "focus-bin 0.3.8-1 -> 0.3.9-1 [4d2h]\n"
                "google-chrome 158.0.8127.88-1 -> 158.0.8127.107-1 [19h41m]\n"
            )

            def _runner(argv, timeout=300):
                if argv[0] == "pacman" and argv[1] == "-Qq":
                    return subprocess.CompletedProcess(list(argv), 0, stdout="firefox\n", stderr="")
                if argv[0] == "yay" and argv[1] == "-Qua":
                    return subprocess.CompletedProcess(list(argv), 0, stdout=yay_output, stderr="")
                return subprocess.CompletedProcess(list(argv), 0, stdout="", stderr="")

            launched: list[list[str]] = []
            backend = backend_mod.KansoStoreBackend(
                paths=paths,
                runner=_runner,
                which=lambda n: f"/usr/bin/{n}" if n in ("pacman", "yay", "gtk-launch") else None,
                launcher=lambda argv, _cwd: launched.append(list(argv)),
            )

            # yay -Qua with trailing [age] tags and Unicode arrows parses cleanly with zero error.
            aur_snap = backend.check_community_aur_updates(opt_in=True)
            self.assertEqual(aur_snap.error, "")
            self.assertEqual(aur_snap.total_count, 4)
            by_pkg = {u.package: (u.old_version, u.new_version) for u in aur_snap.aur_updates}
            self.assertEqual(by_pkg["zen-browser-bin"], ("1.24.3b-1", "1.25b-1"))
            self.assertEqual(by_pkg["oh-my-posh"], ("33.4.0-1", "33.4.1-1"))
            self.assertEqual(by_pkg["google-chrome"], ("158.0.8127.88-1", "158.0.8127.107-1"))

            # User-space Antigravity & ChatGPT desktop installs are detected even when absent from pacman -Qq.
            harnesses = {h["id"]: h for h in backend.list_harnesses()}
            self.assertTrue(harnesses["antigravity"]["slots"]["desktop"]["installed"])
            self.assertTrue(harnesses["openai"]["slots"]["desktop"]["installed"])
            self.assertFalse(harnesses["claude"]["slots"]["desktop"]["installed"])

            # Launching ChatGPT Desktop uses the verified chatgpt.desktop entry.
            backend.launch("openai:desktop")
            self.assertEqual(launched[-1], ["gtk-launch", "chatgpt.desktop"])

    def test_upstream_antigravity_install_version_detection_and_remove(self) -> None:
        with tempfile.TemporaryDirectory(prefix="kanso-upstream-") as tmp:
            root = Path(tmp)
            paths = _make_paths(root)

            # Build an in-memory Antigravity.tar.gz containing Antigravity-x64/antigravity.
            tar_buf = io.BytesIO()
            with tarfile.open(fileobj=tar_buf, mode="w:gz") as tf:
                payload = b"#!/bin/sh\necho antigravity\n"
                info = tarfile.TarInfo("Antigravity-x64/antigravity")
                info.size = len(payload)
                info.mode = 0o755
                tf.addfile(info, io.BytesIO(payload))
            tar_bytes = tar_buf.getvalue()

            manifest_v1 = (
                "version: 2.37.0\n"
                "files:\n"
                "  - url: https://storage.googleapis.com/antigravity-public/antigravity-hub/2.37.0-111/linux-x64/Antigravity.AppImage\n"
            ).encode("utf-8")
            manifest_v2 = (
                "version: 2.38.0\n"
                "files:\n"
                "  - url: https://storage.googleapis.com/antigravity-public/antigravity-hub/2.38.0-222/linux-x64/Antigravity.AppImage\n"
            ).encode("utf-8")
            current_manifest = {"data": manifest_v1}
            manifest_url = "https://antigravity-hub-auto-updater-974169037036.us-central1.run.app/manifest/latest-x64-linux.yml"
            tar_url_v1 = "https://storage.googleapis.com/antigravity-public/antigravity-hub/2.37.0-111/linux-x64/Antigravity.tar.gz"

            def _opener(url: str) -> _ChunkedResponse:
                if url == manifest_url:
                    return _ChunkedResponse(current_manifest["data"], chunk_cap=1024)
                if url == tar_url_v1:
                    return _ChunkedResponse(tar_bytes, chunk_cap=256)
                raise AssertionError(f"Unexpected URL: {url}")

            backend = backend_mod.KansoStoreBackend(paths=paths, opener=_opener, which=lambda _: None)

            # Not installed yet -> zero upstream updates reported.
            self.assertEqual(backend.check_upstream_updates(), [])

            # Direct upstream install extracts to ~/.local/share/Antigravity-x64, writes .desktop + receipt.
            res = backend.install("antigravity:desktop")
            self.assertTrue(res.ok)
            self.assertEqual(res.details["version"], "2.37.0")
            self.assertTrue((paths.home / ".local/share/Antigravity-x64/antigravity").is_file())
            self.assertTrue((paths.home / ".local/share/applications/antigravity.desktop").is_file())

            # Up-to-date (2.37.0 == 2.37.0) -> MUST return empty list (no Update button shown!).
            self.assertEqual(backend.check_upstream_updates(), [])

            # Upstream publishes 2.38.0 -> update detected!
            current_manifest["data"] = manifest_v2
            ups = backend.check_upstream_updates()
            self.assertEqual(len(ups), 1)
            self.assertEqual(ups[0].target_id, "antigravity:desktop")
            self.assertEqual((ups[0].old_version, ups[0].new_version), ("2.37.0", "2.38.0"))

            # Clean removal deletes install dir and desktop file.
            rm = backend.remove("antigravity:desktop")
            self.assertTrue(rm.ok)
            self.assertFalse((paths.home / ".local/share/Antigravity-x64").exists())
            self.assertFalse((paths.home / ".local/share/applications/antigravity.desktop").exists())

    def test_upstream_antigravity_supports_renamed_antigravity_app_executable(self) -> None:
        with tempfile.TemporaryDirectory(prefix="kanso-upstream-243-") as tmp:
            root = Path(tmp)
            paths = _make_paths(root)

            tar_buf = io.BytesIO()
            with tarfile.open(fileobj=tar_buf, mode="w:gz") as tf:
                payload = b"#!/bin/sh\necho antigravity-app\n"
                info = tarfile.TarInfo("Antigravity-x64/antigravity-app")
                info.size = len(payload)
                info.mode = 0o755
                tf.addfile(info, io.BytesIO(payload))
            tar_bytes = tar_buf.getvalue()

            manifest = (
                "version: 2.43.0\n"
                "files:\n"
                "  - url: https://storage.googleapis.com/antigravity-public/antigravity-hub/2.43.0-5263520/linux-x64/Antigravity.AppImage\n"
            ).encode("utf-8")
            manifest_url = "https://antigravity-hub-auto-updater-974169037036.us-central1.run.app/manifest/latest-x64-linux.yml"
            tar_url = "https://storage.googleapis.com/antigravity-public/antigravity-hub/2.43.0-5263520/linux-x64/Antigravity.tar.gz"

            def _opener(url: str) -> _ChunkedResponse:
                if url == manifest_url:
                    return _ChunkedResponse(manifest, chunk_cap=1024)
                if url == tar_url:
                    return _ChunkedResponse(tar_bytes, chunk_cap=256)
                raise AssertionError(f"Unexpected URL: {url}")

            backend = backend_mod.KansoStoreBackend(paths=paths, opener=_opener, which=lambda _: None)
            res = backend.install("antigravity:desktop")
            self.assertTrue(res.ok)
            exe = paths.home / ".local/share/Antigravity-x64/antigravity-app"
            self.assertTrue(exe.is_file())
            self.assertTrue(bool(exe.stat().st_mode & stat.S_IXUSR))
            desktop_text = (paths.home / ".local/share/applications/antigravity.desktop").read_text(encoding="utf-8")
            self.assertIn(f'Exec="{exe}" %F', desktop_text)
            receipt = json.loads((paths.home / ".local/share/Antigravity-x64/receipt.json").read_text(encoding="utf-8"))
            self.assertEqual(receipt["executable"], "antigravity-app")

    def test_running_detection_and_graceful_restart_uses_sigterm_only(self) -> None:
        with tempfile.TemporaryDirectory(prefix="kanso-restart-") as tmp:
            root = Path(tmp)
            paths = _make_paths(root)
            install_dir = paths.home / ".local/share/Antigravity-x64"
            install_dir.mkdir(parents=True, exist_ok=True)
            backup_dir = paths.home / ".local/share/.Antigravity-x64.backup-deadbeef"
            fake_proc = root / "proc"
            (fake_proc / "999991").mkdir(parents=True)
            (fake_proc / "999991" / "exe").symlink_to(backup_dir / "antigravity")

            launched: list[list[str]] = []
            signals: list[tuple[int, int]] = []
            backend = backend_mod.KansoStoreBackend(
                paths=paths,
                which=lambda n: f"/usr/bin/{n}" if n == "gtk-launch" else None,
                launcher=lambda argv, _cwd: launched.append(list(argv)),
            )

            # Detects unlinked backup inode (the real Antigravity atomic-swap case!).
            self.assertTrue(backend.is_target_running("antigravity:desktop", proc_root=fake_proc))
            self.assertEqual(
                backend.find_running_pids_for_dir(install_dir, proc_root=fake_proc),
                [999991],
            )

            # Graceful restart sends SIGTERM (never SIGKILL) and does NOT relaunch if still running.
            import signal as sig_mod
            res_busy = backend.graceful_restart_target(
                "antigravity:desktop",
                wait_seconds=0.05,
                proc_root=fake_proc,
                killer=lambda pid, sig: signals.append((pid, sig)),
            )
            self.assertFalse(res_busy.ok)
            self.assertTrue(res_busy.details.get("still_running"))
            self.assertEqual(signals, [(999991, sig_mod.SIGTERM)])
            self.assertEqual(launched, [])

            # Once exited, relaunches cleanly.
            (fake_proc / "999991" / "exe").unlink()
            res_ok = backend.graceful_restart_target(
                "antigravity:desktop",
                wait_seconds=0.05,
                proc_root=fake_proc,
                killer=lambda pid, sig: signals.append((pid, sig)),
            )
            self.assertTrue(res_ok.ok)
            self.assertEqual(launched, [["gtk-launch", "antigravity.desktop"]])


class TestKansoCliAndPackagingAssets(unittest.TestCase):
    def test_cli_subcommands_list_install_remove_update_and_store(self) -> None:
        with tempfile.TemporaryDirectory(prefix="kanso-cli-") as tmp:
            root = Path(tmp)
            calls: list[list[str]] = []

            def _runner(argv, timeout=300):
                calls.append(list(argv))
                if argv[0] == "pacman" and argv[1] == "-Qq":
                    return subprocess.CompletedProcess(list(argv), 0, stdout="firefox\n", stderr="")
                if argv[0] == "checkupdates":
                    return subprocess.CompletedProcess(
                        list(argv), 0, stdout="kanso-shell 0.1.0-1 -> 0.1.2-1\n", stderr=""
                    )
                if argv[0] == "yay" and argv[1] == "-Qua":
                    return subprocess.CompletedProcess(
                        list(argv), 0, stdout="zen-browser-bin 1.0-1 -> 1.1-1\n", stderr=""
                    )
                if argv[0] == "pkexec":
                    return subprocess.CompletedProcess(list(argv), 0, stdout=json.dumps({"ok": True}), stderr="")
                return subprocess.CompletedProcess(list(argv), 0, stdout="ok", stderr="")

            backend = backend_mod.KansoStoreBackend(
                paths=_make_paths(root),
                runner=_runner,
                which=lambda n: f"/usr/bin/{n}" if n in ("pacman", "checkupdates", "yay", "pkexec") else None,
            )

            # kanso list --json
            out = io.StringIO()
            with redirect_stdout(out):
                rc = kanso_cli.main(["list", "--json"], backend=backend)
            self.assertEqual(rc, 0)
            listed = json.loads(out.getvalue())
            self.assertEqual(len(listed["agent_harnesses"]), 5)
            self.assertEqual(len(listed["items"]), len(kanso_catalog.load_catalog()["items"]))
            self.assertGreaterEqual(len(listed["items"]), 40)

            # kanso install firefox (official)
            out = io.StringIO()
            with redirect_stdout(out):
                rc = kanso_cli.main(["install", "firefox", "--json"], backend=backend)
            self.assertEqual(rc, 0)
            self.assertTrue(json.loads(out.getvalue())["ok"])

            # kanso install zen-browser requires --aur
            out = io.StringIO()
            err = io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                rc = kanso_cli.main(["install", "zen-browser"], backend=backend)
            self.assertEqual(rc, 2)
            self.assertIn(backend_mod.COMMUNITY_AUR_HONESTY_BANNER, err.getvalue())

            out = io.StringIO()
            with redirect_stdout(out):
                rc = kanso_cli.main(["install", "zen-browser", "--aur", "--json"], backend=backend)
            self.assertEqual(rc, 0)
            self.assertEqual(calls[-1], ["yay", "-S", "--needed", "--", "zen-browser-bin"])

            # kanso remove firefox
            out = io.StringIO()
            with redirect_stdout(out):
                rc = kanso_cli.main(["remove", "firefox", "--json"], backend=backend)
            self.assertEqual(rc, 0)
            self.assertTrue(json.loads(out.getvalue())["ok"])

            # kanso update --check (Official only — never AUR; also fetches rootless pacman -Si size)
            calls.clear()
            out = io.StringIO()
            with redirect_stdout(out):
                rc = kanso_cli.main(["update", "--check"], backend=backend)
            self.assertEqual(rc, 0)
            self.assertIn("Kanso OS packages: 1", out.getvalue())
            self.assertEqual(calls[0], ["checkupdates", "--nocolor"])
            self.assertFalse(any(c[0] in ("yay", "paru") for c in calls))

            # kanso update --aur --check (Explicitly separate with honesty notice)
            calls.clear()
            out = io.StringIO()
            with redirect_stdout(out):
                rc = kanso_cli.main(["update", "--aur", "--check"], backend=backend)
            self.assertEqual(rc, 0)
            self.assertIn(backend_mod.COMMUNITY_AUR_HONESTY_BANNER, out.getvalue())
            self.assertIn("zen-browser-bin", out.getvalue())
            self.assertEqual(calls, [["yay", "-Qua", "--color", "never"]])

            # kanso store --view models launches GUI
            launched_views: list[str | None] = []
            rc = kanso_cli.main(
                ["store", "--view", "models"],
                backend=backend,
                store_launcher=lambda v: (launched_views.append(v), 0)[1],
            )
            self.assertEqual(rc, 0)
            self.assertEqual(launched_views, ["models"])

    def test_wrappers_icons_and_desktop_entry_hygiene(self) -> None:
        for rel in ("configs/kanso/.local/bin/kanso", "configs/kanso/.local/bin/kanso-store"):
            path = REPO_ROOT / rel
            self.assertTrue(path.is_file(), f"Missing {rel}")
            self.assertTrue(bool(path.stat().st_mode & stat.S_IXUSR), f"{rel} must be executable")
            check = subprocess.run(["bash", "-n", str(path)], capture_output=True, text=True, check=False)
            self.assertEqual(check.returncode, 0, check.stderr)

        # UI icons map cleanly to standard Adwaita symbolic names (no custom fallback SVGs).
        for ui_key in ("cancel", "trash", "refresh", "more", "search", "model-stt", "model-tts"):
            self.assertTrue(kanso_store.UI_SYMBOLIC_ICONS.get(ui_key, "").endswith("-symbolic"), ui_key)

        desktop = REPO_ROOT / "configs/kanso/.local/share/applications/org.kanso_os.Store.desktop"
        self.assertTrue(desktop.is_file())
        text = desktop.read_text(encoding="utf-8")
        self.assertIn("Name=Kanso Store", text)
        self.assertIn("Exec=kanso-store", text)
        self.assertIn("StartupWMClass=org.kanso_os.Store", text)
        self.assertNotIn("settings", text.lower())
        self.assertNotIn("zen-desktop", text.lower())
        self.assertNotIn("zen-dotfiles", text.lower())

        # End-to-end subprocess check for Polkit helper CLI and kanso wrapper.
        helper_bad = subprocess.run(
            [sys.executable, str(REPO_ROOT / "scripts/system/kanso_pkg_helper.py"), "--json", "install", "evil-pkg"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(helper_bad.returncode, 2)
        self.assertFalse(json.loads(helper_bad.stdout)["ok"])

        # The wrapper prefers the installed source symlink on a live desktop;
        # pin it to this checkout so the test exercises the code under test.
        wrapper_list = subprocess.run(
            [str(REPO_ROOT / "configs/kanso/.local/bin/kanso"), "list", "--harnesses", "--json"],
            capture_output=True,
            text=True,
            check=False,
            env={**os.environ, "KANSO_SOURCE_ROOT": str(REPO_ROOT)},
        )
        self.assertEqual(wrapper_list.returncode, 0, wrapper_list.stderr)
        self.assertEqual(len(json.loads(wrapper_list.stdout)["agent_harnesses"]), 5)


class TestManagedOpenClawStoreSlot(unittest.TestCase):
    """OpenClaw is the last AI & Agents entry, backed by the pinned installer."""

    def _backend(self, root: Path, **kwargs) -> backend_mod.KansoStoreBackend:
        def _runner(argv, **_kw):
            return subprocess.CompletedProcess(list(argv), 0, stdout="", stderr="")

        kwargs.setdefault("runner", _runner)
        kwargs.setdefault("which", lambda name: None)
        return backend_mod.KansoStoreBackend(paths=_make_paths(root), **kwargs)

    def _write_receipt_fixture(self, root: Path, version: str = "2099.1.1") -> Path:
        home = root / "home"
        install_dir = home / ".local/share/kanso/openclaw"
        entry = install_dir / version / "node_modules/openclaw/openclaw.mjs"
        entry.parent.mkdir(parents=True, exist_ok=True)
        entry.write_text("// fixture\n", encoding="utf-8")
        (install_dir / "receipt.json").write_text(
            json.dumps({
                "schema": 1,
                "version": version,
                "tag": f"v{version}",
                "revision": "",
                "source": "https://github.com/openclaw/openclaw",
                "license": "MIT",
                "archive_sha256": "a" * 64,
                "files": {},
            }),
            encoding="utf-8",
        )
        return install_dir

    def test_openclaw_is_last_and_detected_via_receipt(self) -> None:
        import openclaw_runtime  # noqa: F401  (managed slot shares its installer)

        with tempfile.TemporaryDirectory(prefix="kanso-openclaw-") as tmp:
            root = Path(tmp)
            backend = self._backend(root)
            listed = backend.list_harnesses(installed_pkgs=set())
            self.assertEqual(listed[-1]["id"], "openclaw")
            self.assertFalse(listed[-1]["slots"]["cli"]["installed"])
            self.assertFalse(listed[-1]["slots"]["desktop"]["installed"])

            self._write_receipt_fixture(root)
            listed = backend.list_harnesses(installed_pkgs=set())
            slot = listed[-1]["slots"]["cli"]
            self.assertTrue(slot["installed"])
            self.assertTrue(slot["verified"])
            self.assertEqual(slot["installed_version"], "2099.1.1")
            self.assertTrue(listed[-1]["slots"]["desktop"]["installed"])

    def test_install_slot_delegates_to_pinned_installer(self) -> None:
        import openclaw_install
        import openclaw_runtime

        with tempfile.TemporaryDirectory(prefix="kanso-openclaw-") as tmp:
            root = Path(tmp)
            backend = self._backend(root)
            with (
                patch.object(openclaw_install, "install", return_value={"version": "2026.11.6", "result": "installed"}) as install_mock,
                patch.object(openclaw_runtime, "ensure_user_service"),
                patch.object(openclaw_runtime, "sync_config"),
                patch.object(openclaw_runtime, "ensure_cautious_exec_policy"),
                patch.object(backend, "_openclaw_registry_latest", side_effect=backend_mod.StoreError("offline")),
            ):
                result = backend.install("openclaw:cli")
            self.assertTrue(result.ok)
            self.assertIn("2026.11.6", result.message)
            install_mock.assert_called_once()
            self.assertIsNone(install_mock.call_args.kwargs["pin"])
            expected_root = root / "home/.local/share/kanso/openclaw"
            self.assertEqual(install_mock.call_args.kwargs["root"], expected_root)

    def test_remove_slot_stops_gateway_and_removes_runtime(self) -> None:
        import openclaw_install
        import openclaw_runtime

        with tempfile.TemporaryDirectory(prefix="kanso-openclaw-") as tmp:
            root = Path(tmp)
            self._write_receipt_fixture(root)
            backend = self._backend(root)
            with (
                patch.object(openclaw_runtime, "stop_gateway") as stop_mock,
                patch.object(openclaw_runtime, "remove_user_desktop_entry"),
                patch.object(
                    openclaw_install, "remove",
                    return_value={"result": "removed", "version": "2099.1.1", "legacy_removed": []},
                ) as remove_mock,
            ):
                result = backend.remove("openclaw:desktop")
            self.assertTrue(result.ok)
            stop_mock.assert_called_once_with(ignore_missing=True)
            remove_mock.assert_called_once()

    def test_update_check_offers_newer_registry_release(self) -> None:
        with tempfile.TemporaryDirectory(prefix="kanso-openclaw-") as tmp:
            root = Path(tmp)
            self._write_receipt_fixture(root, version="2026.11.6")
            payload = json.dumps({
                "version": "2026.12.10",
                "dist": {
                    "tarball": "https://registry.npmjs.org/openclaw/-/openclaw-2026.12.10.tgz",
                    "integrity": "sha512-AAAA",
                },
            }).encode("utf-8")

            def _opener(url):
                # _http_fetch_text does a single read() — serve the full JSON.
                return _ChunkedResponse(payload, chunk_cap=len(payload))

            backend = self._backend(root, opener=_opener)
            updates = backend.check_upstream_updates()
            openclaw_updates = [u for u in updates if u.target_id == "openclaw:desktop"]
            self.assertEqual(len(openclaw_updates), 1)
            self.assertEqual(openclaw_updates[0].old_version, "2026.11.6")
            self.assertEqual(openclaw_updates[0].new_version, "2026.12.10")

    def test_registry_tarball_download_verifies_sha512_integrity(self) -> None:
        import base64

        payload = b"fixture-openclaw-tarball"
        integrity = "sha512-" + base64.b64encode(hashlib.sha512(payload).digest()).decode("ascii")
        with tempfile.TemporaryDirectory(prefix="kanso-openclaw-") as tmp:
            root = Path(tmp)
            dest = root / "openclaw.tgz"
            backend = self._backend(root, opener=lambda url: _ChunkedResponse(payload, chunk_cap=4))
            sha256, size = backend._openclaw_download_verified("https://example.invalid/openclaw.tgz", integrity, dest)
            self.assertEqual(sha256, hashlib.sha256(payload).hexdigest())
            self.assertEqual(size, len(payload))
            with self.assertRaises(backend_mod.StoreError):
                backend._openclaw_download_verified(
                    "https://example.invalid/openclaw.tgz", "sha512-" + ("A" * 88), dest
                )

    def test_registry_download_emits_progress_and_cancels_cleanly(self) -> None:
        import base64

        payload = b"x" * 1024
        integrity = "sha512-" + base64.b64encode(hashlib.sha512(payload).digest()).decode("ascii")
        with tempfile.TemporaryDirectory(prefix="kanso-openclaw-cancel-") as tmp:
            root = Path(tmp)
            dest = root / "openclaw.tgz"
            backend = self._backend(root, opener=lambda url: _ChunkedResponse(payload, chunk_cap=128))
            events: list[backend_mod.DownloadProgress] = []
            cancel_ev = threading.Event()

            def _on_prog(prog: backend_mod.DownloadProgress) -> None:
                events.append(prog)
                if len(events) >= 2:
                    cancel_ev.set()

            with self.assertRaises(backend_mod.DownloadCancelledError):
                backend._openclaw_download_verified(
                    "https://example.invalid/openclaw.tgz",
                    integrity,
                    dest,
                    progress_cb=_on_prog,
                    cancel_event=cancel_ev,
                )
            self.assertGreaterEqual(len(events), 2)
            self.assertGreater(events[-1].fraction, 0.0)
            self.assertEqual(events[-1].total_bytes, len(payload))
            self.assertFalse(dest.exists(), "Cancelled OpenClaw download must clean up partial file")

    def test_managed_openclaw_install_respects_cancel_and_reuses_archive(self) -> None:
        import base64
        import openclaw_install
        import openclaw_runtime

        payload = b"openclaw-fixture-tgz" * 32
        integrity = "sha512-" + base64.b64encode(hashlib.sha512(payload).digest()).decode("ascii")
        with tempfile.TemporaryDirectory(prefix="kanso-openclaw-reuse-") as tmp:
            root = Path(tmp)
            backend = self._backend(root, opener=lambda url: _ChunkedResponse(payload, chunk_cap=128))
            latest = {
                "version": "2026.12.99",
                "tarball": "https://registry.npmjs.org/openclaw/-/openclaw-2026.12.99.tgz",
                "integrity": integrity,
            }
            # Pre-set cancel event aborts immediately before touching installer.
            pre_cancel = threading.Event()
            pre_cancel.set()
            with patch.object(openclaw_install, "install") as install_mock:
                with self.assertRaises(backend_mod.DownloadCancelledError):
                    backend.install("openclaw:desktop", cancel_event=pre_cancel)
                install_mock.assert_not_called()

            # Normal install downloads tarball once and passes archive_path + cancel_event through.
            cancel_ev = threading.Event()
            prog_events: list[backend_mod.DownloadProgress] = []
            with (
                patch.object(backend, "_openclaw_registry_latest", return_value=latest),
                patch.object(openclaw_install, "install", return_value={"version": "2026.12.99", "result": "installed"}) as install_mock,
                patch.object(openclaw_install, "write_user_pin"),
                patch.object(openclaw_runtime, "ensure_user_service"),
                patch.object(openclaw_runtime, "sync_config"),
                patch.object(openclaw_runtime, "ensure_cautious_exec_policy"),
            ):
                res = backend.install("openclaw:desktop", progress_cb=prog_events.append, cancel_event=cancel_ev)
            self.assertTrue(res.ok)
            self.assertTrue(any(p.phase == "downloading" and p.total_bytes == len(payload) for p in prog_events))
            self.assertIs(install_mock.call_args.kwargs["cancel_event"], cancel_ev)
            self.assertIsNotNone(install_mock.call_args.kwargs.get("archive_path"))


class TestKansoStoreHeadlessGtk4(unittest.TestCase):
    def test_palette_loading_concentric_css_undershoot_and_valid_gtk4_css(self) -> None:
        from gi.repository import Gtk

        with tempfile.TemporaryDirectory(prefix="kanso-palette-") as tmp:
            root = Path(tmp)
            missing = root / "missing.json"
            self.assertEqual(kanso_store.load_store_palette(missing), kanso_store.SEA_GLASS_FALLBACK_PALETTE)

            custom_path = root / "palette.json"
            light_palette = {
                "bg": "#f4f8f7",
                "surface": "#ffffff",
                "elevated": "#e5efec",
                "fg": "#102529",
                "fg-muted": "#405c5a",
                "primary": "#167a69",
                "red": "#c93c36",
                "yellow": "#9c6b00",
                "green": "#1b7a46",
                "blue": "#2062a8",
            }
            custom_path.write_text(json.dumps(light_palette), encoding="utf-8")
            loaded = kanso_store.load_store_palette(custom_path)
            self.assertEqual(loaded, light_palette)

            for pal in (kanso_store.SEA_GLASS_FALLBACK_PALETTE, light_palette):
                css = kanso_store.build_store_css(pal)
                # Verify concentric radii (zero 999px pill buttons), undershoot removal, flat 4px progress,
                # and muted disabled primary button styling.
                self.assertNotIn("999px", css)
                self.assertIn("scrolledwindow > undershoot.top", css)
                self.assertIn("min-height: 4px;", css)
                self.assertIn("button.btn-primary:disabled", css)

                provider = Gtk.CssProvider()
                errors: list[str] = []
                provider.connect("parsing-error", lambda _p, _s, err: errors.append(err.message))
                provider.load_from_string(css)
                self.assertEqual(errors, [], f"CSS parsing errors: {errors}")

    def test_standalone_store_window_polish_alignment_models_updates_and_deeplinks(self) -> None:
        from gi.repository import Gtk

        self.assertTrue(Gtk.init_check(), "GTK4 headless initialization must succeed")
        self.assertEqual(kanso_store.APP_ID, "org.kanso_os.Store")

        # Confirm Kanso Store has zero coupling to Settings or legacy Zen identifiers.
        store_src = (REPO_ROOT / "scripts" / "kanso_store.py").read_text(encoding="utf-8")
        self.assertNotIn("settings_app", store_src)
        self.assertNotIn("settings_backend", store_src)
        self.assertNotIn("zen-dotfiles", store_src)
        self.assertNotIn("dev.zen_dotfiles", store_src)

        # Verify category ordering: Installed is right next to All.
        self.assertEqual(
            [key for key, _ in kanso_store.CATEGORIES],
            [
                "all",
                "installed",
                "ai",
                "browsers",
                "development",
                "creative",
                "productivity",
                "communication",
                "media",
                "gaming",
                "utilities",
            ],
        )

        with tempfile.TemporaryDirectory(prefix="kanso-gtk-") as tmp:
            root = Path(tmp)
            mounts = root / "mounts"
            mounts.write_text("/dev/vda2 / btrfs rw 0 0\n", encoding="utf-8")
            snapper_cfg = root / "snapper-root"
            snapper_cfg.write_text("SUBVOLUME=/\n", encoding="utf-8")

            def _runner(argv, timeout=300):
                if argv[0] == "pacman" and argv[1] == "-Qq":
                    return subprocess.CompletedProcess(list(argv), 0, stdout="firefox\n", stderr="")
                return subprocess.CompletedProcess(list(argv), 0, stdout="", stderr="")

            paths = _make_paths(root)
            # Simulate user-space Antigravity 2.0 Desktop installed while CLI is not.
            ag_bin = paths.home / ".local" / "share" / "Antigravity-x64" / "antigravity"
            ag_bin.parent.mkdir(parents=True, exist_ok=True)
            ag_bin.write_text("#!/bin/sh\n", encoding="utf-8")

            backend = backend_mod.KansoStoreBackend(
                paths=paths,
                runner=_runner,
                which=lambda n: f"/usr/bin/{n}" if n in ("pacman", "snapper", "checkupdates", "yay") else None,
                mounts_path=mounts,
                snapper_root_config=snapper_cfg,
            )

            win = kanso_store.KansoStoreWindow(
                backend=backend,
                palette_path=root / "nonexistent-palette.json",
                initial_view="apps",
                auto_check_updates=False,
            )
            try:
                # 1. Verify themed crossfade toast transition, fullscreen-safe top bar, and fixed center nav.
                self.assertEqual(
                    win._toast_revealer.get_transition_type(),
                    Gtk.RevealerTransitionType.CROSSFADE,
                )
                self.assertIsNot(win.get_titlebar(), win._header_bar)
                self.assertFalse(win.get_titlebar().get_visible())
                self.assertIsNotNone(win._header_sg)
                self.assertIsInstance(win.updates_widgets["official_prog"]["spinner"], kanso_store._StoreSpinner)

                # 2. Verify all 3 focused views exist and legacy 'harnesses' alias routes to Apps->AI.
                for view_id in ("apps", "models", "updates"):
                    self.assertIsNotNone(win.stack.get_child_by_name(view_id), view_id)
                    win.switch_view(view_id)
                    self.assertEqual(win.stack.get_visible_child_name(), view_id)
                win.switch_view("harnesses")
                self.assertEqual(win.stack.get_visible_child_name(), "apps")
                self.assertEqual(win._active_category, "ai")
                win.select_category("all")

                # 3. AI & Agents grid with OpenClaw last (Ollama excluded) + strictly homogeneous 50/50 CLI|Desktop.
                self.assertEqual(
                    set(win.harness_widgets.keys()),
                    {"antigravity", "claude", "openai", "opencode", "openclaw"},
                )
                self.assertEqual(list(win.harness_widgets.keys())[-1], "openclaw")
                for pid, rec in win.harness_widgets.items():
                    self.assertTrue(rec["slots_bar"].get_homogeneous())
                    cli_w = rec["slots"]["cli"]
                    desk_w = rec["slots"]["desktop"]
                    self.assertIsNot(cli_w["get_btn"], desk_w["get_btn"])
                    self.assertNotIn("gemini", rec["search_text"])

                # Antigravity Desktop is installed while CLI is not — independent visibility!
                desk_slot = win.harness_widgets["antigravity"]["slots"]["desktop"]
                self.assertTrue(desk_slot["open_btn"].get_visible())
                self.assertFalse(desk_slot["get_btn"].get_visible())
                self.assertFalse(desk_slot["update_btn"].get_visible())
                self.assertTrue(win.harness_widgets["antigravity"]["slots"]["cli"]["get_btn"].get_visible())
                # Overflow (...) and conditional Update sit BEFORE Open so Open aligns flush-right with Get.
                self.assertIs(desk_slot["more_btn"].get_next_sibling(), desk_slot["update_btn"])
                self.assertIs(desk_slot["update_btn"].get_next_sibling(), desk_slot["open_btn"])
                ff_rec = win.app_widgets["firefox"]
                self.assertIs(ff_rec["more_btn"].get_next_sibling(), ff_rec["update_btn"])
                self.assertIs(ff_rec["update_btn"].get_next_sibling(), ff_rec["open_btn"])
                self.assertFalse(ff_rec["update_btn"].get_visible())

                # Upstream update detected -> Update button appears on Antigravity Desktop & Updates view; cleared -> hidden!
                win.render_upstream_updates(
                    [
                        backend_mod.UpstreamUpdateEntry(
                            target_id="antigravity:desktop",
                            name="Antigravity 2.0 Desktop",
                            old_version="2.33.0",
                            new_version="2.37.0",
                        )
                    ]
                )
                self.assertTrue(desk_slot["update_btn"].get_visible())
                self.assertTrue(win.updates_widgets["upstream_card"].get_visible())
                # Upstream updates in Updates tab keep aligned progress/cancel controls across re-renders.
                sample_updates = [
                    backend_mod.UpstreamUpdateEntry("antigravity:desktop", "Antigravity 2.0 Desktop", "2.33.0", "2.37.0"),
                    backend_mod.UpstreamUpdateEntry("openclaw:desktop", "OpenClaw Desktop", "2026.11.6", "2026.12.10"),
                ]
                win.render_upstream_updates(sample_updates)
                self.assertIn("openclaw:desktop", win._upstream_rows)
                oc_ev = threading.Event()
                win._cancel_events["openclaw:desktop"] = oc_ev
                win._active_updates["openclaw:desktop"] = {
                    "fraction": 0.42,
                    "downloaded_bytes": int(42 * 1024 * 1024),
                    "total_bytes": int(100 * 1024 * 1024),
                    "status": "Downloading…",
                    "cancelling": False,
                    "name": "OpenClaw Desktop",
                }
                win._sync_upstream_row_state("openclaw:desktop")
                oc_row = win._upstream_rows["openclaw:desktop"]
                self.assertFalse(oc_row["upd_btn"].get_visible())
                self.assertTrue(oc_row["prog"]["box"].get_visible())
                self.assertTrue(oc_row["prog"]["cancel_btn"].get_visible())
                self.assertTrue(oc_row["prog"]["spinner"].is_spinning())
                self.assertEqual(oc_row["prog"]["size_lbl"].get_text(), "42.0 MB / 100 MB")
                self.assertEqual(oc_row["prog"]["pct_lbl"].get_text(), "42%")
                self.assertEqual(oc_row["prog"]["pct_lbl"].get_xalign(), 1.0)

                # Re-rendering when another update finishes MUST preserve active progress & cancel button.
                win.render_upstream_updates([sample_updates[1]])
                oc_row_after = win._upstream_rows["openclaw:desktop"]
                self.assertTrue(oc_row_after["prog"]["box"].get_visible())
                self.assertEqual(oc_row_after["prog"]["pct_lbl"].get_text(), "42%")
                self.assertTrue(oc_row_after["prog"]["spinner"].is_spinning())

                # Clicking cancel immediately sets event, disables cancel button, and shows cancelling feedback.
                win._cancel_download("openclaw:desktop")
                self.assertTrue(oc_ev.is_set())
                self.assertFalse(oc_row_after["prog"]["cancel_btn"].get_sensitive())
                self.assertEqual(oc_row_after["prog"]["cancel_btn"].get_tooltip_text(), "Cancelling…")
                self.assertEqual(oc_row_after["prog"]["pct_lbl"].get_text(), "…")

                # Closing while a download is active hides window and posts a resident progress notification.
                sent_notifs: list[dict[str, object]] = []
                closed_notifs: list[int] = []
                win._cancel_events["openclaw:desktop"] = threading.Event()
                win._active_updates["openclaw:desktop"] = {
                    "fraction": 0.42,
                    "downloaded_bytes": int(42 * 1024 * 1024),
                    "total_bytes": int(100 * 1024 * 1024),
                    "status": "Downloading…",
                    "cancelling": False,
                    "name": "OpenClaw Desktop",
                }
                with (
                    patch.object(
                        win,
                        "_send_desktop_notification",
                        side_effect=lambda **kw: (sent_notifs.append(kw), 77)[1],
                    ),
                    patch.object(win, "_close_desktop_notification", side_effect=closed_notifs.append),
                ):
                    keep_alive = win._on_close_request()
                    self.assertTrue(keep_alive)
                    self.assertTrue(win._background_mode)
                    self.assertFalse(win.get_visible())
                    self.assertEqual(len(sent_notifs), 1)
                    self.assertTrue(sent_notifs[0]["resident"])
                    self.assertEqual(sent_notifs[0]["progress"], 42)
                    self.assertEqual(sent_notifs[0]["body"], "42.0 MB / 100 MB")
                    self.assertEqual(sent_notifs[0]["actions"], ["cancel", "Cancel"])

                    # Clicking Cancel on the notification cancels the matching download.
                    from gi.repository import GLib
                    win._on_notif_action_invoked(None, None, "", "", "", GLib.Variant("(us)", (77, "cancel")))
                    self.assertTrue(win._cancel_events["openclaw:desktop"].is_set())

                    # Resuming the window exits background mode and closes the resident notification.
                    win.resume_from_background()
                    self.assertFalse(win._background_mode)
                    self.assertTrue(win.get_visible())
                    self.assertIn(77, closed_notifs)

                win._cancel_events.pop("openclaw:desktop", None)
                win._active_updates.pop("openclaw:desktop", None)
                win.render_upstream_updates([])
                self.assertFalse(desk_slot["update_btn"].get_visible())
                self.assertFalse(win.updates_widgets["upstream_card"].get_visible())

                # Progress log tail shows up to 3 lines verbatim, and prefixes '…' once 4+ lines arrive.
                self.assertEqual(win._format_log_tail(["a", "b", "c"]), "a\nb\nc")
                self.assertEqual(win._format_log_tail(["a", "b", "c", "d"]), "…\nb\nc\nd")

                # 4. Details dialog sets selectable=False on value labels so app name is never auto-highlighted.
                dlg, val_labels, close_btn = win._build_details_dialog([("Name", "Firefox"), ("Package", "firefox")])
                try:
                    self.assertEqual(len(val_labels), 2)
                    for lbl in val_labels:
                        self.assertFalse(lbl.get_selectable())
                    self.assertIs(dlg.get_default_widget(), close_btn)
                finally:
                    dlg.close()

                # 5. Curated Apps filter works (and OpenClaw/Ollama are absent).
                self.assertNotIn("ollama", win.app_widgets)
                self.assertNotIn("openclaw", win.app_widgets)
                self.assertIn("firefox", win.app_widgets)
                self.assertIn("zed", win.app_widgets)
                win.select_category("browsers")
                self.assertTrue(win.app_widgets["firefox"]["flow_child"].get_visible())
                self.assertFalse(win.app_widgets["zed"]["flow_child"].get_visible())
                self.assertFalse(win._ai_section_box.get_visible())

                # 6. Models view: exact 4 synced Whisper models grouped under English / Multilingual + Kokoro + Phonon,
                #    unified 'Get' button label, and progress starts at 0.0 (no flash).
                self.assertEqual(
                    set(win.model_widgets.keys()),
                    {
                        "whisper-base-en",
                        "whisper-distil-large-v3",
                        "whisper-base",
                        "whisper-large-v3-turbo",
                        "kokoro-82m-tts",
                        "phonon-31m-tts",
                    },
                )
                stt_sub_titles = [s["title"] for s in win._model_groups["stt"]["subgroups"]]
                self.assertEqual(stt_sub_titles, ["English", "Multilingual"])
                for mid, mw in win.model_widgets.items():
                    self.assertEqual(mw["dl_btn"].get_label(), "Get")
                    self.assertNotIn("· English", mw["display_name"])
                    self.assertNotIn("· Multilingual", mw["display_name"])
                    self.assertEqual(mw["progress"].get_fraction(), 0.0)
                    self.assertIsInstance(mw["cancel_btn"].get_child(), Gtk.Image)
                    self.assertIsInstance(mw["del_btn"].get_child(), Gtk.Image)

                # 7. Updates view: Kanso OS packages rendered FIRST with Kanso tag; AUR Update hidden when 0 or errored;
                #    refreshing updates never shows an empty progress bar.
                uw = win.updates_widgets
                self.assertFalse(uw["aur_switch"].get_active())
                self.assertFalse(uw["aur_body"].get_visible())
                self.assertFalse(uw["apply_aur_btn"].get_visible())
                self.assertFalse(uw["official_progress"].get_visible())
                self.assertFalse(uw["aur_progress"].get_visible())

                win.render_official_updates(
                    backend_mod.OfficialUpdatesSnapshot(
                        kanso_updates=[
                            backend_mod.UpdateEntry("kanso-settings", "0.1.0", "0.1.1", "official_pacman", True),
                            backend_mod.UpdateEntry("kanso-shell", "0.1.0", "0.1.1", "official_pacman", True),
                        ],
                        system_updates=[
                            backend_mod.UpdateEntry("linux", "6.12.1", "6.12.2", "official_pacman", False),
                        ],
                        btrfs_safety=backend.btrfs_safety_status(),
                        interactive_check=backend_mod.InteractiveUpdateCheck(
                            True, "official_pacman", ["Package replacement requires confirmation"], "Review in terminal"
                        ),
                        total_download_bytes=142 * 1024 * 1024,
                    )
                )
                self.assertEqual(uw["official_title"].get_text(), "3 updates available")
                self.assertIn("142 MB", uw["official_sub"].get_text())
                self.assertTrue(uw["official_interactive_box"].get_visible())

                # First two rows in official_list must be Kanso OS packages with 'Kanso' tag.
                first_row = uw["official_list"].get_first_child()
                first_name = first_row.get_first_child()
                first_tag = first_name.get_next_sibling()
                self.assertEqual(first_name.get_text(), "kanso-settings")
                self.assertEqual(first_tag.get_text(), "Kanso")

                # Community AUR: 0 updates -> Update AUR button is HIDDEN!
                win._aur_opt_in = True
                win.render_community_aur_updates(
                    backend_mod.CommunityAurUpdatesSnapshot(aur_updates=[], opt_in_enabled=True, aur_helper="yay")
                )
                self.assertFalse(uw["apply_aur_btn"].get_visible())

                # Community AUR: error -> displays honest error and hides Update AUR button!
                win.render_community_aur_updates(
                    backend_mod.CommunityAurUpdatesSnapshot(
                        aur_updates=[], opt_in_enabled=True, error="AUR check failed (yay): unreachable"
                    )
                )
                self.assertIn("unreachable", uw["aur_status"].get_text())
                self.assertFalse(uw["apply_aur_btn"].get_visible())

                # Community AUR: >0 updates -> shows Update AUR button AND per-package progress/cancel row!
                win.render_community_aur_updates(
                    backend_mod.CommunityAurUpdatesSnapshot(
                        aur_updates=[
                            backend_mod.UpdateEntry("zen-browser-bin", "1.0", "1.1", "community_aur"),
                            backend_mod.UpdateEntry("oh-my-posh", "33.4", "33.5", "community_aur"),
                        ],
                        opt_in_enabled=True,
                        aur_helper="yay",
                    )
                )
                self.assertTrue(uw["apply_aur_btn"].get_visible())
                self.assertTrue(uw["aur_terminal_btn"].get_visible())
                self.assertIn("aur:zen-browser-bin", win._aur_rows)
                self.assertIn("aur:oh-my-posh", win._aur_rows)
                win._cancel_events["aur:zen-browser-bin"] = threading.Event()
                win._active_updates["aur:zen-browser-bin"] = {
                    "fraction": 0.55,
                    "status": "Building…",
                    "cancelling": False,
                    "name": "zen-browser-bin",
                }
                win._sync_aur_row_state("zen-browser-bin")
                self.assertTrue(win._aur_rows["aur:zen-browser-bin"]["prog"]["box"].get_visible())
                self.assertTrue(win._aur_rows["aur:zen-browser-bin"]["prog"]["cancel_btn"].get_visible())
                self.assertFalse(win._aur_rows["aur:oh-my-posh"]["prog"]["box"].get_visible())
                win._cancel_events.pop("aur:zen-browser-bin", None)
                win._active_updates.pop("aur:zen-browser-bin", None)

                # 8. CLI --install and --remove deep-link arguments parse cleanly.
                parsed_in = kanso_store.parse_args(["--view", "models", "--install", "whisper-distil-large-v3"])
                self.assertEqual(parsed_in.view, "models")
                self.assertEqual(parsed_in.install, "whisper-distil-large-v3")
                self.assertIsNone(parsed_in.remove)

                parsed_rm = kanso_store.parse_args(["--view", "models", "--remove", "kokoro-82m-tts"])
                self.assertEqual(parsed_rm.view, "models")
                self.assertEqual(parsed_rm.remove, "kokoro-82m-tts")
                self.assertIsNone(parsed_rm.install)
            finally:
                win.close()


class TestCuratedCatalogIntegrity(unittest.TestCase):
    """Every curated desktop app must be launchable, categorized, and icon-backed."""

    def setUp(self) -> None:
        self.catalog = kanso_catalog.load_catalog()
        self.apps = kanso_catalog.list_by_lane(self.catalog, "pacman-curated")

    def test_catalog_size_and_category_coverage(self) -> None:
        category_keys = {key for key, _ in kanso_store.CATEGORIES}
        self.assertEqual({app["category"] for app in self.apps}, category_keys - {"all", "installed", "ai"})
        # The original seven apps must survive the refresh intact.
        for kept in ("firefox", "zen-browser", "zed", "obsidian", "obs-studio", "gimp", "libreoffice-fresh"):
            self.assertIn(kept, {a["id"] for a in self.apps})

    def test_every_app_has_complete_launch_metadata_and_channel_separation(self) -> None:
        for app in self.apps:
            for field in ("name", "summary", "package", "repo", "desktop_id", "command"):
                self.assertTrue(str(app.get(field, "")).strip(), f"{app['id']} missing {field}")
            self.assertTrue(app["desktop_id"].endswith(".desktop"), app["id"])
            self.assertNotIn(" ", app["package"], app["id"])
            if app["repo"] == "aur":
                self.assertEqual(app["update_channel"], "community_aur", app["id"])
                self.assertIs(app.get("opt_in_required"), True, app["id"])
            else:
                self.assertEqual(app["update_channel"], "official_pacman", app["id"])
                self.assertIn(app["repo"], ("core", "extra", "multilib", "kanso"), app["id"])
                self.assertIsNot(app.get("opt_in_required"), True, app["id"])

    def test_every_app_has_system_icon_names(self) -> None:
        for app in self.apps:
            self.assertIn(app["id"], kanso_store.SYSTEM_ICON_NAMES, app["id"])
            self.assertTrue(kanso_store.SYSTEM_ICON_NAMES[app["id"]], app["id"])
        # WhiteSur aliases 'code.svg' to text-editor.svg (elementary Code); VS Code must resolve its own icon first.
        self.assertEqual(kanso_store.SYSTEM_ICON_NAMES["vscode"][0], "visual-studio-code")
        self.assertEqual(kanso_store.SYSTEM_ICON_NAMES["proton-vpn"], ("proton-vpn-logo",))

    def test_ai_harnesses_resolve_curated_store_icons(self) -> None:
        import xml.etree.ElementTree as ET

        harnesses = self.catalog.get("agent_harnesses", [])
        for h in harnesses:
            hid = h["id"]
            self.assertIn(hid, kanso_store.SYSTEM_ICON_NAMES, hid)
            self.assertTrue(kanso_store.SYSTEM_ICON_NAMES[hid], hid)
        for hid in ("antigravity", "claude", "openai", "opencode", "openclaw"):
            resolved = kanso_store._resolve_system_app_icon_file(hid)
            self.assertIsNotNone(resolved, hid)
            self.assertEqual(resolved.parent, REPO_ROOT / "assets/icons/store", hid)
            raw = resolved.read_text(encoding="utf-8")
            self.assertNotIn("<animate", raw, hid)
            root = ET.fromstring(raw)
            self.assertEqual(root.attrib.get("viewBox"), "0 0 64 64", hid)

    def test_every_curated_app_has_valid_bundled_store_svg(self) -> None:
        import xml.etree.ElementTree as ET

        for app in self.apps:
            iid = app["id"]
            resolved = kanso_store._resolve_system_app_icon_file(iid)
            self.assertIsNotNone(resolved, f"Missing icon for app {iid}")
            self.assertEqual(resolved.parent, REPO_ROOT / "assets/icons/store", iid)
            raw = resolved.read_text(encoding="utf-8")
            self.assertNotIn("<animate", raw, iid)
            self.assertNotIn("<script", raw.lower(), iid)
            root = ET.fromstring(raw)
            self.assertIn("svg", root.tag.lower(), iid)

    def test_allowlist_has_every_official_package_and_zero_aur(self) -> None:
        allowlist = kanso_pkg_helper.load_allowlist()
        for app in self.apps:
            if app["repo"] == "aur":
                self.assertNotIn(app["package"], allowlist, app["id"])
            else:
                self.assertIn(app["package"], allowlist, app["id"])

    def test_no_stale_hardcoded_summary_duplication(self) -> None:
        self.assertFalse(hasattr(kanso_store, "CLEAN_SUMMARIES"))

    def test_multilib_install_failure_explains_repository_requirement(self) -> None:
        with tempfile.TemporaryDirectory(prefix="kanso-multilib-") as tmp:
            def _runner_missing(argv, timeout=300):
                return subprocess.CompletedProcess(
                    list(argv), 1, stdout='{"ok": false, "error": "target not found: steam"}', stderr=""
                )

            backend = backend_mod.KansoStoreBackend(
                paths=_make_paths(Path(tmp)),
                runner=_runner_missing,
                which=lambda n: f"/usr/bin/{n}" if n == "pkexec" else None,
            )
            with self.assertRaises(backend_mod.StoreError) as ctx:
                backend.install("steam")
            self.assertIn("[multilib]", str(ctx.exception))

            def _runner_cancelled(argv, timeout=300):
                return subprocess.CompletedProcess(
                    list(argv), 126, stdout="", stderr="Error executing command as another user: Request dismissed"
                )

            backend_cancelled = backend_mod.KansoStoreBackend(
                paths=_make_paths(Path(tmp)),
                runner=_runner_cancelled,
                which=lambda n: f"/usr/bin/{n}" if n == "pkexec" else None,
            )
            with self.assertRaises(backend_mod.StoreError) as ctx2:
                backend_cancelled.install("steam")
            self.assertNotIn("[multilib]", str(ctx2.exception))

    def test_validator_rejects_malformed_package_names(self) -> None:
        import copy

        bad = copy.deepcopy(self.catalog)
        bad["items"][0]["package"] = "--noconfirm firefox"
        errors = kanso_catalog.validate_catalog(bad)
        self.assertTrue(any("invalid package name syntax" in e for e in errors), errors)

    def test_category_bar_fits_default_window_and_toggles_section_spacer(self) -> None:
        import gi

        gi.require_version("Gtk", "4.0")
        from gi.repository import Gtk

        win = kanso_store.KansoStoreWindow(auto_check_updates=False)
        try:
            cat_row = win.cat_buttons["all"].get_parent()
            _, nat_w, _, _ = cat_row.measure(Gtk.Orientation.HORIZONTAL, -1)
            self.assertLessEqual(nat_w, 980 - 56)
            self.assertTrue(win._apps_section_box.has_css_class("section-spacer"))
            win.select_category("gaming")
            self.assertFalse(win._apps_section_box.has_css_class("section-spacer"))
            win.select_category("all")
            self.assertTrue(win._apps_section_box.has_css_class("section-spacer"))
        finally:
            win.close()


if __name__ == "__main__":
    unittest.main()
