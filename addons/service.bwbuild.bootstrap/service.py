# -*- coding: utf-8 -*-
"""Offline first-run bootstrapper for Kodi-Bw.

Extracts resources/seed.zip into special://home/ once per profile, enables
all seeded add-ons via JSON-RPC, ensures skin.bwumbrestuary is active, and
reloads the skin so widgets and settings apply immediately.
"""

from __future__ import annotations

import json
import os
import time
import zipfile
from pathlib import Path

import xbmc
import xbmcaddon
import xbmcgui
import xbmcvfs

ADDON = xbmcaddon.Addon()
ADDON_ID = ADDON.getAddonInfo("id")
ADDON_PATH = Path(xbmcvfs.translatePath(ADDON.getAddonInfo("path")))
SEED_ZIP = ADDON_PATH / "resources" / "seed.zip"
HOME_DIR = Path(xbmcvfs.translatePath("special://home/"))
USERDATA_DIR = Path(xbmcvfs.translatePath("special://masterprofile/"))
SENTINEL_PATH = USERDATA_DIR / ".bw_seeded.json"
TARGET_SKIN = "skin.bwumbrestuary"

# Never overwrite these if the user already has existing credentials/state.
PRESERVE_IF_EXISTS = {
    "userdata/addon_data/plugin.video.umbrella/settings.xml",
    "userdata/addon_data/plugin.video.umbrella/traktcache.db",
    "userdata/addon_data/plugin.video.umbrella/cache.db",
    "userdata/addon_data/plugin.program.bwbuild/settings.xml",
}


def log(msg: str, level: int = xbmc.LOGINFO) -> None:
    xbmc.log(f"[{ADDON_ID}] {msg}", level)


def jsonrpc(method: str, params: dict | None = None) -> dict:
    payload = {"jsonrpc": "2.0", "id": 1, "method": method}
    if params is not None:
        payload["params"] = params
    try:
        raw = xbmc.executeJSONRPC(json.dumps(payload))
        return json.loads(raw)
    except Exception as exc:
        log(f"JSON-RPC {method} failed: {exc}", xbmc.LOGWARNING)
        return {}


def read_seed_version() -> str:
    ver_file = ADDON_PATH / "resources" / "seed_version.txt"
    if ver_file.exists():
        return ver_file.read_text(encoding="utf-8").strip() or "1.0.0"
    return ADDON.getAddonInfo("version") or "1.0.0"


def already_seeded(seed_version: str) -> bool:
    if not SENTINEL_PATH.exists():
        return False
    try:
        data = json.loads(SENTINEL_PATH.read_text(encoding="utf-8"))
        return data.get("seed_version") == seed_version
    except Exception:
        return False


def safe_extract_seed(seed_zip: Path, dest_home: Path, progress: xbmcgui.DialogProgressBG) -> list[str]:
    """Extract seed.zip safely into special://home/ and return discovered addon IDs."""
    addon_ids: set[str] = set()
    dest_resolved = dest_home.resolve()

    with zipfile.ZipFile(seed_zip, "r") as zf:
        members = [m for m in zf.infolist() if m.filename and not m.filename.endswith("/")]
        total = max(len(members), 1)
        for idx, info in enumerate(members, 1):
            rel = info.filename.replace("\\", "/").lstrip("/")
            if not rel or ".." in Path(rel).parts:
                continue

            parts = Path(rel).parts
            if len(parts) >= 2 and parts[0] == "addons":
                addon_ids.add(parts[1])

            out_path = (dest_resolved / rel).resolve()
            if not str(out_path).startswith(str(dest_resolved) + os.sep):
                continue

            # Preserve existing user credentials on in-place upgrades
            if rel in PRESERVE_IF_EXISTS and out_path.exists():
                continue

            out_path.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info, "r") as src, open(out_path, "wb") as dst:
                dst.write(src.read())

            if idx % 25 == 0 or idx == total:
                pct = min(85, int((idx / total) * 85))
                progress.update(pct, "Kodi-Bw Setup", f"Installing build files ({idx}/{total})...")

    return sorted(addon_ids)


def enable_addons(addon_ids: list[str], monitor: xbmc.Monitor) -> None:
    xbmc.executebuiltin("UpdateLocalAddons")
    if monitor.waitForAbort(2.0):
        return
    for aid in addon_ids:
        if monitor.abortRequested():
            return
        jsonrpc("Addons.SetAddonEnabled", {"addonid": aid, "enabled": True})


def ensure_skin_active() -> None:
    resp = jsonrpc("Settings.GetSettingValue", {"setting": "lookandfeel.skin"})
    current = resp.get("result", {}).get("value")
    if current != TARGET_SKIN:
        jsonrpc("Settings.SetSettingValue", {"setting": "lookandfeel.skin", "value": TARGET_SKIN})


def run() -> None:
    seed_version = read_seed_version()
    if already_seeded(seed_version):
        return

    if not SEED_ZIP.exists():
        log(f"No seed archive found at {SEED_ZIP}; skipping bootstrap.", xbmc.LOGWARNING)
        return

    monitor = xbmc.Monitor()
    # Let Kodi finish initializing core services/GUI before writing userdata
    if monitor.waitForAbort(2.0):
        return

    progress = xbmcgui.DialogProgressBG()
    progress.create("Kodi-Bw Setup", "Preparing first-time setup...")
    try:
        log(f"Starting offline first-run seed (version={seed_version}) from {SEED_ZIP}")
        addon_ids = safe_extract_seed(SEED_ZIP, HOME_DIR, progress)

        progress.update(90, "Kodi-Bw Setup", "Enabling add-ons...")
        enable_addons(addon_ids, monitor)

        progress.update(96, "Kodi-Bw Setup", "Applying skin and settings...")
        ensure_skin_active()

        SENTINEL_PATH.parent.mkdir(parents=True, exist_ok=True)
        SENTINEL_PATH.write_text(
            json.dumps(
                {
                    "seed_version": seed_version,
                    "seeded_at": int(time.time()),
                    "addons_enabled": len(addon_ids),
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        progress.update(100, "Kodi-Bw Setup", "Setup complete!")
        log(f"Offline first-run seed complete ({len(addon_ids)} add-ons enabled).")
    except Exception as exc:
        log(f"Bootstrap failed: {exc}", xbmc.LOGERROR)
        xbmcgui.Dialog().notification("Kodi-Bw Setup", f"Setup error: {exc}", xbmcgui.NOTIFICATION_ERROR, 6000)
        return
    finally:
        progress.close()

    xbmc.executebuiltin("ReloadSkin()")
    xbmcgui.Dialog().notification(
        "Kodi-Bw Ready",
        "All settings applied. Sign in to Trakt & Real-Debrid when ready.",
        xbmcgui.NOTIFICATION_INFO,
        6000,
    )


if __name__ == "__main__":
    run()
