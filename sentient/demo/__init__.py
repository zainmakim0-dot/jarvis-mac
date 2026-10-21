"""Synthetic demo persona: Maya Chen, Head of Product at Tessellate (SF), lives in Oakland.

    items(now=None) -> list[store.Item]     the whole dataset, relative to config.now()
    profile_facts() -> dict                 ground-truth form-fill facts
    manage_urls                             {service: account/cancel page}
    PERSONA                                 a short summary others can verify against
    VERSION                                 bumps when the content changes (used as the connector cursor)

Deterministic: the same local day gives byte-identical items (seeded RNG, no wall-clock reads
beyond config.now()). ext_ids never encode dates, so later days update items in place.
"""
from __future__ import annotations

from .persona import ADDRESS, ME, PERSONAL, PHONE, VERSION, WORK, build, manage_urls, profile_facts


def items(now: float | None = None):
    return build(now)


PERSONA = {
    "name": ME,
    "role": "Head of Product, Tessellate (B2B intake-scheduling SaaS, San Francisco)",
    "home": ADDRESS,
    "emails": {"work": WORK, "personal": PERSONAL},
    "phone": PHONE,
    "trip_next_week": "NYC, Tue–Fri of next week: UA 1542 SFO→JFK (Tue 7:05→15:41), UA 2291 JFK→SFO (Fri 18:15→21:48),"
                      " conf K7XQ2M; Hotel Ardent SoHo Tue→Thu only (Thursday night uncovered), no ride from JFK."
                      " Meridian Freight onsite Wed 10–12, ProductLed panel Thu 6pm, dinner with sister Lily Wed.",
    "past_trip": "Austin, Signal Summit, 23→21 days ago: Southwest WN 1873/2210 OAK↔AUS, The Cedar Austin folio $612.18,"
                 " Uber $38.40 + $41.15, Salt & Ember $86.20, Tacoria $18.75, taxi screenshot $27.50, pass $899.00.",
    "tomorrow": "10:00 Northwind pilot review (Priya Raman, Daniel Okafor — external; open commitment: revised deck"
                " 'by <tomorrow> morning'); 11:30 design review; 14:00 coffee with Sam Whitfield (Halyard Ventures);"
                " 16:00 1:1 with Jordan.",
    "subscriptions": "Calendly $12/mo (+2d), Netflix $17.99/mo (+4d, up from $15.49), Ironworks Climbing $95/mo (+7d),"
                     " Adobe $19.99/mo (+9d), Headspace $12.99/mo (+11d, never mentioned elsewhere = unused),"
                     " 1Password $59.88/yr (+38d).",
    "digest": "PG&E $142.37 due +5d; Chase statement min $40 due +8d; DocuSign lease renewal (sign by +5d);"
              " REI package arriving tomorrow; Amazon package delivered yesterday.",
    "voice": {
        "email_external": "'Hi <First> —', short warm paragraphs, em dashes, no exclamation marks, 'Best,\\nMaya' + signature",
        "email_colleague": "'<First> —' (no Hi), terse bullets, signs off '– M'",
        "email_family": "'Hi Mom —' / 'Lil —', 'Love,\\nMaya' / 'xo M'",
        "messages": "all lowercase, no trailing periods, lol/haha (never 😂), 🙏 thanks, 😅 late/sorry,"
                    " ❤️ Alex/Mom/Lily only, 🧗‍♀️ Nina only, 👍 colleagues only, pls/ty/rn/tmrw",
    },
}

__all__ = ["items", "profile_facts", "manage_urls", "PERSONA", "VERSION"]
