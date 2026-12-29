"""Quantachrome .PRM import and the PoroWin 11-point moving-average option."""
import os
import re
from pathlib import Path

import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from mercury_app.core import calculate_microactive, load_smp, summary_metrics  # noqa: E402
from mercury_app.core.prm_parser import parse_prm, porowin_reduction, validate_points  # noqa: E402

HEADER = """SAMPLE WEIGHT : 0.500000
SAMPLE VOLUME : 0.400000
SAMPLE ID : synthetic
SAMPLE DESC : test powder
OPERATOR : QA
DATE : 01/02/03
CONTACT ANGLE INTR : 140.000000
CONTACT ANGLE EXTR : 140.000000
SURFACE TENSION : 480.000000
HG DENSITY : 13.534000
HP RUN MODE : AUTO
"""


def _write_prm(path, header=HEADER, extra_rows=()):
    """A smooth scan: 60 intrusion readings up to 30000 psia, then 30 extrusion readings."""
    up = np.geomspace(20.0, 30000.0, 60)
    down = np.geomspace(29000.0, 100.0, 30)
    curve = lambda p: 0.1 * (1.0 + np.tanh(np.log10(p) - 3.0))          # mL
    rows = [f"{p:.6f} {curve(p):.6f} " for p in up]
    rows += [f"{p:.6f} {curve(p) + 0.02:.6f} " for p in down]
    rows[5:5] = list(extra_rows)
    path.write_text(header + f"TOTAL POINTS : {len(rows)}\n" + "\n".join(rows) + "\n", encoding="latin1")
    return path


def test_point_validation_follows_porowin():
    pressure = [1.0, 2.0, 3.0, 4.0, 10.0, 20.0, 20.0, 15.0, 30.0, 40.0, 40.0, 25.0, 25.0, 5.0]
    volume = [0.0, 0.0, 0.0, 0.0, 0.0, 0.1, 0.15, 0.2, 0.3, 0.39, 0.4, 0.35, 0.33, 0.1]
    p, v, intrusion = validate_points(pressure, volume)
    p, v, intrusion = p[4:], v[4:], intrusion - 4
    # 15 psia is dropped; at the repeated 20 psia the larger volume wins; the last 40 psia
    # reading ends the intrusion branch but, as in PoroWin, the first one's volume is kept;
    # at the repeated 25 psia the smaller volume wins.
    assert p == [10.0, 20.0, 30.0, 40.0, 25.0, 5.0]
    assert v == [0.0, 0.15, 0.3, 0.39, 0.33, 0.1]
    assert intrusion == 4
    # a pressure drop within the first five readings restarts the run from that reading
    assert validate_points([5.0, 6.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 5.5], [0.3, 0.3, 0.0, 0.1, 0.2, 0.3, 0.4, 0.5, 0.45]) == (
        [2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 5.5], [0.0, 0.1, 0.2, 0.3, 0.4, 0.5, 0.45], 6)


def test_prm_file_loads_into_the_common_result(tmp_path):
    path = _write_prm(tmp_path / "sample.prm", extra_rows=["70000.0 9.0 ", "1.0 0.5 "])
    prm = parse_prm(path)
    assert prm.source_format == "prm" and prm.measurement_basis == "intrusion_volume_mL"
    assert prm.acquired_point_count == 91          # the 70000 psia line is not a reading
    # Dropped: the 1 psia dip, and the first extrusion reading (29000 psia), which is not below the
    # last intrusion reading before the maximum -- PoroWin compares against that one.
    assert prm.intrusion_point_count == 60 and len(prm.raw_points) == 89
    assert (prm.sample_mass_g, prm.sample_volume_mL) == (0.5, 0.4)
    assert (prm.adv_contact_angle_deg, prm.surface_tension_dynes_cm) == (140.0, 480.0)

    assert prm.derivative_smoothing == "porowin"      # the vendor's own reduction is the default
    prm.derivative_smoothing = "microactive"
    result = calculate_microactive(prm)
    assert load_smp(path).metadata["derivative_smoothing"] == "porowin"
    assert result.sample_name == "synthetic"
    assert result.metadata["source_format"] == "prm"
    assert result.metadata["derivative_smoothing"] == "microactive"
    assert int(np.sum(result.is_extrusion < 0.5)) == 60
    assert result.max_pressure == pytest.approx(30000.0)
    assert result.total_pore_volume == pytest.approx(0.1 * (1 + np.tanh(np.log10(30000.0) - 3.0)) / 0.5, abs=2e-6)
    assert result.diameter[0] == pytest.approx(-4 * 0.48 * np.cos(np.radians(140)) / (20.0 * 6894.757) * 1e9)
    summary = summary_metrics(result)
    assert summary.bulk_density == pytest.approx(0.5 / 0.4)       # weight / bulk sample volume
    assert 0 < summary.porosity < 100
    # a different contact angle recalculates like an SMP sample
    assert calculate_microactive(prm, adv_contact_angle_deg=130.0).diameter[0] < result.diameter[0]


