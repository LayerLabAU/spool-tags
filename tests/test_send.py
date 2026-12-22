"""Spool Tags -> Spoolman / SimplyPrint, against small fake servers on this PC (real HTTP, real
Web class). Run: python -I tests/test_send.py"""
import json
import re
import sys
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import spool_tags as st  # noqa: E402

st.log = lambda msg: None
st.save_prefs = lambda p: None


class Fake:
    """Spoolman's and SimplyPrint's API, only as far as Spool Tags uses it."""

    def __init__(self):
        self.vendors, self.filaments, self.spools, self.fields = [], [], [], []
        self.fil_fields = []
        self.sp, self.sp_keys, self.calls = {}, [], []
        self.down = False
        self.link_works = True
        # filament types as a real SimplyPrint account has them (2026-12-09): brand lines, then generic ones
        self.types = [
            {"id": 11, "material_type_name": "PETG", "profile_name": "PETG", "generic": 0, "brand": {"name": "SUNLU"}, "deleted": 0},
            {"id": 12, "material_type_name": "PLA", "profile_name": "Silk PLA+", "generic": 0, "brand": {"name": "SUNLU"}, "deleted": 0},
            {"id": 13, "material_type_name": "PLA", "profile_name": "PLA", "generic": 0, "brand": {"name": "SUNLU"}, "deleted": 0},
            {"id": 20, "material_type_name": "PLA", "profile_name": None, "generic": 1, "brand": None, "deleted": 0},
            {"id": 21, "material_type_name": "PETG", "profile_name": None, "generic": 1, "brand": None, "deleted": 0},
            {"id": 22, "material_type_name": "TPE", "profile_name": None, "generic": 1, "brand": None, "deleted": 0},
            {"id": 23, "material_type_name": "TPU-AMS", "profile_name": None, "generic": 1, "brand": None, "deleted": 0},
            {"id": 99, "material_type_name": "ASA", "profile_name": None, "generic": 1, "brand": None, "deleted": 1},
        ]

    def handle(self, method, url, body, headers):
        u = urllib.parse.urlsplit(url)
        q = dict(urllib.parse.parse_qsl(u.query))
        path = u.path
        self.calls.append((method, path))
        if self.down:
            return 500, {"message": "Spoolman is having a moment"}
        # ---- Spoolman
        if path == "/api/v1/info":
            return 200, {"version": "0.27.1"}
        if path == "/api/v1/field/spool":
            return 200, self.fields
        if path == "/api/v1/field/filament":
            return 200, self.fil_fields
        if path.startswith("/api/v1/field/filament/") and method == "POST":
            assert body["field_type"] == "float"
            self.fil_fields.append(dict(body, key=path.rsplit("/", 1)[1]))
            return 200, self.fil_fields
        if path.startswith("/api/v1/field/spool/") and method == "POST":
            self.fields.append(dict(body, key=path.rsplit("/", 1)[1]))
            return 200, self.fields
        if path == "/api/v1/vendor":
            if method == "POST":
                v = dict(body, id=len(self.vendors) + 1)
                self.vendors.append(v)
                return 200, v
            return 200, [v for v in self.vendors if v["name"].lower() == q.get("name", "").lower()]
        if path == "/api/v1/filament":
            if method == "POST":
                assert body["density"] > 0 and body["diameter"] > 0
                f = dict(body, id=len(self.filaments) + 1)
                self.filaments.append(f)
                return 200, f
            return 200, [f for f in self.filaments if str(f["vendor_id"]) == q.get("vendor.id")]
        if path == "/api/v1/spool":
            if method == "POST":
                s = dict(body, id=len(self.spools) + 1, archived=False)
                self.spools.append(s)
                return 200, s
            fil = {f["id"]: f for f in self.filaments}           # Spoolman nests the filament
            return 200, [dict(s, filament=fil.get(s.get("filament_id"), {})) for s in self.spools
                         if not s.get("deleted") and (q.get("allow_archived") == "true" or not s.get("archived"))]
        if path.startswith("/api/v1/filament/") and method == "PATCH":
            f = self.filaments[int(path.rsplit("/", 1)[1]) - 1]
            f.update(body)
            return 200, f
        if path.startswith("/api/v1/spool/") and method == "DELETE":
            self.spools[int(path.rsplit("/", 1)[1]) - 1]["deleted"] = True
            return 200, {"message": "ok"}
        if path.startswith("/api/v1/spool/") and method == "PATCH":
            s = self.spools[int(path.rsplit("/", 1)[1]) - 1]
            s.update(body)
            return 200, s
        # ---- SimplyPrint
        if path.startswith("/777/"):
            self.sp_keys.append(headers.get("X-API-KEY"))
            if headers.get("X-API-KEY") != "secret-key":
                return 200, {"status": False, "message": "Invalid API key"}
            if path == "/777/filament/Create":
                need = ("color_name", "color_hex", "width", "density", "filament_type", "brand", "slicing_settings",
                        "amount", "total_length_type", "left_length_type", "total_length", "length_used")
                missing = [k for k in need if k not in body]
                if missing:
                    return 200, {"status": False, "message": "missing " + ",".join(missing)}
                bad = {}   # what the real API refused on 2026-12-09: a type NAME, and widths off its list
                if not isinstance(body["filament_type"], int):
                    bad["filament_type"] = {"integer": "The Filament type must be integer"}
                elif body["filament_type"] not in {x["id"] for x in self.types if not x["deleted"]}:
                    bad["filament_type"] = {"exists": "No such filament type"}
                if body["width"] not in (1.75, 2.85, 3.0):
                    bad["width"] = {"in": "The Width only allows '1.75', '2.85', or '3.00'"}
                if bad:
                    return 400, {"status": False, "message": "Validation failed", "errors": {"POST": bad}}
                if q.get("fid"):     # update in place, as the real one did 2026-12-10 (fid = the number)
                    hit = [s for s in self.sp.values() if str(s["id"]) == q["fid"]]
                    if not hit:
                        return 400, {"status": False, "message": "Failed to get filament (Filament doesn't exist)"}
                    hit[0].update(body, totalGrams=round(body["total_length"] * 1000), leftGrams=int(body["length_used"]))
                    return 200, {"status": True, "message": None}
                sid = "SP%02d" % (len(self.sp) + 1)
                # length_used is SimplyPrint's "how much is LEFT" (in left_length_type), not what's used
                self.sp[sid] = dict(body, nfcId=None, uid=sid, id=218600 + len(self.sp),
                                    totalGrams=round(body["total_length"] * 1000),
                                    # as the real one did 2026-12-10: "left" in kg is stored as 0; in g it's kept
                                    leftGrams=int(body["length_used"]) if body["left_length_type"] == "g" else 0)
                return 200, {"status": True, "filament_ids": [sid]}
            if path == "/777/filament/AssignNfc":
                if self.link_works == "silent":   # says yes, links nothing (the call isn't documented)
                    return 200, {"status": True}
                if not self.link_works:
                    return 400, {"status": False, "message": "nope"}
                hit = [s for s in self.sp.values() if str(s["id"]) == q.get("fid")]
                if not hit:   # what the real one said when given the 4-letter code
                    return 400, {"status": False, "message": "Failed to get filament (Filament doesn't exist)"}
                if not body.get("nfc_id"):
                    return 400, {"status": False, "message": "Validation failed", "errors": {"POST": {"nfc_id": {"required": "The Nfc id is required"}}}}
                if re.sub(r"[0-9A-Fa-f:]", "", body["nfc_id"]):   # the real one says yes and keeps the old one
                    return 200, {"status": True}
                hit[0]["nfcId"] = body["nfc_id"]
                return 200, {"status": True}
            if path == "/777/filament/GetSpecific":
                if q.get("uid") not in self.sp:
                    return 404, {"status": False, "message": "Spool not found or is invalid"}
                return 200, {"status": True, "data": self.sp[q["uid"]]}
            if path == "/777/filament/type/Get":
                return 200, {"status": True, "data": self.types}
            if path == "/777/filament/Delete":   # from SimplyPrint's API docs: GET, fid = the spool's number
                hit = [k for k, s in self.sp.items() if str(s["id"]) == q.get("fid")]
                if method != "GET" or not hit:
                    return 400, {"status": False, "message": "Failed to get filament (Filament doesn't exist)"}
                del self.sp[hit[0]]
                return 200, {"status": True, "message": None}
            if path == "/777/filament/GetFilament":
                return 200, {"status": True, "filament": self.sp}
        return 404, {"message": "no " + path}


