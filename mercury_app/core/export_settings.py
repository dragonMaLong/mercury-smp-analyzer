"""Persistent export/display preferences shared by the toolbar and result table."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

EXPORT_FORMATS = {"xlsx": "Excel 工作簿 (.xlsx)", "pdf": "PDF 报告 (.pdf)"}
EXPORT_SECTIONS = {"distribution": "孔径分布", "mayer": "Mayer Stowe", "pore": "孔结构",
                   "cavity": "腔喉比", "fractal": "分形维数", "core": "岩心分析"}
# Rock-core convention: Pc(MPa)·r(μm) = 2σ|cosθ| = 0.735.
ROCK_CONTACT_ANGLE_DEG = 140.0
ROCK_SURFACE_TENSION_DYNES_CM = 480.0


def _flag(value) -> bool:
    if isinstance(value, str):
        return value.lower() not in {"false", "0", "no", ""}
    return bool(value)


def _number(value, default, low, high) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return number if low < number < high else default


@dataclass
class AppSettings:
    export_format: str
    export_directory: Path
    samples_as_columns: bool = True
    # Applied to files as they are imported, in place of the values stored in the file.
    rock_parameters_enabled: bool = False
    rock_contact_angle_deg: float = ROCK_CONTACT_ANGLE_DEG
    rock_surface_tension_dynes_cm: float = ROCK_SURFACE_TENSION_DYNES_CM
    # Optional report sections.
    export_fractal: bool = True
    export_core: bool = True
    export_distribution: bool = True
    export_mayer: bool = True
    export_pore: bool = True
    export_cavity: bool = True

    @classmethod
    def from_settings(cls, settings, default_directory: Path | None = None) -> "AppSettings":
        fallback = Path(default_directory or Path.home())
        directory = Path(str(settings.value("export_directory", str(fallback))))
        if not directory.is_dir():
            directory = fallback
        file_format = str(settings.value("export/default_format", "xlsx"))
        if file_format not in EXPORT_FORMATS:
            file_format = "xlsx"
        orientation = settings.value("display/samples_as_columns", True)
        return cls(
            file_format, directory, _flag(orientation),
            _flag(settings.value("rock/default_parameters_enabled", False)),
            _number(settings.value("rock/contact_angle_deg", ROCK_CONTACT_ANGLE_DEG), ROCK_CONTACT_ANGLE_DEG, 90, 180),
            _number(settings.value("rock/surface_tension_dynes_cm", ROCK_SURFACE_TENSION_DYNES_CM),
                    ROCK_SURFACE_TENSION_DYNES_CM, 100, 600),
            **{f"export_{key}": _flag(settings.value(f"export/include_{key}", True))
               for key in EXPORT_SECTIONS},
        )

    def save(self, settings) -> None:
        settings.setValue("export/default_format", self.export_format if self.export_format in EXPORT_FORMATS else "xlsx")
        settings.setValue("export_directory", str(self.export_directory))
        settings.setValue("display/samples_as_columns", bool(self.samples_as_columns))
        settings.setValue("rock/default_parameters_enabled", bool(self.rock_parameters_enabled))
        settings.setValue("rock/contact_angle_deg", float(self.rock_contact_angle_deg))
        settings.setValue("rock/surface_tension_dynes_cm", float(self.rock_surface_tension_dynes_cm))
        for key in EXPORT_SECTIONS:
            settings.setValue(f"export/include_{key}", bool(getattr(self, f"export_{key}")))
