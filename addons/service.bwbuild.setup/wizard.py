import json
import os
import shutil
import sqlite3
import sys
import threading
import time
import xml.etree.ElementTree as ET
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

import requests
import xbmc
import xbmcaddon
import xbmcgui
import xbmcvfs

ADDON_ID = "service.bwbuild.setup"
UMBRELLA_ID = "plugin.video.umbrella"
COCO_ID = "script.module.cocoscrapers"
SETUP_VERSION = "2.5.2"

# Exact Umbrella OAuth endpoints & public client credentials
TRAKT_AUTH_URL = "https://auth.trakt.tv"
TRAKT_API_URL = "https://api.trakt.tv"
TRAKT_CLIENT_ID = "87e3f055fc4d8fcfd96e61a47463327ca877c51e8597b448e132611c5a677b13"
TRAKT_CLIENT_SECRET = "4a1957a52d5feb98fafde53193e51f692fa9bdcd0cc13cf44a5e39975539edf0"
TRAKT_TOKEN_PROP = "umbrella.trakt.access_token"

RD_OAUTH_URL = "https://api.real-debrid.com/oauth/v2/"
RD_REST_URL = "https://api.real-debrid.com/rest/1.0/"
RD_OPEN_CLIENT_ID = "X245A4XAIBGVM"

HOME_MIRROR_ADDONS = (
    "plugin.video.umbrella",
    "script.module.cocoscrapers",
    "plugin.program.bwbuild",
    "plugin.program.umbrellahelper",
)

ACTION_BACK_IDS = (9, 10, 92, 110)


def log(msg, level=xbmc.LOGINFO):
    xbmc.log(f"[{ADDON_ID}] {msg}", level)


def translate(path):
    return xbmcvfs.translatePath(path)


def addon_path():
    return translate(xbmcaddon.Addon(ADDON_ID).getAddonInfo("path"))


def umbrella_data_dir():
    return translate(f"special://profile/addon_data/{UMBRELLA_ID}/")


def setup_marker_path():
    return translate("special://masterprofile/.bw_setup_done")


def get_umbrella_setting(key):
    try:
        val = xbmcaddon.Addon(UMBRELLA_ID).getSetting(key)
        if val is not None:
            return val.strip()
    except Exception:
        pass
    try:
        settings_xml = os.path.join(umbrella_data_dir(), "settings.xml")
        if os.path.isfile(settings_xml):
            root = ET.parse(settings_xml).getroot()
            for elem in root.findall("setting"):
                if elem.attrib.get("id") == key:
                    return (elem.text or "").strip()
    except Exception:
        pass
    return ""


def set_umbrella_setting(key, value):
    try:
        xbmcaddon.Addon(UMBRELLA_ID).setSetting(key, str(value))
        return True
    except Exception as exc:
        log(f"set_umbrella_setting({key}) failed: {exc}", xbmc.LOGWARNING)
        return False


def is_any_dialog_open():
    try:
        return xbmcgui.getCurrentWindowDialogId() != 9999
    except Exception:
        return False


def make_qr_png(url, prefix):
    """Generate a fresh QR PNG using Umbrella's bundled pure-Python segno library."""
    try:
        u_home = translate(f"special://home/addons/{UMBRELLA_ID}")
        u_xbmc = translate(f"special://xbmc/addons/{UMBRELLA_ID}")
        for p in (u_home, u_xbmc):
            if os.path.isdir(p) and p not in sys.path:
                sys.path.insert(0, p)
        from resources.lib.externals import segno

        temp_dir = translate("special://temp/")
        os.makedirs(temp_dir, exist_ok=True)
        # Timestamped filename prevents Kodi texture cache from showing a stale QR image
        dest = os.path.join(temp_dir, f"{prefix}_{int(time.time() * 1000)}.png")
        qr = segno.make(url, micro=False)
        qr.save(dest, scale=14, border=2)
        return dest
    except Exception as exc:
        log(f"QR generation failed ({exc}); continuing with text code only.", xbmc.LOGWARNING)
        return ""


