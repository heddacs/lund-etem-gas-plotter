"""ETEM gas, temperature and image viewer.

Local mode reads folders straight from disk (fast, nothing is copied). Upload mode keeps the
files in the visitor's session memory only.
"""
import base64
import copy
import json
import re
import subprocess
import sys
import uuid
from datetime import date
from io import BytesIO
from pathlib import Path

import pandas as pd
import plotly.graph_objects as go
import streamlit as st
import streamlit.components.v1 as components
from PIL import Image

import etem_core as core
import schematic

MAX_POINTS = 4000
PALETTE = ["#1f77b4", "#ff7f0e", "#2ca02c", "#9467bd", "#8c564b", "#e377c2", "#7f7f7f", "#bcbd22", "#17becf",
           "#393b79", "#637939", "#843c39"]
PROJECT_FORMAT = "etem-plotter-project"
EXP_KEYS = ["folder", "pattern", "imgfolder", "start", "end", "ymax_left", "ymax_right", "ymin_left", "ymin_right",
            "robust", "nplots", "gas_sp", "sp_manual",             "sp_sel", "notes",
                        "setup_chip", "setup_tape", "setup_holder", "setup_lid", "setup_tnight", "setup_custom", "setup_bubblers"]
PANEL_KEY = re.compile(r"^(series|ymin_left|ymax_left|ymin_right|ymax_right|robust|gas_sp|sp_manual|sp_sel|cmpexp|cmpelapsed)"
                       r"(\d+_\d+|c\d+)$|^(ncmp|cmp_sync|cmp_elapsed)$")

st.set_page_config(page_title="ETEM plotter", layout="wide")
st.markdown("<style>.block-container{padding-top:1.5rem;max-width:100%}</style>", unsafe_allow_html=True)

# Values from an opened project are applied before any widget exists.
pending = st.session_state.pop("_pending", None)
if pending:
    st.session_state.update(pending)

st.title("ETEM gas, temperature and image plotter")
schematic_box = st.container()
grower_box = st.container()  # filled further down, before the project block reads its values
schematic_channel = st.session_state.setdefault("schematic_channel", f"etem-schematic-{uuid.uuid4()}")


def sk(name, i):
    return f"{name}{i}"


# ---------------------------------------------------------------- growers calculator settings
GROWER_KEY = re.compile(r"^gT\|.+\d$|^tilt_[ab]\d+$")


def grower_config():
    if "grower" not in st.session_state:
        st.session_state["grower"] = copy.deepcopy(core.GROWER_DEFAULT)
    return st.session_state["grower"]


def grower_for(i):
    """Project-wide sources with this experiment's bubblers (only those switched on), their temperatures, and its tilt."""
    config = copy.deepcopy(grower_config())
    active = st.session_state.get(sk("setup_bubblers", i), [])
    config["rows"] = [r for r in config["rows"] if r.get("type") != "bubbler" or r["name"] in active]
    for row in config["rows"]:
        if row.get("type") == "bubbler":
            value = st.session_state.get(sk(f"gT|{row['name']}", i))
            if value is not None:
                row["T_C"] = value
    return config, (st.session_state.get(sk("tilt_a", i), 0.0), st.session_state.get(sk("tilt_b", i), 0.0))


def reset_grower():
    st.session_state["grower"] = copy.deepcopy(core.GROWER_DEFAULT)
    st.session_state["grower_ver"] = st.session_state.get("grower_ver", 0) + 1


def grower_editor():
    st.markdown("**Partial pressures (growers calculator)**")
    version = st.session_state.get("grower_ver", 0)
    config = grower_config()
    base_key = f"grower_base{version}"
    if base_key not in st.session_state:
        st.session_state[base_key] = pd.DataFrame(config["rows"], columns=core.GROWER_ROW_KEYS)
    with st.expander("Sources, MFC mapping and vapour pressure constants"):
        st.caption("Derived series appear in the Series list as '<source> molar flow', 'partial pressure (MC1)' "
                   "and '(chip)', plus the V/III ratios. Flow per line = holder x (source MFC / all MFCs on the "
                   "line) x Pv/P for bubblers (log10(Pv/Torr) = B - A/T, P = logged PC1 for group V and PC2 for "
                   "group III; bubblers on a line without a logged PC are skipped). Bubbler T here is a default; "
                   "set the real values per experiment.                    "
                   "Bubblers without A and B are skipped.")
        st.button("Reset table to defaults", key="grower_reset", on_click=reset_grower,
                  help="Replaces the table with the built-in sources (needed if an old project still has "
                       "older source names).")
        edited = st.data_editor(
            st.session_state[base_key], key=f"grower_table{version}", num_rows="dynamic", hide_index=True,
            column_config={
                "name": st.column_config.TextColumn("Name"),
                "line": st.column_config.SelectboxColumn("Line", options=["V", "III"], required=True),
                "mfcs": st.column_config.TextColumn("MFC"),
                "type": st.column_config.SelectboxColumn(
                    "Type", options=["hydride", "bubbler", "dilution", "holder"], required=True),
                "A": st.column_config.NumberColumn("A", format="%g"),
                "B": st.column_config.NumberColumn("B", format="%g"),
                "T_C": st.column_config.NumberColumn("T (deg C)", format="%g"),
                "gas_factor": st.column_config.NumberColumn("Gas factor", format="%g"),
                "in_ratio": st.column_config.CheckboxColumn(
                    "In V/III", help="Count this source in the V/III ratio (group V sources on top, group III "
                                     "sources below).")})
    rows = []
    for record in edited.to_dict("records"):
        row = {k: v for k, v in record.items() if v is not None and not (isinstance(v, float) and v != v)}
        if row.get("name") and row.get("line") and row.get("type"):
            row["in_ratio"] = bool(row.get("in_ratio", False))
            rows.append(row)
    config["rows"] = rows
    config["pressure_unit"] = "Pa"

# ---------------------------------------------------------------- cached loaders (local mode)
@st.cache_resource(max_entries=40, show_spinner=False)
def read_local_file(entry):
    path = Path(entry[0])
    try:
        return core.load_data_file(path.name, path.read_bytes()), None
    except Exception as exc:
        return [], f"{path.name}: {exc}"


@st.cache_resource(max_entries=6, show_spinner=False)
def read_local_images(files, factor, _progress=None):
    return core.process_tiffs([(Path(p).name, (lambda p=p: Path(p).read_bytes())) for p, _, _ in files], factor,
                              progress=_progress)


def stat_key(paths):
    return tuple((str(p), p.stat().st_mtime_ns, p.stat().st_size) for p in paths)


ON_CLOUD = Path("/mount/src").exists()


def browse(key):
    """Open a native folder dialog (only possible when the app runs on the user's own computer)."""
    code = ("import tkinter as tk\nfrom tkinter import filedialog\nr = tk.Tk()\nr.withdraw()\n"
            "r.attributes('-topmost', True)\nprint(filedialog.askdirectory())")
    try:
        out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=300).stdout
        if out.strip():
            st.session_state[key] = str(Path(out.strip()))
    except Exception:
        pass


