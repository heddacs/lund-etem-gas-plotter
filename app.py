"""ETEM gas, temperature and image viewer.

Local mode reads folders straight from disk (fast, nothing is copied). Upload mode keeps the
files in the visitor's session memory only.
"""
import base64
import json
import re
import subprocess
import sys
from datetime import date
from io import BytesIO
from pathlib import Path

import pandas as pd
import plotly.graph_objects as go
import streamlit as st
import streamlit.components.v1 as components
from PIL import Image

import etem_core as core

MAX_POINTS = 4000
PALETTE = ["#1f77b4", "#ff7f0e", "#2ca02c", "#9467bd", "#8c564b", "#e377c2", "#7f7f7f", "#bcbd22", "#17becf",
           "#393b79", "#637939", "#843c39"]
PROJECT_FORMAT = "etem-plotter-project"
EXP_KEYS = ["folder", "pattern", "imgfolder", "start", "end", "ymax_left", "ymax_right", "ymin_left", "ymin_right",
            "robust", "nplots", "gas_sp", "temp_sp"]
PANEL_KEY = re.compile(r"^(series|ymin_left|ymax_left|ymin_right|ymax_right|robust|gas_sp|temp_sp|cmpexp|cmpelapsed)"
                       r"(\d+_\d+|c\d+)$|^color(\d+_\d+|c\d+)\||^(ncmp|cmp_sync)$")

st.set_page_config(page_title="ETEM plotter", layout="wide")
st.markdown("<style>.block-container{padding-top:1.5rem;max-width:100%}</style>", unsafe_allow_html=True)

# Values from an opened project are applied before any widget exists.
pending = st.session_state.pop("_pending", None)
if pending:
    st.session_state.update(pending)

st.title("ETEM gas, temperature and image plotter")


def sk(name, i):
    return f"{name}{i}"


# ---------------------------------------------------------------- cached loaders (local mode)
@st.cache_resource(max_entries=6, show_spinner=False)
def read_local_data(files):
    sources, errors = [], []
    for path, _, _ in files:
        try:
            sources.extend(core.load_data_file(Path(path).name, Path(path).read_bytes()))
        except Exception as exc:
            errors.append(f"{Path(path).name}: {exc}")
    return sources, errors


