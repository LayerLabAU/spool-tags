# Spool Tags for Snapmaker U1

An OrcaSlicer add-on that reads and writes NFC spool tags with the Snapmaker U1's own RFID reader.
Pick a filament, put the spool on, and the tag is written. The U1 then knows what's loaded on that
head, and you can have each tagged spool added to Spoolman or SimplyPrint.

*Unofficial: not made or supported by Snapmaker.*

## What it does

- **A Spool Tags tab** in OrcaSlicer's top bar (beside Prepare, Preview and Device) shows your U1's
  four heads: what's loaded, and what the tag on each spool says (blank, a spool, or no tag).
- **Write a tag:** pick one of your OrcaSlicer filament presets (or a spool you've saved), choose
  the spool size, and full or part-used. The tag is written as soon as the reader sees it, then
  checked. A half-written tag is left blank, never half-written.
- **Part-used spools:** weigh the whole spool; the empty reel is taken off for you, so the tag
  holds the filament that's left.
- **Smart tag:** a blank tag gets a one-tap *Tag it* button, filled in with a best guess: what the
  printer says is loaded, your project's filament for that head, or the last spool you tagged
  there. You choose which of those rules to use.
- **Auto:** with Smart tag's Auto on, blank tags are written straight away, so you can put spool
  after spool on. It never touches a tag that already has a spool on it, and never while printing.
- **Sync to project:** one button puts your own filament preset in the OrcaSlicer project slot of
  each loaded head. If several fit it asks once, then remembers. Colours use OrcaSlicer's own sync button.
- **HueForge TD:** give a saved spool its TD and it goes on the tag (and into Spoolman, or the note on the SimplyPrint spool), so the
  number stays with the spool.
- **Clear a tag** back to blank, and either unlink it in Spoolman/SimplyPrint (the spool is kept)
  or, if you tagged the wrong spool, delete the spool it just made.
- **Spoolman or SimplyPrint** (pick one, both off until you switch one on): each tagged spool is
  added with its brand, colour, size, weight left, price, HueForge TD and location, and linked to the tag. If
  your printer's own Spoolman Bridge or SimplyPrint plugin added it first, that spool is filled in
  rather than doubled.

## What you need

1. **A Snapmaker U1** set up in OrcaSlicer as a network printer (its IP address in the printer's
   connection settings, the Wi-Fi icon next to the printer name).
2. **OrcaSlicer 2.5.1 or newer.**
3. **On the printer, installed with [Bespok3d](https://github.com/Bespok3d):**
   - Bespok3d's **"All the Tags"** collection (from the Material Tags list), which brings the RFID
     Spool Reader;
   - then the **Spool Tags Writer** plugin, which does the reading and writing (until it's in
     Bespok3d's store, download it from https://layerlab.store/pages/spool-tags).
4. **Tags:** tested only with **NFC NTAG215 stickers, 25 mm**
   (the ones LayerLab uses: https://link.amazon/B0g6Gnuwk). Other NTAG215 or NTAG216 tags should
   work; NTAG213 is too small for a spool's details. Not tested with other tags yet; it will most
   likely work with the tags read by the RFID plugins Bespok3d installs.

## Install

From the OrcaSlicer Plugin Hub: open the Spool Tags listing, click **Subscribe**, then in
OrcaSlicer (signed in to the same account) open the Plugins window, click **Refresh** and tick
**Activate** on Spool Tags. The Spool Tags tab appears in the top bar.

By hand: copy `spool_tags.py` and the `sounds` folder into `orca_plugins/spool_tags/` in OrcaSlicer's configuration folder
(Help > Show Configuration Folder), then Refresh and Activate it in the Plugins window.

The first time it connects to each address (your printer, Spoolman, SimplyPrint, and SpoolmanDB
for filament details), OrcaSlicer asks whether it may. Click **Yes**; it asks once per address.

## Privacy

Spool Tags only talks to your printer on your own network, and to Spoolman, SimplyPrint and
SpoolmanDB (donkie.github.io) if you use them. Your SimplyPrint API key is kept in OrcaSlicer's
own folder (`orca_plugins/spool_tags.json`) and sent only to SimplyPrint.

## Tests

    python -I tests/test_spool_tags.py
    python -I tests/test_send.py

Both run without a printer or network (fake Spoolman and SimplyPrint on 127.0.0.1).

`tests/live_left2.py --host <your U1 IP>` runs the real thing on one head of a real U1 and a real
Spoolman (write, rewrite, part-used, unlink, wrong-spool delete, Smart tag, Auto), then deletes
everything it made and checks the rest of Spoolman is unchanged. Close the Spool Tags window first.
It only writes tags: nothing heats or moves.

## Releasing

`python build.py` makes `dist/spool_tags-<version>-py3-none-any.whl`,
the file for the Plugin Hub, and the hand-install zip.

## Licence

MIT: free to use, change and share. See [LICENSE](LICENSE).