with st.sidebar:
    if ON_CLOUD:
        mode = "Upload"
        st.info("Running on the web: files must be uploaded. For fast folder access, run the app on your own "
                "computer (see README).")
    else:
        mode = st.radio("Data source", ["Local folders", "Upload"], key="mode",
                        help="Local folders reads files directly from this computer: no upload, much faster.")
    count = st.number_input("Number of experiments", 1, 6, 2, key="count")
    factor = st.selectbox("Image bin", [1, 2, 4, 8, 16, 32], index=4, key="factor",
                          help="Average NxN pixels of every TIFF; higher is faster and smaller.")
    compare = st.checkbox("Elapsed hours on x-axis", value=False, key="compare",
                          help="Plot every experiment from its own start so runs can be compared.")
    align = st.checkbox("Align temperature dates to the gas/pressure log date", value=True, key="align")
local = mode == "Local folders"


# ---------------------------------------------------------------- loading
def load_experiment(i):
    """Return (state dict, errors). Reloads only when the inputs changed."""
    state = st.session_state.setdefault(sk("state", i), {})
    errors = []
    bars = {}

    def tick(kind, fraction, text):
        if kind not in bars:
            bars[kind] = st.progress(0.0, text=text)
        bars[kind].progress(min(max(fraction, 0.0), 1.0), text=text)

    def image_progress(done, total):
        tick("images", done / total, f"Binning images ({done}/{total})")

    if local:
        folder = st.session_state.get(sk("folder", i), "").strip().strip('"')
        data_paths = core.list_files(folder, st.session_state.get(sk("pattern", i), "*"), core.DATA_SUFFIXES)
        img_folder = st.session_state.get(sk("imgfolder", i), "").strip().strip('"')
        image_paths = core.list_files(img_folder, "*", core.IMAGE_SUFFIXES) if img_folder else []
        data_key = stat_key(data_paths)
        image_key = (stat_key(image_paths), factor)
        name = Path(folder).name if folder else f"Experiment {i + 1}"
        if state.get("data_key") != data_key:
            state["sources"], state["errors"] = [], []
            for n, entry in enumerate(data_key):
                tick("data", 0.6 * n / len(data_key), f"Reading {Path(entry[0]).name} ({n + 1}/{len(data_key)})")
                sources, error = read_local_file(entry)
                state["sources"].extend(sources)
                if error:
                    state["errors"].append(error)
        if state.get("image_key") != image_key:
            state["images"], state["skipped"], state["image_errors"] = (
                read_local_images(image_key[0], factor, _progress=image_progress) if image_paths else ([], [], []))
        state["sidecar"] = Path(folder) / core.MANUAL_FILE if folder else None
    else:
        data_files = st.session_state.get(sk("data_upload", i)) or []
        image_files = st.session_state.get(sk("image_upload", i)) or []
        data_key = tuple(f.file_id for f in data_files)
        image_key = (tuple(f.file_id for f in image_files), factor)
        name = f"Experiment {i + 1}"
        if state.get("data_key") != data_key:
            state["sources"], state["errors"] = [], []
            for n, file in enumerate(data_files):
                tick("data", 0.6 * n / len(data_files), f"Reading {file.name} ({n + 1}/{len(data_files)})")
                try:
                    state["sources"].extend(core.load_data_file(file.name, file.getvalue()))
                except Exception as exc:
                    state["errors"].append(f"{file.name}: {exc}")
        if state.get("image_key") != image_key:
            state["images"], state["skipped"], state["image_errors"] = (
                core.process_tiffs([(f.name, f.getvalue()) for f in image_files], factor, progress=image_progress)
                if image_files else ([], [], []))
        state["sidecar"] = None
    state["name"] = name
    data_changed = state.get("data_key") != data_key
    if state.get("image_key") != image_key:
        state["image_key"] = image_key
        st.session_state.pop(sk("slider", i), None)
    if data_changed or state.get("align") != align:
        state["experiment"] = core.Experiment(name, state["sources"], align=align)
        state["align"] = align
        if state["sources"]:
            tick("data", 0.65, "Preparing channels...")
            state["experiment"].series_options()
            tick("data", 0.85, "Finding gas setpoint changes...")
            _ = state["experiment"].events
    for bar in bars.values():
        bar.empty()
    if data_changed:
        reset_defaults(i, state, load_sidecar=True)
        state["data_key"] = data_key
    return state


def reset_defaults(i, state, load_sidecar):
    exp = state["experiment"]
    keep = st.session_state.pop(sk("_keep", i), False)
    st.session_state.setdefault(sk("user", i), [])
    if load_sidecar and state.get("sidecar") is not None and state["sidecar"].is_file():
        try:
            document = core.read_manual_document(state["sidecar"].read_text(encoding="utf-8"))
            workbook = exp.source_of("workbook")
            set_col, meas_col = (core.temperature_columns(workbook)[1:] if workbook else (None, None))
            st.session_state[sk("user", i)] = core.parse_manual_events(document, exp.name, set_col, meas_col)
        except Exception as exc:
            state["errors"].append(f"Annotation file ignored: {exc}")
    if not keep:
        st.session_state[sk("date", i)] = exp.log_date
        start, end = exp.default_bounds(exp.log_date)
        st.session_state[sk("start", i)] = f"{start:%H:%M}" if start is not None else ""
        st.session_state[sk("end", i)] = f"{end:%H:%M}" if end is not None else ""
        exp.date = exp.log_date
        exp.start = st.session_state[sk("start", i)]
        exp.end = st.session_state[sk("end", i)]
        st.session_state[sk("series", i)] = [f"{k}::{n}" for k, n in exp.default_series()]
        exp.user_events = st.session_state[sk("user", i)]
        st.session_state[sk("events", i)] = [e["key"] for e in exp.events if e["source"] == "user"]


def reset_window(i):
    state = st.session_state[sk("state", i)]
    exp = state["experiment"]
    start, end = exp.default_bounds(st.session_state.get(sk("date", i)))
    st.session_state[sk("start", i)] = f"{start:%H:%M}" if start is not None else ""
    st.session_state[sk("end", i)] = f"{end:%H:%M}" if end is not None else ""


# ---------------------------------------------------------------- annotations persistence
def persist_events(i, state):
    exp = state["experiment"]
    st.session_state[sk("user", i)] = sorted(exp.user_events, key=lambda e: pd.Timestamp(e["time"]))
    sidecar = state.get("sidecar")
    if local and sidecar is not None:
        try:
            existing = sidecar.read_text(encoding="utf-8") if sidecar.is_file() else ""
            sidecar.write_text(core.manual_document_text(existing, exp.name, exp.user_events), encoding="utf-8")
        except Exception as exc:
            st.error(f"Could not save annotations: {exc}")


def add_event(i, state, entry):
    exp = state["experiment"]
    entry.update(experiment=exp.name, source="user")
    exp.user_events.append(entry)
    persist_events(i, state)
    entry["key"] = core.event_key(entry)
    st.session_state[sk("_evq", i)] = {"add": [entry["key"]]}
    st.rerun(scope="fragment")