FAKE = Fake()


class Handler(BaseHTTPRequestHandler):
    def _go(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n)) if n else None
        code, out = FAKE.handle(self.command, self.path, body, self.headers)
        data = json.dumps(out).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_GET = do_POST = do_PATCH = do_DELETE = _go

    def log_message(self, *a):
        pass


SERVER = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
threading.Thread(target=SERVER.serve_forever, daemon=True).start()
BASE = "http://127.0.0.1:%d" % SERVER.server_address[1]
st.SIMPLYPRINT_API = BASE

TAG = {"protocol": "openspool", "version": "1.0", "type": "PETG", "color_hex": "FFFFFF", "brand": "SUNLU",
       "min_temp": 230, "max_temp": 250, "bed_min_temp": 70, "bed_max_temp": 70, "weight": 1000, "cost": 24.5}


def reset():
    global FAKE
    FAKE = Fake()


def view_with(uid, spool, head=2):
    heads = [{"head": i, "job": None} for i in range(1, 5)]
    heads[head - 1]["job"] = {"state": "done", "armed": False, "uid": uid, "spool": spool}
    return {"heads": heads}


def prefs_on(spoolman=True, simplyprint=False):
    """Both on is refused from 0.19.9 (one place at a time). Tests that need both are run one
    place at a time below; an old prefs file with both on is built by hand, as it would be on disk."""
    p = {}
    st.apply_settings(p, "192.168.1.51", {"spoolman": spoolman, "spoolman_url": BASE, "location": "Main",
                                           "simplyprint": simplyprint and not spoolman, "sp_company": "777",
                                           "sp_key": "secret-key" if simplyprint else ""})
    if spoolman and simplyprint:
        st.sync_settings(p)["simplyprint"] = True      # an old setting from before the lock
    return p


