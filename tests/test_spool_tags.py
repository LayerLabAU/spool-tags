"""Spool Tags add-on: presets -> printer command -> what the printer writes. Run: python -I tests/test_spool_tags.py

The printer side is the real spool_tags_writer.py from ~/spool-tags-writer, and the command goes through a copy
of the U1 Klipper's own parameter splitter (klippy/gcode.py), so these check the whole path."""
import json
import os
import re
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import spool_tags as st  # noqa: E402
st.log = lambda msg: None   # test runs stay out of the real log
sys.path.insert(0, str(Path.home() / "spool-tags-writer" / "spool_tags_writer" / "files" / "klipper" / "extras"))
import spool_tags_writer as rw  # noqa: E402

# --- copied from the U1's klippy/gcode.py (extended command parsing) ---------------------------
extended_r = re.compile(
    r'^\s*(?:N[0-9]+\s*)?'
    r'(?P<cmd>[a-zA-Z_][a-zA-Z0-9_]+)(?:\s+|$)'
    r'(?P<args>[^#*;]*?)'
    r'\s*(?:[#*;].*)?$')


def _split_gcode_params(eargs):
    result, current, in_quote, quote_char = [], [], False, None
    for ch in eargs:
        if in_quote:
            if ch == quote_char:
                in_quote = False
            else:
                current.append(ch)
        elif ch in ('"', "'"):
            in_quote, quote_char = True, ch
        elif ch in (' ', '\t'):
            if current:
                result.append(''.join(current))
                current = []
        else:
            current.append(ch)
    if current:
        result.append(''.join(current))
    return result


def klipper_params(line):
    line = line.strip()
    cpos = line.find(';')                      # _process_commands drops ';' comments first
    if cpos >= 0:
        line = line[:cpos]
    m = extended_r.match(line)
    assert m, line
    return m.group("cmd").upper(), {k.upper(): v for k, v in (a.split("=", 1) for a in _split_gcode_params(m.group("args")))}


class Gcmd:
    error = RuntimeError

    def __init__(self, params):
        self.p = params

    def get(self, k, default=None):
        return self.p.get(k, default)

    def get_int(self, k, default=None, minval=None, maxval=None):
        v = int(self.p.get(k, default))
        assert (minval is None or v >= minval) and (maxval is None or v <= maxval), (k, v)
        return v


def printer_spool(line, screen=None):
    """What the printer would write for this command line: the OpenSpool dict."""
    cmd, params = klipper_params(line)
    assert cmd == "RFID_ARM_SPOOL", cmd

    class P(rw.RfidRwTest):
        def __init__(self):
            pass

        def _screen(self, ch):
            return dict(screen or {"brand": "SCREEN", "material": "ABS", "subtype": "Matte", "rgba": "123456FF"})
    return int(params["CHANNEL"]), P()._spool_from(Gcmd(params), int(params["CHANNEL"]))


# --- presets ------------------------------------------------------------------------------------
SUNLU_PETG = {"filament_type": ["PETG"], "filament_vendor": ["SUNLU"], "nozzle_temperature": ["230"],
              "textured_plate_temp": ["70"], "hot_plate_temp": ["75"], "default_filament_colour": [""],
              "filament_colour": ["#FFFFFF"]}


def test_preset_entry_reads_type_brand_temps_and_colour():
    e = st.preset_entry("SUNLU PETG - BLIND STOPPER", SUNLU_PETG.get, user=True)
    assert e == {"name": "SUNLU PETG - BLIND STOPPER", "brand": "SUNLU", "type": "PETG", "subtype": "",
                 "colour": "FFFFFF", "temp": 230, "bed": 70, "user": True, "cost_kg": 0}, e
    priced = st.preset_entry("X", dict(SUNLU_PETG, filament_cost=["24.5"]).get)
    assert priced["cost_kg"] == 24.5
    silk = st.preset_entry("SUNLU Silk PLA+ - Coolplate", dict(SUNLU_PETG, filament_type=["PLA+"]).get)
    assert silk["subtype"] == "Silk" and silk["type"] == "PLA+"
    gen = st.preset_entry("Generic PLA @System", {"filament_type": "PLA", "filament_vendor": "Generic"}.get)
    assert gen["brand"] == "" and gen["temp"] == 0
    assert st.preset_entry("Empty", {}.get) is None


def test_tpu_air_is_not_a_material_subtype_clash():
    e = st.preset_entry("Siraya TPU Air - BLIND STOPPER 270C", {"filament_type": ["TPU"], "filament_vendor": ["Siraya Tech"],
                                                               "nozzle_temperature": ["270"]}.get)
    assert (e["brand"], e["type"], e["subtype"], e["temp"]) == ("Siraya Tech", "TPU", "Air", 270)


# --- the command, read back the way the printer reads it ----------------------------------------
def test_command_round_trips_through_klipper_and_the_writer():
    spool = {"brand": "SUNLU", "type": "petg", "subtype": "", "colour": "ff8800", "temp": 230, "bed": 70}
    line = st.arm_command(4, spool)
    ch, d = printer_spool(line)
    assert ch == 3
    assert d == {"protocol": "openspool", "version": "1.0", "type": "PETG", "color_hex": "FF8800", "brand": "SUNLU",
                 "min_temp": 230, "max_temp": 260, "bed_min_temp": 70, "bed_max_temp": 70}, d


def test_screen_values_never_leak_into_a_written_tag():
    """Every field the page leaves empty must be sent as 'none', not left for the printer to fill
    from what its screen shows for that head."""
    ch, d = printer_spool(st.arm_command(1, {"type": "PLA", "colour": "000000"}))
    assert d["brand"] == "Generic" and "subtype" not in d and d["type"] == "PLA" and d["color_hex"] == "000000", d


def test_brand_with_spaces_and_nasty_characters():
    spool = {"brand": 'Siraya "Tech"; M112 #x', "type": "TPU", "subtype": "Air", "colour": "#00FF00", "temp": 270, "bed": 40}
    line = st.arm_command(2, spool)
    assert ";" not in line and "#" not in line.replace("COLOR=", "")
    ch, d = printer_spool(line)
    assert (ch, d["brand"], d["subtype"], d["min_temp"], d["bed_min_temp"]) == (1, "Siraya Tech M112 x", "Air", 270, 40), d


def test_hueforge_td_reaches_the_tag_and_comes_back():
    spool = {"type": "PLA", "colour": "000000", "td": "4.25"}
    line = st.arm_command(1, spool)
    assert "TD=4.2" in line or "TD=4.3" in line, line
    ch, d = printer_spool(st.arm_command(1, {"type": "PLA", "td": 3.6}))
    assert d["td"] == 3.6, d
    assert st.spool_from_tag(d)["td"] == 3.6                     # a rewrite keeps it
    assert "TD=" not in st.arm_command(1, {"type": "PLA"})
    assert st.clean_spool({"name": "A", "type": "PLA", "td": "5"})["td"] == 5
    assert st.clean_spool({"name": "A", "type": "PLA"})["td"] == 0
    assert st._to_write({"type": "PLA", "td": 2.4})["td"] == 2.4  # Smart tag writes it too
    try:
        st.arm_command(1, {"type": "PLA", "td": 500})
        raise AssertionError("took 500 mm as a TD")
    except ValueError:
        pass


def test_overwrite_and_bad_input():
    assert "OVERWRITE=1" in st.arm_command(1, {"type": "PLA"}, overwrite=True)
    assert "OVERWRITE" not in st.arm_command(1, {"type": "PLA"})
    for head, spool in ((0, {"type": "PLA"}), (5, {"type": "PLA"}), (1, {"type": " "}), (1, {})):
        try:
            st.arm_command(head, spool)
        except ValueError:
            continue
        raise AssertionError((head, spool))
    assert st.disarm_command(3) == "RFID_DISARM CHANNEL=2"


def test_temperatures_are_clamped_to_what_the_printer_accepts():
    ch, d = printer_spool(st.arm_command(1, {"type": "PLA", "temp": 999, "bed": 500}))
    assert d["min_temp"] == 350 and d["bed_min_temp"] == 120


# --- reading the printer ------------------------------------------------------------------------
def test_heads_view():
    status = {"print_task_config": {"filament_vendor": ["SUNLU", "NONE", "", ""], "filament_type": ["PETG", "PLA", "", ""],
                                    "filament_sub_type": ["NONE", "Matte", "", ""],
                                    "filament_color_rgba": ["FFFFFFFF", "000000FF", "", ""],
                                    "filament_exist": [True, True, False, False]},
              "rfid_rw_test": {"jobs": [None, {"state": "writing", "armed": True}, None, None],
                               "tags": ["04D3A1E1330289", "", "", ""]},
              "print_stats": {"state": "standby"}}
    v = st.heads_view(status)
    h1, h2, h3 = v["heads"][0], v["heads"][1], v["heads"][2]
    assert (h1["brand"], h1["type"], h1["subtype"], h1["colour"], h1["tag"]) == ("SUNLU", "PETG", "", "FFFFFF", "04D3A1E1330289")
    assert (h2["brand"], h2["subtype"], h2["colour"]) == ("", "Matte", "000000") and h2["job"]["state"] == "writing"
    assert not h3["loaded"] and v["plugin"] and st.busy(v)
    no_plugin = st.heads_view({"print_task_config": status["print_task_config"]})
    assert not no_plugin["plugin"] and not st.busy(no_plugin) and no_plugin["heads"][0]["tag"] == ""


def test_an_empty_head_has_no_tag_even_if_one_was_read_there_before():
    """Left head 2, 2026-12-10: the spool was out, but the printer add-on still had its tag from
    before, and the page offered "Clear tag" for a spool that wasn't there."""
    status = {"print_task_config": {"filament_exist": [True, False, False, False]},
              "rfid_rw_test": {"jobs": [None] * 4, "tags": ["04D3A1E1330289", "04D3A1E1330289", "", ""]}}
    h = st.heads_view(status)["heads"]
    assert h[0]["tag"] == "04D3A1E1330289" and h[1]["tag"] == ""
    assert "isLoaded(h) && (h.tag" in st.PAGE      # and the Clear tag link checks it too


