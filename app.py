"""ETEM gas, temperature and image viewer. Data stays in the visitor's session memory only."""
import plotly.graph_objects as go
import streamlit as st

import etem_core as core

MAX_POINTS = 4000
st.set_page_config(page_title="ETEM plotter", layout="wide")
st.title("ETEM gas, temperature and image plotter")
st.caption("Files are processed in memory for your browser session only and are never saved on the server.")

with st.sidebar:
    count = st.number_input("Number of experiments", 1, 6, 2)
    factor = st.selectbox("Image bin", [1, 2, 4, 8, 16, 32], index=4,
                          help="Average NxN pixels of every TIFF when it is loaded; higher is faster and smaller.")


def load_data(files):
    sources, errors = [], []
    for file in files:
        try:
            sources.extend(core.load_data_file(file.name, file.getvalue()))
        except Exception as exc:
            errors.append(f"{file.name}: {exc}")
    return sources, errors


def prepare(index, data_files, image_files):
    """Process uploads once per unique set of files and bin factor."""
    state = st.session_state.setdefault(f"exp{index}", {})
    data_key = tuple(f.file_id for f in data_files)
    if state.get("data_key") != data_key:
        state["sources"], state["data_errors"] = load_data(data_files)
        state["data_key"] = data_key
    image_key = (tuple(f.file_id for f in image_files), factor)
    if state.get("image_key") != image_key:
        if image_files:
            with st.spinner(f"Binning {len(image_files)} images..."):
                state["images"], state["skipped"], state["image_errors"] = core.process_tiffs(
                    [(f.name, f.getvalue()) for f in image_files], factor)
        else:
            state["images"], state["skipped"], state["image_errors"] = [], [], []
        state["image_key"] = image_key
        st.session_state.pop(f"slider{index}", None)
    return state


def build_figure(state, selected, right, marker_time):
    fig = go.Figure()
    sources = {s["name"]: s for s in state["sources"]}
    for label in selected:
        source_name, channel = label.split(" :: ", 1)
        data = core.series_values(sources[source_name], channel)
        step = max(1, len(data) // MAX_POINTS)
        data = data.iloc[::step]
        fig.add_scatter(x=data["Time"], y=data["Value"], name=channel, mode="lines",
                        yaxis="y2" if label in right else "y")
    if marker_time is not None:
        fig.add_shape(type="line", x0=marker_time, x1=marker_time, y0=0, y1=1, yref="paper",
                      line=dict(color="#8a2be2", width=2))
    fig.update_layout(
        height=420, margin=dict(l=10, r=10, t=10, b=10), hovermode="x unified",
        legend=dict(orientation="h", y=-0.3), xaxis=dict(title="Time"),
        yaxis=dict(title="Left axis"),
        yaxis2=dict(title="Right axis", overlaying="y", side="right", showgrid=False))
    return fig


@st.fragment
def experiment_view(index):
    # A fragment reruns alone, so moving the slider redraws only this experiment.
    state = st.session_state[f"exp{index}"]
    options = [f"{s['name']} :: {c}" for s in state["sources"] for c in core.series_options(s)]
    plot_col, image_col = st.columns([2, 1])
    images = state["images"]
    with plot_col:
        selected = st.multiselect("Series", options, key=f"series{index}")
        right = st.multiselect("Right y-axis", selected, key=f"right{index}")
    position = 0
    with image_col:
        if images:
            position = (st.slider("Image", 0, len(images) - 1, 0, key=f"slider{index}")
                        if len(images) > 1 else 0)
            record = images[position]
            st.image(record["pixels"], use_container_width=True, clamp=True)
            st.caption(f"{record['name']}  \n{record['time']:%Y-%m-%d %H:%M:%S}  ({position + 1}/{len(images)})")
    marker = images[position]["time"] if images else None
    with plot_col:
        if selected:
            st.plotly_chart(build_figure(state, selected, right, marker), use_container_width=True,
                            key=f"plot{index}")
        else:
            st.info("Choose one or more series to plot.")


for i in range(int(count)):
    st.divider()
    st.subheader(f"Experiment {i + 1}")
    left, middle = st.columns(2)
    data_files = left.file_uploader("Data files (gas log .csv, pressure .txt, temperature .xlsx)",
                                    accept_multiple_files=True, key=f"data_upload{i}")
    image_files = middle.file_uploader("TEM images (.tif / .tiff)", type=["tif", "tiff"],
                                       accept_multiple_files=True, key=f"image_upload{i}")
    state = prepare(i, data_files, image_files)
    for message in state["data_errors"] + state["image_errors"]:
        st.warning(message)
    if state["skipped"]:
        st.caption(f"{len(state['skipped'])} images skipped: no acquisition timestamp.")
    if state["sources"] or state["images"]:
        experiment_view(i)