@st.cache_resource(max_entries=6, show_spinner=False)
def read_local_images(files, factor):
    return core.process_tiffs([(Path(p).name, (lambda p=p: Path(p).read_bytes())) for p, _, _ in files], factor)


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
    if local:
        folder = st.session_state.get(sk("folder", i), "").strip().strip('"')
        data_paths = core.list_files(folder, st.session_state.get(sk("pattern", i), "*"), core.DATA_SUFFIXES)
        img_folder = st.session_state.get(sk("imgfolder", i), "").strip().strip('"')
        image_paths = core.list_files(img_folder, "*", core.IMAGE_SUFFIXES) if img_folder else []
        data_key = stat_key(data_paths)
        image_key = (stat_key(image_paths), factor)
        name = Path(folder).name if folder else f"Experiment {i + 1}"
        if state.get("data_key") != data_key:
            state["sources"], state["errors"] = read_local_data(data_key)
        if state.get("image_key") != image_key:
            with st.spinner(f"Binning {len(image_paths)} images..."):
                state["images"], state["skipped"], state["image_errors"] = (
                    read_local_images(image_key[0], factor) if image_paths else ([], [], []))
        state["sidecar"] = Path(folder) / core.MANUAL_FILE if folder else None
    else:
        data_files = st.session_state.get(sk("data_upload", i)) or []
        image_files = st.session_state.get(sk("image_upload", i)) or []
        data_key = tuple(f.file_id for f in data_files)
        image_key = (tuple(f.file_id for f in image_files), factor)
        name = f"Experiment {i + 1}"
        if state.get("data_key") != data_key:
            state["sources"], state["errors"] = [], []
            for file in data_files:
                try:
                    state["sources"].extend(core.load_data_file(file.name, file.getvalue()))
                except Exception as exc:
                    state["errors"].append(f"{file.name}: {exc}")
        if state.get("image_key") != image_key:
            with st.spinner(f"Binning {len(image_files)} images..."):
                state["images"], state["skipped"], state["image_errors"] = (
                    core.process_tiffs([(f.name, f.getvalue()) for f in image_files], factor)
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


def build_figure(exp, entries, colors, marks, limits, marker_times, show_gas, show_temp, compare_x, forced=None):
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
        color = colors[entry["label"]]
        fig.add_scatter(x=tx(times), y=values, name=short(entry["label"]), mode="lines", yaxis=axis,
                        hovertemplate="%{fullData.name} : %{y:.1f}<extra></extra>",
                        line=dict(color=color, width=2, shape="hv" if entry["step"] else "linear"))
        overlay = [] if entry["step"] else exp.setpoint_overlay(entry)
        overlay = overlay if (entry["kind"] == "gas" and show_gas) or (entry["kind"] == "workbook" and show_temp) \
            else []
        if overlay:
            fig.add_scatter(x=tx(pd.Series([p[0] for p in overlay])), y=[p[1] for p in overlay], mode="lines",
                            yaxis=axis, showlegend=False, hoverinfo="skip",
                            line=dict(color=color, width=1.5, dash="dash", shape="hv"))
    for mark in marks:
        if mark["type"] == "span":
            fig.add_vrect(x0=tx(mark["start"]), x1=tx(mark["end"]), fillcolor=mark["color"], line_width=0,
                          layer="below")
        else:
            color = "#8B5A2B" if mark["is_note"] else "#666666"
            x = tx(mark["time"])
            fig.add_shape(type="line", x0=x, x1=x, y0=0, y1=1, yref="paper",
                          line=dict(color=color, width=1.2, dash="solid" if mark["is_note"] else "dash"))
            fig.add_annotation(x=x, y=1, yref="paper", text=mark["label"], showarrow=False, textangle=-90,
                               xanchor="left", yanchor="top", font=dict(size=10, color=color))
    # The slider marker is added in the browser (see plot_html), so no Python round trip is needed.
    marker_xs = [float(tx(t)) if compare_x else str(t) for t in (marker_times or [])]
    # Never show fractions of a second: hover and zoomed ticks use whole seconds, minutes or hours.
    xaxis = dict(title="Elapsed time (h)", hoverformat=".2f") if compare_x else dict(
        title=None, hoverformat="%b %d, %Y %H:%M:%S",
        tickformatstops=[dict(dtickrange=[None, 60000], value="%H:%M:%S"),
                         dict(dtickrange=[60000, 86400000], value="%H:%M"),
                         dict(dtickrange=[86400000, None], value="%b %d")])
    layout = dict(height=430, margin=dict(l=10, r=10, t=10, b=10), hovermode="x unified",
                  legend=dict(orientation="v", x=0.0, y=-0.2 if compare_x else -0.12, yanchor="top"),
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
    """Self-contained plot; a red line follows the image slider via a browser-side channel."""
    body = fig.to_html(full_html=False, include_plotlyjs="cdn", div_id="gd", config={"displaylogo": False})
    script = """<script>
(function () {
  const xs = %s, key = %s, gd = document.getElementById('gd');
  if (!xs.length) return;
  let line = null;
  function put(k) {
    const x = xs[Math.min(Math.max(k, 0), xs.length - 1)];
    if (line === null) {
      line = (gd.layout.shapes || []).length;
      Plotly.relayout(gd, {['shapes[' + line + ']']: {type: 'line', x0: x, x1: x, y0: 0, y1: 1, yref: 'paper',
                                                       line: {color: '#e00000', width: 2}}});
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


def image_html(jpegs, names, times, channel):
    return """<div style="font-family:sans-serif;font-size:13px">
<img id="im" style="width:100%%;display:block"><input id="sl" type="range" min="0" max="%d" value="0"
 style="width:100%%"><div id="cap"></div></div>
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
</script>""" % (len(jpegs) - 1, json.dumps(jpegs), json.dumps(names), json.dumps(times), json.dumps(channel))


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
    """gas.MFC.MFC7.Value -> MFC7.Value"""
    return re.sub(r"^gas\.(?:MFC|VPC|PT|VC)\.", "", name)


def parse_choice(text):
    kind, name = text.split("::", 1)
    return kind, name


def plot_panel(exp, kid, chosen, marker_times, elapsed, channel=None, forced=None):
    """One plot with its own series, colours and y-axis limits. `kid` namespaces its widget keys."""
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
    colors = {}
    limits = {"left": (0.0, 0.0), "right": (0.0, 0.0)}
    show_gas = show_temp = True
    robust = False
    if entries:
        with st.expander("Channel colours, y-axis limits and overlays"):
            columns = st.columns(4)
            for n, entry in enumerate(entries):
                default = core.OVERLAY_COLORS["Temperature"] if entry["unit_group"] == "Temperature" \
                    else PALETTE[n % len(PALETTE)]
                colors[entry["label"]] = columns[n % 4].color_picker(short(entry["label"]), default,
                                                                     key=f"color{kid}|{entry['label']}")
            a, b, c, d = st.columns(4)
            lmin = a.number_input("Left y min", value=0.0, key=sk("ymin_left", kid))
            lmax = b.number_input("Left y max", 0.0, key=sk("ymax_left", kid), help="0 = automatic")
            rmin = c.number_input("Right y min", value=0.0, key=sk("ymin_right", kid))
            rmax = d.number_input("Right y max", 0.0, key=sk("ymax_right", kid), help="0 = automatic")
            e, f, g = st.columns(3)
            robust = e.checkbox("Auto range ignores extreme values", False, key=sk("robust", kid),
                                help="When max is 0, fit the axis to the 99.5th percentile so a few spikes "
                                     "do not squash the rest.")
            show_gas = f.checkbox("Gas setpoint lines", True, key=sk("gas_sp", kid))
            show_temp = g.checkbox("Temperature setpoint lines", True, key=sk("temp_sp", kid))
            limits = {"left": (lmin, lmax, robust), "right": (rmin, rmax, robust)}
    limits = {k: v if len(v) == 3 else (*v, robust) for k, v in limits.items()}
    with plot_box:
        if not entries:
            st.info("Choose one or more series to plot (check the time window too).")
            return
        try:
            fig, marker_xs = build_figure(exp, entries, colors, exp.annotation_marks(chosen), limits, marker_times,
                                          show_gas, show_temp, elapsed, forced)
        except ValueError as exc:
            st.error(str(exc))
            return
        components.html(plot_html(fig, marker_xs, channel or f"etem-none-{kid}"), height=445)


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
            components.html(image_html(encode_jpegs(state), names, stamps, channel), height=620)
        elif state.get("skipped"):
            st.caption("No images with a timestamp.")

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
    elapsed = head2.checkbox("Elapsed hours", True, key=sk("cmpelapsed", f"c{c}"))
    exp = loaded[pick]["experiment"]
    chosen = set(st.session_state.get(sk("events", pick), []))
    try:
        exp.bounds()
    except ValueError as exc:
        st.error(str(exc))
        return
    plot_panel(exp, f"c{c}", chosen, None, elapsed, forced=forced)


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
        entry["colors"] = {k.split("|", 1)[1]: v for k, v in st.session_state.items()
                           if k.startswith(f"color{i}|")}
        name = state.get("name", f"Experiment {i + 1}")
        entry["user_events"] = [core.event_data(e) for e in st.session_state.get(sk("user", i), [])
                                if isinstance(e, dict)]
        entry["name"] = name
        experiments.append(entry)
    return {"format": PROJECT_FORMAT, "version": 1, "mode": mode, "count": int(count), "factor": factor,
            "compare": compare, "align": align, "experiments": experiments,
            "panels": {k: v for k, v in st.session_state.items() if PANEL_KEY.match(k)}}


def apply_project(project):
    if project.get("format") != PROJECT_FORMAT:
        raise ValueError("not an ETEM plotter project")
    values = {"mode": project.get("mode", mode), "count": project.get("count", 1),
              "factor": project.get("factor", 16), "compare": project.get("compare", False),
              "align": project.get("align", True)}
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
        for label, color in (entry.get("colors") or {}).items():
            values[f"color{i}|{label}"] = color
        values[sk("user", i)] = core.parse_manual_events(
            {"version": 1, "experiments": {entry.get("name", ""): entry.get("user_events", [])}},
            entry.get("name", ""))
        values[sk("_keep", i)] = True
        st.session_state.pop(sk("state", i), None)
    return values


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

st.divider()
st.header("Compare experiments")
n_cmp = st.number_input("Number of comparison plots", 0, 12, 0, key="ncmp",
                        help="Each plot can use any loaded experiment's series. Window and events follow that "
                             "experiment's settings above.")
sync_y = st.checkbox("Same y-axis scale for the same unit in all comparison plots", False, key="cmp_sync",
                     help="Plots with equal units (e.g. Flow) share one range covering all of them. A y max "
                          "set in a plot's own limits still overrides it. Changes redraw the whole page.")
forced = shared_ranges(int(n_cmp)) if sync_y else None
for row in range(0, int(n_cmp), 2):
    for col, c in zip(st.columns(2), range(row, min(row + 2, int(n_cmp)))):
        with col:
            if sync_y:
                compare_panel(c, forced)
            else:
                compare_panel_fragment(c)