def annotation_forms(i, state):
    exp = state["experiment"]
    note_tab, gas_tab, temp_tab, remove_tab = st.tabs(["Note", "Gas change", "Temperature", "Remove"])
    with note_tab:
        with st.form(sk("noteform", i), clear_on_submit=True):
            c1, c2, c3 = st.columns([1, 1, 3])
            at = c1.text_input("Time (HH:MM)")
            until = c2.text_input("End (optional)")
            text = c3.text_input("Note")
            if st.form_submit_button("Add note"):
                start, stop = exp.clock(at), exp.clock(until) if until.strip() else None
                if pd.isna(start) or not text.strip() or (stop is not None and (pd.isna(stop) or stop < start)):
                    st.error("Enter a valid time (HH:MM), optional later end time, and a note.")
                else:
                    entry = {"kind": "note", "time": start, "note": text.strip(), "direction": "none"}
                    if stop is not None:
                        entry["end_time"] = stop
                    add_event(i, state, entry)
    with gas_tab:
        with st.form(sk("gasform", i), clear_on_submit=False):
            c1, c2, c3 = st.columns(3)
            line_id = c1.selectbox("Line", list(core.GAS_LINES), format_func=lambda k: core.GAS_LINES[k]["label"])
            at = c2.text_input("Time (HH:MM)", key=sk("gas_time", i))
            names = [n for line in core.GAS_LINES.values() for n in line["precursors"].values()]
            precursor = c3.selectbox("Precursor", names)
            d1, d2, d3, d4 = st.columns(4)
            flow = d1.number_input("Precursor flow", 0.0, value=0.0, step=1.0, format="%.1f")
            pressure = d2.number_input("Pressure", 0.0, value=0.0, step=1.0, format="%.1f")
            holder = d3.number_input("Holder flow", 0.0, value=0.0, step=1.0, format="%.1f")
            h2 = d4.number_input("H2 flow", 0.0, value=0.0, step=1.0, format="%.1f")
            if st.form_submit_button("Add gas change"):
                line = core.GAS_LINES[line_id]
                key = next((k for k, v in line["precursors"].items() if v == precursor), None)
                stamp = exp.clock(at)
                if pd.isna(stamp) or key is None:
                    st.error("Enter a valid time (HH:MM) and a precursor belonging to the selected line.")
                else:
                    changes = [{"key": k, "value": v, "time": stamp, "source_time": stamp}
                               for k, v in ((key, flow), (line["pressure"], pressure), (line["holder"], holder),
                                            (line["h2"], h2))]
                    add_event(i, state, {"kind": "grouped_gas", "time": stamp, "direction": "none", "line": line_id,
                                         "precursor": precursor, "precursor_key": key, "gas_flow": flow,
                                         "pressure": pressure, "holder": holder, "h2": h2,
                                         "component_changes": changes})
    with temp_tab:
        with st.form(sk("tempform", i), clear_on_submit=True):
            c1, c2 = st.columns(2)
            at = c1.text_input("Time (HH:MM)")
            value = c2.number_input("T set (deg C)", value=0.0, step=100.0, format="%.1f")
            if st.form_submit_button("Add temperature setpoint"):
                stamp = exp.clock(at)
                if pd.isna(stamp):
                    st.error("Enter a valid time (HH:MM).")
                else:
                    workbook = exp.source_of("workbook")
                    set_col = core.temperature_columns(workbook)[1] if workbook else None
                    add_event(i, state, {"kind": "temperature", "time": stamp, "direction": "none",
                                         "temperature_channel": set_col or "__temperature_setpoint__",
                                         "setpoint": float(value), "note": f"T={core.format_number(value)} deg C"})
    with remove_tab:
        labels = {e["key"]: f"{pd.Timestamp(e['time']):%H:%M} {core.annotation_label(e)}" for e in exp.user_events
                  if e.get("key")}
        doomed = st.multiselect("Manual entries to remove", list(labels), format_func=labels.get,
                                key=sk("remove", i))
        if st.button("Remove selected", key=sk("removebtn", i)) and doomed:
            exp.user_events[:] = [e for e in exp.user_events if e.get("key") not in set(doomed)]
            persist_events(i, state)
            st.session_state[sk("_evq", i)] = {"remove": list(doomed), "clear_remove": True}
            st.rerun(scope="fragment")
        if not local:
            st.download_button("Download manual entries (JSON)",
                               core.manual_document_text("", exp.name, exp.user_events),
                               file_name=core.MANUAL_FILE, key=sk("dl", i))
            up = st.file_uploader("Load manual entries", type=["json"], key=sk("manual_up", i))
            if up is not None and st.session_state.get(sk("manual_seen", i)) != up.file_id:
                st.session_state[sk("manual_seen", i)] = up.file_id
                try:
                    workbook = exp.source_of("workbook")
                    set_col, meas_col = (core.temperature_columns(workbook)[1:] if workbook else (None, None))
                    exp.user_events[:] = core.parse_manual_events(
                        core.read_manual_document(up.getvalue().decode("utf-8")), exp.name, set_col, meas_col)
                    persist_events(i, state)
                    st.session_state[sk("_evq", i)] = {"replace": [e["key"] for e in exp.events
                                                                  if e["source"] == "user"]}
                    st.rerun(scope="fragment")
                except Exception as exc:
                    st.error(f"Could not load: {exc}")


# ---------------------------------------------------------------- figure
def resolve_range(values, low, high, robust):
    """Fixed axis range from the user's limits; None leaves the axis to autoscale."""
    if high <= 0 and not robust and low == 0:
        return None
    if high <= 0:
        data = pd.concat([pd.to_numeric(v, errors="coerce") for v in values]).dropna()
        if data.empty:
            return None
        top = float(data.quantile(0.995)) * 1.1 if robust else float(data.max())
        high = top if top > low else low + 1.0
    return [low, high]