def test_spoolman_makes_brand_filament_and_spool_at_the_head():
    reset()
    said = st.spoolman_send(st.Web(BASE), TAG, "04 D3 A1 E1 33 02 89", "Main head 2")
    assert [v["name"] for v in FAKE.vendors] == ["SUNLU"]
    f = FAKE.filaments[0]
    assert (f["material"], f["color_hex"], f["density"], f["weight"], f["price"]) == ("PETG", "FFFFFF", 1.27, 1000, 24.5)
    assert (f["settings_extruder_temp"], f["settings_bed_temp"]) == (230, 70)
    s = FAKE.spools[0]
    assert s["location"] == "Main head 2" and s["initial_weight"] == 1000 and s["price"] == 24.5
    assert json.loads(json.loads(s["extra"]["card_uids"])) == ["04d3a1e1330289"]   # as the Bridge writes it
    assert "nfc_uid" not in s["extra"]
    assert [f["key"] for f in FAKE.fields] == ["card_uids"] and FAKE.fields[0]["field_type"] == "text"
    assert said.startswith("Spoolman spool #1 at Main head 2")


def test_spoolman_reuses_the_filament_moves_the_old_spool_off_and_archives_a_retagged_one():
    reset()
    st.spoolman_send(st.Web(BASE), TAG, "AA01", "Main head 2")
    st.spoolman_send(st.Web(BASE), TAG, "AA02", "Main head 2")        # a second spool onto the same head
    assert len(FAKE.filaments) == 1 and len(FAKE.vendors) == 1
    assert FAKE.spools[0]["location"] == "" and FAKE.spools[1]["location"] == "Main head 2"
    said = st.spoolman_send(st.Web(BASE), dict(TAG, color_hex="000000"), "AA02", "Main head 3")  # tag AA02 rewritten
    assert FAKE.spools[1]["archived"] is True and "archived #2" in said
    assert len(FAKE.filaments) == 2 and FAKE.spools[2]["location"] == "Main head 3"


def _printer_made(uid_text, material="PETG", colour="FFFFFF", location=None):
    """A spool the printer's Spoolman Bridge added from the tag before Spool Tags sent it."""
    FAKE.vendors.append({"id": 50, "name": "Sunlu"})
    FAKE.filaments.append({"id": 50, "vendor_id": 50, "material": material, "name": "Basic", "color_hex": colour})
    FAKE.spools.append({"id": len(FAKE.spools) + 1, "filament_id": 50, "archived": False, "location": location,
                        "extra": {"card_uids": uid_text, "other": '"kept"'}})


def test_a_spool_the_printer_already_added_is_filled_in_not_doubled():
    reset()
    FAKE.fields.append({"key": "card_uids", "field_type": "text"})
    _printer_made(json.dumps('["04d3a1e1330289"]'))
    said = st.spoolman_send(st.Web(BASE), TAG, "04:D3:A1:E1:33:02:89", "Main head 2", empty_g=160)
    assert len(FAKE.spools) == 1, FAKE.spools                       # no second spool
    s = FAKE.spools[0]
    assert s["location"] == "Main head 2" and s["initial_weight"] == 1000 and s["spool_weight"] == 160
    assert s["filament_id"] != 50 and s["price"] == 24.5                # our fuller filament
    assert json.loads(json.loads(s["extra"]["card_uids"])) == ["04d3a1e1330289"] and s["extra"]["other"] == '"kept"'
    assert said.startswith("Spoolman spool #1") and "printer added" in said
    assert len(FAKE.fields) == 1                                        # the Bridge's field is used as it is


def test_bridge_spellings_of_the_tag_are_all_found():
    for text in ('"04D3A1E1330289"', '"04:d3:a1:e1:33:02:89, 0x0499"', json.dumps('["04 D3 A1 E1 33 02 89"]'), "04-D3-A1-E1-33-02-89"):
        assert "04D3A1E1330289" in st.spool_uids({"extra": {"card_uids": text}}), text
    assert st.spool_uids({"extra": {"nfc_uid": '"AA01"'}}) == ["AA01"]           # Spool Tags' older field
    assert st.spool_uids({"extra": {}}) == [] and st.spool_uids({}) == []


def test_a_tag_rewritten_for_a_different_filament_still_archives_the_printers_spool():
    reset()
    _printer_made(json.dumps('["aa02"]'), colour="000000", location="Main head 2")
    st.spoolman_send(st.Web(BASE), TAG, "AA02", "Main head 2")         # now white PETG on that tag
    assert FAKE.spools[0]["archived"] is True and st.spool_uids(FAKE.spools[0]) == []
    assert len(FAKE.spools) == 2 and st.spool_uids(FAKE.spools[1]) == ["AA02"]


