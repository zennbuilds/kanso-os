"""Memory-only clipboard store, secret filtering, pins, watcher, and picker tests."""

import io
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts"))
import clipboard_picker
import clipboard_store


class ClipboardStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.state_dir = Path(self.temp.name) / "state"
        self.pins_path = self.state_dir / "clipboard-pins.json"
        self.history_path = self.state_dir / "clipboard-history.json"

    def test_defaults_keep_history_in_ram_without_lock_wipe_or_auto_clear(self):
        defaults = clipboard_store.CLIPBOARD_DEFAULTS
        self.assertFalse(defaults["persist_history"])
        self.assertFalse(defaults["clear_on_lock"])
        self.assertEqual(defaults["auto_clear_secrets_s"], 0)
        self.assertTrue(defaults["filter_secrets"])

    def test_unpinned_history_never_touches_disk_and_enforces_entry_cap(self):
        store = clipboard_store.ClipboardStore(
            pins_path=self.pins_path,
            history_path=self.history_path,
            settings={"max_entries": 10},
        )
        for index in range(15):
            store.add_entry(f"item {index}".encode(), "text/plain;charset=utf-8")

        entries = store.entries()
        self.assertEqual(len(entries), 10)
        self.assertEqual(entries[0].full_text, "item 14")
        self.assertEqual(entries[-1].full_text, "item 5")
        self.assertFalse(self.state_dir.exists())
        self.assertFalse(self.pins_path.exists())
        self.assertFalse(self.history_path.exists())

    def test_persist_history_saves_unpinned_privately_and_deletes_file_when_turned_off(self):
        store = clipboard_store.ClipboardStore(
            pins_path=self.pins_path,
            history_path=self.history_path,
            settings={"persist_history": True},
        )
        pin = store.add_entry(b"favorite", "text/plain;charset=utf-8")
        store.toggle_pin(pin.item_id)
        store.add_entry(b"regular one", "text/plain;charset=utf-8")
        store.add_entry(b"regular two", "text/plain;charset=utf-8")

        self.assertTrue(self.history_path.is_file())
        self.assertEqual(stat.S_IMODE(self.history_path.stat().st_mode), 0o600)

        reloaded = clipboard_store.ClipboardStore(
            pins_path=self.pins_path,
            history_path=self.history_path,
            settings={"persist_history": True},
        )
        self.assertEqual(
            [(item.full_text, item.pinned) for item in reloaded.entries()],
            [("favorite", True), ("regular two", False), ("regular one", False)],
        )

        # Turning persistence back off deletes history file while preserving RAM session + pins.
        reloaded.update_settings({"persist_history": False})
        self.assertFalse(self.history_path.exists())
        self.assertTrue(self.pins_path.is_file())
        self.assertEqual(len(reloaded.entries()), 3)

    def test_pinning_detected_secret_is_refused_with_clear_reason(self):
        store = clipboard_store.ClipboardStore(
            pins_path=self.pins_path,
            history_path=self.history_path,
            settings={"filter_secrets": False},
        )
        seed = store.add_entry(
            b"abandon ability able about above absent absorb abstract absurd abuse access accident",
            "text/plain;charset=utf-8",
        )
        with self.assertRaisesRegex(ValueError, "recovery seed phrase.*saved to disk"):
            store.toggle_pin(seed.item_id)
        self.assertFalse(store.get(seed.item_id).pinned)
        self.assertFalse(self.pins_path.exists())

    def test_memory_budget_evicts_oldest_unpinned_items_and_keeps_pins(self):
        store = clipboard_store.ClipboardStore(
            pins_path=self.pins_path,
            settings={"max_entries": 100, "max_memory_mb": 16},
        )
        pinned = store.add_entry(b"keep-me", "text/plain;charset=utf-8")
        store.toggle_pin(pinned.item_id)

        # Add three 7 MiB payloads so the total unpinned bytes exceed 16 MiB.
        for marker in (b"A", b"B", b"C"):
            store.add_entry(marker * (7 * 1024 * 1024), "application/octet-stream")

        entries = store.entries()
        self.assertTrue(entries[0].pinned)
        self.assertEqual(entries[0].full_text, "keep-me")
        unpinned = [item for item in entries if not item.pinned]
        self.assertEqual(len(unpinned), 2)
        self.assertEqual(unpinned[0].payload[:1], b"C")
        self.assertEqual(unpinned[1].payload[:1], b"B")

    def test_deduplication_promotes_entry_and_preserves_pinned_flag(self):
        store = clipboard_store.ClipboardStore(pins_path=self.pins_path)
        first = store.add_entry(b"alpha", "text/plain;charset=utf-8")
        store.add_entry(b"beta", "text/plain;charset=utf-8")
        store.toggle_pin(first.item_id)

        promoted = store.add_entry(b"alpha", "text/plain;charset=utf-8")
        self.assertIsNotNone(promoted)
        self.assertTrue(promoted.pinned)
        self.assertEqual([item.full_text for item in store.entries()], ["alpha", "beta"])

    def test_pins_persist_with_0600_permissions_and_clean_up_when_unpinned(self):
        store = clipboard_store.ClipboardStore(pins_path=self.pins_path)
        keep = store.add_entry(b"pinned note", "text/plain;charset=utf-8")
        temp_item = store.add_entry(b"ephemeral note", "text/plain;charset=utf-8")
        self.assertIsNotNone(temp_item)

        store.toggle_pin(keep.item_id)
        self.assertTrue(self.pins_path.is_file())
        mode = stat.S_IMODE(self.pins_path.stat().st_mode)
        self.assertEqual(mode, 0o600)

        reloaded = clipboard_store.ClipboardStore(pins_path=self.pins_path)
        self.assertEqual([item.full_text for item in reloaded.entries()], ["pinned note"])
        self.assertTrue(reloaded.entries()[0].pinned)

        reloaded.toggle_pin(reloaded.entries()[0].item_id)
        self.assertFalse(self.pins_path.exists())

    def test_pins_refuse_symlink_targets(self):
        self.state_dir.mkdir(parents=True)
        outside = Path(self.temp.name) / "outside.json"
        outside.write_text("do not overwrite", encoding="utf-8")
        self.pins_path.symlink_to(outside)

        store = clipboard_store.ClipboardStore(pins_path=self.pins_path)
        entry = store.add_entry(b"hello", "text/plain;charset=utf-8")
        with self.assertRaises(OSError):
            store.toggle_pin(entry.item_id)
        self.assertEqual(outside.read_text(encoding="utf-8"), "do not overwrite")

    def test_clear_unpinned_preserves_pinned_entries(self):
        store = clipboard_store.ClipboardStore(pins_path=self.pins_path)
        keep = store.add_entry(b"saved pin", "text/plain;charset=utf-8")
        store.toggle_pin(keep.item_id)
        store.add_entry(b"transient 1", "text/plain;charset=utf-8")
        store.add_entry(b"transient 2", "text/plain;charset=utf-8")

        removed = store.clear_unpinned()
        self.assertEqual(removed, 2)
        self.assertEqual([item.full_text for item in store.entries()], ["saved pin"])

    def test_harden_process_memory_returns_bool(self):
        # Run in a child process so PR_SET_DUMPABLE=0 does not lock /proc/<pid>/environ
        # for subsequent tests running in the shared unittest process.
        proc = subprocess.run(
            [
                sys.executable,
                "-c",
                f"import sys; sys.path.insert(0, {str(REPO / 'scripts')!r}); "
                "import clipboard_store; "
                "res = clipboard_store.harden_process_memory(); "
                "assert isinstance(res, bool) and res is True",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)


class SecretDetectionTests(unittest.TestCase):
    def test_detects_high_confidence_secrets_and_wallet_keys(self):
        secrets = {
            "pem": "-----BEGIN OPENSSH PRIVATE KEY-----\nabc123\n-----END OPENSSH PRIVATE KEY-----",
            "pgp_private": "-----BEGIN PGP PRIVATE KEY BLOCK-----\n\nlQVYBGexample\n-----END PGP PRIVATE KEY BLOCK-----",
            "pgp_secret": "-----BEGIN PGP SECRET KEY BLOCK-----\n\nlQVYBGexample\n-----END PGP SECRET KEY BLOCK-----",
            "pgp_subkey": "-----BEGIN PGP PRIVATE SUBKEY BLOCK-----\n\nlQVYBGexample\n-----END PGP PRIVATE SUBKEY BLOCK-----",
            "hyphenated_pem": "-----BEGIN ML-DSA-65 PRIVATE KEY-----\nabc123\n-----END ML-DSA-65 PRIVATE KEY-----",
            "putty_ppk": "PuTTY-User-Key-File-3: ssh-ed25519\nEncryption: none\nPublic-Lines: 2",
            "openai": "sk-proj-abcdefghijklmnopqrstuvwxyz1234567890",
            "github": "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8",
            "aws": "AKIAIOSFODNN7EXAMPLE",
            "aws_sts": "ASIAIOSFODNN7EXAMPLE",
            "jwt": "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c",
            "bearer": "Authorization: Bearer abcdefghijklmnopqrstuvwxyz123456",
            "db_url": "postgresql://admin:s3cr3tP4ss@db.example.com:5432/prod",
            "evm_0x": "0x" + "a1b2c3d4" * 8,
            "evm_bare": "f0e1d2c3b4a59687" * 4,
            "btc_wif": "5HueCGU8rMjxEXxiPuD5BDku4MkFqeZyd4dZ1jvhTVqvbTLvyTJ",
            "nostr": "nsec1" + "q" * 58,
            "age": "AGE-SECRET-KEY-1" + "Q" * 58,
            "age_keygen": "# created: 2026-01-01T00:00:00Z\n# public key: age1example\nAGE-SECRET-KEY-1" + "Q" * 58,
            "bip39_12": "abandon ability able about above absent absorb abstract absurd abuse access accident",
            "bip39_numbered": "\n".join(
                f"{i}. {w}"
                for i, w in enumerate(
                    [
                        "abandon", "ability", "able", "about", "above", "absent",
                        "absorb", "abstract", "absurd", "abuse", "access", "accident",
                    ],
                    start=1,
                )
            ),
            "solana_json": "[" + ", ".join(str((i * 17) % 256) for i in range(64)) + "]",
            "env_secret": "STRIPE_SECRET_KEY=live_super_secret_value_12345",
        }
        for label, value in secrets.items():
            with self.subTest(label=label):
                self.assertIsNotNone(clipboard_store.detect_secret_text(value))

    def test_allows_ordinary_text_urls_colors_git_shas_and_public_addresses(self):
        benign = [
            "Hello world",
            "https://example.com/docs/getting-started?page=2",
            "#62d6f5",
            "0x742d35Cc6634C0532925a3b844Bc454e4438f44e",  # 40-hex public ETH address
            "8aaf1a12b9e1e92b239bab8ad2b14c3177a12345",  # 40-hex Git SHA-1
            "The quick brown fox jumps over the lazy dog in a park.",  # normal 12-word sentence
            "API_KEY=<your_api_key_here>",
            "0x" + "0" * 64,
            "-----BEGIN PGP PUBLIC KEY BLOCK-----\n\nmQINBFexample\n-----END PGP PUBLIC KEY BLOCK-----",
            "-----BEGIN PUBLIC KEY-----\nMIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8A\n-----END PUBLIC KEY-----",
            "-----BEGIN CERTIFICATE-----\nMIIDXTCCAkWgAwIBAgIJAJC1HiIAZAiU\n-----END CERTIFICATE-----",
            "-----BEGIN PGP SIGNATURE-----\n\niQIzBAEBCAAdFiEEexample\n-----END PGP SIGNATURE-----",
        ]
        for value in benign:
            with self.subTest(value=value):
                self.assertIsNone(clipboard_store.detect_secret_text(value))

    def test_excluded_window_and_sensitive_mime_matching(self):
        self.assertTrue(
            clipboard_store.is_sensitive_mime_list(["text/plain;charset=utf-8", "x-kde-passwordManagerHint"])
        )
        self.assertFalse(clipboard_store.is_sensitive_mime_list(["text/plain;charset=utf-8", "text/html"]))
        self.assertEqual(
            clipboard_store.match_excluded_window(
                {"class": "org.keepassxc.KeePassXC", "title": "Vault"},
                clipboard_store.DEFAULT_EXCLUDED_APPS,
            ),
            "keepassxc",
        )
        self.assertEqual(
            clipboard_store.match_excluded_window(
                {"class": "firefox", "title": "Mozilla Firefox — Private Browsing"},
                clipboard_store.DEFAULT_EXCLUDED_APPS,
            ),
            "private_window",
        )
        self.assertIsNone(
            clipboard_store.match_excluded_window(
                {"class": "kitty", "title": "bash"},
                clipboard_store.DEFAULT_EXCLUDED_APPS,
            )
        )


class ClipboardWatcherTests(unittest.TestCase):
    def test_sensitive_state_is_skipped_and_schedules_auto_clear(self):
        store = clipboard_store.ClipboardStore(settings={"filter_secrets": True, "auto_clear_secrets_s": 30})
        changes = []
        watcher = clipboard_picker.ClipboardWatcher(store, on_change=lambda: changes.append(True))
        scheduled = []
        watcher._schedule_secret_clear = lambda gen, delay: scheduled.append((gen, delay))

        with patch.object(clipboard_picker, "notify_secret_skipped") as notify:
            watcher.handle_event("sensitive")

        self.assertEqual(store.entries(), [])
        self.assertEqual(changes, [])
        self.assertEqual(scheduled, [(1, 30)])
        notify.assert_called_once_with(30)

    def test_paused_watcher_ignores_copies(self):
        store = clipboard_store.ClipboardStore()
        watcher = clipboard_picker.ClipboardWatcher(store, on_change=lambda: None)
        watcher.paused = True
        with patch.object(clipboard_picker, "read_clipboard_types", side_effect=AssertionError("should not read")):
            watcher.handle_event("data")
        self.assertEqual(store.entries(), [])

    def test_watcher_records_normal_text_and_skips_detected_secret(self):
        store = clipboard_store.ClipboardStore(settings={"filter_secrets": True, "auto_clear_secrets_s": 45})
        changes = []
        watcher = clipboard_picker.ClipboardWatcher(store, on_change=lambda: changes.append(True))
        scheduled = []
        watcher._schedule_secret_clear = lambda gen, delay: scheduled.append((gen, delay))

        with (
            patch.object(clipboard_picker, "active_hyprland_window", return_value={"class": "kitty", "title": "shell"}),
            patch.object(clipboard_picker, "read_clipboard_types", return_value=["text/plain;charset=utf-8"]),
            patch.object(clipboard_picker, "read_clipboard_payload", return_value=b"hello clipboard"),
        ):
            watcher.handle_event("data")

        self.assertEqual([item.full_text for item in store.entries()], ["hello clipboard"])
        self.assertEqual(len(changes), 1)

        with (
            patch.object(clipboard_picker, "active_hyprland_window", return_value={"class": "kitty", "title": "shell"}),
            patch.object(clipboard_picker, "read_clipboard_types", return_value=["text/plain;charset=utf-8"]),
            patch.object(
                clipboard_picker,
                "read_clipboard_payload",
                return_value=b"abandon ability able about above absent absorb abstract absurd abuse access accident",
            ),
            patch.object(clipboard_picker, "notify_secret_skipped") as notify,
        ):
            watcher.handle_event("data")

        self.assertEqual([item.full_text for item in store.entries()], ["hello clipboard"])
        self.assertEqual(scheduled, [(2, 45)])
        notify.assert_called_once_with(45)

    def test_watcher_skips_pgp_private_key_block_and_persisted_load_scrubs_secrets(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "state"
            pins_path = state_dir / "clipboard-pins.json"
            history_path = state_dir / "clipboard-history.json"
            pgp_key = (
                b"-----BEGIN PGP PRIVATE KEY BLOCK-----\n\n"
                b"lQVYBGexamplepayload\n"
                b"-----END PGP PRIVATE KEY BLOCK-----\n"
            )

            store = clipboard_store.ClipboardStore(
                pins_path=pins_path,
                history_path=history_path,
                settings={"filter_secrets": True, "persist_history": True},
            )
            watcher = clipboard_picker.ClipboardWatcher(store, on_change=lambda: None)
            with (
                patch.object(clipboard_picker, "active_hyprland_window", return_value={"class": "kitty", "title": "shell"}),
                patch.object(clipboard_picker, "read_clipboard_types", return_value=["text/plain;charset=utf-8"]),
                patch.object(clipboard_picker, "read_clipboard_payload", return_value=pgp_key),
                patch.object(clipboard_picker, "notify_secret_skipped") as notify,
            ):
                watcher.handle_event("data")

            self.assertEqual(store.entries(), [])
            notify.assert_called_once_with(0)

            # Simulate a previously persisted history file containing a PGP private key and normal text.
            legacy = clipboard_store.ClipboardStore(
                pins_path=pins_path,
                history_path=history_path,
                settings={"filter_secrets": False, "persist_history": True},
            )
            legacy.add_entry(b"normal note", "text/plain;charset=utf-8")
            legacy.add_entry(pgp_key, "text/plain;charset=utf-8")
            self.assertEqual(len(legacy.entries()), 2)

            reloaded = clipboard_store.ClipboardStore(
                pins_path=pins_path,
                history_path=history_path,
                settings={"filter_secrets": True, "persist_history": True},
            )
            self.assertEqual([item.full_text for item in reloaded.entries()], ["normal note"])
            self.assertNotIn("PRIVATE KEY", history_path.read_text(encoding="utf-8"))


class ClipboardPickerBehaviorTests(unittest.TestCase):
    def test_clear_history_clears_unpinned_and_keeps_pinned(self):
        store = clipboard_store.ClipboardStore()
        pinned = store.add_entry(b"keep", "text/plain;charset=utf-8")
        store.toggle_pin(pinned.item_id)
        store.add_entry(b"drop", "text/plain;charset=utf-8")

        events = []
        picker = SimpleNamespace(
            store=store,
            resident=True,
            window=SimpleNamespace(get_mapped=lambda: True),
            clear_popover=SimpleNamespace(popdown=lambda: events.append("popdown")),
            _prune_textures=lambda: events.append("prune"),
            load_entries_from_store=lambda: events.append("reload"),
            dismiss=lambda: events.append("dismiss"),
            quit=lambda: events.append("quit"),
        )

        clipboard_picker.ClipboardPicker.clear_history(picker, None)

        self.assertEqual([item.full_text for item in store.entries()], ["keep"])
        self.assertIn("popdown", events)
        self.assertIn("reload", events)
        self.assertNotIn("dismiss", events)

    def test_clear_history_dismisses_when_store_becomes_empty(self):
        store = clipboard_store.ClipboardStore()
        store.add_entry(b"drop", "text/plain;charset=utf-8")
        events = []
        picker = SimpleNamespace(
            store=store,
            resident=True,
            window=SimpleNamespace(get_mapped=lambda: True),
            clear_popover=SimpleNamespace(popdown=lambda: events.append("popdown")),
            _prune_textures=lambda: events.append("prune"),
            load_entries_from_store=lambda: events.append("reload"),
            dismiss=lambda: events.append("dismiss"),
            quit=lambda: events.append("quit"),
        )

        clipboard_picker.ClipboardPicker.clear_history(picker, None)

        self.assertEqual(store.entries(), [])
        self.assertIn("dismiss", events)
        self.assertNotIn("quit", events)

    def test_screen_lock_respects_default_off_and_wipes_when_enabled(self):
        default_store = clipboard_store.ClipboardStore()
        default_store.add_entry(b"keep-on-lock", "text/plain;charset=utf-8")
        default_events = []
        default_picker = SimpleNamespace(
            store=default_store,
            window=None,
            watcher=SimpleNamespace(clear_pending_secret_now=lambda: default_events.append("clear-secret")),
            _prune_textures=lambda: default_events.append("prune"),
            load_entries_from_store=lambda: default_events.append("reload"),
        )
        clipboard_picker.ClipboardPicker.handle_screen_locked(default_picker)
        self.assertEqual([item.full_text for item in default_store.entries()], ["keep-on-lock"])

        store = clipboard_store.ClipboardStore(settings={"clear_on_lock": True})
        keep = store.add_entry(b"pin", "text/plain;charset=utf-8")
        store.toggle_pin(keep.item_id)
        store.add_entry(b"session-only", "text/plain;charset=utf-8")
        events = []
        picker = SimpleNamespace(
            store=store,
            window=None,
            watcher=SimpleNamespace(clear_pending_secret_now=lambda: events.append("clear-secret")),
            _prune_textures=lambda: events.append("prune"),
            load_entries_from_store=lambda: events.append("reload"),
        )

        clipboard_picker.ClipboardPicker.handle_screen_locked(picker)

        self.assertEqual([item.full_text for item in store.entries()], ["pin"])
        self.assertIn("clear-secret", events)

    def test_toggle_pin_row_shows_notice_when_secret_pin_is_blocked(self):
        store = clipboard_store.ClipboardStore()
        secret = store.add_entry(b"sk-proj-abcdefghijklmnopqrstuvwxyz1234567890", "text/plain;charset=utf-8")
        row = object()
        notices = []
        picker = SimpleNamespace(
            store=store,
            rows={row: secret},
            show_notice=notices.append,
            clear_notice=lambda: None,
            load_entries_from_store=lambda **_kw: None,
        )

        clipboard_picker.ClipboardPicker.toggle_pin_row(picker, row)

        self.assertEqual(len(notices), 1)
        self.assertIn("API token", notices[0])
        self.assertIn("saved to disk", notices[0])

    def test_settings_button_opens_system_settings_clipboard_section(self):
        dismissed = []
        picker = SimpleNamespace(dismiss=lambda: dismissed.append(True))
        with patch.object(clipboard_picker.subprocess, "Popen") as popen:
            clipboard_picker.ClipboardPicker.open_in_system_settings(picker)
        popen.assert_called_once()
        argv = popen.call_args[0][0]
        self.assertEqual(argv[-4:], ["--page", "input", "--section", "clipboard"])
        self.assertEqual(dismissed, [True])

    def test_status_uses_filtered_count_and_hover_uses_history_total_with_pins(self):
        status = {}
        entries = [
            clipboard_store.make_clipboard_item(b"one", "text/plain;charset=utf-8", pinned=True),
            clipboard_store.make_clipboard_item(b"two", "text/plain;charset=utf-8"),
            clipboard_store.make_clipboard_item(b"three", "text/plain;charset=utf-8"),
        ]
        picker = SimpleNamespace(
            history=entries,
            status=SimpleNamespace(set_text=lambda text: status.update(shown=text)),
            total_status=SimpleNamespace(set_text=lambda text: status.update(total=text)),
            empty_placeholder=SimpleNamespace(set_text=lambda text: None),
            query="one",
            watcher=SimpleNamespace(paused=False),
        )

        clipboard_picker.ClipboardPicker.refresh_status(picker, visible_count=1)

        self.assertEqual(status, {"shown": "1 entry shown", "total": "3 entries total · 1 pinned"})

    def test_delete_row_removes_entry_from_store_and_advances_selection(self):
        store = clipboard_store.ClipboardStore()
        entry2 = store.add_entry(b"second", "text/plain;charset=utf-8")
        entry1 = store.add_entry(b"first", "text/plain;charset=utf-8")
        row1, row2 = object(), object()
        events = []
        picker = SimpleNamespace(
            store=store,
            rows={row1: entry1, row2: entry2},
            history=[entry1, entry2],
            listbox=SimpleNamespace(
                remove=lambda r: events.append(("remove", r)),
                select_row=lambda r: events.append(("select", r)),
            ),
            status=SimpleNamespace(set_text=lambda text: events.append(("status", text))),
            older_button=SimpleNamespace(set_visible=lambda vis: events.append(("older", vis))),
            _prune_textures=lambda: events.append(("prune",)),
            visible_rows=lambda: [row1, row2],
            update_inspector=lambda e: events.append(("inspect", e)),
            refresh_status=lambda: events.append(("refresh",)),
        )

        clipboard_picker.ClipboardPicker.delete_row(picker, row1)

        self.assertNotIn(row1, picker.rows)
        self.assertEqual([item.item_id for item in store.entries()], [entry2.item_id])
        self.assertIn(("remove", row1), events)
        self.assertIn(("select", row2), events)
        self.assertIn(("inspect", entry2), events)
        self.assertIn(("refresh",), events)

    def test_entry_type_labels_and_color_parsing(self):
        for payload, mime, expected in (
            (b"https://example.com/path?q=1", "text/plain;charset=utf-8", "Link"),
            (b"Read https://example.com", "text/plain;charset=utf-8", "Text"),
            (b"#62d6f5", "text/plain;charset=utf-8", "Color"),
            (b"\x89PNG\r\n\x1a\n\x00\x00", "image/png", "PNG image"),
        ):
            with self.subTest(expected=expected):
                entry = clipboard_store.make_clipboard_item(payload, mime)
                self.assertEqual(entry.type_label, expected)
        self.assertEqual(clipboard_picker.parse_color_hex("#62d6f5"), "#62d6f5")
        self.assertEqual(clipboard_picker.parse_color_hex(" #62d6f5cc "), "#62d6f5cc")
        self.assertIsNone(clipboard_picker.parse_color_hex("not a color"))


class DetectMimeTests(unittest.TestCase):
    def test_image_magic_detection(self):
        self.assertEqual(clipboard_picker.detect_mime(b"\x89PNG\r\n\x1a\n\x00\x00", ""), "image/png")
        self.assertEqual(clipboard_picker.detect_mime(b"\xff\xd8\xff\xe0", ""), "image/jpeg")
        self.assertEqual(clipboard_picker.detect_mime(b"GIF89a...", ""), "image/gif")
        self.assertEqual(clipboard_picker.detect_mime(b"RIFF\x20\x00\x00\x00WEBPVP8 ", ""), "image/webp")
        self.assertEqual(clipboard_picker.detect_mime(b"BMW is a car manufacturer.", ""), "text/plain")
        from PIL import Image

        bitmap = io.BytesIO()
        Image.new("RGB", (2, 2)).save(bitmap, format="BMP")
        self.assertEqual(clipboard_picker.detect_mime(bitmap.getvalue(), ""), "image/bmp")
        self.assertEqual(clipboard_picker.detect_mime(b"II*\x00\x08", ""), "image/tiff")
        self.assertEqual(clipboard_picker.detect_mime(b"MM\x00*\x00\x08", ""), "image/tiff")
        self.assertEqual(
            clipboard_picker.detect_mime(b'<svg xmlns="http://www.w3.org/2000/svg"><rect/></svg>', ""),
            "image/svg+xml",
        )
        self.assertEqual(
            clipboard_picker.detect_mime(b'<?xml version="1.0"?><svg></svg>', ""),
            "image/svg+xml",
        )

    def test_text_and_empty_payload(self):
        self.assertEqual(clipboard_picker.detect_mime(b"", ""), "text/plain")
        self.assertEqual(clipboard_picker.detect_mime(b"Hello world\nThis is utf-8 text", ""), "text/plain")

    def test_declared_mime_takes_precedence(self):
        self.assertEqual(clipboard_picker.detect_mime(b"any", "image/png"), "image/png")


class PowerMenuUXTests(unittest.TestCase):
    def test_power_entries_group_safe_before_danger_with_unique_shortcuts(self):
        from unittest.mock import patch
        import gtk_menu
        import kanso_paths

        with patch.object(kanso_paths, "is_live_session", return_value=False):
            entries = gtk_menu.power_entries(Path("/tmp/state"), Path("/tmp/scripts"))
        names = [e.name for e in entries]
        self.assertEqual(names, ["Lock", "Suspend", "Hibernate", "Logout", "Reboot", "Shutdown"])
        self.assertEqual([e.danger for e in entries], [False, False, False, True, True, True])
        shortcuts = [e.shortcut for e in entries]
        self.assertEqual(len(shortcuts), len(set(shortcuts)))
        self.assertTrue(all(len(k) == 1 for k in shortcuts))

        with patch.object(kanso_paths, "is_live_session", return_value=True):
            live_entries = gtk_menu.power_entries(Path("/tmp/state"), Path("/tmp/scripts"))
        self.assertNotIn("Lock", [e.name for e in live_entries])


if __name__ == "__main__":
    unittest.main()