def test_prm_without_data_or_weight_is_rejected(tmp_path):
    bad = tmp_path / "bad.prm"
    bad.write_text("SAMPLE WEIGHT : 1.0\n", encoding="latin1")
    with pytest.raises(ValueError):
        parse_prm(bad)
    with pytest.raises(ValueError):
        parse_prm(_write_prm(tmp_path / "noweight.prm", header=HEADER.replace("0.500000", "0.000000")))


def test_porowin_reduction_windows_and_derivatives():
    pressure = np.geomspace(10.0, 10000.0, 31)
    volume = 0.05 * np.log10(pressure)                 # dV/dlogP = 0.05 everywhere
    both_p = np.concatenate([pressure, pressure[::-1][1:6]])
    both_v = np.concatenate([volume, volume[::-1][1:6]])
    reduced = porowin_reduction(both_p, both_v, 31, 140.0, 480.0)
    # ends are kept; an interior point is the mean of 11 readings; branches are averaged separately
    assert reduced["pressure"][0] == 10.0 and reduced["pressure"][30] == 10000.0
    assert reduced["pressure"][15] == pytest.approx(pressure[10:21].mean())
    assert reduced["pressure"][31] == both_p[31]
    assert reduced["volume"][2] == pytest.approx(volume[0:5].mean())
    p, v = reduced["pressure"], reduced["volume"]
    raw = abs((v[16] - v[15]) / np.log10(p[16] / p[15]))
    assert reduced["log_raw"][16] == pytest.approx(raw)
    assert reduced["log_smooth"][16] == pytest.approx(reduced["log_raw"][11:22].mean())
    assert reduced["log_smooth"][1] == pytest.approx(reduced["log_raw"][0:7].mean())      # truncated at the start
    assert reduced["log_smooth"][12:19] == pytest.approx(0.05, rel=0.02)
    assert np.all(reduced["log_smooth"] >= 0) and np.all(reduced["diff_smooth"] >= 0)
    # dV/dD = dV/dP * P/D at the interval's mean pressure (D = C/P)
    mid = (p[16] + p[15]) / 2
    constant = -4 * 0.48 * np.cos(np.radians(140)) / 6894.757 * 1e9      # nm·psia
    expected = abs((v[16] - v[15]) / (p[16] - p[15])) * mid * mid / constant
    assert reduced["diff_raw"][16] == pytest.approx(expected, rel=2e-5)
    # step-wise runs are left unsmoothed
    stepwise = porowin_reduction(both_p, both_v, 31, 140.0, 480.0, stepwise=True)
    assert np.array_equal(stepwise["pressure"], both_p)
    assert np.array_equal(stepwise["log_smooth"], stepwise["log_raw"])


def test_porowin_smoothing_changes_only_the_reduction(tmp_path):
    prm = parse_prm(_write_prm(tmp_path / "sample.prm"))
    prm.derivative_smoothing = "microactive"
    plain = calculate_microactive(prm)
    prm.derivative_smoothing = "porowin"
    smoothed = calculate_microactive(prm)
    assert smoothed.metadata["derivative_smoothing"] == "porowin"
    assert len(smoothed.pressure) == len(plain.pressure)
    assert smoothed.total_pore_volume == pytest.approx(plain.total_pore_volume)   # the end points are not averaged
    assert not np.allclose(smoothed.pressure, plain.pressure)
    intrusion = smoothed.is_extrusion < 0.5
    assert np.all(smoothed.log_diff_intrusion[intrusion] >= 0)
    assert np.all(smoothed.log_diff_intrusion[~intrusion] <= 0)       # same sign convention as MicroActive mode
    assert any("11 点滑动平均" in warning for warning in smoothed.metadata["warnings"])