def test_unlink_takes_the_tag_out_of_card_uids_and_keeps_the_others():
    reset()
    _printer_made(json.dumps('["04d3a1e1330289","0499"]'))
    said = st.spoolman_unlink(st.Web(BASE), "04D3A1E1330289")
    assert "#1" in said and st.spool_uids(FAKE.spools[0]) == ["0499"] and FAKE.spools[0]["extra"]["other"] == '"kept"'


def test_sync_sends_each_written_tag_once_and_retry_fixes_a_failure():
    reset()
    p = prefs_on()
    v = view_with("04D3", TAG)
    FAKE.down = True
    assert st.sync_written(p, v, "192.168.1.51")
    r = v["heads"][1]["sent"]["results"]["spoolman"]
    assert r[0] is False and "having a moment" in r[1]
    FAKE.down = False
    n = len(FAKE.calls)
    st.sync_written(p, view_with("04D3", TAG), "192.168.1.51")        # next poll: no resend by itself
    assert len(FAKE.calls) == n
    st.retry_sends(p, v["heads"][1]["sent"]["key"])
    v2 = view_with("04D3", TAG)
    st.sync_written(p, v2, "192.168.1.51")
    assert v2["heads"][1]["sent"]["results"]["spoolman"][0] is True
    assert len(FAKE.spools) == 1 and FAKE.spools[0]["location"] == "Main head 2"
    n = len(FAKE.calls)
    st.retry_sends(p, v["heads"][1]["sent"]["key"])                      # already sent: retry does nothing
    assert len(FAKE.calls) == n


def test_nothing_is_sent_when_both_are_off_or_the_tag_isnt_finished():
    reset()
    p = prefs_on(spoolman=False)
    assert not st.sync_written(p, view_with("04D3", TAG), "h")
    p = prefs_on()
    v = view_with("04D3", TAG)
    v["heads"][1]["job"]["state"] = "writing"
    assert not st.sync_written(p, v, "h")
    assert FAKE.calls == []


def test_simplyprint_makes_the_spool_links_the_tag_and_sends_the_key_only_there():
    reset()
    p = prefs_on(spoolman=False, simplyprint=True)
    v = view_with("04 D3 A1", TAG, head=1)
    st.sync_written(p, v, "192.168.1.51")
    ok, said = v["heads"][0]["sent"]["results"]["simplyprint"]
    assert ok and said == "SimplyPrint spool SP01, tag linked", said
    sp = FAKE.sp["SP01"]
    assert st.clean_uid(sp["nfcId"]) == "04D3A1" and sp["filament_type"] == 11 and sp["brand"] == "SUNLU"   # SUNLU's own PETG
    assert sp["color_name"] == "White" and sp["cost"] == 24.5
    assert sp["totalGrams"] == 1000 and sp["leftGrams"] == 1000, (sp["totalGrams"], sp["leftGrams"])
    assert sp["slicing_settings"]["nozzle_temp"] == 230 and sp["slicing_settings"]["bed_temp"] == 70
    assert set(FAKE.sp_keys) == {"secret-key"}


def test_simplyprint_gets_the_accounts_type_number():
    """SimplyPrint refuses a type NAME ('must be integer') - found on the first real write."""
    pick = lambda spool: st.simplyprint_type(FAKE.types, spool)["id"]
    reset()
    assert pick({"type": "PETG", "brand": "SUNLU"}) == 11                     # the brand's own
    assert pick({"type": "PLA", "brand": "SUNLU", "subtype": "Silk"}) == 12   # the brand's line for the subtype
    assert pick({"type": "PLA", "brand": "SUNLU"}) == 13                      # the brand's plain one
    assert pick({"type": "PLA", "brand": "Generic"}) == 20                    # generic
    assert pick({"type": "PETG", "brand": "Elegoo"}) == 21                    # brand it doesn't know: generic
    assert pick({"type": "TPU", "brand": "Generic"}) == 22                    # no TPU type: TPE
    assert pick({"type": "PLA+", "brand": "Generic"}) == 20
    for missing in ({"type": "ASA"}, {"type": "PEEK"}, {"type": ""}):      # ASA's only type is deleted
        try:
            pick(missing)
        except ValueError as e:
            assert "SimplyPrint" in str(e) or "material" in str(e)
        else:
            raise AssertionError(missing)


def test_simplyprint_gets_the_hueforge_td_in_the_note():
    reset()
    st.simplyprint_send(st.Web(BASE, {"X-API-KEY": "secret-key"}), "777", dict(TAG, td=4.2), "04D3A1E1330289")
    note = list(FAKE.sp.values())[0]["custom_note"]
    assert note == "TD 4.2 mm (HueForge). NFC tag 04D3A1E1330289, written by Spool Tags", note
    assert "TD" not in st.simplyprint_body(TAG, "04D3A1E1330289")["custom_note"]


