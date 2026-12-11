"""Data readers, experiment model and annotation logic for the ETEM plotter (no Streamlit dependency)."""
import csv
import json
import re
import struct
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from functools import cached_property
from io import BytesIO, StringIO
from pathlib import Path

import numpy as np
import pandas as pd
from PIL import Image

Image.MAX_IMAGE_PIXELS = None
_NUM = re.compile(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[Ee][-+]?\d+)?")
_GAS_LOG_ROW = re.compile(r"(?m)^(STATE|ACTION|GENERAL),\d{1,2}-[A-Za-z]{3}-\d{4} ")

GAS_LINES = {
    "III": {
        "label": "Group III",
        "precursors": {"gas.MFC.MFC12.SetPoint": "(MeCp)2Mn", "gas.MFC.MFC10.SetPoint": "Cp2Fe",
                       "gas.MFC.MFC11.SetPoint": "TMGa"},
        "pressure": "gas.VPC.VPC2.SetPoint", "holder": "gas.MFC.MFC8.SetPoint",
        "holder_name": "MFC8", "h2": "gas.MFC.MFC5.SetPoint",
    },
    "V": {
        "label": "Group V",
        "precursors": {"gas.MFC.MFC1.SetPoint": "AsH3", "gas.MFC.MFC3.SetPoint": "PH3",
                       "gas.MFC.MFC9.SetPoint": "TMSb"},
        "pressure": "gas.VPC.VPC1.SetPoint", "holder": "gas.MFC.MFC7.SetPoint",
        "holder_name": "MFC7", "h2": "gas.MFC.MFC4.SetPoint",
    },
}
OVERLAY_COLORS = {"Pressure": "#00677F", "Temperature": "#8B0000"}
PURGE_PRECURSOR_KEYS = {f"gas.MFC.MFC{n}.SetPoint" for n in (1, 3, 9, 10, 11, 12)}
PURGE_HOLDER_KEYS = {f"gas.MFC.MFC{n}.SetPoint" for n in (7, 8)}
PURGE_CYCLE_WINDOW = pd.Timedelta(minutes=30)
PURGE_STATE_TOLERANCE = pd.Timedelta(minutes=2)
AUTO_GAS_GROUP_WINDOW = pd.Timedelta(minutes=2)
MANUAL_FILE = "etem_manual_annotations.json"
DATA_SUFFIXES = {".xlsx", ".csv", ".txt"}
IMAGE_SUFFIXES = {".tif", ".tiff"}


# ---------------------------------------------------------------- file readers
def _normalize_empty_workbook_fills(payload):
    with zipfile.ZipFile(BytesIO(payload)) as source:
        if "xl/styles.xml" not in source.namelist():
            return payload
        styles, replacements = re.subn(rb"<fill\s*/>", b"<fill><patternFill/></fill>", source.read("xl/styles.xml"))
        if not replacements:
            return payload
        normalized = BytesIO()
        with zipfile.ZipFile(normalized, "w", compression=zipfile.ZIP_DEFLATED) as target:
            for entry in source.infolist():
                target.writestr(entry, styles if entry.filename == "xl/styles.xml" else source.read(entry.filename))
    return normalized.getvalue()


def read_workbook(name, payload):
    sheets = pd.read_excel(BytesIO(_normalize_empty_workbook_fills(payload)), sheet_name=None, engine="openpyxl")
    result = []
    for sheet, frame in sheets.items():
        frame = frame.dropna(how="all").copy()
        frame.columns = [str(c) for c in frame.columns]
        frame["__file"] = name
        result.append({"name": f"{name} - {sheet}", "kind": "workbook", "df": frame})
    return result


def read_pressure(name, payload):
    frame = pd.read_csv(BytesIO(payload), sep="\t", skiprows=2, header=None, dtype=str)
    if frame.shape[1] < 3:
        raise ValueError("No timestamped pressure rows found")
    frame.columns = ["Time"] + [f"MC{i}" for i in range(1, frame.shape[1])]
    frame["Time"] = pd.to_datetime(frame["Time"].str.strip(), errors="coerce")
    values = list(frame.columns[1:])
    for column in values:
        frame[column] = pd.to_numeric(frame[column].str.extract(f"({_NUM.pattern})", expand=False), errors="coerce")
    frame = frame.dropna(subset=["Time"]).dropna(subset=values, how="all")
    if frame.empty:
        raise ValueError("No timestamped pressure rows found")
    return {"name": name, "kind": "pressure", "df": frame}


def read_gas_log(name, payload):
    records = []
    for row in csv.reader(StringIO(payload.decode("utf-8-sig", errors="replace"))):
        if len(row) >= 4:
            records.append((row[1].strip(), row[0].strip(), row[2].strip(), row[3].strip().strip("\"'")))
    frame = pd.DataFrame(records, columns=["Time", "Record", "Key", "Value"])
    frame["Time"] = pd.to_datetime(frame["Time"], format="%d-%b-%Y %H:%M:%S.%f", errors="coerce")
    frame["Value_numeric"] = pd.to_numeric(frame["Value"], errors="coerce")
    frame = frame.dropna(subset=["Time"])
    if frame.empty:
        raise ValueError("No timestamped gas-host rows found")
    return {"name": name, "kind": "gas", "df": frame}