def test_smoothing_is_per_sample_and_follows_the_three_buttons(tmp_path):
    from mercury_app.ui.main_window import MainWindow
    window = MainWindow()
    try:
        window.load_files([_write_prm(tmp_path / name) for name in ("one.prm", "two.PRM", "three.prm")])
        combo = window.prm_smoothing_combo
        porowin = combo.model().item(combo.findData("porowin"))
        modes = lambda: [r.metadata["derivative_smoothing"] for r in window.results]
        assert modes() == ["porowin"] * 3                         # PRM samples default to PoroWin
        window.sample_list.selectRow(0)
        assert combo.currentData() == "porowin"
        before = window.results[0].pressure.copy()

        # the choice belongs to the current sample
        combo.setCurrentIndex(combo.findData("microactive"))
        assert modes() == ["microactive", "porowin", "porowin"]
        assert not np.allclose(window.results[0].pressure, before)
        window.sample_list.selectRow(1)
        assert combo.currentData() == "porowin"
        window.sample_list.selectRow(0)
        assert combo.currentData() == "microactive"

        # 全部应用 hands the current sample's smoothing and branches to every sample
        window.distribution_extrusion_check.setChecked(True)
        window.distribution_apply_all_button.click()
        assert modes() == ["microactive"] * 3
        assert all(window._distribution_branches_for(r) == (True, True) for r in window.results)
        # 默认 restores the current sample only
        window.distribution_default_button.click()
        assert modes() == ["porowin", "microactive", "microactive"]
        assert np.allclose(window.results[0].pressure, before)
        assert window._distribution_branches_for(window.results[0]) == (True, False)
        assert window._distribution_branches_for(window.results[1]) == (True, True)
        # 全部默认 restores every sample
        window.distribution_all_default_button.click()
        assert modes() == ["porowin"] * 3
        assert all(window._distribution_branches_for(r) == (True, False) for r in window.results)

        # With an SMP sample active the PoroWin entry cannot be chosen and the box shows MicroActive;
        # applying from it leaves the PRM samples' smoothing alone.
        window.results[1].raw_smp.source_format = "smp"          # stands in for an SMP sample
        window.sample_list.selectRow(1)
        assert window.active_index == 1
        assert not porowin.isEnabled() and combo.currentData() == "microactive"
        window.distribution_apply_all_button.click()
        assert window.results[0].metadata["derivative_smoothing"] == "porowin"
        window.sample_list.selectRow(0)
        assert porowin.isEnabled() and combo.currentData() == "porowin"
    finally:
        window.close()


# ---- PoroWin's own printed tables for its demo file (available on the development machine only)
VENDOR = Path(r"C:\smptest\pw")
TABLES = VENDOR / "porowin_ref" / "out"
needs_vendor = pytest.mark.skipif(
    not ((VENDOR / "DEMOHP1.PRM").exists() and (TABLES / "DEMOHP1_451.txt").exists()),
    reason="PoroWin demo file and table dumps not available")
_ROW = re.compile(r"^\s*" + r"\s+".join([r"([-+0-9.Ee]+)"] * 7) + r"\s*$")


def _table(name):
    text = (TABLES / name).read_bytes().decode("latin1")
    return np.array([[float(x) for x in m.groups()] for m in map(_ROW.match, text.splitlines()) if m])


@needs_vendor
@pytest.mark.parametrize("table, extrusion", [("DEMOHP1_451.txt", False), ("DEMOHP1_454.txt", True)])
def test_porowin_mode_reproduces_the_vendor_tables(table, extrusion):
    prm = parse_prm(VENDOR / "DEMOHP1.PRM")
    prm.derivative_smoothing = "porowin"
    result = calculate_microactive(prm)
    rows = (result.is_extrusion > 0.5) if extrusion else (result.is_extrusion < 0.5)
    vendor = _table(table)
    assert len(vendor) == int(rows.sum())
    sign = -1.0 if extrusion else 1.0
    # On the flat plateau PoroWin prints single-precision rounding noise (up to 1e-3 cc/(µm·g),
    # 1e-5 cc/g) where the true derivative is zero; the absolute tolerances cover that.
    assert np.allclose(result.pressure[rows], vendor[:, 0], rtol=0, atol=6e-4 + 6e-7 * vendor[:, 0])
    assert np.allclose(result.diameter[rows] / 1000.0, vendor[:, 1], rtol=1e-3)            # µm
    assert np.allclose(result.cum_volume[rows], vendor[:, 2], rtol=0, atol=6e-5)
    assert np.allclose(sign * result.diff_intrusion[rows] * 1000.0, vendor[:, 5], rtol=2e-3, atol=2e-3)
    assert np.allclose(sign * result.log_diff_intrusion[rows], vendor[:, 6], rtol=2e-3, atol=2e-5)