def test_simplyprint_refusal_says_which_field():
    reset()
    p = prefs_on(spoolman=False, simplyprint=True)
    real = st.simplyprint_body
    st.simplyprint_body = lambda spool, uid, ftype=None, size=0: dict(real(spool, uid, ftype, size), width=9.99)
    try:
        v = view_with("04D3", TAG)
        st.sync_written(p, v, "h")
    finally:
        st.simplyprint_body = real
    ok, said = v["heads"][1]["sent"]["results"]["simplyprint"]
    assert not ok and "Validation failed" in said and "Width only allows" in said, said


def test_simplyprint_says_so_when_the_tag_link_didnt_take():
    for how in (False, "silent"):   # refused, or "yes" with nothing linked: both read back as not linked
        reset()
        FAKE.link_works = how
        p = prefs_on(spoolman=False, simplyprint=True)
        v = view_with("04D3", TAG)
        st.sync_written(p, v, "h")
        ok, said = v["heads"][1]["sent"]["results"]["simplyprint"]
        assert ok and "NOT linked" in said and FAKE.sp["SP01"]["nfcId"] is None, (how, said)


def test_simplyprint_part_spool_arrives_with_its_weight():
    """2026-12-10: the spool reached SimplyPrint without its weight (length_used 0 = 'none left')."""
    reset()
    p = prefs_on(spoolman=False, simplyprint=True)
    v = view_with("04D3", dict(TAG, weight=404, cost=9.29))
    st.sync_written(p, v, "h")
    sp = FAKE.sp["SP01"]
    assert sp["totalGrams"] == 404 and sp["leftGrams"] == 404 and sp["cost"] == 9.29, sp


def test_a_tag_written_again_is_sent_again():
    """2026-12-10: deleted the spool in SimplyPrint, wrote the same tag again on Left - nothing.
    The same tag with the same spool on it was taken as 'already sent'. A NEW write must send again;
    the old finished job still showing must not."""
    reset()
    p = prefs_on(spoolman=False, simplyprint=True)
    v = view_with("04D3", TAG)
    st.sync_written(p, v, "h")
    assert len(FAKE.sp) == 1
    st.sync_written(p, view_with("04D3", TAG), "h")          # same finished job, polled again: no resend
    assert len(FAKE.sp) == 1
    del FAKE.sp["SP01"]                                      # deleted in SimplyPrint, as a user would
    st.mark_armed(p, "h", 2)                                 # written again from the window
    st.sync_written(p, view_with("04D3", TAG), "h")          # old job still showing 'done': not yet
    assert len(FAKE.sp) == 0
    armed = view_with("04D3", TAG); armed["heads"][1]["job"]["state"] = "waiting"
    st.sync_written(p, armed, "h")                           # the printer has taken the new write
    st.sync_written(p, view_with("04D3", TAG), "h")          # ...and finished it
    assert len(FAKE.sp) == 1, FAKE.sp.keys()             # made again
    st.sync_written(p, view_with("04D3", TAG), "h")          # once only
    assert len(FAKE.sp) == 1 and FAKE.calls.count(("POST", "/777/filament/Create")) == 2


def _sent_and_cleared(unlink, old_done=False):
    """A tag sent to both, then cleared on head 2 (unlink or not); returns prefs and the view."""
    reset()
    p = prefs_on(spoolman=True, simplyprint=True)
    st.sync_written(p, view_with("04D3A1", TAG), "h")
    assert st.spool_uids(FAKE.spools[0]) == ["04D3A1"] and st.clean_uid(FAKE.sp["SP01"]["nfcId"]) == "04D3A1"
    st.mark_clearing(p, "h", 2, unlink, old_done)
    def clearing(state):
        v = view_with("04D3A1", {}, head=2)
        v["heads"][1]["job"].update(state=state, clear=True)
        return v
    return p, clearing


def test_clear_only_leaves_spoolman_and_simplyprint_alone():
    p, clearing = _sent_and_cleared(unlink=False)
    v = clearing("done")
    st.sync_written(p, v, "h")
    assert v["heads"][1]["cleared"]["results"] == {}
    assert st.spool_uids(FAKE.spools[0]) == ["04D3A1"] and st.clean_uid(FAKE.sp["SP01"]["nfcId"]) == "04D3A1"


def test_clear_and_unlink_takes_the_tag_off_both_and_keeps_the_spools():
    p, clearing = _sent_and_cleared(unlink=True)
    v = clearing("done")
    st.sync_written(p, v, "h")
    res = v["heads"][1]["cleared"]["results"]
    assert res["spoolman"][0] and "#1" in res["spoolman"][1], res
    assert res["simplyprint"][0] and "SP01" in res["simplyprint"][1], res
    assert st.spool_uids(FAKE.spools[0]) == [] and not FAKE.spools[0]["archived"]   # kept, untagged
    assert FAKE.sp["SP01"]["nfcId"] == st.SP_NO_TAG and st.clean_uid(FAKE.sp["SP01"]["nfcId"]) != "04D3A1"
    n = len(FAKE.calls)
    st.sync_written(p, clearing("done"), "h")        # polled again: once only
    assert not [c for c in FAKE.calls[n:] if c[0] in ("PATCH", "POST")]


