#!/usr/bin/env python3
# /// script
# requires-python = ">=3.8"
# dependencies = []
#
# [tool.orcaslicer.plugin]
# name = "Spool Tags"
# description = "Spool Tags for Snapmaker U1 (unofficial). Read and write NFC spool tags with the U1's own reader: pick one of your OrcaSlicer filament presets, load the spool, and the tag is written as soon as the reader sees it. Can also add each tagged spool to your Spoolman or SimplyPrint (off until you switch it on). Needs, on the printer, Bespok3d's "All the Tags" collection, then the Spool Tags Writer plugin, both installed with Bespok3d. Tags: tested only with NFC NTAG215 stickers, 25 mm (https://link.amazon/B0g6Gnuwk). Not tested with other tags yet; other NTAG215/216 tags should work (NTAG213 is too small), and it will most likely work with the tags the Bespok3d RFID plugins read."
# version = "1.1.0"
# author = "LayerLab"
# homepage = "https://layerlab.store"
# ///
"""
spool_tags.py - Spool Tags for Snapmaker U1, an OrcaSlicer 2.5 add-on (unofficial).

Plugins > Spool Tags opens a window with the U1's four heads: what each has loaded, the tag the
reader last saw there, and a Write button. Write picks a filament from your OrcaSlicer presets
(brand, material, temperatures) and a colour, then arms the printer: load the spool (or leave it loaded) and the printer writes an OpenSpool tag as the tag passes its reader, a few pages each
time round. Once a tag is written and checked, the spool can also be added to Spoolman and/or
SimplyPrint (both off until switched on in "Send to"); those are the only other places it talks to,
and only through OrcaSlicer's own permission check.

Before it works: on the printer, install Bespok3d's "All the Tags" collection (Material Tags list),
then Spool Tags Writer (or rfid-rw-test 0.6.0 or newer, its old name). Tags: tested only with NFC NTAG215 stickers, 25 mm (https://link.amazon/B0g6Gnuwk). Not tested with
other tags yet; other NTAG215/216 tags should work (NTAG213 is too small for a spool's details), and
it will most likely work with the tags read by the RFID plugins Bespok3d installs.

The writing itself is done on the printer by rfid-rw-test (RFID_ARM_SPOOL), which only writes
the head it was armed for, refuses a tag that already holds a spool unless Overwrite is ticked, and
leaves an unfinished tag blank, never half-written.
"""
import json
import os
import re
import sys
import calendar
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser

try:
    import orca  # OrcaSlicer 2.5 plugin host
except ImportError:  # tests, or run as a script
    orca = None

HEADS = 4
# LayerLab's tag holders: they hold the NFC tag on the spool where the U1's reader sees it.
# Empty until the holders are tested and on sale: the "Get tag holders" links stay hidden till then.
TAG_HOLDERS_URL = "https://layerlab.store/pages/spool-tags#u1p-holder"   # MakerWorld once it is up
TIMEOUT_S = 4
LOOK_TIMEOUT_S = 1     # a look at a head's tag: only this long for an answer...
LOOK_REST_S = 15       # ...and none got, no more looks for this long
LOG_NAME = "spool_tags.log"
PREFS_NAME = "spool_tags.json"

# Words in a preset's name that are the tag's sub-type ("SUNLU Silk PLA+" -> Silk).
SUBTYPES = ("Silk", "Matte", "Galaxy", "Sparkle", "Glow", "Marble", "Wood", "Metal", "Translucent",
            "Transparent", "High Speed", "HF", "CF", "GF", "Rainbow", "Dual Color", "Tri Color", "Air")


