"""Quantachrome PoreMaster / PoroWin .PRM reader and PoroWin's moving-average data reduction.

A .PRM file is text: ``KEY : value`` header lines, then ``TOTAL POINTS : n`` followed by one
``pressure[psia] volume[cc]`` pair per line.  The point validation below follows PoroWin 8.01
(the last occurrence of the maximum pressure ends the intrusion branch; pressure must rise
strictly during intrusion and fall strictly during extrusion; at a repeated pressure the larger
volume is kept on intrusion and the smaller on extrusion).  Volumes are never clipped or made
monotonic here.

Checked against PoroWin's own tables for its demo files.  Not handled: the ``MERGED DATA`` block
of auto-merged files and a blank-cell file named in the header (a warning is raised instead).
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from smp_parser import MeasurementPoint, SMPFile
from mercury_app.i18n import tr

PRM_MAX_PRESSURE_PSIA = 60000.0
POROWIN_WINDOW = 11
_NUMBER = re.compile(r"\s*[-+]?(\d+\.?\d*([eE][-+]?\d+)?|\.\d+([eE][-+]?\d+)?)")
_PUNCTUATION = set("!\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~")


@dataclass
class PRMFile(SMPFile):
    """A PRM file mapped onto the structure the calculations already use (absolute mL, psia)."""

    source_format: str = "prm"
    sample_volume_mL: float = 0.0          # bulk sample volume entered by the operator
    run_mode: str = ""                     # HP RUN MODE: FIXED / AUTO / other (step-wise)
    acquired_point_count: int = 0
    # Runtime choice: "porowin" (11-point moving average, as PoroWin reports; the default for
    # this vendor's files) or "microactive".
    derivative_smoothing: str = "porowin"

    @property
    def mercury_mass_g(self) -> float:
        return math.nan                    # PRM bulk volume comes from sample_volume_mL instead


def _number(text: str, default: float = 0.0) -> float:
    match = _NUMBER.match(text or "")
    return float(match.group(0)) if match else default


def _read(path: Path) -> tuple[dict[str, str], list[float], list[float]]:
    text = path.read_bytes().decode("latin1").replace("\r\n", "\n").replace("\r", "\n")
    lines = iter(text.split("\n"))
    header: dict[str, str] = {}
    pressures: list[float] = []
    volumes: list[float] = []
    for line in lines:
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        key = " ".join(key.upper().split())
        header[key] = value.strip()
        if key != "TOTAL POINTS":
            continue
        for row in lines:
            body = row.strip()
            if body.upper() in ("INTRUSION", "EXTRUSION"):
                continue
            if not body or not (body[0].isdigit() or body[0] in _PUNCTUATION):
                break
            tokens = body.split()
            pressure = _number(tokens[0])
            if pressure > PRM_MAX_PRESSURE_PSIA:
                continue
            pressures.append(pressure)
            volumes.append(_number(tokens[1]) if len(tokens) > 1 else 0.0)
    return header, pressures, volumes


def validate_points(pressures, volumes) -> tuple[list[float], list[float], int]:
    """PoroWin's point validation: (pressure, volume, intrusion point count)."""
    raw_p: list[float] = []
    raw_v: list[float] = []
    for pressure, volume in zip(pressures, volumes):
        # A pressure drop within the first five readings restarts the run from that reading.
        if 0 < len(raw_p) < 5 and pressure < raw_p[-1]:
            raw_p, raw_v = [], []
        if pressure > 0:
            raw_p.append(float(pressure))
            raw_v.append(float(volume))
    if not raw_p:
        return [], [], 0
    peak = max(raw_p)
    last_peak = len(raw_p) - 1 - raw_p[::-1].index(peak)

    out_p, out_v = [raw_p[0]], [raw_v[0]]
    for index in range(1, last_peak):
        if raw_p[index] > out_p[-1]:
            out_p.append(raw_p[index])
            out_v.append(raw_v[index])
        elif raw_p[index] == out_p[-1] and raw_v[index] > out_v[-1]:
            out_v[-1] = raw_v[index]
    intrusion_count = len(out_p)
    # PoroWin starts the extrusion chain from the last accepted intrusion reading, before the
    # maximum-pressure reading is put back.
    for index in range(max(last_peak, 1), len(raw_p)):
        if raw_p[index] < out_p[-1]:
            out_p.append(raw_p[index])
            out_v.append(raw_v[index])
        elif raw_p[index] == out_p[-1] and raw_v[index] < out_v[-1]:
            out_v[-1] = raw_v[index]
    # The maximum-pressure reading closes the intrusion branch.
    last = intrusion_count - 1
    if out_p[last] < peak:
        if raw_v[last_peak] > out_v[last]:
            out_p.insert(intrusion_count, peak)
            out_v.insert(intrusion_count, raw_v[last_peak])
            intrusion_count += 1
        else:
            out_p[last] = peak
    return out_p, out_v, intrusion_count