def test_wrong_spool_deletes_only_the_spools_spool_tags_made():
    """2026-12-10: a tag written on the wrong spool by mistake - take its spools away again."""
    p, clearing = _sent_and_cleared(unlink="delete")
    assert p["made"]["04D3A1"]["spoolman"] == "1" and p["made"]["04D3A1"]["simplyprint"] == "SP01"
    v = view_with("04D3A1", {}, head=2)
    v["heads"][1]["tag"], v["heads"][1]["loaded"] = "04D3A1", True
    st.add_where(dict(p, send=dict(p["send"], simplyprint=False)), v)
    assert v["heads"][1]["made"] == {"spoolman": "1"}           # only places still switched on
    v = clearing("done")
    st.sync_written(p, v, "h")
    res = v["heads"][1]["cleared"]["results"]
    assert res["spoolman"] == [True, "Spoolman: spool #1 deleted"], res
    assert res["simplyprint"] == [True, "SimplyPrint: spool SP01 deleted"], res
    assert FAKE.spools[0].get("deleted") and "SP01" not in FAKE.sp
    assert not p["made"]["04D3A1"].get("spoolman") and not p["made"]["04D3A1"].get("simplyprint")


def test_wrong_spool_leaves_a_spool_it_didnt_make_or_that_has_another_tag():
    reset()
    p = prefs_on(spoolman=True)
    _printer_made("04-d3-a1")                                     # the Bridge made this one from the tag
    st.sync_written(p, view_with("04D3A1", TAG), "h")
    assert "04D3A1" not in (p.get("made") or {})
    st.mark_clearing(p, "h", 2, "delete", False)
    v = view_with("04D3A1", {}, head=2); v["heads"][1]["job"].update(clear=True)
    st.sync_written(p, v, "h")
    v = view_with("04D3A1", {}, head=2); v["heads"][1]["job"].update(clear=True)
    st.sync_written(p, v, "h")
    res = v["heads"][1]["cleared"]["results"]["spoolman"]
    assert res[0] and "kept" in res[1] and not FAKE.spools[0].get("deleted"), res
    # made by Spool Tags, but the tag has since gone on another spool: left alone
    reset()
    p = prefs_on(spoolman=True)
    st.sync_written(p, view_with("04BBBB", TAG), "h")
    FAKE.spools[0]["extra"] = st.card_uids_extra(FAKE.spools[0], drop="04BBBB")
    ok, said = st.remove_one(p, "spoolman", "04BBBB")
    assert ok and "left alone" in said and not FAKE.spools[0].get("deleted"), said
    reset()
    p = prefs_on(spoolman=False, simplyprint=True)
    st.sync_written(p, view_with("04CCCC", TAG), "h")
    FAKE.sp["SP01"]["nfcId"] = "04:DD:DD"                          # SimplyPrint's spool now has another tag
    ok, said = st.remove_one(p, "simplyprint", "04CCCC")
    assert ok and "left alone" in said and "SP01" in FAKE.sp, said
    # 2026-12-10: the spool Spool Tags made had been deleted already - say so, not "has another tag"
    reset()
    p = prefs_on(spoolman=True, simplyprint=True)
    st.sync_written(p, view_with("04EEEE", TAG), "h")
    del FAKE.sp["SP01"]; FAKE.spools[0]["deleted"] = True
    ok, said = st.remove_one(p, "simplyprint", "04EEEE")
    assert ok and "isn't in SimplyPrint any more" in said, said
    ok, said = st.remove_one(p, "spoolman", "04EEEE")
    assert ok and "isn't in Spoolman any more" in said, said


def test_an_old_finished_clear_is_not_taken_for_the_new_one():
    p, clearing = _sent_and_cleared(unlink=True, old_done=True)
    st.sync_written(p, clearing("done"), "h")        # the old clear, still showing
    assert st.clean_uid(FAKE.sp["SP01"]["nfcId"]) == "04D3A1"
    st.sync_written(p, clearing("writing"), "h")     # the new one has started
    st.sync_written(p, clearing("done"), "h")
    assert FAKE.sp["SP01"]["nfcId"] == st.SP_NO_TAG


