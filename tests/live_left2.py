"""Live test of Spool Tags on a real U1 head, driving the window's own code (the calls its buttons
make) against the real printer and the real Spoolman.

    python -I tests/live_left2.py --host <your U1 IP> [--head 2]

Needs: a spool with a tag (blank or written) sitting on that head, Spoolman running, the Spool Tags
window CLOSED (it scans the same reader), and the printer not printing. It only writes RFID tags:
nothing heats or moves. It keeps its own settings in a scratch folder (your real Spool Tags
settings are never read or written), touches only Spoolman spools it made itself, deletes those at
the end, and checks every other spool is exactly as it was. The tag is left blank.
"""
import argparse
import json
import os
import sys
import tempfile
import time
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import spool_tags as st  # noqa: E402

SPOOLMAN = "http://localhost:7912"
TEST_BRAND = "LiveTest"   # a brand nobody owns: never matches (or reprices) a real filament


def sm(method, path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(SPOOLMAN + path, data=data, method=method, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(r, timeout=10) as resp:
        t = resp.read().decode() or "null"
        return json.loads(t)


def spools():
    return {s["id"]: s for s in sm("GET", "/api/v1/spool?allow_archived=true")}


def filaments():
    return {f["id"]: f for f in sm("GET", "/api/v1/filament")}


def vendors():
    return {v["id"]: v for v in sm("GET", "/api/v1/vendor")}


def with_tag(uid):
    uid = st.clean_uid(uid)
    return [s for s in spools().values() if uid in st.spool_uids(s) and not s.get("archived")]


class Run:
    def __init__(self, host, head):
        self.host, self.head = host, head
        self.passed, self.failed = [], []
        self.t0 = time.time()

    def say(self, msg):
        print("%6.1fs  %s" % (time.time() - self.t0, msg), flush=True)

    def check(self, name, ok, detail=""):
        (self.passed if ok else self.failed).append(name)
        self.say(("PASS  " if ok else "FAIL  ") + name + ("" if ok else "  <- " + str(detail)[:300]))
        return ok


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", required=True, help="the U1's IP address")
    ap.add_argument("--head", type=int, default=2)
    a = ap.parse_args()

    scratch = tempfile.mkdtemp(prefix="spool_tags_live_")
    st._data_path = lambda name: os.path.join(scratch, name)     # settings + log in scratch, never the real ones
    r = Run(a.host, a.head)
    printer = st.Printer(a.host)
    host, head = a.host, a.head

    # ---- before anything: the window must be closed, nothing printing, the add-on able to look
    status = printer.status()
    state = (status.get("print_stats") or {}).get("state")
    if state in ("printing", "paused"):
        sys.exit("The printer is %s - try again when it's idle." % state)
    if not (st.writer(status) or {}).get("peek"):
        sys.exit("rfid-rw-test 0.6.0 or newer isn't on this printer.")
    def peeks():
        store = printer.call("/server/gcode_store?count=100") or {}
        return [x["time"] for x in store.get("gcode_store", []) if "RFID_PEEK" in x.get("message", "")]
    seen = set(peeks())
    time.sleep(10)
    if set(peeks()) - seen:      # the open window scans a head every couple of seconds
        sys.exit("The Spool Tags window is open (it's scanning). Close it and run again.")
    sm("GET", "/api/v1/health")
    before, fil_before, ven_before = spools(), filaments(), vendors()
    screen_before = {k: v for k, v in st.heads_view(printer.status())["heads"][head - 1].items() if k in ("brand", "type", "subtype", "colour")}
    if any((v.get("name") or "").lower() == TEST_BRAND.lower() for v in ven_before.values()):
        sys.exit("Spoolman already has a %s brand (left from an earlier run?) - delete it first." % TEST_BRAND)
    r.say("Spoolman has %d spools, %d filaments, %d brands; all must be unchanged at the end"
          % (len(before), len(fil_before), len(ven_before)))

    prefs = {"setup_done": True, "smart": {"on": False, "rules": [], "auto": False},
             "send": {"spoolman": True, "spoolman_url": SPOOLMAN, "locations": {host: "Left"},
                      "simplyprint": False, "sp_company": "", "sp_key": ""}}
    w = st.SpoolTagsWindow([{"host": host, "name": "test"}], [], prefs)
    loc = st.location_for(prefs, host, head)

    def tile():
        v = w.read()
        if v.get("error"):
            raise RuntimeError(v["error"])
        return v, v["heads"][head - 1]

    def wait(what, cond, timeout=150):
        end = time.time() + timeout
        while time.time() < end:
            v, h = tile()
            if cond(h):
                return h
            time.sleep(1.0)
        return None

    def look():
        """Ask the reader to look at the head (as the open window does) and wait for the answer."""
        mark = time.time()
        printer.gcode(st.look_command(head))
        def fresh(h):
            lk = h.get("looked") or {}
            return lk and isinstance(lk.get("age"), int) and lk["age"] <= time.time() - mark + 1
        time.sleep(1.5)
        return (wait("a look", fresh, 20) or {}).get("looked") or {}

    def write(spool, overwrite=False):
        res = w.answer({"write_all": [{"head": head, "overwrite": overwrite, "spool": spool}]})
        if res.get("error"):
            raise RuntimeError(res["error"])
        return wait("written and sent", lambda h: (h.get("job") or {}).get("state") == "done"
                    and not (h.get("job") or {}).get("armed") and (h.get("sent") or {}).get("results", {}).get("spoolman"))

    def clear(unlink):
        res = w.answer({"clear": {"head": head, "unlink": unlink}})
        if res.get("error"):
            raise RuntimeError(res["error"])
        return wait("cleared", lambda h: (h.get("job") or {}).get("clear") and (h.get("job") or {}).get("state") == "done"
                    and h.get("cleared"))

    def spool(colour, weight=1000, size=1000, cost=25.0, empty_g=0):
        return {"brand": TEST_BRAND, "type": "PETG", "subtype": "", "colour": colour, "temp": 240, "bed": 85,
                "weight": weight, "size": size, "empty_g": empty_g, "cost": cost, "preset": "Live test"}

    try:
        lk = look()
        r.check("1  the reader sees a tag on head %d" % head, lk.get("state") == "tag", lk)
        uid = st.clean_uid(lk.get("uid"))
        if not uid:
            sys.exit("No tag on head %d - put the spool back and run again." % head)
        r.say("tag %s, %s" % (uid, "blank" if lk.get("blank") else "written"))
        if not lk.get("blank"):                                # start from a blank tag
            r.say("clearing it first so the test starts blank")
            clear(False)

        # 2. write a full 1 kg spool
        h = write(spool("808080"))
        res = (h or {}).get("sent", {}).get("results", {}).get("spoolman")
        r.check("2  write a full spool: tag written and sent to Spoolman", bool(h) and res and res[0], res or "timed out")
        lk = look()
        sp = lk.get("spool") or {}
        r.check("2a the tag reads back as LiveTest PETG #808080, 1 kg",
                lk.get("state") == "tag" and not lk.get("blank") and sp.get("brand") == TEST_BRAND
                and sp.get("type") == "PETG" and sp.get("colour") == "808080" and sp.get("weight") == 1000, lk)
        have = with_tag(uid)
        s = have[0] if len(have) == 1 else {}
        r.check("2b exactly one Spoolman spool has the tag", len(have) == 1, [x["id"] for x in have])
        r.check("2c ...at %s, 1000 g, price 25" % loc, s.get("location") == loc and s.get("initial_weight") == 1000
                and s.get("price") == 25 and not s.get("used_weight"), {k: s.get(k) for k in ("location", "initial_weight", "used_weight", "price")})
        made = ((prefs.get("made") or {}).get(uid) or {}).get("spoolman")
        r.check("2d 'Wrong spool?' can delete it (Spool Tags or this write made it)", str(made) == str(s.get("id")), (made, s.get("id")))
        first_id = s.get("id")

        # 3. the same finished write polled again: nothing sent twice
        n_before = len(spools())
        tile(); tile()
        r.check("3  polling the finished write again sends nothing more", len(spools()) == n_before)

        # 4. rewrite the same tag (Overwrite) as a part-used black spool
        h = write(spool("000000", weight=600, empty_g=180), overwrite=True)
        res = (h or {}).get("sent", {}).get("results", {}).get("spoolman")
        r.check("4  overwrite as part-used black: written and sent", bool(h) and res and res[0], res or "timed out")
        have = with_tag(uid)
        s = have[0] if len(have) == 1 else {}
        r.check("4a one spool has the tag, and it's the black one",
                len(have) == 1 and (s.get("filament") or {}).get("color_hex", "").upper() == "000000", [(x["id"], (x.get("filament") or {}).get("color_hex")) for x in have])
        r.check("4b ...1000 g full, 400 g used (600 g left)", s.get("initial_weight") == 1000 and s.get("used_weight") == 400,
                {k: s.get(k) for k in ("initial_weight", "used_weight")})
        r.check("4d empty reel 180 g kept as the reel only: 600 g filament left, not 420",
                s.get("spool_weight") == 180 and s.get("remaining_weight") == 600,
                {k: s.get(k) for k in ("spool_weight", "remaining_weight")})
        lk = look()
        r.check("4e the tag says 600 g (filament only, no reel)", (lk.get("spool") or {}).get("weight") == 600, lk.get("spool"))
        old = spools().get(first_id) or {}
        r.check("4c the grey spool lost the tag and the head", uid not in st.spool_uids(old) and not old.get("location"),
                {k: old.get(k) for k in ("archived", "location", "extra")})

        # 5. clear and unlink: tag blank, spool kept without the tag
        kept = s.get("id")
        h = clear(True)
        said = ((h or {}).get("cleared", {}).get("results", {}).get("spoolman") or [False, "timed out"])
        r.check("5  clear and unlink: done", said[0], said)
        lk = look()
        r.check("5a the tag reads blank", lk.get("state") == "tag" and lk.get("blank"), lk)
        r.check("5b no Spoolman spool has the tag", not with_tag(uid), [x["id"] for x in with_tag(uid)])
        r.check("5c the black spool is kept", kept in spools() and not spools()[kept].get("deleted"), kept)

        # 6. write again, then Wrong spool? delete
        h = write(spool("1976D2"))
        res = (h or {}).get("sent", {}).get("results", {}).get("spoolman")
        r.check("6  write a blue spool: written and sent", bool(h) and res and res[0], res or "timed out")
        made = ((prefs.get("made") or {}).get(uid) or {}).get("spoolman")
        blue = with_tag(uid)
        r.check("6a 'Wrong spool?' is offered for it", len(blue) == 1 and str(made) == str(blue[0]["id"]), (made, [x["id"] for x in blue]))
        h = clear("delete")
        said = ((h or {}).get("cleared", {}).get("results", {}).get("spoolman") or [False, "timed out"])
        r.check("6b wrong spool: clear and delete done", said[0] and "deleted" in said[1], said)
        r.check("6c that spool is gone from Spoolman", made is not None and int(made) not in spools(), made)
        lk = look()
        r.check("6d the tag reads blank", lk.get("state") == "tag" and lk.get("blank"), lk)

        # 8. Smart tag: a blank tag gets a best guess - here from "the last spool tagged on this head"
        preset = {"name": "LiveTest PETG purple", "brand": TEST_BRAND, "type": "PETG", "subtype": "", "colour": "7B1FA2",
                  "temp": 240, "bed": 85, "cost_kg": 25, "empty_g": 180}
        prefs["spools"] = [preset]
        prefs["last"] = {str(head): preset["name"]}
        prefs["smart"] = {"on": True, "rules": ["last"], "auto": False}
        v, h = tile()
        g = h.get("guess") or {}
        r.check("8  Smart tag offers Tag it on the blank tag, from the last spool tagged here",
                (g.get("spool") or {}).get("colour") == "7B1FA2" and "last spool" in (g.get("why") or ""), g)
        r.check("8a ...a full 1 kg spool with the preset's price and empty reel",
                (g.get("spool") or {}).get("weight") == 1000 and (g.get("spool") or {}).get("empty_g") == 180
                and (g.get("spool") or {}).get("cost") == 25, g.get("spool"))
        prefs["smart"]["on"] = False
        v, h = tile()
        r.check("8b Smart tag off: no guess", not h.get("guess"), h.get("guess"))
        prefs["smart"] = {"on": True, "rules": ["printer"], "auto": False}
        v, h = tile()
        g = h.get("guess")
        if h.get("loaded") and h.get("type"):
            r.check("8c the 'what the printer says is loaded' rule guesses the screen's %s %s" % (h.get("brand"), h.get("type")),
                    bool(g) and "printer" in g.get("why", "") and (g.get("spool") or {}).get("type") == h.get("type"), g)
        else:
            r.say("8c skipped: the printer's screen has no filament set on head %d" % head)
        prefs["smart"] = {"on": True, "rules": [], "auto": False}
        v, h = tile()
        r.check("8d no rules ticked: no guess", not h.get("guess"), h.get("guess"))

        # 9. Auto: the page writes the guess straight away (tagIt), exactly what this does
        prefs["smart"] = {"on": True, "rules": ["last"], "auto": True}
        v, h = tile()
        g = h.get("guess") or {}
        h = write(g.get("spool") or {}) if g.get("spool") else None
        res = (h or {}).get("sent", {}).get("results", {}).get("spoolman")
        r.check("9  Auto: the guess is written and sent with no tap", bool(h) and res and res[0], res or g or "no guess")
        purple = with_tag(uid)
        s = purple[0] if len(purple) == 1 else {}
        r.check("9a Spoolman: one purple spool, 1000 g, reel 180 g, price 25",
                len(purple) == 1 and (s.get("filament") or {}).get("color_hex", "").upper() == "7B1FA2"
                and s.get("initial_weight") == 1000 and s.get("spool_weight") == 180 and s.get("price") == 25,
                {k: s.get(k) for k in ("initial_weight", "spool_weight", "price")})
        lk = look()
        v, h = tile()
        r.check("9b a written tag gets no guess, so Auto never writes over it",
                lk.get("state") == "tag" and not lk.get("blank") and not h.get("guess"), (lk.get("blank"), h.get("guess")))
        prefs["smart"]["on"] = False
        h = clear("delete")
        said = ((h or {}).get("cleared", {}).get("results", {}).get("spoolman") or [False, "timed out"])
        r.check("9c and Wrong spool? takes the Auto spool away again", said[0] and "deleted" in said[1] and not with_tag(uid), said)
        lk = look()
        r.check("9d the tag reads blank", lk.get("state") == "tag" and lk.get("blank"), lk)
    except Exception as e:
        r.check("ran to the end", False, "%s: %s" % (e.__class__.__name__, e))
    finally:
        # tidy up: delete every spool this run made, then check the rest are exactly as they were
        try:
            after = spools()
            mine = [i for i in after if i not in before]
            for i in mine:
                sm("DELETE", "/api/v1/spool/%d" % i)
            r.say("deleted the %d test spool(s) this run made: %s" % (len(mine), mine))
            for i in [i for i in filaments() if i not in fil_before]:
                sm("DELETE", "/api/v1/filament/%d" % i)
            for i in [i for i in vendors() if i not in ven_before]:
                sm("DELETE", "/api/v1/vendor/%d" % i)
            def same(a, b):
                return {k: v for k, v in a.items() if k not in ("filament", "vendor")} ==                        {k: v for k, v in b.items() if k not in ("filament", "vendor")}
            r.check("7a every filament and brand that was there before is exactly as it was",
                    filaments().keys() == fil_before.keys() and vendors().keys() == ven_before.keys()
                    and all(same(filaments()[i], fil_before[i]) for i in fil_before)
                    and all(same(vendors()[i], ven_before[i]) for i in ven_before))
            after = spools()
            changed = [i for i in before if i not in after or
                       {k: v for k, v in after[i].items() if k not in ("filament",)} !=
                       {k: v for k, v in before[i].items() if k not in ("filament",)}]
            r.check("7  every spool that was there before is exactly as it was", not changed and set(after) == set(before),
                    {"changed": changed, "extra": [i for i in after if i not in before]})
        except Exception as e:
            r.check("7  tidy up", False, e)
        try:
            screen = {k: v for k, v in st.heads_view(printer.status())["heads"][head - 1].items() if k in ("brand", "type", "subtype", "colour")}
            r.say("printer screen, head %d: before %s, after %s" % (head, screen_before, screen))
        except Exception:
            pass
        print("\n%d passed, %d failed%s" % (len(r.passed), len(r.failed),
              "" if not r.failed else ":\n  " + "\n  ".join(r.failed)))
        print("log: %s" % os.path.join(scratch, st.LOG_NAME))
    sys.exit(1 if r.failed else 0)


if __name__ == "__main__":
    main()