# ---- small helpers ---------------------------------------------------------------------------
def log(msg):
    print("[spool_tags] " + msg, file=sys.stderr)
    try:
        with open(_data_path(LOG_NAME), "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + msg + "\n")
    except OSError:
        pass


SFX_KINDS = ("found", "done", "bad")


def load_sfx(folder=None):
    """The page's sound effects, read from the sounds folder beside this file (plain MP3 files,
    credits beside SOUNDS in the page). The page gets them as base64 text, the only way to hand
    bytes to it. A missing or unreadable file is simply left out and the page rings its own bell."""
    import base64
    package = None
    if folder is None:
        folder = os.path.join(os.path.dirname(os.path.abspath(globals().get("__file__", "") or ".")), "sounds")
        package = globals().get("__package__") or None     # only set when installed as a wheel
    out = {}
    for kind in SFX_KINDS:
        data = None
        try:
            with open(os.path.join(folder, kind + ".mp3"), "rb") as f:
                data = f.read()
        except OSError:
            if package:                        # a wheel Orca left zipped: read it from the package
                try:
                    import importlib.resources as res
                    data = (res.files(package) / "sounds" / (kind + ".mp3")).read_bytes()
                except Exception:
                    data = None
        if data:
            out[kind] = base64.b64encode(data).decode("ascii")
    return out

def _data_path(name):
    """Next to this file inside OrcaSlicer's orca_plugins folder (a plugin may write there without
    a permission box), else the home folder."""
    here = os.path.dirname(os.path.abspath(globals().get("__file__", "") or "."))
    folder = here
    while True:
        if os.path.basename(folder).lower() == "orca_plugins":
            return os.path.join(folder, name)
        parent = os.path.dirname(folder)
        if parent == folder:
            return os.path.join(os.path.expanduser("~"), "." + name)
        folder = parent


def first(value):
    """A preset value as one string: the first of several. Orca gives per-filament options as lists,
    and a preset's own value as its text form, one entry per extruder variant on a U1: numbers
    "230,220", text '"SUNLU";"SUNLU"' (2026-12-11: a two-variant preset's price read as 0)."""
    if isinstance(value, (list, tuple)):
        value = value[0] if value else ""
    if value is None:
        return ""
    v = str(value).strip()
    m = re.match(r'"((?:[^"\\]|\\.)*)"', v)       # quoted text: the first quoted entry
    if m:
        return re.sub(r'\\(.)', r"\1", m.group(1)).strip()
    return v.split(";")[0].strip().strip('"')      # Orca quotes only text with spaces: PLA;PLA


def _number(value):
    """The first number in a preset value ("230,220" -> 230.0); ValueError if there isn't one."""
    return float(re.split(r"[,;]", first(value))[0])


def to_int(value, default=0):
    try:
        return int(round(_number(value)))
    except (TypeError, ValueError):
        return default


def clean_colour(value):
    """'#FF8800' / 'FF8800FF' / '' -> 'FF8800' (or '' if it isn't a colour)."""
    v = first(value).lstrip("#").upper()
    if len(v) == 8:
        v = v[:6]
    return v if len(v) == 6 and all(c in "0123456789ABCDEF" for c in v) else ""


def guess_subtype(name, ftype):
    words = " " + re.sub(r"[^A-Za-z ]", " ", name) + " "
    for s in SUBTYPES:
        if (" %s " % s.lower()) in words.lower() and s.upper() != (ftype or "").upper():
            return s
    return ""


def preset_entry(name, get, user=False):
    """One filament preset as the page shows it. get(key) reads the preset's own (inherited-in)
    value. Returns None for a preset with no material type."""
    ftype = first(get("filament_type")).upper()
    if not ftype:
        return None
    brand = first(get("filament_vendor"))
    bed = to_int(get("textured_plate_temp")) or to_int(get("hot_plate_temp")) or to_int(get("cool_plate_temp"))
    return {"name": name, "brand": "" if brand.lower() in ("generic", "") else brand, "type": ftype,
            "subtype": guess_subtype(name.split("@")[0], ftype),
            "colour": clean_colour(get("default_filament_colour")) or clean_colour(get("filament_colour")),
            "temp": to_int(get("nozzle_temperature")), "bed": bed, "user": bool(user),
            "cost_kg": to_money(get("filament_cost"))}


def to_money(value):
    try:
        v = round(_number(value), 2)
    except (TypeError, ValueError):
        return 0
    return v if 0 < v < 100000 else 0


def to_td(value):
    """A HueForge TD (transmission distance) in mm, to one decimal: 0.1-100, else 0 (none)."""
    try:
        v = round(_number(value), 1)
    except (TypeError, ValueError):
        return 0
    return (int(v) if v == int(v) else v) if 0.1 <= v <= 100 else 0


def _gvalue(value, upper=False):
    """A value safe inside a Klipper command: no comment or quote characters, quoted for spaces."""
    v = re.sub(r"[;#*\"'\\\r\n]", "", str(value or "")).strip()
    v = v.upper() if upper else v
    return '"%s"' % (v or "NONE")


def spool_size(spool):
    """How much a full one of this spool holds, in grams: the size picked when weighing a part-used
    spool, else the weight itself (a full spool). Never less than what's on it."""
    w = max(0, min(10000, to_int(spool.get("weight"))))
    return max(w, max(0, min(10000, to_int(spool.get("size")))))


def arm_command(head, spool, overwrite=False, seconds=180):
    """The printer command that waits for the tag on this head (1-4) and writes this spool."""
    if not 1 <= int(head) <= HEADS:
        raise ValueError("head must be 1-%d" % HEADS)
    ftype = re.sub(r"[^A-Za-z0-9+\-]", "", str(spool.get("type") or "")).upper()
    if not ftype:
        raise ValueError("pick a material")
    colour = clean_colour(spool.get("colour")) or "FFFFFF"
    parts = ["RFID_ARM_SPOOL", "CHANNEL=%d" % (int(head) - 1), "TYPE=%s" % ftype,
             "BRAND=%s" % _gvalue(spool.get("brand")), "SUBTYPE=%s" % _gvalue(spool.get("subtype")),
             "COLOR=%sFF" % colour]
    temp, bed = to_int(spool.get("temp")), to_int(spool.get("bed"))
    if temp:
        parts.append("TEMP=%d" % max(150, min(350, temp)))
    if bed:
        parts.append("BED=%d" % max(0, min(120, bed)))
    weight = to_int(spool.get("weight"))
    if weight:
        if not 1 <= weight <= 10000:
            raise ValueError("spool weight must be 1-10000 g")
        parts.append("WEIGHT=%d" % weight)
    cost = spool.get("cost")
    if cost not in (None, "", 0):
        cost = to_money(cost)
        if not cost:
            raise ValueError("spool cost must be a price, like 24.99")
        parts.append("COST=%s" % ("%.2f" % cost).rstrip("0").rstrip("."))
    td = spool.get("td")
    if td not in (None, "", 0):
        if not to_td(td):
            raise ValueError("TD must be a HueForge TD in mm, 0.1-100, like 4.2")
        parts.append("TD=%s" % to_td(td))
    if overwrite:
        parts.append("OVERWRITE=1")
    parts.append("SECONDS=%d" % seconds)
    return " ".join(parts)


# ---- My spools: the user's own presets (brand, colour, weight, cost...), edited in the window ----
STARTER_SPOOLS = [
    {"name": "PLA White 1 kg", "brand": "", "type": "PLA", "subtype": "", "colour": "FFFFFF", "temp": 210, "bed": 60,
     "cost_kg": 0},
    {"name": "PETG Black 1 kg", "brand": "", "type": "PETG", "subtype": "", "colour": "000000", "temp": 240, "bed": 70,
     "cost_kg": 0},
    {"name": "TPU Black 1 kg", "brand": "", "type": "TPU", "subtype": "", "colour": "000000", "temp": 220, "bed": 40,
     "cost_kg": 0},
]
MAX_SPOOLS = 60


def clean_volume(v):
    """Sound volume in percent: 100 is the level the sounds were evened out at, 150 the most."""
    try:
        v = int(round(float(v)))
    except (TypeError, ValueError):
        return 100
    return max(0, min(150, v))


def clean_spool(d):
    """A saved spool (no weight: that is picked when writing) as the page sent it, tidied. Raises ValueError if it can't be saved."""
    name = re.sub(r"\s+", " ", str(d.get("name") or "")).strip()[:40]
    if not name:
        raise ValueError("give the spool a name")
    ftype = re.sub(r"[^A-Za-z0-9+\-]", "", str(d.get("type") or "")).upper()
    if not ftype:
        raise ValueError("a saved spool needs a material")
    return {"name": name, "brand": str(d.get("brand") or "").strip()[:30], "type": ftype,
            "subtype": str(d.get("subtype") or "").strip()[:20], "colour": clean_colour(d.get("colour")) or "FFFFFF",
            "temp": to_int(d.get("temp")), "bed": to_int(d.get("bed")),
            "cost_kg": to_money(d.get("cost_kg")), "empty_g": max(0, min(2000, to_int(d.get("empty_g")))),
            "td": to_td(d.get("td"))}


# ---- what an empty spool weighs: remembered from your own saves, else SpoolmanDB ---------------
def _norm_words(s):
    return " ".join(str(s or "").lower().split())


def product_key(brand, material, subtype):
    return "|".join(_norm_words(x) for x in (brand, material, subtype))


def remember_empty(prefs, spool):
    """A saved spool with an empty weight: remember it for that product (brand, material, finish).
    The newest save wins, so a brand that changes its reel only needs weighing once more."""
    g = max(0, min(2000, to_int(spool.get("empty_g"))))
    if not g or not (spool.get("brand") or "").strip():
        return False
    mem = prefs.setdefault("empty_by", {})
    key = product_key(spool.get("brand"), spool.get("type"), spool.get("subtype"))
    mem.pop(key, None)            # re-added at the end: dict order is the order of saving
    mem[key] = {"g": g, "label": " ".join(x for x in (spool.get("brand"), spool.get("type"), spool.get("subtype")) if x)}
    return True


def recall_empty(prefs, brand, material, subtype):
    """The empty weight to suggest, and where it came from (None if there's nothing of yours):
    the same product first, then the newest of that brand and material, then of that brand."""
    mem = prefs.get("empty_by") or {}
    b, m, s = _norm_words(brand), _norm_words(material), _norm_words(subtype)
    if not b:
        return None
    exact = mem.get(product_key(brand, material, subtype))
    if exact:
        return {"g": exact["g"], "how": "your " + exact["label"], "exact": True}
    for k in reversed(list(mem)):
        kb, km, _ks = k.split("|")
        if kb == b and km == m:
            return {"g": mem[k]["g"], "how": "a guess from your " + mem[k]["label"], "exact": False}
    for k in reversed(list(mem)):
        if k.split("|")[0] == b:
            return {"g": mem[k]["g"], "how": "a guess from your " + mem[k]["label"], "exact": False}
    return None


SPOOLMANDB_URL = "https://donkie.github.io"
SPOOLMANDB_PATH = "/SpoolmanDB/filaments.json"
SPOOLMANDB_NAME = "spoolmandb.json"
SPOOLMANDB_DAYS = 7
FINISH_WORDS = ("silk", "matte", "marble", "glow", "galaxy", "sparkle", "wood", "metal", "translucent",
                "transparent", "rainbow", "dual", "tri", "high speed", "carbon", "-cf", "-gf")
BRAND_ALIASES = {"bambu": "bambulab", "bbl": "bambulab", "esun3d": "esun"}
_db = {"rows": None}


def compact_db(raw):
    """SpoolmanDB's filaments.json down to what Spool Tags fills in."""
    out = []
    for f in raw or []:
        if not isinstance(f, dict) or not f.get("manufacturer") or not f.get("material"):
            continue
        out.append({"b": f["manufacturer"], "n": f.get("name") or "", "m": f["material"], "w": to_int(f.get("weight")),
                    "e": to_int(f.get("spool_weight")), "t": to_int(f.get("extruder_temp")), "bt": to_int(f.get("bed_temp")),
                    "c": clean_colour(f.get("color_hex")) or "", "f": f.get("finish") or ""})
    return out


def load_db(fetch=None, now=None):
    """SpoolmanDB's filament list: from the copy kept next to the prefs, fetched again once it's a
    week old (or missing). If the fetch fails the old copy is used; with no copy at all it raises."""
    if _db["rows"] is not None and (now or time.time()) - _db.get("at", 0) < SPOOLMANDB_DAYS * 86400:
        return _db["rows"]
    now = now or time.time()
    cached = None
    try:
        with open(_data_path(SPOOLMANDB_NAME), "r", encoding="utf-8") as f:
            cached = json.load(f)
    except (OSError, ValueError):
        pass
    if cached and now - cached.get("at", 0) < SPOOLMANDB_DAYS * 86400:
        _db.update(rows=cached["rows"], at=cached["at"])
        return _db["rows"]
    try:
        raw = (fetch or (lambda: Web(SPOOLMANDB_URL, timeout=30).req("GET", SPOOLMANDB_PATH)))()
        rows = compact_db(raw)
        if not rows:
            raise ValueError("SpoolmanDB came back empty")
        try:
            with open(_data_path(SPOOLMANDB_NAME), "w", encoding="utf-8") as f:
                json.dump({"at": now, "rows": rows}, f)
        except OSError as e:
            log("couldn't keep SpoolmanDB (%s)" % e)
        _db.update(rows=rows, at=now)
        return rows
    except NeedsPermission:
        raise
    except Exception as e:
        if cached:
            log("SpoolmanDB fetch failed, using the copy from before: %s" % e)
            _db.update(rows=cached["rows"], at=now)
            return _db["rows"]
        raise RuntimeError("couldn't get SpoolmanDB: %s" % e)


def _brand_key(s):
    k = re.sub(r"[^a-z0-9]", "", str(s or "").lower())
    return BRAND_ALIASES.get(k, k)


def db_matches(rows, brand, material, subtype="", colour="", limit=8, colour_name=""):
    """The SpoolmanDB filaments that fit, best first: same brand (needed), same material (PLA+ and
    PLA count as near), the finish in the name, the colour's name in theirs, then the nearest colour.
    The name counts for more than the shade: #C0C0C0 is nearer Sunlu's light Streamer Blue than its
    darker silvers, so "silver" picked Streamer Blue (2026-12-14)."""
    cname = re.sub(r"[^a-z ]", "", str(colour_name or "").lower()).split()
    b = _brand_key(brand)
    m = re.sub(r"[^a-z0-9+]", "", str(material or "").lower())
    if not b or b == "generic" or not m:
        return []
    words = _norm_words(subtype).split()
    c = clean_colour(colour)
    scored = []
    for r in rows:
        rb = _brand_key(r["b"])
        if not (rb == b or (len(b) >= 4 and (rb.startswith(b) or b.startswith(rb)))):
            continue
        rm = re.sub(r"[^a-z0-9+]", "", r["m"].lower())
        if rm == m:
            score = 3.0
        elif rm.rstrip("+") == m.rstrip("+"):
            score = 1.0
        else:
            continue
        text = (r["n"] + " " + r["f"]).lower()
        if words:
            hit = sum(1 for w in words if w in text)
            score += 3 if hit == len(words) else 1 if hit else -2
        elif any(w in text for w in FINISH_WORDS):
            score -= 1
        if cname and all(w in r["n"].lower() for w in cname):
            score += 2
        if c and r["c"]:
            a, z = int(c, 16), int(r["c"], 16)
            d = sum(((a >> s & 255) - (z >> s & 255)) ** 2 for s in (16, 8, 0)) ** 0.5
            score -= d / 150.0
        scored.append((score, r))
    scored.sort(key=lambda x: -x[0])
    return [dict(r, score=round(s, 2)) for s, r in scored[:limit]]


def save_spool(spools, spool, at=None):
    """Add a spool, or replace the one with the same name (any case), in its place - his order is
    kept (he drags them about). A new one goes on the end, or at `at` (a rename). Returns the new list."""
    spool = clean_spool(spool)
    key = spool["name"].lower()
    was = [i for i, s in enumerate(spools) if s["name"].lower() == key]
    out = [s for s in spools if s["name"].lower() != key]
    if len(out) >= MAX_SPOOLS:
        raise ValueError("that's %d saved spools - delete one first" % MAX_SPOOLS)
    pos = was[0] if was else (at if at is not None else len(out))
    out.insert(max(0, min(pos, len(out))), spool)
    return out


def order_spools(spools, names):
    """Put the spools in the order he dragged them into (names, any case). One not named keeps
    its place after them; a name that isn't a spool is ignored."""
    if not isinstance(names, list):
        return list(spools)
    rank = {}
    for n in names:
        k = str(n or "").lower()
        if k not in rank:
            rank[k] = len(rank)
    first = sorted((s for s in spools if s["name"].lower() in rank), key=lambda s: rank[s["name"].lower()])
    return first + [s for s in spools if s["name"].lower() not in rank]


def delete_spool(spools, name):
    return [s for s in spools if s["name"].lower() != str(name or "").lower()]


NO_WRITER = ("This printer doesn't have the Spool Tags Writer printer plugin yet, so it can't "
             "write tags. Install it on the printer with the Bespok3d app, then press Refresh.")


WRITER_KEYS = ("spool_tags_writer", "rfid_rw_test")   # the printer plugin's Klipper section: new name, old name


def writer(status):
    """The printer plugin's status (Spool Tags Writer, or rfid-rw-test before 1.0.0), or None."""
    for k in WRITER_KEYS:
        if status.get(k) is not None:
            return status[k]
    return None


def need_writer(status):
    """Refuse to arm a write on a printer without Spool Tags Writer: Klipper answers an unknown command
    with a console line, not an error, so the write would otherwise vanish without a word."""
    if not writer(status):
        raise ValueError(NO_WRITER)


def clear_command(head, seconds=180):
    return "RFID_ARM_CLEAR CHANNEL=%d SECONDS=%d" % (int(head) - 1, int(seconds))


NO_CLEARER = ("Clearing a tag needs the newer printer plugin (Spool Tags Writer). Install it on this printer "
              "with the Bespok3d app, then try again.")


def need_clearer(printer):
    """RFID_ARM_CLEAR came in rfid-rw-test 0.4.0; an older one would take it as an unknown command
    and say nothing."""
    helps = printer.call("/printer/gcode/help") or {}
    if "RFID_ARM_CLEAR" not in helps:
        raise ValueError(NO_CLEARER)


def disarm_command(head):
    return "RFID_DISARM CHANNEL=%d" % (int(head) - 1)


def heads_view(status):
    """The four heads from a /printer/objects/query result."""
    ptc = status.get("print_task_config") or {}
    rw = writer(status)
    jobs = (rw or {}).get("jobs") or [None] * HEADS
    tags = (rw or {}).get("tags") or [""] * HEADS
    looked = (rw or {}).get("looked") or [None] * HEADS

    def at(key, i):
        v = ptc.get(key) or []
        x = v[i] if i < len(v) else ""
        return "" if x is None or str(x).strip().upper() == "NONE" else str(x).strip()

    out = []
    for i in range(HEADS):
        rgba = at("filament_color_rgba", i)
        exist = ptc.get("filament_exist") or []
        loaded = bool(exist[i]) if i < len(exist) else bool(at("filament_type", i))
        # the printer add-on remembers the last tag read on a head even after that spool comes out
        # (Left head 2, 2026-12-10: "Clear tag" on an empty head), so a tag only counts while loaded
        out.append({"head": i + 1, "brand": at("filament_vendor", i), "type": at("filament_type", i),
                    "subtype": at("filament_sub_type", i), "colour": clean_colour(rgba), "loaded": loaded,
                    "tag": (tags[i] if i < len(tags) else "") if loaded else "",
                    "job": jobs[i] if i < len(jobs) else None,
                    "looked": tag_seen(looked[i] if i < len(looked) else None)})
        out[-1]["used_tag"] = is_used_tag(out[-1]["job"])
    return {"heads": out, "plugin": rw is not None, "peek": bool((rw or {}).get("peek")),
            "looking": list((rw or {}).get("looking") or []),
            "state": (status.get("print_stats") or {}).get("state", ""),
            "moving": (status.get("idle_timeout") or {}).get("state") == "Printing"}


LOOK_FRESH_S = 45      # what a look found is shown for this long; each head is looked at about every 8 s


def tag_seen(lk):
    """What the last look at a head found, if it's recent: {"state": "tag"|"none"|"other", ...}."""
    if not isinstance(lk, dict) or to_int(lk.get("age")) > LOOK_FRESH_S:
        return None
    out = {"state": lk.get("state") or "none", "uid": lk.get("uid") or "", "blank": bool(lk.get("blank")),
           "readable": lk.get("readable", True) is not False, "age": to_int(lk.get("age"))}
    sp = lk.get("spool")
    if isinstance(sp, dict):
        out["spool"] = {"brand": sp.get("brand") or "", "type": sp.get("type") or "",
                        "subtype": sp.get("subtype") or "", "colour": clean_colour(sp.get("color_hex") or ""),
                        "weight": to_int(sp.get("weight"))}
    return out


def look_command(head):
    return "RFID_PEEK CHANNEL=%d" % (int(head) - 1)


def next_look(view, turn, only=None):
    """The head to look at next (1-4) and the turn after it, or (None, turn) when looking isn't
    safe: no look-capable add-on, printing, busy moving (loading, homing: the look would only queue
    behind it), a write or clear waiting, or a look still going.
    only: the heads chosen on the page - looks stay on those (a tag put on one is seen in about a
    second, not up to 8); none chosen, every head in turn."""
    if not view.get("peek") or view.get("state") in ("printing", "paused") or view.get("moving") or busy(view) or view.get("looking"):
        return None, turn
    heads = [h for h in (only if isinstance(only, list) else [])
             if isinstance(h, int) and not isinstance(h, bool) and 1 <= h <= HEADS] or list(range(1, HEADS + 1))
    return heads[turn % len(heads)], turn + 1


def is_used_tag(job):
    """The printer stopped because the tag already holds a spool: nothing was written to it."""
    return bool(job) and job.get("state") == "failed" and "already holds a spool" in (job.get("message") or "")


def spool_from_tag(d):
    """The spool the printer was asked to write (its OpenSpool fields) back as an arm command's spool."""
    brand = (d.get("brand") or "").strip()
    return {"type": d.get("type") or "", "brand": "" if brand.lower() == "generic" else brand,
            "subtype": d.get("subtype") or "", "colour": d.get("color_hex") or "", "temp": to_int(d.get("min_temp")),
            "bed": to_int(d.get("bed_min_temp")), "weight": to_int(d.get("weight")), "cost": d.get("cost") or 0,
            "td": to_td(d.get("td"))}


def busy(view):
    return any(h["job"] and h["job"].get("armed") for h in view["heads"])


# ---- the printer -----------------------------------------------------------------------------
class NeedsPermission(Exception):
    """OrcaSlicer hasn't allowed this add-on to reach the printer yet; it is asking now."""


class Printer:
    def __init__(self, host, timeout=TIMEOUT_S):
        host = (host or "").strip().strip('"')
        if "://" not in host:
            host = "http://" + host
        parts = urllib.parse.urlsplit(host)
        if not parts.hostname:
            raise ValueError("can't read printer address %r" % host)
        base = "%s://%s" % (parts.scheme, parts.netloc)
        self.candidates = [base] if parts.port else [base, "%s://%s:7125" % (parts.scheme, parts.hostname)]
        self.base = None
        self.timeout = timeout

    def _ask_orca(self):
        """OrcaSlicer's own check for this printer; raises NeedsPermission while it asks the user."""
        try:
            sys.audit("urllib.Request", self.candidates[0], None, {}, "GET")
        except PermissionError:
            raise NeedsPermission(self.candidates[0])

    def call(self, path, form=None):
        self._ask_orca()
        errors = []
        for base in [self.base] if self.base else self.candidates:
            data = urllib.parse.urlencode(form).encode("utf-8") if form is not None else None
            try:
                with urllib.request.urlopen(base + path, data=data, timeout=self.timeout) as resp:
                    payload = json.loads(resp.read().decode("utf-8", "replace") or "{}")
            except urllib.error.HTTPError as e:
                try:
                    msg = json.loads(e.read().decode("utf-8"))["error"]["message"]
                except Exception:
                    msg = "HTTP %d" % e.code
                raise RuntimeError(msg)
            except urllib.error.URLError as e:
                if isinstance(getattr(e, "reason", None), PermissionError):
                    raise NeedsPermission(base)
                errors.append(str(e.reason))
                continue
            except (OSError, ValueError) as e:
                errors.append(str(e))
                continue
            self.base = base
            return payload.get("result") if isinstance(payload, dict) else None
        raise RuntimeError("no answer from %s (%s)" % (self.candidates[0], "; ".join(errors)))

    def status(self):
        q = "print_task_config&spool_tags_writer&rfid_rw_test&print_stats&idle_timeout"
        return (self.call("/printer/objects/query?" + q) or {}).get("status") or {}

    def gcode(self, script):
        return self.call("/printer/gcode/script", {"script": script})

    def bridges(self):
        """bridge_states for this U1. Read-only: two GETs to Moonraker."""
        comps = (self.call("/server/info") or {}).get("components")
        if not isinstance(comps, list):
            return bridge_states(None)
        sm = None
        if "spoolman" in comps:
            try:
                sm = self.call("/server/spoolman/status")
            except NeedsPermission:
                raise
            except Exception as e:
                log("couldn't ask the U1 about Spoolman: %s" % e)
        return bridge_states(comps, sm)


# ---- Spoolman and SimplyPrint: a spool is sent once its tag is written and checked ----------------
# Both are off until switched on in the window's "Send to" box. Every connection goes through
# OrcaSlicer's own permission check first (as the printer's does), to the addresses shown there only.
SPOOLMAN_DEFAULT = "http://localhost:7912"
SIMPLYPRINT_API = "https://api.simplyprint.io"
SEND_TIMEOUT_S = 8
MAX_SENT = 200
DENSITY = {"PLA": 1.24, "PETG": 1.27, "PET": 1.27, "ABS": 1.04, "ASA": 1.07, "TPU": 1.21, "TPE": 1.21, "PA": 1.14,
           "NYLON": 1.14, "PC": 1.20, "PVA": 1.23, "HIPS": 1.04, "PP": 0.90, "PEEK": 1.30}
COLOUR_NAMES = (("White", "FFFFFF"), ("Black", "000000"), ("Grey", "808080"), ("Silver", "C0C0C0"), ("Red", "D32F2F"),
                ("Orange", "F57C00"), ("Yellow", "FBC02D"), ("Green", "388E3C"), ("Teal", "00897B"), ("Blue", "1976D2"),
                ("Navy", "1A237E"), ("Purple", "7B1FA2"), ("Pink", "E91E63"), ("Brown", "795548"), ("Gold", "D4AF37"),
                ("Beige", "E8D9B5"))


def density(material):
    m = re.sub(r"[^A-Z]", " ", str(material or "").upper()).split()
    return DENSITY.get(m[0], 1.24) if m else 1.24


def colour_name(hexs):
    h = clean_colour(hexs) or "FFFFFF"
    rgb = [int(h[i:i + 2], 16) for i in (0, 2, 4)]
    return min(COLOUR_NAMES, key=lambda c: sum((a - int(c[1][i * 2:i * 2 + 2], 16)) ** 2 for i, a in enumerate(rgb)))[0]


def clean_uid(uid):
    return re.sub(r"[^0-9A-F]", "", str(uid or "").upper())


def tag_key(uid, spool):
    """One written tag: its UID plus what was written on it (rewriting it is a new key)."""
    return clean_uid(uid) + "|" + json.dumps(spool or {}, sort_keys=True)


class Web:
    """JSON over HTTP to one address, asking OrcaSlicer first."""

    def __init__(self, base, headers=None, timeout=SEND_TIMEOUT_S):
        base = (base or "").strip().rstrip("/")
        if "://" not in base:
            base = "http://" + base
        if not urllib.parse.urlsplit(base).hostname:
            raise ValueError("can't read the address %r" % base)
        self.base, self.headers, self.timeout = base, dict(headers or {}), timeout
        # Orca approves a bare host for every path and port on it, but an address with a port or path
        # only for that exact address - asking with the port put up a new box for each new spool.
        parts = urllib.parse.urlsplit(base)
        self.ask = "%s://%s" % (parts.scheme, parts.hostname)

    def req(self, method, path, body=None):
        url = self.base + path
        try:
            sys.audit("urllib.Request", self.ask, None, {}, method)
        except PermissionError:
            raise NeedsPermission(self.ask)
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = dict(self.headers, Accept="application/json")
        if data is not None:
            headers["Content-Type"] = "application/json"
        r = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(r, timeout=self.timeout) as resp:
                text = resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            try:
                d = json.loads(e.read().decode("utf-8", "replace"))
                msg = d.get("message") or d.get("detail") or ""
                why = _error_fields(d.get("errors"))
                if why:
                    msg = "%s (%s)" % (msg, why) if msg else why
            except Exception:
                msg = ""
            raise RuntimeError("HTTP %d%s" % (e.code, (" - %s" % msg) if msg else ""))
        except urllib.error.URLError as e:
            if isinstance(getattr(e, "reason", None), PermissionError):
                raise NeedsPermission(self.ask)
            raise RuntimeError("no answer from %s (%s)" % (self.base, e.reason))
        except OSError as e:
            raise RuntimeError("no answer from %s (%s)" % (self.base, e))
        return json.loads(text) if text.strip() else None


def _error_fields(errors):
    """SimplyPrint says which fields it refused as {"POST": {"field": {"rule": "text"}}}: one line of
    the texts, so the feed says what was wrong rather than just 'Validation failed'."""
    out = []

    def walk(v):
        if isinstance(v, dict):
            for x in v.values():
                walk(x)
        elif isinstance(v, list):
            for x in v:
                walk(x)
        elif v not in (None, ""):
            out.append(str(v))
    walk(errors)
    return "; ".join(out)[:300]


def _q(params):
    return "?" + urllib.parse.urlencode(params)


CARD_UIDS = "card_uids"   # the field Bespok3d's Spoolman Bridge (on the printer) finds a tagged spool by


def spool_uids(sp):
    """Every tag UID a Spoolman spool carries: the Bridge's card_uids (a list, or one comma-separated
    text, any spelling) and Spool Tags' older nfc_uid."""
    extra = sp.get("extra") or {}
    out = []
    for key in (CARD_UIDS, "nfc_uid"):
        raw = extra.get(key)
        try:
            while isinstance(raw, str) and raw.strip()[:1] in ('"', "["):
                raw = json.loads(raw)
        except ValueError:
            pass
        items = raw if isinstance(raw, list) else str(raw or "").split(",")
        for x in items:
            u = clean_uid(re.sub(r"^\s*0x", "", str(x), flags=re.I))
            if u and u not in out:
                out.append(u)
    return out


def card_uids_extra(sp, add=None, drop=None):
    """The spool's extra with card_uids set the way the Bridge writes it (a JSON list of bare
    lowercase hex, stored as text) and nfc_uid folded in, so both sides find it by one field."""
    uids = [u for u in spool_uids(sp) if u != drop]
    if add and add not in uids:
        uids.append(add)
    extra = dict(sp.get("extra") or {})
    extra.pop("nfc_uid", None)
    extra[CARD_UIDS] = json.dumps(json.dumps([u.lower() for u in uids]))
    return extra


TD_FIELD = "td"     # a filament extra field: HueForge transmission distance, mm


def _ensure_td_field(web):
    fields = web.req("GET", "/api/v1/field/filament") or []
    if not any(f.get("key") == TD_FIELD for f in fields):
        web.req("POST", "/api/v1/field/filament/" + TD_FIELD,
                {"name": "TD (HueForge)", "field_type": "float", "unit": "mm"})


def _ensure_card_uids(web):
    fields = web.req("GET", "/api/v1/field/spool") or []
    if not any(f.get("key") == CARD_UIDS for f in fields):
        web.req("POST", "/api/v1/field/spool/" + CARD_UIDS,
                {"name": "Card UIDs", "field_type": "text", "default_value": json.dumps("[]")})


BRIDGE_FRESH_S = 30 * 60   # a Bridge spool registered this recently, and never used, came from this write


def _bridge_fresh(sp, now=None):
    """True for a Spoolman spool the printer's Bridge has only just added (from the tag Spool Tags
    has just written): registered in the last BRIDGE_FRESH_S and nothing printed from it."""
    if sp.get("first_used") or (sp.get("used_weight") or 0) > 0:
        return False
    try:
        at = calendar.timegm(time.strptime(str(sp.get("registered") or "")[:19], "%Y-%m-%dT%H:%M:%S"))
    except ValueError:
        return False
    now = time.time() if now is None else now
    return -120 <= now - at <= BRIDGE_FRESH_S


def spoolman_send(web, spool, uid, location="", empty_g=0, size=0):
    """Put a freshly tagged spool into Spoolman: its brand, its filament and the spool, at this
    head's location. An older spool with the same tag is archived (the tag now names this one), and
    any other spool still at that location is moved off it, so usage is counted to the right one.
    Returns a short line for the Live feed."""
    uid = clean_uid(uid)
    _ensure_card_uids(web)
    brand = (spool.get("brand") or "").strip() or "Generic"
    vendor = next((v for v in web.req("GET", "/api/v1/vendor" + _q({"name": brand})) or []
                   if (v.get("name") or "").strip().lower() == brand.lower()), None)
    if vendor is None:
        vendor = web.req("POST", "/api/v1/vendor", {"name": brand})
    material = (spool.get("type") or "").upper()
    name = " ".join(x for x in (spool.get("subtype"), material) if x)
    colour = clean_colour(spool.get("color_hex") or spool.get("colour")) or "FFFFFF"
    weight = to_int(spool.get("weight")) or None        # the filament on the spool now
    size = max(to_int(size), weight or 0) or None         # what a full one holds (a part-used spool is less)
    cost = to_money(spool.get("cost")) or None
    td = to_td(spool.get("td"))
    if td:
        _ensure_td_field(web)
    fil = next((f for f in web.req("GET", "/api/v1/filament" + _q({"vendor.id": vendor["id"]})) or []
                if (f.get("material") or "").upper() == material and (f.get("name") or "") == name
                and (f.get("color_hex") or "").upper()[:6] == colour), None)
    if fil is None:
        body = {"name": name, "vendor_id": vendor["id"], "material": material, "density": density(material),
                "diameter": 1.75, "color_hex": colour}
        if size:
            body["weight"] = size
        if cost:
            body["price"] = cost
        if to_int(empty_g) > 0:
            body["spool_weight"] = to_int(empty_g)
        if to_int(spool.get("min_temp")):
            body["settings_extruder_temp"] = to_int(spool.get("min_temp"))
        if to_int(spool.get("bed_min_temp")):
            body["settings_bed_temp"] = to_int(spool.get("bed_min_temp"))
        if td:
            body["extra"] = {TD_FIELD: json.dumps(td)}
        fil = web.req("POST", "/api/v1/filament", body)
    elif cost and (fil.get("price") != cost or (size and fil.get("weight") != size)):
        # the filament keeps the price of the first spool made from it (a 510 g test left 15.29 on
        # a 1 kg filament, 2026-12-10): bring it up to this spool's price and size
        upd = {"price": cost}
        if size:
            upd["weight"] = size
        fil = web.req("PATCH", "/api/v1/filament/%d" % fil["id"], upd) or fil
    if td and (fil.get("extra") or {}).get(TD_FIELD) != json.dumps(td):
        fil = web.req("PATCH", "/api/v1/filament/%d" % fil["id"],
                      {"extra": dict(fil.get("extra") or {}, **{TD_FIELD: json.dumps(td)})}) or fil
    notes = []
    keep = None      # the printer may have added this spool from the tag already: then it's that one
    for old in web.req("GET", "/api/v1/spool" + _q({"allow_archived": "false"})) or []:
        if uid in spool_uids(old):
            of = old.get("filament") or {}
            same = ((of.get("material") or "").upper() == material
                    and (of.get("color_hex") or "").upper()[:6] == colour)
            if same and keep is None:
                keep = old
            else:                                   # the tag was rewritten for another spool
                web.req("PATCH", "/api/v1/spool/%d" % old["id"],
                        {"archived": True, "location": "", "extra": card_uids_extra(old, drop=uid)})
                notes.append("archived #%d (same tag)" % old["id"])
        elif location and (old.get("location") or "").strip().lower() == location.strip().lower():
            web.req("PATCH", "/api/v1/spool/%d" % old["id"], {"location": ""})
            notes.append("moved #%d off %s" % (old["id"], location))
    body = {"filament_id": fil["id"], "extra": card_uids_extra(keep or {}, add=uid)}
    if size:
        body["initial_weight"] = size
        body["used_weight"] = size - weight if weight and size > weight else 0
    if to_int(empty_g) > 0:
        body["spool_weight"] = to_int(empty_g)   # Spoolman then works out what's left from a weighing too
    if cost:
        body["price"] = cost
    if location:
        body["location"] = location[:64]
    if keep is not None:
        web.req("PATCH", "/api/v1/spool/%d" % keep["id"], body)
        if _bridge_fresh(keep):     # added from this write: Wrong spool? may delete it like one we made
            notes.insert(0, "added by the printer from this tag a moment ago, filled in")
        else:
            notes.insert(0, "the one the printer added from the tag, filled in")
        new = keep
    else:
        body["comment"] = "Tag %s written by Spool Tags" % uid
        new = web.req("POST", "/api/v1/spool", body)
    return "Spoolman spool #%d%s%s" % (new["id"], (" at " + location) if location else "",
                                        ("; " + ", ".join(notes)) if notes else "")


TYPE_ALIASES = {"TPU": ["TPE", "TPU-AMS"], "NYLON": ["PA"], "PA": ["NYLON"], "PLA+": ["PLA"], "PETG+": ["PETG"]}


def simplyprint_type(types, spool):
    """SimplyPrint wants filament_type as the number of one of the account's own filament types
    (its docs say a name; the API says 'must be integer'). Pick the account's type for this material:
    the spool's own brand first (and the line whose name holds the subtype, e.g. Silk), then the
    generic one. A material it has no type for raises, saying so."""
    material = (spool.get("type") or "").strip().upper()
    if not material:
        raise ValueError("the tag has no material, so SimplyPrint can't be given a filament type")
    live = [x for x in (types or []) if isinstance(x, dict) and isinstance(x.get("id"), int) and not x.get("deleted")]
    brand = (spool.get("brand") or "").strip().lower()
    sub = (spool.get("subtype") or "").strip().lower()
    names = [material] + TYPE_ALIASES.get(material, [])
    base = re.split(r"[-+ ]", material)[0]
    if base and base not in names:
        names.append(base)
    for name in names:
        same = [x for x in live if str(x.get("material_type_name") or "").strip().upper() == name.upper()]
        if not same:
            continue
        def score(x):
            b = str(((x.get("brand") or {}).get("name")) or "").strip().lower()
            prof = str(x.get("profile_name") or "").strip().lower()
            mine = bool(brand) and brand not in ("generic",) and b == brand
            return (mine and bool(sub) and sub in prof,          # this brand's line for the subtype
                    mine and prof in (name.lower(), ""),          # this brand's plain one
                    mine,                                         # any of this brand's
                    bool(x.get("generic")))                       # else the generic one
        return max(same, key=score)
    raise ValueError("SimplyPrint has no %s filament type in this account - add one under "
                     "Filament > Filament types, then press Retry" % material)


def simplyprint_body(spool, uid, ftype=None, size=0):
    material = (spool.get("type") or "").upper()
    temp, bed = to_int(spool.get("min_temp")) or 210, to_int(spool.get("bed_min_temp")) or 60
    weight = to_int(spool.get("weight")) or 1000          # on the spool now
    size = max(to_int(size), weight)                       # a full one: SimplyPrint's total
    body = {"color_name": colour_name(spool.get("color_hex") or spool.get("colour")),
            "color_hex": "#" + (clean_colour(spool.get("color_hex") or spool.get("colour")) or "FFFFFF"),
            "width": 1.75, "density": density(material),
            "filament_type": (ftype or {}).get("id", material),
            "brand": (spool.get("brand") or "").strip() or "Generic",
            "slicing_settings": {"nozzle_temp": temp, "nozzle_fl_temp": temp, "bed_temp": bed, "bed_fl_temp": bed,
                                 "print_speed": 60, "finish_rate": 1, "min_speed": 10},
            # length_used is SimplyPrint's "How much is left?" (in left_length_type), whatever its name says.
            # Tested on the real account 2026-12-10: left in kg (1, 1.0 or 0.404) is stored as 0 left;
            # left in g (404) is kept. So: total in kg, left in grams. A new tag = a full spool.
            "amount": 1, "total_length_type": "kg", "left_length_type": "g",
            "total_length": round(size / 1000.0, 3), "length_used": int(weight),
            "custom_note": "NFC tag %s, written by Spool Tags" % clean_uid(uid)}
    td = to_td(spool.get("td"))
    if td:      # SimplyPrint has no TD field, and custom fields need its Print Farm plan: so, the note
        body["custom_note"] = "TD %s mm (HueForge). %s" % (td, body["custom_note"])
    cost = to_money(spool.get("cost"))
    if cost:
        body["cost"] = cost
    return body


# SimplyPrint's API has no way to take a tag off a spool (2026-12-10: the docs have none, an empty
# nfc_id is refused, and anything that isn't hex is silently ignored). So "unlink" puts this there:
# all zeros, which no real tag has (NXP tags start 04), so it can never match one.
SP_NO_TAG = "00:00:00:00:00:00:00"


def simplyprint_unlink(web, company, uid):
    company = re.sub(r"[^0-9]", "", str(company or ""))
    uid = clean_uid(uid)
    fil = (web.req("GET", "/%s/filament/GetFilament" % company) or {}).get("filament") or {}
    done = []
    for sp in (fil.values() if isinstance(fil, dict) else fil):
        if uid and clean_uid(sp.get("nfcId")) == uid:
            web.req("POST", "/%s/filament/AssignNfc" % company + _q({"fid": sp["id"]}), {"nfc_id": SP_NO_TAG})
            done.append(str(sp.get("uid") or sp["id"]))
    return ("SimplyPrint: tag taken off spool %s (the spool is kept)" % ", ".join(done)) if done         else "SimplyPrint: no spool had this tag"


def spoolman_unlink(web, uid):
    uid = clean_uid(uid)
    done = []
    for sp in web.req("GET", "/api/v1/spool" + _q({"allow_archived": "false"})) or []:
        if uid and uid in spool_uids(sp):
            web.req("PATCH", "/api/v1/spool/%d" % sp["id"], {"extra": card_uids_extra(sp, drop=uid)})
            done.append("#%d" % sp["id"])
    return ("Spoolman: tag taken off spool %s (the spool is kept)" % ", ".join(done)) if done         else "Spoolman: no spool had this tag"


def spoolman_wipe(web, uid):
    """Auto wipe: the spool carrying this tag leaves Spoolman - deleted if it was never printed from
    (even one the printer's Bridge added, which Spool Tags never 'made'), otherwise kept for its
    history with the tag and the head taken off it."""
    uid = clean_uid(uid)
    out = []
    for sp in web.req("GET", "/api/v1/spool" + _q({"allow_archived": "true"})) or []:
        if not uid or uid not in spool_uids(sp):
            continue
        if not sp.get("first_used") and not (float(sp.get("used_weight") or 0) > 0):
            web.req("DELETE", "/api/v1/spool/%d" % sp["id"])
            out.append("spool #%d deleted" % sp["id"])
        else:
            web.req("PATCH", "/api/v1/spool/%d" % sp["id"], {"extra": card_uids_extra(sp, drop=uid), "location": ""})
            out.append("spool #%d kept (it has been printed from) - tag and head taken off" % sp["id"])
    return ("Spoolman: " + "; ".join(out)) if out else "Spoolman: no spool had this tag"


MAX_MADE = 200


def note_made(prefs, target, uid, text):
    """Remember a spool Spool Tags itself made for this tag (not one the printer's Bridge added), so a
    tag written on the wrong spool can take it away again. text is send_one's line."""
    uid = clean_uid(uid)
    m = re.match(r"Spoolman spool #(\d+)", text or "") if target == "spoolman" else re.match(r"SimplyPrint spool ([0-9A-Za-z]+)", text or "")
    if not uid or not m or "the one the printer added" in (text or ""):
        return
    made = prefs.setdefault("made", {})
    made.setdefault(uid, {})[target] = m.group(1)
    made[uid]["n"] = max([0] + [v.get("n", 0) for v in made.values()]) + 1
    for k in sorted(made, key=lambda k: made[k].get("n", 0))[:max(0, len(made) - MAX_MADE)]:
        del made[k]


def spoolman_remove(web, uid, sid):
    """Delete the Spoolman spool Spool Tags made for this tag - only if it still carries the tag."""
    uid = clean_uid(uid)
    for sp in web.req("GET", "/api/v1/spool" + _q({"allow_archived": "true"})) or []:
        if str(sp.get("id")) == str(sid) and uid in spool_uids(sp) and sp.get("first_used"):
            return "Spoolman: spool #%d has been printed from, so it was kept" % sp["id"]
        if str(sp.get("id")) == str(sid) and uid in spool_uids(sp):
            web.req("DELETE", "/api/v1/spool/%d" % sp["id"])
            return "Spoolman: spool #%d deleted" % sp["id"]
        if str(sp.get("id")) == str(sid):
            return "Spoolman: spool #%s no longer has this tag, so it was left alone" % sid
    return "Spoolman: spool #%s isn't in Spoolman any more" % sid


def simplyprint_remove(web, company, uid, code):
    """Delete the SimplyPrint spool Spool Tags made for this tag - only if it still carries the tag."""
    company = re.sub(r"[^0-9]", "", str(company or ""))
    uid = clean_uid(uid)
    sp = _sp_spool(web, company, code)
    if not sp:
        return "SimplyPrint: spool %s isn't in SimplyPrint any more" % code
    if clean_uid(sp.get("nfcId")) != uid:
        return "SimplyPrint: spool %s no longer has this tag, so it was left alone" % code
    r = web.req("GET", "/%s/filament/Delete" % company + _q({"fid": sp["id"]})) or {}
    if not r.get("status"):
        raise RuntimeError(r.get("message") or "SimplyPrint didn't delete spool %s" % code)
    return "SimplyPrint: spool %s deleted" % code


def remove_one(prefs, target, uid):
    """Wrong spool: delete the spool Spool Tags made for this tag here, and take the tag off any other."""
    st = sync_settings(prefs)
    sid = ((prefs.get("made") or {}).get(clean_uid(uid)) or {}).get(target)
    try:
        if target == "spoolman":
            web = Web(st.get("spoolman_url") or SPOOLMAN_DEFAULT)
            said = [spoolman_remove(web, uid, sid)] if sid else []
            rest = spoolman_unlink(web, uid)
        else:
            web = Web(SIMPLYPRINT_API, {"X-API-KEY": st.get("sp_key", "")})
            said = [simplyprint_remove(web, st.get("sp_company"), uid, sid)] if sid else []
            rest = simplyprint_unlink(web, st.get("sp_company"), uid)
        if not rest.endswith("no spool had this tag") or not said:
            said.append(rest)
        if sid:
            (prefs.get("made") or {}).get(clean_uid(uid), {}).pop(target, None)
        return True, "; ".join(said)
    except NeedsPermission as e:
        return False, "OrcaSlicer asked whether Spool Tags may connect to %s - click Yes, then clear again" % e
    except Exception as e:
        log("removing in %s failed: %s" % (target, e))
        return False, str(e) or e.__class__.__name__


def unlink_one(prefs, target, uid):
    st = sync_settings(prefs)
    try:
        if target == "spoolman":
            return True, spoolman_unlink(Web(st.get("spoolman_url") or SPOOLMAN_DEFAULT), uid)
        web = Web(SIMPLYPRINT_API, {"X-API-KEY": st.get("sp_key", "")})
        return True, simplyprint_unlink(web, st.get("sp_company"), uid)
    except NeedsPermission as e:
        return False, "OrcaSlicer asked whether Spool Tags may connect to %s - click Yes, then clear again" % e
    except Exception as e:
        log("unlink in %s failed: %s" % (target, e))
        return False, str(e) or e.__class__.__name__


def wipe_one(prefs, target, uid):
    """Auto wipe's clean-up: Spoolman as spoolman_wipe; SimplyPrint as a wrong-spool delete."""
    if target != "spoolman":
        return remove_one(prefs, target, uid)
    try:
        return True, spoolman_wipe(Web(sync_settings(prefs).get("spoolman_url") or SPOOLMAN_DEFAULT), uid)
    except NeedsPermission as e:
        return False, "OrcaSlicer asked whether Spool Tags may connect to %s - click Yes, then clear again" % e
    except Exception as e:
        log("wiping in %s failed: %s" % (target, e))
        return False, str(e) or e.__class__.__name__


def mark_clearing(prefs, host, head, unlink, old_done=True):
    """A clear was just sent to this head. When it finishes, unlink the tag if asked. Like mark_armed,
    a finished job still showing from before waits until the printer shows the new one."""
    prefs.setdefault("clearing", {})["%s|%d" % (host, int(head))] = {
        "unlink": unlink if unlink in ("delete", "wipe") else bool(unlink), "st": "sent" if old_done else "seen"}


def colon_uid(uid):
    """'04D3A1E1330289' -> '04:D3:A1:E1:33:02:89', the form SimplyPrint's own NFC tool saves."""
    uid = clean_uid(uid)
    return ":".join(uid[i:i + 2] for i in range(0, len(uid), 2))


def _sp_spool(web, company, code):
    """The SimplyPrint spool with this 4-letter code, from the account's list (it carries the number)."""
    fil = (web.req("GET", "/%s/filament/GetFilament" % company) or {}).get("filament") or {}
    for sp in (fil.values() if isinstance(fil, dict) else fil):
        if str(sp.get("uid")) == str(code):
            return sp
    return None


def simplyprint_send(web, company, spool, uid, size=0):
    """Make the spool in SimplyPrint, then link the tag to it so the printer plugin can assign it
    when the tag is read. The link step isn't in SimplyPrint's API docs, so it is checked by reading
    the spool back and the feed says plainly if it didn't take."""
    company = re.sub(r"[^0-9]", "", str(company or ""))
    if not company:
        raise ValueError("no SimplyPrint company ID")
    types = (web.req("GET", "/%s/filament/type/Get" % company) or {}).get("data") or []
    body = simplyprint_body(spool, uid, simplyprint_type(types, spool), size)
    # The U1's SimplyPrint plugin links a tag it doesn't know to a spool by itself, a few seconds after
    # the read. If it got there first, fill that one in (Create with fid updates it in place, tested on
    # the real account 2026-12-10) - making another would leave two spools for one roll.
    fil = (web.req("GET", "/%s/filament/GetFilament" % company) or {}).get("filament") or {}
    have = next((sp for sp in (fil.values() if isinstance(fil, dict) else fil)
                 if clean_uid(sp.get("nfcId")) == clean_uid(uid) and not sp.get("deleted")), None)
    if have is not None:
        r = web.req("POST", "/%s/filament/Create" % company + _q({"fid": have["id"]}), body) or {}
        if not r.get("status"):
            raise RuntimeError(r.get("message") or "SimplyPrint didn't take the update")
        return "SimplyPrint spool %s - the one the printer added from the tag, filled in" % (have.get("uid") or have["id"])
    r = web.req("POST", "/%s/filament/Create" % company, body) or {}
    if not r.get("status"):
        raise RuntimeError(r.get("message") or "SimplyPrint didn't make the spool")
    sid = str((r.get("filament_ids") or [""])[0])    # the spool's 4-letter code ("0T0S")
    uid = clean_uid(uid)
    linked = False
    try:
        # AssignNfc wants the spool's NUMBER: given the code it says "Filament doesn't exist" (2026-12-10)
        fid = (_sp_spool(web, company, sid) or {}).get("id")
        if not fid:
            raise RuntimeError("can't find the new spool %s" % sid)
        web.req("POST", "/%s/filament/AssignNfc" % company + _q({"fid": fid}), {"nfc_id": colon_uid(uid)})
        linked = clean_uid((_sp_spool(web, company, sid) or {}).get("nfcId")) == uid
    except (RuntimeError, ValueError) as e:
        log("SimplyPrint tag link: %s" % e)
    return "SimplyPrint spool %s%s" % (sid, ", tag linked" if linked else
                                       " - tag NOT linked: link it to this spool in SimplyPrint's NFC tool")


WHERE_EVERY_S = 60     # Spoolman's and SimplyPrint's spool lists are fetched at most this often
_where = {"at": 0.0, "key": None, "lists": {}}


def _where_lists(prefs, now=None):
    """Spoolman's and SimplyPrint's spools, for the places switched on: {"spoolman": [...], ...}.
    A place that couldn't be asked is left out, so nothing is claimed about it."""
    now = time.time() if now is None else now
    targets = send_targets(prefs)
    st = sync_settings(prefs)
    key = (tuple(targets), st.get("spoolman_url"), st.get("sp_company"))
    if _where["key"] == key and now - _where["at"] < WHERE_EVERY_S:
        return _where["lists"]
    lists = {}
    for t in targets:
        try:
            if t == "spoolman":
                web = Web(st.get("spoolman_url") or SPOOLMAN_DEFAULT)
                lists[t] = web.req("GET", "/api/v1/spool" + _q({"allow_archived": "false"})) or []
            else:
                company = re.sub(r"[^0-9]", "", str(st.get("sp_company") or ""))
                fil = (Web(SIMPLYPRINT_API, {"X-API-KEY": st.get("sp_key", "")}).req(
                    "GET", "/%s/filament/GetFilament" % company) or {}).get("filament") or {}
                lists[t] = list(fil.values()) if isinstance(fil, dict) else list(fil)
        except Exception as e:
            log("couldn't ask %s where tags are: %s" % (t, e))
    _where.update(at=now, key=key, lists=lists)
    return lists


def where_is(lists, uid):
    """Which spool each place has this tag on: {"spoolman": "#4" or "", "simplyprint": "SX24" or ""},
    only for the places in lists."""
    uid = clean_uid(uid)
    out = {}
    if "spoolman" in lists:
        out["spoolman"] = next(("#%d" % sp["id"] for sp in lists["spoolman"] if uid in spool_uids(sp)), "")
    if "simplyprint" in lists:
        out["simplyprint"] = next((str(sp.get("uid") or sp.get("id")) for sp in lists["simplyprint"]
                                   if clean_uid(sp.get("nfcId")) == uid), "")
    return out


def add_where(prefs, view):
    """Each head showing a tag with something on it gets "where": the spool it's on in Spoolman and
    SimplyPrint, checked against them (the Bridge adds spools to Spoolman by itself, so Spool Tags'
    own record of what it sent isn't the whole story)."""
    uids = {}
    for h in view.get("heads", []):
        lk = h.get("looked") or {}
        uid = lk.get("uid") if lk.get("state") == "tag" and not lk.get("blank") else (h.get("tag") if h.get("loaded") else "")
        if uid:
            uids[h["head"]] = uid
    targets = send_targets(prefs)
    for h in view.get("heads", []):      # spools Spool Tags made for this tag, in places still switched on
        m = (prefs.get("made") or {}).get(clean_uid(uids.get(h["head"], ""))) or {}
        mine = {t: m[t] for t in targets if m.get(t)}
        if mine:
            h["made"] = mine
    if not uids or not targets:
        return
    lists = _where_lists(prefs)
    for h in view["heads"]:
        if h["head"] in uids and lists:
            h["where"] = where_is(lists, uids[h["head"]])


def sync_settings(prefs):
    return prefs.setdefault("send", {"spoolman": False, "spoolman_url": SPOOLMAN_DEFAULT, "locations": {},
                                     "simplyprint": False, "sp_company": "", "sp_key": ""})


def settings_view(prefs, host):
    """What the page may see: never the API key itself."""
    st = sync_settings(prefs)
    return {"spoolman": bool(st.get("spoolman")), "spoolman_url": st.get("spoolman_url") or SPOOLMAN_DEFAULT,
            "location": (st.get("locations") or {}).get(host, ""), "simplyprint": bool(st.get("simplyprint")),
            "sp_company": st.get("sp_company", ""), "sp_key_set": bool(st.get("sp_key")),
            "notes_closed": [n for n in (prefs.get("notes_closed") or []) if n in NOTES]}


# The printer-side half of Send to. Spool Tags adds the spool from this PC either way; the Bridge on
# each U1 is what picks the spool up when its tag is read (Spoolman: tracks what's used; SimplyPrint:
# puts it on the right head). Both show up as Moonraker components, so Spool Tags can tell which is on.
SIMPLYPRINT_BRIDGE_URL = "https://layerlab.store/pages/spool-tags"
BRIDGE_EVERY_S = 60        # each U1 is asked at most this often
BRIDGE_TEXT = {
    ("spoolman", "ok"): "\u2713 Spoolman Bridge is on this U1 and connected to Spoolman.",
    ("spoolman", "on"): "\u2713 Spoolman Bridge is on this U1.",
    ("spoolman", "offline"): "Spoolman Bridge is on this U1, but it can't reach Spoolman right now. Check Spoolman "
                             "is running and the Bridge has its address (the one other computers use, not localhost).",
    ("spoolman", "missing"): "Spoolman Bridge isn't on this U1. Spools still go into Spoolman, but the printer won't "
                             "pick them up or track what's used. Install Spoolman Bridge with the Bespok3d app.",
    ("spoolman", "unknown"): "For live tracking, install Spoolman Bridge on each U1 with the Bespok3d app.",
    ("simplyprint", "ok"): "\u2713 SimplyPrint Bridge is on this U1.",
    ("simplyprint", "old"): "SimplyPrint is switched on on this U1, but not SimplyPrint Bridge, so spools won't be "
                            "put on a head by themselves. Install SimplyPrint Bridge.",
    ("simplyprint", "missing"): "SimplyPrint Bridge isn't on this U1. Spools still go into SimplyPrint, but the printer "
                                "isn't linked to it, so nothing is put on a head. Install SimplyPrint Bridge.",
    ("simplyprint", "unknown"): "To have spools put on the right head, install SimplyPrint Bridge on each U1.",
}


def bridge_states(components, spoolman_status=None):
    """What each Bridge is doing on a U1, from Moonraker's component list (/server/info) and, if the
    Spoolman one is there, /server/spoolman/status. components None: the U1 couldn't be asked."""
    if components is None:
        return {"spoolman": "unknown", "simplyprint": "unknown"}
    comps = set(components)
    if "spoolman" not in comps:
        sm = "missing"
    elif not isinstance(spoolman_status, dict):
        sm = "on"
    else:
        sm = "ok" if spoolman_status.get("spoolman_connected") else "offline"
    if "simplyprint" not in comps:
        sp = "missing"
    else:
        sp = "ok" if "simplyprint_spools" in comps else "old"     # stock connector on, no spool assign
    return {"spoolman": sm, "simplyprint": sp}


def bridge_notes(states):
    """For the page: each place's note, {"state", "text", "good", "get"}. "get" names the button: the
    Bespok3d app has Spoolman Bridge; SimplyPrint Bridge comes from LayerLab's page for now."""
    out = {}
    for t in ("spoolman", "simplyprint"):
        state = states.get(t, "unknown")
        out[t] = {"state": state, "text": BRIDGE_TEXT[(t, state)], "good": state in ("ok", "on"),
                  "get": t == "simplyprint" and state in ("missing", "old", "unknown")}
    return out


NOTES = tuple("%s:%s" % k for k in BRIDGE_TEXT)   # notes in Send to that can be closed, one per place and state


def apply_settings(prefs, host, new):
    st = sync_settings(prefs)
    st["spoolman"] = bool(new.get("spoolman"))
    url = str(new.get("spoolman_url") or "").strip() or SPOOLMAN_DEFAULT
    Web(url)  # raises ValueError for an address it can't read
    st["spoolman_url"] = url
    st.setdefault("locations", {})[host] = re.sub(r"\s+", " ", str(new.get("location") or "")).strip()[:40]
    st["simplyprint"] = bool(new.get("simplyprint"))
    st["sp_company"] = re.sub(r"[^0-9]", "", str(new.get("sp_company") or ""))
    if new.get("sp_key"):
        st["sp_key"] = str(new["sp_key"]).strip()
    if new.get("sp_forget"):
        st["sp_key"] = ""
    if st["spoolman"] and st["simplyprint"]:
        raise ValueError("Pick one: Spoolman or SimplyPrint, not both")
    if st["simplyprint"] and not (st["sp_company"] and st["sp_key"]):
        raise ValueError("SimplyPrint needs your company ID and an API key")
    return st


def location_for(prefs, host, head):
    name = (sync_settings(prefs).get("locations") or {}).get(host, "")
    return ("%s head %d" % (name, head)) if name else ""


def send_targets(prefs):
    st = sync_settings(prefs)
    out = []
    if st.get("spoolman"):
        out.append("spoolman")
    if st.get("simplyprint") and st.get("sp_company") and st.get("sp_key"):
        out.append("simplyprint")
    return out


def send_one(prefs, target, rec):
    """Send one written tag to one place. Returns (ok, text)."""
    st = sync_settings(prefs)
    try:
        if target == "spoolman":
            return True, spoolman_send(Web(st.get("spoolman_url") or SPOOLMAN_DEFAULT), rec["spool"], rec["uid"],
                                       rec.get("location", ""), rec.get("empty_g", 0), rec.get("size", 0))
        web = Web(SIMPLYPRINT_API, {"X-API-KEY": st.get("sp_key", "")})
        return True, simplyprint_send(web, st.get("sp_company"), rec["spool"], rec["uid"], rec.get("size", 0))
    except NeedsPermission as e:
        return False, "OrcaSlicer asked whether Spool Tags may connect to %s - click Yes, then Retry" % e
    except Exception as e:
        log("send to %s failed: %s" % (target, e))
        return False, str(e) or e.__class__.__name__


def sync_written(prefs, view, host):
    """Send every newly written tag in view to the places switched on. A tag is sent once (its
    result is kept, keyed by UID and what's on it); a failure waits for Retry. Returns True if
    prefs changed."""
    targets = send_targets(prefs)
    sent = prefs.setdefault("sent", {})
    changed = False
    for h in view.get("heads", []):
        j = h.get("job") or {}
        hk = "%s|%d" % (host, h["head"])
        if j.get("clear"):
            c = (prefs.get("clearing") or {}).get(hk)
            if c and c["st"] == "sent" and j.get("state") != "done":
                c["st"] = "seen"
                changed = True
            elif c and c["st"] == "seen" and j.get("state") == "done":
                del prefs["clearing"][hk]
                rec = {"uid": clean_uid(j.get("uid")), "unlink": c["unlink"], "results": {}}
                if c["unlink"] and rec["uid"]:
                    for t in targets:
                        rec["results"][t] = list({"delete": remove_one, "wipe": wipe_one}.get(c["unlink"], unlink_one)(prefs, t, rec["uid"]))
                prefs.setdefault("cleared", {})[hk] = rec
                changed = True
            if j.get("state") == "done" and (prefs.get("cleared") or {}).get(hk):
                h["cleared"] = prefs["cleared"][hk]
            continue
        armed = prefs.get("armed") or {}
        if armed.get(hk) == "sent" and j and j.get("state") != "done":
            armed[hk] = "seen"      # the printer has taken the new write
            changed = True
        if j.get("state") != "done" or not j.get("uid") or not j.get("spool"):
            continue
        key = tag_key(j["uid"], j["spool"])
        rewrite = (prefs.get("armed") or {}).get("%s|%d" % (host, h["head"]))
        if rewrite == "seen":       # written again from the window, and the printer has done it: send again
            del prefs["armed"]["%s|%d" % (host, h["head"])]
            sent.pop(key, None)
            changed = True
        elif rewrite:               # still the old finished job: wait for the new one
            continue
        rec = sent.get(key)
        if rec is None:
            if not targets:
                continue
            rec = sent[key] = {"uid": clean_uid(j["uid"]), "spool": j["spool"], "head": h["head"],
                               "location": location_for(prefs, host, h["head"]), "results": {}, "n": len(sent),
                               "empty_g": (prefs.get("empty") or {}).get("%s|%d" % (host, h["head"]), 0),
                               "size": (prefs.get("size") or {}).get("%s|%d" % (host, h["head"]), 0)}
            for t in targets:
                rec["results"][t] = list(send_one(prefs, t, rec))
                if rec["results"][t][0]:
                    note_made(prefs, t, rec["uid"], rec["results"][t][1])
            changed = True
        h["sent"] = {"key": key, "results": rec["results"]}
    if len(sent) > MAX_SENT:
        for k in sorted(sent, key=lambda k: sent[k].get("n", 0))[:len(sent) - MAX_SENT]:
            del sent[k]
        changed = True
    return changed


def mark_armed(prefs, host, head, old_done=True):
    """A write was just sent to this head: when it finishes, send it again even if it's the same
    tag with the same spool (the old one may have been deleted in SimplyPrint or Spoolman).
    old_done: the head was still showing a finished job, so wait until the printer shows the new one
    before taking 'done' as this write's."""
    prefs.setdefault("armed", {})["%s|%d" % (host, int(head))] = "sent" if old_done else "seen"


def done_heads(status):
    """Heads (1-4) whose last write job is showing as finished."""
    jobs = (writer(status) or {}).get("jobs") or []
    return {i + 1 for i, j in enumerate(jobs) if j and j.get("state") == "done"}


def retry_sends(prefs, key):
    rec = (prefs.get("sent") or {}).get(key)
    if not rec:
        raise ValueError("that tag isn't in the list any more")
    for t in send_targets(prefs):
        r = rec["results"].get(t)
        if not r or not r[0]:
            rec["results"][t] = list(send_one(prefs, t, rec))


def test_target(prefs, target):
    st = sync_settings(prefs)
    if target == "spoolman":
        info = Web(st.get("spoolman_url") or SPOOLMAN_DEFAULT).req("GET", "/api/v1/info") or {}
        return "Spoolman %s is there" % info.get("version", "")
    if not (st.get("sp_company") and st.get("sp_key")):
        raise ValueError("SimplyPrint needs your company ID and an API key")
    r = Web(SIMPLYPRINT_API, {"X-API-KEY": st["sp_key"]}).req(
        "GET", "/%s/filament/GetFilament" % st["sp_company"]) or {}
    if not r.get("status"):
        raise RuntimeError(r.get("message") or "SimplyPrint said no")
    return "SimplyPrint answered: %d spools in your account" % len(r.get("filament") or {})



# ---- OrcaSlicer: presets and printers ----------------------------------------------------------
def _presets(collection):
    for i in range(collection.size()):
        yield collection.preset(i)


def _flag(p, name):
    try:
        v = getattr(p, name)
        return bool(v() if callable(v) else v)
    except Exception:
        return True


def project_slots():
    """The OrcaSlicer project's filament in each slot (slot 1 = head 1): [{"preset", "colour"}]."""
    bundle = orca.host.preset_bundle()
    names = [first(n) for n in (bundle.full_config_value("filament_settings_id") or [])]
    try:
        colours = [clean_colour(c) for c in (bundle.full_config_value("filament_colour") or [])]
    except Exception:
        colours = []
    return [{"preset": n, "colour": colours[i] if i < len(colours) else ""} for i, n in enumerate(names)]


# ---- One-tap tagging: a blank tag seen on a head gets a best-guess spool to write ------------------
def _same(a, b):
    """The same brand: case doesn't matter, and no brand is "Generic"."""
    def norm(x):
        x = str(x or "").strip().lower()
        return "" if x == "generic" else x
    return norm(a) == norm(b)


def _saved_match(spools, brand, ftype, subtype, colour):
    """A saved spool of this brand and material (and colour, finish if they say), best match first."""
    hits = [s for s in spools if _same(s.get("brand"), brand) and str(s.get("type") or "").upper() == str(ftype or "").upper()]
    def score(s):
        return ((clean_colour(s.get("colour")) == clean_colour(colour)) * 2 +
                (str(s.get("subtype") or "").lower() == str(subtype or "").lower()))
    hits.sort(key=score, reverse=True)
    return hits[0] if hits and (score(hits[0]) >= 2 or not colour) else None


def _to_write(base, colour=None, name=""):
    colour = clean_colour(colour) or clean_colour(base.get("colour")) or "FFFFFF"
    cost_kg = to_money(base.get("cost_kg"))
    return {"brand": base.get("brand") or "", "type": str(base.get("type") or "").upper(),
            "subtype": base.get("subtype") or "", "colour": colour, "temp": to_int(base.get("temp")),
            "bed": to_int(base.get("bed")), "weight": 1000, "size": 1000, "empty_g": to_int(base.get("empty_g")),
            "cost": cost_kg, "td": to_td(base.get("td")), "preset": name}


SMART_RULES = ("printer", "project", "last")   # in the order they're tried


def smart_prefs(prefs):
    """Smart tag: on/off and which guesses it may use. On, with every rule, until changed."""
    s = prefs.get("smart") if isinstance(prefs.get("smart"), dict) else {}
    rules = s.get("rules") if isinstance(s.get("rules"), list) else list(SMART_RULES)
    return {"on": s.get("on", True) is not False, "rules": [r for r in SMART_RULES if r in rules],
            "auto": s.get("auto") is True,
            # Auto wipe: a tag with a spool on it is cleared and its spool unassigned. Never with Auto,
            # which would write straight back over every tag it clears.
            "wipe": s.get("wipe") is True and s.get("auto") is not True}


def guess_spool(head, slot, last_name, spools, filaments, rules=SMART_RULES):
    """What to write on a blank tag on this head, and why: {"spool": ..., "why": ...} or None.
    1. what the printer says is loaded there  2. the Orca project's filament in that slot
    3. the spool last tagged on this head. A matching saved spool is used, for its temperatures,
    price and empty weight. A full 1 kg spool unless changed."""
    spools = spools or []
    if "printer" in rules and head.get("loaded") and head.get("type"):
        s = _saved_match(spools, head.get("brand"), head["type"], head.get("subtype"), head.get("colour"))
        base = s or {"brand": head.get("brand"), "type": head["type"], "subtype": head.get("subtype")}
        return {"spool": _to_write(base, head.get("colour"), s["name"] if s else ""),
                "why": "what the printer says is loaded"}
    if "project" in rules and slot and slot.get("preset"):
        f = next((x for x in filaments or [] if x.get("name") == slot["preset"]), None)
        if f:
            s = _saved_match(spools, f.get("brand"), f.get("type"), f.get("subtype"), slot.get("colour") or f.get("colour"))
            return {"spool": _to_write(s or f, slot.get("colour") or f.get("colour"), s["name"] if s else ""),
                    "why": "your OrcaSlicer project's filament %d" % head["head"]}
    s = next((x for x in spools if last_name and x.get("name") == last_name), None)
    if "last" in rules and s:
        return {"spool": _to_write(s, None, s["name"]), "why": "the last spool you tagged on this head"}
    return None


def hide_gone(view, done_at, now=None):
    """The printer keeps a head's last write/clear job until the next one. Once a scan made AFTER the
    job was first seen finished finds no tag on that head (the spool was taken away), or a different
    tag (another spool was put on), stop showing
    that job and its Spoolman/SimplyPrint line. done_at: {key: when first seen finished}, kept by the
    window between reads."""
    now = time.time() if now is None else now
    first = "_opened" not in done_at         # the window's first read: any job already there is from before
    done_at["_opened"] = True
    live = {"_opened"}
    for h in view.get("heads", []):
        j = h.get("job") or {}
        # a refused write ("already holds a spool") also goes once its tag is gone: it stuck on Left head 1
        # after the tag came off (2026-12-14). Not on "nothing loaded": tags are written held beside the printer
        if j.get("state") != "done" and not is_used_tag(j):
            continue
        key = "%s|%s|%s" % (h["head"], clean_uid(j.get("uid")), "c" if j.get("clear") else "w")
        live.add(key)
        seen = done_at.setdefault(key, now)
        lk = h.get("looked") or {}
        if seen is None:             # hidden once already: the same spool put back is not a new write
            h["job"] = None
            for k in ("sent", "cleared", "used_tag"):
                h.pop(k, None)
            continue
        other = (lk.get("state") in ("tag", "other") and bool(clean_uid(j.get("uid")))   # a refused write has no uid:
                 and clean_uid(lk.get("uid")) != clean_uid(j.get("uid")))           # only "no tag" clears it
        if first and (other or lk.get("state") == "none"):   # opened on a head whose tag changed since: old news
            seen = float("-inf")
        if (lk.get("state") == "none" or other) and isinstance(lk.get("age"), (int, float)) and now - lk["age"] > seen:
            done_at[key] = None
            h["job"] = None
            for k in ("sent", "cleared", "used_tag"):
                h.pop(k, None)
    for k in [k for k in done_at if k not in live]:
        del done_at[k]


def add_guesses(view, slots, last, spools, filaments, smart=None):
    smart = smart or {"on": True, "rules": list(SMART_RULES)}
    if not smart["on"] or not smart["rules"] or view.get("state") in ("printing", "paused"):
        return                       # and never while printing: Auto would write the moment it's offered
    for h in view.get("heads", []):
        lk = h.get("looked") or {}
        if lk.get("state") == "tag" and lk.get("blank") and not (h.get("job") or {}).get("armed"):
            i = h["head"] - 1
            h["guess"] = guess_spool(h, slots[i] if i < len(slots or []) else None,
                                     (last or {}).get(str(h["head"])), spools, filaments, smart["rules"])


# ---- Sync to project: each head's spool -> a filament preset in that slot -----------
def spool_kind_key(h):
    """The kind of spool a chosen preset is remembered for: brand, material and finish (any colour)."""
    norm = lambda x: re.sub(r"\s+", " ", str(x or "").strip().lower())
    brand, sub = norm(h.get("brand")), norm(h.get("subtype"))
    return "|".join(("" if brand == "generic" else brand, norm(h.get("type")), "" if sub == "basic" else sub))


def match_presets(h, filaments, current="", remembered=""):
    """The filament presets that could go in this head's slot, best first, and the one to suggest:
    {"options": [names], "pick": name or "", "why": text}. Only presets of the same material are
    offered. One is suggested only when the brand and finish fit too, or it was chosen before."""
    ftype = str(h.get("type") or "").strip().upper()
    sub = spool_kind_key(h).split("|")[2]
    squash = lambda x: re.sub(r"[^a-z0-9+]", "", str(x or "").lower())
    same = [f for f in filaments if ftype and str(f.get("type") or "").upper() == ftype]

    def fits(f):
        if not _same(f.get("brand"), h.get("brand")):
            return False
        return squash(sub) in squash(f.get("name")) if sub else not f.get("subtype")

    def score(f):
        return (f["name"] == remembered, fits(f), f["name"] == current, _same(f.get("brand"), h.get("brand")), bool(f.get("user")))
    same.sort(key=score, reverse=True)          # a stable sort: otherwise in the order they came
    options = [f["name"] for f in same]
    if not options:
        return {"options": [], "pick": "", "why": "no %s preset for this printer" % (ftype or "matching")}
    if options[0] == remembered:
        return {"options": options, "pick": remembered, "why": "what you chose last time"}
    good = [f["name"] for f in same if fits(f)]
    if not good:
        return {"options": options, "pick": "", "why": "no preset matches this brand and finish - pick one"}
    if good[0] == current:
        return {"options": options, "pick": current, "why": "already in this slot"}
    if len(good) > 1:                           # his "Main" and "Blind stopper" both fit: asked once, then remembered
        return {"options": options, "pick": "", "why": "%d presets fit - pick one, and it's remembered" % len(good)}
    return {"options": options, "pick": good[0], "why": "matches the spool"}


def project_rows(view, slots, filaments, chosen):
    """One row for each loaded head: what's on it, what its slot has now, and what could go there."""
    rows = []
    for h in view.get("heads", []):
        if not h.get("loaded") or not h.get("type"):
            continue
        i = h["head"] - 1
        row = {"head": h["head"], "colour": h.get("colour") or "",
               "spool": " ".join(x for x in (h.get("brand") or "Generic", h.get("subtype"), h.get("type")) if x)}
        if i >= len(slots):
            rows.append(dict(row, slot=False, now="", options=[], pick="",
                             why="your project has no filament %d - add it in OrcaSlicer first" % h["head"]))
            continue
        now = slots[i].get("preset") or ""
        rows.append(dict(row, slot=True, now=now, slot_colour=slots[i].get("colour") or "", **match_presets(h, filaments, now, chosen.get(spool_kind_key(h)) or "")))
    return rows


def set_slot_preset(slot, name):
    """Put a filament preset in one slot of the project, as picking it in OrcaSlicer's list does."""
    editor = getattr(getattr(orca.host, "preset", None), "filament", None)
    if not hasattr(editor, "begin_update"):
        raise RuntimeError("this OrcaSlicer can't do it - update to 2.5.1 or later")
    edited = orca.host.preset_bundle().filaments.get_edited_preset()
    if edited.name != name and bool(edited.is_dirty):
        # switching would open OrcaSlicer's own "unsaved changes" box from inside this tab
        raise RuntimeError('"%s" has unsaved changes - save or discard them in OrcaSlicer, then try again' % edited.name)
    editor.begin_update(slot, name)      # picks it for the slot; no setting is staged, so nothing is edited


def orca_filaments():
    """[entry] for every visible filament preset, the project's own ones first."""
    bundle = orca.host.preset_bundle()
    coll = getattr(bundle, "filaments", None)
    out, seen, several = [], set(), []
    try:
        current = [first(n) for n in (bundle.full_config_value("filament_settings_id") or [])]
    except Exception:
        current = []
    if coll is not None:
        for p in _presets(coll):
            if not _flag(p, "is_visible") or not _flag(p, "is_compatible"):
                continue
            e = preset_entry(p.name, p.config_value, _flag(p, "is_user"))
            if e and e["user"] and len(several) < 3:
                try:
                    raw = str(p.config_value("filament_cost") or "")
                except Exception:
                    raw = ""
                if "," in raw or ";" in raw:
                    several.append("%s: filament_cost %r -> %s" % (p.name, raw, e["cost_kg"]))
            if e and e["name"] not in seen:
                seen.add(e["name"])
                e["project"] = e["name"] in current
                out.append(e)
    for line in several:          # presets with a value per extruder variant: the first is used
        log("preset with several values - " + line)
    out.sort(key=lambda e: (not e.get("project"), not e["user"], e["name"].lower()))
    return out


def orca_printers():
    """[{name, host}] for each U1 printer preset with an address, the selected one first."""
    found, seen = [], set()
    try:
        bundle = orca.host.preset_bundle()
        selected = first(bundle.full_config_value("printer_settings_id"))
        for p in _presets(bundle.printers):
            host = first(p.config_value("print_host"))
            text = (p.name + " " + first(p.config_value("inherits"))).upper()
            if host and "U1" in text and host not in seen:
                seen.add(host)
                found.append({"name": p.name, "host": host, "selected": p.name == selected})
    except Exception as e:
        log("couldn't read the printer presets (%s)" % e)
    found.sort(key=lambda p: not p["selected"])
    return found


def load_prefs():
    try:
        with open(_data_path(PREFS_NAME), "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_prefs(prefs):
    try:
        with open(_data_path(PREFS_NAME), "w", encoding="utf-8") as f:
            json.dump(prefs, f, indent=2)
    except OSError as e:
        log("couldn't save choices (%s)" % e)


# ---- the window --------------------------------------------------------------------------------
class SpoolTagsWindow:
    """Answers the page. on_message runs on OrcaSlicer's UI thread, where the add-on reaches the
    printer (as Set & Send does): the calls are short and on the local network."""

    def __init__(self, printers, filaments, prefs, slots=None):
        self.printers, self.filaments, self.prefs = printers, filaments, prefs
        self.slots = slots or []
        self._done_at = {}       # per printer: when each finished job was first seen (hide_gone)
        self._bridges = {}       # per printer: (when asked, bridge_states)
        self._look_after = 0.0   # no looks before this: the last one got no answer
        self.load_filaments = lambda: orca_filaments()   # swapped in tests
        self.load_slots = lambda: _slots()
        self.set_slot = lambda slot, name: set_slot_preset(slot, name)
        self.window = None
        self.printer = None
        host = prefs.get("host")
        if not any(p["host"] == host for p in printers):
            host = printers[0]["host"] if printers else ""
        self.host = host

    def _printer(self):
        if self.printer is None or self.printer.candidates[0] != Printer(self.host).candidates[0]:
            self.printer = Printer(self.host)
        return self.printer

    def read(self):
        if not self.host:
            return {"error": "No U1 printer with an IP address in OrcaSlicer. Set your U1's address in its "
                             "printer connection settings (the Wi-Fi icon next to the printer name)."}
        try:
            view = heads_view(self._printer().status())
        except NeedsPermission:
            return {"error": "OrcaSlicer is asking whether Spool Tags may connect to %s. Click Yes, then "
                             "Refresh." % self.host, "permission": True}
        except Exception as e:
            return {"error": "Couldn't reach the U1 at %s: %s" % (self.host, e)}
        if not view["plugin"]:
            view["error"] = NO_WRITER
        elif sync_written(self.prefs, view, self.host):
            save_prefs(self.prefs)
        hide_gone(view, self._done_at.setdefault(self.host, {}))
        view["send"] = settings_view(self.prefs, self.host)
        view["send"]["bridges"] = bridge_notes(self.bridges())
        add_where(self.prefs, view)
        add_guesses(view, self.slots, self.prefs.get("last"), self.spools(), self.filaments, smart_prefs(self.prefs))
        return view

    def bridges(self, now=None):
        """This U1's Bridges, asked at most every BRIDGE_EVERY_S; "unknown" if it couldn't be asked."""
        now = time.time() if now is None else now
        got = self._bridges.get(self.host)
        if got and now - got[0] < BRIDGE_EVERY_S:
            return got[1]
        try:
            states = self._printer().bridges()
        except NeedsPermission:
            return bridge_states(None)          # OrcaSlicer is asking; try again on the next read
        except Exception as e:
            log("couldn't ask %s which Bridges are on: %s" % (self.host, e))
            states = bridge_states(None)
        self._bridges[self.host] = (now, states)
        return states

    def spools(self):
        if "spools" not in self.prefs:
            self.prefs["spools"] = [dict(s) for s in STARTER_SPOOLS]
        return self.prefs["spools"]

    def lookup(self, q):
        """For the spool editor: the empty weight you've saved for this kind of spool, and the
        SpoolmanDB filaments that fit what's typed so far."""
        out = {"id": q.get("id"), "empty": recall_empty(self.prefs, q.get("brand"), q.get("type"), q.get("subtype")),
               "db": [], "db_error": ""}
        try:
            out["db"] = db_matches(load_db(), q.get("brand"), q.get("type"), q.get("subtype"), q.get("colour"),
                                   colour_name=q.get("colour_name") or "")
        except NeedsPermission:
            out["db_error"] = ("OrcaSlicer is asking whether Spool Tags may fetch SpoolmanDB (donkie.github.io), "
                               "the free filament list it fills spools in from - click Yes")
        except Exception as e:
            out["db_error"] = str(e)
        return out

    def fresh_filaments(self):
        """Read OrcaSlicer's filament presets again: one saved in OrcaSlicer while this tab was
        open (2026-12-11: a price added at 15:39 wasn't there for a tab opened at 15:38)."""
        try:
            self.filaments = self.load_filaments()
        except Exception as e:
            log("couldn't read the filament presets again (%s)" % e)
        try:
            self.slots = self.load_slots()
        except Exception as e:
            log("couldn't read the project's filaments again (%s)" % e)
        return self.filaments

    def project_use(self, picks=None):
        """Put a preset in the project slot of each head, then read the project back to see that it
        took. picks {head: preset} are his choices; without them, every head with a sure match."""
        self.fresh_filaments()
        view = self.read()
        if view.get("error"):
            return view
        rows = {r["head"]: r for r in project_rows(view, self.slots, self.filaments, self.prefs.get("preset_for") or {})}
        heads = {h["head"]: h for h in view["heads"]}
        if picks is None:
            picks = {h: r["pick"] for h, r in rows.items() if r["pick"]}
        done, wanted = {}, {to_int(k): str(v) for k, v in picks.items()}
        for head, name in sorted(wanted.items()):
            r = rows.get(head)
            if r is None or name not in r["options"]:
                done[head] = [False, "that head or preset has changed - try again"]
                continue
            try:
                if r["now"] != name:
                    self.set_slot(head, name)
                    log("project: filament %d %r -> %r" % (head, r["now"], name))
                done[head] = [True, "already set" if r["now"] == name else "set"]
            except Exception as e:
                log("project: filament %d -> %r failed: %s" % (head, name, e))
                done[head] = [False, str(e)]
        self.slots = self.load_slots()
        now = {i + 1: s.get("preset") for i, s in enumerate(self.slots)}
        for head in [h for h, (ok, _) in done.items() if ok]:
            if now.get(head) != wanted[head]:
                done[head] = [False, "OrcaSlicer didn't keep it - pick it in OrcaSlicer's own list"]
            else:
                self.prefs.setdefault("preset_for", {})[spool_kind_key(heads[head])] = wanted[head]
        save_prefs(self.prefs)
        view["project"] = {"rows": project_rows(view, self.slots, self.filaments, self.prefs.get("preset_for") or {}),
                           "done": done}
        return view

    def answer(self, msg):
        if msg.get("project_sync"):
            return self.project_use()
        if isinstance(msg.get("project_use"), dict):
            return self.project_use(msg["project_use"])
        if msg.get("lookup"):
            return dict(self.read(), lookup=self.lookup(msg["lookup"]))
        if msg.get("fresh_filaments"):
            return dict(self.read(), filaments=self.fresh_filaments())
        try:
            at = None
            if msg.get("delete_spool"):                  # (with save_spool too: a rename, kept in its place)
                gone = str(msg["delete_spool"]).lower()
                at = next((i for i, s in enumerate(self.spools()) if s["name"].lower() == gone), None)
            if msg.get("save_spool"):
                before = self.spools()
                if at is not None:
                    before = delete_spool(before, msg["delete_spool"])
                self.prefs["spools"] = save_spool(before, msg["save_spool"], at)
                remember_empty(self.prefs, msg["save_spool"])
                save_prefs(self.prefs)
            elif msg.get("delete_spool"):
                self.prefs["spools"] = delete_spool(self.spools(), msg["delete_spool"])
                save_prefs(self.prefs)
            if msg.get("order_spools") is not None:
                self.prefs["spools"] = order_spools(self.spools(), msg["order_spools"])
                save_prefs(self.prefs)
            if msg.get("setup_hide"):
                self.prefs["setup_done"] = True
                save_prefs(self.prefs)
            if msg.get("get_sp_bridge"):              # only ever this one address, whatever the page sends
                try:
                    webbrowser.open(SIMPLYPRINT_BRIDGE_URL)
                except Exception as e:
                    log("couldn't open the browser (%s)" % e)
                    return dict(self.read(), error="Couldn't open your browser - SimplyPrint Bridge is at " + SIMPLYPRINT_BRIDGE_URL)
            if msg.get("open_holders") and TAG_HOLDERS_URL:   # only ever this one address, whatever the page sends
                try:
                    webbrowser.open(TAG_HOLDERS_URL)
                except Exception as e:
                    log("couldn't open the browser (%s)" % e)
                    return dict(self.read(), error="Couldn't open your browser - the tag holders are at " + TAG_HOLDERS_URL)
            if msg.get("close_note") in NOTES:
                closed = self.prefs.setdefault("notes_closed", [])
                if msg["close_note"] not in closed:
                    closed.append(msg["close_note"])
                save_prefs(self.prefs)
            if msg.get("send_settings"):
                apply_settings(self.prefs, self.host, msg["send_settings"])
                save_prefs(self.prefs)
            if msg.get("send_test"):
                try:
                    said, ok = test_target(self.prefs, msg["send_test"]), True
                except NeedsPermission as e:
                    said, ok = "OrcaSlicer is asking whether Spool Tags may connect to %s - click Yes, then Test again" % e, False
                except Exception as e:
                    said, ok = str(e), False
                return dict(self.read(), test={"target": msg["send_test"], "ok": ok, "text": said})
            if msg.get("retry_send"):
                retry_sends(self.prefs, msg["retry_send"])
                save_prefs(self.prefs)
            if "sound" in msg:
                self.prefs["sound"] = bool(msg["sound"])
                save_prefs(self.prefs)
            if isinstance(msg.get("smart"), dict):
                self.prefs["smart"] = smart_prefs({"smart": msg["smart"]})
                save_prefs(self.prefs)
            if "volume" in msg:
                self.prefs["volume"] = clean_volume(msg["volume"])
                save_prefs(self.prefs)
            if msg.get("host"):
                self.host = msg["host"]
                self.prefs["host"] = self.host
                save_prefs(self.prefs)
            old_done = set()
            if msg.get("write_all") or msg.get("write") or msg.get("overwrite"):
                before = self._printer().status()
                need_writer(before)
                old_done = done_heads(before)
            if msg.get("write_all"):
                done = []
                many = len(msg["write_all"]) > 1    # loading several spools one after another takes a while
                for w in msg["write_all"]:
                    cmd = arm_command(w["head"], w["spool"], bool(w.get("overwrite")), seconds=600 if many else 180)
                    log("send: " + cmd)
                    self._printer().gcode(cmd)
                    mark_armed(self.prefs, self.host, w["head"], int(w["head"]) in old_done)
                    done.append(w["head"])
                    self.prefs.setdefault("last", {})[str(w["head"])] = w["spool"].get("preset", "")
                    self.prefs.setdefault("empty", {})["%s|%d" % (self.host, int(w["head"]))] = max(
                        0, min(2000, to_int(w["spool"].get("empty_g"))))
                    self.prefs.setdefault("size", {})["%s|%d" % (self.host, int(w["head"]))] = spool_size(w["spool"])
                save_prefs(self.prefs)
            if msg.get("overwrite"):   # heads that stopped on a used tag: write the same spool again, replacing it
                view = heads_view(self._printer().status())
                want = [int(h) for h in msg["overwrite"]]
                todo = [h for h in view["heads"] if h["head"] in want and h["used_tag"]]
                if not todo:
                    raise ValueError("Nothing to overwrite any more - that head has moved on")
                for h in todo:
                    cmd = arm_command(h["head"], spool_from_tag(h["job"].get("spool") or {}), overwrite=True,
                                      seconds=600 if len(todo) > 1 else 180)
                    log("send: " + cmd)
                    self._printer().gcode(cmd)
                    mark_armed(self.prefs, self.host, h["head"], int(h["head"]) in old_done)
                save_prefs(self.prefs)
            if msg.get("clear"):
                c = msg["clear"]
                printer = self._printer()
                before = printer.status()
                need_writer(before)
                need_clearer(printer)
                head = int(c["head"])
                if not 1 <= head <= HEADS:
                    raise ValueError("no head %s" % head)
                cmd = clear_command(head)
                log("send: " + cmd)
                printer.gcode(cmd)
                mark_clearing(self.prefs, self.host, head, c.get("unlink") if c.get("unlink") in ("delete", "wipe") else bool(c.get("unlink")),
                              head in done_heads(before))
                save_prefs(self.prefs)
            if msg.get("stop_all"):
                status = heads_view(self._printer().status())
                for h in status["heads"]:
                    if h["job"] and h["job"].get("armed"):
                        self._printer().gcode(disarm_command(h["head"]))
            if msg.get("write"):
                w = msg["write"]
                cmd = arm_command(w["head"], w["spool"], bool(w.get("overwrite")))
                log("send: " + cmd)
                self._printer().gcode(cmd)
                mark_armed(self.prefs, self.host, w["head"], int(w["head"]) in old_done)
                self.prefs.setdefault("last", {})[str(w["head"])] = w["spool"].get("preset", "")
                self.prefs.setdefault("weights", {})[str(w["head"])] = to_int(w["spool"].get("weight"))
                self.prefs.setdefault("size", {})["%s|%d" % (self.host, int(w["head"]))] = spool_size(w["spool"])
                save_prefs(self.prefs)
            if msg.get("stop"):
                self._printer().gcode(disarm_command(msg["stop"]))
        except NeedsPermission:
            return {"error": "OrcaSlicer is asking whether Spool Tags may connect to %s. Click Yes, then try "
                             "again." % self.host, "permission": True}
        except ValueError as e:
            return dict(self.read(), error=("Not saved: %s" % e) if (msg.get("save_spool") or msg.get("send_settings")) else str(e))
        except Exception as e:
            log("failed: %s" % e)
            return dict(self.read(), error="The printer said: %s" % e)
        view = self.read()
        if msg.get("refresh") and not view.get("error"):
            self.look_next(view, msg.get("heads"))
        return view

    def look_next(self, view, only=None):
        """While the window is open and the printer is idle, look at one head per refresh (only the
        chosen heads, if any). A look only shows here: the printer, Spoolman and SimplyPrint never
        hear of it (rfid-rw-test 0.6.0)."""
        if time.time() < self._look_after:
            return
        head, self.turn = next_look(view, getattr(self, "turn", 0), only)
        if head is None:
            return
        printer = self._printer()
        usual = getattr(printer, "timeout", TIMEOUT_S)
        try:       # OrcaSlicer's window is frozen while this waits: a busy printer gets a second, then a rest
            printer.timeout = LOOK_TIMEOUT_S
            printer.gcode(look_command(head))
        except Exception as e:
            self._look_after = time.time() + LOOK_REST_S
            log("look at head %d: %s" % (head, e))
        finally:
            printer.timeout = usual

    def on_message(self, data):
        if not isinstance(data, dict) or self.window is None:
            return
        if "debug" in data:   # what the page saw (keys, focus, the editor opening/closing): to the log only
            log("page: %s" % str(data["debug"])[:200])
            return
        reply = self.answer(data)
        reply["reply_to"] = data.get("id")
        reply["spools"] = self.spools()
        self.window.post(reply)

    def html(self):
        data = {"printers": self.printers, "host": self.host, "filaments": self.filaments,
                "last": self.prefs.get("last", {}), "weights": self.prefs.get("weights", {}),
                "spools": self.spools(), "sound": self.prefs.get("sound", True), "smart": smart_prefs(self.prefs),
                "volume": clean_volume(self.prefs.get("volume", 100)),
                "send": settings_view(self.prefs, self.host), "setup": not self.prefs.get("setup_done"),
                "holders": bool(TAG_HOLDERS_URL), "sfx": load_sfx()}
        return PAGE.replace("__DATA__", json.dumps(data).replace("</", "<\\/"))


_open = {}  # the one open window, kept alive between Plugins > Run clicks


class _TabPost:
    """Lets the Spool Tags tab answer its page the way the pop-up window does."""

    def __init__(self, page):
        self.page = page

    def post(self, msg):
        self.page.post_message(msg)

    def is_open(self):
        return True


def _slots():
    try:
        return project_slots()
    except Exception as e:
        log("couldn't read the project's filaments (%s)" % e)
        return []


def tab_window(page):
    """A fresh SpoolTagsWindow for the Spool Tags tab: printers and filaments as they are now."""
    try:
        filaments = orca_filaments()
    except Exception as e:
        log("couldn't read the filament presets (%s)" % e)
        filaments = []
    win = SpoolTagsWindow(orca_printers(), filaments, load_prefs(), _slots())
    win.window = _TabPost(page)
    return win


def open_window():
    win = _open.get("w")
    if win is not None and win.window is not None and win.window.is_open():
        return "Spool Tags is already open."
    try:
        filaments = orca_filaments()
    except Exception as e:
        log("couldn't read the filament presets (%s)" % e)
        filaments = []
    win = SpoolTagsWindow(orca_printers(), filaments, load_prefs(), _slots())

    def closed(*_):
        _open.pop("w", None)

    win.window = orca.host.ui.create_window(
        win.html(), title="Spool Tags", width=900, height=780, on_message=win.on_message,
        on_close=closed, style=orca.host.ui.WINDOW_MODELESS)
    _open["w"] = win
    return "Spool Tags opened: %d printer(s), %d filament presets." % (len(win.printers), len(filaments))


PAGE = r"""<!doctype html>
<html><head><meta charset="utf-8">
<style>
  :root { --on: #22c55e; --on-fg: #052e14; --bad: #e5484d; --warn: #e08a00; --ok: #2fbf6b;
          --card: rgba(128,128,128,.07); --card2: rgba(128,128,128,.13); --r: 14px; }
  * { box-sizing: border-box; }
  html, body { height: 100%; }
  body { margin: 0; font-family: var(--orca-font, "Segoe UI", sans-serif); font-size: 14px; background: var(--orca-bg);
         color: var(--orca-fg); display: flex; flex-direction: column; }
  button, input, select { font: inherit; color: var(--orca-fg); }
  button { cursor: pointer; }
  button:disabled { opacity: .4; cursor: default; }
  .muted { color: var(--orca-muted); }

  /* one centred column (the Orca tab is the full window width); the side room is padding, so main's
     scroll bar stays at the window's edge */
  :root { --col: 960px; --side: max(20px, calc((100% - var(--col)) / 2)); }
  header { display: flex; align-items: center; gap: 12px; padding: 16px var(--side) 6px; }
  header h1 { margin: 0; font-size: 20px; font-weight: 700; flex: 1; letter-spacing: -.01em; }
  header select { height: 38px; padding: 0 12px; border-radius: 10px; border: 1px solid var(--orca-border);
                  background: var(--card); max-width: 320px; }
  #err { margin: 4px var(--side) 0; padding: 10px 14px; border-radius: 10px; background: rgba(229,72,77,.12); color: var(--bad); font-size: 13px; }
  #err:empty { display: none; }
  main { flex: 1; overflow: auto; padding: 8px var(--side) 16px; }
  h2 { font-size: 12px; font-weight: 700; letter-spacing: .08em; text-transform: uppercase; color: var(--orca-muted); margin: 14px 0 10px; }

  /* the four heads */
  #heads { display: grid; grid-template-columns: repeat(4, 1fr); gap: 10px; }
  .head { border: 2px solid transparent; border-radius: var(--r); background: var(--card); padding: 12px; text-align: left;
          display: flex; flex-direction: column; gap: 6px; min-height: 112px; transition: border-color .15s, background .15s; }
  .head:hover { background: var(--card2); }
  .head.sel { border-color: var(--on); background: var(--card2); }
  .head .top { display: flex; align-items: center; gap: 10px; }
  .head .dot { width: 34px; height: 34px; border-radius: 50%; flex: none; border: 2px solid rgba(128,128,128,.5);
               display: flex; align-items: center; justify-content: center; font-weight: 800; font-size: 15px; }
  .head .dot.empty { border-style: dashed; color: var(--orca-muted); }
  .head b { font-size: 15px; display: block; }
  .head .what { font-size: 12px; color: var(--orca-muted); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .head .state { font-size: 12px; margin-top: auto; }
  .head .state.ok { color: var(--ok); } .head .state.bad { color: var(--bad); } .head .state.busy { color: var(--on); font-weight: 600; } .head .state.muted { color: var(--orca-muted); }
  .head .state.warn { color: var(--warn); font-weight: 600; }
  .head .where { font-size: 11px; color: var(--orca-muted); } .head .where:empty { display: none; }
  .tagit[hidden] { display: none; }
  .tagit .tagbtn { width: 100%; min-height: 40px; margin-top: 6px; padding: 6px 10px 6px 30px; border: 0; border-radius: 10px; text-align: left;
                   background: var(--on) radial-gradient(circle at 16px 50%, var(--sw, #fff) 6px, rgba(0,0,0,.35) 7px, transparent 8px) no-repeat;
                   color: var(--on-fg); font-weight: 800; font-size: 13px; line-height: 1.25; }
  .tagit .tagwhy { font-size: 11px; color: var(--orca-muted); margin-top: 3px; }
  .tagit .tagchg { border: 0; background: none; padding: 0; color: var(--on); font-size: 11px; text-decoration: underline; }
  .bar { height: 5px; border-radius: 3px; background: rgba(128,128,128,.22); overflow: hidden; }
  .bar i { display: block; height: 100%; width: 0; background: var(--on); transition: width .4s; }

  /* spool cards */
  #spools { display: grid; grid-template-columns: repeat(auto-fill, minmax(132px, 1fr)); gap: 12px; }
  .spool { position: relative; border: 2px solid transparent; border-radius: var(--r); background: var(--card); padding: 12px 10px 12px;
           display: flex; flex-direction: column; align-items: center; gap: 4px; text-align: center; transition: transform .12s, border-color .15s, background .15s; }
  .spool:hover { background: var(--card2); transform: translateY(-2px); }
  .spool.sel { border-color: var(--on); background: var(--card2); }
  .drag-hint { font-weight: 400; font-size: 12px; color: var(--orca-muted); }
  .spool[data-i] { cursor: grab; user-select: none; touch-action: none; }
  .spool.dragging { opacity: .25; border: 2px dashed var(--orca-border); transform: none; }   /* where it will land */
  .spool.ghost { position: fixed; z-index: 1000; pointer-events: none; cursor: grabbing; margin: 0;
                 background: var(--card2); border-color: var(--on); transform: rotate(-3deg) scale(1.05);
                 box-shadow: 0 14px 30px rgba(0,0,0,.45); transition: none; }
  .spool.ghost .edit { display: none; }
  #spools.sorting .spool { transition: none; }
  #spools.sorting .spool:hover { transform: none; }
  .spool svg { width: 92px; height: 92px; filter: drop-shadow(0 4px 8px rgba(0,0,0,.35)); }
  .spool .brand { font-weight: 700; font-size: 14px; max-width: 100%; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .spool .kind { font-size: 12px; color: var(--orca-muted); max-width: 100%; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .spool .edit { position: absolute; top: 6px; right: 6px; width: 30px; height: 30px; border-radius: 8px; border: 0;
                 background: rgba(128,128,128,.18); font-size: 14px; opacity: 0; transition: opacity .15s; }
  .spool:hover .edit, .spool.sel .edit { opacity: 1; }
  .spool.add { border: 2px dashed var(--orca-border); background: transparent; justify-content: center; color: var(--orca-muted); min-height: 160px; }
  .spool.add:hover { color: var(--orca-fg); border-color: var(--orca-fg); }
  .spool.add .plus { font-size: 40px; line-height: 1; font-weight: 300; }

  /* bottom: weight + write */
  footer { border-top: 1px solid var(--orca-border); padding: 14px var(--side) 16px; display: flex; align-items: center; gap: 16px; flex-wrap: wrap; }
  .seg { display: inline-flex; padding: 4px; gap: 4px; border-radius: 12px; background: var(--card2); }
  .seg button { height: 44px; min-width: 70px; padding: 0 14px; border: 0; border-radius: 9px; background: transparent; font-size: 15px; font-weight: 600; }
  .seg button.on { background: var(--on); color: var(--on-fg); }
  #grams { height: 44px; width: 96px; padding: 0 10px; border-radius: 10px; border: 1px solid var(--orca-border); background: var(--card); font-size: 15px; }
  #grams[hidden], #gl[hidden] { display: none; }
  .grow { flex: 1; }
  .big { height: 52px; padding: 0 28px; border-radius: 12px; border: 0; font-size: 16px; font-weight: 800; letter-spacing: .01em; }
  .go { background: var(--on); color: var(--on-fg); box-shadow: 0 4px 14px rgba(34,197,94,.3); }
  .stop { background: var(--bad); color: #fff; }
  .owall { background: transparent; border: 2px solid var(--warn); color: var(--warn); }
  .owall[hidden] { display: none; }
  .used { border-radius: 10px; background: rgba(224,138,0,.12); padding: 8px; font-size: 11px; line-height: 1.4; }
  .used[hidden] { display: none; }
  .needs { font-size: 12.5px; line-height: 1.45; margin: 8px 0 0; padding: 6px 10px; border-radius: 10px;
    background: color-mix(in srgb, var(--warn) 14%, transparent); border: 1px solid color-mix(in srgb, var(--warn) 45%, transparent); }
  .howto { margin-top: 10px; font-size: 12.5px; line-height: 1.5; }
  .howto summary { cursor: pointer; font-weight: 600; color: var(--accent, inherit); }
  .howto ol { margin: 6px 0 0; padding-left: 20px; }
  .howto li { margin: 4px 0; }
  .howto code { font-size: 11.5px; padding: 0 3px; border-radius: 4px; background: rgba(127,127,127,.15); }
  .dbline { font-size: 12px; color: var(--orca-muted); display: flex; flex-wrap: wrap; align-items: center; gap: 6px 10px; }
  .dbline[hidden] { display: none; }
  .dbline .dbno { height: 28px; padding: 0 10px; border-radius: 8px; border: 1px solid var(--orca-border); background: var(--card); color: var(--orca-fg); font-size: 12px; }
  .dbline .dbno[hidden] { display: none; }
  .dbline select { height: 28px; max-width: 100%; border-radius: 8px; border: 1px solid var(--orca-border); background: var(--card); font-size: 12px; }
  #emptyhow { display: block; font-size: 11px; margin-top: 3px; }
  #emptyhow.guess { color: var(--warn); }
  .wipe { align-self: flex-start; border: 0; background: none; padding: 2px 0; color: var(--orca-muted); font-size: 12px; text-decoration: underline; }
  .wipe[hidden], .wipeask[hidden] { display: none; }
  .wipeask { border-radius: 10px; background: var(--card2); padding: 8px; font-size: 12px; line-height: 1.4; display: flex; flex-direction: column; gap: 6px; }
  .wipeask button { min-height: 32px; padding: 6px 8px; line-height: 1.25; border-radius: 8px; border: 1px solid var(--orca-border); background: var(--card); font-weight: 700; font-size: 12px; }
  .wipeask button.go2 { background: var(--bad); border-color: var(--bad); color: #fff; }
  .used b { color: var(--warn); font-size: 12px; display: block; margin-bottom: 2px; }
  .used button { margin-top: 6px; width: 100%; height: 34px; border-radius: 8px; border: 0; background: var(--warn); color: #1a1000; font-weight: 800; font-size: 13px; }
  #note { width: 100%; font-size: 12px; color: var(--orca-muted); display: flex; gap: 14px; align-items: center; }
  #hint.why { color: var(--warn); font-weight: 600; }
  #note label { display: inline-flex; gap: 6px; align-items: center; cursor: pointer; }
  .h2row { display: flex; align-items: center; justify-content: space-between; }
  .link { border: 0; background: transparent; color: var(--on); font-weight: 700; font-size: 13px; padding: 6px 4px; margin-top: 4px; }
  .head { position: relative; cursor: pointer; user-select: none; }
  .head .tick { position: absolute; top: 8px; right: 8px; width: 22px; height: 22px; border-radius: 50%; background: var(--on); color: var(--on-fg);
                font-size: 13px; font-weight: 900; display: none; align-items: center; justify-content: center; }
  .head.sel .tick { display: flex; }
  .plan { display: flex; align-items: center; gap: 8px; min-height: 40px; font-size: 12px; }
  .plan .mini svg { width: 36px; height: 36px; display: block; }
  .plan .pl { min-width: 0; line-height: 1.3; } .plan .pl b { display: block; font-size: 13px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .plan .clear { margin-left: auto; width: 28px; height: 28px; border-radius: 8px; border: 0; background: rgba(128,128,128,.2); font-size: 16px; flex: none; }
  .head { min-height: 150px; }
  .plan { flex-wrap: wrap; }
  .wt { display: none; gap: 4px; padding: 3px; border-radius: 10px; background: var(--card2); flex-wrap: wrap; }
  .wt button { flex: 1; height: 34px; min-width: 0; border: 0; border-radius: 7px; background: transparent; font-weight: 700; font-size: 13px;
               padding: 0 4px; white-space: nowrap; }
  .wt button.on { background: var(--on); color: var(--on-fg); }
  .wt button:disabled { opacity: .35; cursor: default; }
  .wt input { flex-basis: 100%; height: 34px; border-radius: 7px; border: 1px solid var(--orca-border); background: var(--card); padding: 0 8px; }
  .wt input[hidden] { display: none; }
  .wt .wlab { flex-basis: 100%; font-size: 11px; font-weight: 700; color: var(--orca-muted); padding: 4px 4px 0; }
  .wt .wnote { flex-basis: 100%; font-size: 11px; color: var(--ok); padding: 0 4px 2px; line-height: 1.35; }
  .wt .wnote:empty { display: none; }
  .wt .wnote.warn { color: var(--warn); }
  .loadnote { flex-basis: 100%; font-size: 11px; color: var(--warn); line-height: 1.3; }

  /* editor pop-up */
  #ed { position: fixed; inset: 0; background: rgba(0,0,0,.55); display: flex; align-items: center; justify-content: center; z-index: 9; }
  #ed[hidden] { display: none; }
  #st { position: fixed; inset: 0; background: rgba(0,0,0,.55); display: flex; align-items: center; justify-content: center; z-index: 9; }
  #st[hidden] { display: none; }
  #proj { position: fixed; inset: 0; background: rgba(0,0,0,.55); display: flex; align-items: center; justify-content: center; z-index: 9; }
  #proj[hidden] { display: none; }
  #projbtn { align-self: flex-start; height: 40px; padding: 0 18px; margin-top: 10px; border-radius: 10px; border: 1px solid var(--on);
             background: transparent; color: var(--on); font-weight: 800; }
  #projbtn:hover { background: var(--card2); }
  #projcol { margin-top: 12px; padding: 10px 12px; border: 1px solid var(--orca-border); border-radius: 10px; font-size: 13px; line-height: 1.5; }
  #projcol[hidden] { display: none; }
  .prow { display: flex; gap: 12px; align-items: flex-start; padding: 12px 0; border-bottom: 1px solid var(--orca-border); }
  .prow .dot { flex: none; width: 34px; height: 34px; border-radius: 50%; border: 2px solid rgba(128,128,128,.5);
               display: flex; align-items: center; justify-content: center; font-weight: 800; }
  .prow > div:last-child { flex: 1; min-width: 0; }
  .prow select { width: 100%; height: 38px; margin-top: 6px; padding: 0 10px; border-radius: 10px; border: 1px solid var(--orca-border);
                 background: var(--orca-bg); color: inherit; }
  .prow option { background: var(--orca-bg); }
  .prow small { display: block; margin-top: 4px; color: var(--orca-muted); }
  .prow small.ok { color: var(--ok); } .prow small.bad { color: var(--bad); }
  #setup { position: fixed; inset: 0; background: rgba(0,0,0,.6); display: flex; align-items: center; justify-content: center; z-index: 10; }
  #setup[hidden] { display: none; }
  .check { display: flex; gap: 14px; align-items: flex-start; border: 1px solid var(--orca-border); border-radius: 12px; padding: 14px; margin-top: 12px; cursor: pointer; }
  .check input { width: 22px; height: 22px; margin-top: 2px; flex: none; accent-color: var(--on); }
  .check b { font-size: 15px; display: block; margin-bottom: 3px; }
  .check .muted { font-size: 12px; line-height: 1.45; }
  .check .found { color: var(--ok); font-weight: 700; } .check .notfound { color: var(--warn); font-weight: 700; }
  .check.done { border-color: var(--on); }
  .never { display: inline-flex; gap: 8px; align-items: center; font-size: 13px; color: var(--orca-muted); cursor: pointer; }
  #sendbtn { height: 38px; padding: 0 14px; border-radius: 10px; border: 1px solid var(--orca-border); background: var(--card); font-weight: 700; }
  #sendbtn.on { border-color: var(--on); color: var(--on); }
  #sendbtn.warnb { border-color: var(--warn); color: var(--warn); }
  .dest { border: 1px solid var(--orca-border); border-radius: 12px; padding: 12px 14px; margin-top: 12px; }
  .dest > label { display: flex; align-items: center; gap: 10px; font-size: 16px; font-weight: 700; cursor: pointer; }
  .dest > label input { width: 20px; height: 20px; }
  .dest .fields { margin-top: 10px; }
  .dest.off .fields, .dest.off .trow { opacity: .45; }
  .dest.off .needs, .needs.closed { display: none; }
  .needs.good { background: color-mix(in srgb, var(--ok) 12%, transparent); border-color: color-mix(in srgb, var(--ok) 40%, transparent); }
  .needs.good .x { display: none; }
  .needs .get { flex: none; font-size: 12px; padding: 3px 9px; }
  .needs .get[hidden] { display: none; }
  .needs { display: flex; align-items: center; gap: 8px; }
  .needs .x { margin-left: auto; flex: none; width: 22px; height: 22px; padding: 0; border: 0; border-radius: 6px;
    background: transparent; color: inherit; font-size: 16px; line-height: 1; cursor: pointer; opacity: .7; }
  .needs .x:hover { opacity: 1; background: rgba(127,127,127,.2); }
  .trow { display: flex; align-items: center; gap: 10px; margin-top: 10px; font-size: 12px; }
  .trow .plain { height: 34px; padding: 0 14px; border-radius: 9px; border: 1px solid var(--orca-border); background: transparent; font-weight: 600; }
  .said.ok { color: var(--ok); } .said.bad { color: var(--bad); }
  .sync { font-size: 11px; display: flex; flex-wrap: wrap; gap: 6px; align-items: center; }
  .sync:empty { display: none; }
  .sync .sok { color: var(--ok); } .sync .sbad { color: var(--bad); }
  .sync .retry { height: 24px; padding: 0 10px; border-radius: 7px; border: 1px solid var(--bad); background: transparent; color: var(--bad); font-weight: 700; font-size: 11px; }
  .sheet { width: 560px; max-width: 94vw; max-height: 92vh; overflow: auto; background: var(--orca-bg); border: 1px solid var(--orca-border);
           border-radius: 16px; padding: 20px; box-shadow: 0 20px 60px rgba(0,0,0,.5); }
  .sheet h3 { margin: 0 0 14px; font-size: 18px; }
  .prev { display: flex; gap: 16px; align-items: center; margin-bottom: 14px; }
  .prev svg { width: 84px; height: 84px; flex: none; }
  .fields { display: grid; grid-template-columns: 1fr 1fr; gap: 10px 12px; }
  .fields label { display: flex; flex-direction: column; gap: 5px; font-size: 12px; color: var(--orca-muted); font-weight: 600; }
  .fields input { height: 40px; padding: 0 10px; border-radius: 9px; border: 1px solid var(--orca-border); background: var(--card); font-size: 14px; }
  .fields .wide { grid-column: 1 / -1; }
  .colours { display: flex; flex-wrap: wrap; gap: 7px; align-items: center; }
  .colours button { width: 30px; height: 30px; border-radius: 50%; border: 2px solid rgba(128,128,128,.5); padding: 0; }
  .colours button.on { outline: 3px solid var(--on); outline-offset: 2px; }
  .fields .clabel { display: flex; flex-direction: column; gap: 5px; font-size: 12px; color: var(--orca-muted); font-weight: 600; }
  #hexc { height: 34px; width: 150px; padding: 0 10px; border-radius: 9px; border: 1px solid var(--orca-border); background: var(--card);
          font-family: Consolas, "Cascadia Mono", monospace; font-size: 14px; color: var(--orca-fg); }
  #hexc.bad { border-color: var(--bad); }
  .colours input[type=color] { width: 40px; height: 32px; padding: 0; border: 0; background: none; }
  #find { position: relative; }
  #hits { position: absolute; left: 0; right: 0; top: 100%; margin-top: 4px; background: var(--orca-bg); border: 1px solid var(--orca-border);
          border-radius: 10px; box-shadow: 0 10px 30px rgba(0,0,0,.45); max-height: 220px; overflow: auto; z-index: 3; }
  #hits[hidden] { display: none; }
  #hits button { display: flex; width: 100%; gap: 10px; align-items: center; padding: 9px 12px; border: 0; background: transparent; text-align: left; }
  #hits button:hover { background: var(--card2); }
  #hits small { margin-left: auto; color: var(--orca-muted); }
  .sw { width: 16px; height: 16px; border-radius: 50%; border: 1px solid rgba(128,128,128,.6); flex: none; }
  .acts { display: flex; gap: 10px; margin-top: 18px; align-items: center; }
  .acts .plain { height: 44px; padding: 0 18px; border-radius: 10px; border: 1px solid var(--orca-border); background: transparent; font-weight: 600; }
  .acts .del { color: var(--bad); border-color: rgba(229,72,77,.5); }
  .acts .save { height: 44px; padding: 0 24px; border-radius: 10px; border: 0; background: var(--on); color: var(--on-fg); font-weight: 800; }
  #sound { height: 38px; padding: 0 14px; border-radius: 10px; border: 1px solid var(--orca-border); background: var(--card);
           font-weight: 700; display: inline-flex; align-items: center; gap: 6px; }
  #sound.on { border-color: var(--on); color: var(--on); }
  #smart { height: 38px; padding: 0 14px; border-radius: 10px; border: 1px solid var(--orca-border); background: var(--card); font-weight: 700; }
  #smart.on { border-color: var(--on); color: var(--on); }
  #smartbox { margin: 4px var(--side) 0; padding: 12px 14px; border: 1px solid var(--on); border-radius: 12px; background: var(--card);
              display: flex; flex-direction: column; gap: 8px; font-size: 13px; }
  #smartbox[hidden] { display: none; }
  #smartbox label { display: flex; gap: 8px; align-items: center; cursor: pointer; }
  #smartbox input { accent-color: var(--on); width: 16px; height: 16px; }
  #smartbox .sbhow { color: var(--orca-muted); margin-top: 4px; }
  #smartbox.off label:not(.sbon) { opacity: .5; }
  #smartbox #smartdone { align-self: flex-end; }
  #vol { width: 96px; accent-color: var(--on); cursor: pointer; }
  #vol:disabled { opacity: .35; cursor: default; }
  #log { margin-top: 6px; border-radius: 12px; background: rgba(0,0,0,.22); padding: 10px 12px; height: 118px; overflow: auto;
         font-family: Consolas, "Cascadia Mono", monospace; font-size: 12px; line-height: 1.55; }
  #log div { white-space: pre-wrap; } #log .t { color: var(--orca-muted); }
  #log .lg-ok { color: var(--ok); } #log .lg-bad { color: var(--bad); } #log .lg-go { color: var(--on); font-weight: 700; }
  #log:empty::before { content: "Nothing yet - what the printer does shows here, live."; color: var(--orca-muted); }
  details { margin-top: 12px; } summary { cursor: pointer; color: var(--orca-muted); font-size: 13px; }
</style></head><body>
<header>
  <h1>Spool Tags</h1>
  <button id="sendbtn" title="Add each newly tagged spool to Spoolman or SimplyPrint">Send to: off</button>
  <button id="smart" title="Smart tag: offer a one-tap Tag it button on a blank tag, filled in with a best guess">&#10024; Smart tag</button>
  <button id="sound" title="Chime when a tag is written">&#128264; Sound</button>
  <input id="vol" type="range" min="0" max="150" step="5" title="Volume" aria-label="Volume">
  <select id="printer"></select>
</header>
<div id="smartbox" hidden>
  <label class="sbon"><input type="checkbox" id="smarton"> <b>Smart tag</b> - a blank tag gets a one-tap <i>Tag it</i> button, already filled in</label>
  <div class="sbhow">Guess the spool from (the first one that fits wins):</div>
  <label><input type="checkbox" data-rule="printer"> What the printer says is loaded on that head</label>
  <label><input type="checkbox" data-rule="project"> The filament in that slot of your OrcaSlicer project</label>
  <label><input type="checkbox" data-rule="last"> The last spool you tagged on that head</label>
  <label class="sbauto"><input type="checkbox" id="smartauto"> <b>Auto</b> - write it straight away, no tap: put spool after spool on and each blank tag is done
    (blank tags only, never one with a spool on it, and not while printing)</label>
  <label class="sbauto"><input type="checkbox" id="smartwipe"> <b>Auto wipe</b> - the opposite: put spool after spool on and each tag
    with a spool on it is wiped blank, and its spool deleted from Spoolman - or, if it has been printed from, kept with the tag and head taken off (not while printing; switches Auto off)</label>
  <button class="link" id="smartdone">Done</button>
</div>
<div id="err"></div>
<main>
  <div class="h2row"><h2>1 &middot; Tap the heads to tag</h2><button class="link" id="allheads">Select all</button></div>
  <div id="heads"></div>
  <button id="projbtn" title="Set your OrcaSlicer project's filaments to the spools on the heads">&#128260; Sync to project</button>
  <div class="h2row"><h2>2 &middot; Tap the spool that goes on them <span class="drag-hint">&middot; drag one to move it</span></h2>
    <button class="link" id="holders" title="Holders that keep the tag right where the U1's reader sees it">&#127991; Get tag holders</button></div>
  <div id="spools"></div>
  <div class="h2row"><h2>Live</h2><button class="link" id="logclear">Clear</button></div>
  <div id="log"></div>
</main>
<footer>
  <span class="grow"></span>
  <button class="big owall" id="owall" hidden>Overwrite all</button>
  <button class="big go" id="write" disabled>Write tag</button>
  <div id="note"><span id="hint" class="grow">Pick a spool, then press Write and load it. The U1 writes the tag as the spool turns.</span></div>
</footer>

<div id="setup" hidden><div class="sheet">
  <h3>Before your first tag</h3>
  <div class="muted" style="font-size:13px">Two things need to be done once. Tick them off:</div>
  <label class="check" id="c1"><input type="checkbox" id="ok1"><div>
    <b>1. The Spool Tags printer plugin is installed with Bespok3d</b>
    <div class="muted">Open the Bespok3d app, pick your U1 and install <b style="display:inline;font-size:12px">Spool Tags Writer</b>. It adds the tag
      writing to the printer itself. <span id="plugstate"></span></div></div></label>
  <label class="check" id="c2"><input type="checkbox" id="ok2"><div>
    <b>2. The tag holders are printed and on your spools</b>
    <div class="muted">They hold each tag right where the U1's reader sees it as the spool turns, so it writes first time.
      <button class="link" id="holders2" style="padding:0;margin:0">&#127991; Get tag holders</button></div></div></label>
  <div class="acts"><label class="never"><input type="checkbox" id="never"> Don't show this again</label><span class="grow"></span>
    <button class="save" id="setupgo">Let's go</button></div>
</div></div>

<div id="st" hidden><div class="sheet">
  <h3>Send each new spool to</h3>
  <div class="muted" style="font-size:13px;margin-bottom:6px">Pick one: Spoolman <b>or</b> SimplyPrint.</div>
  <div class="muted" style="font-size:13px;line-height:1.45">As soon as a tag is written and checked, the spool is added there by itself.
    OrcaSlicer asks once before Spool Tags connects to each address; Spool Tags talks to nothing else.</div>
  <div class="dest" id="smbox"><label><input type="checkbox" id="smon"> Spoolman</label>
    <div class="needs" data-place="spoolman"><span class="t">For live tracking, install Spoolman Bridge on each U1 with the Bespok3d app.</span><button class="x" title="Got it - hide this">×</button></div>
    <div class="fields">
      <label class="wide">Spoolman address<input id="smurl" type="text" placeholder="http://localhost:7912"></label>
      <label class="wide">This printer's name in Spoolman - spools go to "name head 1" to "head 4"<input id="smloc" type="text" placeholder="e.g. Main (blank: no location)"></label>
    </div>
    <div class="trow"><button class="plain" id="smtest">Test</button><span class="said" id="smsaid"></span></div>
    <details class="howto"><summary>Setting up Spoolman on each U1</summary><ol>
      <li>In the <b>Bespok3d</b> app, pick the printer and install the <b>Spoolman Bridge</b> plugin. Give it the same
        Spoolman address as above, but the one other computers use (e.g. <code>http://192.168.1.20:7912</code>, not <code>localhost</code>).</li>
      <li>So you can see which printer a spool is on: in the plugin's settings switch on <b>Track spool location in Spoolman</b>
        and set <b>This printer's name</b> (e.g. <code>Left</code>). A loaded spool then shows that name as its Location in
        Spoolman, and it clears when the spool comes out. Spoolman has no list of printers - the Location text is it.</li>
      <li>For Fluidd's Spoolman panel on the printer: Spoolman must allow the printer's address. Start Spoolman with
        <code>SPOOLMAN_CORS_ORIGIN=http://&lt;printer IP&gt;</code> (several separated by commas), or Fluidd says the server isn't available.</li>
      <li>Spoolman has to be running for any of this. If it's on a PC, keep its window open.</li>
    </ol></details></div>
  <div class="dest" id="spbox"><label><input type="checkbox" id="spon"> SimplyPrint</label>
    <div class="needs" data-place="simplyprint"><span class="t">To have spools put on the right head, install SimplyPrint Bridge on each U1.</span><button class="plain get" hidden>Get SimplyPrint Bridge</button><button class="x" title="Got it - hide this">×</button></div>
    <div class="fields">
      <label>Company ID<input id="spco" type="text" inputmode="numeric" placeholder="a number, e.g. 12345"></label>
      <label>API key<input id="spkey" type="password" autocomplete="off" placeholder="paste your API key"></label>
      <div class="wide muted" style="font-size:12px">Both are on SimplyPrint's API settings page. The key is kept on this PC only and sent only to api.simplyprint.io.</div>
    </div>
    <div class="trow"><button class="plain" id="sptest">Test</button><span class="said" id="spsaid"></span></div></div>
  <div class="acts"><span class="grow"></span><button class="plain" id="stcancel">Cancel</button><button class="save" id="stsave">Save</button></div>
</div></div>

<div id="proj" hidden><div class="sheet">
  <h3 id="projtitle">Sync to project</h3>
  <div id="projrows"></div>
  <div id="projcol" hidden></div>
  <div class="acts"><span class="grow"></span><button class="save" id="projclose">Done</button></div>
</div></div>

<div id="ed" hidden><div class="sheet">
  <h3 id="edtitle">New spool</h3>
  <div class="prev"><span id="edpic"></span><div><div id="edname" style="font-weight:700;font-size:16px"></div><div id="edkind" class="muted"></div></div></div>
  <div class="fields">
    <label class="wide" id="find">Fill in from an OrcaSlicer filament (optional)
      <input id="search" type="text" placeholder="Search your filaments..." autocomplete="off"><div id="hits" hidden></div></label>
    <label>Brand<input id="brand" type="text" placeholder="e.g. SUNLU"></label>
    <label>Material<input id="type" type="text" placeholder="e.g. PETG"></label>
    <div class="wide clabel">Colour<div class="colours" id="colours"></div></div>
    <div class="wide dbline" id="dbline" hidden><span id="dbsaid"></span>
      <select id="dbpick" title="Pick a different SpoolmanDB filament"></select>
      <button type="button" id="dbno" class="dbno" title="Empty what SpoolmanDB filled in, and stop filling from it">Don't use</button></div>
  </div>
  <details><summary>More: finish, temperatures, price, TD</summary>
    <div class="fields" style="margin-top:10px">
      <label>Finish (sub-type)<input id="subtype" type="text" placeholder="e.g. Silk, Matte"></label>
      <label>Name on the card<input id="name" type="text" placeholder="automatic"></label>
      <label>Nozzle &deg;C<input id="temp" type="number" min="150" max="350" placeholder="from material"></label>
      <label>Bed &deg;C<input id="bed" type="number" min="0" max="120" placeholder="from material"></label>
      <label>Price per kg<input id="costkg" type="number" min="0" step="0.01" placeholder="optional"></label>
      <label>TD (HueForge)<input id="td" type="number" min="0.1" max="100" step="0.1" placeholder="optional, e.g. 4.2"></label>
      <label>Empty spool weight (g)<input id="emptyg" type="number" min="0" max="2000" placeholder="e.g. 200 - for weighing"><small id="emptyhow" class="muted"></small></label>
    </div>
  </details>
  <div class="acts"><button class="plain del" id="eddel">Delete</button><span class="grow"></span>
    <button class="plain" id="edcancel">Cancel</button><button class="save" id="edsave">Save spool</button></div>
</div></div>

<script>
const D = __DATA__;
let view = null, head = 1, chosen = null, weight = 1000, waiting = false, n = 0, sentAt = 0, editing = null, edColour = "FFFFFF";
const $ = (id) => document.getElementById(id);
const esc = (s) => String(s == null ? "" : s).replace(/[&<>"]/g, (c) => ({"&":"&amp;","<":"&lt;",">":"&gt;","\"":"&quot;"}[c]));
function ask(msg) { waiting = true; sentAt = Date.now(); msg.id = ++n; window.orca.postMessage(msg); }
function shade(hex, f) {  // lighter (f>0) or darker (f<0) version of a colour
  const v = parseInt(hex || "FFFFFF", 16); let r = v >> 16, g = (v >> 8) & 255, b = v & 255;
  const t = f > 0 ? 255 : 0, k = Math.abs(f); r = Math.round(r + (t - r) * k); g = Math.round(g + (t - g) * k); b = Math.round(b + (t - b) * k);
  return "#" + ((1 << 24) + (r << 16) + (g << 8) + b).toString(16).slice(1);
}
function ink(hex) { const v = parseInt(hex || "FFFFFF", 16); return (0.299 * (v >> 16) + 0.587 * ((v >> 8) & 255) + 0.114 * (v & 255)) > 150 ? "#111" : "#fff"; }
let gid = 0;
function spoolSvg(hex) {  // a spool seen face-on: the filament in its colour, wound between two flanges
  const c = (hex || "FFFFFF").replace("#", ""), id = "g" + (++gid);
  return '<svg viewBox="0 0 100 100"><defs><radialGradient id="' + id + '" cx="40%" cy="35%" r="70%">' +
    '<stop offset="0" stop-color="' + shade(c, .35) + '"/><stop offset=".6" stop-color="#' + c + '"/><stop offset="1" stop-color="' + shade(c, -.35) + '"/></radialGradient></defs>' +
    '<circle cx="50" cy="50" r="48" fill="#26262b" stroke="#55555c" stroke-width="2"/>' +
    '<circle cx="50" cy="50" r="41" fill="url(#' + id + ')"/>' +
    [33, 25].map((r) => '<circle cx="50" cy="50" r="' + r + '" fill="none" stroke="' + shade(c, -.18) + '" stroke-width=".8" opacity=".6"/>').join("") +
    '<circle cx="50" cy="50" r="17" fill="#2e2e34" stroke="#55555c" stroke-width="2"/>' +
    '<circle cx="50" cy="50" r="9" fill="var(--orca-bg)" stroke="#44444a" stroke-width="1.5"/>' +
    '<path d="M22 30 A34 34 0 0 1 40 17" stroke="rgba(255,255,255,.35)" stroke-width="3" fill="none" stroke-linecap="round"/></svg>';
}
function kind(s) { return [s.subtype, s.type].filter(Boolean).join(" "); }
function label(s) { return s.brand || "Generic"; }

// --- printer list
D.printers.forEach((p) => { const o = document.createElement("option"); o.value = p.host; o.textContent = p.name;
  if (p.host === D.host) o.selected = true; $("printer").appendChild(o); });
if (!D.printers.length) { const o = document.createElement("option"); o.textContent = "No U1 found"; $("printer").appendChild(o); }
$("printer").onchange = () => ask({ host: $("printer").value });

// --- heads: tap to select (several at once). Built once, updated in place: rebuilding swapped the
// buttons out from under the pointer.
const assigned = {};          // head -> {name, weight}: what will be written there
let loadedAtWrite = new Set();  // heads that already had a spool in when Write was pressed
function isLoaded(h) { return !!(h && h.loaded); }
// what the background look last found on a head (rfid-rw-test 0.6.0): a tag with something on it
function seenTag(h) { const lk = h && h.looked; return !!(lk && lk.state === "tag" && !lk.blank); }
function tagText(h) {
  const lk = h.looked;
  if (lk && lk.state === "tag") {
    if (lk.spool) {
      const what = [lk.spool.brand || "Generic", lk.spool.subtype, lk.spool.type].filter(Boolean).join(" ") +
                   (lk.spool.colour ? " #" + lk.spool.colour : "");
      // Auto only writes blank tags: say plainly why this one was left alone
      if (smart.on && smart.wipe) {
        // say what it is really doing: a wipe it won't start again can't be shown as "clearing"
        if (wipeTried.has(wipeKey(h)) && !(h.job && h.job.armed))
          return ["Auto wipe already tried this tag - tap Clear tag to wipe it: " + what, "warn"];
        const other = view && view.heads && view.heads.find((o) => o.head !== h.head && o.job && o.job.armed);
        if (other) return ["Auto wipe: next, once head " + other.head + " is done - " + what, "busy"];
        return ["Auto wipe: clearing it - " + what, "busy"];
      }
      if (smart.on && smart.auto) return ["Tag already written - left as it is: " + what +
        (lk.spool.weight ? " · " + fmtW(lk.spool.weight) : "") + (lk.uid ? " · tag " + lk.uid : ""), "warn"];
      return ["Tag: " + what, "ok"];
    }
    return lk.blank ? ["Blank tag - ready to write", "ok"] : ["Tag seen, but couldn't read what's on it", ""];
  }
  if (lk && lk.state === "other") return ["A Snapmaker or Bambu Lab tag - these can't be written", ""];
  if (h.tag && isLoaded(h)) return ["Tag on this spool", ""];
  if (lk && lk.state === "none") return ["No tag seen on this head", "muted"];
  return ["", ""];
}
function whereText(w) {
  if (!w) return "";
  const parts = [];
  if ("spoolman" in w) parts.push(w.spoolman ? "In Spoolman " + w.spoolman : "Not in Spoolman");
  if ("simplyprint" in w) parts.push(w.simplyprint ? "In SimplyPrint " + w.simplyprint : "Not in SimplyPrint");
  return parts.join(" · ");
}
function tagIt(head, spool) {
  if (waiting) return;                    // a double tap writes once
  // the tag is right in front of the reader (a look just saw it), so this writes in a second or two
  loadedAtWrite = new Set([head]);    // no loading needed: "turn the spool" if it has moved away
  ask({ write_all: [{ head: head, overwrite: false, spool: spool }] });
}
function scanning() { return !!(view && view.peek && !/printing|paused/.test(view.state || "")); }
const selected = new Set([1]);
const changing = new Set();
const wipeLast = {}, wipeFailed = {};   // head -> the tag key last wiped / whose wipe timed out or failed
function wipeKey(h) { return h && h.looked ? h.looked.uid + "|" + JSON.stringify(h.looked.spool || null) : ""; }
const wipeTried = new Set();  // tags Auto wipe has already cleared (or tried to): tag + what was on it
function busyPrinting() { return /printing|paused/.test((view && view.state) || ""); }
const autoTried = new Set();  // tags Auto has already written (or tried to)   // heads where "change" put the Tag it guess away, to pick a spool by hand
const tiles = [];
function fmtW(w) { return w % 1000 ? w + " g" : w / 1000 + " kg"; }
// a head's weight: a.size = what a full one holds (step 1), a.weigh = part-used, weighed (step 2)
function sizeOf(a) { return a.weigh ? Math.max(a.size || 0, a.weight || 0) : (a.size || 0); }
function setWeight(a) { a.weight = a.weigh ? netWeight(a) : (a.size || 0); }
function spoolByName(name) { return (D.spools || []).find((s) => s.name === name); }
function drawHeads() {
  const heads = view && view.heads ? view.heads : [1, 2, 3, 4].map((h) => ({ head: h }));
  heads.forEach((h, i) => {
    let t = tiles[i];
    if (!t) {
      const el = document.createElement("div");
      el.className = "head"; el.setAttribute("role", "button");
      el.innerHTML = '<span class="tick">✓</span><div class="top"><div class="dot"></div><div style="min-width:0"><b>Head ' + h.head +
        '</b><div class="what"></div></div></div><div class="plan"></div>' +
        '<div class="wt"><div class="wlab">1 &middot; Spool size (when it was full)</div>' +
        '<button data-s="500">500 g</button><button data-s="1000">1 kg</button><button data-s="2000">2 kg</button>' +
        '<button data-s="o" title="Another size: type how much filament a full one holds">Other</button>' +
        '<input class="wsize" type="number" min="1" max="10000" placeholder="A full one holds ... grams of filament" hidden>' +
        '<div class="wlab">2 &middot; How much is on it now?</div>' +
        '<button data-f="full">Full</button>' +
        '<button data-f="part" title="Put the spool on scales: the empty reel is taken off, so the tag gets what is left">&#9878; Part-used</button>' +
        '<input class="wgross" type="number" min="1" max="12000" placeholder="Whole spool on the scales, reel and all, g" hidden>' +
        '<div class="wnote"></div></div>' +
        '<div class="state"></div><div class="where"></div>' +
        '<div class="tagit" hidden><button class="tagbtn"></button><div class="tagwhy"><span></span> · <button class="tagchg">change</button></div></div>' +
        '<button class="wipe" hidden title="Wipe the tag on this spool back to blank">Clear tag</button>' +
        '<div class="wipeask" hidden>' +
        '<button class="go2 only" data-u="0">Clear the tag</button><button class="go2 un" data-u="1"></button><button class="go2 del" data-u="d"></button>' +
        '<button data-u="x">Cancel</button></div><div class="used" hidden><b>This tag already has a spool on it</b>Nothing on it has been changed. ' +
        'Overwrite it, then give the spool a small turn so the tag passes the reader - no need to reload. ' +
        '<button class="ow">Overwrite this tag</button></div><div class="sync"></div><div class="bar"><i></i></div>';
      el.onclick = (e) => {
        if (e.target.closest(".ow")) { overwrite([h.head]); return; }
        if (e.target.closest(".wipe")) { t.ask = true; drawHeads(); return; }
        if (e.target.closest(".wipeask")) {
          const b = e.target.closest("button");
          if (b) { t.ask = false; if (b.dataset.u !== "x" && !waiting) { if (sound) audio(); loadedAtWrite.add(h.head); ask({ clear: { head: h.head, unlink: b.dataset.u === "d" ? "delete" : b.dataset.u === "1" } }); } drawHeads(); }
          return;
        }
        if (e.target.closest(".retry")) { const v = view && view.heads && view.heads[i]; if (v && v.sent) ask({ retry_send: v.sent.key }); return; }
        if (e.target.closest(".clear")) { delete assigned[h.head]; drawAll(); return; }
        if (e.target.closest(".tagchg")) {   // pick something else the usual way: just this head selected
          changing.add(h.head); selected.clear(); selected.add(h.head); drawAll();
          const sp = $("spools"); if (sp) sp.scrollIntoView({ behavior: "smooth", block: "center" });
          return;
        }
        if (e.target.closest(".tagbtn")) {
          const v = view && view.heads && view.heads[i];
          if (v && v.guess && !anyArmed()) { if (sound) audio(); tagIt(h.head, v.guess.spool); }
          return;
        }
        if (e.target.closest(".wt")) {  // this head's weight: never toggles the head
          const b = e.target.closest("button"), a = assigned[h.head];
          if (b && a && !b.disabled) {
            if (b.dataset.s === "o") { a.custom = true; a.size = Math.round(+t.gsize.value) || 0; setTimeout(() => t.gsize.focus(), 0); }
            else if (b.dataset.s) { a.custom = false; a.size = +b.dataset.s; }
            if (b.dataset.f) {
              a.weigh = b.dataset.f === "part";
              if (a.weigh) { a.gross = a.gross || 0; setTimeout(() => t.gross.focus(), 0); }
            }
            setWeight(a);
            drawAll();
          }
          return;
        }
        if (selected.has(h.head)) selected.delete(h.head); else selected.add(h.head);
        drawAll();
      };
      $("heads").appendChild(el);
      t = tiles[i] = { el, dot: el.querySelector(".dot"), what: el.querySelector(".what"), plan: el.querySelector(".plan"),
                       state: el.querySelector(".state"), bar: el.querySelector(".bar"), fill: el.querySelector(".bar i"), key: null,
                       wt: el.querySelector(".wt"), gsize: el.querySelector(".wt .wsize"), gross: el.querySelector(".wt .wgross"), sync: el.querySelector(".sync"), skey: "",
                       used: el.querySelector(".used"), wipe: el.querySelector(".wipe"), where: el.querySelector(".where"), tagit: el.querySelector(".tagit"), wask: el.querySelector(".wipeask"),
                       un: el.querySelector(".wipeask .un"), only: el.querySelector(".wipeask .only"), del: el.querySelector(".wipeask .del"), ask: false };
      t.gsize.oninput = () => {
        const a = assigned[h.head]; if (!a) return;
        a.size = Math.round(+t.gsize.value) || 0; setWeight(a); drawFooter(); drawWt(t, h.head);
      };
      t.gross.oninput = () => {
        const a = assigned[h.head]; if (!a) return;
        a.gross = Math.round(+t.gross.value) || 0; setWeight(a); drawFooter(); drawWt(t, h.head);
      };
    }
    t.el.classList.toggle("sel", selected.has(h.head));
    t.dot.textContent = h.head;
    t.dot.className = "dot" + (h.colour ? "" : " empty");
    t.dot.style.background = h.colour ? "#" + h.colour : "";
    t.dot.style.color = h.colour ? ink(h.colour) : "";
    t.what.textContent = "Loaded: " + ((isLoaded(h) && [h.brand, h.subtype, h.type].filter(Boolean).join(" ")) || (view && view.heads ? "nothing" : "..."));
    const a = assigned[h.head], sp = a && spoolByName(a.name);
    const jb = h.job, js = jb && !jb.clear && (jb.armed || h.used_tag) && jb.spool;   // a head waiting to write shows that spool
    const key = (sp ? sp.name + "/" + sp.colour : "") + "/" + isLoaded(h) +
      (js && !sp ? "/job/" + js.brand + js.type + (js.colour || js.color_hex) + js.weight : "");
    if (t.key !== key) {
      t.key = key;
      t.plan.innerHTML = sp ? '<span class="mini">' + spoolSvg(sp.colour) + '</span><span class="pl"><b>' + esc(label(sp)) + " " + esc(kind(sp)) +
        '</b><span class="wtxt"></span></span><button class="clear" title="Take it off">&times;</button>' +
        ''
        : js ? '<span class="mini">' + spoolSvg(js.colour || js.color_hex) + '</span><span class="pl"><b>' + esc((js.brand || "Generic") + " " +
            [js.subtype, js.type].filter(Boolean).join(" ")) + '</b>' + (js.weight ? fmtW(js.weight) : "") + '</span>'
        : '<span class="muted">' + (selected.has(h.head) ? "Now tap a spool below" : "Tap to choose a spool") + '</span>';
    } else if (!sp && !js) {
      t.plan.querySelector(".muted").textContent = selected.has(h.head) ? "Now tap a spool below" : "Tap to choose a spool";
    }
    drawWt(t, h.head);
    let j = h.job;
    if (j && !j.armed && dismissed[h.head] === jobKey(j)) j = null;   // cleared with Live's Clear
    const pct = j && j.pages ? Math.round(100 * j.pages_done / j.pages) : 0;
    let [txt, cls] = tagText(h);
    if (j && j.clear && j.armed) { txt = j.state === "writing" ? "Clearing " + pct + "%" : "Clearing - waiting for the reader"; cls = "busy"; }
    else if (j && j.clear && j.state === "done") { txt = "Tag cleared ✓ - it's blank"; cls = "ok"; }
    else if (j && j.armed) { txt = j.state === "writing" ? "Writing " + pct + "%" : loadedAtWrite.has(h.head) ? "Waiting for the reader" : "Waiting - load the spool"; cls = "busy"; }
    else if (j && j.state === "done") { txt = "Tag written ✓ " + [j.spool && j.spool.brand, j.spool && j.spool.type].filter(Boolean).join(" "); cls = "ok"; }
    else if (h.used_tag) { txt = ""; }
    else if (j && j.state === "failed") { txt = "Not written: " + j.message; cls = "bad"; }
    else if (j && j.state === "expired") { txt = "Timed out - tag never came past"; cls = "bad"; }
    if (txt === "Blank tag - ready to write" && h.guess && !assigned[h.head] && !anyArmed() && !changing.has(h.head)) txt = "Blank tag";   // the button says the rest
    if (cls === "warn" && t.warned !== txt) play("bad");     // a yellow warning: once, when it appears
    t.warned = cls === "warn" ? txt : "";
    t.state.textContent = txt; t.state.className = "state " + cls;
    t.where.textContent = whereText(h.where);
    if (!h.guess) changing.delete(h.head);                  // a new tag (or none): offer a guess again
    const g = !assigned[h.head] && !anyArmed() && !changing.has(h.head) && h.guess;
    t.tagit.hidden = !g;
    if (seenTag(h) && h.looked.uid) autoTried.delete(h.looked.uid);   // written (or wiped and rewritten): blank again later = write again
    if (g && smart.on && smart.auto && view && view.plugin && h.looked && h.looked.uid &&
        !autoTried.has(h.looked.uid) && !waiting) {
      autoTried.add(h.looked.uid);          // once per tag: a write that fails isn't tried again and again
      if (sound) audio();
      tagIt(h.head, g.spool);
    }
    const wk = wipeKey(h);
    if (h.looked && h.looked.state === "tag" && h.looked.blank && h.looked.uid)   // seen blank: a rewrite of it can be wiped again
      [...wipeTried].forEach((k) => { if (k.startsWith(h.looked.uid + "|")) wipeTried.delete(k); });
    if (wipeFailed[h.head] && (!seenTag(h) || wk !== wipeFailed[h.head])) {   // the failed tag has left: next time it's seen, try again
      wipeTried.delete(wipeFailed[h.head]); delete wipeFailed[h.head];
    }
    if (smart.on && smart.wipe && !busyPrinting() && seenTag(h) && h.looked.uid && view && view.plugin &&
        !anyArmed() && !waiting && !wipeTried.has(wk)) {
      wipeTried.add(wk);                    // once per tag: a clear that fails isn't tried again and again
      wipeLast[h.head] = wk;
      if (sound) audio(); loadedAtWrite.add(h.head);
      ask({ clear: { head: h.head, unlink: "wipe" } });
    }
    if (g) {
      t.tagit.querySelector(".tagbtn").textContent = "Tag it: " + label(g.spool) + " " + kind(g.spool) + " · " + fmtW(g.spool.weight);
      t.tagit.querySelector(".tagbtn").style.setProperty("--sw", "#" + g.spool.colour);
      t.tagit.querySelector(".tagwhy span").textContent = "From " + g.why;
    }
    if (h.used_tag && t.used.hidden) play("bad");          // "This tag already has a spool on it"
    t.used.hidden = !h.used_tag;
    const sOn = [(D.send || {}).spoolman && "Spoolman", (D.send || {}).simplyprint && "SimplyPrint"].filter(Boolean);
    const canWipe = !!(view && view.plugin && ((isLoaded(h) && (h.tag || (j && j.uid))) || seenTag(h)) && !(j && j.armed) && !anyArmed());
    if (!canWipe) t.ask = false;
    t.wipe.hidden = !canWipe || t.ask;
    t.wask.hidden = !t.ask;
    t.un.hidden = !sOn.length;
    t.un.textContent = "Clear and unlink (the spool stays in " + sOn.join(" + ") + ", without the tag)";
    t.only.hidden = !!sOn.length;            // with a place ticked, a blank tag still linked there only confuses
    t.only.textContent = "Clear the tag";
    const mk = h.made || {}, mine = [mk.spoolman && "Spoolman #" + mk.spoolman, mk.simplyprint && "SimplyPrint " + mk.simplyprint].filter(Boolean);
    t.del.hidden = !mine.length;
    t.del.textContent = "Wrong spool? Clear and delete " + mine.join(" + ");
    t.bar.style.visibility = j && (j.armed || j.state === "done") ? "visible" : "hidden";
    t.fill.style.width = (j && j.state === "done" ? 100 : pct) + "%";
    const res = h.sent ? h.sent.results : h.cleared ? h.cleared.results : null;
    const on = { spoolman: !!(D.send || {}).spoolman, simplyprint: !!(D.send || {}).simplyprint };   // only places still ticked
    const sk = res ? (h.cleared ? "c" : "") + JSON.stringify(res) + on.spoolman + on.simplyprint : "";
    if (t.skey !== sk) {
      t.skey = sk;
      const rs = res ? Object.entries(res).filter(([k]) => on[k]) : [];
      t.sync.innerHTML = rs.map(([k, r]) => '<span class="' + (r[0] ? "sok" : "sbad") + '" title="' + esc(r[1]) + '">' +
        // say what happened there, not just the name: a tick by "Spoolman" read as "it's in Spoolman" after a clear
        (h.cleared ? (r[0] ? "Removed from " : "Not removed from ") : (r[0] ? "Sent to " : "Not sent to ")) +
        (k === "spoolman" ? "Spoolman" : "SimplyPrint") + (r[0] ? " &#10003;" : " &#10007;") + '</span>').join("") +
        (rs.some(([k, r]) => !r[0]) && !h.cleared ? '<button class="retry">Retry</button>' : "");
    }
  });
}

// --- spools: tapping one puts it on every selected head
let spoolsKey = null;
function drawSpools() {
  const list = D.spools || [];
  const used = new Set(Object.values(assigned).map((a) => a.name));
  const key = JSON.stringify([list, [...used].sort()]);
  if (key === spoolsKey) return;      // nothing changed: leave the tiles alone (a tap on a head redraws everything)
  spoolsKey = key;
  $("spools").innerHTML = list.map((s, i) => '<div class="spool' + (used.has(s.name) ? " sel" : "") + '" data-i="' + i + '" role="button">' +
    spoolSvg(s.colour) + '<div class="brand">' + esc(label(s)) + '</div><div class="kind">' + esc(kind(s)) + '</div>' +
    '<button class="edit" data-e="' + i + '" title="Edit">&#9998;</button></div>').join("") +
    '<div class="spool add" id="add" role="button"><div class="plus">+</div><div>New spool</div></div>';
  $("spools").querySelectorAll("[data-i]").forEach((el) => el.onclick = (e) => {
    if (e.target.closest(".edit") || dragDone) { dragDone = false; return; }
    if (!selected.size) { $("hint").textContent = "Tap a head first (or several), then the spool."; return; }
    const s = list[+el.dataset.i];
    selected.forEach((h) => { const o = assigned[h]; assigned[h] = o ? Object.assign({}, o, { name: s.name }) : { name: s.name, size: 1000, weight: 1000, custom: false, weigh: false }; });
    drawAll();
  });
  $("spools").querySelectorAll("[data-e]").forEach((b) => b.onclick = () => openEditor(list[+b.dataset.e]));
  $("add").onclick = () => openEditor(null);
  $("spools").querySelectorAll("[data-i]").forEach(dragToMove);
}

// --- drag a spool to move it (his most-used ones up front); the order is saved with the spools
let dragDone = false;
function dragToMove(el) {
  el.onpointerdown = (e) => {
    if (e.button !== 0 || e.target.closest(".edit")) return;
    const x0 = e.clientX, y0 = e.clientY, box = $("spools");
    let moving = false, ghost = null, gx = 0, gy = 0;
    const move = (m) => {
      if (!moving) {
        if (Math.hypot(m.clientX - x0, m.clientY - y0) < 8) return;   // a tap stays a tap
        moving = true; el.classList.add("dragging"); box.classList.add("sorting");
        try { el.setPointerCapture(e.pointerId); } catch (_) {}
        // a ghost of the tile rides under the pointer, so it's plain he's picked it up
        const r = el.getBoundingClientRect();
        ghost = el.cloneNode(true); ghost.className = "spool ghost"; ghost.removeAttribute("data-i");
        ghost.style.width = r.width + "px"; ghost.style.height = r.height + "px";
        gx = x0 - r.left; gy = y0 - r.top;
        document.body.appendChild(ghost);
      }
      ghost.style.left = (m.clientX - gx) + "px"; ghost.style.top = (m.clientY - gy) + "px";
      const over = document.elementFromPoint(m.clientX, m.clientY);
      const t = over && over.closest("#spools [data-i]");
      if (!t || t === el) return;
      const tiles = [...box.querySelectorAll("[data-i]")];
      box.insertBefore(el, tiles.indexOf(t) > tiles.indexOf(el) ? t.nextSibling : t);
    };
    const up = () => {
      document.removeEventListener("pointermove", move); document.removeEventListener("pointerup", up);
      document.removeEventListener("pointercancel", up);
      if (!moving) return;
      if (ghost) ghost.remove();
      el.classList.remove("dragging"); box.classList.remove("sorting");
      dragDone = true; setTimeout(() => { dragDone = false; }, 0);   // the click this release makes isn't a tap
      const list = D.spools || [];
      const now = [...box.querySelectorAll("[data-i]")].map((t) => list[+t.dataset.i]).filter(Boolean);
      if (now.map((s) => s.name).join("\n") === list.map((s) => s.name).join("\n")) return;
      D.spools = now; drawSpools();
      ask({ order_spools: now.map((s) => s.name) });
    };
    document.addEventListener("pointermove", move); document.addEventListener("pointerup", up);
    document.addEventListener("pointercancel", up);
  };
}

// --- weight: each head has its own (1 kg to start), under the spool in its tile
function emptyOf(a) { const sp = a && spoolByName(a.name); return (sp && sp.empty_g) || 0; }
function netWeight(a) { const g = a.gross || 0, e = emptyOf(a); return g > e ? g - e : 0; }   // what's on the scales, less the empty spool
function drawWt(t, head) {
  const a = assigned[head];
  t.wt.style.display = a ? "flex" : "none";
  if (!a) return;
  if (!(a.size >= 0)) a.size = a.weight || 1000;   // a head set up before sizes came in
  setWeight(a);                                    // the spool's empty weight may have just been edited
  const hasSize = a.size >= 1 && a.size <= 10000;
  t.wt.querySelectorAll("button[data-s]").forEach((x) => x.classList.toggle("on",
    x.dataset.s === "o" ? !!a.custom : !a.custom && +x.dataset.s === a.size));
  t.wt.querySelectorAll("button[data-f]").forEach((x) => {
    x.disabled = !hasSize;                         // pick the size first
    x.classList.toggle("on", hasSize && (x.dataset.f === "part") === !!a.weigh);
  });
  t.gsize.hidden = !a.custom; t.gross.hidden = !a.weigh || !hasSize;
  if (a.custom && document.activeElement !== t.gsize) t.gsize.value = a.size || "";
  if (a.weigh && document.activeElement !== t.gross) t.gross.value = a.gross || "";
  const note = t.wt.querySelector(".wnote"), e = emptyOf(a);
  note.className = "wnote" + (!hasSize || (a.weigh && !e) ? " warn" : "");
  note.textContent = !hasSize ? "Type how much filament a full spool of this size holds, then pick Full or Part-used."
    : !a.weigh ? ""                          // the tile's own line already says what goes on the tag
    : !e ? "This spool has no empty-reel weight yet - edit the spool (pencil) to add it, or the reel is counted as filament."
    : "";
  const w = t.plan.querySelector(".wtxt");
  if (w) w.textContent = a.weight < 1 ? "weight?" : a.weigh && sizeOf(a) > a.weight ? fmtW(a.weight) + " left of " + fmtW(sizeOf(a)) : fmtW(a.weight);
}

// --- the big button: write every head that has a spool, or stop them all
function anyArmed() { return !!(view && view.heads && view.heads.some((h) => h.job && h.job.armed)); }
function drawOwall() {
  const u = usedHeads();
  $("owall").hidden = u.length < 2;
  $("owall").textContent = "Overwrite all " + u.length + " tags";
}
function drawFooter() {
  drawOwall();
  const w = $("write"), heads = Object.keys(assigned).map(Number).sort();
  if (anyArmed()) {
    const busy = view.heads.filter((h) => h.job && h.job.armed).map((h) => h.head);
    w.className = "big stop"; w.disabled = false; w.textContent = "Stop";
    const toLoad = busy.filter((h) => !loadedAtWrite.has(h)), toTurn = busy.filter((h) => loadedAtWrite.has(h));
    $("hint").textContent = (toLoad.length ? "Load the spool" + (toLoad.length > 1 ? "s on heads " + toLoad.join(", ") + " - one at a time is fine." : " on head " + toLoad[0] + ".") +
      " Each tag is written as its spool feeds in. " : "") +
      (toTurn.length ? "Head" + (toTurn.length > 1 ? "s " + toTurn.join(", ") : " " + toTurn[0]) + ": the reader is looking now." : "");
    return;
  }
  w.className = "big go";
  const okWeight = heads.every((h) => assigned[h].weight >= 1 && assigned[h].weight <= 10000);
  w.disabled = !(heads.length && view && view.plugin && okWeight);
  w.textContent = heads.length > 1 ? "Write " + heads.length + " tags" : "Write tag";
  // Never a grey button with no reason: the line beside it always says what to do next.
  const noWriter = !(view && view.plugin);
  $("hint").textContent = noWriter ? "Write tag needs the printer: can't reach the Spool Tags Writer on " + ($("printer") && $("printer").selectedOptions[0] ? $("printer").selectedOptions[0].textContent : "the printer") +
      ". Check it's switched on and on the network, and that Spool Tags Writer is installed in Bespok3d."
    : !heads.length ? (smart.on && smart.wipe ? "Auto wipe is on: load a tagged spool and it's wiped by itself. To write tags, untick Auto wipe under Smart tag."
      : "Tap a head (or several), then tap the spool that goes on it.")
    : !okWeight ? "Pick the spool size (or, if part-used, weigh it) on head " + heads.filter((h) => !(assigned[h].weight >= 1 && assigned[h].weight <= 10000)).join(", ") + "."
    : "Writes heads " + heads.join(", ") + ". Press Write, then load the spools - each writes its own tag as it feeds in.";
  $("hint").classList.toggle("why", w.disabled);
}
$("write").onclick = () => {
  if (sound) audio();
  if (anyArmed()) { ask({ stop_all: true }); return; }
  const jobs = Object.keys(assigned).map(Number).sort().map((h) => {
    const a = assigned[h], sp = spoolByName(a.name);
    return sp && { head: h, overwrite: false, spool: { brand: sp.brand, type: sp.type, subtype: sp.subtype,
      colour: sp.colour, temp: sp.temp, bed: sp.bed, weight: a.weight, size: sizeOf(a), empty_g: sp.empty_g || 0,
      cost: sp.cost_kg ? Math.round(sp.cost_kg * sizeOf(a) / 10) / 100 : 0, td: sp.td || 0, preset: sp.name } };
  }).filter(Boolean);
  if (!jobs.length) return;
  loadedAtWrite = new Set(jobs.map((j) => j.head).filter((h) => isLoaded(view && view.heads && view.heads[h - 1])));
  ask({ write_all: jobs });
  Object.keys(assigned).forEach((h) => delete assigned[h]);
  drawAll();
};
function usedHeads() { return view && view.heads ? view.heads.filter((h) => h.used_tag).map((h) => h.head) : []; }
function overwrite(heads) {
  if (sound) audio();
  heads.forEach((h) => loadedAtWrite.add(h));   // the spool is already on: it only needs a turn
  ask({ overwrite: heads });
}
$("owall").onclick = () => overwrite(usedHeads());
$("holders").onclick = () => ask({ open_holders: true });
if (!D.holders) { $("holders").hidden = true; $("holders2").hidden = true; }
// --- first-time setup: two checks, until "Don't show this again"
function drawSetup() {
  const v = view, known = v && v.heads;
  $("plugstate").className = known ? (v.plugin ? "found" : "notfound") : "";
  $("plugstate").textContent = !known ? "" : v.plugin ? "\u2713 Found on your printer." : "Not on this printer yet.";
  if (known && v.plugin && !$("ok1").dataset.touched) $("ok1").checked = true;
  $("c1").classList.toggle("done", $("ok1").checked); $("c2").classList.toggle("done", $("ok2").checked);
  $("setupgo").textContent = $("ok1").checked && $("ok2").checked ? "Let's go" : "Skip for now";
}
$("ok1").onchange = () => { $("ok1").dataset.touched = "1"; drawSetup(); };
$("ok2").onchange = drawSetup;
$("holders2").onclick = (e) => { e.preventDefault(); ask({ open_holders: true }); };
$("setupgo").onclick = () => {
  if ($("never").checked) ask({ setup_hide: true });
  $("setup").hidden = true;
};
if (D.setup) { $("setup").hidden = false; drawSetup(); }
$("allheads").onclick = () => {
  if (selected.size === 4) selected.clear(); else [1, 2, 3, 4].forEach((h) => selected.add(h));
  drawAll();
};
function drawAll() { drawHeads(); drawSpools(); drawFooter(); $("allheads").textContent = selected.size === 4 ? "Clear" : "Select all"; }

// --- the spool editor
const SWATCHES = ["FFFFFF", "000000", "808080", "C0C0C0", "E5484D", "F97316", "FACC15", "22C55E", "14B8A6", "3B82F6", "8B5CF6", "EC4899", "8B5A2B", "D4AF37"];
let lastColourAsked = null;
function edPreview() {
  const s = edValues();
  if (!$("ed").hidden && edColour !== lastColourAsked) { lastColourAsked = edColour; askLookup(); }
  $("edpic").innerHTML = spoolSvg(edColour);
  $("edname").textContent = label(s); $("edkind").textContent = kind(s) || "Pick a material";
  $("colours").querySelectorAll("[data-c]").forEach((b) => b.classList.toggle("on", b.dataset.c === edColour));
  if (document.activeElement !== $("hexc")) { $("hexc").value = "#" + edColour; $("hexc").classList.remove("bad"); }
}
function edValues() {
  return { name: $("name").value.trim(), brand: $("brand").value.trim(), type: $("type").value.trim().toUpperCase(),
           subtype: $("subtype").value.trim(), colour: edColour, temp: +$("temp").value || 0, bed: +$("bed").value || 0,
           cost_kg: +$("costkg").value || 0, empty_g: Math.round(+$("emptyg").value) || 0,
           td: Math.round(+$("td").value * 10) / 10 || 0 };
}
$("colours").innerHTML = SWATCHES.map((c) => '<button data-c="' + c + '" style="background:#' + c + '" title="#' + c + '"></button>').join("") +
  '<input type="color" id="pickc" title="Any colour">' +
  '<input type="text" id="hexc" maxlength="24" spellcheck="false" placeholder="#FF8800 or orange" title="Type a colour code (#RRGGBB) or a colour name">';
function parseColour(txt) {  // "#ff8800", "FF8800", "#f80", "FF8800FF" or a colour name -> "FF8800" (null if it isn't one)
  const t = String(txt || "").trim();
  if (!t) return null;
  let m = t.replace(/^#/, "");
  if (/^[0-9a-f]{3}$/i.test(m)) m = m.split("").map((c) => c + c).join("");
  if (/^[0-9a-f]{6}([0-9a-f]{2})?$/i.test(m)) return m.slice(0, 6).toUpperCase();
  if (!/^[a-z ]+$/i.test(t)) return null;
  const el = document.createElement("span");
  el.style.color = t.replace(/\s+/g, "");
  if (!el.style.color) return null;
  document.body.appendChild(el);
  const n = getComputedStyle(el).color.match(/\d+/g);
  el.remove();
  return n ? n.slice(0, 3).map((x) => (+x).toString(16).padStart(2, "0")).join("").toUpperCase() : null;
}
$("colours").querySelectorAll("[data-c]").forEach((b) => b.onclick = () => { edWord = ""; edColour = b.dataset.c; $("pickc").value = "#" + edColour.toLowerCase(); edPreview(); });
$("pickc").oninput = () => { edWord = ""; edColour = $("pickc").value.replace("#", "").toUpperCase(); edPreview(); };
$("hexc").oninput = () => {
  const c = parseColour($("hexc").value);
  $("hexc").classList.toggle("bad", !c && $("hexc").value.trim() !== "");
  if (c) { edWord = /^[a-z ]+$/i.test($("hexc").value.trim()) ? $("hexc").value.trim() : ""; edColour = c; $("pickc").value = "#" + c.toLowerCase(); edPreview(); }
};
$("hexc").onblur = () => { $("hexc").classList.remove("bad"); $("hexc").value = "#" + edColour; };
["brand", "type", "subtype", "name"].forEach((k) => $(k).addEventListener("input", edPreview));
// --- filling in from your saved empty weights and SpoolmanDB: only empty fields, or ones it filled itself
const AUTO = ["temp", "bed", "emptyg"];
AUTO.forEach((k) => $(k).addEventListener("input", () => { delete $(k).dataset.auto; if (k === "emptyg") { $("emptyhow").textContent = ""; } }));
let lookupId = 0, lookupTimer = null, lastLookup = null, dbOff = false, edWord = "";   // edWord: a colour typed as a name ("silver")
function fillAuto(k, v, src) {
  const el = $(k);
  if (!v || (el.value && !el.dataset.auto)) return false;   // something you typed (or a preset) stays
  el.value = v; el.dataset.auto = src || "1"; return true;
}
function askLookup() {
  clearTimeout(lookupTimer);
  lookupTimer = setTimeout(() => {
    const s = edValues();
    if (!s.brand || !s.type) { $("dbline").hidden = true; return; }
    ask({ lookup: { id: ++lookupId, brand: s.brand, type: s.type, subtype: s.subtype, colour: edColour, colour_name: edWord || (colourName(edColour)[0] === "#" ? "" : colourName(edColour)) } });
  }, 450);
}
function applyDb(r, mine) {
  const filled = [];
  if (r && fillAuto("temp", r.t, "db")) filled.push("nozzle " + r.t + "°");
  if (r && fillAuto("bed", r.bt, "db")) filled.push("bed " + r.bt + "°");
  if (!mine && r && r.e && fillAuto("emptyg", r.e, "db")) { filled.push("empty spool " + r.e + " g"); $("emptyhow").textContent = "from SpoolmanDB - weigh one to be sure"; $("emptyhow").className = "guess"; }
  return filled;
}
function applyLookup(lk) {
  if (lk.id !== lookupId || $("ed").hidden) return;
  lastLookup = lk;
  const mine = lk.empty;
  if (mine && fillAuto("emptyg", mine.g)) { $("emptyhow").textContent = mine.exact ? "from " + mine.how : mine.how.charAt(0).toUpperCase() + mine.how.slice(1) + " - weigh it to be sure"; $("emptyhow").className = mine.exact ? "" : "guess"; }
  if (dbOff) { $("dbline").hidden = true; return; }        // you said Don't use: your own empty weight only
  const best = lk.db && lk.db[0];
  const filled = applyDb(best, mine);
  $("dbpick").innerHTML = (lk.db || []).map((r, i) => '<option value="' + i + '">' + esc(r.b + " " + r.n + " (" + r.m + ")") + '</option>').join("");
  $("dbpick").hidden = !(lk.db && lk.db.length > 1);
  $("dbsaid").textContent = lk.db_error ? "SpoolmanDB: " + lk.db_error
    : best ? "From SpoolmanDB: " + best.b + " " + best.n + (filled.length ? " - filled " + filled.join(", ") : "") + (lk.db.length > 1 ? ". Or pick another:" : "")
    : "SpoolmanDB has nothing for " + edValues().brand + " " + edValues().type + ".";
  $("dbno").hidden = !best;
  $("dbline").hidden = false;
}
function dontUseDb() {
  dbOff = true;
  AUTO.forEach((k) => {
    if ($(k).dataset.auto !== "db") return;              // yours, or your own saved empty weight: kept
    $(k).value = ""; delete $(k).dataset.auto;
    if (k === "emptyg") $("emptyhow").textContent = "";
  });
  $("dbline").hidden = true;
}
$("dbno").onclick = dontUseDb;
["brand", "type"].forEach((k) => $(k).addEventListener("input", () => { dbOff = false; }));
$("dbpick").onchange = () => {
  const r = lastLookup && lastLookup.db[+$("dbpick").value];
  if (!r) return;
  AUTO.forEach((k) => { if ($(k).dataset.auto === "db") { $(k).value = ""; delete $(k).dataset.auto; } });  // the last pick's go
  const filled = applyDb(r, lastLookup.empty);
  $("dbsaid").textContent = "From SpoolmanDB: " + r.b + " " + r.n + (filled.length ? " - filled " + filled.join(", ") : "") + ". Or pick another:";
};
["brand", "type", "subtype"].forEach((k) => $(k).addEventListener("input", askLookup));
function openEditor(s) {
  editing = s ? s.name : null;
  $("edtitle").textContent = s ? "Edit spool" : "New spool";
  $("eddel").style.visibility = s ? "visible" : "hidden";
  const v = s || { brand: "", type: "", subtype: "", colour: "FFFFFF", temp: 0, bed: 0, cost_kg: 0, name: "" };
  $("brand").value = v.brand; $("type").value = v.type; $("subtype").value = v.subtype; $("name").value = s ? s.name : "";
  $("temp").value = v.temp || ""; $("bed").value = v.bed || ""; $("costkg").value = v.cost_kg || ""; $("emptyg").value = v.empty_g || ""; $("td").value = v.td || "";
  edColour = (v.colour || "FFFFFF").toUpperCase(); $("pickc").value = "#" + edColour.toLowerCase();
  AUTO.forEach((k) => delete $(k).dataset.auto); $("emptyhow").textContent = ""; $("dbline").hidden = true; lastLookup = null; lastColourAsked = null; dbOff = false;
  $("search").value = ""; $("hits").hidden = true; $("ed").hidden = false; edPreview();
  (s ? $("brand") : $("search")).focus();
  ask({ fresh_filaments: true });          // a preset changed in OrcaSlicer since the tab opened
}
$("search").oninput = () => {
  const q = $("search").value.trim().toLowerCase();
  if (!q) { $("hits").hidden = true; return; }
  const items = D.filaments.filter((f) => (f.name + " " + f.brand + " " + f.type).toLowerCase().includes(q)).slice(0, 12);
  $("hits").innerHTML = items.length ? items.map((f) => '<button data-f="' + D.filaments.indexOf(f) + '"><span class="sw" style="background:#' +
    (f.colour || "ffffff") + '"></span>' + esc(f.name) + '<small>' + esc(f.project ? "in this project" : f.type) + '</small></button>').join("")
    : '<div class="muted" style="padding:10px 12px">No match - just type the details below.</div>';
  $("hits").hidden = false;
  $("hits").querySelectorAll("[data-f]").forEach((b) => b.onclick = (e) => {
    e.preventDefault();
    const f = D.filaments[+b.dataset.f];
    $("brand").value = f.brand; $("type").value = f.type; $("subtype").value = f.subtype;
    $("temp").value = f.temp || ""; $("bed").value = f.bed || ""; if (f.cost_kg) $("costkg").value = f.cost_kg;
    ["temp", "bed"].forEach((k) => { if ($(k).value) delete $(k).dataset.auto; }); askLookup();
    if (f.colour) { edColour = f.colour.toUpperCase(); $("pickc").value = "#" + f.colour.toLowerCase(); }
    $("search").value = f.name; $("hits").hidden = true; edPreview();
  });
};
$("edcancel").onclick = () => { why = "Cancel"; $("ed").hidden = true; };
let downOn = null;   // where the mouse was pressed: a press in a field let go outside the box must not close it
document.addEventListener("mousedown", (e) => { downOn = e.target; }, true);
$("ed").onclick = (e) => { if (e.target === $("ed") && downOn === $("ed")) { why = "clicked outside the box"; $("ed").hidden = true; } };
$("edsave").onclick = () => {
  const s = edValues();
  if (!s.type) { $("type").focus(); $("type").style.borderColor = "var(--bad)"; return; }
  $("type").style.borderColor = "";
  if (!s.name) s.name = [s.brand, s.subtype, s.type].filter(Boolean).join(" ") + " " + colourName(edColour);
  if (editing && editing.toLowerCase() !== s.name.toLowerCase()) ask({ delete_spool: editing, save_spool: s }); else ask({ save_spool: s });
  chosen = s.name; why = "Save"; $("ed").hidden = true;
};
$("eddel").onclick = () => {
  if ($("eddel").textContent !== "Sure? Delete") { $("eddel").textContent = "Sure? Delete"; return; }
  $("eddel").textContent = "Delete";
  if (chosen === editing) chosen = null;
  ask({ delete_spool: editing }); why = "Delete"; $("ed").hidden = true;
};
function colourName(hex) {
  const names = { FFFFFF: "White", "000000": "Black", "808080": "Grey", C0C0C0: "Silver", E5484D: "Red", F97316: "Orange", FACC15: "Yellow",
                  "22C55E": "Green", "14B8A6": "Teal", "3B82F6": "Blue", "8B5CF6": "Purple", EC4899: "Pink", "8B5A2B": "Brown", D4AF37: "Gold" };
  return names[hex] || "#" + hex;
}
// --- recorder for the "editor closes by itself" report: writes to spool_tags.log, nothing else
const dbg = (what) => { try { window.orca.postMessage({ debug: what }); } catch (e) {} };
dbg("page loaded");
window.addEventListener("pagehide", () => dbg("page closing"));
window.addEventListener("blur", () => { if (!$("ed").hidden) dbg("window lost focus while editing"); });
window.addEventListener("focus", () => {
  if ($("ed").hidden) return;
  dbg("window got focus back"); ask({ fresh_filaments: true });   // back from editing a preset in OrcaSlicer
});
document.addEventListener("keydown", (e) => {
  if (!$("ed").hidden) dbg("key down: code=" + e.code + " key=" + (e.target.type === "password" ? "?" : e.key) + " in " + (e.target.id || e.target.tagName));
}, true);
var why = "";
new MutationObserver(() => { dbg("editor " + ($("ed").hidden ? "CLOSED by " + (why || "UNKNOWN") : "opened")); why = ""; }).observe($("ed"), { attributes: true, attributeFilter: ["hidden"] });
document.addEventListener("keydown", (e) => { if (e.key === "Escape") { why = "Esc"; $("ed").hidden = true; $("st").hidden = true; $("proj").hidden = true; $("setup").hidden = true; } });

// --- live feed and sounds: every change the printer reports, as it happens
let sound = D.sound !== false, volume = (typeof D.volume === "number") ? D.volume : 100, actx = null;
function drawSound() {
  $("sound").classList.toggle("on", sound); $("sound").innerHTML = (sound ? "&#128266; Sound on" : "&#128264; Sound off");
  $("vol").value = volume; $("vol").disabled = !sound; $("vol").title = "Volume " + volume + "%";
}
function audio() {  // browsers only make sound after a click, so this is first called from one
  if (!actx) { try { actx = new (window.AudioContext || window.webkitAudioContext)(); } catch (e) { actx = null; } }
  if (actx && actx.state === "suspended") actx.resume();
  return actx;
}
function tone(freq, start, len, type) {
  const a = audio(); if (!a) return;
  const o = a.createOscillator(), g = a.createGain(), t = a.currentTime + start;
  o.type = type || "sine"; o.frequency.value = freq; o.connect(g); g.connect(a.destination);
  g.gain.setValueAtTime(0.0001, t); g.gain.exponentialRampToValueAtTime(0.35, t + 0.02); g.gain.exponentialRampToValueAtTime(0.0001, t + len);
  o.start(t); o.stop(t + len + 0.05);
}
function bell(freq, start, len, vol) {  // a soft bell: a sine and its bell-like overtones, struck then fading
  const a = audio(); if (!a) return;
  const t = a.currentTime + start, out = a.createGain();
  out.gain.value = (vol || 0.28) * volume / 100; out.connect(a.destination);
  [[1, 1, 1], [2.0, 0.28, 0.55], [3.0, 0.10, 0.35], [4.2, 0.05, 0.22]].forEach(([mult, amp, life]) => {
    const o = a.createOscillator(), g = a.createGain(), end = t + len * life;
    o.type = "sine"; o.frequency.value = freq * mult; o.connect(g); g.connect(out);
    g.gain.setValueAtTime(0.0001, t); g.gain.exponentialRampToValueAtTime(amp, t + 0.006);
    g.gain.exponentialRampToValueAtTime(0.0001, end);
    o.start(t); o.stop(end + 0.05);
  });
}
const BELLS = {   // made-up bells, only if a sound file below will not play
  found: () => { bell(1318.5, 0, 1.1); },
  done: () => { bell(1046.5, 0, 1.0); bell(1318.5, .16, 1.1); bell(1568, .32, 1.6); },
  bad: () => { bell(523.25, 0, .9, .3); bell(415.3, .28, 1.3, .3); },
};
// Sound effects from Uppbeat (uppbeat.io), used under LayerLab's Uppbeat licence:
//   found = "Notification bell - classic ding" by Bosnow
//   done  = "Bell ding - correct!" by Jam FX
//   bad   = "Digital UI - decline alert" by Vadi Sound
const SFX_GAIN = { found: 0.85, done: 0.7, bad: 0.6 };  // evened out by measuring: peaks about 0.26-0.49
const buffers = {};
function loadSfx(kind) {   // decoded once, the first time it is needed
  const a = audio(); if (!a || !D.sfx || !D.sfx[kind]) return Promise.resolve(null);
  if (!buffers[kind]) {
    const bin = atob(D.sfx[kind]), bytes = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
    buffers[kind] = new Promise((ok) => a.decodeAudioData(bytes.buffer, ok, () => ok(null))).catch(() => null);
  }
  return buffers[kind];
}
function sfx(kind) {
  const a = audio();
  loadSfx(kind).then((buf) => {
    if (!buf || !a) { BELLS[kind](); return; }
    const s = a.createBufferSource(), g = a.createGain();
    s.buffer = buf; g.gain.value = SFX_GAIN[kind] * volume / 100; s.connect(g); g.connect(a.destination); s.start();
  });
}
const SOUNDS = { found: () => sfx("found"), done: () => sfx("done"), bad: () => sfx("bad") };
function play(kind) { if (sound) SOUNDS[kind](); }
// A tag has been seen: a quick, soft two-note "bip-bip" (like a card reader), not a bell.
function detected() {
  if (!sound) return;
  const a = audio(); if (!a) return;
  [[1318.5, 0], [1760, 0.09]].forEach(([f, t0]) => {
    const o = a.createOscillator(), g = a.createGain(), t = a.currentTime + t0;
    o.type = "sine"; o.frequency.value = f;
    g.gain.setValueAtTime(0, t); g.gain.linearRampToValueAtTime(0.16 * volume / 100, t + 0.008);
    g.gain.exponentialRampToValueAtTime(0.0005, t + 0.11);
    o.connect(g); g.connect(a.destination); o.start(t); o.stop(t + 0.13);
  });
}
// While a tag is being written: a gentle "loading" sound - soft rounded notes stepping up a
// pentatonic scale, about three a second, quiet, until the write ends.
let scratch = null;
const LOAD_NOTES = [523.25, 587.33, 659.25, 783.99, 880];
function loadNote(a, i) {
  const o = a.createOscillator(), g = a.createGain(), t = a.currentTime;
  o.type = "sine"; o.frequency.value = LOAD_NOTES[i % LOAD_NOTES.length];
  g.gain.setValueAtTime(0, t); g.gain.linearRampToValueAtTime(0.07 * volume / 100, t + 0.02);
  g.gain.exponentialRampToValueAtTime(0.0005, t + 0.32);
  o.connect(g); g.connect(a.destination); o.start(t); o.stop(t + 0.35);
}
function scratchOn() {
  if (!sound || scratch) return;
  const a = audio(); if (!a) return;
  let i = 0; loadNote(a, i++);
  scratch = setInterval(() => { if (!sound) { scratchOff(); return; } loadNote(a, i++); }, 340);
}
function scratchOff() {
  if (!scratch) return;
  clearInterval(scratch); scratch = null;
}
let smart = D.smart || { on: true, rules: ["printer", "project", "last"] };
function drawSmart() {
  const n = smart.on ? smart.rules.length + (smart.wipe ? 1 : 0) : 0;
  $("smart").classList.toggle("on", n > 0);
  $("smart").innerHTML = "&#10024; Smart tag " + (n ? (smart.wipe ? "wipe" : smart.auto ? "auto" : "on") : "off");
  $("smartauto").checked = !!smart.auto; $("smartauto").disabled = !smart.on;
  $("smartwipe").checked = !!smart.wipe; $("smartwipe").disabled = !smart.on;
  $("smarton").checked = smart.on;
  $("smartbox").classList.toggle("off", !smart.on);
  document.querySelectorAll("#smartbox [data-rule]").forEach((c) => { c.checked = smart.rules.includes(c.dataset.rule); c.disabled = !smart.on; });
}
function saveSmart() {
  smart = { on: $("smarton").checked,
            rules: [...document.querySelectorAll("#smartbox [data-rule]")].filter((c) => c.checked).map((c) => c.dataset.rule),
            auto: $("smartauto").checked, wipe: $("smartwipe").checked };
  drawSmart(); drawFooter(); ask({ smart: smart });
}
$("smart").onclick = () => { $("smartbox").hidden = !$("smartbox").hidden; };
$("smartdone").onclick = () => { $("smartbox").hidden = true; };
$("smarton").onchange = saveSmart;
$("smartauto").onchange = () => { if ($("smartauto").checked) $("smartwipe").checked = false; saveSmart(); };
$("smartwipe").onchange = () => { if ($("smartwipe").checked) $("smartauto").checked = false; saveSmart(); };
document.querySelectorAll("#smartbox [data-rule]").forEach((c) => { c.onchange = saveSmart; });
drawSmart();
$("sound").onclick = () => { sound = !sound; if (!sound) scratchOff(); drawSound(); if (sound) { audio(); SOUNDS.done(); } ask({ sound: sound }); };
$("vol").oninput = () => { volume = +$("vol").value; $("vol").title = "Volume " + volume + "%"; };
$("vol").onchange = () => { volume = +$("vol").value; audio(); SOUNDS.done(); ask({ volume: volume }); };  // let go: hear it, keep it
drawSound();
const seen = {};   // head -> last thing logged for it
const dismissed = {};   // head -> the finished job Live's Clear took off its card
function jobKey(j) { return j ? [j.state, j.message, j.uid || "", j.pages_done].join("|") : ""; }
function logLine(head, text, cls) {
  const d = new Date(), tt = d.toTimeString().slice(0, 8);
  const el = document.createElement("div");
  el.innerHTML = '<span class="t">' + tt + '</span>  Head ' + head + ': <span class="' + (cls ? "lg-" + cls : "") + '">' + esc(text) + '</span>';
  const box = $("log"), atEnd = box.scrollTop + box.clientHeight >= box.scrollHeight - 4;
  box.appendChild(el);
  while (box.children.length > 300) box.removeChild(box.firstChild);
  if (atEnd) box.scrollTop = box.scrollHeight;
}
function feed(v) {
  if (!v || !v.heads) return;
  v.heads.forEach((h) => {
    const j = h.job, prev = seen[h.head];
    if (!j) { seen[h.head] = null; if (!v.heads.some((x) => x.job && x.job.state === "writing")) scratchOff(); return; }
    const key = j.state + "|" + j.message + "|" + j.pages_done;
    if (prev && prev.key === key) return;
    const was = prev ? prev.state : null;
    if (prev === undefined && !j.armed) { seen[h.head] = { key, state: j.state }; return; }  // old news from before the window opened
    let cls = "";
    if (j.state === "writing" && was !== "writing") { cls = "go"; detected(); scratchOn(); }   // tag seen: a bip-bip, then the soft loading sound
    if (j.state === "done" && was !== "done") { play("done"); cls = "ok"; }
    if ((j.state === "failed" || j.state === "expired") && was !== j.state) { play("bad"); cls = "bad"; if (j.clear && wipeLast[h.head]) wipeFailed[h.head] = wipeLast[h.head]; }
    if (j.state !== "writing") scratchOff();
    const pct = j.pages ? Math.round(100 * j.pages_done / j.pages) : 0;
    if (h.used_tag) { cls = "bad"; }
    const said = h.used_tag ? "This tag already has a spool on it - nothing changed. Press Overwrite to replace it." : j.message || { waiting: "Waiting for the tag", writing: "Writing", done: "Written", failed: "Not written",
                                 expired: "Timed out", stopped: "Stopped" }[j.state] || j.state;
    logLine(h.head, (j.state === "writing" ? pct + "% - " : "") + said, cls);
    seen[h.head] = { key, state: j.state };
  });
  v.heads.forEach((h) => {
    if (!h.sent) return;
    Object.entries(h.sent.results).forEach(([k, r]) => {
      const id = h.sent.key + "|" + k, line = (r[0] ? "Sent: " : "Not sent: ") + r[1];
      if (sentSeen[id] === line) return;
      const fresh = sentSeen[id] !== undefined || !firstView;
      sentSeen[id] = line;
      if (fresh) { logLine(h.head, line, r[0] ? "ok" : "bad"); if (!r[0]) play("bad"); }
    });
  });
  firstView = false;
}
const sentSeen = {};
let firstView = true;

// --- talking to the add-on
window.orca.onMessage((msg) => {
  waiting = false; view = msg;
  if (msg.lookup) applyLookup(msg.lookup);
  if (projAsked && msg.reply_to === projAsked) { projAsked = 0; drawProject(msg.project, msg.error); }
  if (msg.filaments) { D.filaments = msg.filaments; if (!$("hits").hidden) $("search").oninput(); }
  if (msg.error && msg.error !== $("err").textContent) play("bad");   // a new error at the top: once
  $("err").textContent = msg.error || "";
  feed(msg);
  if (msg.send) { D.send = msg.send; drawSendBtn(); if (!$("st").hidden) drawNotes(); }
  if (!$("setup").hidden) drawSetup();
  if (msg.test) { const el = $(msg.test.target === "spoolman" ? "smsaid" : "spsaid"); el.textContent = msg.test.text; el.className = "said " + (msg.test.ok ? "ok" : "bad"); }
  if (msg.spools && JSON.stringify(msg.spools) !== JSON.stringify(D.spools)) {
    D.spools = msg.spools;
    if (chosen && !D.spools.some((s) => s.name === chosen)) chosen = null;
    drawSpools();
  }
  drawHeads(); drawFooter();
});

// --- Send to: Spoolman / SimplyPrint
// the Bridge on this U1 for the place that's switched on, if it isn't doing its part (not when unknown)
function bridgeTrouble() {
  const s = D.send || {}, b = s.bridges || {};
  const place = s.spoolman ? "spoolman" : s.simplyprint ? "simplyprint" : "";
  const n = place && b[place];
  return n && !n.good && n.state !== "unknown" ? n : null;
}
function drawSendBtn() {
  const s = D.send || {}, on = [s.spoolman && "Spoolman", s.simplyprint && "SimplyPrint"].filter(Boolean);
  const bad = bridgeTrouble();
  $("sendbtn").textContent = "Send to: " + (on.length ? on.join(" + ") : "off") + (bad ? " \u26a0" : "");
  $("sendbtn").title = bad ? bad.text : "Add each newly tagged spool to Spoolman or SimplyPrint";
  $("sendbtn").classList.toggle("on", on.length > 0);
  $("sendbtn").classList.toggle("warnb", !!bad);
}
document.querySelectorAll(".needs .x").forEach((b) => b.onclick = (e) => {
  e.preventDefault(); const n = b.parentNode; n.classList.add("closed"); ask({ close_note: n.dataset.note });
});
document.querySelectorAll(".needs .get").forEach((b) => b.onclick = (e) => { e.preventDefault(); ask({ get_sp_bridge: true }); });
function drawNotes() {
  const s = D.send || {}, shut = s.notes_closed || [], b = s.bridges || {};
  document.querySelectorAll(".needs").forEach((n) => {
    const note = b[n.dataset.place] || { state: "unknown", good: false, get: n.dataset.place === "simplyprint" };
    if (note.text) n.querySelector(".t").textContent = note.text;
    n.dataset.note = n.dataset.place + ":" + note.state;
    n.classList.toggle("good", !!note.good);
    const get = n.querySelector(".get");
    if (get) get.hidden = !note.get;
    n.classList.toggle("closed", !note.good && shut.includes(n.dataset.note));
  });
}
function stBoxes() { drawNotes(); $("smbox").classList.toggle("off", !$("smon").checked); $("spbox").classList.toggle("off", !$("spon").checked); }
function stValues() {
  return { spoolman: $("smon").checked, spoolman_url: $("smurl").value.trim(), location: $("smloc").value.trim(),
           simplyprint: $("spon").checked, sp_company: $("spco").value.trim(), sp_key: $("spkey").value.trim() };
}
$("sendbtn").onclick = () => {
  const s = D.send || {};
  $("smon").checked = !!s.spoolman; $("smurl").value = s.spoolman_url || ""; $("smloc").value = s.location || "";
  $("spon").checked = !!s.simplyprint; $("spco").value = s.sp_company || ""; $("spkey").value = "";
  $("spkey").placeholder = s.sp_key_set ? "saved - leave blank to keep it" : "paste your API key";
  $("smsaid").textContent = ""; $("spsaid").textContent = ""; stBoxes(); $("st").hidden = false;
};
$("smon").onchange = () => { if ($("smon").checked) $("spon").checked = false; stBoxes(); };
$("spon").onchange = () => { if ($("spon").checked) $("smon").checked = false; stBoxes(); };
$("smtest").onclick = () => { $("smsaid").textContent = "Checking..."; $("smsaid").className = "said"; ask({ send_settings: stValues(), send_test: "spoolman" }); };
$("sptest").onclick = () => { $("spsaid").textContent = "Checking..."; $("spsaid").className = "said"; ask({ send_settings: stValues(), send_test: "simplyprint" }); };
$("stsave").onclick = () => { ask({ send_settings: stValues() }); $("st").hidden = true; };
$("stcancel").onclick = () => { $("st").hidden = true; };
$("st").onclick = (e) => { if (e.target === $("st") && downOn === $("st")) $("st").hidden = true; };
drawSendBtn();

// --- Sync to project: one click sets every head it's sure of; a list to pick from for the rest
let projAsked = 0;
function askProject(m) { projAsked = n + 1; ask(m); $("projrows").querySelectorAll("select").forEach((s) => { s.disabled = true; }); }
function drawProject(p, error) {
  const rows = (p && p.rows) || [], done = (p && p.done) || {};
  const isSet = (r) => !!r.pick && r.pick === r.now;
  $("projrows").innerHTML = rows.map((r) => {
    const failed = done[r.head] && !done[r.head][0], ok = !failed && isSet(r);
    return '<div class="prow"><div class="dot" style="background:#' + (r.colour || "888888") + ';color:' + ink(r.colour || "888888") + '">' + r.head + '</div><div><b>' + esc(r.spool) + '</b>' +
      (r.options.length ? '<select data-h="' + r.head + '">' + (ok ? "" : '<option value="">Pick your preset... (now ' + esc(r.now || "none") + ')</option>') +
        r.options.map((o) => '<option value="' + esc(o) + '"' + (ok && o === r.now ? " selected" : "") + '>' + esc(o) + '</option>').join("") + '</select>' : "") +
      '<small class="' + (failed ? "bad" : ok ? "ok" : "") + '">' + esc(failed ? done[r.head][1] : ok ? "✓ In your project" : r.why) + '</small></div></div>';
  }).join("") || '<div class="muted" style="padding:14px 0">' + esc(error || "Nothing is loaded on this printer.") + '</div>';
  $("projtitle").textContent = !rows.length ? "Sync to project" : rows.every(isSet) ? "Synced to your project" : "Synced - some need you";
  const off = rows.filter((r) => r.slot && r.colour && r.slot_colour !== r.colour).map((r) => r.head);
  $("projcol").hidden = !off.length;
  $("projcol").innerHTML = off.length ? "<b>Colours:</b> filament " + off.join(", ") + (off.length > 1 ? " don't" : " doesn't") + " match yet, and OrcaSlicer doesn't let add-ons change them. " +
    "Press OrcaSlicer's own sync button beside its filament list. Once, first: in Preferences, set <b>Filament sync mode</b> to <b>Color only</b>, so it keeps these presets." : "";
  $("projrows").querySelectorAll("select").forEach((s) => {
    s.onchange = () => { if (s.value) askProject({ project_use: { [s.dataset.h]: s.value } }); };
  });
}
$("projbtn").onclick = () => {
  drawProject(null, "Syncing..."); $("proj").hidden = false; askProject({ project_sync: true });
};
$("projclose").onclick = () => { $("proj").hidden = true; };
$("proj").onclick = (e) => { if (e.target === $("proj") && downOn === $("proj")) $("proj").hidden = true; };
$("logclear").onclick = () => {
  $("log").textContent = "";
  ((view && view.heads) || []).forEach((h) => { if (h.job && !h.job.armed) dismissed[h.head] = jobKey(h.job); });
  drawAll();
};

// Asking the printer holds up OrcaSlicer's whole window until it answers (about 1/4 s), so taps
// lagged. While the mouse or keyboard is in use the asking waits: for a pause, or 8 s at most.
let lastTouch = 0;
["pointermove", "pointerdown", "keydown", "wheel"].forEach((k) =>
  document.addEventListener(k, () => { lastTouch = Date.now(); }, { capture: true, passive: true }));
function handsOn(active) { const now = Date.now(); return now - lastTouch < 1500 && now - sentAt < (active ? 1500 : 8000); }
let tick = 0;
setInterval(() => {
  tick++;
  if (document.hidden) return;   // a tab nobody is looking at doesn't keep asking the printer
  if (tick % 2 && !(view && view.heads && view.heads.some((h) => h.job && h.job.armed))) return;
  if (waiting && Date.now() - sentAt > 8000) waiting = false;  // an answer that never came
  const active = view && view.heads && view.heads.some((h) => h.job && h.job.armed);
  if (handsOn(active)) return;
  if (!waiting && (active || tick % 10 === 0 || (scanning() && tick % (selected.size ? 2 : 4) === 0)) && !(view && view.permission)) ask({ refresh: true, heads: [...selected] });
}, 500);
drawAll();
ask({ refresh: true, heads: [...selected] });
</script></body></html>"""


# ---- OrcaSlicer registration --------------------------------------------------------------------
if orca is not None:
    class SpoolTags(orca.script.ScriptPluginCapabilityBase):
        """Plugins > Run: open the Spool Tags window."""

        def get_name(self):
            return "Spool Tags"

        def execute(self):
            try:
                return orca.ExecutionResult.success(open_window())
            except Exception as e:
                log("couldn't open: %s" % e)
                return orca.ExecutionResult.skipped("Spool Tags couldn't open: %s" % e)

    class SpoolTagsTab(orca.pages.PagesPluginCapabilityBase):
        """The Spool Tags tab in OrcaSlicer's top bar, beside Prepare / Preview / Device: one click
        to open, no Plugins menu. The Plugins > Run window still works too."""

        win = None

        def get_name(self):
            return "Spool Tags"

        def get_ui(self):
            try:
                self.win = tab_window(self)
                return self.win.html()
            except Exception as e:
                log("tab couldn't load: %s" % e)
                return "<p style='font-family:sans-serif;padding:20px'>Spool Tags couldn't load: %s</p>" %                     str(e).replace("<", "&lt;")

        def on_message(self, message):
            try:
                if self.win is None:
                    self.win = tab_window(self)
                self.win.on_message(message)
            except Exception as e:
                log("tab message failed: %s" % e)

        def on_unload(self):
            self.win = None

    @orca.plugin
    class SpoolTagsPlugin(orca.base):
        def register_capabilities(self):
            orca.register_capability(SpoolTags)
            orca.register_capability(SpoolTagsTab)