def test_window_clears_only_on_a_printer_that_can():
    sent = []

    class P:
        def __init__(self, helps):
            self.helps = helps
        def gcode(self, s):
            sent.append(s)
        def status(self):
            return {"rfid_rw_test": {"jobs": [None] * 4}}
        def call(self, path, form=None):
            assert path == "/printer/gcode/help"
            return self.helps
    reset()
    p = prefs_on()
    st.save_prefs = lambda x: None
    w = st.SpoolTagsWindow([{"name": "U1", "host": "192.168.1.51"}], [], p)
    w.read = lambda: {}
    old = P({"RFID_ARM_SPOOL": "", "RFID_DISARM": ""})
    w._printer = lambda: old
    r = w.answer({"clear": {"head": 2, "unlink": True}})
    assert "Spool Tags Writer" in (r.get("error") or "") and sent == [], (r, sent)
    new = P({"RFID_ARM_SPOOL": "", "RFID_ARM_CLEAR": ""})
    w._printer = lambda: new
    r = w.answer({"clear": {"head": 2, "unlink": True}})
    assert "error" not in r and sent == ["RFID_ARM_CLEAR CHANNEL=1 SECONDS=180"], (r, sent)
    assert p["clearing"]["192.168.1.51|2"] == {"unlink": True, "st": "seen"}


def test_both_at_once():
    reset()
    p = prefs_on(spoolman=True, simplyprint=True)
    v = view_with("04D3", TAG)
    st.sync_written(p, v, "192.168.1.51")
    res = v["heads"][1]["sent"]["results"]
    assert res["spoolman"][0] and res["simplyprint"][0] and len(FAKE.spools) == 1 and len(FAKE.sp) == 1


def test_the_api_key_never_reaches_the_page_and_blank_keeps_it():
    p = prefs_on(spoolman=False, simplyprint=True)
    w = st.SpoolTagsWindow([{"name": "U1", "host": "192.168.1.51"}], [], p)
    assert "secret-key" not in w.html()
    assert "secret-key" not in json.dumps(st.settings_view(p, "192.168.1.51"))
    st.apply_settings(p, "192.168.1.51", {"simplyprint": True, "sp_company": "777", "sp_key": ""})
    assert p["send"]["sp_key"] == "secret-key"
    try:
        st.apply_settings({}, "h", {"simplyprint": True, "sp_company": "", "sp_key": "x"})
    except ValueError:
        pass
    else:
        raise AssertionError("SimplyPrint switched on without a company ID")


def test_window_test_button_and_missing_printer_plugin_message():
    reset()
    p = prefs_on()
    w = st.SpoolTagsWindow([{"name": "U1", "host": "192.168.1.51"}], [], p)
    w._printer = lambda: type("P", (), {"status": lambda self: {"print_task_config": {}}})()
    out = w.answer({"send_test": "spoolman"})
    assert out["test"] == {"target": "spoolman", "ok": True, "text": "Spoolman 0.27.1 is there"}
    assert "Bespok3d" in out["error"]


def test_empty_spool_weight_reaches_spoolman_from_the_write():
    reset()
    p = prefs_on()
    w = st.SpoolTagsWindow([{"name": "U1", "host": "192.168.1.51"}], [], p)
    w._printer = lambda: type("P", (), {"gcode": lambda self, c: None,
                                        "status": lambda self: {"rfid_rw_test": {"jobs": [None] * 4}}})()
    w.read = lambda: {}
    w.answer({"write_all": [{"head": 3, "spool": {"type": "PETG", "colour": "FFFFFF", "weight": 812, "empty_g": 188}}]})
    v = view_with("04D3", dict(TAG, weight=812), head=3)
    st.sync_written(p, v, "192.168.1.51")
    assert v["heads"][2]["sent"]["results"]["spoolman"][0]
    s = FAKE.spools[0]
    assert s["initial_weight"] == 812 and s["spool_weight"] == 188 and s["location"] == "Main head 3"
    assert FAKE.filaments[0]["spool_weight"] == 188


def test_a_part_used_spool_goes_as_its_size_with_what_is_left():
    """2026-12-10: a weighed spool (510 g left on a 1 kg reel) reached SimplyPrint as a FULL 510 g
    spool. The size picked when weighing now goes as the spool's size, the weighing as what's left."""
    reset()
    p = prefs_on(spoolman=True, simplyprint=True)
    w = st.SpoolTagsWindow([{"name": "U1", "host": "192.168.1.51"}], [], p)
    w._printer = lambda: type("P", (), {"gcode": lambda self, c: None,
                                        "status": lambda self: {"rfid_rw_test": {"jobs": [None] * 4}}})()
    w.read = lambda: {}
    w.answer({"write_all": [{"head": 2, "spool": {"type": "PLA", "colour": "D4AF37", "weight": 510, "size": 1000,
                                                  "empty_g": 189}}]})
    v = view_with("04D3", dict(TAG, weight=510), head=2)
    st.sync_written(p, v, "192.168.1.51")
    s = FAKE.spools[0]
    assert s["initial_weight"] == 1000 and s["used_weight"] == 490, s
    assert FAKE.filaments[0]["weight"] == 1000, FAKE.filaments[0]
    sp = FAKE.sp["SP01"]
    assert sp["totalGrams"] == 1000 and sp["leftGrams"] == 510, sp