def build_figure(exp, entries, styles, marks, limits, marker_times, setpoints, compare_x, forced=None):
    groups = []
    for entry in entries:
        if entry["unit_group"] not in groups:
            groups.append(entry["unit_group"])
    if len(groups) > 2:
        raise ValueError("Select series from at most two unit groups: " + ", ".join(groups))
    start, _ = exp.bounds()
    all_times = pd.concat([e["times"] for e in entries])
    origin = pd.Timestamp(start) if start is not None else all_times.min()

    def tx(values):
        return (values - origin) / pd.Timedelta(hours=1) if compare_x else values

    fig = go.Figure()
    for entry in entries:
        axis = "y" if entry["unit_group"] == groups[0] else "y2"
        times, values = entry["times"], entry["values"]
        if not entry["step"]:
            step = max(1, len(times) // MAX_POINTS)
            times, values = times.iloc[::step], values.iloc[::step]
        style = styles[short(entry["label"])]
        fig.add_scatter(x=tx(times), y=values, name=short(entry["label"]), mode="lines", yaxis=axis,
                        hovertemplate="%{fullData.name} : %{y:.1f}<extra></extra>",
                        line=dict(color=style["color"], width=style["width"], dash=style["dash"],
                                  shape="hv" if entry["step"] else "linear"))
    sp_style = setpoint_style()
    for kind, name in setpoints:
        group = core.unit_group(kind, name)
        if group not in groups:
            continue
        overlay = exp.setpoint_points(kind, name, all_times.min(), all_times.max())
        if overlay:
            style = styles[short(name)]
            fig.add_scatter(x=tx(pd.Series([p[0] for p in overlay])), y=[p[1] for p in overlay], mode="lines",
                            yaxis="y" if group == groups[0] else "y2", showlegend=False, hoverinfo="skip",
                            line=dict(color=style["color"], width=sp_style["width"], dash=sp_style["dash"],
                                      shape="hv"))
    notes = []
    xs_note = []
    spans = []
    for mark in marks:
        if mark["type"] == "span":
            spans.append([mark["start"], mark["end"], mark["color"]])
        else:
            color = "#8B5A2B" if mark["is_note"] else "#666666"
            x = tx(mark["time"])
            xs_note.append(x)
            notes.append({"x": float(x) if compare_x else str(x), "label": mark["label"], "color": color})
    # Merge overlapping spans so several channels do not stack into a dark block.
    merged = []
    for span in sorted(spans, key=lambda s: s[0]):
        if merged and span[0] <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], span[1])
        else:
            merged.append(span)
    for start, end, color in merged:
        fig.add_vrect(x0=tx(start), x1=tx(end), fillcolor=color, line_width=0, layer="below")
    if notes:
        # Triangles sit on a hidden 0-1 axis along the top edge; their labels appear on hover (see plot_html).
        fig.add_scatter(x=xs_note, y=[0.97] * len(xs_note), mode="markers", yaxis="y3", showlegend=False,
                        hoverinfo="skip", marker=dict(symbol="triangle-down", size=10, color=[n["color"] for n in notes],
                                                      line=dict(color="#ffffff", width=1)))
        fig.update_layout(yaxis3=dict(overlaying="y", range=[0, 1], visible=False, fixedrange=True))
    # Labels are shown in the browser on hover (see plot_html), so many annotations do not clutter the plot.
    fig.update_layout(meta={"notes": notes})
    # The slider marker is added in the browser (see plot_html), so no Python round trip is needed.
    marker_xs = [float(tx(t)) if compare_x else str(t) for t in (marker_times or [])]
    # Never show fractions of a second: hover and zoomed ticks use whole seconds, minutes or hours.
    xaxis = dict(title="Elapsed time (h)", hoverformat=".2f") if compare_x else dict(
        title=None, hoverformat="%b %d, %Y %H:%M:%S",
        tickformatstops=[dict(dtickrange=[None, 60000], value="%H:%M:%S"),
                         dict(dtickrange=[60000, 86400000], value="%H:%M"),
                         dict(dtickrange=[86400000, None], value="%b %d")])
    layout = dict(height=430,     margin=dict(l=10, r=10, t=40, b=10), hovermode="x unified",
                      legend=dict(orientation="h", x=1, xanchor="right", y=1.0, yanchor="bottom"),
                  xaxis=xaxis,
                  yaxis=dict(title=dict(text=groups[0], standoff=8), rangemode="tozero", automargin=True))
    left = resolve_range([e["values"] for e in entries if e["unit_group"] == groups[0]], *limits["left"])
    if forced and limits["left"][1] <= 0 and groups[0] in forced:
        left = forced[groups[0]]
    if left:
        layout["yaxis"]["range"] = left
    if len(groups) == 2:
        layout["yaxis2"] = dict(title=dict(text=groups[1], standoff=8), overlaying="y", side="right",
                                showgrid=False, rangemode="tozero", automargin=True)
        right = resolve_range([e["values"] for e in entries if e["unit_group"] == groups[1]], *limits["right"])
        if forced and limits["right"][1] <= 0 and groups[1] in forced:
            right = forced[groups[1]]
        if right:
            layout["yaxis2"]["range"] = right
    fig.update_layout(**layout)
    return fig, marker_xs


def plot_html(fig, marker_xs, channel):
    """Self-contained plot; a blue line (same colour as the slider) follows the image slider via a browser-side channel."""
    body = fig.to_html(full_html=False, include_plotlyjs="cdn", div_id="gd", config={"displaylogo": False})
    script = """<div id="tip" style="position:fixed;display:none;pointer-events:none;z-index:10;background:#fff;
border:1px solid #888;border-radius:4px;padding:4px 8px;font:12px sans-serif;white-space:pre-line;
box-shadow:0 1px 4px rgba(0,0,0,.3)"></div>
<script>
(function () {
  const xs = %s, key = %s, gd = document.getElementById('gd'), tip = document.getElementById('tip');
  function hoverNotes() {
    const notes = (gd.layout.meta || {}).notes || [];
    if (!notes.length) return;
    gd.addEventListener('mousemove', e => {
      const xa = gd._fullLayout.xaxis, r = gd.getBoundingClientRect();
      const px = e.clientX - r.left, py = e.clientY - r.top;
      let hit = [];
      if (px >= xa._offset && px <= xa._offset + xa._length
          && py >= gd._fullLayout._size.t && py <= gd._fullLayout._size.t + 22) {
        hit = notes.filter(n => Math.abs(xa._offset + xa.d2p(n.x) - px) <= 8);
      }
      const drag = gd.querySelector('.nsewdrag');
      if (drag) drag.style.cursor = hit.length ? 'pointer' : '';
      if (!hit.length) { tip.style.display = 'none'; return; }
      tip.textContent = hit.map(n => n.label).join('\\n');
      tip.style.display = 'block';
      tip.style.left = Math.min(e.clientX + 12, window.innerWidth - tip.offsetWidth - 4) + 'px';
      tip.style.top = Math.min(e.clientY + 12, window.innerHeight - tip.offsetHeight - 4) + 'px';
    });
    gd.addEventListener('mouseleave', () => { tip.style.display = 'none'; });
  }
  (function wait() { if (!gd.layout || !gd._fullLayout) { return setTimeout(wait, 50); } hoverNotes(); })();
  if (!xs.length) return;
  let line = null;
  function put(k) {
    const x = xs[Math.min(Math.max(k, 0), xs.length - 1)];
    if (line === null) {
      line = (gd.layout.shapes || []).length;
      Plotly.relayout(gd, {['shapes[' + line + ']']: {type: 'line', x0: x, x1: x, y0: 0, y1: 1, yref: 'paper',
                                                       line: {color: '#0b6bff', width: 2}}});
    } else {
      Plotly.relayout(gd, {['shapes[' + line + '].x0']: x, ['shapes[' + line + '].x1']: x});
    }
  }
  function start() {
    if (!gd.layout) { return setTimeout(start, 50); }
    let saved = 0;
    try { saved = +localStorage.getItem(key) || 0; } catch (e) {}
    put(saved);
    new BroadcastChannel(key).onmessage = e => put(e.data);
  }
  start();
})();
</script>""" % (json.dumps(marker_xs), json.dumps(channel))
    return body + script


def image_html(jpegs, names, times, channel, image_height):
    return """<div style="font-family:sans-serif;font-size:13px">
<img id="im" style="width:100%%;max-height:%dpx;object-fit:contain;display:block"><input id="sl" type="range" min="0" max="%d" value="0"
 style="width:100%%;accent-color:#0b6bff"><div id="cap"></div></div>
<script>
const imgs = %s, names = %s, times = %s, key = %s;
const im = document.getElementById('im'), sl = document.getElementById('sl'), cap = document.getElementById('cap');
const ch = new BroadcastChannel(key);
function show(k) {
  im.src = 'data:image/jpeg;base64,' + imgs[k];
  cap.innerHTML = names[k] + '<br>' + times[k] + ' (' + (k + 1) + '/' + imgs.length + ')';
}
sl.oninput = () => { const k = +sl.value; ch.postMessage(k); try { localStorage.setItem(key, k); } catch (e) {}
                     show(k); };
let saved = 0;
try { saved = Math.min(+localStorage.getItem(key) || 0, imgs.length - 1); } catch (e) {}
sl.value = saved; show(saved);
</script>""" % (image_height, len(jpegs) - 1, json.dumps(jpegs), json.dumps(names), json.dumps(times), json.dumps(channel))


