"""The payment card: kept in the macOS Keychain and nowhere else.

    save_card(number, name, expiry, zip=None) -> masked dict     (Luhn-checked; never a CVC)
    masked() -> dict | None        {"brand", "last4", "expiry", "name", "zip", "label"} — never the number
    delete_card() -> bool
    load_card() -> Card | None     the real values; only the Take Over executor calls this, at type time

Where each value lives:
  * number, name on card, expiry (MM/YY), billing ZIP: one generic-password item in the login
    Keychain (service "Jarvis payment card", account "default"), as JSON. Nothing else on disk.
  * the security code (CVC): nowhere. Jarvis never stores or types it; the user types it.
  * the agent model only ever sees placeholders ({{card_number}}, {{card_expiry}}...). The screen
    executor swaps in the real value while typing, after the approval, and reports "card number
    (•••• 4242)". Observations shown to the model mask anything that looks like a card number.

Keychain access goes through an adapter (`set_keychain(MemoryKeychain())` in tests). The real one
uses /usr/bin/security; the secret goes in on stdin (`security -i`, hex-encoded), never in argv.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import time
from dataclasses import dataclass

SERVICE = "Jarvis payment card"
ACCOUNT = "default"
DOT4 = "••••"


class KeychainError(RuntimeError):
    pass


class SecurityCLI:
    """The login Keychain through /usr/bin/security (generic passwords)."""

    def __init__(self, binary: str = "/usr/bin/security"):
        self.binary = binary

    def _run(self, args, **kw):
        if os.environ.get("PYTEST_CURRENT_TEST") and not getattr(self, "allow_in_tests", False):
            raise KeychainError("tests never touch the real Keychain (install a MemoryKeychain)")
        return subprocess.run([self.binary, *args], capture_output=True, text=True, **kw)

    @staticmethod
    def _check_name(s: str) -> str:
        if not s or '"' in s or "\\" in s or "\n" in s:
            raise KeychainError("bad keychain service/account name")
        return s

    def get(self, service: str, account: str) -> str | None:
        r = self._run(["find-generic-password", "-s", self._check_name(service), "-a", self._check_name(account), "-w"],
                      timeout=15)
        if r.returncode == 44:
            return None
        if r.returncode != 0:
            raise KeychainError(f"the Keychain refused to read it (security exited {r.returncode})")
        out = r.stdout.rstrip("\n")
        if out and re.fullmatch(r"[0-9a-fA-F]+", out) and len(out) % 2 == 0 and not out.startswith("{"):
            try:
                return bytes.fromhex(out).decode("utf-8")
            except ValueError:
                pass
        return out

    def set(self, service: str, account: str, secret: str, locked: bool = True) -> None:
        """locked=True: no app may read it without a macOS prompt (the payment card). locked=False: readable
        by the `security` tool without a prompt (the Gmail app password, which overnight runs need unattended)."""
        hexed = secret.encode("utf-8").hex()
        trust = '-T "" ' if locked else ""
        cmd = (f'add-generic-password -U -s "{self._check_name(service)}" -a "{self._check_name(account)}" '
               f'-l "{service}" -D "{self._check_name(service)}" -j "Saved by Jarvis on this Mac" {trust}-X {hexed}\n')
        # -T "": no app is trusted to read it silently — not even /usr/bin/security, so no other program can
        # fetch it behind your back. Every read (only at the moment Jarvis types an approved card) shows a
        # macOS Keychain prompt.
        r = self._run(["-i"], input=cmd, timeout=20)
        if r.returncode != 0:
            raise KeychainError(f"the Keychain refused to save it (security exited {r.returncode})")

    def delete(self, service: str, account: str) -> bool:
        r = self._run(["delete-generic-password", "-s", self._check_name(service), "-a", self._check_name(account)],
                      timeout=15)
        if r.returncode == 44:
            return False
        if r.returncode != 0:
            raise KeychainError(f"the Keychain refused to delete it (security exited {r.returncode})")
        return True


class MemoryKeychain:
    """In-memory stand-in (tests)."""

    def __init__(self):
        self.items: dict[tuple[str, str], str] = {}

    def get(self, service, account):
        return self.items.get((service, account))

    def set(self, service, account, secret, locked=True):
        self.items[(service, account)] = secret

    def delete(self, service, account):
        return self.items.pop((service, account), None) is not None


_keychain = None


def keychain():
    global _keychain
    if _keychain is None:
        _keychain = SecurityCLI()
    return _keychain


def set_keychain(k) -> None:
    """Tests: install a fake (None restores the real Keychain)."""
    global _keychain
    _keychain = k


# ---------------------------------------------------------------- validation

def digits(s: str | None) -> str:
    return re.sub(r"\D", "", str(s or ""))


def luhn_ok(number: str | None) -> bool:
    d = digits(number)
    if not 12 <= len(d) <= 19:
        return False
    total = 0
    for i, ch in enumerate(reversed(d)):
        n = int(ch)
        if i % 2:
            n *= 2
            if n > 9:
                n -= 9
        total += n
    return total % 10 == 0


def brand(number: str | None) -> str:
    d = digits(number)
    if d.startswith("4"):
        return "Visa"
    if re.match(r"5[1-5]", d) or (d[:4].isdigit() and 2221 <= int(d[:4] or 0) <= 2720):
        return "Mastercard"
    if re.match(r"3[47]", d):
        return "Amex"
    if re.match(r"6(011|5|4[4-9])", d):
        return "Discover"
    if re.match(r"35(2[89]|[3-8])", d):
        return "JCB"
    if re.match(r"3(0[0-5]|[68])", d):
        return "Diners Club"
    return "Card"


def normalize_expiry(s: str | None, now: float | None = None) -> str:
    """'8/29', '08 / 2029', '0829' → '08/29'. Raises ValueError if it isn't a valid, unexpired date."""
    t = " ".join(str(s or "").split())
    m = re.fullmatch(r"(\d{1,2})\s*[/\-. ]\s*(\d{2}|\d{4})", t) or re.fullmatch(r"(\d{2})(\d{2})", t)
    if not m:
        raise ValueError("Expiry must look like MM/YY")
    month, year = int(m.group(1)), int(m.group(2)[-2:])
    if not 1 <= month <= 12:
        raise ValueError("The expiry month must be 01–12")
    lt = time.localtime(now if now is not None else time.time())
    cur = (lt.tm_year % 100, lt.tm_mon)
    if (year, month) < cur:
        raise ValueError("That card has expired")
    return f"{month:02d}/{year:02d}"