def test_a_full_spool_still_goes_as_full():
    reset()
    st.spoolman_send(st.Web(BASE), dict(TAG, weight=1000), "AA", "Main head 1")
    s = FAKE.spools[0]
    assert s["initial_weight"] == 1000 and s["used_weight"] == 0
    assert st.spool_size({"weight": 510}) == 510 and st.spool_size({"weight": 510, "size": 1000}) == 1000
    assert st.spool_size({"weight": 1200, "size": 1000}) == 1200       # never less than what's on it


def test_no_empty_weight_sends_none():
    reset()
    st.spoolman_send(st.Web(BASE), TAG, "AA", "Main head 1")
    assert "spool_weight" not in FAKE.spools[0] and "spool_weight" not in FAKE.filaments[0]



def test_simplyprint_fills_in_the_spool_the_printer_plugin_already_tagged():
    # 2026-12-10: the printer's SimplyPrint plugin can link the tag first; no second spool
    reset()
    FAKE.sp["PX01"] = {"id": 219177, "uid": "PX01", "nfcId": "04:D3:A1:E1:33:02:89", "cost": 0, "leftGrams": 0,
                       "brand": "SUNLU", "deleted": False}
    p = prefs_on(spoolman=False, simplyprint=True)
    st.sync_written(p, view_with("04D3A1E1330289", TAG), "h")
    said = list(p["sent"].values())[0]["results"]["simplyprint"]
    assert said[0] and "PX01" in said[1] and "filled in" in said[1], said
    assert list(FAKE.sp) == ["PX01"], list(FAKE.sp)
    assert FAKE.sp["PX01"]["cost"] == TAG["cost"] and FAKE.sp["PX01"]["leftGrams"] == TAG["weight"], FAKE.sp["PX01"]
    assert "04D3A1E1330289" not in (p.get("made") or {}), "Wrong spool? must not delete a spool it didn't make"


def test_spoolman_brings_an_old_filament_up_to_this_spools_price():
    # 2026-12-10: the filament kept 15.29 from a 510 g test while the spool said 29.99
    reset()
    web = st.Web(BASE)
    st.spoolman_send(web, dict(TAG, cost=15.29, weight=510), "04AA", "Main head 1", size=510)
    st.spoolman_send(web, dict(TAG, cost=29.99, weight=1000), "04BB", "Main head 2", size=1000)
    assert len(FAKE.filaments) == 1
    assert FAKE.filaments[0]["price"] == 29.99 and FAKE.filaments[0]["weight"] == 1000, FAKE.filaments[0]


def test_wrong_spool_deletes_a_spool_the_bridge_added_from_this_write():
    # 2026-12-10: with the Bridge on, it always makes the spool first, so Wrong spool? never showed
    import time as _t
    reset()
    p = prefs_on(spoolman=True)
    _printer_made("04-d3-a1")
    FAKE.spools[0]["registered"] = _t.strftime("%Y-%m-%dT%H:%M:%SZ", _t.gmtime())
    st.sync_written(p, view_with("04D3A1", TAG), "h")
    assert p["made"]["04D3A1"].get("spoolman") == "1", p.get("made")
    ok, said = st.remove_one(p, "spoolman", "04D3A1")
    assert ok and "deleted" in said and FAKE.spools[0].get("deleted"), said
    # ...but a Bridge spool from an hour ago is not this write's
    reset()
    p = prefs_on(spoolman=True)
    _printer_made("04-d3-a1")
    FAKE.spools[0]["registered"] = _t.strftime("%Y-%m-%dT%H:%M:%SZ", _t.gmtime(_t.time() - 3600))
    st.sync_written(p, view_with("04D3A1", TAG), "h")
    assert "04D3A1" not in (p.get("made") or {}), p.get("made")


def test_wrong_spool_never_deletes_a_spool_that_has_been_printed_from():
    reset()
    p = prefs_on(spoolman=True)
    st.sync_written(p, view_with("04CCCC", TAG), "h")
    FAKE.spools[0]["first_used"] = "2026-12-10T04:00:00Z"
    ok, said = st.remove_one(p, "spoolman", "04CCCC")
    assert ok and "printed from" in said and not FAKE.spools[0].get("deleted"), said

def test_spoolman_keeps_the_hueforge_td_on_the_filament():
    reset()
    st.spoolman_send(st.Web(BASE), dict(TAG, td=4.2), "AA01", "Main head 1")
    assert [f["key"] for f in FAKE.fil_fields] == ["td"]
    assert json.loads(FAKE.filaments[0]["extra"]["td"]) == 4.2
    st.spoolman_send(st.Web(BASE), dict(TAG, td=3.8), "AA02", "Main head 2")   # same filament, measured again
    assert len(FAKE.filaments) == 1 and json.loads(FAKE.filaments[0]["extra"]["td"]) == 3.8
    assert len(FAKE.fil_fields) == 1                                            # the field is made once
    reset()
    st.spoolman_send(st.Web(BASE), TAG, "AA03", "Main head 1")                  # no TD: nothing added
    assert FAKE.fil_fields == [] and "extra" not in FAKE.filaments[0]


if __name__ == "__main__":
    n = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn(); n += 1; print("ok", name)
    print(n, "passed")
