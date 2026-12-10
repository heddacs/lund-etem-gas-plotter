import pandas as pd
import pytest

import etem_core as core

GAS_CSV = (
    b'Record,24-Apr-2025 10:00:00.000,gas.MFC.MFC7.Value,1.5\n'
    b'Record,24-Apr-2025 10:01:00.000,gas.MFC.MFC7.Value,2.5\n'
    b'Record,24-Apr-2025 10:01:00.000,gas.ConnectionTest,text\n'
)


def test_gas_log_lists_only_numeric_channels_and_sorts_values():
    source = core.load_data_file("gas.csv", GAS_CSV)[0]
    assert core.series_options(source) == ["gas.MFC.MFC7.Value"]
    values = core.series_values(source, "gas.MFC.MFC7.Value")
    assert list(values["Value"]) == [1.5, 2.5]
    assert values["Time"].iloc[0] == pd.Timestamp("2025-04-24 10:00:00")


def test_unsupported_file_is_rejected():
    with pytest.raises(ValueError):
        core.load_data_file("notes.docx", b"")