@dataclass(frozen=True)
class Card:
    number: str
    name: str
    expiry: str          # MM/YY
    zip: str = ""

    @property
    def last4(self) -> str:
        return self.number[-4:]

    def __repr__(self) -> str:          # never the number, even in a traceback
        return f"Card({brand(self.number)} {DOT4} {self.last4}, exp {self.expiry})"

    __str__ = __repr__


def _masked(c: Card) -> dict:
    b = brand(c.number)
    return {"brand": b, "last4": c.last4, "expiry": c.expiry, "name": c.name, "zip": c.zip,
            "label": f"{b} {DOT4} {c.last4}, exp {c.expiry}"}


# ---------------------------------------------------------------- storage

def _summary_path():
    from .. import config
    return config.home() / "payment_card.json"


def _write_summary(m: dict | None) -> None:
    """Non-secret summary (brand, last 4, expiry, name, ZIP) so showing "Visa •••• 4242" or checking that a
    card exists never needs the Keychain (which prompts on every read)."""
    p = _summary_path()
    if m is None:
        p.unlink(missing_ok=True)
    else:
        p.write_text(json.dumps(m))
        os.chmod(p, 0o600)


def has_card() -> bool:
    return masked() is not None


def save_card(number: str, name: str, expiry: str, zip: str | None = None, now: float | None = None) -> dict:
    d = digits(number)
    if not luhn_ok(d):
        raise ValueError("That card number doesn't look right (check the digits)")
    name = " ".join(str(name or "").split())
    if not name or len(name) > 80:
        raise ValueError("Add the name exactly as it is on the card")
    exp = normalize_expiry(expiry, now)
    z = " ".join(str(zip or "").split())
    if len(z) > 12 or (z and not re.fullmatch(r"[A-Za-z0-9 \-]+", z)):
        raise ValueError("The billing ZIP / postal code doesn't look right")
    card = Card(d, name, exp, z)
    keychain().set(SERVICE, ACCOUNT, json.dumps({"v": 1, "number": d, "name": name, "expiry": exp, "zip": z},
                                                ensure_ascii=True))
    m = _masked(card)
    _write_summary(m)
    return m


