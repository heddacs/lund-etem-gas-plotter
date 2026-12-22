# ETEM gas, temperature and image plotter

Plot environmental-TEM experiment data in your browser: gas flows, pressure, temperature and TEM
images. Drag the image slider and a blue line in the plot shows when each image was taken.

## What it reads

| Data | File type |
|---|---|
| Gas log | `.csv` |
| Pressure | `.txt` |
| Temperature | `.xlsx` |
| TEM images | `.tif` / `.tiff`, converted from `.dm4` (see step 4 below); acquisition time is read from the file |

Put one experiment's gas, pressure and temperature files in one folder, and its TIFF images in
another.

## Recommended: run it on your own computer

This is the fast way. The app reads your folders directly, nothing is uploaded, and your data never
leaves your computer. These steps are for Windows.

**1. Install Python (once)**
Download Python 3.11 or newer from https://www.python.org/downloads/. In the installer, tick
**"Add python.exe to PATH"** before you click Install.

**2. Download this app (once)**
On the GitHub page of this repository click the green **Code** button, then **Download ZIP**.
Unzip it somewhere you can find it, for example `C:\ETEM-plotter`.

**3. Start it**
Open the unzipped folder and double-click **`run.bat`**.

- The first start creates a Python environment and installs the dependencies. Each later start checks
  the dependencies again; an internet connection may be needed. Installation errors appear in the terminal.
- The terminal will open. Leave it open while you use the app.
- Your web browser opens the app at http://localhost:8501. If it does not, type that address in
  yourself.

**4. Prepare your TEM images (once per dataset)**
The app reads TIFF files, not `.dm4`. Convert your `.dm4` images first: in Digital Micrograph choose
batch convert (**Ctrl+B**) and save them as **TIFF** into one folder per experiment. The acquisition
time is read from the converted TIFF files.

**5. Load your data**
Under *Experiment 1*, click **Browse...** and choose the data folder (and, optionally, the TEM
image folder). The plot appears. Use *Number of experiments* in the sidebar to add more rows.

**6. Stop it**
Close the terminal.

### If it does not start

| Problem | Fix |
|---|---|
| "Python was not found" | Reinstall Python and tick **Add python.exe to PATH**, then run `run.bat` again. |
| Python environment cannot start or is older than 3.11 | Install Python 3.11 or newer, rename the app folder's `.venv` to `.venv-old`, and run `run.bat` again to create a fresh environment. You can remove `.venv-old` after confirming the app works. |
| Dependency installation failed or "No module named streamlit" | Check the terminal error and your internet connection, then run the latest `run.bat` again. If using an older download, update it first or run `.\.venv\Scripts\python.exe -m pip install -r requirements.txt` in the app folder. |
| Nothing opens in the browser | Open http://localhost:8501 manually. |
| "Port 8501 is already in use" | The app is already running in another terminal window. Close it and start again. |
| Windows blocks `run.bat` | Right-click it, choose **Properties**, tick **Unblock**, then try again. |

macOS / Linux: in a terminal in the app folder run
`python3 -m venv .venv && source .venv/bin/activate && pip install -r requirements.txt && streamlit run app.py`.
The Browse buttons need Tk (`python3-tk` on Linux); otherwise type the folder path.

## Alternative: the web app

If you cannot install Python, use the hosted [web app](https://lund-etem-gas-plotter.streamlit.app/). Convert your
images to TIFF first (step 4 above), then choose the
files with the upload boxes instead of folders.

- It is slower, because every file is uploaded first. Use a higher *Image bin* (16 or 32) for many
  images.
- Uploaded files are processed in memory only and are not stored.
- It cannot see folders on your computer, so the Browse buttons are not available.

## Using the app

- **Series**: choose what to plot. Up to two kinds of unit can share a plot (left and right axis).
- **Channel colours, y-axis limits and overlays**: set colours and fixed y limits. A max of `0` means
  automatic. *Auto range ignores extreme values* stops a few spikes from squashing the plot.
- **Time window**: set the date and start/end times. *Reset window* restores the default.
- **Gas-handling schematic**: each experiment's *Update schematic* button selects the current image time in the
  shared, read-only diagram. Its experiment selector and time slider also work without images. Valves and
  instruments show the latest recorded `STATE` at or before that time; hover for the observation time.
  Grey valves and `--` indicate unknown values. Values outside the log, during a recorded disconnection, or
  from before a reconnection are unknown; an older observation may no longer be current. Gas-source labels
  use the growers-calculator MFC mapping. Readings show one decimal by default; use the decimal controls to
  show up to eight, without changing the recorded values. Drag the schematic time slider in ten-second
  steps, or use its arrow keys to move one minute.
- **Events on the plot** and **Add / remove manual entries**: show gas changes, add notes, gas
  changes or temperature setpoints. In folder mode they are saved next to your data as
  `etem_manual_annotations.json`. In the web app, download that file and load it again next time.
- **Plots in this experiment**: add up to four plots per experiment.
- **Compare experiments** (bottom of the page): build plots from any loaded experiment, two per row.
- **Growers calculator** (top of the page): derived molar flows, partial pressures (MC1 and on-chip, with tilt correction) and V/III ratios, based on the group's growers calculator spreadsheet. Edit the MFC mapping and vapour-pressure A/B constants in the table. Bubblers on, their temperatures and the holder tilt are set per experiment in Experiment setup; bubbler pressure comes from the PC1/PC2 logs (bubbler series are skipped without them). Defaults assume MC1 is in Pa; bubblers without A and B are skipped.
- **Elapsed hours on x-axis** (sidebar): align experiments from their own start time.
- **Save project / Open project** (sidebar): keep your folders, series, colours and entries so you
  can continue later.

## For developers

```
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt pytest
pytest
streamlit run app.py
```

The app is `app.py`; the data readers and logic are in `etem_core.py`. Please do not commit
experiment data (see `.gitignore`). Deploying the web version: push to GitHub and create an app at
https://share.streamlit.io with `app.py` as the main file.

## Licence

MIT, see [LICENSE](LICENSE).
