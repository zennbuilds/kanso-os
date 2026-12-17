#!/usr/bin/env python3
"""Declarative 3-lane catalog loader and validator for Kanso Store (org.kanso_os.Store)."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import sys
from typing import Any

import kanso_paths

REPO_ROOT = kanso_paths.share_root()
DEFAULT_CATALOG_PATH = kanso_paths.catalog_file(repo=REPO_ROOT)

STORE_APP_ID = "org.kanso_os.Store"
REQUIRED_LANES = ("pacman-curated", "user-model", "user-runtime")
REQUIRED_UPDATE_CHANNELS = ("official_pacman", "community_aur", "user_managed")
REQUIRED_AGENT_PROVIDERS = ("antigravity", "claude", "openai", "opencode")
REQUIRED_MODEL_IDS = (
    "whisper-base-en",
    "whisper-distil-large-v3",
    "whisper-base",
    "whisper-large-v3-turbo",
    "kokoro-82m-tts",
    "phonon-31m-tts",
)

USER_MODEL_PREFIXES = (
    "~/.local/share/kanso/models/",
    "~/.local/share/kanso/speech/models/",
    "~/.local/share/kanso/voice",
)
USER_RUNTIME_PREFIX = "~/.local/share/kanso/runtimes/"
USER_RUNTIME_ALLOWED_PREFIXES = (
    "~/.local/share/kanso/runtimes/",
    "~/.local/share/Antigravity-x64",
    "~/.local/share/chatgpt",
    # Kanso-managed OpenClaw runtime (pinned installer + receipt live here;
    # see kanso_store_backend._install_managed_openclaw).
    "~/.local/share/kanso/openclaw",
)

# Deprecated or legacy tokens forbidden in Kanso Store catalog definitions.
DEPRECATED_HARNESS_RE = re.compile(r"\b(gemini[\s_-]*cli|gemini)\b", re.IGNORECASE)
VALID_PKG_RE = re.compile(r"^[a-z0-9][a-z0-9@._+-]{0,127}$")
FORBIDDEN_LEGACY_IDS = (
    "dev.zen_dotfiles",
    "org.zen_desktop",
    "zen-dotfiles",
    "zen-desktop",
    "zen-openclaw",
    "zen-shell",
)


def load_catalog(path: Path = DEFAULT_CATALOG_PATH) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict):
        raise ValueError("Catalog root must be a JSON object.")
    return data


def _check_channel_alignment(
    entry_label: str,
    entry: dict[str, Any],
    channels: dict[str, Any],
    errors: list[str],
) -> None:
    channel_id = entry.get("update_channel")
    if channel_id not in channels:
        errors.append(f"{entry_label}: unknown update_channel {channel_id!r}")
        return
    repo = entry.get("repo")
    if repo == "aur":
        if channel_id != "community_aur":
            errors.append(
                f"{entry_label}: AUR package must use update_channel='community_aur', got {channel_id!r}"
            )
        if entry.get("opt_in_required") is not True:
            errors.append(f"{entry_label}: AUR package must set opt_in_required=true")
    elif channel_id == "official_pacman" and repo not in ("core", "extra", "multilib", "kanso"):
        errors.append(
            f"{entry_label}: official_pacman entry has non-official repo {repo!r}"
        )


def _is_valid_user_model_path(install_path: str) -> bool:
    return any(
        install_path == prefix or install_path.startswith(prefix)
        for prefix in USER_MODEL_PREFIXES
    )


def validate_catalog(
    catalog: dict[str, Any],
    *,
    repo_root: Path | None = REPO_ROOT,
) -> list[str]:
    """Validate the Kanso Store catalog and return a list of error strings."""
    errors: list[str] = []

    if catalog.get("schema_version") != 1:
        errors.append(f"Expected schema_version=1, got {catalog.get('schema_version')!r}")

    store = catalog.get("store")
    if not isinstance(store, dict):
        errors.append("Missing 'store' metadata object.")
    else:
        if store.get("app_id") != STORE_APP_ID:
            errors.append(f"store.app_id must be {STORE_APP_ID!r}, got {store.get('app_id')!r}")
        if store.get("name") != "Kanso Store":
            errors.append(f"store.name must be 'Kanso Store', got {store.get('name')!r}")
        polkit = store.get("polkit_action", "")
        if not str(polkit).startswith("org.kanso_os."):
            errors.append(f"store.polkit_action must use org.kanso_os.* namespace, got {polkit!r}")

    # Validate explicit separation of official pacman vs opt-in Community AUR update channels.
    channels = catalog.get("update_channels")
    if not isinstance(channels, dict):
        errors.append("Missing 'update_channels' object.")
        channels = {}
    else:
        for ch_name in REQUIRED_UPDATE_CHANNELS:
            if ch_name not in channels:
                errors.append(f"Missing required update channel {ch_name!r}")
        official = channels.get("official_pacman")
        if isinstance(official, dict):
            if official.get("uses_aur") is not False:
                errors.append("update_channels.official_pacman must set uses_aur=false")
            if official.get("opt_in") is not False:
                errors.append("update_channels.official_pacman must set opt_in=false")
            if official.get("enabled_by_default") is not True:
                errors.append("update_channels.official_pacman must set enabled_by_default=true")
            repos = official.get("repositories", [])
            if "aur" in repos:
                errors.append("update_channels.official_pacman must never include 'aur'")
            if "kanso" not in repos:
                errors.append("update_channels.official_pacman must include 'kanso'")
        aur = channels.get("community_aur")
        if isinstance(aur, dict):
            if aur.get("uses_aur") is not True:
                errors.append("update_channels.community_aur must set uses_aur=true")
            if aur.get("opt_in") is not True:
                errors.append("update_channels.community_aur must set opt_in=true")
            if aur.get("enabled_by_default") is not False:
                errors.append("update_channels.community_aur must set enabled_by_default=false")

    # Validate 3 lanes.
    lanes = catalog.get("lanes")
    if not isinstance(lanes, dict):
        errors.append("Missing 'lanes' object.")
        lanes = {}
    else:
        for lane_name in REQUIRED_LANES:
            if lane_name not in lanes:
                errors.append(f"Missing required lane {lane_name!r}")
        if isinstance(lanes.get("user-model"), dict):
            if lanes["user-model"].get("requires_root") is not False:
                errors.append("lanes.user-model.requires_root must be false")
        if isinstance(lanes.get("user-runtime"), dict):
            if lanes["user-runtime"].get("install_root") != "~/.local/share/kanso/runtimes":
                errors.append("lanes.user-runtime.install_root must be '~/.local/share/kanso/runtimes'")
            if lanes["user-runtime"].get("requires_root") is not False:
                errors.append("lanes.user-runtime.requires_root must be false")

    lane_counts: dict[str, int] = {lane: 0 for lane in REQUIRED_LANES}

    # Validate Agent Harnesses (Antigravity 2.0, Claude, OpenAI/ChatGPT, OpenCode 2.0, OpenClaw last).
    harnesses = catalog.get("agent_harnesses")
    if not isinstance(harnesses, list):
        errors.append("Missing 'agent_harnesses' list.")
        harnesses = []

    seen_providers: set[str] = set()
    for harness in harnesses:
        if not isinstance(harness, dict):
            errors.append("Each agent_harnesses entry must be an object.")
            continue
        pid = harness.get("id", "")
        if not pid:
            errors.append("Agent harness entry missing 'id'.")
            continue
        if pid in seen_providers:
            errors.append(f"Duplicate agent harness provider id {pid!r}")
        seen_providers.add(pid)
        if pid in ("ollama",):
            errors.append(f"agent_harnesses must NOT include {pid!r} (excluded from Kanso Store).")
        # OpenClaw is included (last) as a Kanso-managed runtime: its slots
        # carry managed_runtime="openclaw" and delegate to the pinned
        # OpenClaw installer instead of the generic npm runtime installer.

        slots = harness.get("slots")
        if not isinstance(slots, dict):
            errors.append(f"agent_harnesses[{pid}]: missing 'slots' object")
            continue
        for slot_key in ("cli", "desktop"):
            slot = slots.get(slot_key)
            if not isinstance(slot, dict):
                errors.append(f"agent_harnesses[{pid}]: missing side-by-side '{slot_key}' slot")
                continue
            lane = slot.get("lane")
            if lane not in lanes:
                errors.append(f"agent_harnesses[{pid}].slots.{slot_key}: invalid lane {lane!r}")
            else:
                lane_counts[lane] = lane_counts.get(lane, 0) + 1
            if lane == "user-runtime":
                path_val = str(slot.get("install_path", ""))
                if not any(path_val == p or path_val.startswith(p) for p in USER_RUNTIME_ALLOWED_PREFIXES):
                    errors.append(
                        f"agent_harnesses[{pid}].slots.{slot_key}: user-runtime install_path "
                        f"must start with {USER_RUNTIME_PREFIX!r} or an approved user app root, got {path_val!r}"
                    )
            _check_channel_alignment(
                f"agent_harnesses[{pid}].slots.{slot_key}", slot, channels, errors
            )
            slot_pkg = slot.get("package")
            if slot_pkg is not None and (not isinstance(slot_pkg, str) or not VALID_PKG_RE.fullmatch(slot_pkg)):
                errors.append(
                    f"agent_harnesses[{pid}].slots.{slot_key}: invalid package name syntax {slot_pkg!r}"
                )

        if pid == "antigravity":
            cli_cmd = (slots or {}).get("cli", {}).get("command")
            if cli_cmd != "agy":
                errors.append(f"agent_harnesses[antigravity].slots.cli.command must be 'agy', got {cli_cmd!r}")

    for required_provider in REQUIRED_AGENT_PROVIDERS:
        if required_provider not in seen_providers:
            errors.append(f"Missing required agent harness provider {required_provider!r}")

    # Validate catalog items across lanes.
    items = catalog.get("items")
    if not isinstance(items, list) or not items:
        errors.append("Missing or empty 'items' list.")
        items = []

    seen_item_ids: set[str] = set()
    model_families: set[str] = set()

    for item in items:
        if not isinstance(item, dict):
            errors.append("Each catalog item must be an object.")
            continue
        item_id = item.get("id", "")
        if not item_id:
            errors.append("Catalog item missing 'id'.")
            continue
        if item_id in seen_item_ids:
            errors.append(f"Duplicate catalog item id {item_id!r}")
        seen_item_ids.add(item_id)
        if item_id in ("ollama", "openclaw", "openclaw-runtime"):
            errors.append(f"items must NOT include {item_id!r} (excluded from Kanso Store).")

        lane = item.get("lane")
        if lane not in lanes:
            errors.append(f"items[{item_id}]: invalid lane {lane!r}")
            continue
        lane_counts[lane] = lane_counts.get(lane, 0) + 1
        _check_channel_alignment(f"items[{item_id}]", item, channels, errors)

        if lane == "pacman-curated":
            # Every curated desktop app must carry complete, launchable metadata:
            # the Store's Open button and installed-state detection depend on it.
            for field in ("category", "summary", "package", "repo", "desktop_id", "command"):
                value = item.get(field)
                if not isinstance(value, str) or not value.strip():
                    errors.append(f"items[{item_id}]: pacman-curated entry requires a non-empty {field!r}")
            pkg = item.get("package")
            if isinstance(pkg, str) and pkg.strip() and not VALID_PKG_RE.fullmatch(pkg):
                errors.append(f"items[{item_id}]: invalid package name syntax {pkg!r}")
            desktop_id = item.get("desktop_id")
            if isinstance(desktop_id, str) and desktop_id and not desktop_id.endswith(".desktop"):
                errors.append(f"items[{item_id}]: desktop_id must end with '.desktop', got {desktop_id!r}")
            if item.get("update_channel") == "official_pacman" and item.get("opt_in_required") is True:
                errors.append(f"items[{item_id}]: official_pacman entry must NOT set opt_in_required=true")

        if lane == "user-model":
            install_path = str(item.get("install_path", ""))
            if not _is_valid_user_model_path(install_path):
                errors.append(
                    f"items[{item_id}]: user-model install_path must be under Kanso user storage, "
                    f"got {install_path!r}"
                )
            family = item.get("model_family")
            if family:
                model_families.add(str(family))
        elif lane == "user-runtime":
            install_path = str(item.get("install_path", ""))
            if not install_path.startswith(USER_RUNTIME_PREFIX):
                errors.append(
                    f"items[{item_id}]: user-runtime install_path must start with "
                    f"{USER_RUNTIME_PREFIX!r}, got {install_path!r}"
                )

        # Cross-check pinned manifests if present in the repo.
        manifest_rel = item.get("manifest")
        if manifest_rel and repo_root is not None:
            manifest_path = repo_root / manifest_rel
            if Path(manifest_rel).parent == Path("packages"):
                manifest_path = kanso_paths.manifest_file(Path(manifest_rel).name, repo=repo_root)
            if not manifest_path.is_file():
                errors.append(f"items[{item_id}]: referenced manifest not found: {manifest_rel}")
            else:
                manifest_data = json.loads(manifest_path.read_text(encoding="utf-8"))
                if "version" in item and manifest_data.get("version") != item["version"]:
                    errors.append(
                        f"items[{item_id}]: version {item['version']!r} != "
                        f"{manifest_rel} version {manifest_data.get('version')!r}"
                    )
                if "revision" in item and manifest_data.get("revision") != item["revision"]:
                    errors.append(
                        f"items[{item_id}]: revision {item['revision']!r} != "
                        f"{manifest_rel} revision {manifest_data.get('revision')!r}"
                    )

    for lane_name, count in lane_counts.items():
        if count == 0:
            errors.append(f"Lane {lane_name!r} has zero entries in catalog.")

    for required_family in ("whisper", "kokoro", "phonon"):
        if required_family not in model_families:
            errors.append(f"Lane 'user-model' must include {required_family!r} model entries.")

    for req_model in REQUIRED_MODEL_IDS:
        if req_model not in seen_item_ids:
            errors.append(f"Missing required synced model {req_model!r} in catalog items.")

    # Global hygiene checks: no deprecated Gemini CLI, no legacy internal Zen identifiers.
    serialized = json.dumps(catalog)
    if DEPRECATED_HARNESS_RE.search(serialized):
        errors.append("Catalog must NOT reference deprecated Gemini CLI.")
    for legacy in FORBIDDEN_LEGACY_IDS:
        if legacy in serialized:
            errors.append(f"Catalog must NOT reference legacy internal identifier {legacy!r}.")

    return errors


def list_by_lane(catalog: dict[str, Any], lane: str) -> list[dict[str, Any]]:
    return [item for item in catalog.get("items", []) if item.get("lane") == lane]


def list_by_update_channel(catalog: dict[str, Any], channel: str) -> list[dict[str, Any]]:
    return [item for item in catalog.get("items", []) if item.get("update_channel") == channel]


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--catalog",
        type=Path,
        default=DEFAULT_CATALOG_PATH,
        help="Path to kanso-catalog.json",
    )
    parser.add_argument("--validate", action="store_true", help="Validate the catalog and exit non-zero on error.")
    parser.add_argument("--summary", action="store_true", help="Print a summary of lanes, harnesses, and channels.")
    parser.add_argument("--lane", choices=REQUIRED_LANES, help="Filter catalog items by lane.")
    parser.add_argument("--json", action="store_true", help="Emit machine-readable JSON output.")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        catalog = load_catalog(args.catalog)
    except (OSError, ValueError) as exc:
        print(f"Failed to load catalog {args.catalog}: {exc}", file=sys.stderr)
        return 1

    errors = validate_catalog(catalog)
    if args.validate or (not args.summary and not args.lane):
        if errors:
            if args.json:
                print(json.dumps({"ok": False, "errors": errors}, indent=2))
            else:
                print("Kanso Store catalog validation FAILED:", file=sys.stderr)
                for err in errors:
                    print(f"  - {err}", file=sys.stderr)
            return 1
        if args.validate and not args.summary and not args.lane:
            payload = {
                "ok": True,
                "store": catalog["store"]["app_id"],
                "lanes": list(catalog["lanes"].keys()),
                "agent_harnesses": [h["id"] for h in catalog["agent_harnesses"]],
                "items_count": len(catalog["items"]),
            }
            if args.json:
                print(json.dumps(payload, indent=2))
            else:
                print(
                    f"Validated {args.catalog}: {payload['store']} "
                    f"({len(payload['lanes'])} lanes, {len(payload['agent_harnesses'])} agent harnesses, "
                    f"{payload['items_count']} items)"
                )
            return 0

    if args.lane:
        matched = list_by_lane(catalog, args.lane)
        if args.json:
            print(json.dumps(matched, indent=2))
        else:
            for item in matched:
                print(f"{item['id']}: {item['name']} ({item['update_channel']})")
        return 0

    if args.summary:
        summary = {
            "store": catalog["store"],
            "lanes": {lane: len(list_by_lane(catalog, lane)) for lane in REQUIRED_LANES},
            "update_channels": {
                ch: {
                    "opt_in": catalog["update_channels"][ch]["opt_in"],
                    "uses_aur": catalog["update_channels"][ch]["uses_aur"],
                    "items": len(list_by_update_channel(catalog, ch)),
                }
                for ch in REQUIRED_UPDATE_CHANNELS
            },
            "agent_harnesses": [
                {
                    "id": h["id"],
                    "name": h["name"],
                    "cli": h["slots"]["cli"]["name"],
                    "desktop": h["slots"]["desktop"]["name"],
                }
                for h in catalog["agent_harnesses"]
            ],
        }
        if args.json:
            print(json.dumps(summary, indent=2))
        else:
            print(f"{summary['store']['name']} ({summary['store']['app_id']})")
            print("Lanes:", ", ".join(f"{k}={v}" for k, v in summary["lanes"].items()))
            print("Agent harnesses:")
            for h in summary["agent_harnesses"]:
                print(f"  - {h['name']}: CLI={h['cli']} | Desktop={h['desktop']}")
        return 0

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
