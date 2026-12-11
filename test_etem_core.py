import pandas as pd
import pytest

import etem_core as core

GAS_CSV = (
    b'STATE,24-Apr-2025 10:00:00.000,gas.MFC.MFC7.Value,1.5\n'
    b'STATE,24-Apr-2025 10:01:00.000,gas.MFC.MFC7.Value,2.5\n'
    b'ACTION,24-Apr-2025 10:00:30.000,gas.MFC.MFC1.SetPoint,5\n'
    b'ACTION,24-Apr-2025 10:00:30.000,gas.VPC.VPC1.SetPoint,100\n'
    b'ACTION,24-Apr-2025 10:00:40.000,gas.MFC.MFC7.SetPoint,50\n'
    b'STATE,24-Apr-2025 10:01:00.000,gas.ConnectionTest,text\n'
)


def make_experiment(**kwargs):
    return core.Experiment("exp", core.load_data_file("gas.csv", GAS_CSV), **kwargs)


def test_gas_log_series_and_window():
    exp = make_experiment()
    assert ("gas", "gas.MFC.MFC7.Value") in exp.series_options()
    data = exp.series(("gas", "gas.MFC.MFC7.Value"))
    assert list(data["values"]) == [1.5, 2.5]
    assert exp.default_bounds()[0] == pd.Timestamp("2025-04-24 10:00")
    exp.start, exp.end = "10:00", "10:00"
    assert list(exp.series(("gas", "gas.MFC.MFC7.Value"))["values"]) == [1.5]


def test_automatic_gas_event_and_setpoint_overlay():
    exp = make_experiment()
    event = next(e for e in exp.events if e["kind"] == "grouped_gas" and e["line"] == "V")
    assert core.annotation_label(event) == "AsH3 5/100/50"
    marks = exp.annotation_marks({event["key"]})
    assert any(m["type"] == "line" and m["label"] == "AsH3 5/100/50" for m in marks)
    series = exp.series(("gas", "gas.MFC.MFC7.Value"))
    assert [p[1] for p in exp.setpoint_overlay(series)][0] == 50.0


def test_manual_temperature_becomes_t_set_series_and_roundtrips():
    exp = make_experiment()
    stamp = pd.Timestamp("2025-04-24 10:00")
    exp.user_events = [{"kind": "temperature", "time": stamp, "direction": "none", "setpoint": 300.0,
                        "temperature_channel": "__temperature_setpoint__", "note": "T=300 deg C",
                        "experiment": "exp", "source": "user"}]
    assert ("manual_temperature", "T set (manual)") in exp.series_options()
    assert set(exp.series(("manual_temperature", "T set (manual)"))["values"]) == {300.0}
    text = core.manual_document_text("", "exp", exp.user_events)
    loaded = core.parse_manual_events(core.read_manual_document(text), "exp")
    assert loaded[0]["setpoint"] == 300.0 and loaded[0]["time"] == stamp


def test_invalid_window_is_rejected():
    exp = make_experiment(start="25:00")
    with pytest.raises(ValueError):
        exp.bounds()


def test_unsupported_file_is_rejected():
    with pytest.raises(ValueError):
        core.load_data_file("notes.docx", b"")


def test_schematic_history_uses_reported_states_not_commands():
    payload = (
        b"STATE,24-Apr-2025 10:02:00.000,gas.Valves.SV1,'closed'\n"
        b"ACTION,24-Apr-2025 10:01:00.000,gas.Valves.SV1,'open'\n"
        b"STATE,24-Apr-2025 10:00:00.000,gas.Valves.SV1,'open'\n"
        b"STATE,24-Apr-2025 10:00:00.000,gas.MFC.MFC7.Value,1.5\n"
        b"STATE,24-Apr-2025 10:01:00.000,gas.MFC.MFC7.Value,bad\n"
    )
    history = core.schematic_history(core.load_data_file("gas.csv", payload))
    start = int(pd.Timestamp("2025-04-24 10:00").value // 1_000_000)
    assert history["channels"]["gas.Valves.SV1"] == [[start, "open"], [start + 120000, "closed"]]
    assert history["channels"]["gas.MFC.MFC7.Value"] == [[start, 1.5], [start + 60000, None]]
    assert history["start"] == start and history["end"] == start + 120000


def test_schematic_history_handles_unavailable_and_invalid_valve_states():
    assert core.schematic_history([]) is None
    payload = b"STATE,24-Apr-2025 10:00:00.000,gas.Valves.SV1,'unknown'\n"
    history = core.schematic_history(core.load_data_file("gas.csv", payload))
    assert history["channels"]["gas.Valves.SV1"][0][1] is None


def test_schematic_history_retains_connection_boundaries():
    payload = (
        b"GENERAL,24-Apr-2025 10:00:00.000,gas.,Connected to device\n"
        b"STATE,24-Apr-2025 10:00:01.000,gas.Valves.SV1,'open'\n"
        b"GENERAL,24-Apr-2025 10:01:00.000,gas.,Disconnected from device\n"
        b"GENERAL,24-Apr-2025 10:02:00.000,gas.,Connected to device\n"
    )
    history = core.schematic_history(core.load_data_file("gas.csv", payload))
    start = int(pd.Timestamp("2025-04-24 10:00").value // 1_000_000)
    assert history["connections"] == [[start, True], [start + 60000, False], [start + 120000, True]]