def test_page_has_its_data_slot_and_no_stray_template_marks():
    assert st.PAGE.count("__DATA__") == 1
    w = st.SpoolTagsWindow([{"name": "U1 - Left", "host": "192.168.1.50"}], [], {})
    html = w.html()
    assert "__DATA__" not in html and '"host": "192.168.1.50"' in html
    w2 = st.SpoolTagsWindow([], [{"name": "</script><b>", "brand": "", "type": "PLA"}], {})
    assert "</script><b>" not in w2.html()


def test_a_look_shows_what_the_tag_holds_while_it_is_fresh():
    lk = {"state": "tag", "uid": "04D3A1E1330289", "blank": False, "readable": True, "age": 3,
          "spool": {"brand": "SUNLU", "type": "PLA", "subtype": "Silk", "color_hex": "D4AF37"}}
    status = {"print_task_config": {"filament_exist": [False] * 4},
              "rfid_rw_test": {"jobs": [None] * 4, "tags": [""] * 4, "peek": True, "looking": [],
                               "looked": [None, lk, dict(lk, age=999), {"state": "none", "age": 1}]}}
    v = st.heads_view(status)
    h = v["heads"]
    assert h[1]["looked"]["spool"] == {"brand": "SUNLU", "type": "PLA", "subtype": "Silk", "colour": "D4AF37", "weight": 0}
    assert h[0]["looked"] is None and h[2]["looked"] is None, "an old look is still shown"
    assert h[3]["looked"]["state"] == "none" and v["peek"]
    assert "seenTag(h)) && !(j && j.armed)" in st.PAGE   # Clear tag shows for a tag seen by a look


def test_looks_go_round_the_heads_and_stop_when_not_safe():
    v = {"peek": True, "state": "standby", "looking": [], "heads": [{"job": None}] * 4}
    turn, heads = 0, []
    for _ in range(5):
        h, turn = st.next_look(v, turn)
        heads.append(h)
    assert heads == [1, 2, 3, 4, 1]
    for bad in ({"state": "printing"}, {"state": "paused"}, {"peek": False}, {"looking": [2]}, {"moving": True},
                {"heads": [{"job": {"armed": True}}] + [{"job": None}] * 3}):
        assert st.next_look(dict(v, **bad), 7) == (None, 7), bad


def test_looks_stay_on_the_chosen_heads():
    v = {"peek": True, "state": "standby", "looking": [], "heads": [{"job": None}] * 4}
    def run(only, n=4):
        turn, out = 0, []
        for _ in range(n):
            h, turn = st.next_look(v, turn, only)
            out.append(h)
        return out
    assert run([1]) == [1, 1, 1, 1]
    assert run([2, 4]) == [2, 4, 2, 4]
    assert run([]) == run(None) == run([0, 9, "x"]) == [1, 2, 3, 4]   # none chosen or nonsense: all four
    assert "refresh: true, heads: [...selected]" in st.PAGE        # the page says which heads are chosen
    assert "scanning() && tick % (selected.size ? 2 : 4) === 0" in st.PAGE   # and asks every 1 s when some are


def test_the_window_looks_on_refresh_only_when_idle():
    sent, state = [], {"s": "standby"}

    class FakePrinter:
        candidates = ["http://192.168.1.50"]

        def gcode(self, s):
            sent.append(s)

        def status(self):
            return {"print_task_config": {}, "print_stats": {"state": state["s"]},
                    "rfid_rw_test": {"jobs": [None] * 4, "tags": [""] * 4, "peek": True, "looking": []}}
    st.save_prefs = lambda p: None
    w = st.SpoolTagsWindow([{"name": "U1 - Left", "host": "192.168.1.50"}], [], {})
    w.printer = FakePrinter()
    w._printer = lambda: w.printer
    w.answer({"refresh": True}); w.answer({"refresh": True})
    assert sent == ["RFID_PEEK CHANNEL=0", "RFID_PEEK CHANNEL=1"], sent
    w.answer({"sound": True})                        # anything other than the page's own refresh: no look
    state["s"] = "printing"
    w.answer({"refresh": True})
    assert len(sent) == 2, sent


def test_a_busy_printer_doesnt_freeze_the_window():
    """OrcaSlicer's window waits for every answer: looks behind a loading printer cost 4 s in every 5 (2026-12-22)."""
    assert st.heads_view({"idle_timeout": {"state": "Printing"}})["moving"] is True
    assert st.heads_view({"idle_timeout": {"state": "Ready"}})["moving"] is False
    tried = []

    class Busy:
        candidates, timeout = ["http://192.168.1.50"], 4

        def gcode(self, s):
            tried.append(self.timeout)
            raise RuntimeError("no answer (timed out)")

        def status(self):
            return {"print_task_config": {}, "print_stats": {"state": "standby"},
                    "rfid_rw_test": {"jobs": [None] * 4, "tags": [""] * 4, "peek": True, "looking": []}}
    st.save_prefs = lambda p: None
    w = st.SpoolTagsWindow([{"name": "U1", "host": "192.168.1.50"}], [], {})
    b = Busy()
    w._printer = lambda: b
    for _ in range(5):
        w.answer({"refresh": True})
    assert tried == [st.LOOK_TIMEOUT_S] and st.LOOK_TIMEOUT_S <= 1, tried    # one short try, then a rest
    assert b.timeout == 4                                                    # writes keep the usual wait
    w._look_after = 0
    w.answer({"refresh": True})
    assert len(tried) == 2, "looks never came back"


MY_PRESETS = [{"name": n, "brand": b, "type": t, "subtype": st.guess_subtype(n, t), "user": u} for n, b, t, u in (
    ("SUNLU PETG - BLIND STOPPER", "SUNLU", "PETG", True), ("SUNLU PETG - Main", "SUNLU", "PETG", True),
    ("Overture Matte PLA", "Overture", "PLA", True), ("Snapmaker PLA SnapSpeed @U1", "Snapmaker", "PLA", False),
    ("Snapmaker PLA @U1", "Snapmaker", "PLA", False), ("Generic PETG", "", "PETG", False))]


def test_a_spool_is_matched_to_your_filament_preset():
    m = lambda brand, ftype, sub="", now="", chosen="": st.match_presets(
        {"brand": brand, "type": ftype, "subtype": sub}, MY_PRESETS, now, chosen)
    r = m("SUNLU", "PETG")
    assert r["pick"] == "" and "2 presets fit" in r["why"], r                                 # it asks, it never guesses
    assert r["options"] == ["SUNLU PETG - BLIND STOPPER", "SUNLU PETG - Main", "Generic PETG"], r   # never another material
    assert m("SUNLU", "PETG", now="SUNLU PETG - Main")["pick"] == "SUNLU PETG - Main"         # one that fits is left alone
    assert m("SUNLU", "PETG", chosen="SUNLU PETG - Main")["pick"] == "SUNLU PETG - Main"      # the one chosen last time
    assert m("overture", "PLA", "Matte")["pick"] == "Overture Matte PLA"
    assert m("Overture", "PLA")["pick"] == ""                                                 # plain isn't matte
    assert m("Snapmaker", "PLA", "SnapSpeed")["pick"] == "Snapmaker PLA SnapSpeed @U1"
    assert m("Tecor", "PETG")["pick"] == "" and m("Tecor", "PETG")["options"]                 # no brand match: his pick
    assert m("X", "ASA") == {"options": [], "pick": "", "why": "no ASA preset for this printer"}


def test_use_these_spools_sets_each_heads_slot_and_remembers():
    st.save_prefs = lambda p: None
    slots = ["Generic PETG", "Overture Matte PLA", "Generic PETG"]
    calls = []

    class FakePrinter:
        def status(self):
            return {"print_task_config": {"filament_vendor": ["SUNLU", "NONE", "Overture", "SUNLU"],
                                          "filament_type": ["PETG", "NONE", "PLA", "PETG"],
                                          "filament_sub_type": ["NONE", "NONE", "Matte", "NONE"],
                                          "filament_exist": [True, False, True, True]},
                    "print_stats": {"state": "standby"}, "spool_tags_writer": {"jobs": [None] * 4, "tags": [""] * 4}}
    w = st.SpoolTagsWindow([{"name": "U1", "host": "192.168.1.50"}], [], {})
    fp = FakePrinter()
    w._printer = lambda: fp
    w.bridges = lambda now=None: st.bridge_states(None)
    w.load_filaments, w.load_slots = lambda: MY_PRESETS, lambda: [{"preset": s, "colour": ""} for s in slots]

    def put(slot, name):
        calls.append((slot, name))
        if slot == 3:
            raise RuntimeError('"PLA" has unsaved changes')
        slots[slot - 1] = name
    w.set_slot = put
    p = w.answer({"project_sync": True})["project"]                                       # the one click
    rows = {r["head"]: r for r in p["rows"]}
    assert sorted(rows) == [1, 3, 4] and calls == [(3, "Overture Matte PLA")], calls      # only the sure one; head 2 is empty
    assert not p["done"][3][0] and rows[1]["pick"] == "" and rows[4]["slot"] is False     # the project has only 3
    calls.clear()
    done = w.answer({"project_use": {"1": "SUNLU PETG - Main", "3": "Overture Matte PLA", "4": "Generic PETG"}})["project"]["done"]
    assert calls == [(1, "SUNLU PETG - Main"), (3, "Overture Matte PLA")], calls
    assert done[1] == [True, "set"] and not done[3][0] and "unsaved" in done[3][1] and not done[4][0], done
    assert w.prefs["preset_for"] == {"sunlu|petg|": "SUNLU PETG - Main"}                  # a failed one isn't remembered
    slots[0] = "Generic PETG"
    calls.clear()
    assert w.answer({"project_sync": True})["project"]["done"][1] == [True, "set"] and slots[0] == "SUNLU PETG - Main"
    w.set_slot = lambda slot, name: None                                                  # OrcaSlicer quietly ignored it
    done = w.answer({"project_use": {"1": "Generic PETG"}})["project"]["done"]
    assert not done[1][0] and "didn't keep" in done[1][1], done
    done = w.answer({"project_use": {"1": "Overture Matte PLA"}})["project"]["done"]
    assert not done[1][0], "took a PLA preset for a PETG spool"


