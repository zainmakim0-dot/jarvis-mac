"""Maya's Messages: one Item per chat per day, her lines are "Me: ...".

Her texting voice (Double Tap learns it):
  * all lowercase, no trailing periods, short bursts; "lol"/"haha", never 😂
  * 🙏 for thanks/asks, 😅 when late or apologising (any recipient)
  * ❤️ only with Alex, Mom and Lily; 🧗‍♀️ only with Nina; 👍 only with colleagues (Jordan, Aisha)
  * "pls", "ty", "rn", "tmrw" abbreviations
"""
from __future__ import annotations

from .persona import AISHA, ALEX, JORDAN, LILY, MOM, NINA, Builder


def build(b: Builder) -> None:
    o, r = b.OUT, b.RET
    tw = b.wd(b.TOM).lower()
    wmid = b.wd(o + 1).lower()

    # ---- Alex (partner)
    A = ALEX
    b.chat(A, b.AUS_OUT, [(14, 10, "me", "made it to austin. hotel is cute"),
                          (14, 12, "them", "send pics"),
                          (14, 13, "me", "later, keynote starts in 20")])
    b.chat(A, b.AUS_OUT + 1, [(22, 15, "me", "dinner with the halyard guy went long, he's actually great"),
                              (22, 18, "them", "vc guy? careful lol"),
                              (22, 19, "me", "haha he's one of the good ones")])
    b.chat(A, b.AUS_RET, [(20, 14, "me", "landed 🙏 so tired"),
                          (20, 15, "them", "picking you up, 15 min"),
                          (20, 15, "me", "ty ❤️ arrivals door 4")])
    b.chat(A, -13, [(10, 30, "them", "tahoe pics are so good"),
                    (10, 34, "me", "editing them in lightroom rn, the lake one is my fav"),
                    (10, 35, "them", "send me the raw of that one"),
                    (10, 36, "me", "ok sending")])
    b.chat(A, -12, [(13, 30, "me", f"booked nyc. out {b.wd(o).lower()} the {_th(b.day(o).day)}, back {b.wd(r).lower()}"),
                    (13, 32, "them", "nice. hotel?"),
                    (13, 33, "me", "booking tonight, somewhere in soho"),
                    (13, 33, "them", "get the one with the rooftop"),
                    (13, 34, "me", "lol on a startup budget")])
    b.chat(A, -10, [(23, 20, "me", "leaving valencia now, getting a lyft"),
                    (23, 21, "them", "text me when you're close"),
                    (23, 21, "me", "will do ❤️")])
    b.chat(A, -8, [(18, 58, "me", "doordash from golden lotus?"),
                   (18, 59, "them", "tea leaf salad pls"),
                   (19, 1, "me", "ordering")])
    b.chat(A, -6, [(8, 15, "me", "can you grab oat milk on your way home 🙏"),
                   (8, 20, "them", "yep"),
                   (17, 45, "them", "also my mom asked if we're doing thanksgiving in pasadena"),
                   (17, 50, "me", "yes, told my mom we'd do wed to sun. she says no walnuts in the pie for auntie may")])
    b.chat(A, -4, [(21, 5, "me", "wanna finish the diplomat on netflix tonight"),
                   (21, 6, "them", "only if you don't fall asleep 10 min in"),
                   (21, 6, "me", "lol no promises")])
    b.chat(A, -2, [(12, 10, "them", "did you see karen's docusign"),
                   (12, 22, "me", "yeah just saw it. parking's still included so i think we just sign"),
                   (12, 23, "them", "cool i'll do mine tonight"),
                   (12, 23, "me", "ok i'll do mine after you"),
                   (12, 40, "them", "what's the wifi pw again, setting up the new speaker"),
                   (12, 41, "me", "it's in 1password under home wifi")])
    b.chat(A, -1, [(18, 40, "them", "home by 7?"),
                   (18, 52, "me", "more like 7:30 😅 northwind prep is eating my life"),
                   (18, 53, "them", "want me to start dinner"),
                   (18, 53, "me", "yes pls 🙏 the pasta thing?"),
                   (18, 54, "them", "on it. also nina says bishop is on"),
                   (18, 56, "me", "yay. i'll book the rental car for bishop by sunday"),
                   (18, 56, "me", "ty ❤️")])

    # ---- Mom
    M = MOM
    b.chat(M, -26, [(17, 2, "them", "Look at Dad's tomatoes this year!"),
                    (17, 2, "them", "[attachment]"),
                    (17, 30, "me", "omg they're huge 😍 dad is thriving")])
    b.chat(M, -18, [(9, 10, "them", "Happy birthday to Lily today! Did you call her?"),
                    (9, 40, "me", "yes we facetimed this morning ❤️")])
    b.chat(M, -11, [(20, 5, "them", "Are you eating ok? You sounded tired on the phone."),
                    (20, 22, "me", "i'm good mom, just a busy few weeks. new york trip coming up then it calms down"),
                    (20, 23, "them", "Ok. Take your vitamins. Love you"),
                    (20, 24, "me", "love you ❤️")])
    b.chat(M, -3, [(19, 0, "them", "Did you get my email about Thanksgiving? Dad wants to know what size turkey."),
                   (19, 14, "me", "yes we're coming wed night ❤️ alex is making pie"),
                   (19, 15, "them", "Wonderful! Tell him no walnuts for Auntie May."),
                   (19, 15, "me", "lol noted")])

    # ---- Lily (sister, Brooklyn)
    L = LILY
    b.chat(L, -25, [(18, 11, "them", "mom sent me the tomato pic too lol"),
                    (18, 12, "me", "dad is thriving"),
                    (18, 12, "them", "he's going to make us take some home at thanksgiving")])
    b.chat(L, -19, [(8, 1, "me", "happy birthday lil ❤️❤️ facetime later?"),
                    (8, 30, "them", "yesss after 7 my time")])
    b.chat(L, -13, [(12, 45, "me", f"sent you an email but tldr i'm in nyc {b.wd(o).lower()} to {b.wd(r).lower()}, the {_th(b.day(o).day)} to the {_th(b.day(r).day)}"),
                    (12, 50, "them", "ahh yes!! come to brooklyn"),
                    (12, 51, "me", f"obviously. dinner {wmid}?")])
    b.chat(L, -9, [(21, 2, "them", "mom is asking about thanksgiving again lol"),
                   (21, 10, "me", "i'm replying i swear 😅")])
    b.chat(L, -2, [(21, 40, "them", f"ok so dinner {wmid}? there's a new thai place on smith st"),
                   (21, 44, "me", f"yes. i land {b.wd(o).lower()} afternoon, meetings {wmid} morning in fidi, free after 5"),
                   (21, 45, "them", "perfect, i'll book 7:30"),
                   (21, 45, "me", "can't wait ❤️")])

    # ---- Nina (climbing)
    N = NINA
    b.chat(N, -27, [(13, 20, "them", "ironworks raised day passes to $28 wild"),
                    (13, 31, "me", "glad we have memberships lol")])
    b.chat(N, -14, [(9, 5, "me", "my forearms are destroyed lol"),
                    (9, 9, "them", "that's what you get for projecting the purple"),
                    (9, 10, "me", "worth it 🧗‍♀️")])
    b.chat(N, -12, [(16, 0, "them", "climbing tonight?"),
                    (16, 4, "me", "yes 6:30 🧗‍♀️")])
    b.chat(N, -7, [(21, 35, "me", "replied re bishop, we're in"),
                   (21, 40, "them", "yay!! i'll book the pit"),
                   (21, 41, "me", "i'll do food. alex wants to make chili")])
    b.chat(N, -5, [(19, 12, "them", "the cave reset is so good, there's a pink v4 you'd love"),
                   (19, 20, "me", "ok i'm obsessed already 🧗‍♀️")])
    b.chat(N, -1, [(17, 20, "them", "tues 6:30 at ironworks?"),
                   (17, 26, "me", "can't, in nyc all next week 😅 the week after?"),
                   (17, 27, "them", "deal"),
                   (17, 27, "me", "🧗‍♀️")])

    # ---- Jordan (colleague)
    J = JORDAN
    b.chat(J, b.AUS_OUT, [(9, 2, "them", "deploy went out clean, enjoy austin"),
                          (9, 30, "me", "ty 👍")])
    b.chat(J, b.AUS_OUT + 1, [(16, 40, "me", "austin is wild, 3 different teams described our exact onboarding problem"),
                              (16, 45, "them", "lol validation"),
                              (16, 46, "me", "writing it up for ben")])
    b.chat(J, -16, [(18, 5, "me", "can you run standup tmrw? on a call till 10"),
                    (18, 9, "them", "yep 👍")])
    b.chat(J, -6, [(12, 5, "me", "put time on your cal via calendly for scope lock"),
                   (12, 9, "them", "saw it 👍")])
    b.chat(J, -1, [(17, 2, "them", f"saw your note, adding the sso stuff to the 1:1 {tw}"),
                   (17, 10, "me", "👍 also bring the on-call plan for my nyc week")])

    # ---- Aisha (colleague)
    S = AISHA
    b.chat(S, -26, [(14, 58, "them", "are you coming to the design crit at 3"),
                    (15, 1, "me", "running 5 late 😅")])
    b.chat(S, -17, [(11, 50, "them", "lunch? sushi?"),
                    (11, 52, "me", "yes 12:30 👍")])
    b.chat(S, -11, [(18, 35, "me", "tom loved the mockups, thank you"),
                    (18, 40, "them", "yay!! 🥹")])
    b.chat(S, -4, [(17, 25, "them", "did you see my notes reply?"),
                   (17, 26, "me", "yes, sent you mine. it's so good"),
                   (17, 26, "them", "🥹")])


def _th(n: int) -> str:
    return f"{n}{'th' if 11 <= n % 100 <= 13 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"
