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