def test_unsaved_preset_changes_are_never_switched_away_from():
    class P:
        def __init__(self, name, dirty):
            self.name, self.is_dirty = name, dirty
    calls, edited = [], P("Mine", True)
    ns = lambda **k: type("NS", (), k)()
    fils = ns()
    fils.get_edited_preset = lambda: edited
    ed = ns()
    ed.begin_update = lambda slot, name: calls.append((slot, name))
    host = ns(preset=ns(filament=ed))
    host.preset_bundle = lambda: ns(filaments=fils)
    was, st.orca = st.orca, ns(host=host)
    try:
        try:
            st.set_slot_preset(2, "Other")
            raise AssertionError("switched away from unsaved changes")
        except RuntimeError as e:
            assert '"Mine" has unsaved changes' in str(e)
        st.set_slot_preset(2, "Mine")
        edited = P("Mine", False)
        st.set_slot_preset(1, "Other")
        assert calls == [(2, "Mine"), (1, "Other")], calls
        host.preset = ns(filament=ns())
        try:
            st.set_slot_preset(1, "Other")
            raise AssertionError("no begin_update, no complaint")
        except RuntimeError as e:
            assert "2.5.1" in str(e)
    finally:
        st.orca = was


def test_where_is_finds_the_tag_in_spoolman_and_simplyprint():
    lists = {"spoolman": [{"id": 3, "extra": {}}, {"id": 4, "extra": {"card_uids": '"[\\"04d3a1e1330289\\"]"'}}],
             "simplyprint": [{"id": 219145, "uid": "SX24", "nfcId": "04:D3:A1:E1:33:02:89"}, {"id": 1, "uid": "RM27"}]}
    assert st.where_is(lists, "04D3A1E1330289") == {"spoolman": "#4", "simplyprint": "SX24"}
    assert st.where_is(lists, "04AAAAAAAAAAAA") == {"spoolman": "", "simplyprint": ""}
    assert st.where_is({"spoolman": []}, "04D3A1E1330289") == {"spoolman": ""}    # SimplyPrint off: no claim


def test_tiles_say_where_a_seen_tag_is_and_ask_at_most_once_a_minute():
    asked = []

    class FakeWeb:
        def __init__(self, base, headers=None):
            self.base = base

        def req(self, method, path, body=None):
            asked.append(path)
            if "GetFilament" in path:
                return {"filament": {"1": {"id": 1, "uid": "SX24", "nfcId": "04:D3:A1:E1:33:02:89"}}}
            return [{"id": 4, "extra": {"card_uids": '"[\\"04d3a1e1330289\\"]"'}}]
    old = st.Web
    st.Web = FakeWeb
    st._where.update(at=0.0, key=None, lists={})
    try:
        prefs = {}
        st.apply_settings(prefs, "h", {"spoolman": True, "spoolman_url": "http://127.0.0.1:9"})
        st.sync_settings(prefs).update(simplyprint=True, sp_company="1", sp_key="x")   # an old both-on setting
        seen = {"state": "tag", "uid": "04D3A1E1330289", "blank": False}
        view = {"heads": [{"head": 1, "looked": None, "tag": "", "loaded": False},
                          {"head": 2, "looked": seen, "tag": "", "loaded": False},
                          {"head": 3, "looked": {"state": "tag", "uid": "04BB", "blank": True}, "tag": "", "loaded": False}]}
        st.add_where(prefs, view)
        assert view["heads"][1]["where"] == {"spoolman": "#4", "simplyprint": "SX24"}, view
        assert "where" not in view["heads"][0] and "where" not in view["heads"][2]   # nothing, and a blank tag
        n = len(asked)
        st.add_where(prefs, view)
        assert len(asked) == n == 2, asked             # the second refresh used the lists it had
        st.apply_settings(prefs, "h", {"spoolman": False, "simplyprint": False})
        view["heads"][1].pop("where")
        st.add_where(prefs, view)
        assert "where" not in view["heads"][1]          # both off: says nothing at all
    finally:
        st.Web = old
    assert 'In Spoolman " + w.spoolman' in st.PAGE and "Not in SimplyPrint" in st.PAGE


def test_spoolmandb_line_has_a_working_dont_use_button():
    """"Not it?" was only text (2026-12-10): the line now has a button that empties what SpoolmanDB
    filled in, keeps what you typed, and stays off until the brand or material changes."""
    page = st.PAGE
    assert "Not it?" not in page and 'id="dbno"' in page and '$("dbno").onclick = dontUseDb;' in page
    assert 'if ($(k).dataset.auto !== "db") return;' in page          # only SpoolmanDB's own fills go
    assert '["brand", "type"].forEach((k) => $(k).addEventListener("input", () => { dbOff = false; }));' in page


SAVED = [{"name": "SUNLU Silk Gold", "brand": "SUNLU", "type": "PLA", "subtype": "Silk", "colour": "D4AF37",
          "temp": 230, "bed": 55, "cost_kg": 29.99, "empty_g": 189},
         {"name": "Generic PETG White", "brand": "", "type": "PETG", "subtype": "", "colour": "FFFFFF", "temp": 240, "bed": 80}]
FILS = [{"name": "Bambu PLA Basic @U1", "brand": "Bambu", "type": "PLA", "subtype": "Basic", "colour": "FFFFFF",
         "temp": 220, "bed": 60, "cost_kg": 25}]


def test_tag_it_guesses_from_the_printer_first():
    head = {"head": 1, "loaded": True, "brand": "Generic", "type": "PETG", "subtype": "", "colour": "FFFFFF"}
    g = st.guess_spool(head, {"preset": "Bambu PLA Basic @U1", "colour": "FF0000"}, "SUNLU Silk Gold", SAVED, FILS)
    assert g["why"] == "what the printer says is loaded"
    assert g["spool"]["preset"] == "Generic PETG White" and g["spool"]["temp"] == 240     # the saved one
    assert g["spool"]["weight"] == 1000 and g["spool"]["size"] == 1000


def test_tag_it_then_the_orca_slot_then_the_last_spool():
    empty = {"head": 2, "loaded": False, "type": ""}
    g = st.guess_spool(empty, {"preset": "Bambu PLA Basic @U1", "colour": "FF0000"}, "SUNLU Silk Gold", SAVED, FILS)
    assert "OrcaSlicer project" in g["why"] and g["spool"]["brand"] == "Bambu" and g["spool"]["colour"] == "FF0000"
    assert g["spool"]["temp"] == 220 and g["spool"]["preset"] == ""
    g = st.guess_spool(empty, {"preset": "Bambu PLA Basic @U1", "colour": "D4AF37"}, None,
                       [dict(SAVED[0], brand="Bambu", subtype="Basic")], FILS)
    assert g["spool"]["preset"] == "SUNLU Silk Gold" and g["spool"]["empty_g"] == 189   # a saved one in that colour
    white_bambu = [dict(SAVED[0], name="Bambu White", brand="Bambu", subtype="Basic", colour="FFFFFF")]
    g = st.guess_spool(empty, {"preset": "Bambu PLA Basic @U1", "colour": "FF0000"}, None, white_bambu, FILS)
    assert g["spool"]["preset"] == "" and g["spool"]["colour"] == "FF0000", g    # not your white one, for a red slot
    g = st.guess_spool(empty, None, "SUNLU Silk Gold", SAVED, FILS)
    assert g["why"].startswith("the last spool") and g["spool"]["colour"] == "D4AF37" and g["spool"]["cost"] == 29.99
    assert st.guess_spool(empty, None, None, SAVED, FILS) is None


def test_tag_it_only_for_a_blank_tag_and_the_page_wires_it():
    blank = {"state": "tag", "uid": "04AA", "blank": True}
    view = {"heads": [{"head": 1, "loaded": False, "type": "", "looked": blank, "job": None},
                      {"head": 2, "loaded": False, "type": "", "looked": dict(blank, blank=False), "job": None},
                      {"head": 3, "loaded": False, "type": "", "looked": {"state": "none"}, "job": None},
                      {"head": 4, "loaded": False, "type": "", "looked": blank, "job": {"armed": True}}]}
    st.add_guesses(view, [], {"1": "SUNLU Silk Gold", "2": "SUNLU Silk Gold", "3": "SUNLU Silk Gold",
                              "4": "SUNLU Silk Gold"}, SAVED, FILS)
    assert view["heads"][0]["guess"]["spool"]["preset"] == "SUNLU Silk Gold"
    assert [("guess" in h) for h in view["heads"]] == [True, False, False, False]   # a written tag, none, armed
    assert st._same("Generic", "") and st._same("SUNLU", "sunlu") and not st._same("SUNLU", "")
    page = st.PAGE
    assert 'ask({ write_all: [{ head: head, overwrite: false, spool: spool }] });' in page
    assert "const g = !assigned[h.head] && !anyArmed() && !changing.has(h.head) && h.guess;" in page


def test_sent_ticks_only_for_places_still_switched_on():
    """2026-12-10: Spoolman unticked, but the head still said "Spoolman ✓"."""
    page = st.PAGE
    assert "Object.entries(res).filter(([k]) => on[k])" in page
    assert "JSON.stringify(res) + on.spoolman + on.simplyprint" in page     # and it redraws when a tick changes