def encode_jpegs(state):
    """JPEG-encode the binned images once per image set."""
    if state.get("jpeg_key") != state["image_key"]:
        out = []
        for record in state["images"]:
            buffer = BytesIO()
            Image.fromarray(record["pixels"]).save(buffer, "JPEG", quality=88)
            out.append(base64.b64encode(buffer.getvalue()).decode())
        state["jpegs"], state["jpeg_key"] = out, state["image_key"]
    return state["jpegs"]


def short(name):
    """gas.MFC.MFC7.Value -> MFC7"""
    return re.sub(r"^gas\.(?:MFC|VPC|PT|VC)\.(.*?)(?:\.Value)?$", r"\1", name)


DASHES = {"Solid": "solid", "Dashed": "dash", "Dotted": "dot", "Dash-dot": "dashdot"}


def channel_style(label, group):
    """Project-wide line style of a channel; created with a stable default colour on first use."""
    styles = st.session_state.setdefault("styles", {})
    name = short(label)
    if name not in styles:
        color = core.OVERLAY_COLORS["Temperature"] if group == "Temperature" else PALETTE[len(styles) % len(PALETTE)]
        styles[name] = {"color": color, "width": 2.0, "dash": "solid"}
    return styles[name]


SP_DEFAULT = {"width": 1.5, "dash": "dash"}


def setpoint_style():
    return {**SP_DEFAULT, **st.session_state.get("sp_style", {})}


def set_sp_style(key, field):
    st.session_state.setdefault("sp_style", dict(SP_DEFAULT))[field] = st.session_state[key]
    st.session_state["_style_changed"] = True


def set_style(key, name, field):
    st.session_state["styles"][name][field] = st.session_state[key]
    st.session_state["_style_changed"] = True


def style_widget(column, kind, name, field, current, kid, **kwargs):
    # The current value is part of the key, so panels that did not change pick up the shared value.
    key = f"sty{kid}|{name}|{field}|{current}"
    common = dict(key=key, on_change=set_style, args=(key, name, field), label_visibility="collapsed")
    if kind == "color":
        column.color_picker(name, current, **common)
    elif kind == "width":
        column.number_input(name, 0.5, 8.0, float(current), 0.5, format="%.1f", **common)
    else:
        codes = list(DASHES.values())
        column.selectbox(name, codes, codes.index(current), format_func=lambda c: list(DASHES)[codes.index(c)],
                         **common)


def limit_field(column, label, key, disabled=False):
    """Plain text field for an axis limit; empty means automatic (returned as 0)."""
    stored = st.session_state.get(key)
    if stored is not None and not isinstance(stored, str):
        st.session_state[key] = "" if not stored else f"{stored:g}"
    text = column.text_input(label, key=key, placeholder="auto", disabled=disabled)
    try:
        return float(text.replace(",", "."))
    except ValueError:
        return 0.0


def parse_choice(text):
    kind, name = text.split("::", 1)
    return kind, name


def plot_panel(exp, kid, chosen, marker_times, elapsed, channel=None, forced=None, design=True):
    """One plot with its own series, y-axis limits and setpoints. `kid` namespaces its widget keys."""
    options = [f"{k}::{n}" for k, n in exp.series_options()]
    st.session_state[sk("series", kid)] = [t for t in st.session_state.get(sk("series", kid), []) if t in options]
    plot_box = st.container()
    selected = st.multiselect("Series", options, key=sk("series", kid), format_func=lambda t: short(parse_choice(t)[1]))
    if str(kid).startswith("c"):
        def plot_for_all():
            for other in range(int(st.session_state.get("ncmp", 0))):
                st.session_state[sk("series", f"c{other}")] = list(selected)
        if st.button("Plot for all", key=f"plotall{kid}", on_click=plot_for_all,
                     help="Use this plot's series in all comparison plots (series an experiment lacks are skipped)."):
            st.rerun()
    entries = [s for s in (exp.series(parse_choice(t)) for t in selected) if s is not None]
    styles = {short(e["label"]): channel_style(e["label"], e["unit_group"]) for e in entries}
    limits = {"left": (0.0, 0.0), "right": (0.0, 0.0)}
    setpoints = []
    robust = False
    if entries:
        groups = list(dict.fromkeys(e["unit_group"] for e in entries))
        candidates = exp.setpoint_candidates()
        automatic = [c for c in candidates if any(e["kind"] == c[0] and e["name"] == c[1] for e in entries)]
        encode = lambda c: f"{c[0]}::{c[1]}"
        with st.expander("Design, y-axis and setpoints" if design else "Y-axis and setpoints"):
            if design:
                design_tab, yaxis, setpoint_tab = st.tabs(["Design", "Y-axis", "Setpoints"])
            else:
                yaxis, setpoint_tab = st.tabs(["Y-axis", "Setpoints"])
                design_tab = st.container()
            with design_tab:
                if design:
                    st.caption("Style changes apply to that channel everywhere in the project.")
                for entry in (entries if design else []):
                    name = short(entry["label"])
                    style = styles[name]
                    c0, c1, c2, c3 = st.columns([1, 1, 1, 1])
                    c0.markdown(f"**{name}**")
                    style_widget(c1, "color", name, "color", style["color"], kid)
                    style_widget(c2, "width", name, "width", style["width"], kid)
                    style_widget(c3, "dash", name, "dash", style["dash"], kid)
            with yaxis:
                a, b, c, d = st.columns(4)
                lmin = limit_field(a, f"{groups[0]} min", sk("ymin_left", kid))
                lmax = limit_field(b, f"{groups[0]} max", sk("ymax_left", kid))
                right = groups[1] if len(groups) > 1 else "Right axis"
                rmin = limit_field(c, f"{right} min", sk("ymin_right", kid), len(groups) < 2)
                rmax = limit_field(d, f"{right} max", sk("ymax_right", kid), len(groups) < 2)
                robust = st.checkbox("Auto range ignores extreme values", False, key=sk("robust", kid),
                                     help="When no max is given, fit the axis to the 99.5th percentile so a few "
                                          "spikes do not squash the rest.")
                limits = {"left": (lmin, lmax, robust), "right": (rmin, rmax, robust)}
            with setpoint_tab:
                show = st.checkbox("Show setpoints", True, key=sk("gas_sp", kid))
                sp = setpoint_style()
                w_col, d_col = st.columns(2)
                w_col.caption("Setpoint line thickness")
                d_col.caption("Setpoint line type")
                w_key, d_key = f"spsty{kid}|width|{sp['width']}", f"spsty{kid}|dash|{sp['dash']}"
                w_col.number_input("Setpoint thickness", 0.5, 8.0, float(sp["width"]), 0.5, format="%.1f",
                                   key=w_key, on_change=set_sp_style, args=(w_key, "width"),
                                   label_visibility="collapsed")
                codes = list(DASHES.values())
                d_col.selectbox("Setpoint type", codes, codes.index(sp["dash"]),
                                format_func=lambda c: list(DASHES)[codes.index(c)], key=d_key,
                                on_change=set_sp_style, args=(d_key, "dash"), label_visibility="collapsed")
                with st.expander("Advanced: choose which setpoints to show"):
                    manual = st.checkbox("Choose manually (otherwise the setpoints of the plotted channels)",
                                         False, key=sk("sp_manual", kid))
                    all_codes = [encode(c) for c in candidates]
                    current = [encode(c) for c in automatic] if not manual else \
                        st.session_state.get(sk("sp_sel", kid), [encode(c) for c in automatic])
                    st.session_state[sk("sp_sel", kid)] = [t for t in current if t in all_codes]
                    picked = st.multiselect("Setpoints", all_codes, key=sk("sp_sel", kid),
                                            format_func=lambda t: short(parse_choice(t)[1]), disabled=not manual)
                if show:
                    setpoints = [parse_choice(t) for t in picked] if manual else automatic
                    styles.update({short(n): channel_style(n, core.unit_group(k, n)) for k, n in setpoints})
        if st.session_state.pop("_style_changed", False):
            st.rerun()
    limits = {k: v if len(v) == 3 else (*v, robust) for k, v in limits.items()}
    with plot_box:
        if not entries:
            st.info("Choose one or more series to plot (check the time window too).")
            return
        try:
            fig, marker_xs = build_figure(exp, entries, styles, exp.annotation_marks(chosen), limits, marker_times,
                                          setpoints, elapsed, forced)
        except ValueError as exc:
            st.error(str(exc))
            return
        components.html(plot_html(fig, marker_xs, channel or f"etem-none-{kid}"), height=445)


