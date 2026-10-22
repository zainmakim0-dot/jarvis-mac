"""Your name and details from the Contacts "My Card" (a fake AddressBook DB) and from Messages."""
import sqlite3
from datetime import datetime

import pytest

from jarvis import store
from jarvis.connectors.messages import Contacts, me_card
from jarvis.intel import entities

NOW = datetime(2026, 10, 21, 9, 0).timestamp()


@pytest.fixture(autouse=True)
def now(monkeypatch):
    monkeypatch.setenv("JARVIS_NOW", str(NOW))


def make_ab(root, me=True, last="Rivera", phones=("+1 (415) 555-0142",), emails=("sam.r@icloud.com",),
            street="12 Elm St\nApt 3", via_container=False):
    db = root / "Sources" / "ABC-123" / "AddressBook-v22.abcddb"
    db.parent.mkdir(parents=True)
    c = sqlite3.connect(db)
    c.executescript("""
    CREATE TABLE ZABCDRECORD (Z_PK INTEGER PRIMARY KEY, Z_ENT INTEGER, ZFIRSTNAME TEXT, ZLASTNAME TEXT, ZMIDDLENAME TEXT,
        ZNICKNAME TEXT, ZORGANIZATION TEXT, ZJOBTITLE TEXT, ZBIRTHDAY REAL, ZCONTAINERWHERECONTACTISME INTEGER, ZME INTEGER);
    CREATE TABLE ZABCDPHONENUMBER (Z_PK INTEGER PRIMARY KEY, ZOWNER INTEGER, ZFULLNUMBER TEXT, ZISPRIMARY INTEGER,
        ZORDERINGINDEX INTEGER);
    CREATE TABLE ZABCDEMAILADDRESS (Z_PK INTEGER PRIMARY KEY, ZOWNER INTEGER, ZADDRESS TEXT, ZISPRIMARY INTEGER,
        ZORDERINGINDEX INTEGER);
    CREATE TABLE ZABCDPOSTALADDRESS (Z_PK INTEGER PRIMARY KEY, ZOWNER INTEGER, ZSTREET TEXT, ZCITY TEXT, ZSTATE TEXT,
        ZZIPCODE TEXT, ZCOUNTRYNAME TEXT);
    """)
    c.execute("INSERT INTO ZABCDRECORD VALUES (1, 22, 'Jamie', 'Lee', NULL, NULL, NULL, NULL, NULL, NULL, NULL)")
    c.execute("INSERT INTO ZABCDPHONENUMBER VALUES (1, 1, '(415) 555-0199', 1, 0)")
    if me:
        c.execute("INSERT INTO ZABCDRECORD VALUES (2, 22, 'Sam', ?, NULL, 'Sammy', 'Northwind', 'Analyst', "
                  "-31579200.0, ?, NULL)", (last, None if via_container else 7))
        if via_container:
            c.execute("INSERT INTO ZABCDRECORD (Z_PK, Z_ENT, ZME) VALUES (7, 25, 2)")
        for i, p in enumerate(phones):
            c.execute("INSERT INTO ZABCDPHONENUMBER VALUES (?, 2, ?, ?, ?)", (10 + i, p, int(i == 0), i))
        for i, e in enumerate(emails):
            c.execute("INSERT INTO ZABCDEMAILADDRESS VALUES (?, 2, ?, ?, ?)", (10 + i, e, int(i == 0), i))
        if street:
            c.execute("INSERT INTO ZABCDPOSTALADDRESS VALUES (1, 2, ?, 'Oakland', 'CA', '94610', 'United States')",
                      (street,))
    c.commit()
    c.close()
    return root