class QrAuthDialog(xbmcgui.WindowXMLDialog):
    """Modal Kodi-Bw QR authorization dialog driven cleanly by a background polling worker."""

    def __init__(self, *args, **kwargs):
        self.heading = kwargs.get("heading", "Kodi-Bw Setup")
        self.body = kwargs.get("body", "")
        self.qr_path = kwargs.get("qr_path", "")
        self.icon_path = kwargs.get("icon_path", "")
        self.poll_fn = kwargs.get("poll_fn")
        self.canceled = False
        self.result = None
        self.error = None
        self._worker = None
        super().__init__()

    def onInit(self):
        self.setProperty("bw.heading", self.heading)
        self.setProperty("bw.qr", self.qr_path)
        self.setProperty("bw.icon", self.icon_path)
        self.update_body(self.body)
        self.update_progress(100)
        if self.poll_fn and self._worker is None:
            self._worker = threading.Thread(target=self._run_worker, daemon=True)
            self._worker.start()

    def _run_worker(self):
        try:
            self.result = self.poll_fn(self)
        except Exception as exc:
            self.error = str(exc)
            log(f"QR auth worker error: {exc}", xbmc.LOGERROR)
        finally:
            self.close()

    def update_body(self, text):
        try:
            self.getControl(101).setText(text)
        except Exception:
            pass

    def update_progress(self, percent):
        try:
            self.getControl(104).setPercent(max(0, min(100, int(percent))))
        except Exception:
            pass

    def onClick(self, controlId):
        if controlId == 102:
            self.canceled = True
            self.close()

    def onAction(self, action):
        if action.getId() in ACTION_BACK_IDS:
            self.canceled = True
            self.close()


def ensure_home_addons():
    xbmc_addons = translate("special://xbmc/addons/")
    home_addons = translate("special://home/addons/")
    os.makedirs(home_addons, exist_ok=True)
    copied = []
    for addon_id in HOME_MIRROR_ADDONS:
        dst = os.path.join(home_addons, addon_id)
        src = os.path.join(xbmc_addons, addon_id)
        if not os.path.isdir(dst) and os.path.isdir(src):
            try:
                shutil.copytree(src, dst)
                copied.append(addon_id)
            except Exception as exc:
                log(f"Failed mirroring {addon_id} to home/addons: {exc}", xbmc.LOGWARNING)
    return copied


def ensure_cocoscrapers_configured():
    desired = {
        "provider.external.enabled": "true",
        "external_provider.name": "cocoscrapers",
        "external_provider.module": COCO_ID,
    }
    for k, v in desired.items():
        if get_umbrella_setting(k) != v:
            set_umbrella_setting(k, v)


def wait_for_initialization(monitor):
    prog = xbmcgui.DialogProgress()
    prog.create(
        "Kodi-Bw Setup",
        "Please wait while Kodi-Bw finishes configuring your build...",
    )
    try:
        prog.update(20, "Checking Kodi-Bw configuration files...")
        u_dir = umbrella_data_dir()
        u_settings = os.path.join(u_dir, "settings.xml")
        for _ in range(16):
            if os.path.isfile(u_settings):
                break
            if monitor.waitForAbort(0.5) or prog.iscanceled():
                return False

        prog.update(45, "Verifying Umbrella and CocoScrapers modules...")
        copied = ensure_home_addons()
        if copied:
            log(f"Mirrored to special://home/addons/: {copied}")
            xbmc.executebuiltin("UpdateLocalAddons")
            if monitor.waitForAbort(1.5):
                return False

        for _ in range(16):
            has_u = xbmc.getCondVisibility(f"System.HasAddon({UMBRELLA_ID})")
            has_c = xbmc.getCondVisibility(f"System.HasAddon({COCO_ID})")
            if has_u and has_c:
                break
            if monitor.waitForAbort(0.5) or prog.iscanceled():
                return False

        prog.update(70, "Verifying CocoScrapers provider settings...")
        ensure_cocoscrapers_configured()

        prog.update(85, "Waiting for background services to settle...")
        menu_db = os.path.join(u_dir, "menu.db")
        providers_db = os.path.join(u_dir, "providers.db")
        start = time.time()
        while time.time() - start < 10.0:
            if os.path.isfile(menu_db) or os.path.isfile(providers_db):
                monitor.waitForAbort(1.0)
                break
            if monitor.waitForAbort(0.5) or prog.iscanceled():
                return False

        prog.update(100, "Ready for account setup!")
        monitor.waitForAbort(0.4)
        return True
    finally:
        prog.close()