def test_smart_tag_can_be_switched_off_and_rules_chosen():
    assert st.smart_prefs({}) == {"on": True, "rules": ["printer", "project", "last"], "auto": False, "wipe": False}
    assert st.smart_prefs({"smart": {"on": False, "rules": ["last", "bogus"]}}) == {"on": False, "rules": ["last"], "auto": False, "wipe": False}
    loaded = {"head": 1, "loaded": True, "brand": "", "type": "PETG", "subtype": "", "colour": "FFFFFF"}
    slot = {"preset": "Bambu PLA Basic @U1", "colour": "FF0000"}
    g = st.guess_spool(loaded, slot, "SUNLU Silk Gold", SAVED, FILS, ["project", "last"])
    assert "OrcaSlicer project" in g["why"]                       # printer rule skipped
    g = st.guess_spool(loaded, slot, "SUNLU Silk Gold", SAVED, FILS, ["last"])
    assert g["why"].startswith("the last spool")
    assert st.guess_spool(loaded, slot, None, SAVED, FILS, ["last"]) is None
    blank = {"state": "tag", "uid": "04AA", "blank": True}
    for smart in ({"on": False, "rules": ["printer"]}, {"on": True, "rules": []}):
        view = {"heads": [dict(loaded, looked=blank, job=None)]}
        st.add_guesses(view, [slot], {}, SAVED, FILS, smart)
        assert "guess" not in view["heads"][0], smart
    view = {"heads": [dict(loaded, looked=blank, job=None)]}
    st.add_guesses(view, [slot], {}, SAVED, FILS, {"on": True, "rules": ["project"]})
    assert "OrcaSlicer project" in view["heads"][0]["guess"]["why"]
    win = st.SpoolTagsWindow([], [], {})
    st.save_prefs = lambda p: None
    win.read = lambda: {}
    win.answer({"smart": {"on": True, "rules": ["last"]}})
    assert win.prefs["smart"] == {"on": True, "rules": ["last"], "auto": False, "wipe": False}


def test_smart_tag_auto_is_off_until_ticked_and_never_while_printing():
    assert st.smart_prefs({})["auto"] is False
    assert st.smart_prefs({"smart": {"on": True, "rules": ["last"], "auto": True, "wipe": False}})["auto"] is True
    blank = {"state": "tag", "uid": "04AA", "blank": True}
    for state, offered in (("standby", True), ("printing", False), ("paused", False)):
        view = {"state": state, "heads": [{"head": 1, "loaded": False, "type": "", "looked": blank, "job": None}]}
        st.add_guesses(view, [], {"1": "SUNLU Silk Gold"}, SAVED, FILS, {"on": True, "rules": ["last"], "auto": True, "wipe": False})
        assert ("guess" in view["heads"][0]) == offered, state
    page = st.PAGE
    assert "!autoTried.has(h.looked.uid) && !waiting" in page and "autoTried.add(h.looked.uid);" in page
    assert "if (g && smart.on && smart.auto" in page      # g: blank tag, nothing waiting, not changed by hand


def test_change_puts_the_guess_away_and_shows_the_spools():
    page = st.PAGE
    assert "changing.add(h.head); selected.clear(); selected.add(h.head); drawAll();" in page
    assert "!changing.has(h.head) && h.guess;" in page


def test_weight_is_size_first_then_full_or_part_used():
    """2026-12-10: total spool weight vs part-used was unclear - size must come first."""
    page = st.PAGE
    assert "1 &middot; Spool size (when it was full)" in page and "2 &middot; How much is on it now?" in page
    assert "x.disabled = !hasSize;" in page                          # part-used waits for a size
    assert "function setWeight(a) { a.weight = a.weigh ? netWeight(a) : (a.size || 0); }" in page


def test_wrong_spool_button_is_wired():
    page = st.PAGE
    assert 'unlink: b.dataset.u === "d" ? "delete" : b.dataset.u === "1"' in page
    assert "t.del.hidden = !mine.length;" in page


def test_a_finished_clear_goes_once_a_later_scan_finds_no_tag():
    """2026-12-10: after clearing and taking the spool off, "cleared" and "Blank" stayed."""
    def view(look):
        return {"heads": [{"head": 2, "loaded": False, "looked": look,
                           "job": {"state": "done", "clear": True, "uid": "04F31DEC330289"},
                           "cleared": {"results": {"spoolman": [True, "x"]}}}]}
    done_at = {"_opened": True}                      # the window is already open
    v = view({"state": "none", "age": 3})            # a scan from before the clear finished: keep showing it
    st.hide_gone(v, done_at, now=1000)
    assert v["heads"][0]["job"] and v["heads"][0]["cleared"]
    v = view({"state": "tag", "uid": "04F31DEC330289", "blank": True, "age": 1})   # still on: keep
    st.hide_gone(v, done_at, now=1010)
    assert v["heads"][0]["job"]
    v = view({"state": "none", "age": 2})            # spool taken away, scanned after: gone
    st.hide_gone(v, done_at, now=1020)
    assert v["heads"][0]["job"] is None and "cleared" not in v["heads"][0]
    assert st.tag_seen({"state": "none", "age": 7})["age"] == 7      # the age must reach hide_gone
    # 2026-12-10: another spool put on - its own tag, not the last write's "Tag written", must show
    done_at = {"_opened": True}
    v = view({"state": "tag", "uid": "04F31DEC330289", "age": 3})
    st.hide_gone(v, done_at, now=2000)
    assert v["heads"][0]["job"]                                     # same tag as the job: keep
    v = view({"state": "tag", "uid": "04D3A1E1330289", "age": 2})
    st.hide_gone(v, done_at, now=2010)
    assert v["heads"][0]["job"] is None, "a different tag hides the old job"
    # 2026-12-10: the same spool put back made the old "Tag written" (and its chime) come back
    v = view({"state": "tag", "uid": "04F31DEC330289", "age": 1})
    st.hide_gone(v, done_at, now=2020)
    assert v["heads"][0]["job"] is None and "cleared" not in v["heads"][0], "hidden once, hidden for good"
    st.hide_gone({"heads": [{"head": 2, "job": None}]}, done_at, now=1030)
    assert done_at == {"_opened": True}                # a new job starts fresh
    # 2026-12-10: opening the window flashed the last write's green "Tag written" over a blank tag
    v = view({"state": "tag", "uid": "04611A512E0289", "blank": True, "age": 4})
    st.hide_gone(v, {}, now=3000)                      # the window's first read
    assert v["heads"][0]["job"] is None, "an old job for another tag never shows on opening"
    v = view({"state": "tag", "uid": "04F31DEC330289", "age": 4})
    st.hide_gone(v, {}, now=3000)
    assert v["heads"][0]["job"], "the job's own tag still on: keep it"


def test_auto_says_a_written_tag_was_left_alone_with_its_number():
    """2026-12-10: in Auto, a spool put back on with its tag already written should say so, in yellow."""
    lk = st.tag_seen({"state": "tag", "uid": "04D3A1E1330289", "age": 2,
                      "spool": {"brand": "SUNLU", "type": "PLA", "subtype": "Silk", "color_hex": "D4AF37", "weight": 1000}})
    assert lk["spool"]["weight"] == 1000
    page = st.PAGE
    assert 'if (smart.on && smart.auto) return ["Tag already written - left as it is: "' in page
    assert '(lk.uid ? " · tag " + lk.uid : ""), "warn"]' in page and ".head .state.warn {" in page


def test_one_chime_when_written_no_ding_when_found():
    """2026-12-10: remove the first ding, the second is enough."""
    page = st.PAGE
    assert 'play("found")' not in page and 'play("done")' in page


def test_error_sound_for_warnings_and_errors_once_each():
    """2026-12-10: an error sound for errors and warnings."""
    page = st.PAGE
    assert 'if (msg.error && msg.error !== $("err").textContent) play("bad");' in page
    assert 'if (cls === "warn" && t.warned !== txt) play("bad");' in page
    assert 'if (h.used_tag && t.used.hidden) play("bad");' in page


def test_a_double_tap_sends_one_clear_or_write():
    page = st.PAGE
    assert 'if (b.dataset.u !== "x" && !waiting) {' in page
    assert "function tagIt(head, spool) {\n  if (waiting) return;" in page


def test_window_sends_the_arm_command_and_remembers_the_preset():
    sent = []

    class FakePrinter:
        candidates = ["http://192.168.1.50"]

        def gcode(self, s):
            sent.append(s)

        def status(self):
            return {"print_task_config": {}, "rfid_rw_test": {"jobs": [None] * 4, "tags": [""] * 4}}
    saved = {}
    st.save_prefs = lambda p: saved.update(p)
    w = st.SpoolTagsWindow([{"name": "U1 - Right", "host": "192.168.1.50"}], [], {})
    w.printer = FakePrinter()
    w._printer = lambda: w.printer
    r = w.answer({"write": {"head": 2, "spool": {"type": "PETG", "brand": "SUNLU", "colour": "FFFFFF",
                                                  "preset": "SUNLU PETG - Main"}}})
    assert "error" not in r and len(sent) == 1 and sent[0].startswith("RFID_ARM_SPOOL CHANNEL=1 TYPE=PETG"), (r, sent)
    assert saved["last"]["2"] == "SUNLU PETG - Main"
    w.answer({"stop": 2})
    assert sent[-1] == "RFID_DISARM CHANNEL=1"



def test_no_write_is_armed_on_a_printer_without_the_plugin():
    """Left, 2026-12-10: no rfid-rw-test, and Klipper answers an unknown command with a console line,
    not an error - so the write vanished. It must be refused, with the reason, and nothing sent."""
    sent = []

    class FakePrinter:
        candidates = ["http://192.168.1.51"]

        def gcode(self, s):
            sent.append(s)

        def status(self):
            return {"print_task_config": {}, "print_stats": {"state": "standby"}}   # no rfid_rw_test
    st.save_prefs = lambda p: None
    w = st.SpoolTagsWindow([{"name": "U1 - Left", "host": "192.168.1.51"}], [], {})
    w._printer = lambda: FakePrinter()
    spool = {"type": "PLA", "brand": "SUNLU", "colour": "FFFFFF", "preset": "x"}
    for msg in ({"write": {"head": 1, "spool": spool}}, {"write_all": [{"head": 1, "spool": spool}]}):
        r = w.answer(msg)
        assert "Bespok3d" in (r.get("error") or ""), r
    assert sent == [], sent


SAMPLE = json.loads((HERE / "spoolmandb_sample.json").read_text(encoding="utf-8"))   # cut from the real SpoolmanDB


