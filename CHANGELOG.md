# Changelog

## 1.1.0

- HueForge TD: a saved spool can carry its TD (transmission distance, in mm) under More. It is
  written onto the tag and, with Spoolman on, kept on the filament as a "TD (HueForge)" field. With
  SimplyPrint on, it goes at the start of the spool's note.
  Needs Spool Tags Writer 1.0.7 or later on the printer; an older one writes the tag without it.
- Use these spools in my project: a button that puts your own filament preset in the OrcaSlicer
  project slot of each loaded head. It suggests the preset that fits each spool, you check or change
  it, and your choice is remembered. Needs OrcaSlicer 2.5.1 or later. The project's colours stay as they are.
- No more lag when tapping heads and spools: the window stops asking the printer while the mouse or
  keyboard is in use, and doesn't wait on a printer that is busy loading or homing.

## 1.0.0 - first release

- A Spool Tags tab in OrcaSlicer's top bar showing the U1's four heads and the tag on each spool.
- Write OpenSpool tags from your OrcaSlicer filament presets or saved spools: size, full or
  part-used (weigh the whole spool, the empty reel is taken off), price.
- Smart tag: a one-tap Tag it button on a blank tag, from what the printer says is loaded, the
  project's filament or the last spool tagged on that head; Auto writes blank tags straight away.
- Clear a tag, unlink it in Spoolman/SimplyPrint, or delete the spool a mistaken tag just made.
- Send each tagged spool to Spoolman or SimplyPrint (one at a time), filling in a spool the
  printer's own plugin already added instead of making a second.
- A chime when a tag is written and a warning sound for errors, with a volume control.
- Needs the Spool Tags Writer printer plugin (installed with Bespok3d).