def _trakt_qr_url(device_data):
    if device_data.get("verification_url_complete"):
        return device_data["verification_url_complete"]
    parsed = urlparse(device_data.get("verification_url", "https://trakt.tv/activate"))
    query = dict(parse_qsl(parsed.query))
    query["code"] = device_data.get("user_code", "")
    return urlunparse(parsed._replace(query=urlencode(query)))


def show_welcome(dialog):
    """Display the KODI BW Media Center welcome screen before account authorization."""
    dialog.ok(
        "Welcome to KODI BW Media Center",
        "Welcome to [B]KODI BW Media Center[/B]!\n\n"
        "This build relies heavily on [B]TRAKT.tv[/B] (free) for tracking your shows, "
        "watchlist, and Recent Episodes, and [B]Real-Debrid.com[/B] (paid) for fast, "
        "high-quality streams.\n\n"
        "It is strongly recommended that you have access to both services ready on your "
        "phone or browser before proceeding.",
    )


def run_trakt_step(monitor, dialog, force_prompt=False):
    """Native Trakt OAuth Device Code flow — zero overlapping Umbrella dialogs."""
    if get_umbrella_setting("trakt.user.token") and not force_prompt:
        log("Trakt already authorized; skipping step.")
        return True

    icon = os.path.join(addon_path(), "icon.png")
    headers = {
        "Content-Type": "application/json",
        "trakt-api-key": TRAKT_CLIENT_ID,
        "trakt-api-version": "2",
    }

    while not monitor.abortRequested():
        existing = get_umbrella_setting("trakt.user.token")
        if existing:
            user = get_umbrella_setting("trakt.user.name") or "your account"
            if dialog.yesno(
                "Kodi-Bw Setup (1 of 2) — Trakt",
                f"Trakt is already connected as [B]{user}[/B].\n\nKeep this account or re-authorize?",
                nolabel="Re-authorize",
                yeslabel="Keep Account",
            ):
                return True

        go = dialog.yesno(
            "KODI BW Setup (Step 1 of 2) — TRAKT.tv",
            "Connect your [B]TRAKT.tv[/B] (free) account so your shows, watched progress, and Recent Episodes populate automatically.\n\n"
            "Have your phone or browser ready to scan a QR code or visit [B]trakt.tv/activate[/B].",
            nolabel="Skip for now",
            yeslabel="Authorize Now",
            defaultbutton=xbmcgui.DLG_YESNO_YES_BTN,
        )
        if not go:
            log("User skipped Trakt setup.")
            return False

        # Step A: Request device code
        try:
            resp = requests.post(
                f"{TRAKT_AUTH_URL}/oauth/device/code",
                json={"client_id": TRAKT_CLIENT_ID},
                headers=headers,
                timeout=15,
            )
            resp.raise_for_status()
            dev = resp.json()
        except Exception as exc:
            log(f"Trakt device code request failed: {exc}", xbmc.LOGERROR)
            if not dialog.yesno(
                "Trakt Connection Error",
                "Could not reach Trakt to generate an activation code.\n\nCheck your internet connection and retry?",
                nolabel="Skip for now",
                yeslabel="Retry",
            ):
                return False
            continue

        user_code = dev["user_code"]
        verify_url = dev.get("verification_url", "https://trakt.tv/activate")
        device_code = dev["device_code"]
        expires_in = int(dev.get("expires_in", 600))
        interval = max(3, int(dev.get("interval", 5)))
        qr_file = make_qr_png(_trakt_qr_url(dev), "bw_trakt_qr")

        base_text = (
            "1) Scan the QR code with your phone, or open:\n"
            f"   [B][COLOR FF38BDF8]{verify_url}[/COLOR][/B]\n\n"
            "2) Sign in and enter activation code:\n"
            f"   [B][COLOR FF38BDF8]{user_code}[/COLOR][/B]\n\n"
        )

        def poll_trakt(win):
            start = time.time()
            while not monitor.abortRequested() and not win.canceled:
                elapsed = time.time() - start
                remaining = max(0, expires_in - elapsed)
                if remaining <= 0:
                    return None
                win.update_progress(int((remaining / float(expires_in)) * 100))
                win.update_body(base_text + f"Waiting for Trakt confirmation... ({int(remaining)}s left)")

                # Sleep in short ticks so Cancel responds immediately
                tick_end = time.time() + interval
                while time.time() < tick_end:
                    if win.canceled or monitor.abortRequested():
                        return None
                    monitor.waitForAbort(0.25)

                try:
                    r = requests.post(
                        f"{TRAKT_AUTH_URL}/oauth/device/token",
                        json={
                            "code": device_code,
                            "client_id": TRAKT_CLIENT_ID,
                            "client_secret": TRAKT_CLIENT_SECRET,
                        },
                        headers=headers,
                        timeout=15,
                    )
                    if r.status_code == 200:
                        win.update_body(base_text + "[B][COLOR FF4ADE80]Authorized! Saving Trakt account...[/COLOR][/B]")
                        return r.json()
                    if r.status_code == 400:
                        continue  # authorization_pending
                    if r.status_code == 429:
                        monitor.waitForAbort(interval)
                        continue
                    if r.status_code in (404, 409, 410, 418):
                        return None
                except Exception as exc:
                    log(f"Trakt poll error: {exc}", xbmc.LOGWARNING)
            return None

        win = QrAuthDialog(
            "bw_qr_auth.xml",
            addon_path(),
            "Default",
            "1080i",
            heading="STEP 1 OF 2 — AUTHORIZE TRAKT",
            body=base_text + "Waiting for Trakt confirmation...",
            qr_path=qr_file,
            icon_path=icon,
            poll_fn=poll_trakt,
        )
        win.doModal()
        token_data = win.result
        canceled = win.canceled
        del win

        if qr_file and os.path.isfile(qr_file):
            try:
                os.remove(qr_file)
            except Exception:
                pass

        if token_data and token_data.get("access_token"):
            access_token = token_data["access_token"]
            refresh_token = token_data.get("refresh_token", "")
            expires_at = time.time() + int(token_data.get("expires_in", 86400))

            # Fetch Trakt username
            username = ""
            try:
                u_resp = requests.get(
                    f"{TRAKT_API_URL}/users/me",
                    headers={**headers, "Authorization": f"Bearer {access_token}"},
                    timeout=15,
                )
                if u_resp.status_code == 200:
                    username = str(u_resp.json().get("username", ""))
            except Exception as exc:
                log(f"Trakt users/me fetch failed: {exc}", xbmc.LOGWARNING)

            home_win = xbmcgui.Window(10000)
            home_win.setProperty("umbrella.updateSettings", "false")
            set_umbrella_setting("trakt.token.expires", str(expires_at))
            set_umbrella_setting("trakt.user.token", access_token)
            home_win.setProperty(TRAKT_TOKEN_PROP, access_token)
            set_umbrella_setting("trakt.scrobble", "true")
            set_umbrella_setting("resume.source", "1")
            set_umbrella_setting("trakt.isauthed", "true")
            set_umbrella_setting("trakt.authed.clientid", TRAKT_CLIENT_ID)
            set_umbrella_setting("indicators.alt", "1")
            set_umbrella_setting("scrobble.source", "1")
            set_umbrella_setting("scrobble", "Trakt")
            set_umbrella_setting("indicators", "Trakt")
            if username:
                set_umbrella_setting("trakt.user.name", username)
            home_win.setProperty("umbrella.updateSettings", "true")
            set_umbrella_setting("trakt.refreshtoken", refresh_token)

            log(f"Trakt authorized cleanly as {username or 'Trakt user'}.")
            dialog.notification(
                "Kodi-Bw Setup",
                f"Trakt connected: {username or 'Authorized'}",
                xbmcgui.NOTIFICATION_INFO,
                3000,
            )
            return True

        if not canceled:
            if not dialog.yesno(
                "Trakt Code Expired",
                "Trakt authorization timed out before confirmation.\n\nTry again with a fresh code?",
                nolabel="Skip for now",
                yeslabel="Retry Trakt",
                defaultbutton=xbmcgui.DLG_YESNO_YES_BTN,
            ):
                return False
        else:
            if not dialog.yesno(
                "Trakt Not Connected",
                "Trakt authorization was canceled.\n\nWould you like to retry or skip Trakt for now?",
                nolabel="Skip for now",
                yeslabel="Retry Trakt",
                defaultbutton=xbmcgui.DLG_YESNO_YES_BTN,
            ):
                return False

    return False


