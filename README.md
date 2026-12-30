# Ender 3 Pen Plotter

**Ender 3 pen plotter** by [toitot](https://github.com/toitot): turn a **Creality Ender 3** 3D printer into a **pen plotter** (drawing machine) with a 3D-printed pen holder and `pen_plotter.py`, a free Python desktop tool. It opens G-code made with **Inkscape** (Gcodetools) or plain images, places the drawing on your sheet, and draws it over USB. It can also write a G-code file for the SD card.

**Download the 3D-printed pen holder:** [MakerWorld](https://makerworld.com/en/models/3946407-ender-3-pen-plotter#profileId-4595240) | [Thingiverse](https://www.thingiverse.com/thing:7463060)

> **Note:** This is my very first project published on GitHub. Feedback, suggestions, and tips are very welcome!

![Printer tab](images/printer.png)

---

## What This Project Includes

- **Plotter tool (`pen_plotter.py`)**, Python + Tkinter:
  - Opens Gcodetools G-code, image files, or an image pasted with Ctrl+V.
  - Turns images into pen lines: outlines, centre line or hatching.
  - Real-size preview: drag, resize, rotate, centre the drawing or fill the sheet.
  - Saved sheets: set two corners once, then pick the sheet from a list.
  - USB control without Pronterface: home, moves, draw, pause, resume, stop, emergency stop.
  - Speed slider from slow to insane, usable while drawing.
  - Sorts and merges paths, estimates the drawing time, and warns if the drawing does not fit.
- **Example drawings**: four ready-to-use G-code files in the [`examples`](examples) folder.
- **3D printing files**: on [MakerWorld](https://makerworld.com/en/models/3946407-ender-3-pen-plotter#profileId-4595240) and [Thingiverse](https://www.thingiverse.com/thing:7463060).
- **3D modeling workflow**: the parts (pen holder, spacers) are modeled in **Fusion 360** with **Antigravity**, using a Fusion 360 skill and an **MCP** (*Model Context Protocol*) server. Remember to extrude sketches as **Solid** bodies rather than open surfaces.

---

## Part 1: 3D Printing & Assembly Guide

Good news: **no hardware to buy!** Everything mounts directly onto the Ender 3 using the original screws from the print head, and the extra screw is 3D printed.

### 1. Print the Parts & Check Pen Compatibility
Download the files from [MakerWorld](https://makerworld.com/en/models/3946407-ender-3-pen-plotter#profileId-4595240) or [Thingiverse](https://www.thingiverse.com/thing:7463060) and print:
- The **main body** (pen holder structure)
- The **screw** (1x)
- The **spacers** (for a solid, wobble-free fit against the X-carriage)

**Pen compatibility:** Most standard pens fit in the holder (ballpoint pens, fineliners, gel pens, etc.), as long as their diameter does not exceed the holder's inner diameter.

### 2. Remove the Print Head (Keep It Aside)
- Make sure the printer is **powered off and completely cooled down**.
- Unscrew the original print head from the X-axis carriage and keep the screws safely nearby.
- Carefully place the print head off to the side so it does not pull on the cables or get in the way of the X/Y movement.
- **Safety warning:** Since the print head is still connected, **never heat the nozzle** while using the Ender 3 as a pen plotter. `pen_plotter.py` sends no heating commands.

<!-- Photo to add: ![Print head resting safely to the side](images/04_tete_demontee_cote.jpg) -->

### 3. Mount the Pen Holder
- Position the **spacers** between the X-axis carriage and the printed main body so the holder stays perfectly rigid and straight.
- Fasten everything back onto the X-carriage using the **original screws** you just removed. Do not overtighten to avoid cracking the 3D-printed parts.

<!-- Photo to add: ![Top view showing the spacers with an arrow](images/05_montage_entretoises.jpg) -->

### 4. Insert Your Pen
Slide your pen into the holder and make sure it is firmly held in place without wobbling.

<!-- Photo to add: ![Final pen plotter setup on the Ender 3](images/06_montage_final_stylo.jpg) -->

---

## Part 2: Install the Tool

You need:
- An Ender 3 running **Marlin** firmware (the stock Creality firmware is based on Marlin)
- **Python 3** with `tkinter` (included in most standard installations). Developed with Python 3.12 on Windows 11.

```bash
python -m pip install -r requirements.txt
python pen_plotter.py
```

The packages are `pyserial` (USB control), `pillow` (images) and `tkinterdnd2` (drag and drop).

---

## Part 3: Your First Drawing

### 1. Create Your Sheet
Connect the printer, click **Home**, then **New**. Move the pen to the bottom-left corner of the paper, lower it until it touches, and click **Bottom-left here**. Do the same for the top-right corner, then **Save**.

![Creating a sheet](images/new-sheet.png)

### 2. Open and Place a Drawing
Start with one of the [examples](#example-drawings), open a file exported with Gcodetools, or paste any image.

![Convert tab](images/convert.png)

Images are turned into lines in their own window:

![Outlines](images/image-outlines.png)

![Hatching](images/image-hatching.png)

### 3. Draw
In the **Printer** tab, run **Outline test (pen up)** first, then **Draw**. The outline test shows the size and place of the drawing on the paper. You can set its pen height in **Settings** ("Pen height, outline test").

![Drawing in progress](images/drawing.png)

### Speeds

| Level | Drawing speed | Acceleration |
|---|---|---|
| Slow | 15 mm/s | 300 mm/s² |
| Gentle | 30 mm/s | 500 mm/s² |
| Normal | 50 mm/s | 1000 mm/s² |
| Fast | 100 mm/s | 2000 mm/s² |
| Very fast | 167 mm/s | 3000 mm/s² |
| Insane | 300 mm/s | 5000 mm/s² |

Go up one level at a time. If the drawing suddenly shifts, the printer skipped steps: stop, home again and use a lower level.

---

## Example Drawings

No drawing yet? The [`examples`](examples) folder has four G-code files to try:

| File | Size | Good for |
|---|---|---|
| [`hello.gcode`](examples/hello.gcode) | 130 x 49 mm | A quick first test |
| [`flower.gcode`](examples/flower.gcode) | 166 x 124 mm | Smooth curves |
| [`mountains.gcode`](examples/mountains.gcode) | 150 x 146 mm | Many pen lifts |
| [`spirograph.gcode`](examples/spirograph.gcode) | 150 x 150 mm | One long line, to try the speeds |

![Preview of the example drawings](images/examples.png)

**Open them in `pen_plotter.py`, do not send them straight to the printer:** like any Gcodetools file, they lower the pen to Z-1. The tool places them on your sheet and sets the right pen height.

---

## Good to Know

- Z=0 is the height of the pen on the paper. The tool never goes below the Z endstop.
- Firmware position limits are turned off while connected and turned back on when you disconnect. Keep the power switch within reach.
- Close Pronterface before connecting: only one program can use the USB port.
- An SD card file homes X and Y only. Put the pen on the paper and send `G92 Z0` first.
- Settings are saved in `.nettoyer_gui.json` in your user folder.

## License

See [LICENSE](LICENSE).
