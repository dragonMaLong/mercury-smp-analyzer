from __future__ import annotations

from pathlib import Path

from smp_parser import (  # Reuse the currently validated reverse-engineered parser.
    AnalysisResult,
    MaterialInfo,
    MeasurementPoint,
    PenetrometerInfo,
    PressureStep,
    SMPFile,
    SMPParser,
    _washburn,
    BlankCurve,
    blank_curve_value,
)


def parse_smp(filepath: str | Path) -> SMPFile:
    """Parse a sample file (Micromeritics .SMP or Quantachrome .PRM) into the raw structure."""
    if Path(filepath).suffix.lower() == ".prm":
        from .prm_parser import parse_prm
        return parse_prm(filepath)
    return SMPParser().parse(str(filepath))


__all__ = [
    "AnalysisResult",
    "MaterialInfo",
    "MeasurementPoint",
    "PenetrometerInfo",
    "PressureStep",
    "SMPFile",
    "SMPParser",
    "_washburn",
    "BlankCurve",
    "blank_curve_value",
    "parse_smp",
]