def run_realdebrid_step(monitor, dialog, force_prompt=False):
    """Native Real-Debrid OAuth Device Code flow — zero overlapping Umbrella dialogs."""
    if get_umbrella_setting("realdebridtoken") and not force_prompt:
        log("Real-Debrid already authorized; skipping step.")
        return True

    icon = os.path.join(addon_path(), "icon.png")

    while not monitor.abortRequested():
        existing = get_umbrella_setting("realdebridtoken")
        if existing:
            user = get_umbrella_setting("realdebridusername") or "your account"
            if dialog.yesno(
                "Kodi-Bw Setup (2 of 2) — Real-Debrid",
                f"Real-Debrid is already connected as [B]{user}[/B].\n\nKeep this account or re-authorize?",
                nolabel="Re-authorize",
                yeslabel="Keep Account",
            ):
                return True

        go = dialog.yesno(
            "KODI BW Setup (Step 2 of 2) — Real-Debrid.com",
            "Connect your [B]Real-Debrid.com[/B] (paid) account for fast, cached high-quality streams.\n\n"
            "Have your phone or browser ready to scan a QR code or visit [B]real-debrid.com/device[/B].",
            nolabel="Skip for now",
            yeslabel="Authorize Now",
            defaultbutton=xbmcgui.DLG_YESNO_YES_BTN,
        )
        if not go:
            log("User skipped Real-Debrid setup.")
            return False

        # Step A: Request RD device code
        try:
            resp = requests.get(
                f"{RD_OAUTH_URL}device/code?client_id={RD_OPEN_CLIENT_ID}&new_credentials=yes",
                timeout=15,
            )
            resp.raise_for_status()
            dev = resp.json()
        except Exception as exc:
            log(f"Real-Debrid device code request failed: {exc}", xbmc.LOGERROR)
            if not dialog.yesno(
                "Real-Debrid Connection Error",
                "Could not reach Real-Debrid to generate an activation code.\n\nCheck your internet connection and retry?",
                nolabel="Skip for now",
                yeslabel="Retry",
            ):
                return False
            continue

        user_code = dev["user_code"]
        verify_url = dev.get("verification_url", "https://real-debrid.com/device")
        direct_url = dev.get("direct_verification_url") or f"{verify_url}?user_code={user_code}"
        device_code = dev["device_code"]
        expires_in = int(dev.get("expires_in", 600))
        interval = max(3, int(dev.get("interval", 5)))
        qr_file = make_qr_png(direct_url, "bw_rd_qr")

        base_text = (
            "1) Scan the QR code with your phone, or open:\n"
            f"   [B][COLOR FF38BDF8]{verify_url}[/COLOR][/B]\n\n"
            "2) Sign in and enter activation code:\n"
            f"   [B][COLOR FF38BDF8]{user_code}[/COLOR][/B]\n\n"
        )

        def poll_rd(win):
            start = time.time()
            while not monitor.abortRequested() and not win.canceled:
                elapsed = time.time() - start
                remaining = max(0, expires_in - elapsed)
                if remaining <= 0:
                    return None
                win.update_progress(int((remaining / float(expires_in)) * 100))
                win.update_body(base_text + f"Waiting for Real-Debrid confirmation... ({int(remaining)}s left)")

                tick_end = time.time() + interval
                while time.time() < tick_end:
                    if win.canceled or monitor.abortRequested():
                        return None
                    monitor.waitForAbort(0.25)

                try:
                    r = requests.get(
                        f"{RD_OAUTH_URL}device/credentials?client_id={RD_OPEN_CLIENT_ID}&code={device_code}",
                        timeout=15,
                    )
                    if r.status_code == 200 and "client_secret" in r.text:
                        creds = r.json()
                        win.update_body(base_text + "[B][COLOR FF4ADE80]Authorized! Saving Real-Debrid account...[/COLOR][/B]")
                        tok_resp = requests.post(
                            f"{RD_OAUTH_URL}token",
                            data={
                                "client_id": creds["client_id"],
                                "client_secret": creds["client_secret"],
                                "code": device_code,
                                "grant_type": "http://oauth.net/grant_type/device/1.0",
                            },
                            timeout=15,
                        )
                        tok_resp.raise_for_status()
                        tok = tok_resp.json()
                        tok["client_id"] = creds["client_id"]
                        tok["client_secret"] = creds["client_secret"]
                        return tok
                except Exception as exc:
                    log(f"Real-Debrid poll error: {exc}", xbmc.LOGWARNING)
            return None

        win = QrAuthDialog(
            "bw_qr_auth.xml",
            addon_path(),
            "Default",
            "1080i",
            heading="STEP 2 OF 2 — AUTHORIZE REAL-DEBRID",
            body=base_text + "Waiting for Real-Debrid confirmation...",
            qr_path=qr_file,
            icon_path=icon,
            poll_fn=poll_rd,
        )
        win.doModal()
        tok_data = win.result
        canceled = win.canceled
        del win

        if qr_file and os.path.isfile(qr_file):
            try:
                os.remove(qr_file)
            except Exception:
                pass

        if tok_data and tok_data.get("access_token"):
            access_token = tok_data["access_token"]
            refresh_token = tok_data.get("refresh_token", "")
            client_id = tok_data["client_id"]
            client_secret = tok_data["client_secret"]

            username = ""
            try:
                u_resp = requests.get(
                    f"{RD_REST_URL}user",
                    headers={"Authorization": f"Bearer {access_token}"},
                    timeout=15,
                )
                if u_resp.status_code == 200:
                    username = str(u_resp.json().get("username", ""))
            except Exception as exc:
                log(f"Real-Debrid user info fetch failed: {exc}", xbmc.LOGWARNING)

            home_win = xbmcgui.Window(10000)
            home_win.setProperty("umbrella.updateSettings", "false")
            set_umbrella_setting("realdebrid.enable", "true")
            set_umbrella_setting("realdebrid.clientid", client_id)
            set_umbrella_setting("realdebridsecret", client_secret)
            set_umbrella_setting("realdebridtoken", access_token)
            if username:
                set_umbrella_setting("realdebridusername", username)
            home_win.setProperty("umbrella.updateSettings", "true")
            set_umbrella_setting("realdebridrefresh", refresh_token)

            log(f"Real-Debrid authorized cleanly as {username or 'Real-Debrid user'}.")
            dialog.notification(
                "Kodi-Bw Setup",
                f"Real-Debrid connected: {username or 'Authorized'}",
                xbmcgui.NOTIFICATION_INFO,
                3000,
            )
            return True

        if not canceled:
            if not dialog.yesno(
                "Real-Debrid Code Expired",
                "Real-Debrid authorization timed out before confirmation.\n\nTry again with a fresh code?",
                nolabel="Skip for now",
                yeslabel="Retry Real-Debrid",
                defaultbutton=xbmcgui.DLG_YESNO_YES_BTN,
            ):
                return False
        else:
            if not dialog.yesno(
                "Real-Debrid Not Connected",
                "Real-Debrid authorization was canceled.\n\nWould you like to retry or skip Real-Debrid for now?",
                nolabel="Skip for now",
                yeslabel="Retry Real-Debrid",
                defaultbutton=xbmcgui.DLG_YESNO_YES_BTN,
            ):
                return False

    return False


