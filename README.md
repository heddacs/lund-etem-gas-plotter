# ETEM gas, temperature and image plotter

Streamlit app for plotting ETEM gas logs, pressure and temperature data together with TIFF images
(timestamps read from the TIFF metadata). Uploaded files are processed in memory only.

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