def experiment_notes_text(i, state, exp):
    """Plain-text lab notes: setup tags, bubblers, notes and the event log of one experiment."""
    get = lambda name: st.session_state.get(sk(name, i))
    holder = get("setup_holder") or ""
    lines = [f"Experiment {i + 1}: {state.get('name', '')}", f"Date: {exp.date}",
             f"Window: {exp.start} - {exp.end}", "", "SETUP",
             f"Chip: {get('setup_chip') or ''}", f"Holder: {holder}", f"Lid used: {'yes' if get('setup_lid') else 'no'}",
             f"T heating tape (deg C): {'' if get('setup_tape') is None else get('setup_tape')}",
             f"T overnight (deg C): {'' if get('setup_tnight') is None else get('setup_tnight')}"]
    lines += [f"{f['name']}: {f['value']}" for f in get("setup_custom") or [] if f["name"].strip() or f["value"].strip()]
    lines += [f"Tilt alpha/beta (deg): {get('tilt_a') or 0} / {get('tilt_b') or 0}", "", "BUBBLERS ON"]
    for name in get("setup_bubblers") or []:
        lines.append(f"{name}: {get(f'gT|{name}') if get(f'gT|{name}') is not None else ''} deg C")
    lines += ["", "NOTES", get("notes") or "", "", "EVENT LOG"]
    for e in sorted(exp.events, key=lambda e: pd.Timestamp(e["time"])):
        lines.append(f"{pd.Timestamp(e['time']):%H:%M:%S}  {core.annotation_label(e)}  [{e['source']}]")
    return "\n".join(lines) + "\n"


def notes_file_button(i, state, exp):
    text = experiment_notes_text(i, state, exp)
    folder = st.session_state.get(sk("folder", i), "").strip().strip('"')
    if local and folder and Path(folder).is_dir():
        if st.button("Save experiment notes (.md)", key=sk("notesave", i),
                     help="Writes experiment_notes.md in the data folder: setup, notes and event log."):
            target = Path(folder) / "experiment_notes.md"
            target.write_text(text, encoding="utf-8")
            st.success(f"Saved {target}")
    else:
        st.download_button("Download experiment notes (.md)", text, file_name=f"experiment_{i + 1}_notes.md",
                           key=sk("notesdl", i))


def custom_fields(i):
    """User-defined name/value constants for one experiment, with a + button to add more."""
    key = sk("setup_custom", i)
    fields = st.session_state.setdefault(key, [])
    for field in list(fields):
        n1, n2, n3 = st.columns([3, 3, 1])
        field["name"] = n1.text_input("Field", field["name"], key=f"cfn|{field['id']}|{i}",
                                      label_visibility="collapsed", placeholder="Name")
        field["value"] = n2.text_input("Value", field["value"], key=f"cfv|{field['id']}|{i}",
                                       label_visibility="collapsed", placeholder="Value")
        if n3.button("✕", key=f"cfx|{field['id']}|{i}", help="Remove this field"):
            fields.remove(field)
            st.rerun(scope="fragment")
    if st.button("＋ Add field", key=sk("cfadd", i)):
        fields.append({"id": max((f["id"] for f in fields), default=0) + 1, "name": "", "value": ""})
        st.rerun(scope="fragment")