def clear_umbrella_caches():
    """Safely clear stale cache DBs while preserving settings.xml and traktSync.db."""
    u_dir = umbrella_data_dir()
    cache_dbs = ("cache.db", "providers.db", "menu.db", "fanarttv.db", "artwork.db")
    cleared = 0
    for db_name in cache_dbs:
        db_path = os.path.join(u_dir, db_name)
        if not os.path.isfile(db_path):
            continue
        try:
            conn = sqlite3.connect(db_path, timeout=5.0)
            cur = conn.cursor()
            cur.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")
            tables = [row[0] for row in cur.fetchall()]
            for table in tables:
                cur.execute(f'DELETE FROM "{table}"')
            conn.commit()
            cur.execute("VACUUM")
            conn.commit()
            conn.close()
            cleared += 1
        except Exception as exc:
            log(f"SQLite clear failed on {db_name} ({exc}); attempting remove", xbmc.LOGWARNING)
            try:
                os.remove(db_path)
                cleared += 1
            except Exception:
                pass
    log(f"Cleared {cleared} Umbrella cache databases.")
    return cleared


def go_to_home_guaranteed(monitor):
    """Force-close any lingering dialogs and verify Home (10000) becomes active."""
    xbmc.executebuiltin("Dialog.Close(all,true)")
    for _ in range(15):
        if not is_any_dialog_open():
            break
        monitor.waitForAbort(0.2)

    for _ in range(12):
        if xbmcgui.getCurrentWindowId() == 10000:
            break
        xbmc.executebuiltin("Dialog.Close(all,true)")
        xbmc.executebuiltin("ReplaceWindow(Home)")
        monitor.waitForAbort(0.35)

    xbmc.executebuiltin("Container.Refresh")