def load_card() -> Card | None:
    try:
        raw = keychain().get(SERVICE, ACCOUNT)
    except (KeychainError, OSError, subprocess.SubprocessError):
        return None
    if not raw:
        return None
    try:
        d = json.loads(raw)
        card = Card(digits(d["number"]), str(d.get("name") or ""), str(d.get("expiry") or ""), str(d.get("zip") or ""))
    except (ValueError, KeyError, TypeError):
        return None
    return card if luhn_ok(card.number) else None


def masked() -> dict | None:
    """From the summary file only — never the Keychain (reading that prompts)."""
    try:
        m = json.loads(_summary_path().read_text())
    except (OSError, ValueError):
        return None
    return m if isinstance(m, dict) and m.get("last4") else None


def delete_card() -> bool:
    _write_summary(None)
    return bool(keychain().delete(SERVICE, ACCOUNT))


# ---------------------------------------------------------------- placeholders (what the model types)

PLACEHOLDERS = {
    "card_number": "card number",
    "card_expiry": "card expiry",
    "card_exp_month": "card expiry month",
    "card_exp_year": "card expiry year",
    "card_name": "name on card",
    "card_zip": "billing ZIP",
}
CVC_NAMES = {"card_cvc", "cvc", "cvv", "card_cvv", "security_code", "card_security_code"}
PLACEHOLDER_RE = re.compile(r"\{\{\s*([A-Za-z_]+)\s*\}\}")


def placeholders_in(text: str | None) -> list[str]:
    return [m.group(1).lower() for m in PLACEHOLDER_RE.finditer(str(text or ""))
            if m.group(1).lower() in PLACEHOLDERS]


def wants_cvc(text: str | None) -> bool:
    return any(m.group(1).lower() in CVC_NAMES for m in PLACEHOLDER_RE.finditer(str(text or "")))


def profile_entries() -> dict[str, str]:
    """What the model is told about the card: placeholders only (empty without a saved card)."""
    if not has_card():
        return {}
    return {
        "card_number": "{{card_number}}  (type exactly this; Jarvis fills in the real number)",
        "card_expiry": "{{card_expiry}}  (MM/YY; or {{card_exp_month}} and {{card_exp_year}} for separate fields)",
        "card_name": "{{card_name}}",
        "card_billing_zip": "{{card_zip}}",
        "card_security_code": "(never typed by Jarvis — the user types it)",
    }


def _value(card: Card, key: str) -> str:
    mm, yy = (card.expiry.split("/") + ["", ""])[:2]
    return {"card_number": card.number, "card_expiry": card.expiry, "card_exp_month": mm,
            "card_exp_year": f"20{yy}" if yy else "", "card_name": card.name, "card_zip": card.zip}[key]


def substitute(text: str, card: Card) -> tuple[str, str]:
    """(the text with real values, a masked description for the task log)."""
    used: list[str] = []

    def rep(m):
        k = m.group(1).lower()
        if k not in PLACEHOLDERS:
            return m.group(0)
        used.append(k)
        return _value(card, k)
    real = PLACEHOLDER_RE.sub(rep, text)
    names = list(dict.fromkeys(PLACEHOLDERS[k] for k in used))
    label = (", ".join(names) or "card details") + f" ({DOT4} {card.last4})"
    return real, label


# ---------------------------------------------------------------- masking what the model / log could see

_DIGIT_RUN = re.compile(r"(?<!\d)(?:\d[ \-]?){11,18}\d(?!\d)")


def mask_text(text: str | None, secret_numbers: tuple[str, ...] | list[str] = ()) -> str:
    """Replace card numbers in `text` (the saved card's, or any Luhn-valid 12–19 digit run) with •••• 1234."""
    if not text:
        return text or ""
    secrets = {digits(s) for s in secret_numbers if digits(s)}

    def rep(m):
        d = digits(m.group(0))
        if d in secrets or luhn_ok(d):
            return f"{DOT4} {d[-4:]}"
        return m.group(0)
    out = _DIGIT_RUN.sub(rep, str(text))
    for s in secrets:     # also partial typing states ("4111 1111 11") of the saved number
        if len(s) >= 8:
            for n in range(len(s), 7, -1):
                frag = s[:n]
                if frag in digits(out):
                    out = re.sub(r"(?<!\d)" + r"[ \-]?".join(frag) + r"(?!\d)", f"{DOT4}", out)
    return out