@st.fragment
def experiment_view(i):
    # A fragment reruns alone, so a change here redraws only this experiment.
    state = st.session_state[sk("state", i)]
    exp = state["experiment"]
    exp.user_events = st.session_state.get(sk("user", i), [])
    st.session_state[sk("user", i)] = exp.user_events
    queued = st.session_state.pop(sk("_evq", i), None)
    if queued:
        current = list(st.session_state.get(sk("events", i), []))
        current = queued["replace"] if "replace" in queued else current
        current = [k for k in current if k not in set(queued.get("remove", []))] + queued.get("add", [])
        st.session_state[sk("events", i)] = current
        if queued.get("clear_remove"):
            st.session_state[sk("remove", i)] = []
    window_changed = (st.session_state.get(sk("date", i)), st.session_state.get(sk("start", i)),
                      st.session_state.get(sk("end", i)))
    if state.get("window") != window_changed:
        exp.__dict__.pop("_active_mfcs", None)
        state["window"] = window_changed

    plot_col, image_col = st.columns([2, 1])
    images = state["images"]
    marker_times = [r["time"] for r in images]
    channel = f"etem-{i}-{len(images)}-{images[0]['time']:%Y%m%d%H%M%S}" if images else None
    exp.date = st.session_state.get(sk("date", i))
    exp.start = st.session_state.get(sk("start", i), "")
    exp.end = st.session_state.get(sk("end", i), "")
    exp.grower, exp.tilt = grower_for(i)
    with plot_col:
        panels_box = st.container()
        try:
            exp.bounds()
        except ValueError:
            pass  # reported below, next to the window controls
        else:
            known = {e["key"] for e in exp.events}
            shown = {k for k in st.session_state.get(sk("events", i), []) if k in known}
            with panels_box:
                for p in range(int(st.session_state.get(sk("nplots", i), 1))):
                    if p:
                        st.divider()
                    plot_panel(exp, i if p == 0 else f"{i}_{p}", shown, marker_times, compare, channel)
        w1, w2, w3, w4 = st.columns([1.2, 1, 1, 1])
        if st.session_state.get(sk("date", i)) is not None:
            exp.date = w1.date_input("Date", key=sk("date", i), on_change=reset_window, args=(i,))
        else:
            exp.date = None
        exp.start = w2.text_input("Start (HH:MM)", key=sk("start", i))
        exp.end = w3.text_input("End (HH:MM)", key=sk("end", i))
        w4.button("Reset window", key=sk("resetbtn", i), on_click=reset_window, args=(i,))
        try:
            exp.bounds()
        except ValueError as exc:
            st.error(str(exc))
            return
        event_options = {e["key"]: f"{pd.Timestamp(e['time']):%H:%M} {core.annotation_label(e)} [{e['source']}]"
                         for e in sorted(exp.events, key=lambda e: pd.Timestamp(e["time"]))}
        st.session_state[sk("events", i)] = [k for k in st.session_state.get(sk("events", i), [])
                                             if k in event_options]
        chosen = st.multiselect("Events on the plot", list(event_options), format_func=event_options.get,
                                key=sk("events", i))
        with st.expander("Add / remove manual entries"):
            annotation_forms(i, state)
        st.number_input("Plots in this experiment", 1, 4, 1, key=sk("nplots", i))

    with image_col:
        if images:
            names = [r["name"] for r in images]
            stamps = [f"{r['time']:%Y-%m-%d %H:%M:%S}" for r in images]
            rows, cols = images[0]["pixels"].shape[:2]
            image_height = min(560, int(420 * rows / cols))
            components.html(image_html(encode_jpegs(state), names, stamps, channel, image_height),
                            height=image_height + 75)
        elif state.get("skipped"):
            st.caption("No images with a timestamp.")
        components.html(schematic.update_button(
            i, channel, [r["time"].strftime("%Y-%m-%dT%H:%M:%S") for r in images], schematic_channel), height=45)
        with st.expander("Experiment setup", expanded=True):
            h1, h2 = st.columns(2, vertical_alignment="bottom")
            h1.selectbox("Holder", ["", "1", "2", "3", "4", "5", "6", "7", "8"], key=sk("setup_holder", i))
            h2.checkbox("Lid used", key=sk("setup_lid", i))
            bubblers = [r["name"] for r in grower_config()["rows"] if r.get("type") == "bubbler"]
            st.session_state[sk("setup_bubblers", i)] = [b for b in st.session_state.get(sk("setup_bubblers", i), [])
                                                         if b in bubblers]
            st.multiselect("Bubblers on in this experiment", bubblers, key=sk("setup_bubblers", i),
                           help="Only bubblers that are on get molar flow and partial pressure series. "
                                "The bubbler pressure is taken from the PC logs (PC1 = group V, PC2 = group III).")
            for row in exp.grower["rows"]:
                if row.get("type") == "bubbler":
                    default = row.get("T_C")
                    st.number_input(f"{row['name']} bubbler T (\u00b0C)", value=float(20.0 if default is None else default),
                                    step=1.0, format="%.1f", key=sk(f"gT|{row['name']}", i))
            st.caption("Optional info")
            o1, o2, o3 = st.columns(3)
            o1.text_input("Chip", key=sk("setup_chip", i))
            o2.number_input("T heating tape (\u00b0C)", value=None, step=5.0, format="%.0f", key=sk("setup_tape", i))
            o3.number_input("T overnight (\u00b0C)", value=None, step=5.0, format="%.0f", key=sk("setup_tnight", i))
            t1, t2 = st.columns(2)
            t1.number_input("Tilt alpha (deg)", value=0.0, step=1.0, format="%.1f", key=sk("tilt_a", i))
            t2.number_input("Tilt beta (deg)", value=0.0, step=1.0, format="%.1f", key=sk("tilt_b", i))
            custom_fields(i)
        st.text_area("Notes", key=sk("notes", i), height=150, placeholder="Notes about this experiment ...")
        notes_file_button(i, state, exp)

def compare_panel(c, forced=None):
    """A comparison plot that can draw from any loaded experiment (no image slider)."""
    loaded = {i: st.session_state[sk("state", i)] for i in range(int(count))
              if sk("state", i) in st.session_state and "experiment" in st.session_state[sk("state", i)]
              and st.session_state[sk("state", i)]["sources"]}
    if not loaded:
        st.info("Load an experiment first.")
        return
    head1, head2 = st.columns([2, 1])
    pick = head1.selectbox("Experiment", list(loaded), key=sk("cmpexp", f"c{c}"),
                           format_func=lambda i: f"{i + 1}: {loaded[i]['name']}")
    elapsed = st.session_state.get("cmp_elapsed", True)
    exp = loaded[pick]["experiment"]
    chosen = set(st.session_state.get(sk("events", pick), []))
    try:
        exp.bounds()
    except ValueError as exc:
        st.error(str(exc))
        return
    plot_panel(exp, f"c{c}", chosen, None, elapsed, forced=forced, design=False)
    if compare_signature(int(st.session_state.get("ncmp", 0))) != st.session_state.get("_cmp_sig"):
        st.rerun()


def compare_entries(n):
    """Unique channels plotted in any comparison plot: {short name: (label, unit group)}."""
    found = {}
    for c in range(n):
        pick = st.session_state.get(sk("cmpexp", f"c{c}"))
        exp = st.session_state.get(sk("state", pick), {}).get("experiment") if pick is not None else None
        if exp is None:
            continue
        for text in st.session_state.get(sk("series", f"c{c}"), []):
            try:
                entry = exp.series(parse_choice(text))
            except ValueError:
                continue
            if entry is not None:
                found.setdefault(short(entry["label"]), (entry["label"], entry["unit_group"]))
    return found


def compare_signature(n):
    return tuple(sorted(compare_entries(n)))


def compare_design(n):
    """One design box for every channel plotted in the comparison plots."""
    found = compare_entries(n)
    st.session_state["_cmp_sig"] = tuple(sorted(found))
    if not found:
        return
    with st.expander("Design of the plotted series (applies to all comparison plots)"):
        st.caption("Style changes apply to that channel everywhere in the project.")
        for name, (label, group) in found.items():
            style = channel_style(label, group)
            c0, c1, c2, c3 = st.columns([1, 1, 1, 1])
            c0.markdown(f"**{name}**")
            style_widget(c1, "color", name, "color", style["color"], "cmp")
            style_widget(c2, "width", name, "width", style["width"], "cmp")
            style_widget(c3, "dash", name, "dash", style["dash"], "cmp")
    if st.session_state.pop("_style_changed", False):
        st.rerun()


compare_panel_fragment = st.fragment(compare_panel)


def shared_ranges(n):
    """One y-range per unit group covering every comparison plot, so equal units share a scale."""
    values, robust = {}, False
    for c in range(n):
        kid = f"c{c}"
        pick = st.session_state.get(sk("cmpexp", kid))
        exp = st.session_state.get(sk("state", pick), {}).get("experiment") if pick is not None else None
        if exp is None:
            continue
        robust = robust or bool(st.session_state.get(sk("robust", kid)))
        try:
            exp.bounds()
            for text in st.session_state.get(sk("series", kid), []):
                entry = exp.series(parse_choice(text))
                if entry is not None:
                    values.setdefault(entry["unit_group"], []).append(entry["values"])
        except ValueError:
            continue
    ranges = {}
    for group, parts in values.items():
        data = pd.concat([pd.to_numeric(v, errors="coerce") for v in parts]).dropna()
        if data.empty:
            continue
        low = min(0.0, float(data.min()))
        high = float(data.quantile(0.995)) * 1.1 if robust else float(data.max())
        ranges[group] = [low, high if high > low else low + 1.0]
    return ranges