def finalize_setup(monitor, trakt_ok, rd_ok, from_startup):
    prog = xbmcgui.DialogProgress()
    prog.create("Kodi-Bw Setup", "Finalizing your Kodi-Bw configuration...")
    try:
        prog.update(30, "Verifying CocoScrapers provider settings...")
        ensure_home_addons()
        ensure_cocoscrapers_configured()

        prog.update(60, "Clearing stale caches for a fresh Home screen...")
        clear_umbrella_caches()

        prog.update(85, "Saving Kodi-Bw setup state...")
        marker = setup_marker_path()
        os.makedirs(os.path.dirname(marker), exist_ok=True)
        with open(marker, "w", encoding="utf-8") as f:
            json.dump(
                {
                    "version": SETUP_VERSION,
                    "completed_at": int(time.time()),
                    "trakt_user": get_umbrella_setting("trakt.user.name"),
                    "rd_user": get_umbrella_setting("realdebridusername"),
                },
                f,
                indent=2,
            )
        xbmc.executebuiltin("Skin.SetBool(bwbuild.setup_done)")
        prog.update(100, "All set! Opening your Home screen...")
        monitor.waitForAbort(0.6)
    finally:
        prog.close()

    trakt_token = get_umbrella_setting("trakt.user.token")
    trakt_user = get_umbrella_setting("trakt.user.name")
    rd_token = get_umbrella_setting("realdebridtoken")
    rd_user = get_umbrella_setting("realdebridusername")

    if trakt_token:
        trakt_status = f"[B][COLOR FF4ADE80]Connected ({trakt_user or 'Authorized'})[/COLOR][/B]"
    else:
        trakt_status = "[B][COLOR FFFACC15]Not Connected (Skipped)[/COLOR][/B]"

    if rd_token:
        rd_status = f"[B][COLOR FF4ADE80]Connected ({rd_user or 'Authorized'})[/COLOR][/B]"
    else:
        rd_status = "[B][COLOR FFFACC15]Not Connected (Skipped)[/COLOR][/B]"

    xbmcgui.Dialog().ok(
        "KODI BW Media Center — Setup Complete",
        f"• [B]TRAKT.tv:[/B]  {trakt_status}\n"
        f"• [B]Real-Debrid.com:[/B]  {rd_status}\n\n"
        "You are all set! Please note that on this first run, the Home screen and "
        "Recent Episodes may take a little while to populate while your library syncs. "
        "Future startups will load much faster.",
    )

    if from_startup:
        go_to_home_guaranteed(monitor)
    else:
        xbmc.executebuiltin("ReloadSkin()")


