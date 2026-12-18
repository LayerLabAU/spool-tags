"""Guide pictures of the Spool Tags tab, drawn from the real page with a made-up U1 behind it.

    python docs/demo/shots.py            # writes docs/shots/*.png at 2x
    python docs/demo/shots.py --serve    # just serve it on http://127.0.0.1:8770 to look around

Nothing here reaches a real printer, Spoolman or SimplyPrint: the printer is FakePrinter, every
web request raises, and the addresses are the 192.168.1.x examples. Needs Playwright (Chromium).
"""
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, ROOT)
import spool_tags as st  # noqa: E402

PORT = 8770
OUT = os.path.join(ROOT, "docs", "shots")

st.log = lambda m: None
st.save_prefs = lambda p: None
with open(os.path.join(ROOT, "tests", "spoolmandb_sample.json"), encoding="utf-8") as f:
    st._db.update(rows=st.compact_db(json.load(f)), at=time.time())


class _NoNetwork(st.Web):                      # the demo must never reach a real service
    def req(self, *a, **k):
        raise RuntimeError("demo: no network")


st.Web = _NoNetwork
st.spoolman_send = lambda *a, **k: "Spoolman spool #12 added (PLA Silk Gold, 1 kg, Head 2)"
st.spoolman_unlink = lambda *a, **k: "Spoolman: tag taken off spool #12 (the spool is kept)"

GOLD = {"type": "PLA", "brand": "SUNLU", "subtype": "Silk", "color_hex": "D4AF37", "weight": 1000}
jobs = [None, None, None, None]
arm_at = {}


BRIDGES = {"spoolman": "ok", "simplyprint": "ok"}    # what the U1 says is on it (the Bridge notes in Send to)


class FakePrinter:
    """Head 1: a written PETG White tag. Head 2: a blank tag (Smart tag offers Tag it).
    Head 3: a written Silk Gold tag. Head 4: no spool."""

    def bridges(self):
        return dict(BRIDGES)

    def status(self):
        for ch, (t0, spool) in list(arm_at.items()):
            age = time.time() - t0
            j = {"pages": 55, "uid": "04CC11BB22CC33", "clear": not spool, "spool": spool or {}, "message": ""}
            if age < 1.5:
                j.update(state="writing", armed=True, pages_done=31)
            else:
                j.update(state="done", armed=False, pages_done=55,
                         message="Written and checked: 55 pages on tag 04CC11BB22CC33 in 1 pass")
                del arm_at[ch]
            jobs[ch] = j
        looked = [
            {"state": "tag", "uid": "04D3A1E1330289", "blank": False, "readable": True, "age": 1,
             "spool": {"brand": "SUNLU", "type": "PETG", "subtype": "", "color_hex": "FFFFFF", "weight": 1000,
                       "remaining": 1000}},
            {"state": "tag", "uid": "04CC11BB22CC33", "blank": True, "readable": True, "age": 1, "spool": None},
            {"state": "tag", "uid": "04AA11BB22CC33", "blank": False, "readable": True, "age": 1,
             "spool": {"brand": "eSUN", "type": "PLA", "subtype": "Silk", "color_hex": "B87333", "weight": 1000,
                       "remaining": 640}},
            {"state": "none", "age": 1}]
        if jobs[1] and jobs[1].get("state") == "done":
            looked[1] = {"state": "tag", "uid": "04CC11BB22CC33", "blank": False, "readable": True, "age": 0,
                         "spool": GOLD}
        return {"print_task_config": {
                    "filament_vendor": ["SUNLU", "SUNLU", "eSUN", "NONE"],
                    "filament_type": ["PETG", "PLA", "PLA", "NONE"],
                    "filament_sub_type": ["", "Silk", "Silk", ""],
                    "filament_color_rgba": ["FFFFFFFF", "D4AF37FF", "B87333FF", ""],
                    "filament_exist": [True, True, True, False]},
                "spool_tags_writer": {"jobs": jobs, "tags": ["", "", "", ""], "peek": True, "looking": [],
                                 "looked": looked},
                "print_stats": {"state": "standby"}}

    def call(self, path, form=None):
        return {}

    def gcode(self, s):
        if s.startswith("RFID_ARM_SPOOL"):
            arm_at[int(s.split("CHANNEL=")[1].split()[0])] = (time.time(), GOLD)


FILAMENTS = [
    {"name": "SUNLU PETG White", "brand": "SUNLU", "type": "PETG", "subtype": "", "colour": "FFFFFF",
     "temp": 240, "bed": 70, "user": True, "cost_kg": 24.5},
    {"name": "SUNLU Silk PLA Gold", "brand": "SUNLU", "type": "PLA", "subtype": "Silk", "colour": "D4AF37",
     "temp": 215, "bed": 55, "user": True, "cost_kg": 28},
    {"name": "eSUN Silk PLA Copper", "brand": "eSUN", "type": "PLA", "subtype": "Silk", "colour": "B87333",
     "temp": 210, "bed": 60, "user": True, "cost_kg": 26},
    {"name": "Generic PLA Black", "brand": "", "type": "PLA", "subtype": "", "colour": "000000",
     "temp": 210, "bed": 60, "user": False, "cost_kg": 0},
    {"name": "Generic TPU 95A", "brand": "", "type": "TPU", "subtype": "", "colour": "222222",
     "temp": 225, "bed": 40, "user": False, "cost_kg": 0},
]


