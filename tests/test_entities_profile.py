from datetime import datetime

from sentient import demo, store
from sentient.connectors import ingest
from sentient.intel import entities as E

T = datetime(2026, 10, 10, 9, 0).timestamp()


def sent(ext, frm, body, to="Pat Doe <pat@client.com>"):
    store.upsert_item(store.Item("mail", ext, "email", "re", body, T, frm, ["pat@client.com"], None,
                                 {"from_me": True, "to": [to], "mailbox": "Sent"}))


def test_infers_from_signatures_and_personal_note():
    for i in range(3):
        sent(f"w{i}", "Sam Rivera <sam@bigco.com>", "Hi Pat —\n\nSounds good.\n\nBest,\nSam\n\n"
             "Sam Rivera | Senior Designer, BigCo\n+1 (415) 555-0100")
    sent("p1", "Sam Rivera <sam.rivera@gmail.com>", "Hi Mom —\n\nSee you soon.\n\nLove,\nSam")
    store.upsert_item(store.Item("notes", "n1", "note", "My info", "Home address: 12 Oak St, Apt 3, Portland, OR 97201\n"
                                 "Mobile: (503) 555-0199\nPassport number: X1234567\nGlobal Entry: 98765432\n"
                                 "Wifi password: hunter2", T, meta={"folder": "Notes"}))
    f = E.infer_profile()
    assert f["name"] == "Sam Rivera" and f["first_name"] == "Sam" and f["last_name"] == "Rivera"
    assert f["email"] == "sam@bigco.com" and f["work_email"] == "sam@bigco.com"
    assert f["personal_email"] == "sam.rivera@gmail.com"
    assert f["job_title"] == "Senior Designer" and f["company"] == "BigCo"
    assert f["phone"] == "(503) 555-0199"                      # the labelled note wins over the signature
    assert f["address"] == "12 Oak St, Apt 3, Portland, OR 97201" and f["zip"] == "97201" and f["state"] == "OR"
    assert f["known_traveler_number"] == "98765432"
    assert not any("passport_n" in k or "wifi" in k or "hunter2" in v for k, v in f.items())
    p = {r["key"]: r for r in store.rows("SELECT * FROM profile")}
    assert p["name"]["source"] == "inferred"


def test_user_values_win():
    sent("w1", "Sam Rivera <sam@bigco.com>", "Hi —\n\nok\n\nBest,\nSam\n\nSam Rivera | Designer, BigCo\n(415) 555-0100")
    store.set_profile("phone", "+44 20 7946 0000", source="user")
    store.set_profile("name", "Samuel Rivera", source="user")
    E.infer_profile()
    prof = store.profile()
    assert prof["phone"] == "+44 20 7946 0000" and prof["name"] == "Samuel Rivera"
    assert prof["email"] == "sam@bigco.com"


def test_falls_back_to_calendar_and_ship_to():
    start = T + 86400
    store.upsert_item(store.Item("calendar", "e1", "event", "1:1", "", start, None, [], None,
                                 {"calendar": "kim@corp.io", "attendees": [{"name": "Kim Park", "email": "kim@corp.io"}]}))
    sent("w1", "Kim Park <kim@corp.io>", "ok")
    store.upsert_item(store.Item("mail", "o1", "email", "Your order", "Ship to: Kim Park, 9 Elm Ave, Austin, TX 78701",
                                 T, "Shop <orders@shop.com>", [], None, {"from_me": False}))
    f = E.infer_profile()
    assert f["name"] == "Kim Park" and f["city"] == "Austin" and f["address_line1"] == "9 Elm Ave"


def test_demo_profile_matches_ground_truth():
    ingest(["demo"])
    f = E.infer_profile()
    truth = demo.profile_facts()
    assert {k: f.get(k) for k in truth} == truth