def main():
    monitor = xbmc.Monitor()
    dialog = xbmcgui.Dialog()
    from_startup = len(sys.argv) > 1 and sys.argv[1].lower() == "wizard"

    if from_startup:
        already_marked = os.path.isfile(setup_marker_path())
        both_authed = bool(get_umbrella_setting("trakt.user.token")) and bool(
            get_umbrella_setting("realdebridtoken")
        )
        if already_marked or both_authed:
            log("Setup already completed; transitioning immediately to Home.")
            xbmc.executebuiltin("Skin.SetBool(bwbuild.setup_done)")
            go_to_home_guaranteed(monitor)
            return

    trakt_ok = False
    rd_ok = False
    try:
        log(f"Starting Kodi-Bw First-Run Setup (from_startup={from_startup})")
        if not wait_for_initialization(monitor):
            log("Initialization wait canceled or aborted; entering Home.")
            xbmc.executebuiltin("Skin.SetBool(bwbuild.setup_done)")
            if from_startup:
                go_to_home_guaranteed(monitor)
            return

        show_welcome(dialog)
        if monitor.abortRequested():
            return

        force_prompt = not from_startup
        trakt_ok = run_trakt_step(monitor, dialog, force_prompt=force_prompt)
        if monitor.abortRequested():
            return

        rd_ok = run_realdebrid_step(monitor, dialog, force_prompt=force_prompt)
        if monitor.abortRequested():
            return

        finalize_setup(monitor, trakt_ok, rd_ok, from_startup)
    except Exception as exc:
        log(f"Unexpected error in setup wizard: {exc}", xbmc.LOGERROR)
        xbmc.executebuiltin("Skin.SetBool(bwbuild.setup_done)")
        if from_startup:
            go_to_home_guaranteed(monitor)


if __name__ == "__main__":
    main()