def test_empty_weight_is_remembered_per_product_newest_first():
    p = {}
    assert st.recall_empty(p, "SUNLU", "PLA+", "Silk") is None
    assert not st.remember_empty(p, {"brand": "", "type": "PLA", "empty_g": 150})        # no brand: nothing to key it by
    assert not st.remember_empty(p, {"brand": "SUNLU", "type": "PLA", "empty_g": 0})
    st.remember_empty(p, {"brand": "SUNLU", "type": "PLA+", "subtype": "Silk", "empty_g": 160})
    st.remember_empty(p, {"brand": "SUNLU", "type": "PLA+", "subtype": "", "empty_g": 189})
    st.remember_empty(p, {"brand": "SUNLU", "type": "PETG", "subtype": "", "empty_g": 140})
    r = st.recall_empty(p, "sunlu", "pla+", "silk")                                   # any case
    assert r == {"g": 160, "how": "your SUNLU PLA+ Silk", "exact": True}, r
    r = st.recall_empty(p, "SUNLU", "PLA+", "Matte")                                  # same brand + material: a guess
    assert r["g"] == 189 and not r["exact"] and "guess" in r["how"], r
    r = st.recall_empty(p, "SUNLU", "ASA", "")                                        # brand only: the newest
    assert r["g"] == 140 and not r["exact"], r
    assert st.recall_empty(p, "eSun", "PLA", "") is None
    st.remember_empty(p, {"brand": "SUNLU", "type": "PLA+", "subtype": "Silk", "empty_g": 120})   # weighed a new reel
    assert st.recall_empty(p, "SUNLU", "PLA+", "Silk")["g"] == 120
    assert st.recall_empty(p, "SUNLU", "ASA", "")["g"] == 120                        # and it's now the newest SUNLU


def test_spoolmandb_matches_brand_material_finish_and_colour():
    rows = st.compact_db(SAMPLE)
    top = st.db_matches(rows, "SUNLU", "PLA+", "Silk", "FFD700")
    assert top and top[0]["b"] == "Sunlu" and top[0]["m"] == "PLA+" and "Silk" in top[0]["n"], top[:2]
    assert "Gold" in top[0]["n"], [r["n"] for r in top]                              # nearest colour to gold
    assert top[0]["e"] == 189 and top[0]["t"] == 230
    plain = st.db_matches(rows, "SUNLU", "PLA+", "", "000000")
    assert "silk" not in plain[0]["n"].lower(), plain[0]                               # no finish typed: plain first
    assert st.db_matches(rows, "Bambu", "PLA", "Matte")[0]["b"] == "Bambu Lab"        # 'Bambu' = 'Bambu Lab'
    assert st.db_matches(rows, "SUNLU", "PLA", "Silk")[0]["m"] == "PLA+"              # PLA finds PLA+ when that's all
    assert st.db_matches(rows, "Overture", "PLA") == []                              # brand it hasn't: nothing
    assert st.db_matches(rows, "Generic", "PLA") == [] and st.db_matches(rows, "", "PLA") == []
    assert st.db_matches(rows, "SUNLU", "PETG", "", "FFFFFF")[0]["m"] == "PETG"


def test_spoolmandb_is_kept_a_week_and_an_old_copy_beats_nothing():
    import tempfile
    tmp = Path(tempfile.mkdtemp())
    real_path = st._data_path
    st._data_path = lambda name: str(tmp / name)
    calls = []
    def fetch():
        calls.append(1)
        return SAMPLE
    def broken():
        calls.append(1)
        raise OSError("offline")
    try:
        st._db.update(rows=None, at=0)
        assert st.load_db(fetch, now=1000.0) and len(calls) == 1                 # nothing kept: fetched
        st._db.update(rows=None, at=0)
        assert st.load_db(fetch, now=1000.0 + 86400) and len(calls) == 1         # a day later: the kept copy
        st._db.update(rows=None, at=0)
        assert st.load_db(broken, now=1000.0 + 8 * 86400) and len(calls) == 2    # a week on, offline: old copy
        (tmp / st.SPOOLMANDB_NAME).unlink()
        st._db.update(rows=None, at=0)
        try:
            st.load_db(broken, now=5.0)
        except RuntimeError as e:
            assert "SpoolmanDB" in str(e)
        else:
            raise AssertionError("no copy and no internet should say so")
    finally:
        st._data_path = real_path
        st._db.update(rows=None, at=0)


def test_editor_lookup_gives_your_weight_and_spoolmandb():
    st.save_prefs = lambda p: None
    st._db.update(rows=st.compact_db(SAMPLE), at=time.time())
    try:
        w = st.SpoolTagsWindow([{"name": "U1", "host": "192.168.1.50"}], [], {})
        w.read = lambda: {"heads": []}
        w.answer({"save_spool": {"name": "SUNLU Silk Gold", "brand": "SUNLU", "type": "PLA+", "subtype": "Silk",
                                 "colour": "FFD700", "empty_g": 160}})
        r = w.answer({"lookup": {"id": 3, "brand": "SUNLU", "type": "PLA+", "subtype": "Silk", "colour": "FFD700"}})
        lk = r["lookup"]
        assert lk["id"] == 3 and lk["empty"]["g"] == 160 and lk["empty"]["exact"], lk
        assert lk["db"][0]["b"] == "Sunlu" and lk["db_error"] == "" and "heads" in r
    finally:
        st._db.update(rows=None, at=0)


def test_a_closed_plugin_note_stays_closed():
    st.save_prefs = lambda p: None
    prefs = {}
    w = st.SpoolTagsWindow([{"name": "U1", "host": "192.168.1.50"}], [], prefs)
    w.read = lambda: {"heads": []}
    assert st.settings_view(prefs, "192.168.1.50")["notes_closed"] == []
    w.answer({"close_note": "simplyprint:missing"})
    w.answer({"close_note": "simplyprint:missing"})
    w.answer({"close_note": "anything else"})                      # only the known notes
    assert st.settings_view(prefs, "192.168.1.50")["notes_closed"] == ["simplyprint:missing"]
    page = st.PAGE
    assert page.count('class="needs" data-place=') == 2 and page.count('class="x"') >= 2


def test_the_page_script_parses():
    """2026-12-10: an apostrophe in a tooltip ('spool\'s') became a bare ' inside the Python string and
    broke the whole page - nothing drew. Every test passed. So: the page's script must parse."""
    import shutil, subprocess, tempfile
    node = shutil.which("node")
    if not node:
        print("  (no node here - page script not checked)")
        return
    for script in re.findall(r"<script>(.*?)</script>", st.PAGE, re.S):
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as f:
            f.write(script.replace("__DATA__", "{}"))
        r = subprocess.run([node, "--check", f.name], capture_output=True, text=True)
        os.unlink(f.name)
        assert r.returncode == 0, r.stderr[:600]


def test_weight_reaches_the_tag():
    for w in (500, 1000, 2000, 750):
        ch, d = printer_spool(st.arm_command(1, {"type": "PLA", "weight": w}))
        assert d["weight"] == w, d
    ch, d = printer_spool(st.arm_command(1, {"type": "PLA"}))
    assert "weight" not in d
    for bad in (-5, 20000):
        try:
            st.arm_command(1, {"type": "PLA", "weight": bad})
        except ValueError:
            continue
        raise AssertionError(bad)



def test_cost_reaches_the_tag():
    ch, d = printer_spool(st.arm_command(1, {"type": "PLA", "weight": 1000, "cost": 24.99}))
    assert (d["weight"], d["cost"]) == (1000, 24.99), d
    ch, d = printer_spool(st.arm_command(1, {"type": "PLA", "cost": "22"}))
    assert d["cost"] == 22
    assert "COST" not in st.arm_command(1, {"type": "PLA", "cost": 0})
    try:
        st.arm_command(1, {"type": "PLA", "cost": "lots"})
        raise AssertionError("took a word as a cost")
    except ValueError:
        pass


def test_my_spools_save_replace_delete():
    w = st.SpoolTagsWindow([], [], {})
    st.save_prefs = lambda p: None
    assert [s["name"] for s in w.spools()] == ["PLA White 1 kg", "PETG Black 1 kg", "TPU Black 1 kg"]
    w.answer({"save_spool": {"name": "  SUNLU  PETG White 1 kg ", "brand": "SUNLU", "type": "petg", "colour": "#ffffff",
                             "temp": 230, "bed": 70, "cost_kg": 22.5}})
    names = [s["name"] for s in w.spools()]
    assert "SUNLU PETG White 1 kg" in names and len(names) == 4, names
    saved = [s for s in w.spools() if s["name"] == "SUNLU PETG White 1 kg"][0]
    assert (saved["type"], saved["colour"], saved["cost_kg"]) == ("PETG", "FFFFFF", 22.5) and "weight" not in saved
    w.answer({"save_spool": {"name": "sunlu petg white 1 KG", "type": "PETG", "cost_kg": 30}})   # same name: replaced
    assert len(w.spools()) == 4 and [s for s in w.spools() if s["name"].lower() == "sunlu petg white 1 kg"][0]["cost_kg"] == 30
    w.answer({"delete_spool": "PLA White 1 kg"})
    assert "PLA White 1 kg" not in [s["name"] for s in w.spools()]
    r = w.answer({"save_spool": {"name": "", "type": "PLA"}})
    assert "Not saved" in r["error"] and len(w.spools()) == 3
    r = w.answer({"save_spool": {"name": "Mystery", "type": ""}})
    assert "Not saved" in r["error"] and len(w.spools()) == 3
    w.window = type("W", (), {"post": lambda self, m: posted.append(m)})()
    posted = []
    w.on_message({"refresh": True})
    assert posted[0]["spools"] == w.spools()