# ---------------------------------------------------------------- projects
def collect_project():
    experiments = []
    for i in range(int(count)):
        state = st.session_state.get(sk("state", i), {})
        entry = {name: st.session_state.get(sk(name, i)) for name in EXP_KEYS}
        day = st.session_state.get(sk("date", i))
        entry["date"] = day.isoformat() if day else None
        entry["series"] = st.session_state.get(sk("series", i), [])
        entry["events"] = st.session_state.get(sk("events", i), [])
        name = state.get("name", f"Experiment {i + 1}")
        entry["user_events"] = [core.event_data(e) for e in st.session_state.get(sk("user", i), [])
                                if isinstance(e, dict)]
        entry["name"] = name
        experiments.append(entry)
    return {"format": PROJECT_FORMAT, "version": 1, "mode": mode, "count": int(count), "factor": factor,
            "compare": compare, "align": align, "experiments": experiments,
            "styles": st.session_state.get("styles", {}),
            "setpoint_style": st.session_state.get("sp_style", {}),
            "grower": grower_config(),
            "grower_experiments": {k: v for k, v in st.session_state.items() if GROWER_KEY.match(k)},
            "panels": {k: v for k, v in st.session_state.items() if PANEL_KEY.match(k)}}


def apply_project(project):
    if project.get("format") != PROJECT_FORMAT:
        raise ValueError("not an ETEM plotter project")
    values = {"mode": project.get("mode", mode), "count": project.get("count", 1),
              "factor": project.get("factor", 16), "compare": project.get("compare", False),
              "align": project.get("align", True)}
    values["styles"] = {n: {"color": "#1f77b4", "width": 2.0, "dash": "solid", **s}
                        for n, s in (project.get("styles") or {}).items()}
    values["sp_style"] = {**SP_DEFAULT, **(project.get("setpoint_style") or {})}
    if project.get("grower"):
        values["grower"] = {**copy.deepcopy(core.GROWER_DEFAULT), **project["grower"]}
        values["grower"]["pressure_unit"] = "Pa"
        values["grower_ver"] = st.session_state.get("grower_ver", 0) + 1
    for key, value in (project.get("grower_experiments") or {}).items():
        if GROWER_KEY.match(key):
            values[key] = value
    for key, value in (project.get("panels") or {}).items():
        if PANEL_KEY.match(key):
            values[key] = value
    for i, entry in enumerate(project.get("experiments", [])):
        for name in EXP_KEYS:
            if entry.get(name) is not None:
                values[sk(name, i)] = entry[name]
        if entry.get("date"):
            values[sk("date", i)] = date.fromisoformat(entry["date"])
        values[sk("series", i)] = entry.get("series", [])
        values[sk("events", i)] = entry.get("events", [])
        values[sk("user", i)] = core.parse_manual_events(
            {"version": 1, "experiments": {entry.get("name", ""): entry.get("user_events", [])}},
            entry.get("name", ""))
        values[sk("_keep", i)] = True
        st.session_state.pop(sk("state", i), None)
    return values


with grower_box:
    grower_editor()

with st.sidebar:
    st.divider()
    st.subheader("Project")
    st.download_button("Save project", json.dumps(collect_project(), indent=2, default=str),
                       file_name="etem_project.json", mime="application/json")
    project_file = st.file_uploader("Open project", type=["json"], key="project_upload")
    if project_file is not None and st.session_state.get("_project_seen") != project_file.file_id:
        st.session_state["_project_seen"] = project_file.file_id
        try:
            st.session_state["_pending"] = apply_project(json.loads(project_file.getvalue().decode("utf-8")))
            st.rerun()
        except Exception as exc:
            st.error(f"Could not open project: {exc}")
    st.caption("Uploaded files are processed in memory only and never saved on the server."
               if not local else "Local mode: files are read from disk; manual entries are saved beside the data.")

# ---------------------------------------------------------------- page
for i in range(int(count)):
    st.divider()
    st.subheader(st.session_state.get(sk("state", i), {}).get("name", f"Experiment {i + 1}"))
    if local:
        c1, c2, c3 = st.columns([3, 1, 3])
        c1.text_input("Data folder (gas log, pressure, temperature)", key=sk("folder", i),
                      placeholder=r"C:\data\250424\250424logs")
        c1.button("Browse...", key=f"browse_folder{i}", on_click=browse, args=(sk("folder", i),))
        c2.text_input("Pattern", value="*", key=sk("pattern", i))
        c3.text_input("TEM image folder (optional)", key=sk("imgfolder", i), placeholder=r"C:\data\250424\250424I")
        c3.button("Browse...", key=f"browse_img{i}", on_click=browse, args=(sk("imgfolder", i),))
    else:
        c1, c2 = st.columns(2)
        c1.file_uploader("Data files (gas log .csv, pressure .txt, temperature .xlsx)",
                         accept_multiple_files=True, key=sk("data_upload", i))
        c2.file_uploader("TEM images (.tif / .tiff)", type=["tif", "tiff"], accept_multiple_files=True,
                         key=sk("image_upload", i))
    state = load_experiment(i)
    for message in state.get("errors", []) + state.get("image_errors", []):
        st.warning(message)
    if state.get("skipped"):
        st.caption(f"{len(state['skipped'])} images skipped: no acquisition timestamp.")
    if state["sources"] or state["images"]:
        experiment_view(i)

schematic_experiments = []
source_names = {}
for row in grower_config()["rows"]:
    if row.get("type") in {"bubbler", "hydride"}:
        for number in core.parse_mfcs(row.get("mfcs", "")):
            source_names.setdefault(str(number), []).append(row["name"])
source_names = {number: " / ".join(names) for number, names in source_names.items()}
for i in range(int(count)):
    state = st.session_state.get(sk("state", i), {})
    exp = state.get("experiment")
    history = exp.schematic_history if exp else None
    if history:
        schematic_experiments.append({"id": i, "name": state["name"], "sources": source_names, **history})

with schematic_box:
    st.header("Gas-handling schematic")
    if schematic_experiments:
        st.iframe(schematic.schematic_html(schematic_experiments, schematic_channel),
                  height="content", alt="Gas-handling schematic")
    else:
        st.info("Load an experiment with a gas-host log to view the schematic.")

st.divider()
st.header("Compare experiments")
n_cmp = st.number_input("Number of comparison plots", 0, 12, 0, key="ncmp",
                        help="Each plot can use any loaded experiment's series. Window and events follow that "
                             "experiment's settings above.")
sync_y = st.checkbox("Same y-axis scale for the same unit in all comparison plots", False, key="cmp_sync",
                     help="Plots with equal units (e.g. Flow) share one range covering all of them. A y max "
                          "set in a plot's own limits still overrides it. Changes redraw the whole page.")
st.checkbox("Elapsed hours", True, key="cmp_elapsed", help="Use hours since the start of each window as x-axis.")
compare_design(int(n_cmp))
forced = shared_ranges(int(n_cmp)) if sync_y else None
for row in range(0, int(n_cmp), 2):
    for col, c in zip(st.columns(2), range(row, min(row + 2, int(n_cmp)))):
        with col:
            if sync_y:
                compare_panel(c, forced)
            else:
                compare_panel_fragment(c)
