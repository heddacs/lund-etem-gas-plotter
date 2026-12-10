# ETEM gas, temperature and image plotter

Streamlit app for plotting ETEM gas logs, pressure and temperature data together with TIFF images
(timestamps read from the TIFF metadata).

- **Local folders** (default, fast): type the data folder and optional image folder; files are read
  straight from disk and cached. Manual notes, gas changes and temperature setpoints are saved to
  `etem_manual_annotations.json` in the data folder (same format as the notebook).
- **Upload**: for the hosted app; files are processed in memory only and never stored.

Features: per-experiment time window, channel colours, setpoint lines, automatic and manual events,
T set (manual), elapsed-hours comparison, Y limits, project save/open (JSON).

## Run locally

```
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
streamlit run app.py
```

## Deploy

Push to GitHub, then create the app at https://share.streamlit.io with `app.py` as the main file.

Do not commit experiment data (see `.gitignore`).