def parse_prm(filepath: str | Path) -> PRMFile:
    path = Path(filepath)
    header, pressures, volumes = _read(path)
    if "TOTAL POINTS" not in header:
        raise ValueError(tr("不是有效的 PRM 文件：缺少 TOTAL POINTS 数据段。"))
    valid_p, valid_v, intrusion_count = validate_points(pressures, volumes)
    if intrusion_count < 2:
        raise ValueError(tr("PRM 文件的有效进汞点不足。"))
    mass = _number(header.get("SAMPLE WEIGHT", ""))
    if not mass > 0:
        raise ValueError(tr("PRM 文件的样品质量无效。"))

    prm = PRMFile(file_path=str(path))
    prm.measurement_basis = "intrusion_volume_mL"
    prm.raw_points = [
        MeasurementPoint(pressure_psia=p, capacitance_pF=None, timestamp=None, intrusion_volume_mL=v)
        for p, v in zip(valid_p, valid_v)
    ]
    prm.intrusion_point_count = intrusion_count
    prm.acquired_point_count = len(pressures)
    prm.sample_mass_g = mass
    prm.sample_volume_mL = _number(header.get("SAMPLE VOLUME", ""))
    prm.sample_name = header.get("SAMPLE ID", "") or path.stem
    prm.material.name = header.get("SAMPLE DESC", "")
    prm.operator = header.get("OPERATOR", "")
    prm.created = header.get("DATE", "")
    prm.adv_contact_angle_deg = _number(header.get("CONTACT ANGLE INTR", ""), 140.0)
    prm.rec_contact_angle_deg = _number(header.get("CONTACT ANGLE EXTR", ""), 140.0)
    prm.surface_tension_dynes_cm = _number(header.get("SURFACE TENSION", ""), 480.0)
    prm.mercury_density_gmL = _number(header.get("HG DENSITY", ""), 13.5335)
    prm.mercury_temperature_C = _number(header.get("TEMPERATURE", ""))
    prm.run_mode = header.get("HP RUN MODE", "").strip().upper()
    prm.instrument_name = "Quantachrome PoreMaster"
    prm.instrument_model = "PoreMaster"
    prm.analysis_software = "PoroWin"
    prm.analysis_software_version = header.get("SOFTWARE VERSION", "")
    prm.software_version = header.get("SOFTWARE VERSION", "")

    dropped = len(pressures) - len(valid_p)
    if dropped:
        prm.warnings.append(
            tr("PRM 共 {0} 个采集点，按 PoroWin 的规则剔除 {1} 个压力未单调变化的点。", len(pressures), dropped))
    if prm.sample_volume_mL > 0:
        prm.warnings.append(
            tr("体积密度和孔隙率按 PRM 文件记录的样品体积 {0:g} cc 计算；该值由操作者在康塔软件中输入，未输入实际值时这些结果不可信。", prm.sample_volume_mL))
    if header.get("BLANK CELL FILE"):
        prm.warnings.append(
            tr("PRM 文件指定了空白样品池文件（{0}），本软件未自动扣除。", header['BLANK CELL FILE']))
    if "MERGED DATA" in header:
        prm.warnings.append(tr("PRM 文件含合并数据段（MERGED DATA），本软件只读取主数据段。"))
    return prm


def _moving_average(values: np.ndarray, width: int) -> np.ndarray:
    """Centred mean whose half-width shrinks to the distance from the nearer end."""
    count = len(values)
    if width < 2 or count == 0:
        return values.astype(float)
    half = (width - 1) // 2
    out = np.empty(count, dtype=float)
    for index in range(count):
        reach = min(half, index, count - 1 - index)
        out[index] = values[index - reach:index + reach + 1].mean()
    return out


def porowin_reduction(pressure, volume, intrusion_count: int, theta_deg: float, gamma: float,
                      stepwise: bool = False, width: int = POROWIN_WINDOW) -> dict[str, np.ndarray]:
    """PoroWin's reduction of validated points (volume already normalised to mL/g).

    Pressure and volume are replaced by their moving averages (each branch separately); the
    interval derivatives |dV/dP| and |dV/dlogP| of those are averaged again over the same window,
    truncated at the branch ends.  dV/dD is |dV/dP|·Pm²/(2·k·γ·|cosθ|) with Pm the interval's mean
    pressure.  Step-wise runs are not smoothed.  Returned derivatives are positive on both branches.
    """
    p = np.asarray(pressure, dtype=float)
    v = np.asarray(volume, dtype=float)
    count, n_in = len(p), int(intrusion_count)
    if not stepwise:
        p = np.concatenate([_moving_average(p[:n_in], width), _moving_average(p[n_in:], width)])
        v = np.concatenate([_moving_average(v[:n_in], width), _moving_average(v[n_in:], width)])

    raw_dp = np.zeros(count)
    raw_log = np.zeros(count)
    with np.errstate(divide="ignore", invalid="ignore"):
        raw_dp[1:] = np.abs(np.diff(v) / np.diff(p))
        raw_log[1:] = np.abs(np.diff(v) / np.log10(p[1:] / p[:-1]))

    window = 1 if stepwise else min(width, n_in)
    if window % 2 == 0:
        window -= 1
    half = (window - 1) // 2
    smooth_dp = np.zeros(count)
    smooth_log = np.zeros(count)
    for index in range(count):
        lo, hi = (0, n_in) if index < n_in else (n_in, count)
        if lo + half <= index < hi - half:
            start, stop = index - half, index + half
        elif index < lo + half:
            start, stop = lo, index + half
        else:
            start, stop = index - half, hi - 1
        smooth_dp[index] = raw_dp[start:stop + 1].mean()
        smooth_log[index] = raw_log[start:stop + 1].mean()

    # r[Å] = -2900.7536·γ·cosθ / P, so dV/dD[mL/g/nm] = dV/dP · Pm² · 10 · 0.000344738 / (-2γcosθ).
    factor = 10.0 * 0.000344738 / (-2.0 * float(gamma) * math.cos(math.radians(float(theta_deg))))
    mid = p.copy()
    mid[1:] = (p[1:] + p[:-1]) / 2.0
    scale = factor * mid * mid
    return {
        "pressure": p, "volume": v,
        "diff_raw": raw_dp * scale, "diff_smooth": smooth_dp * scale,
        "log_raw": raw_log, "log_smooth": smooth_log,
    }
