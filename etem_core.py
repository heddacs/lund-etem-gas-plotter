"""File readers and image helpers for the ETEM plotter (no Streamlit dependency)."""
import csv
import re
import struct
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from io import BytesIO, StringIO

import numpy as np
import pandas as pd
from PIL import Image

Image.MAX_IMAGE_PIXELS = None
_NUM = re.compile(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[Ee][-+]?\d+)?")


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


def load_data_file(name, payload):
    """Return a list of data sources from one uploaded file, sniffing its format."""
    lower = name.casefold()
    if lower.endswith((".xlsx", ".xlsm")):
        return read_workbook(name, payload)
    if lower.endswith((".txt", ".tsv", ".dat")):
        return [read_pressure(name, payload)]
    if lower.endswith(".csv"):
        try:
            return [read_gas_log(name, payload)]
        except ValueError:
            frame = pd.read_csv(BytesIO(payload))
            return [{"name": name, "kind": "table", "df": frame}]
    raise ValueError(f"Unsupported file type: {name}")


def series_options(source):
    """Channel names that can be plotted from a source."""
    frame = source["df"]
    if source["kind"] == "gas":
        return sorted(str(k) for k, g in frame.groupby("Key")["Value_numeric"] if g.dropna().ne(0).any())
    return [c for c in frame.columns if c != "Time" and not str(c).startswith("__")
            and pd.to_numeric(frame[c], errors="coerce").notna().any()]


def time_column(source):
    if source["kind"] in {"gas", "pressure"}:
        return "Time"
    frame = source["df"]
    return next((c for c in frame.columns if any(w in str(c).casefold() for w in ("time", "date"))), None)


def series_values(source, name):
    frame = source["df"]
    if source["kind"] == "gas":
        subset = frame.loc[frame["Key"].astype(str) == str(name)]
        times, values = subset["Time"], subset["Value_numeric"]
    else:
        column = time_column(source)
        raw = frame[column]
        if pd.api.types.is_numeric_dtype(raw):
            times = pd.to_datetime(pd.to_numeric(raw, errors="coerce"), unit="D", origin="1899-12-30", errors="coerce")
        else:
            times = pd.to_datetime(raw, errors="coerce")
        values = pd.to_numeric(frame[name], errors="coerce")
    result = pd.DataFrame({"Time": pd.Series(times).values, "Value": pd.Series(values).values})
    return result.dropna().sort_values("Time").drop_duplicates("Time", keep="last")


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
    """Decode one TIFF and keep only its timestamp and binned pixels (the full image is discarded)."""
    with Image.open(BytesIO(payload)) as image:
        timestamp = image_timestamp(image)
        if timestamp is None:
            return None
        rgb = image.convert("RGB")
        binned = rgb.reduce(factor) if factor > 1 else rgb
        return {"name": name, "time": timestamp, "pixels": np.asarray(binned)}


def process_tiffs(files, factor, workers=4):
    """files: [(name, bytes)]. Returns (records sorted by time, skipped names, errors)."""
    records, skipped, errors = [], [], []

    def work(item):
        try:
            return item[0], process_tiff(item[0], item[1], factor), None
        except (OSError, ValueError) as exc:
            return item[0], None, str(exc)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        for name, record, error in pool.map(work, files):
            if error:
                errors.append(f"{name}: {error}")
            elif record is None:
                skipped.append(name)
            else:
                records.append(record)
    records.sort(key=lambda r: (r["time"], r["name"].casefold()))
    return records, skipped, errors
