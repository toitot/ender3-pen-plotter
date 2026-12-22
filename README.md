# Ender 3 Pen Plotter & Fusion 360 Workflow

A beginner-friendly open-source workflow for turning an **Ender 3** into a **pen plotter**, combining **Fusion 360** CAD modeling (assisted by **Antigravity** with a Fusion 360 skill and an **MCP** server), **Inkscape** vector conversion, a Python G-code cleaner GUI (`gcode_cleaner_gui.py`), and **Pronterface**.

> **Note:** This is my very first project published on GitHub. Feedback, suggestions, and tips are very welcome!

---

## What This Project Includes

- **G-Code Cleaner GUI (`gcode_cleaner_gui.py`)**: A Python + Tkinter graphical utility that cleans and prepares G-code exported from Inkscape (**Gcodetools**) for pen plotting on an Ender 3:
  - Centers artwork around a configurable `(X, Y)` drawing center.
  - Controls pen-up height (`Z`), Z speed, drawing speed, travel speed, acceleration (`M204`), and jerk (`M205`).
  - Optimizes toolpaths by sorting paths, merging nearby paths within a set threshold, and simplifying curve tolerance.
  - Estimates minimum plotting time, warns if dimensions exceed the configured working area, and saves user settings to `~/.nettoyer_gui.json`.
- **3D Modeling Workflow**: Parts and mounts (such as pen holders, spacers, and hardware adapters) modeled in **Fusion 360** with **Antigravity** using a Fusion 360 skill and an **MCP** (*Model Context Protocol*) server. Remember to extrude sketches as **Solid** bodies rather than open surfaces.
- **3D Printing Files**: Printable STL / 3MF files are shared on **Bambu (MakerWorld)**, **Thingiverse**, and **Cults3D** (links below).

---

## Prerequisites

Make sure you have the following tools installed before running the workflow:

1. **Python 3** (with `tkinter` included in most standard Python installations).
2. **Optional drag-and-drop package** for `gcode_cleaner_gui.py`:
   ```bash
   pip install tkinterdnd2

## Part 1: 3D Printing & Assembly Guide

Good news: **no extra screws or hardware are required!** Everything mounts directly onto the Ender 3 using the original screws from the print head.

### 1. Print the Parts & Check Pen Compatibility
Download the `.stl` / `.3mf` files from MakerWorld / Thingiverse / Cults3D and print:
- The **main body** (pen holder structure)
- The **spacers** (for a solid, wobble-free fit against the X-carriage)

**Pen compatibility:** Most standard pens fit in the holder (ballpoint pens, fineliners, gel pens, etc.), as long as their diameter does not exceed the holder's inner diameter.

### 2. Remove the Print Head (Keep It Aside)
- Make sure the printer is **powered off and completely cooled down**.
- Unscrew the original print head from the X-axis carriage and keep the screws safely nearby.
- Carefully place the print head off to the side so it does not pull on the cables or get in the way of the X/Y movement.
- **Safety warning:** Since the print head is still connected, **never heat the nozzle** while using the Ender 3 as a pen plotter. (We will make sure the G-code sends no heating commands in the software steps below.)

![Print head resting safely to the side](images/04_tete_demontee_cote.jpg)

### 3. Mount the Pen Holder
- Position the **spacers** between the X-axis carriage and the printed main body so the holder stays perfectly rigid and straight.
- Fasten everything back onto the X-carriage using the **original screws** you just removed. Do not overtighten to avoid cracking the 3D-printed parts.

![Top view showing the spacers with an arrow](images/05_montage_entretoises.jpg)

### 4. Insert Your Pen
Slide your pen into the holder and make sure it is firmly held in place without wobbling.

![Final pen plotter setup on the Ender 3](images/06_montage_final_stylo.jpg)