def test_write_all_arms_each_head_and_stop_all_stops_only_armed_ones():
    sent = []
    armed = {2}

    class FakePrinter:
        candidates = ["http://192.168.1.50"]

        def gcode(self, s):
            sent.append(s)

        def status(self):
            jobs = [{"state": "waiting", "armed": True} if h in armed else None for h in (1, 2, 3, 4)]
            return {"print_task_config": {}, "rfid_rw_test": {"jobs": jobs, "tags": [""] * 4}}
    st.save_prefs = lambda p: None
    w = st.SpoolTagsWindow([{"name": "U1", "host": "192.168.1.50"}], [], {})
    w.printer = FakePrinter()
    w._printer = lambda: w.printer
    pla = {"type": "PLA", "brand": "SUNLU", "colour": "FFFFFF", "weight": 1000}
    r = w.answer({"write_all": [{"head": 1, "spool": pla}, {"head": 3, "spool": dict(pla, weight=2000)},
                                {"head": 4, "spool": dict(pla, colour="000000")}]})
    assert "error" not in r, r
    assert [c.split()[1] for c in sent] == ["CHANNEL=0", "CHANNEL=2", "CHANNEL=3"], sent
    assert "WEIGHT=2000" in sent[1] and "COLOR=000000FF" in sent[2]
    sent.clear()
    w.answer({"stop_all": True})
    assert sent == ["RFID_DISARM CHANNEL=1"], sent



def test_sound_switch_is_remembered():
    saved = {}
    st.save_prefs = lambda p: saved.update(p)
    w = st.SpoolTagsWindow([{"name": "U1", "host": "192.168.1.50"}], [], {})
    assert '"sound": true' in w.html()
    w.read = lambda: {}
    w.answer({"sound": False})
    assert saved["sound"] is False and '"sound": false' in w.html()


def test_volume_is_remembered_and_kept_in_range():
    saved = {}
    st.save_prefs = lambda p: saved.update(p)
    w = st.SpoolTagsWindow([{"name": "U1", "host": "192.168.1.50"}], [], {})
    assert '"volume": 100' in w.html()            # nothing chosen yet: the evened-out level
    w.read = lambda: {}
    w.answer({"volume": 40})
    assert saved["volume"] == 40 and '"volume": 40' in w.html()
    for sent, kept in ((999, 150), (-5, 0), ("loud", 100), (None, 100), (72.6, 73)):
        w.answer({"volume": sent})
        assert saved["volume"] == kept, (sent, saved["volume"])


def test_tag_holders_link_opens_only_our_page():
    opened = []
    real, url = st.webbrowser.open, st.TAG_HOLDERS_URL
    st.webbrowser.open = lambda u: opened.append(u)
    try:
        assert url == "https://layerlab.store/pages/spool-tags#u1p-holder"     # the holder on the guide page
        w = st.SpoolTagsWindow([{"name": "U1", "host": "192.168.1.50"}], [], {})
        w.read = lambda: {}
        w.answer({"open_holders": "https://evil.example"})
        assert opened == [url] and '"holders": true' in w.html()      # only ever our page, whatever the page sends
        opened.clear()
        st.TAG_HOLDERS_URL = ""
        w.answer({"open_holders": True})
        assert opened == [] and '"holders": false' in w.html()        # no page: nothing opens, links hidden
    finally:
        st.webbrowser.open = real
        st.TAG_HOLDERS_URL = url


def test_setup_shows_until_dont_show_again():
    saved = {}
    st.save_prefs = lambda p: saved.update(p)
    w = st.SpoolTagsWindow([{"name": "U1", "host": "192.168.1.50"}], [], {})
    w.read = lambda: {}
    assert '"setup": true' in w.html()
    w.answer({"refresh": True})
    assert '"setup": true' in w.html()          # closing it without the tick: it comes back
    w.answer({"setup_hide": True})
    assert saved["setup_done"] is True and '"setup": false' in w.html()


def test_saved_spool_keeps_its_empty_weight_within_sense():
    assert st.clean_spool({"name": "A", "type": "PLA", "empty_g": "188"})["empty_g"] == 188
    assert st.clean_spool({"name": "A", "type": "PLA", "empty_g": 99999})["empty_g"] == 2000
    assert st.clean_spool({"name": "A", "type": "PLA"})["empty_g"] == 0
    assert "EMPTY" not in st.arm_command(1, {"type": "PLA", "weight": 812, "empty_g": 188})   # the tag gets the filament only
    assert "WEIGHT=812" in st.arm_command(1, {"type": "PLA", "weight": 812, "empty_g": 188})


REFUSED = "This tag already holds a spool - tick Overwrite to replace it"


def _window_with_jobs(jobs):
    sent = []

    class FakePrinter:
        def status(self):
            return {"rfid_rw_test": {"jobs": jobs, "tags": [""] * 4}, "print_task_config": {}}

        def gcode(self, cmd):
            sent.append(cmd)
    w = st.SpoolTagsWindow([{"name": "U1", "host": "192.168.1.50"}], [], {})
    w._printer = lambda: FakePrinter()
    return w, sent


def test_overwrite_rewrites_the_exact_same_spool_with_overwrite_on():
    assert "already holds a spool" in Path(rw.__file__).read_text(encoding="utf-8")   # the printer's own words
    spool = {"type": "PLA+", "brand": "SUNLU", "subtype": "Silk", "colour": "D4AF37", "temp": 215, "bed": 55,
             "weight": 812, "cost": 19.89}
    _, first = printer_spool(st.arm_command(2, spool))
    w, sent = _window_with_jobs([None, {"state": "failed", "armed": False, "message": REFUSED, "spool": first}, None, None])
    w.answer({"overwrite": [2]})
    assert len(sent) == 1 and "OVERWRITE=1" in sent[0] and "CHANNEL=1" in sent[0]
    ch, again = printer_spool(sent[0])
    assert ch == 1 and again == first, (again, first)


def test_generic_brand_and_no_subtype_survive_the_round_trip():
    _, first = printer_spool(st.arm_command(1, {"type": "PETG", "colour": "000000"}))
    w, sent = _window_with_jobs([{"state": "failed", "message": REFUSED, "spool": first}, None, None, None])
    w.answer({"overwrite": [1]})
    assert printer_spool(sent[0])[1] == first


def test_overwrite_all_only_touches_heads_that_stopped_on_a_used_tag():
    _, d = printer_spool(st.arm_command(1, {"type": "PLA", "colour": "FFFFFF"}))
    jobs = [{"state": "failed", "message": REFUSED, "spool": d}, {"state": "done", "message": "Written", "spool": d},
            {"state": "failed", "message": "Tag too small", "spool": d}, {"state": "failed", "message": REFUSED, "spool": d}]
    w, sent = _window_with_jobs(jobs)
    view = st.heads_view({"rfid_rw_test": {"jobs": jobs}})
    assert [h["used_tag"] for h in view["heads"]] == [True, False, False, True]
    w.answer({"overwrite": [1, 2, 3, 4]})
    assert [klipper_params(c)[1]["CHANNEL"] for c in sent] == ["0", "3"]
    assert all("OVERWRITE=1" in c and "SECONDS=600" in c for c in sent)


def test_nothing_is_overwritten_once_the_head_has_moved_on():
    _, d = printer_spool(st.arm_command(1, {"type": "PLA", "colour": "FFFFFF"}))
    w, sent = _window_with_jobs([{"state": "waiting", "armed": True, "message": "", "spool": d}, None, None, None])
    out = w.answer({"overwrite": [1]})
    assert sent == [] and "Nothing to overwrite" in out["error"]


def test_a_first_write_never_overwrites():
    w, sent = _window_with_jobs([None] * 4)
    w.answer({"write_all": [{"head": 1, "overwrite": False, "spool": {"type": "PLA", "colour": "FFFFFF"}}]})
    assert sent and "OVERWRITE" not in sent[0]
    assert 'id="overwrite"' not in w.html() and 'id="owall"' in w.html()


def test_the_tab_answers_its_own_page():
    """The top-bar tab: a click on its page reaches the add-on, and the reply goes back to that tab."""
    st.orca_printers = lambda: [{"name": "U1", "host": "192.168.1.50"}]
    st.orca_filaments = lambda: []
    st.load_prefs = lambda: {}
    st.save_prefs = lambda p: None

    class Page:
        posted = []

        def post_message(self, m):
            self.posted.append(m)

    page = Page()
    win = st.tab_window(page)
    assert "Spool Tags" in win.html() and '"host": "192.168.1.50"' in win.html()
    win.read = lambda: {"heads": []}
    win.on_message({"sound": False, "id": 7})
    assert page.posted and page.posted[-1]["reply_to"] == 7, page.posted


def test_spoolman_or_simplyprint_never_both():
    # 2026-12-10: lock Send to to one place
    p = {}
    try:
        st.apply_settings(p, "h", {"spoolman": True, "simplyprint": True, "sp_company": "1", "sp_key": "k"})
        raise AssertionError("both were accepted")
    except ValueError as e:
        assert "Pick one" in str(e)
    page = st.PAGE
    assert 'if ($("smon").checked) $("spon").checked = false;' in page
    assert 'if ($("spon").checked) $("smon").checked = false;' in page


def test_no_turn_the_spool_instructions():
    # 2026-12-10: the reader sees the tag anywhere; the printer keeps looking while armed
    import re as _re
    shown = _re.sub(r"//[^\n]*", "", st.PAGE)             # comments aren't shown
    assert "turn the spool" not in shown and "faces the reader" not in shown
    assert "Wipe this tag blank?" not in shown
    # 2026-12-10: no "tag only" when Spoolman/SimplyPrint is ticked - unlink or delete instead
    assert "t.only.hidden = !!sOn.length;" in shown
    assert '"Clear and unlink (the spool stays in "' in shown and '"Wrong spool? Clear and delete "' in shown


def test_a_blank_tag_reads_in_green():
    # 2026-12-10: "Blank tag - ready to write" in green
    assert 'lk.blank ? ["Blank tag - ready to write", "ok"]' in st.PAGE


def test_spool_size_has_no_green_the_tag_will_say_note():
    # 2026-12-10: too much text on each head - the green "The tag will say ..." lines go
    assert "The tag will say" not in st.PAGE and "is taken off for you" not in st.PAGE
    assert "no empty-reel weight yet" in st.PAGE                     # the yellow warnings stay



# ---- the Bridges on the U1 (read from Moonraker's component list) ----
LEFT_COMPS = ["file_manager", "simplyprint", "simplyprint_spools", "spoolman", "spoolman_proxy", "webcam"]
MAIN_COMPS = ["file_manager", "simplyprint", "simplyprint_spools", "webcam"]


