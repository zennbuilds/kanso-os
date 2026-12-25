"""Regression tests for Kanso OS Arch PKGBUILDs, [kanso] repo builder, and Kanso Store catalog."""
from __future__ import annotations

import copy
import json
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "scripts"))
sys.path.insert(0, str(REPO_ROOT / "scripts" / "packaging"))

import build_repo  # noqa: E402
import kanso_catalog  # noqa: E402


def _parse_pacman_manifest(path: Path) -> set[str]:
    packages: set[str] = set()
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].strip()
        if line:
            packages.add(line)
    return packages


class TestKansoPkgbuildSuite(unittest.TestCase):
    def test_all_nine_packages_present_and_pass_bash_n(self) -> None:
        expected = (
            "kanso-release",
            "kanso-shell",
            "kanso-material",
            "kanso-settings",
            "kanso-themes",
            "kanso-greeter",
            "kanso-plymouth",
            "kanso-defaults",
            "kanso-meta",
        )
        for pkg in expected:
            pkgbuild = build_repo.PACKAGING_ROOT / pkg / "PKGBUILD"
            self.assertTrue(pkgbuild.is_file(), f"Missing {pkgbuild}")
            result = subprocess.run(
                ["bash", "-n", str(pkgbuild)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(
                result.returncode,
                0,
                f"bash -n failed for {pkgbuild}: {result.stderr or result.stdout}",
            )

    def test_kanso_release_os_release_and_lsb_release_keys(self) -> None:
        os_rel = build_repo.parse_env_file(build_repo.PACKAGING_ROOT / "kanso-release" / "os-release")
        self.assertEqual(os_rel.get("NAME"), "Kanso OS")
        self.assertEqual(os_rel.get("PRETTY_NAME"), "Kanso OS")
        self.assertEqual(os_rel.get("ID"), "kanso")
        self.assertEqual(os_rel.get("ID_LIKE"), "arch")
        self.assertEqual(os_rel.get("ANSI_COLOR"), "38;2;98;214;245")
        self.assertEqual(os_rel.get("LOGO"), "kanso")

        lsb_rel = build_repo.parse_env_file(build_repo.PACKAGING_ROOT / "kanso-release" / "lsb-release")
        self.assertEqual(lsb_rel.get("DISTRIB_ID"), "Kanso OS")
        self.assertEqual(lsb_rel.get("DISTRIB_DESCRIPTION"), "Kanso OS")

    def test_no_dev_test_vm_or_legacy_zen_leaks_in_any_pkgbuild(self) -> None:
        report = build_repo.validate_packaging_tree()
        self.assertTrue(report["ok"], f"Validation errors: {report['errors']}")
        self.assertEqual(len(report["packages"]), 9)

        for pkg in build_repo.PACKAGE_ORDER:
            meta = build_repo.parse_pkgbuild_metadata(build_repo.PACKAGING_ROOT / pkg / "PKGBUILD")
            code = meta["code"]
            for forbidden in build_repo.FORBIDDEN_PACKAGED_PATHS:
                self.assertNotIn(forbidden, code, f"{pkg}/PKGBUILD leaked forbidden path {forbidden!r}")
            for legacy in build_repo.FORBIDDEN_LEGACY_IDENTIFIERS:
                self.assertNotIn(legacy, code, f"{pkg}/PKGBUILD leaked legacy identifier {legacy!r}")

    def test_kanso_settings_polkit_and_desktop_namespace(self) -> None:
        settings_dir = build_repo.PACKAGING_ROOT / "kanso-settings"
        policy_xml = ET.parse(settings_dir / "org.kanso_os.policy")
        action_ids = [el.attrib["id"] for el in policy_xml.findall(".//action")]
        self.assertGreaterEqual(len(action_ids), 4)
        for action_id in action_ids:
            self.assertTrue(action_id.startswith("org.kanso_os."), action_id)

        store_action = policy_xml.find(".//action[@id='org.kanso_os.store.manage-packages']")
        self.assertIsNotNone(store_action)
        exec_annot = store_action.find("./annotate[@key='org.freedesktop.policykit.exec.path']")
        self.assertIsNotNone(exec_annot)
        self.assertEqual(exec_annot.text, "/usr/lib/kanso/libexec/kanso_pkg_helper.py")

        greeter_action = policy_xml.find(".//action[@id='org.kanso_os.settings.greeter-appearance']")
        self.assertIsNotNone(greeter_action)
        greeter_annot = greeter_action.find("./annotate[@key='org.freedesktop.policykit.exec.path']")
        self.assertIsNotNone(greeter_annot)
        self.assertEqual(greeter_annot.text, "/usr/lib/kanso/libexec/greeter_appearance_sync.sh")

        rules = (settings_dir / "50-kanso-os.rules").read_text(encoding="utf-8")
        self.assertIn("org.kanso_os.", rules)
        self.assertIn("org.kanso_os.settings.greeter-appearance", rules)
        self.assertIn("polkit.Result.YES", rules)
        self.assertIn("AUTH_ADMIN_KEEP", rules)
        self.assertIn("AUTH_ADMIN", rules)

        pkgbuild_code = build_repo.parse_pkgbuild_metadata(settings_dir / "PKGBUILD")["code"]
        self.assertIn("org.kanso_os.Settings.desktop", pkgbuild_code)
        self.assertIn("org.kanso_os.Backup.desktop", pkgbuild_code)
        self.assertIn("org.kanso_os.TaskManager.desktop", pkgbuild_code)
        self.assertIn("org.kanso_os.Store.desktop", pkgbuild_code)
        self.assertIn("/usr/bin/kanso\"", pkgbuild_code)
        self.assertIn("/usr/bin/kanso-store\"", pkgbuild_code)
        self.assertIn("/usr/lib/kanso/libexec/kanso_pkg_helper.py", pkgbuild_code)
        self.assertNotIn("ai.openclaw.Desktop.desktop", pkgbuild_code)
        self.assertIn("org.kanso_os.Backup.svg", pkgbuild_code)
        self.assertIn("org.kanso_os.TaskManager.svg", pkgbuild_code)
        self.assertIn("Icon=org.kanso_os.TaskManager", pkgbuild_code)
        # Runtime CLI/flag alignment with internal-rename.
        self.assertIn('exec /usr/lib/kanso/scripts/desktop_menu.sh "$@"', pkgbuild_code)
        self.assertIn("Exec=/usr/bin/kanso-settings --page backup", pkgbuild_code)
        self.assertNotIn("--backup-only", pkgbuild_code)
        self.assertIn('exec /usr/bin/python /usr/lib/kanso/scripts/openclaw_runtime.py "$@"', pkgbuild_code)
        self.assertIn('exec /usr/bin/python /usr/lib/kanso/scripts/openclaw_app.py "$@"', pkgbuild_code)
        self.assertNotIn("Exec=/usr/bin/kanso-openclaw-ui", pkgbuild_code)
        # Packaged systemd user units must rewrite Stow dev paths to /usr/lib/kanso/scripts/.
        self.assertIn(
            "sed 's|%h/\\.local/share/kanso/source/scripts/|/usr/lib/kanso/scripts/|g'",
            pkgbuild_code,
        )
        self.assertIn("sed 's|^ExecStart=python |ExecStart=/usr/bin/python |'", pkgbuild_code)
        self.assertIn("${pkgdir}/usr/share/kanso/VERSION", pkgbuild_code)
        self.assertIn("${pkgdir}/usr/share/kanso/agent-skills", pkgbuild_code)

    def test_kanso_greeter_rewrites_local_paths_and_background_locations(self) -> None:
        greeter_meta = build_repo.parse_pkgbuild_metadata(
            build_repo.PACKAGING_ROOT / "kanso-greeter" / "PKGBUILD"
        )
        code = greeter_meta["code"]
        self.assertIn("dbus", greeter_meta["depends"])
        self.assertIn(
            "sed 's|/usr/local/lib/kanso-greeter/login\\.py|/usr/lib/kanso/greeter/login.py|g'",
            code,
        )
        self.assertIn(
            "sed 's|/usr/local/libexec/kanso-start-hyprland|/usr/lib/kanso/libexec/kanso-start-hyprland|g'",
            code,
        )
        self.assertIn("${pkgdir}/usr/share/backgrounds/kanso-login.png", code)
        self.assertIn("${pkgdir}/usr/share/backgrounds/kanso-mark.png", code)
        self.assertNotIn("/usr/share/backgrounds/kanso/kanso-login.png", code)

    def test_kanso_plymouth_zero_delay_dropin(self) -> None:
        ply_dir = build_repo.PACKAGING_ROOT / "kanso-plymouth"
        cfg = build_repo.parse_env_file(ply_dir / "kanso-plymouth.conf")
        self.assertEqual(cfg.get("Theme"), "kanso")
        self.assertEqual(cfg.get("ShowDelay"), "0")
        pkgbuild_code = build_repo.parse_pkgbuild_metadata(ply_dir / "PKGBUILD")["code"]
        self.assertIn("plymouth/kanso/kanso.plymouth", pkgbuild_code)
        self.assertIn("plymouthd.conf.d/10-kanso.conf", pkgbuild_code)

    def test_kanso_defaults_skel_configs_without_dev_tooling(self) -> None:
        defaults_meta = build_repo.parse_pkgbuild_metadata(
            build_repo.PACKAGING_ROOT / "kanso-defaults" / "PKGBUILD"
        )
        code = defaults_meta["code"]
        self.assertIn("python", defaults_meta["depends"])
        self.assertIn("mimeapps-defaults.list", code)
        self.assertIn("${skel}/.config/mimeapps.list", code)
        meta_pkg = build_repo.parse_pkgbuild_metadata(
            build_repo.PACKAGING_ROOT / "kanso-meta" / "PKGBUILD"
        )
        self.assertNotIn("helix", meta_pkg["depends"])
        self.assertNotIn("firefox", meta_pkg["depends"])
        root_builder = (REPO_ROOT / "packaging/iso/builder/build-root-image.sh").read_text(encoding="utf-8")
        self.assertIn("firefox", root_builder)
        for expected_dir in (
            ".config/hypr",
            ".config/kitty",
            ".config/fastfetch",
            "kanso-logo.svg",
            ".zshrc",
            ".config/nvim",
            ".config/kanshi",
            ".config/kanso",
            ".local/state/kanso",
            "/usr/lib/kanso/scripts/",
        ):
            self.assertIn(expected_dir, code)
        self.assertNotIn("clang", code)

    def test_kanso_themes_and_shell_packaged_runtime_assets(self) -> None:
        themes_code = build_repo.parse_pkgbuild_metadata(
            build_repo.PACKAGING_ROOT / "kanso-themes" / "PKGBUILD"
        )["code"]
        self.assertIn("kanso_paths.py", themes_code)
        self.assertIn("chmod -R u+rwX,go+rX,go-w", themes_code)
        shell_code = build_repo.parse_pkgbuild_metadata(
            build_repo.PACKAGING_ROOT / "kanso-shell" / "PKGBUILD"
        )["code"]
        self.assertIn("scroll_edges.css", shell_code)
        self.assertIn("chmod -R u+rwX,go+rX,go-w", shell_code)

    def test_kanso_meta_ties_all_packages_and_curated_runtime_deps(self) -> None:
        meta = build_repo.parse_pkgbuild_metadata(build_repo.PACKAGING_ROOT / "kanso-meta" / "PKGBUILD")
        deps = set(meta["depends"])

        for sibling in build_repo.PACKAGE_ORDER:
            if sibling not in ("kanso-meta", "kanso-material"):
                self.assertIn(sibling, deps)

        # Curated runtime deps from packages/pacman.txt (excluding dev-only build tools).
        manifest_pkgs = _parse_pacman_manifest(REPO_ROOT / "packages" / "pacman.txt")
        expected_runtime = manifest_pkgs - set(build_repo.FORBIDDEN_META_DEPENDS)
        missing = sorted(expected_runtime - deps)
        self.assertEqual(missing, [], f"kanso-meta missing runtime deps from packages/pacman.txt: {missing}")

        for forbidden in build_repo.FORBIDDEN_META_DEPENDS:
            self.assertNotIn(forbidden, deps)
        # SPICE guest agent ships in kanso-root.sfs and installed systems (udev-gated on VMs).
        self.assertIn("spice-vdagent", manifest_pkgs)
        self.assertIn("spice-vdagent", deps)


class TestBuildRepoScript(unittest.TestCase):
    def test_validate_and_dry_run_cli(self) -> None:
        val = subprocess.run(
            [sys.executable, str(REPO_ROOT / "scripts/packaging/build_repo.py"), "--validate", "--json"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(val.returncode, 0, val.stderr or val.stdout)
        val_data = json.loads(val.stdout)
        self.assertTrue(val_data["ok"])
        self.assertEqual(len(val_data["packages"]), 10)

        dry = subprocess.run(
            [
                sys.executable,
                str(REPO_ROOT / "scripts/packaging/build_repo.py"),
                "--dry-run",
                "--gpg-key",
                "TESTKEY1234",
                "--json",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(dry.returncode, 0, dry.stderr or dry.stdout)
        dry_data = json.loads(dry.stdout)
        plan = dry_data["plan"]
        self.assertEqual(plan["packages"][0], "whitesur-icon-theme")
        self.assertEqual(plan["packages"][1], "kanso-release")
        self.assertEqual(plan["packages"][-1], "kanso-meta")
        self.assertTrue(plan["gpg_signing"])
        self.assertIn("--sign", plan["repo_add_command"])
        self.assertIn("kanso.db.tar.zst", " ".join(plan["repo_add_command"]))

    def test_build_plan_network_passthrough(self) -> None:
        plan = build_repo.build_plan(output_dir=Path("dist/kanso-repo"), network="host")
        self.assertEqual(plan["network"], "host")
        self.assertTrue(Path(plan["output_dir"]).is_absolute())
        self.assertTrue(Path(plan["repo_arch_dir"]).is_absolute())
        for step in plan["build_steps"]:
            self.assertIn("--network=host", step["command"])
            for arg in step["command"]:
                if arg.startswith("type=bind,source="):
                    src_path = arg.split("source=", 1)[1].split(",", 1)[0]
                    self.assertTrue(Path(src_path).is_absolute(), arg)
        default_plan = build_repo.build_plan(output_dir=Path("dist/kanso-repo"))
        self.assertIsNone(default_plan["network"])
        for step in default_plan["build_steps"]:
            self.assertFalse(any(a.startswith("--network") for a in step["command"]))

    def test_clean_source_export_keeps_nested_makefiles(self) -> None:
        # Regression: ignore_patterns("Makefile") matches at every depth and
        # silently dropped native/material/Makefile from package builds.
        with tempfile.TemporaryDirectory(prefix="kanso-export-test-") as tmp:
            root = Path(tmp)
            repo = root / "repo"
            (repo / "native/material").mkdir(parents=True)
            (repo / "Makefile").write_text("root\n")
            (repo / "native/material/Makefile").write_text("nested\n")
            (repo / "settings").mkdir()
            (repo / "settings/preferences.json").write_text("{}\n")
            dest = root / "dest"
            original = build_repo.REPO_ROOT
            build_repo.REPO_ROOT = repo
            try:
                build_repo._export_clean_source_tree(dest)
            finally:
                build_repo.REPO_ROOT = original
            self.assertFalse((dest / "Makefile").exists())
            self.assertEqual((dest / "native/material/Makefile").read_text(), "nested\n")
            self.assertFalse((dest / "settings/preferences.json").exists())

    def test_installed_channel_matches_signed_repo_and_unsigned_is_disabled(self):
        snippet = build_repo.generate_pacman_snippet(repo_url=build_repo.DEFAULT_R2_BASE_URL, signed=True)
        self.assertIn(snippet, (REPO_ROOT / "packaging/iso/pacman.conf").read_text())
        self.assertIn("SigLevel = Required TrustedOnly", snippet)
        dev = build_repo.generate_pacman_snippet(repo_url=build_repo.DEFAULT_R2_BASE_URL, signed=False)
        self.assertTrue(all(line.startswith("#") for line in dev.splitlines()))
        self.assertNotIn("TrustAll", dev)

    def test_package_licenses_and_runtime_skills(self):
        for name in build_repo.PACKAGE_ORDER:
            if name != "kanso-material":
                pkg = (build_repo.PACKAGING_ROOT / name / "PKGBUILD").read_text()
                self.assertIn("/usr/share/licenses/${pkgname}/LICENSE", pkg)
        shell = build_repo.PACKAGING_ROOT / "kanso-shell"
        self.assertIn("THIRD-PARTY.txt", (shell / "PKGBUILD").read_text())
        self.assertIn("LGPL-3.0-only", (shell / "THIRD-PARTY.txt").read_text())
        settings = (build_repo.PACKAGING_ROOT / "kanso-settings/PKGBUILD").read_text()
        self.assertIn("/.agents/skills/kanso-os", settings)
        self.assertNotIn("/.agents/skills/.", settings)

    def test_materialize_static_r2_repo_replaces_symlinks(self) -> None:
        with tempfile.TemporaryDirectory(prefix="kanso-r2-test-") as tmp:
            root = Path(tmp)
            arch_dir = root / "repo" / "x86_64"
            arch_dir.mkdir(parents=True)
            (arch_dir / "kanso-release-0.1.0-1-any.pkg.tar.zst").write_bytes(b"fake-pkg-bytes")

            # Create a stub repo-add that mimics pacman repo-add archive + symlink creation.
            stub = root / "fake-repo-add"
            stub.write_text(
                "#!/usr/bin/env bash\n"
                "set -euo pipefail\n"
                "db=\"$1\"\n"
                "dir=\"$(dirname \"$db\")\"\n"
                "printf 'db-payload' > \"$db\"\n"
                "printf 'files-payload' > \"${dir}/kanso.files.tar.zst\"\n"
                "ln -sf \"$(basename \"$db\")\" \"${dir}/kanso.db\"\n"
                "ln -sf \"kanso.files.tar.zst\" \"${dir}/kanso.files\"\n",
                encoding="utf-8",
            )
            stub.chmod(stub.stat().st_mode | stat.S_IXUSR)

            manifest = build_repo.materialize_static_repo(
                arch_dir,
                repo_url="https://repo.kanso-os.org",
                repo_add_bin=str(stub),
            )
            self.assertEqual(manifest["repo"], "kanso")
            self.assertEqual(manifest["packages"], ["kanso-release-0.1.0-1-any.pkg.tar.zst"])

            # Cloudflare R2 requires regular files, never symlinks.
            for alias in ("kanso.db", "kanso.files"):
                alias_path = arch_dir / alias
                self.assertTrue(alias_path.is_file())
                self.assertFalse(alias_path.is_symlink(), f"{alias} must be materialized as a regular file for R2")

            snippet = (root / "repo" / "pacman.conf.snippet").read_text(encoding="utf-8")
            self.assertIn("[kanso]", snippet)
            self.assertIn("https://repo.kanso-os.org/$arch", snippet)
            self.assertTrue((arch_dir / "manifest.json").is_file())

    def test_validator_rejects_dev_leak_and_bad_os_release(self) -> None:
        with tempfile.TemporaryDirectory(prefix="kanso-pkg-neg-") as tmp:
            copy_root = Path(tmp) / "kanso"
            shutil.copytree(build_repo.PACKAGING_ROOT, copy_root)

            # Inject a forbidden dev path into kanso-settings and break os-release ID.
            settings_pb = copy_root / "kanso-settings" / "PKGBUILD"
            settings_pb.write_text(
                settings_pb.read_text(encoding="utf-8") + "\n# leak test\n_leaked='tests/foo.py'\n",
                encoding="utf-8",
            )
            os_rel = copy_root / "kanso-release" / "os-release"
            os_rel.write_text(
                os_rel.read_text(encoding="utf-8").replace("ID=kanso", "ID=broken"),
                encoding="utf-8",
            )

            report = build_repo.validate_packaging_tree(copy_root)
            self.assertFalse(report["ok"])
            joined = "\n".join(report["errors"])
            self.assertIn("tests/", joined)
            self.assertIn("expected ID='kanso'", joined)


class TestKansoStoreCatalog(unittest.TestCase):
    def setUp(self) -> None:
        self.catalog = kanso_catalog.load_catalog()

    def test_catalog_validates_cleanly_via_library_and_cli(self) -> None:
        errors = kanso_catalog.validate_catalog(self.catalog)
        self.assertEqual(errors, [], f"Catalog validation failed: {errors}")

        cli = subprocess.run(
            [sys.executable, str(REPO_ROOT / "scripts/kanso_catalog.py"), "--validate", "--json"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(cli.returncode, 0, cli.stderr or cli.stdout)
        payload = json.loads(cli.stdout)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["store"], "org.kanso_os.Store")

    def test_curated_app_selection(self):
        apps = {item["id"]: item for item in self.catalog["items"] if item["lane"] == "pacman-curated"}
        self.assertFalse(apps.keys() & {
            "spotify", "vesktop", "ghostty", "nextcloud", "mission-center", "pinta",
            "protonup-qt", "prismlauncher", "foliate", "calibre",
        })
        self.assertEqual(apps["proton-vpn"]["package"], "proton-vpn-gtk-app")
        self.assertEqual(apps["okular"]["repo"], "extra")
        self.assertIn("ebook-tools", (REPO_ROOT / "packages/pacman.txt").read_text().splitlines())

    def test_three_lanes_and_user_storage_paths(self) -> None:
        self.assertEqual(set(self.catalog["lanes"].keys()), {"pacman-curated", "user-model", "user-runtime"})

        models = kanso_catalog.list_by_lane(self.catalog, "user-model")
        model_ids = {item["id"] for item in models}
        self.assertEqual(
            model_ids,
            {
                "whisper-base-en",
                "whisper-distil-large-v3",
                "whisper-base",
                "whisper-large-v3-turbo",
                "kokoro-82m-tts",
                "phonon-31m-tts",
            },
        )
        for item in models:
            self.assertTrue(
                item["install_path"].startswith("~/.local/share/kanso/"),
                item["install_path"],
            )
        families = {item.get("model_family") for item in models}
        self.assertEqual(families, {"whisper", "kokoro", "phonon"})

        # CLI harnesses use Lane 3 user-runtime under ~/.local/share/kanso/runtimes/,
        # except the Kanso-managed OpenClaw runtime (pinned installer + receipt).
        for harness in self.catalog["agent_harnesses"]:
            cli_slot = harness["slots"]["cli"]
            self.assertEqual(cli_slot["lane"], "user-runtime")
            if harness["id"] == "openclaw":
                self.assertEqual(cli_slot["install_path"], "~/.local/share/kanso/openclaw")
                self.assertEqual(cli_slot.get("managed_runtime"), "openclaw")
                self.assertEqual(harness["slots"]["desktop"].get("managed_runtime"), "openclaw")
            else:
                self.assertTrue(cli_slot["install_path"].startswith("~/.local/share/kanso/runtimes/"))

    def test_agent_harnesses_side_by_side_and_no_deprecated_gemini(self) -> None:
        harnesses = {h["id"]: h for h in self.catalog["agent_harnesses"]}
        self.assertEqual(
            set(harnesses.keys()),
            {"antigravity", "claude", "openai", "opencode", "openclaw"},
        )
        # OpenClaw is the last AI & Agents entry (Kanso-managed companion runtime);
        # Ollama remains intentionally excluded from Kanso Store.
        self.assertEqual(self.catalog["agent_harnesses"][-1]["id"], "openclaw")
        self.assertNotIn("ollama", harnesses)
        item_ids = {item["id"] for item in self.catalog["items"]}
        self.assertNotIn("ollama", item_ids)
        self.assertNotIn("openclaw-runtime", item_ids)

        # Every provider must expose side-by-side cli + desktop slots.
        for pid, entry in harnesses.items():
            self.assertIn("cli", entry["slots"], pid)
            self.assertIn("desktop", entry["slots"], pid)

        # Specific named slots from Kanso Store specification.
        self.assertEqual(harnesses["antigravity"]["name"], "Antigravity 2.0")
        self.assertEqual(harnesses["antigravity"]["slots"]["cli"]["command"], "agy")
        self.assertEqual(harnesses["claude"]["slots"]["cli"]["name"], "Claude Code")
        self.assertEqual(harnesses["claude"]["slots"]["desktop"]["name"], "Claude Desktop")
        self.assertEqual(harnesses["openai"]["slots"]["cli"]["name"], "Codex")
        self.assertEqual(harnesses["openai"]["slots"]["desktop"]["name"], "ChatGPT Desktop")
        self.assertEqual(harnesses["opencode"]["name"], "OpenCode 2.0")

        # Deprecated Gemini CLI must never appear anywhere in the catalog.
        raw = (REPO_ROOT / "packages" / "kanso-catalog.json").read_text(encoding="utf-8")
        self.assertNotRegex(raw, kanso_catalog.DEPRECATED_HARNESS_RE)

    def test_update_channels_strictly_separate_official_pacman_and_optin_aur(self) -> None:
        channels = self.catalog["update_channels"]
        official = channels["official_pacman"]
        aur = channels["community_aur"]

        self.assertFalse(official["uses_aur"])
        self.assertFalse(official["opt_in"])
        self.assertTrue(official["enabled_by_default"])
        self.assertNotIn("aur", official["repositories"])
        self.assertIn("kanso", official["repositories"])

        self.assertTrue(aur["uses_aur"])
        self.assertTrue(aur["opt_in"])
        self.assertFalse(aur["enabled_by_default"])

        # Negative validation: mixing AUR into official_pacman or adding Gemini CLI must fail.
        mutated = copy.deepcopy(self.catalog)
        mutated["items"].append({
            "id": "bad-aur-mix",
            "name": "Gemini CLI",
            "lane": "pacman-curated",
            "update_channel": "official_pacman",
            "package": "gemini-cli-bin",
            "repo": "aur",
        })
        errors = kanso_catalog.validate_catalog(mutated)
        joined = "\n".join(errors)
        self.assertIn("community_aur", joined)
        self.assertIn("Gemini CLI", joined)


if __name__ == "__main__":
    unittest.main()
