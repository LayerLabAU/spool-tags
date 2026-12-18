"""Build dist/spool_tags-<version>-py3-none-any.whl, the file for the OrcaSlicer Plugin Hub (a
pure-Python wheel, so it runs on every OS), and the hand-install zip, and check them before they go
anywhere. The wheel carries the sound effects as real MP3 files (sounds/), not packed into the code:

    python build.py

Refuses to build if the file holds anything that looks personal: a real LAN address other than
the 192.168.1.x examples, an API key, a Windows user folder or an email address.
"""
import base64
import hashlib
import os
import py_compile
import re
import sys
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, "spool_tags.py")
DIST = os.path.join(HERE, "dist")
SOUNDS = os.path.join(HERE, "sounds")
HOLDER = os.path.join(HERE, "holder", "spool-tags-holder.stl")

PERSONAL = [
    (r"(?:192\.168\.(?!1\.)\d+|10\.\d+\.\d+|172\.(?:1[6-9]|2\d|3[01])\.\d+)\.\d+", "a real LAN address (examples use 192.168.1.x)"),
    (r"(?i)x-api-key\W+[0-9a-z]{16,}", "an API key"),
    (r"(?i)c:\\\\?users\\\\?[a-z0-9_]+", "a Windows user folder"),
    (r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[a-z]{2,}", "an email address"),
]


def main():
    text = open(SRC, encoding="utf-8").read()
    version = re.search(r'^# version = "([^"]+)"', text, re.M).group(1)
    bad = []
    for pat, what in PERSONAL:
        for m in re.finditer(pat, text):
            line = text.count("\n", 0, m.start()) + 1
            bad.append("line %d: %s (%s)" % (line, what, m.group(0)[:40]))
    if bad:
        sys.exit("Not built - personal-looking data in spool_tags.py:\n  " + "\n  ".join(bad))
    if re.search(r"[A-Za-z0-9+/=]{400,}", text):
        sys.exit("Not built - packed data in spool_tags.py (the Plugin Hub flags it): keep files in sounds/")
    py_compile.compile(SRC, doraise=True)
    os.makedirs(DIST, exist_ok=True)
    old = os.path.join(DIST, "spool_tags_any.py")     # the single-file build this replaced
    if os.path.exists(old):
        os.remove(old)
    whl = make_wheel(text, version)
    make_zip(version)
    print("built %s (version %s, %d KB)" % (os.path.relpath(whl, HERE), version, os.path.getsize(whl) // 1024))


def sound_files():
    names = sorted(n for n in os.listdir(SOUNDS) if n.endswith(".mp3"))
    if sorted(names) != ["bad.mp3", "done.mp3", "found.mp3"]:
        sys.exit("Not built - sounds/ should hold bad.mp3, done.mp3 and found.mp3, not %s" % names)
    for n in names:
        b = open(os.path.join(SOUNDS, n), "rb").read()
        if b[:3] == b"ID3" or b[-128:-125] == b"TAG" or b"APETAGEX" in b:
            sys.exit("Not built - sounds/%s still has a tag (title, artist, picture)" % n)
    return names


def header_value(text, key):
    return re.search(r'^# %s = "(.*)"$' % key, text, re.M).group(1)


def make_wheel(text, version):
    """A standard pure-Python wheel: package spool_tags (__init__.py is spool_tags.py, plus sounds/),
    with name, version and description in its .dist-info, as Orca's plugin docs ask."""
    dist_info = "spool_tags-%s.dist-info" % version
    files = [("spool_tags/__init__.py", text.encode("utf-8"))]
    for n in sound_files():
        files.append(("spool_tags/sounds/" + n, open(os.path.join(SOUNDS, n), "rb").read()))
    meta = "\n".join([
        "Metadata-Version: 2.1",
        "Name: Spool-Tags",              # a valid name (no spaces); the Hub listing still says "Spool Tags"
        "Version: " + version,
        "Summary: " + header_value(text, "description"),
        "Home-page: " + header_value(text, "homepage"),
        "Author: " + header_value(text, "author"),
        "Requires-Python: >=3.8",
        "Import-Name: spool_tags",
        "", ""])
    files += [(dist_info + "/METADATA", meta.encode("utf-8")),
              (dist_info + "/WHEEL", b"Wheel-Version: 1.0\nGenerator: spool-tags build.py\nRoot-Is-Purelib: true\nTag: py3-none-any\n\n"),
              (dist_info + "/top_level.txt", b"spool_tags\n")]
    record = []
    for name, data in files:
        digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode("ascii")
        record.append("%s,sha256=%s,%d" % (name, digest, len(data)))
    record.append(dist_info + "/RECORD,,")
    files.append((dist_info + "/RECORD", ("\n".join(record) + "\n").encode("utf-8")))
    out = os.path.join(DIST, "spool_tags-%s-py3-none-any.whl" % version)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in files:
            z.writestr(zipfile.ZipInfo(name, (2026, 1, 1, 0, 0, 0)), data, zipfile.ZIP_DEFLATED)
    return out


README_FIRST = """Spool Tags {v} for Snapmaker U1 - install by hand
==================================================

You don't need this if you subscribed on the OrcaSlicer Plugin Hub.

Before you start, your U1 needs Bespok3d's "All the Tags" collection and the
Spool Tags Writer printer plugin: see https://layerlab.store/pages/spool-tags

1. In OrcaSlicer (2.5.1 or newer), open Help > Show Configuration Folder.
2. Open the orca_plugins folder (make it if it isn't there).
3. Copy the spool_tags folder from this zip into it, so you have:
       orca_plugins/spool_tags/spool_tags.py
       orca_plugins/spool_tags/sounds/   (the sound effects)
4. Restart OrcaSlicer. Open the Plugins window (the small file icon next to File),
   click Refresh, then tick Activate on Spool Tags.
5. Click the new Spool Tags tab in the top bar. When OrcaSlicer asks whether
   Spool Tags may connect to your printer, check the address and click Yes.

Tag holder: print one "Spool Tags Holder.stl" per spool: PLA or PETG, 0.2 mm
layers, 5 walls (so the clip is solid), no supports, flat as it loads. Press a 25 mm NTAG215 sticker into its round
pocket, then clip it over the spool's rim on the side that faces the printer.

Free and unofficial: made by LayerLab, not by Snapmaker or Bespok3d.
"""


def make_zip(version):
    """dist/spool-tags-plugin-v<version>.zip for the website: the spool_tags folder (the plugin and its
    sounds), the tag holder and READ ME FIRST.txt."""
    folder = "Spool Tags plugin %s/" % version
    out = os.path.join(DIST, "spool-tags-plugin-v%s.zip" % version)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.write(SRC, folder + "spool_tags/spool_tags.py")
        for n in sound_files():
            z.write(os.path.join(SOUNDS, n), folder + "spool_tags/sounds/" + n)
        z.write(HOLDER, folder + "Spool Tags Holder.stl")
        z.writestr(folder + "READ ME FIRST.txt", README_FIRST.replace("{v}", version).replace("\n", "\r\n"))
    print("built %s" % os.path.relpath(out, HERE))


if __name__ == "__main__":
    main()