@pytest.mark.parametrize("via_container", [False, True])
def test_me_card_parsing(tmp_path, via_container):
    ab = make_ab(tmp_path / "AB", via_container=via_container)
    c = me_card(ab)
    assert c["first_name"] == "Sam" and c["last_name"] == "Rivera" and c["name"] == "Sam Rivera"
    assert c["phones"] == ["+1 (415) 555-0142"] and c["emails"] == ["sam.r@icloud.com"]
    assert c["address"]["city"] == "Oakland" and c["address"]["zip"] == "94610"
    assert c["birthday"] == "2000-01-01" and c["organization"] == "Northwind"
    # the handle → name lookup still works on the same DB
    assert Contacts(ab).name("+14155550199") == "Jamie Lee"


def test_no_me_card(tmp_path):
    assert me_card(make_ab(tmp_path / "AB", me=False)) is None
    assert me_card(tmp_path / "missing") is None


def test_infer_profile_from_me_card(tmp_path):
    ab = make_ab(tmp_path / "AB")
    store.set_profile("phone", "+1 510 555 0000", source="user")       # typed by the user: never overwritten
    facts = entities.infer_profile(addressbook_dir=ab)
    p = store.profile()
    assert p["name"] == "Sam Rivera" and p["first_name"] == "Sam" and p["last_name"] == "Rivera"
    assert p["phone"] == "+1 510 555 0000"
    assert facts["phone"] == "+1 (415) 555-0142"                      # inferred, but the user's value stands
    assert p["email"] == "sam.r@icloud.com" and p["personal_email"] == "sam.r@icloud.com"
    assert p["address_line1"] == "12 Elm St" and p["address_line2"] == "Apt 3"
    assert p["address"] == "12 Elm St, Apt 3, Oakland, CA 94610" and p["state"] == "CA"
    assert p["date_of_birth"] == "2000-01-01" and p["company"] == "Northwind"
    rows = {r["key"]: r["source"] for r in store.rows("SELECT key, source FROM profile")}
    assert rows["name"] == "inferred" and rows["phone"] == "user"


def _msg(ext, title, lines, handle, ts):
    store.upsert_item(store.Item("messages", ext, "message", title, "\n".join(lines), ts, f"{title} <{handle}>",
                                 [handle], f"sms:{handle}", {"chat": title, "handles": [handle], "group": False,
                                                             "from_me": sum(1 for ln in lines if ln.startswith("Me:"))}))


def test_first_name_only_card_plus_self_chat(tmp_path):
    ab = make_ab(tmp_path / "AB", last=None, phones=(), emails=(), street=None)
    _msg("self", "Sam Rivera", ["Me: dentist is on thursday at 3pm", "Sam Rivera: dentist is on thursday at 3pm",
                                "Me: buy a birthday card for grandma", "Sam Rivera: buy a birthday card for grandma"],
         "+14155550142", NOW - 86400)
    entities.infer_profile(addressbook_dir=ab)
    p = store.profile()
    assert p["first_name"] == "Sam" and p["name"] == "Sam Rivera" and p["phone"] == "+14155550142"


def test_name_from_how_people_greet_you(tmp_path):
    ab = tmp_path / "empty"
    for i, who in enumerate(["Ana", "Ben", "Cleo", "Dev"]):
        _msg(f"g{i}", who, [f"{who}: hey Sam!", "Me: yo"], f"+1415555011{i}", NOW - (i + 1) * 86400)
    _msg("g9", "Eli", ["Eli: hey bro", "Me: sup"], "+14155550119", NOW - 86400)
    entities.infer_profile(addressbook_dir=ab)
    assert store.profile()["first_name"] == "Sam"
    assert "name" not in store.profile()            # a first name alone isn't a full name


def test_greeting_fallback_needs_agreement(tmp_path):
    for i, (who, n) in enumerate([("Ana", "Sam"), ("Ben", "Sammy"), ("Cleo", "Max")]):
        _msg(f"g{i}", who, [f"{who}: hey {n}", "Me: yo"], f"+1415555012{i}", NOW - (i + 1) * 86400)
    entities.infer_profile(addressbook_dir=tmp_path / "empty")
    assert "first_name" not in store.profile()