def test_bridge_states_from_real_component_lists():
    # Left 2026-12-11: Spoolman Bridge on but Spoolman not reachable; Main: no Spoolman Bridge
    assert st.bridge_states(LEFT_COMPS, {"spoolman_connected": False}) == {"spoolman": "offline", "simplyprint": "ok"}
    assert st.bridge_states(LEFT_COMPS, {"spoolman_connected": True}) == {"spoolman": "ok", "simplyprint": "ok"}
    assert st.bridge_states(LEFT_COMPS, None)["spoolman"] == "on"           # couldn't ask: on, connection unknown
    assert st.bridge_states(MAIN_COMPS)["spoolman"] == "missing"
    assert st.bridge_states(["simplyprint"])["simplyprint"] == "old"        # stock connector on, no spool assign
    assert st.bridge_states(["webcam"]) == {"spoolman": "missing", "simplyprint": "missing"}
    assert st.bridge_states(None) == {"spoolman": "unknown", "simplyprint": "unknown"}


def test_bridge_notes_say_what_is_missing_and_offer_the_simplyprint_download():
    n = st.bridge_notes({"spoolman": "missing", "simplyprint": "missing"})
    assert not n["spoolman"]["good"] and "Spoolman Bridge isn't on this U1" in n["spoolman"]["text"]
    assert "won't pick them up or track" in n["spoolman"]["text"] and not n["spoolman"]["get"]
    assert "SimplyPrint Bridge isn't on this U1" in n["simplyprint"]["text"] and n["simplyprint"]["get"]
    ok = st.bridge_notes({"spoolman": "ok", "simplyprint": "ok"})
    assert ok["spoolman"]["good"] and ok["simplyprint"]["good"] and not ok["simplyprint"]["get"]
    assert "can't reach Spoolman" in st.bridge_notes({"spoolman": "offline", "simplyprint": "ok"})["spoolman"]["text"]
    for (place, state) in st.BRIDGE_TEXT:                       # every note can be closed by its key
        assert "%s:%s" % (place, state) in st.NOTES


def test_the_page_no_longer_says_bespok3d_spoolman_plugin():
    assert "Bespok3d Spoolman plugin" not in st.PAGE and "Bespok3d SimplyPrint plugin" not in st.PAGE
    assert "Spoolman Bridge" in st.PAGE and "SimplyPrint Bridge" in st.PAGE


def test_printer_bridges_asks_moonraker_read_only():
    calls = []

    class P(st.Printer):
        def call(self, path, body=None):
            calls.append((path, body))
            return {"components": LEFT_COMPS} if path == "/server/info" else {"spoolman_connected": True}
    assert P("192.168.1.50").bridges() == {"spoolman": "ok", "simplyprint": "ok"}
    assert calls == [("/server/info", None), ("/server/spoolman/status", None)]   # GETs only
    calls.clear()

    class Q(P):
        def call(self, path, body=None):
            calls.append((path, body))
            return {"components": MAIN_COMPS}
    assert Q("192.168.1.50").bridges()["spoolman"] == "missing" and len(calls) == 1   # no Spoolman: not asked


def test_window_asks_each_u1_about_bridges_once_a_minute():
    w = st.SpoolTagsWindow([{"name": "U1", "host": "192.168.1.50"}], [], {})
    asked = []

    class P:
        def bridges(self):
            asked.append(1)
            if len(asked) == 3:
                raise OSError("no route")
            return {"spoolman": "ok", "simplyprint": "missing"}
    w._printer = lambda: P()
    assert w.bridges(now=1000)["simplyprint"] == "missing"
    assert w.bridges(now=1059)["simplyprint"] == "missing" and len(asked) == 1
    w.bridges(now=1061)
    assert len(asked) == 2
    assert w.bridges(now=1200) == {"spoolman": "unknown", "simplyprint": "unknown"}   # couldn't ask: no claim


def test_read_carries_the_bridge_notes_to_the_page():
    w = st.SpoolTagsWindow([{"name": "U1", "host": "192.168.1.50"}], [], {"setup_done": True})

    class P:
        def status(self):
            return {"print_task_config": {}, "spool_tags_writer": {"jobs": [None] * 4, "tags": [""] * 4}}

        def bridges(self):
            return {"spoolman": "missing", "simplyprint": "ok"}
    w._printer = lambda: P()
    v = w.read()
    assert v["plugin"] and "error" not in v
    assert v["send"]["bridges"]["spoolman"]["state"] == "missing" and v["send"]["bridges"]["simplyprint"]["good"]


def test_get_simplyprint_bridge_opens_only_layerlabs_page():
    opened = []
    real = st.webbrowser.open
    st.webbrowser.open = opened.append
    try:
        w = st.SpoolTagsWindow([{"name": "U1", "host": "192.168.1.50"}], [], {})
        w.read = lambda: {"heads": []}
        w.answer({"get_sp_bridge": "https://somewhere.else"})
    finally:
        st.webbrowser.open = real
    assert opened == [st.SIMPLYPRINT_BRIDGE_URL] == ["https://layerlab.store/pages/spool-tags"]


def test_writer_is_found_by_its_new_name_and_its_old_one():
    assert st.writer({"spool_tags_writer": {"jobs": []}}) == {"jobs": []}
    assert st.writer({"rfid_rw_test": {"jobs": [1]}}) == {"jobs": [1]}            # rfid-rw-test 0.6.0
    assert st.writer({"print_stats": {}}) is None
    assert st.heads_view({"spool_tags_writer": {"jobs": [None] * 4}})["plugin"]
    assert st.done_heads({"spool_tags_writer": {"jobs": [None, {"state": "done"}, None, None]}}) == {2}
    st.need_writer({"spool_tags_writer": {"jobs": []}})                            # no error


def test_a_preset_with_two_extruder_variants_keeps_its_price_and_temperatures():
    # Orca 2.5.1 hands plugins a preset's value as text: a setting with one value per extruder
    # variant (U1: Direct Drive Standard + High Flow) reads "230,220", text ones '"SUNLU";"SUNLU"'.
    # 2026-12-11: SUNLU Silk PLA+ - Coolplate (filament_cost 23) filled in no price.
    raw = {"filament_type": '"PLA";"PLA"', "filament_vendor": '"SUNLU";"SUNLU"', "filament_cost": "23,23",
           "nozzle_temperature": "230,220", "cool_plate_temp": "55,55", "default_filament_colour": '"#D4AF37";""'}
    e = st.preset_entry("SUNLU Silk PLA+ - Coolplate", raw.get, True)
    assert e["cost_kg"] == 23.0, e
    assert e["temp"] == 230 and e["bed"] == 55, e
    assert e["brand"] == "SUNLU" and e["type"] == "PLA" and e["colour"] == "D4AF37", e
    single = {"filament_type": "PLA", "filament_vendor": "SUNLU", "filament_cost": "22.99", "nozzle_temperature": "255"}
    e = st.preset_entry("Tecor PETG Grey - U1", single.get, True)
    assert e["cost_kg"] == 22.99 and e["temp"] == 255 and e["brand"] == "SUNLU"
    assert st.first('"a;b"') == "a;b" and st.first(["x", "y"]) == "x" and st.first(None) == ""
    plain = {"filament_type": "PLA;PLA", "filament_vendor": "SUNLU;SUNLU", "filament_cost": "23;23",   # unquoted
             "nozzle_temperature": "220", "default_filament_colour": "#D4AF37;#D4AF37"}
    e = st.preset_entry("x", plain.get)
    assert (e["type"], e["brand"], e["cost_kg"], e["colour"]) == ("PLA", "SUNLU", 23.0, "D4AF37"), e
    assert st.first('"Silk PLA";PLA') == "Silk PLA" and st.first('PLA;"Silk PLA"') == "PLA"


def test_the_editor_reads_presets_again_so_a_price_saved_in_orca_since_shows():
    # 2026-12-11: price 23 saved in OrcaSlicer at 15:39, the tab opened at 15:38 had no price
    old = [{"name": "SUNLU Silk PLA+ - Coolplate", "brand": "SUNLU", "type": "PLA", "cost_kg": 0}]
    w = st.SpoolTagsWindow([{"name": "U1", "host": "192.168.1.50"}], old, {})
    w.read = lambda: {"heads": []}
    w.load_filaments = lambda: [dict(old[0], cost_kg=23.0)]
    w.load_slots = lambda: [{"preset": "SUNLU Silk PLA+ - Coolplate", "colour": "D4AF37"}]
    got = w.answer({"fresh_filaments": True})
    assert got["filaments"][0]["cost_kg"] == 23.0 and w.filaments[0]["cost_kg"] == 23.0
    assert w.slots[0]["preset"] == "SUNLU Silk PLA+ - Coolplate"           # Smart tag sees it too
    def broken():
        raise RuntimeError("no preset bundle")
    w.load_filaments = broken
    assert w.answer({"fresh_filaments": True})["filaments"][0]["cost_kg"] == 23.0   # keeps what it had
    page = st.PAGE
    assert page.count("ask({ fresh_filaments: true })") == 2 and "D.filaments = msg.filaments" in page


def test_sounds_are_plain_files_with_no_tags():
    """The sounds ship as MP3 files beside the plugin, not packed into the code (the Plugin Hub
    flags packed content), and with their ID3 tags (title, artist, cover picture) stripped."""
    import base64
    folder = HERE.parent / "sounds"
    for kind in st.SFX_KINDS:
        b = (folder / (kind + ".mp3")).read_bytes()
        assert b[:2] == b"\xff\xfb" or (b[0] == 0xFF and b[1] & 0xE0 == 0xE0), "%s.mp3 doesn't start with an MP3 frame (a tag?)" % kind
        assert b[:3] != b"ID3" and b[-128:-125] != b"TAG" and b"APETAGEX" not in b, "%s.mp3 still has a tag" % kind
        low = b.lower()
        for word in (b"uppbeat", b"bosnow", b"jam fx", b"vadi", b"bell ding", b"classic ding", b"decline alert"):
            assert word not in low, "%s.mp3 still names %r" % (kind, word)
    got = st.load_sfx()
    assert sorted(got) == sorted(st.SFX_KINDS), got.keys()
    assert base64.b64decode(got["done"]) == (folder / "done.mp3").read_bytes()
    assert st.load_sfx(str(folder / "nowhere")) == {}          # missing: the page rings its own bell
    src = (HERE.parent / "spool_tags.py").read_text(encoding="utf-8")
    assert not re.search(r"[A-Za-z0-9+/=]{400,}", src), "packed data is back in spool_tags.py"
    assert '"sfx": load_sfx()' in src