def schematic_history(sources):
    """Recorded device states for the schematic, without treating commands as feedback."""
    frames = [source["df"] for source in sources if source["kind"] == "gas"]
    if not frames:
        return None
    gas = pd.concat(frames, ignore_index=True, sort=False)
    if gas.empty:
        return None
    gas = gas.dropna(subset=["Time"]).sort_values("Time", kind="stable")
    keys = (
        {f"gas.Valves.SV{n}" for n in range(1, 31)}
        | {f"gas.MFC.MFC{n}.Value" for n in range(1, 13)}
        | {f"gas.PT.PT{n}" for n in range(1, 10)}
        | {f"gas.VPC.VPC{n}.Value" for n in range(1, 3)}
        | {f"gas.VC.VC{n}" for n in range(1, 4)}
    )
    states = gas.loc[gas["Record"].eq("STATE") & gas["Key"].isin(keys),
                     ["Time", "Key", "Value", "Value_numeric"]]
    channels = {}
    for key, group in states.groupby("Key", sort=False):
        valve = key.startswith("gas.Valves.")
        values = group["Value"].str.lower().where(group["Value"].str.lower().isin(["open", "closed"])) if valve else (
            group["Value_numeric"].where(np.isfinite(group["Value_numeric"])))
        channels[key] = [
            [int(timestamp.value // 1_000_000), None if pd.isna(value) else value if valve else float(value)]
            for timestamp, value in zip(group["Time"], values)
        ]
    connections = gas.loc[
        gas["Record"].eq("GENERAL") & gas["Value"].str.lower().isin(
            ["connected to device", "disconnected from device"]), ["Time", "Value"]
    ]
    return {
        "start": int(gas["Time"].iloc[0].value // 1_000_000),
        "end": int(gas["Time"].iloc[-1].value // 1_000_000),
        "channels": channels,
        "connections": [[int(row.Time.value // 1_000_000), row.Value.lower() == "connected to device"]
                        for row in connections.itertuples(index=False)],
    }


def load_data_file(name, payload):
    """Return the data sources contained in one file, detecting its format."""
    lower = name.casefold()
    if lower.endswith((".xlsx", ".xlsm")):
        return read_workbook(name, payload)
    if lower.endswith((".txt", ".tsv", ".dat")):
        return [read_pressure(name, payload)]
    if lower.endswith(".csv"):
        sample = payload[:5000].decode("utf-8-sig", errors="replace")
        if _GAS_LOG_ROW.search(sample):
            return [read_gas_log(name, payload)]
        frame = pd.read_csv(BytesIO(payload))
        frame["__file"] = name
        return [{"name": name, "kind": "table", "df": frame}]
    raise ValueError(f"Unsupported file type: {name}")


def list_files(folder, pattern, suffixes):
    folder = str(folder).strip().strip('"')
    if not folder:
        return []
    folder = Path(folder).expanduser()
    if not folder.is_dir():
        return []
    return [p for p in sorted(folder.glob(pattern or "*")) if p.is_file() and p.suffix.lower() in suffixes]


# ---------------------------------------------------------------- images
def image_timestamp(image):
    """Acquisition time from DigitalMicrograph TIFF metadata or EXIF, else None."""
    data = image.tag_v2.get(65027) if image.format == "TIFF" else None
    if isinstance(data, bytes):
        values = []
        for label in (b"Acquisition Date", b"Acquisition Time"):
            marker = b"\x15" + struct.pack(">H", len(label)) + label + b"\x00\x00\x00\x00"
            found = []
            for match in re.finditer(re.escape(marker), data):
                offset = match.end() + 4
                prefix = b"%%%%" + struct.pack(">QQQ", 3, 20, 4)
                if data[offset:offset + len(prefix)] != prefix:
                    continue
                pos = offset + len(prefix)
                if len(data) < pos + 8:
                    continue
                length = struct.unpack(">Q", data[pos:pos + 8])[0]
                raw = data[pos + 8:pos + 8 + 2 * length]
                if length > 64 or len(raw) != 2 * length:
                    continue
                try:
                    found.append(raw.decode("utf-16-le"))
                except UnicodeDecodeError:
                    continue
            if len(set(found)) != 1:
                break
            values.append(found[0])
        if len(values) == 2:
            date_format = "%d/%m/%Y" if "/" in values[0] else "%Y-%m-%d"
            return pd.Timestamp(datetime.strptime(" ".join(values), date_format + " %H:%M:%S"))
    exif = image.getexif()
    exif_data = exif.get_ifd(34665) if 34665 in exif else exif
    value = exif_data.get(36867)
    return pd.Timestamp(datetime.strptime(str(value).strip(), "%Y:%m:%d %H:%M:%S")) if value else None


def process_tiff(name, payload, factor):
    """Decode one TIFF and keep only its timestamp and binned pixels."""
    with Image.open(BytesIO(payload)) as image:
        timestamp = image_timestamp(image)
        if timestamp is None:
            return None
        rgb = image.convert("RGB")
        binned = rgb.reduce(factor) if factor > 1 else rgb
        return {"name": name, "time": timestamp, "pixels": np.asarray(binned)}


def process_tiffs(files, factor, workers=4, progress=None):
    """files: [(name, bytes or callable returning bytes)].

    Returns (records sorted by time, names skipped for lack of a timestamp, errors).
    `progress(done, total)` is called after each image if given.
    """
    records, skipped, errors = [], [], []

    def work(item):
        try:
            payload = item[1]() if callable(item[1]) else item[1]
            return item[0], process_tiff(item[0], payload, factor), None
        except (OSError, ValueError) as exc:
            return item[0], None, str(exc)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        for done, (name, record, error) in enumerate(pool.map(work, files), 1):
            if progress:
                progress(done, len(files))
            if error:
                errors.append(f"{name}: {error}")
            elif record is None:
                skipped.append(name)
            else:
                records.append(record)
    records.sort(key=lambda r: (r["time"], r["name"].casefold()))
    return records, skipped, errors


# ---------------------------------------------------------------- column helpers
def numeric_columns(frame):
    result = []
    for col in frame.columns:
        if str(col).startswith("__") or col in {"Time", "Record", "Key", "Value"}:
            continue
        if pd.api.types.is_datetime64_any_dtype(frame[col]) or pd.api.types.is_timedelta64_dtype(frame[col]):
            continue
        values = pd.to_numeric(frame[col], errors="coerce").dropna()
        if not values.empty and values.ne(0).any():
            result.append(str(col))
    return result


def numeric_gas_keys(frame):
    values = frame["Value_numeric"]
    return sorted(frame.loc[values.notna() & values.ne(0), "Key"].astype(str).unique())


def _norm(value):
    return re.sub(r"[^a-z0-9]+", "", str(value).casefold())


def temperature_columns(source):
    """(time, T set, T measured) columns of a temperature workbook; entries may be None."""
    frame = source["df"]
    columns = [c for c in frame.columns if not str(c).startswith("__")]
    norm = {c: _norm(c) for c in columns}
    is_set = lambda n: n.startswith("tset") or n.startswith("tempset")
    is_meas = lambda n: n.startswith("tmeasured") or n.startswith("temperaturemeasured")
    time_col = next((c for c, n in norm.items() if n in {"time", "timestamp"}), None)
    set_col = next((c for c, n in norm.items() if is_set(n)), None)
    meas_col = next((c for c, n in norm.items() if is_meas(n)), None)
    if (set_col is None or meas_col is None) and not frame.empty:
        header_map = {_norm(v): c for c, v in frame.iloc[0].items() if pd.notna(v)}
        time_col = time_col or next((c for n, c in header_map.items() if n in {"time", "timestamp"}), None)
        set_col = set_col or next((c for n, c in header_map.items() if is_set(n)), None)
        meas_col = meas_col or next((c for n, c in header_map.items() if is_meas(n)), None)
    return time_col or (columns[0] if columns else None), set_col, meas_col


def measured_temperature_column(source):
    if source is None or source.get("kind") != "workbook":
        return None
    numeric = numeric_columns(source["df"])
    measured = next((c for c in numeric if _norm(c).startswith(("tmeasured", "temperaturemeasured"))), None)
    return measured if measured is not None else ("C" if "C" in numeric else None)


def source_time_column(source):
    if source["kind"] in {"gas", "pressure"}:
        return "Time"
    columns = [c for c in source["df"].columns if not str(c).startswith("__")]
    if source["kind"] == "workbook":
        column = temperature_columns(source)[0]
        if column is not None:
            return column
    return next((c for c in columns if any(w in str(c).casefold() for w in ("time", "date"))), None)


def unit_group(kind, name):
    if kind == "derived":
        return derived_group(name)
    name = str(name)
    normalized = _norm(name)
    lowered = name.casefold()
    if kind == "pressure" or "pressure" in normalized or re.search(r"\.v(?:p)?c\.", lowered):
        return "Pressure"
    if ("temperature" in normalized or normalized.startswith(("tset", "tmeasured"))
            or "\u00b0c" in lowered or "celsius" in normalized):
        return "Temperature"
    if kind == "gas" and ".mfc" in lowered:
        return "Flow"
    if "flow" in normalized or "sccm" in normalized or "mlmin" in normalized:
        return "Flow"
    unit = re.search(r"\[([^\]]+)\]|\(([^)]+)\)", name)
    if unit:
        return f"Unit {next(v for v in unit.groups() if v).strip()}"
    return name


# ---------------------------------------------------------------- gas setpoints / purge
def latest_setpoint(frame, key, timestamp):
    if frame.empty:
        return None, None
    keyed = frame["Key"].astype(str) == key
    subset = frame.loc[keyed & (frame["Time"] <= timestamp)]
    valid = subset.loc[pd.to_numeric(subset["Value_numeric"], errors="coerce").notna()]
    if valid.empty:
        future = frame.loc[keyed & (frame["Time"] > timestamp)
                           & (frame["Time"] <= timestamp + pd.Timedelta(seconds=1))].copy()
        future["Value_numeric"] = pd.to_numeric(future["Value_numeric"], errors="coerce")
        future = future.dropna(subset=["Value_numeric"]).sort_values("Time")
        if future.empty:
            return None, None
        return float(future["Value_numeric"].iloc[0]), future["Time"].iloc[0]
    return float(pd.to_numeric(valid["Value_numeric"], errors="coerce").iloc[-1]), valid["Time"].iloc[-1]


def final_purge_start(frame, date_value):
    if frame.empty or date_value is None or not {"Key", "Time", "Value_numeric"}.issubset(frame.columns):
        return None
    setpoints = frame.loc[frame["Key"].astype(str).isin(PURGE_PRECURSOR_KEYS | PURGE_HOLDER_KEYS),
                          ["Time", "Key", "Value_numeric"]].copy()
    setpoints["Value_numeric"] = pd.to_numeric(setpoints["Value_numeric"], errors="coerce")
    setpoints = setpoints.dropna().sort_values("Time").drop_duplicates(["Time", "Key"], keep="last")
    if setpoints.empty:
        return None
    changed = setpoints["Value_numeric"].ne(setpoints.groupby("Key")["Value_numeric"].shift())
    setpoints = setpoints.loc[changed]
    holder_events = setpoints.loc[setpoints["Key"].isin(PURGE_HOLDER_KEYS) & setpoints["Value_numeric"].ge(10)
                                  & setpoints["Time"].dt.date.eq(date_value)]
    clusters = []
    for row in holder_events.itertuples(index=False):
        if not clusters or row.Time - clusters[-1][-1].Time > PURGE_CYCLE_WINDOW:
            clusters.append([row])
        else:
            clusters[-1].append(row)
    day_end = pd.Timestamp(date_value) + pd.Timedelta(days=1)
    starts = []
    for cluster in clusters:
        if not PURGE_HOLDER_KEYS.issubset({row.Key for row in cluster}):
            continue
        start = min(row.Time for row in cluster)
        settled = start + PURGE_STATE_TOLERANCE
        feeders = setpoints.loc[setpoints["Key"].isin(PURGE_PRECURSOR_KEYS) & setpoints["Time"].le(settled)]
        if feeders.groupby("Key", sort=False).tail(1)["Value_numeric"].gt(0).any():
            continue
        prior = setpoints.loc[setpoints["Key"].isin(PURGE_PRECURSOR_KEYS) & setpoints["Value_numeric"].gt(0)
                              & setpoints["Time"].lt(start)]
        if prior.empty:
            continue
        later = setpoints.loc[setpoints["Key"].isin(PURGE_PRECURSOR_KEYS) & setpoints["Time"].gt(settled)
                              & setpoints["Time"].lt(day_end)]
        if later["Value_numeric"].gt(0).any():
            continue
        starts.append(start)
    return max(starts) if starts else None


def format_number(value):
    try:
        return "?" if value is None or not np.isfinite(float(value)) else f"{float(value):g}"
    except (TypeError, ValueError):
        return "?"


def gas_settings_at(frame, line, timestamp):
    candidates = []
    for key, name in line["precursors"].items():
        value, changed_at = latest_setpoint(frame, key, timestamp)
        if value is not None and changed_at is not None:
            candidates.append((changed_at, name, key, value))
    active = [c for c in candidates if c[3] > 0]
    if active:
        _, precursor, precursor_key, gas_flow = max(active, key=lambda c: c[0])
    elif candidates:
        _, precursor, precursor_key, gas_flow = max(candidates, key=lambda c: c[0])
    else:
        precursor, precursor_key, gas_flow = "Gas", None, None
    pressure, _ = latest_setpoint(frame, line["pressure"], timestamp)
    holder, _ = latest_setpoint(frame, line["holder"], timestamp)
    h2, _ = latest_setpoint(frame, line["h2"], timestamp)
    return {"precursor": precursor, "precursor_key": precursor_key, "gas_flow": gas_flow,
            "pressure": pressure, "holder": holder, "h2": 0.0 if h2 is None else h2}


def line_setpoint_changes(frame, line):
    keys = list(line["precursors"]) + [line["pressure"], line["holder"], line["h2"]]
    changes = []
    for key in keys:
        subset = frame.loc[frame["Key"].astype(str) == key, ["Time", "Value_numeric"]].copy()
        subset["Value_numeric"] = pd.to_numeric(subset["Value_numeric"], errors="coerce")
        subset = subset.dropna().sort_values("Time").drop_duplicates("Time", keep="last")
        if subset.empty:
            continue
        subset["Minute"] = subset["Time"].dt.floor("min")
        subset = subset.drop_duplicates("Minute", keep="last").drop(columns="Minute")
        changed = subset["Value_numeric"].ne(subset["Value_numeric"].shift())
        for row in subset.loc[changed].itertuples(index=False):
            changes.append({"key": key, "value": float(row.Value_numeric),
                            "time": row.Time.floor("min"), "source_time": row.Time})
    return sorted(changes, key=lambda c: (c["time"], c["key"]))


def annotation_label(entry):
    kind = entry.get("kind", "note")
    if kind == "grouped_gas":
        label = (f'{entry.get("precursor")} {format_number(entry.get("gas_flow"))}/'
                 f'{format_number(entry.get("pressure"))}/{format_number(entry.get("holder"))}')
        if (entry.get("h2") or 0) > 0:
            label += f' + H2 {format_number(entry["h2"])}'
        return label
    if kind == "temperature":
        return f'T={format_number(entry.get("setpoint"))} deg C'
    return entry.get("note", "")


def _json_value(value):
    if isinstance(value, pd.Timestamp):
        return value.isoformat()
    if isinstance(value, np.generic):
        return value.item()
    if isinstance(value, dict):
        return {str(k): _json_value(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_value(v) for v in value]
    return value


def event_data(entry):
    """JSON-safe content of an event, without session-only fields."""
    return _json_value({k: v for k, v in entry.items() if k not in {"id", "experiment", "source", "key"}})


def event_key(entry):
    return json.dumps([entry.get("experiment"), entry.get("source"), event_data(entry)],
                      ensure_ascii=False, sort_keys=True)


# ---------------------------------------------------------------- manual annotation files
def read_manual_document(text):
    document = json.loads(text) if text and text.strip() else {"version": 1, "experiments": {}}
    if (not isinstance(document, dict) or document.get("version") != 1
            or not isinstance(document.get("experiments"), dict)):
        raise ValueError("unsupported or invalid annotation-file format")
    return document


_REQUIRED = {
    "note": {"note"},
    "grouped_gas": {"line", "precursor_key", "precursor", "gas_flow", "pressure", "holder", "h2",
                    "component_changes"},
    "temperature": {"temperature_channel", "setpoint", "note"},
}


def parse_manual_events(document, experiment, set_column=None, measured_column=None):
    """Validated user events for one experiment. A file holding a single experiment saved under
    another name is also accepted."""
    saved = document["experiments"]
    if experiment in saved:
        records = saved[experiment]
    elif len(saved) == 1:
        records = next(iter(saved.values()))
    else:
        return []
    if not isinstance(records, list):
        raise ValueError(f"annotations for {experiment} must be a list")
    setpoint_channel = set_column or "__temperature_setpoint__"
    events = []
    for record in records:
        if not isinstance(record, dict):
            raise ValueError("each manual annotation must be an object")
        kind = record.get("kind")
        if kind not in _REQUIRED:
            raise ValueError(f"unsupported manual annotation kind: {kind}")
        missing = _REQUIRED[kind].difference(record)
        if missing:
            raise ValueError(f"manual {kind} annotation is missing: {', '.join(sorted(missing))}")
        entry = json.loads(json.dumps({k: v for k, v in record.items() if k not in {"id", "experiment", "source"}}))
        entry["time"] = pd.Timestamp(entry["time"])
        entry.setdefault("direction", "none")
        if pd.isna(entry["time"]):
            raise ValueError(f"invalid time in manual {kind} annotation")
        end_time = entry.get("end_time")
        if kind == "note" and end_time not in (None, ""):
            entry["end_time"] = pd.Timestamp(end_time)
            if pd.isna(entry["end_time"]) or entry["end_time"] < entry["time"]:
                raise ValueError("manual note end time must be on or after its start time")
        else:
            entry.pop("end_time", None)
        if kind == "grouped_gas":
            for change in entry["component_changes"]:
                change["time"] = pd.Timestamp(change["time"])
        if kind == "temperature" and (entry.get("temperature_channel") == "__measured_temperature__"
                                      or (measured_column is not None
                                          and entry.get("temperature_channel") == measured_column)):
            entry["temperature_channel"] = setpoint_channel
        entry.update(experiment=experiment, source="user")
        events.append(entry)
    return events


def manual_document_text(existing_text, experiment, events):
    """Serialized document with this experiment's user events replaced."""
    document = read_manual_document(existing_text)
    ordered = sorted((e for e in events if e.get("source") == "user"),
                     key=lambda e: (pd.Timestamp(e["time"]), annotation_label(e)))
    document["experiments"][experiment] = [event_data(e) for e in ordered]
    return json.dumps(document, ensure_ascii=False, indent=2, default=str) + "\n"


def step_points(entries, start, end, plot_start, terminal):
    """Step-line points [(time, value)] for setpoint entries [(time, value)]."""
    if not entries or plot_start is None:
        return []
    plot_start = pd.Timestamp(start) if start is not None else pd.Timestamp(plot_start)
    terminal = pd.Timestamp(end) if end is not None else pd.Timestamp(terminal if terminal is not None else plot_start)
    if terminal < plot_start:
        return []
    ordered = sorted(((pd.Timestamp(t), float(v)) for t, v in entries if v is not None), key=lambda p: p[0])
    ordered = [p for p in ordered if p[0] <= terminal]
    prior = [p for p in ordered if p[0] <= plot_start]
    points = [(plot_start, prior[-1][1])] if prior else []
    points.extend(p for p in ordered if p[0] > plot_start)
    if points and terminal > points[-1][0]:
        points.append((terminal, points[-1][1]))
    return points


def _event_channel_changes(event):
    kind = event.get("kind")
    stamp = pd.Timestamp(event["time"])
    if kind == "grouped_gas":
        latest = {}
        for change in event.get("component_changes") or []:
            channel = str(change.get("key", "")).strip()
            if channel:
                when = pd.Timestamp(change.get("time", stamp))
                if channel not in latest or when > latest[channel]:
                    latest[channel] = when
        return list(latest.items())
    if kind == "temperature":
        return [(f"temperature:{event.get('temperature_channel') or '__measured_temperature__'}", stamp)]
    return []


# ---------------------------------------------------------------- experiment model
# ---------------------------------------------------------------- growers calculator (molar flows, partial pressures)
# Follows the ETEM growers calculator: vapour pressure log10(p/Torr) = B - A/T, p/P in the bubbler,
# partial pressure = molar fraction x reactor pressure, plus the tilt correction of the holder.
GROWER_ROW_KEYS = ["name", "line", "mfcs", "type", "A", "B", "T_C", "gas_factor", "in_ratio"]
GROWER_DEFAULT = {
    "pressure_unit": "Pa",
    "rows": [
        {"name": "AsH3 (30)", "line": "V", "mfcs": "1", "type": "hydride", "gas_factor": 0.861, "in_ratio": True},
        {"name": "AsH3 (100)", "line": "V", "mfcs": "2", "type": "hydride", "gas_factor": 0.861, "in_ratio": True},
        {"name": "PH3", "line": "V", "mfcs": "3", "type": "hydride", "gas_factor": 2.487, "in_ratio": True},
        {"name": "TMSb", "line": "V", "mfcs": "9", "type": "bubbler", "A": 1709, "B": 7.73, "T_C": 5,
         "gas_factor": 2.4, "in_ratio": True},
        {"name": "V H2", "line": "V", "mfcs": "4", "type": "dilution", "gas_factor": 2.4},
        {"name": "V holder", "line": "V", "mfcs": "7", "type": "holder"},
        {"name": "TMGa", "line": "III", "mfcs": "11", "type": "bubbler", "A": 1825, "B": 8.495, "T_C": -15,
         "gas_factor": 0.5, "in_ratio": True},
        {"name": "Cp2Fe", "line": "III", "mfcs": "10", "type": "bubbler", "A": 3680, "B": 10.27, "T_C": 25,
         "gas_factor": 0.5, "in_ratio": True},
        # Preliminary: slope from two Cp2Mn points (0.008 Torr at 25 C, 0.033 Torr at 40 C), anchored at the
        # estimated 0.038 Torr at 20 C for (MeCp)2Mn. Replace with the supplier's curve.
        {"name": "(MeCp)2Mn", "line": "III", "mfcs": "12", "type": "bubbler", "A": 3831, "B": 11.65, "T_C": 25,
         "gas_factor": 0.5, "in_ratio": True},
        {"name": "III H2", "line": "III", "mfcs": "5", "type": "dilution", "gas_factor": 0.5},
        {"name": "III holder", "line": "III", "mfcs": "8", "type": "holder"},
    ],
}
PRESSURE_TO_PA = {"Pa": 1.0, "mbar": 100.0, "Torr": 133.322368}
DERIVED_SUFFIXES = {
    " molar flow": "Molar flow (\u00b5mol/min)",
    " partial pressure (MC1)": "Partial pressure (Pa)",
    " partial pressure (chip)": "Partial pressure (Pa)",
}


def parse_mfcs(text):
    return [int(n) for n in re.findall(r"\d+", str(text))]


def _number(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return None if np.isnan(number) else number


def grower_output_rows(rows):
    """Sources that produce output: hydrides, and bubblers with vapour pressure constants and conditions."""
    result = []
    for row in rows:
        if row.get("type") == "hydride" or (row.get("type") == "bubbler" and all(
                _number(row.get(k)) is not None for k in ("A", "B", "T_C"))):
            if str(row.get("name", "")).strip() and parse_mfcs(row.get("mfcs", "")):
                result.append(row)
    return result


def derived_names(config, with_pressure):
    names = []
    for row in grower_output_rows(config["rows"]):
        names.append(f"{row['name']} molar flow")
        if with_pressure:
            names += [f"{row['name']} partial pressure (MC1)", f"{row['name']} partial pressure (chip)"]
    if grower_output_rows(config["rows"]):
        names.append("V/III ratio (inlet)")
        if with_pressure:
            names.append("V/III ratio (chip)")
    return names


def derived_group(name):
    for suffix, group in DERIVED_SUFFIXES.items():
        if str(name).endswith(suffix):
            return group
    return "V/III ratio"


def tilt_factors(alpha, beta):
    """Tilt correction factors (V line, III line) of the double-tilt holder with injector."""
    a, b = float(alpha), float(beta)
    v = (2.51643 - 0.02618 * a + 6.0343e-5 * a**2 + 1.49139e-4 * a**3 - 2.91609e-6 * a**4 - 1.8886e-6 * a**5
         + 0.01647 * b + 1.17817e-4 * b**2 + 7.27919e-5 * b**3 - 1.08935e-5 * b**4 + 3.67999e-7 * b**5)
    iii = (2.19235 - 0.0051 * a - 1.37075e-5 * a**2 + 1.70957e-5 * a**3 - 6.29634e-7 * a**4 - 2.09571e-7 * a**5
           + 0.007 * b + 4.68211e-5 * b**2 + 8.06234e-5 * b**3 - 3.85854e-6 * b**4 + 1.9907e-7 * b**5)
    return v, iii


def compute_derived(matrix, pressure_pa, config, alpha=0.0, beta=0.0, line_torr=None):
    """{name: Series} of molar flows, partial pressures and V/III ratios over the rows of `matrix` (MFC flows, sccm).

    `pressure_pa` is the reactor (MC1) pressure in Pa on the same index, or None.
    `line_torr` maps "V"/"III" to the logged bubbler line pressure (PC1/PC2, Torr). Bubblers on a line without
    a logged pressure are skipped, and the bubbler terms are undefined where the logged pressure is not positive."""
    rows = config["rows"]
    index = matrix.index

    def flow(mfcs):
        total = pd.Series(0.0, index=index)
        for mfc in parse_mfcs(mfcs):
            if mfc in matrix.columns:
                total = total + matrix[mfc].fillna(0.0)
        return total

    def positive(series):
        return series.where(series > 0)

    holders, lines = {}, {}
    for line in ("V", "III"):
        members = [r for r in rows if r.get("line") == line]
        holders[line] = sum((flow(r["mfcs"]) for r in members if r.get("type") == "holder"),
                            pd.Series(0.0, index=index))
        injected = {id(r): flow(r["mfcs"]) for r in members if r.get("type") != "holder"}
        total = positive(sum(injected.values(), pd.Series(0.0, index=index)))
        weighted = sum((injected[id(r)] * (_number(r.get("gas_factor")) or 0.0) for r in members
                        if r.get("type") != "holder"), pd.Series(0.0, index=index))
        lines[line] = {"inject": injected, "total": total, "gas_factor": (weighted / total).fillna(0.0)}

    tilt = dict(zip(("V", "III"), tilt_factors(alpha, beta)))
    weights = {line: holders[line] * tilt[line] for line in holders}
    weight_sum = positive(weights["V"] + weights["III"])
    holder_sum = positive(holders["V"] + holders["III"])
    gas_factor = ((lines["V"]["gas_factor"] * holders["V"] + lines["III"]["gas_factor"] * holders["III"])
                  / holder_sum).fillna(0.0)
    molar, chip = {}, {}
    out = {}
    for row in grower_output_rows(rows):
        line = row["line"]
        fraction = (lines[line]["inject"][id(row)] / lines[line]["total"]).fillna(0.0)
        carried = 1.0
        if row["type"] == "bubbler":
            logged = (line_torr or {}).get(line)
            if logged is None:
                continue
            vapour_mbar = (1013.25 / 760.0) * 10 ** (float(row["B"]) - float(row["A"]) / (float(row["T_C"]) + 273.15))
            carried = vapour_mbar / (logged.where(logged > 0) * 1.33322368)
        sccm = (holders[line] * fraction * carried).where(fraction > 0, 0.0)
        molar[id(row)] = sccm
        out[f"{row['name']} molar flow"] = sccm * 1e6 / 22400.0
        if pressure_pa is not None:
            out[f"{row['name']} partial pressure (MC1)"] = (sccm / holder_sum).fillna(0.0) * pressure_pa
            line_fraction = (weights[line] / weight_sum).fillna(0.0)
            on_chip = pressure_pa * gas_factor * line_fraction * tilt[line]
            chip[id(row)] = (sccm / positive(holders[line])).fillna(0.0) * on_chip
            out[f"{row['name']} partial pressure (chip)"] = chip[id(row)]
    in_ratio = [r for r in grower_output_rows(rows) if r.get("in_ratio")]
    for label, data in (("inlet", molar), ("chip", chip)):
        group_v = sum((data[id(r)] for r in in_ratio if r["line"] == "V" and id(r) in data), pd.Series(0.0, index=index))
        group_iii = sum((data[id(r)] for r in in_ratio if r["line"] == "III" and id(r) in data),
                        pd.Series(0.0, index=index))
        if data:
            out[f"V/III ratio ({label})"] = group_v / positive(group_iii)
    return out


class Experiment:
    """Loaded sources, time window and events of one experiment."""

    def __init__(self, name, sources, date=None, start="", end="", align=True, user_events=None):
        self.name = name
        self.sources = sources
        self.date = date
        self.start = start or ""
        self.end = end or ""
        self.align = align
        self.user_events = user_events or []
        self.grower = None  # growers-calculator settings for this experiment (see GROWER_DEFAULT)
        self.tilt = (0.0, 0.0)  # holder tilt alpha, beta in degrees

    def source_of(self, kind):
        """First source of a kind; several workbook or pressure files are stitched into one source."""
        matches = [s for s in self.sources if s["kind"] == kind]
        if len(matches) < 2 or kind not in {"workbook", "pressure"}:
            return matches[0] if matches else None
        cache = self.__dict__.setdefault("_merged", {})
        if kind not in cache:
            cache[kind] = {"name": ", ".join(s["name"] for s in matches), "kind": kind,
                           "df": pd.concat([s["df"] for s in matches], ignore_index=True, sort=False)}
        return cache[kind]

    @cached_property
    def gas(self):
        frames = [s["df"] for s in self.sources if s["kind"] == "gas"]
        if not frames:
            return pd.DataFrame(columns=["Time", "Key", "Value_numeric"])
        frame = pd.concat(frames, ignore_index=True, sort=False)
        frame["Key"] = frame["Key"].astype(str)
        frame["Time"] = pd.to_datetime(frame["Time"], errors="coerce")
        return frame.dropna(subset=["Time"]).sort_values("Time").drop_duplicates(["Time", "Key"], keep="last")

    @cached_property
    def schematic_history(self):
        return schematic_history(self.sources)

    @cached_property
    def log_reference_date(self):
        dates = []
        for s in self.sources:
            if s["kind"] in {"pressure", "gas"}:
                dates.extend(pd.to_datetime(s["df"]["Time"], errors="coerce").dropna().dt.date.tolist())
        return pd.Series(dates).value_counts().index[0] if dates else None

    def times(self, source, column=None):
        """Timestamps of a source; temperature-workbook dates are shifted onto the log date when misaligned."""
        frame = source["df"]
        if source["kind"] in {"pressure", "gas"}:
            return pd.to_datetime(frame["Time"], errors="coerce")
        column = column or source_time_column(source)
        raw = frame[column]
        if pd.api.types.is_numeric_dtype(raw):
            times = pd.to_datetime(pd.to_numeric(raw, errors="coerce"), unit="D", origin="1899-12-30", errors="coerce")
        else:
            times = pd.to_datetime(raw, errors="coerce")
        times = pd.Series(times, index=frame.index)
        if source["kind"] == "workbook" and self.align and self.log_reference_date is not None and "__file" in frame:
            for _, idx in frame.groupby("__file", dropna=False).groups.items():
                valid = times.loc[idx].dropna()
                if valid.empty:
                    continue
                delta = (self.log_reference_date - valid.dt.date.value_counts().index[0]).days
                if abs(delta) > 2:
                    times.loc[idx] = times.loc[idx] + pd.to_timedelta(delta, unit="D")
        return times

    @cached_property
    def log_date(self):
        if self.log_reference_date is not None:
            return self.log_reference_date
        dates = []
        for s in self.sources:
            if s["kind"] == "workbook" and source_time_column(s) is not None:
                dates.extend(self.times(s).dropna().dt.date.tolist())
        return pd.Series(dates).value_counts().index[0] if dates else None

    @property
    def effective_date(self):
        return self.date or self.log_date

    def clock(self, text):
        text = (text or "").strip()
        if not re.fullmatch(r"(?:[01]?\d|2[0-3]):[0-5]\d", text) or self.effective_date is None:
            return pd.NaT
        hour, minute = (int(p) for p in text.split(":"))
        return pd.Timestamp(self.effective_date).normalize() + pd.Timedelta(hours=hour, minutes=minute)

    def bounds(self):
        result = []
        for label, text in (("start", self.start), ("end", self.end)):
            value = self.clock(text) if text.strip() else None
            if text.strip() and pd.isna(value):
                raise ValueError(f"Invalid {label} time for {self.name}: use HH:MM.")
            result.append(value)
        if result[0] is not None and result[1] is not None and result[0] > result[1]:
            raise ValueError(f"Start time must be earlier than end time for {self.name}.")
        return tuple(result)

    def default_bounds(self, date_value=None):
        """(start, end) from the overlap of the logs on the date, clipped before the final purge."""
        date_value = date_value or self.effective_date
        if date_value is None:
            return None, None
        ranges = {}
        for s in self.sources:
            kind = s["kind"]
            if kind not in {"gas", "pressure", "workbook"}:
                continue
            if kind == "workbook" and source_time_column(s) is None:
                continue
            times = self.times(s).dropna()
            times = times.loc[times.dt.date.eq(date_value)]
            if not times.empty:
                low, high = ranges.get(kind, (times.min(), times.max()))
                ranges[kind] = (min(low, times.min()), max(high, times.max()))
        if not ranges:
            return None, None
        start = max(b[0] for b in ranges.values())
        end = min(b[1] for b in ranges.values())
        if start > end:
            start, end = ranges[next(k for k in ("gas", "pressure", "workbook") if k in ranges)]
        purge = final_purge_start(self.gas, date_value)
        if purge is not None:
            before = purge.floor("min") - pd.Timedelta(minutes=1)
            if before >= start:
                end = min(end, before)
        if end < start:
            return None, None
        return start.floor("min"), end.floor("min")

    def in_bounds(self, times):
        start, end = self.bounds()
        mask = times.notna()
        if start is not None:
            mask &= times >= start
        if end is not None:
            mask &= times <= end
        return mask

    @cached_property
    def _active_mfcs(self):
        """MFCs whose setpoint was above zero inside the plotted window."""
        start, end = self.bounds()
        date_value = self.effective_date
        gas = self.gas
        active = {}
        for mfc in (1, 3, 4, 5, 9, 10, 11, 12):
            subset = gas.loc[gas["Key"].astype(str) == f"gas.MFC.MFC{mfc}.SetPoint"]
            times = subset["Time"]
            mask = pd.Series(True, index=subset.index)
            if date_value is not None:
                mask &= times.dt.date.eq(date_value)
            if start is not None:
                mask &= times.ge(start)
            if end is not None:
                mask &= times.le(end)
            values = pd.to_numeric(subset["Value_numeric"], errors="coerce")
            active[mfc] = bool((values.gt(0) & mask).any())
        return active

    @cached_property
    def _gas_keys(self):
        return set(self.gas["Key"].astype(str))

    @cached_property
    def _numeric_gas_keys(self):
        return numeric_gas_keys(self.gas)

    def gas_choices(self):
        """(all numeric gas channels, default channels)."""
        gas = self.gas
        if gas.empty:
            return [], []
        present = self._gas_keys
        options = set(self._numeric_gas_keys)
        for mfc in (7, 8):
            if f"gas.MFC.MFC{mfc}.Value" in present:
                options.add(f"gas.MFC.MFC{mfc}.Value")
        for mfc, active in self._active_mfcs.items():
            if active and f"gas.MFC.MFC{mfc}.Value" in present:
                options.add(f"gas.MFC.MFC{mfc}.Value")
        options = sorted(k for k in options if not k.endswith(".SetPoint"))
        preferred = []
        for key in options:
            if not key.endswith(".Value"):
                continue
            match = re.search(r"\.MFC(\d+)\.Value$", key)
            if match:
                mfc = int(match.group(1))
                if mfc in (2, 6) or (mfc not in (7, 8) and not self._active_mfcs.get(mfc, False)):
                    continue
                preferred.append(key)
            elif ".VC." in key:
                preferred.append(key)
        return options, preferred

    @property
    def has_manual_temperature_only(self):
        workbook = self.source_of("workbook")
        has_events = any(e.get("kind") == "temperature" for e in self.user_events)
        return has_events and (workbook is None or temperature_columns(workbook)[1] is None)

    def series_options(self):
        """[(kind, channel)] plottable for this experiment."""
        selections = []
        gas_done = False
        for kind in ("gas", "pressure", "workbook", "table"):
            for source in (s for s in self.sources if s["kind"] == kind):
                if kind == "gas":
                    if gas_done:
                        continue
                    gas_done = True
                    names = self.gas_choices()[0]
                else:
                    names = numeric_columns(source["df"])
                for name in names:
                    if (kind, name) not in selections:
                        selections.append((kind, name))
        if self.has_manual_temperature_only:
            selections.append(("manual_temperature", "T set (manual)"))
        if self.grower and not self._mfc_matrix.empty:
            selections += [("derived", n) for n in derived_names(self._available_grower(), self._reactor_pressure() is not None)]
        return selections

    def default_series(self):
        _, preferred = self.gas_choices()
        if preferred:
            return [("gas", p) for p in preferred]
        pressure = self.source_of("pressure")
        if pressure is not None and "MC1" in pressure["df"].columns:
            return [("pressure", "MC1")]
        measured = measured_temperature_column(self.source_of("workbook"))
        return [("workbook", measured)] if measured else []

    @cached_property
    def auto_events(self):
        events = []
        gas = self.gas
        if not gas.empty:
            for line_id, line in GAS_LINES.items():
                clusters = []
                for change in line_setpoint_changes(gas, line):
                    if not clusters or change["time"] - clusters[-1][0]["time"] > AUTO_GAS_GROUP_WINDOW:
                        clusters.append([change])
                    else:
                        clusters[-1].append(change)
                for cluster in clusters:
                    state_time = max(c["source_time"] for c in cluster)
                    events.append({"experiment": self.name, "time": max(c["time"] for c in cluster),
                                   "kind": "grouped_gas", "direction": "none", "source": "automatic",
                                   "line": line_id, "component_changes": cluster,
                                   **gas_settings_at(gas, line, state_time)})
        workbook = self.source_of("workbook")
        if workbook is not None:
            time_col, set_col, meas_col = temperature_columns(workbook)
            if time_col is not None and set_col is not None and meas_col is not None:
                data = pd.DataFrame({"Time": self.times(workbook, time_col),
                                     "Value": pd.to_numeric(workbook["df"][set_col], errors="coerce")}).dropna()
                data = data.sort_values("Time").drop_duplicates("Time", keep="last")
                data["Minute"] = data["Time"].dt.floor("min")
                data = data.drop_duplicates("Minute", keep="last").drop(columns="Minute")
                for row in data.loc[data["Value"].ne(data["Value"].shift())].itertuples(index=False):
                    events.append({"experiment": self.name, "time": row.Time.floor("min"), "kind": "temperature",
                                   "direction": "none", "source": "automatic",
                                   "temperature_channel": set_col, "setpoint": float(row.Value),
                                   "note": f"T={format_number(row.Value)} deg C"})
        for entry in events:
            entry["key"] = event_key(entry)
        return events

    @property
    def events(self):
        for entry in self.user_events:
            entry["key"] = event_key(entry)
        return self.auto_events + self.user_events

    def series(self, selection):
        """Plot data for a (kind, channel) selection inside the time window, or None."""
        kind, name = selection
        if kind == "manual_temperature":
            return self._manual_temperature_series(selection)
        if kind == "derived":
            return self._derived_series(selection)
        source = self.source_of(kind)
        if source is None:
            return None
        if kind == "gas":
            subset = self.gas.loc[self.gas["Key"].astype(str) == str(name)]
            times, values = subset["Time"], pd.to_numeric(subset["Value_numeric"], errors="coerce")
        else:
            if name not in source["df"].columns:
                return None
            column = source_time_column(source)
            if column is None:
                return None
            times = self.times(source, column)
            values = pd.to_numeric(source["df"][name], errors="coerce")
        data = pd.DataFrame({"Time": np.asarray(times), "Value": np.asarray(values)}).dropna()
        data = data.sort_values("Time").drop_duplicates("Time", keep="last")
        data = data.loc[self.in_bounds(data["Time"])]
        if data.empty:
            return None
        return {"selection": selection, "kind": kind, "name": str(name), "label": str(name),
                "unit_group": unit_group(kind, name), "times": data["Time"].reset_index(drop=True),
                "values": data["Value"].reset_index(drop=True), "step": False}

    @cached_property
    def _mfc_matrix(self):
        """MFC flows (sccm) with one column per MFC number, forward-filled over all log timestamps."""
        gas = self.gas
        if gas.empty:
            return pd.DataFrame()
        keys = gas["Key"].astype(str)
        mask = keys.str.fullmatch(r"gas\.MFC\.MFC\d+\.Value")
        if not mask.any():
            return pd.DataFrame()
        sub = pd.DataFrame({"Time": gas.loc[mask, "Time"].to_numpy(),
                            "MFC": keys[mask].str.extract(r"MFC(\d+)", expand=False).astype(int).to_numpy(),
                            "Value": pd.to_numeric(gas.loc[mask, "Value_numeric"], errors="coerce").to_numpy()})
        return sub.pivot_table(index="Time", columns="MFC", values="Value", aggfunc="last").sort_index().ffill()

    @cached_property
    def _logged_lines(self):
        """Lines whose bubbler pressure is logged: V (PC1 = VPC1) and/or III (PC2 = VPC2)."""
        if self.gas.empty:
            return set()
        keys = set(self.gas["Key"].astype(str).unique())
        return {line for line, pc in (("V", "VPC1"), ("III", "VPC2")) if f"gas.VPC.{pc}.Value" in keys}

    def _available_grower(self):
        """The grower config without bubblers whose line pressure is not logged."""
        config = dict(self.grower)
        config["rows"] = [r for r in config["rows"]
                          if r.get("type") != "bubbler" or r.get("line") in self._logged_lines]
        return config

    def _line_pressures_torr(self, index):
        """Logged bubbler line pressures {"V": PC1, "III": PC2} in Torr (the PCs log kPa), on `index`."""
        gas = self.gas
        out = {}
        if gas.empty:
            return out
        keys = gas["Key"].astype(str)
        for line, pc in (("V", "VPC1"), ("III", "VPC2")):
            mask = keys == f"gas.VPC.{pc}.Value"
            if not mask.any():
                continue
            readings = pd.DataFrame({"Time": pd.to_datetime(gas.loc[mask, "Time"]).to_numpy(),
                                     "P": pd.to_numeric(gas.loc[mask, "Value_numeric"], errors="coerce").to_numpy()})
            readings = readings.dropna().sort_values("Time")
            if readings.empty:
                continue
            merged = pd.merge_asof(pd.DataFrame({"Time": pd.to_datetime(index)}), readings, on="Time",
                                   direction="backward")
            out[line] = pd.Series(merged["P"].to_numpy() * 7.50062, index=index)
        return out

    def _reactor_pressure(self, index=None):
        """MC1 pressure in Pa at the given times (nearest reading), or None if there is no MC1 log."""
        source = self.source_of("pressure")
        if source is None or "MC1" not in source["df"].columns:
            return None
        column = source_time_column(source)
        if column is None:
            return None
        if index is None:
            return True
        readings = pd.DataFrame({"Time": pd.to_datetime(np.asarray(self.times(source, column))),
                                 "P": pd.to_numeric(source["df"]["MC1"], errors="coerce").to_numpy()})
        readings = readings.dropna().sort_values("Time")
        merged = pd.merge_asof(pd.DataFrame({"Time": pd.to_datetime(index)}), readings, on="Time",
                               direction="nearest")
        unit = (self.grower or {}).get("pressure_unit", "Pa")
        return pd.Series(merged["P"].to_numpy() * PRESSURE_TO_PA.get(unit, 1.0), index=index)

    def _derived_series(self, selection):
        config = self.grower
        matrix = self._mfc_matrix
        if not config or matrix.empty:
            return None
        key = (json.dumps(config, sort_keys=True, default=str), tuple(self.tilt))
        cache = self.__dict__.setdefault("_derived_cache", {})
        if key not in cache:
            pressure = self._reactor_pressure(matrix.index) if self._reactor_pressure() is not None else None
            cache[key] = compute_derived(matrix, pressure, config, *self.tilt,
                                         line_torr=self._line_pressures_torr(matrix.index))
        values = cache[key].get(selection[1])
        if values is None:
            return None
        data = pd.DataFrame({"Time": np.asarray(matrix.index), "Value": values.to_numpy(dtype=float)})
        data = data.replace([np.inf, -np.inf], np.nan).dropna()
        data = data.loc[self.in_bounds(data["Time"])]
        if data.empty:
            return None
        return {"selection": selection, "kind": "derived", "name": selection[1], "label": selection[1],
                "unit_group": derived_group(selection[1]), "times": data["Time"].reset_index(drop=True),
                "values": data["Value"].reset_index(drop=True), "step": False}

    def _manual_temperature_series(self, selection):
        events = sorted((e for e in self.user_events if e.get("kind") == "temperature"), key=lambda e: e["time"])
        if not events:
            return None
        start, end = self.bounds()
        start = pd.Timestamp(start) if start is not None else pd.Timestamp(events[0]["time"])
        end = pd.Timestamp(end) if end is not None else pd.Timestamp(events[-1]["time"])
        points = step_points([(e["time"], e["setpoint"]) for e in events], start, end, start, end)
        if not points:
            return None
        return {"selection": selection, "kind": "manual_temperature", "name": selection[1], "label": selection[1],
                "unit_group": "Temperature", "times": pd.Series([p[0] for p in points]),
                "values": pd.Series([p[1] for p in points]), "step": True}

    def _event_setpoints(self, key):
        """(time, value) of a setpoint key as recorded in gas events, including manual entries."""
        return [(change["time"], change.get("value")) for event in self.events if event.get("kind") == "grouped_gas"
                for change in event.get("component_changes") or [] if change.get("key") == key]

    def setpoint_candidates(self):
        """[(kind, name)] of plottable channels that have a setpoint to draw as a dashed line."""
        found = []
        gas = self.gas
        if not gas.empty:
            present = self._gas_keys | {c.get("key") for e in self.user_events if e.get("kind") == "grouped_gas"
                                        for c in e.get("component_changes") or []}
            for key in self.gas_choices()[0]:
                if key.endswith(".Value") and key.rsplit(".", 1)[0] + ".SetPoint" in present:
                    found.append(("gas", key))
        workbook = self.source_of("workbook")
        measured = measured_temperature_column(workbook)
        if measured is not None and (temperature_columns(workbook)[1] is not None
                                     or any(e.get("kind") == "temperature" for e in self.user_events)):
            found.append(("workbook", measured))
        return found

    def setpoint_overlay(self, entry):
        """Step points of the setpoint belonging to a plotted series, or []."""
        return self.setpoint_points(entry["kind"], entry["name"], entry["times"].min(), entry["times"].max())

    def setpoint_points(self, kind, name, plot_start, plot_end):
        start, end = self.bounds()
        pairs = []
        if kind == "gas":
            key = str(name).rsplit(".", 1)[0] + ".SetPoint"
            subset = self.gas.loc[self.gas["Key"].astype(str) == key]
            data = pd.DataFrame({"Time": np.asarray(subset["Time"]),
                                 "Value": np.asarray(pd.to_numeric(subset["Value_numeric"], errors="coerce"))})
            data = data.dropna().sort_values("Time").drop_duplicates("Time", keep="last")
            data = data.loc[data["Value"].ne(data["Value"].shift())]
            pairs = list(zip(data["Time"], data["Value"])) + self._event_setpoints(key)
        elif kind == "workbook":
            set_col = temperature_columns(self.source_of("workbook"))[1]
            measured = measured_temperature_column(self.source_of("workbook"))
            pairs = [(e["time"], e["setpoint"]) for e in self.events if e.get("kind") == "temperature"
                     and (e.get("temperature_channel") == name
                          or (e.get("temperature_channel") == "__temperature_setpoint__" and set_col == name)
                          or (e.get("temperature_channel") == "__measured_temperature__" and measured == name))]
        else:
            return []
        return step_points(pairs, start, end, plot_start, plot_end)

    def annotation_marks(self, selected_keys):
        """Spans and vertical lines for the selected events inside the time window."""
        start, end = self.bounds()
        events = self.events
        marks = []
        changes = {}
        for event in events:
            for channel, stamp in _event_channel_changes(event):
                changes.setdefault(channel, []).append((stamp, event["key"]))
        for items in changes.values():
            items.sort(key=lambda i: (i[0], i[1]))
            for (t1, k1), (t2, k2) in zip(items, items[1:]):
                if k1 not in selected_keys or k2 not in selected_keys:
                    continue
                left = max(t1, start) if start is not None else t1
                right = min(t2, end) if end is not None else t2
                if left < right:
                    marks.append({"type": "span", "start": left, "end": right, "color": "rgba(150,150,150,0.18)"})
        for event in events:
            if event["key"] not in selected_keys:
                continue
            stamp = pd.Timestamp(event["time"])
            if (start is not None and stamp < start) or (end is not None and stamp > end):
                continue
            is_note = event.get("kind", "note") == "note"
            if is_note and event.get("end_time") is not None:
                last = pd.Timestamp(event["end_time"])
                left = max(stamp, start) if start is not None else stamp
                right = min(last, end) if end is not None else last
                if left < right:
                    marks.append({"type": "span", "start": left, "end": right, "color": "rgba(150,150,150,0.18)"})
            marks.append({"type": "line", "time": stamp, "is_note": is_note, "label": annotation_label(event)})
        return marks
