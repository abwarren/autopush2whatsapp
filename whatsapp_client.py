"""WhatsApp Web automation driver (Playwright, headed, persistent profile).

Connect once -> scan QR -> profile saved. After that the driver reuses the
logged-in session. All DOM reads re-find elements every time (WhatsApp Web
re-renders constantly); nothing is cached.
"""
import os
import re
import time
import threading

from playwright.sync_api import sync_playwright

PROFILE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "wa-profile")
WHATSAPP_URL = "https://web.whatsapp.com"


def _strip_phone(value: str) -> str:
    """Normalise a phone number for the /send?phone= URL.

    0-prefixed SA numbers get the leading 0 swapped for 27.
    """
    digits = re.sub(r"\D", "", value)
    if digits.startswith("0") and len(digits) == 10:
        digits = "27" + digits[1:]
    return digits


class WhatsAppClient:
    def __init__(self, log=print):
        self.log = log
        self._pw = None
        self._ctx = None
        self._page = None
        self._lock = threading.Lock()
        self._state = "stopped"  # stopped|starting|qr|connected|error

    # ---------- lifecycle ----------

    def connect(self, timeout=60):
        """Launch headed Chrome with the persistent profile. Returns state."""
        with self._lock:
            if self._ctx is not None:
                return self._state
            self._state = "starting"
        try:
            self._pw = sync_playwright().start()
            self._ctx = self._pw.chromium.launch_persistent_context(
                PROFILE_DIR,
                headless=False,
                args=[
                    "--no-first-run",
                    "--no-default-browser-check",
                    "--disable-blink-features=AutomationControlled",
                ],
                viewport={"width": 1280, "height": 900},
            )
            self._page = self._ctx.pages[0] if self._ctx.pages else self._ctx.new_page()
            self._page.goto(WHATSAPP_URL, wait_until="domcontentloaded", timeout=45000)
            self._page.wait_for_timeout(4000)
            self._state = self._detect_state()
            return self._state
        except Exception as e:
            self._state = "error"
            self.log(f"[wa] connect failed: {e}")
            return self._state

    def reconnect(self, timeout=60):
        self.close()
        return self.connect(timeout=timeout)

    def close(self):
        with self._lock:
            try:
                if self._ctx is not None:
                    self._ctx.close()
            except Exception:
                pass
            self._ctx = None
            self._page = None
            try:
                if self._pw is not None:
                    self._pw.stop()
            except Exception:
                pass
            self._pw = None
            self._state = "stopped"

    def status(self):
        if self._ctx is None:
            return self._state
        try:
            return self._detect_state()
        except Exception:
            return self._state

    # ---------- detection ----------

    def _detect_state(self):
        """qr | connected | error"""
        try:
            qr = self._page.query_selector(
                'div[data-testid="link-device-qr-code"], canvas[aria-label*="Scan this QR code"]'
            )
            if qr and not self._page.query_selector("#side"):
                return "qr"
            if self._page.query_selector("#side") and self._page.query_selector("#main"):
                return "connected"
            return "error"
        except Exception:
            return self._state

    def wait_logged_in(self, timeout=180):
        """Block until the QR is gone (user scanned). Returns connected bool."""
        deadline = time.time() + timeout
        while time.time() < deadline:
            st = self.status()
            if st == "connected":
                self._state = "connected"
                return True
            if st == "error":
                return False
            time.sleep(2)
        return False

    # ---------- helpers ----------

    def _wait_input(self, timeout=30):
        """Find the main chat message input. Returns element or None."""
        deadline = time.time() + timeout
        sels = [
            'div[contenteditable="true"][data-tab="10"]',
            'div[contenteditable="true"][data-tab="9"]',
            'div[role="textbox"][contenteditable="true"]',
        ]
        while time.time() < deadline:
            for sel in sels:
                try:
                    el = self._page.query_selector(sel)
                    if el and el.is_visible():
                        return el
                except Exception:
                    continue
            # fallback: any visible contenteditable inside #main
            try:
                els = self._page.query_selector_all("#main div[contenteditable='true']")
                for el in els:
                    if el.is_visible():
                        return el
            except Exception:
                pass
            time.sleep(1)
        return None

    def _type_and_send(self, text, timeout=30):
        box = self._wait_input(timeout=timeout)
        if box is None:
            raise RuntimeError("message input not found")
        try:
            box.click()
            time.sleep(0.5)
        except Exception:
            pass
        before = len(self._page.query_selector_all("div.message-out"))
        box.fill("")
        box.fill(text)
        time.sleep(0.3)
        box.press("Enter")
        deadline = time.time() + 20
        while time.time() < deadline:
            after = len(self._page.query_selector_all("div.message-out"))
            if after > before:
                ticks = self._page.query_selector_all(
                    'div.message-out span[data-icon="msg-check"], '
                    'div.message-out span[data-icon="msg-dblcheck"]'
                )
                return bool(ticks)
            time.sleep(0.5)
        raise RuntimeError("send not confirmed (no outgoing bubble)")

    # ---------- send paths ----------

    def send(self, recipient: dict, text: str) -> dict:
        """Send one message. recipient = {type, value}. Returns {ok, detail}."""
        rtype = recipient.get("type")
        rval = (recipient.get("value") or "").strip()
        if not rval or not text.strip():
            return {"ok": False, "detail": "empty recipient or message"}

        with self._lock:
            if self._ctx is None or self._page is None:
                return {"ok": False, "detail": "not connected"}
            if self.status() != "connected":
                return {"ok": False, "detail": f"whatsapp not logged in ({self.status()})"}
            try:
                if rtype == "phone":
                    phone = _strip_phone(rval)
                    if not phone or len(phone) < 8:
                        return {"ok": False, "detail": f"bad phone: {rval!r}"}
                    self._page.goto(
                        f"{WHATSAPP_URL}/send?phone={phone}",
                        wait_until="domcontentloaded",
                        timeout=45000,
                    )
                    time.sleep(3)
                    self._type_and_send(text)
                elif rtype == "group":
                    self._open_group_by_name(rval)
                    self._type_and_send(text)
                elif rtype == "invite":
                    code = re.sub(r".*chat\.whatsapp\.com/", "", rval).strip()
                    self._page.goto(
                        f"https://chat.whatsapp.com/{code}",
                        wait_until="domcontentloaded",
                        timeout=45000,
                    )
                    time.sleep(4)
                    if self._wait_input(timeout=20) is None:
                        return {"ok": False, "detail": "invite link did not open the chat"}
                    self._type_and_send(text)
                else:
                    return {"ok": False, "detail": f"unknown type: {rtype}"}
                return {"ok": True, "detail": "sent"}
            except Exception as e:
                return {"ok": False, "detail": str(e)[:300]}

    def _open_group_by_name(self, name, timeout=30):
        """Search chats for the group and open it. Verifies header title."""
        search = None
        sels = [
            'div[contenteditable="true"][data-tab="3"]',
            'div[role="textbox"][contenteditable="true"]',
            'input[data-testid="chat-list-search-input"]',
        ]
        deadline = time.time() + timeout
        while time.time() < deadline:
            for sel in sels:
                try:
                    el = self._page.query_selector(sel)
                    if el and el.is_visible():
                        search = el
                        break
                except Exception:
                    continue
            if search:
                break
            time.sleep(1)
        if search is None:
            raise RuntimeError("search box not found")

        search.click()
        time.sleep(0.4)
        search.fill("")
        search.fill(name)
        time.sleep(2)

        items = self._page.query_selector_all('div[role="listitem"]')
        target = None
        for it in items:
            try:
                title = it.get_attribute("title") or it.inner_text() or ""
                if name.lower() in title.lower():
                    target = it
                    break
            except Exception:
                continue
        if target is None:
            # clear search so we don't leave a half-typed query behind
            search.fill("")
            raise RuntimeError(f"no chat found matching {name!r}")
        target.click()
        time.sleep(2)
        # verify header title
        header = self._page.query_selector("#main header")
        if header:
            try:
                htext = header.inner_text()
                if name.lower() not in htext.lower():
                    self.log(f"[wa] header check: {htext[:60]!r} vs {name!r} — continuing anyway")
            except Exception:
                pass