def test_spoolmandb_colour_name_beats_a_nearer_shade():
    """#C0C0C0 is nearer Sunlu's light Streamer Blue than its darker silvers: typed as "silver" it must
    pick a silver (it picked Streamer Blue on camera, 2026-12-14)."""
    rows = [{"b": "Sunlu", "n": "Silk 2.0 Streamer Blue", "m": "PLA+", "w": 1000, "e": 189, "t": 230, "bt": 55, "c": "A7C6ED", "f": "glossy"},
            {"b": "Sunlu", "n": "Silk Silver", "m": "PLA+", "w": 1000, "e": 189, "t": 230, "bt": 55, "c": "91A2C0", "f": "glossy"},
            {"b": "Sunlu", "n": "Silk 2.0 Silver", "m": "PLA+", "w": 1000, "e": 189, "t": 230, "bt": 55, "c": "919CAC", "f": "glossy"}]
    assert "Silver" in st.db_matches(rows, "SUNLU", "PLA", "Silk", "C0C0C0", colour_name="silver")[0]["n"]
    assert "Silver" in st.db_matches(rows, "SUNLU", "PLA", "Silk", "C0C0C0", colour_name="Silver")[0]["n"]
    assert st.db_matches(rows, "SUNLU", "PLA", "Silk", "A7C6ED", colour_name="")[0]["n"].endswith("Streamer Blue")


def test_refused_write_goes_once_its_tag_is_gone_not_while_it_is_there():
    """Left head 1, 2026-12-14: the "already holds a spool" warning stayed after the tag came off. It must go
    once a later look finds no tag - and must NOT go while the tag is still seen (no uid on a refused job),
    nor just because nothing is loaded (tags are written held beside the printer)."""
    job = lambda: {"state": "failed", "armed": False, "message": REFUSED}
    def view(look):
        return {"heads": [{"head": 1, "loaded": False, "job": job(), "used_tag": True, "looked": look}]}
    done_at = {"_opened": 1}
    v = view({"state": "tag", "uid": "04AABB", "age": 5}); st.hide_gone(v, done_at, now=100)
    assert v["heads"][0]["job"] and v["heads"][0].get("used_tag"), "hid a refused write whose tag is still there"
    v = view({"state": "tag", "uid": "04AABB", "age": 2}); st.hide_gone(v, done_at, now=110)
    assert v["heads"][0]["job"], "hid a refused write whose tag is still there (second look)"
    v = view({"state": "none", "age": 3}); st.hide_gone(v, done_at, now=130)
    assert v["heads"][0]["job"] is None and not v["heads"][0].get("used_tag"), "refused write stuck after its tag went"


def test_web_asks_orca_for_the_whole_host_not_one_address():
    """Orca approves a bare host for every path on it, but an address with a port or path only for that
    exact address: asking for http://localhost:7912 put up a new permission box for each new spool."""
    seen, real = [], sys.audit
    def fake(event, *args):
        if event == "urllib.Request":
            seen.append(args[0]); raise PermissionError
    sys.audit = fake
    try:
        for base in ("http://localhost:7912", "localhost:7912/", "https://api.simplyprint.io"):
            try:
                st.Web(base).req("GET", "/api/v1/spool/5")
                assert False, "no permission check"
            except st.NeedsPermission:
                pass
    finally:
        sys.audit = real
    assert seen == ["http://localhost", "http://localhost", "https://api.simplyprint.io"], seen


def test_smart_tag_auto_wipe_clears_and_unassigns_used_tags():
    assert st.smart_prefs({})["wipe"] is False                                   # off until ticked
    assert st.smart_prefs({"smart": {"wipe": True}})["wipe"] is True
    w = st.smart_prefs({"smart": {"wipe": True, "auto": True}})
    assert not (w["wipe"] and w["auto"]), "Auto would write straight back over every tag Auto wipe clears"
    assert 'id="smartwipe"' in st.PAGE and "<b>Auto wipe</b>" in st.PAGE
    # the trigger: a tag with something on it, once per tag, unassigned in Spoolman, never while printing
    assert "smart.wipe && !busyPrinting() && seenTag(h)" in st.PAGE
    assert "wipeTried.has(wk)" in st.PAGE
    # ticking one of Auto / Auto wipe unticks the other
    assert '$("smartwipe").onchange = () => { if ($("smartwipe").checked) $("smartauto").checked = false; saveSmart(); };' in st.PAGE
    assert '$("smartauto").onchange = () => { if ($("smartauto").checked) $("smartwipe").checked = false; saveSmart(); };' in st.PAGE


def test_auto_wipe_deletes_an_unused_spool_and_unassigns_a_used_one():
    """Auto wipe must take the spool out of Spoolman, even one the printer's Bridge added (Spool Tags
    never 'made' it): delete it if it was never printed from, otherwise keep its history but take the
    tag and the head off it."""
    tag = '"[\\"04aa\\"]"'
    spools = [{"id": 6, "location": "Left head 1", "first_used": None, "used_weight": 0, "extra": {"card_uids": tag}},
              {"id": 1, "location": "Left head 2", "first_used": "2026-12-13T10:00:00", "used_weight": 626,
               "extra": {"card_uids": tag}},
              {"id": 9, "location": "Left head 3", "first_used": None, "used_weight": 0,
               "extra": {"card_uids": '"[\\"04bb\\"]"'}}]
    calls = []

    class W:
        def req(self, method, path, body=None):
            calls.append((method, path, body))
            return spools if method == "GET" else {}
    said = st.spoolman_wipe(W(), "04AA")
    assert ("DELETE", "/api/v1/spool/6", None) in calls, calls
    patch = [c for c in calls if c[0] == "PATCH"]
    assert [c[1] for c in patch] == ["/api/v1/spool/1"], patch                 # the used one: kept, never deleted
    assert patch[0][2]["location"] == "" and "04aa" not in json.dumps(patch[0][2]["extra"]).lower()
    assert not any("/9" in c[1] for c in calls if c[0] != "GET"), "touched a spool with another tag"
    assert "#6 deleted" in said and "#1" in said
    pr = {}; st.mark_clearing(pr, "h", 1, "wipe"); assert pr["clearing"]["h|1"]["unlink"] == "wipe"
    assert 'ask({ clear: { head: h.head, unlink: "wipe" } })' in st.PAGE


def test_a_head_with_nothing_in_it_says_loaded_nothing():
    """Left 2026-12-14: head 1 empty (filament_exist false) but the printer still had SUNLU Basic PETG
    in its slot settings, and the card said "Loaded: SUNLU Basic PETG"."""
    v = st.heads_view({"print_task_config": {"filament_exist": [False, True, False, False],
                                              "filament_type": ["PETG", "TPU", "NONE", "NONE"],
                                              "filament_vendor": ["SUNLU", "Generic", "NONE", "NONE"]}})
    assert v["heads"][0]["loaded"] is False and v["heads"][1]["loaded"] is True
    assert 't.what.textContent = "Loaded: " + ((isLoaded(h) && [h.brand, h.subtype, h.type].filter(Boolean).join(" ")) ||' in st.PAGE


def test_live_clear_empties_the_log_and_old_errors():
    """Batch take 2026-12-14: an old "Timed out" sat on head 1 and in Live at the start of a take."""
    P = st.PAGE
    assert '<div class="h2row"><h2>Live</h2><button class="link" id="logclear">Clear</button></div>' in P
    assert '$("logclear").onclick = () => {' in P
    assert 'const dismissed = {};' in P
    assert 'if (j && !j.armed && dismissed[h.head] === jobKey(j)) j = null;' in P


def test_auto_writes_a_tag_again_once_it_has_been_wiped():
    """Batch take v6 2026-12-14: six tags Auto wrote in take v5 were wiped and reused, and Auto
    skipped every one - it remembered their UIDs for the whole session. A tag seen with a spool on
    it is forgotten, so once wiped blank it is written again; a failing write is still tried once."""
    P = st.PAGE
    i = P.index("if (g && smart.on && smart.auto")
    forget = 'if (seenTag(h) && h.looked.uid) autoTried.delete(h.looked.uid);'
    assert forget in P and P.index(forget) < i, "the forget must run before the Auto check"

def test_spools_keep_the_order_he_drags_them_into():
    w = st.SpoolTagsWindow([], [], {})
    st.save_prefs = lambda p: None
    names = lambda: [s["name"] for s in w.spools()]
    assert names() == ["PLA White 1 kg", "PETG Black 1 kg", "TPU Black 1 kg"]
    w.answer({"order_spools": ["TPU Black 1 kg", "pla white 1 KG", "Not a spool"]})   # any case; strangers ignored
    assert names() == ["TPU Black 1 kg", "PLA White 1 kg", "PETG Black 1 kg"], names()  # one left out keeps its place at the end
    w.answer({"save_spool": {"name": "Zed PLA", "type": "PLA"}})                          # a new one goes on the end, not sorted in
    assert names()[-1] == "Zed PLA", names()
    w.answer({"save_spool": {"name": "PLA White 1 kg", "type": "PLA", "cost_kg": 9}})     # an edit stays where it was
    assert names()[1] == "PLA White 1 kg", names()
    w.answer({"delete_spool": "PLA White 1 kg", "save_spool": {"name": "PLA Snow 1 kg", "type": "PLA"}})   # a rename too
    assert names()[1] == "PLA Snow 1 kg", names()
    r = w.answer({"order_spools": "nonsense"})
    assert len(names()) == 4, (names(), r)


if __name__ == "__main__":
    n = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn(); n += 1; print("ok", name)
    print(n, "passed")