def make_window():
    prefs = {}
    st.apply_settings(prefs, "192.168.1.50", {"spoolman": True, "spoolman_url": "http://192.168.1.20:7912",
                                              "location": "U1", "simplyprint": False})
    prefs["setup_done"] = True
    prefs["last"] = {"2": "SUNLU Silk PLA Gold"}
    empty = {"SUNLU": 188, "eSUN": 172}
    prefs["spools"] = [st.clean_spool(dict(f, empty_g=empty.get(f["brand"], 0))) for f in FILAMENTS]
    w = st.SpoolTagsWindow([{"name": "Snapmaker U1", "host": "192.168.1.50"}], FILAMENTS, prefs)
    w._printer = lambda: FakePrinter()
    return w


W = make_window()
BRIDGE = """<style>:root { --orca-bg: #ffffff; --orca-fg: #262e30; --orca-border: #dbdbdb; --orca-muted: #6b6b6b; }</style>
<script>
(() => { let cb = null;
  window.orca = { onMessage(f) { cb = f; },
    postMessage(m) { fetch('/msg', {method: 'POST', body: JSON.stringify(m)}).then(r => r.json()).then(r => cb && cb(r)); } };
})();
</script>"""


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, body, ctype):
        b = body.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        self._send(W.html().replace("<script>", BRIDGE + "<script>", 1), "text/html; charset=utf-8")

    def do_POST(self):
        msg = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        reply = W.answer(msg)
        reply["reply_to"] = msg.get("id")
        reply["spools"] = W.spools()
        self._send(json.dumps(reply), "application/json")


def serve():
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def shoot():
    """Each picture starts from a fresh page, clicks what a user would, and saves at 2x."""
    from playwright.sync_api import sync_playwright
    os.makedirs(OUT, exist_ok=True)

    def heads(pg):
        pass

    def write_panel(pg):                     # head 2, then the Silk Gold spool: the size/weight step
        pg.click("#heads > div:nth-child(2)")
        pg.wait_for_timeout(300)
        pg.click("#spools .spool[data-i='1']")
        pg.wait_for_timeout(600)

    def smart(pg):
        pg.click("#smart")
        pg.wait_for_timeout(500)

    def send(pg):
        pg.click("#sendbtn")
        pg.wait_for_timeout(1500)

    def clear(pg):                           # head 3's Clear tag: the clear choices
        pg.click("#heads > div:nth-child(3) .wipe")
        pg.wait_for_timeout(600)

    def tagged(pg):                          # Smart tag's one-tap Tag it on head 2, written
        pg.click("#heads > div:nth-child(2) .tagit, #heads > div:nth-child(2) button:has-text('Tag it')")
        pg.wait_for_timeout(4000)

    def bridges_missing(pg):                 # not for the website: what a U1 without the Bridges shows
        BRIDGES.update(spoolman="missing", simplyprint="missing")
        W._bridges.clear()
        pg.goto("http://127.0.0.1:%d/" % PORT, wait_until="commit")
        pg.wait_for_timeout(2500)
        pg.click("#sendbtn")
        pg.wait_for_timeout(500)
        pg.click("#spon")
        pg.wait_for_timeout(500)

    def bridges_missing_spoolman(pg):
        BRIDGES.update(spoolman="offline", simplyprint="missing")
        W._bridges.clear()
        pg.goto("http://127.0.0.1:%d/" % PORT, wait_until="commit")
        pg.wait_for_timeout(2500)
        pg.click("#sendbtn")
        pg.wait_for_timeout(500)

    shots = [("1-heads", heads), ("2-write", write_panel), ("3-smart-tag", smart), ("4-send-to", send),
             ("5-clear", clear), ("6-tagged", tagged),
             ("x-bridge-simplyprint", bridges_missing), ("x-bridge-spoolman", bridges_missing_spoolman)]
    only = [a for a in sys.argv[1:] if not a.startswith("-")]
    with sync_playwright() as p:
        b = p.chromium.launch(channel="msedge")
        for name, step in shots:
            if (only and name not in only) or (not only and name.startswith("x-")):
                continue
            BRIDGES.update(spoolman="ok", simplyprint="ok")
            global W
            W = make_window()
            jobs[:] = [None, None, None, None]
            pg = b.new_page(viewport={"width": 1280, "height": 820}, device_scale_factor=2)
            pg.goto("http://127.0.0.1:%d/" % PORT)
            pg.wait_for_timeout(2500)
            if pg.locator("#heads > div:nth-child(1).sel").count():
                pg.click("#heads > div:nth-child(1) .tick")   # start with no head picked
                pg.wait_for_timeout(300)
            try:
                step(pg)
            except Exception as e:
                print("%s: %s" % (name, str(e).splitlines()[0]))
            pg.screenshot(path=os.path.join(OUT, name + ".png"))
            print(name + ".png")
            pg.close()
        b.close()


if __name__ == "__main__":
    serve()
    if "--serve" in sys.argv:
        print("http://127.0.0.1:%d/" % PORT)
        while True:
            time.sleep(60)
    shoot()
