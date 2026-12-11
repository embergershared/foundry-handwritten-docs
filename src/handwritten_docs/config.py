"""One configuration boundary; only the separate recognize stage reads live targets."""

import os
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class Settings(BaseModel):
    """Limits and algorithm versions are part of every provenance/approval digest."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    dpi: int = Field(default=144, ge=72, le=300)
    max_input_bytes: int = Field(default=50_000_000, ge=1)
    max_pages: int = Field(default=20, ge=1, le=100)
    max_pixels: int = Field(default=30_000_000, ge=1)
    max_json_bytes: int = Field(default=20_000_000, ge=1)
    max_regions_per_page: int = Field(default=200, ge=1, le=2000)
    max_words_per_page: int = Field(default=20000, ge=1)
    ink_threshold: int = Field(default=220, ge=1, le=254)
    background_tolerance: int = Field(default=8, ge=0, le=20)
    margin_pixels: int = Field(default=3, ge=2, le=20)
    min_font_points: float = Field(default=7, ge=6, le=24)
    max_font_points: float = Field(default=16, ge=7, le=72)
    # Missed-ink detection: ink no DI word covers becomes a review item, never a value.
    # Sizes in display points so they hold at any render dpi.
    ink_spot_min_height_points: float = Field(default=6, gt=0, le=72)
    ink_spot_min_width_points: float = Field(default=3, gt=0, le=72)
    ink_spot_max_height_points: float = Field(default=40, gt=0, le=200)
    ink_spot_max_width_fraction: float = Field(default=0.3, gt=0, le=1)
    ink_spot_word_padding_points: float = Field(default=1.5, ge=0, le=12)
    ink_spot_link_points: float = Field(default=1, gt=0, le=6)
    ocr_threshold: float = Field(default=0.99, ge=0, le=1)
    style_threshold: float = Field(default=0.99, ge=0, le=1)
    calibration_id: str | None = None
    algorithm: str = "uniform-mask-v1"
    prompt_version: str = "literal-v2"
    di_api_version: str = "2024-11-30"
    font_path: Path | None = None
    font_license_path: Path | None = None


def load_settings(path: Path | None = None) -> Settings:
    """Read configuration once; no secret files are loaded."""
    settings = Settings.model_validate_json(path.read_bytes()) if path else Settings()
    font = os.environ.get("HANDWRITTEN_DOCS_FONT")
    return settings.model_copy(update={"font_path": Path(font)}) if font else settings


class ServiceSettings(BaseModel):
    """Live recognition targets. Kept out of Settings so analysis digests do not change."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    tenant_id: str = Field(min_length=1)
    di_endpoint: str = Field(min_length=1)
    openai_endpoint: str = Field(min_length=1)
    vision_deployment: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
    openai_api_version: str = "2024-10-21"
    max_crops_per_page: int = Field(default=40, ge=0, le=200)
    crop_margin_points: float = Field(default=12, ge=0, le=72)
    # The page image sent to DI and vision. Separate from the analysis `Settings.dpi`, which
    # drives export masks; DI coordinates are scaled by page size, so the two may differ.
    # 300 dpi with ocrHighResolution read the most of the short marks DI otherwise missed and
    # put no text on blank areas in the first page measured (docs/handwriting-poc.md).
    render_dpi: int = Field(default=300, ge=72, le=300)
    di_features: tuple[Literal["ocrHighResolution", "formulas"], ...] = ("ocrHighResolution",)


# The azd environment exposes these names as provisioning outputs.
SERVICE_ENVIRONMENT = {
    "tenant_id": "AZURE_TENANT_ID",
    "di_endpoint": "AZURE_DOCUMENT_INTELLIGENCE_ENDPOINT",
    "openai_endpoint": "AZURE_OPENAI_ENDPOINT",
    "vision_deployment": "AZURE_VISION_DEPLOYMENT",
}
# Optional recognition tuning; unset keeps the ServiceSettings defaults.
SERVICE_OPTIONS = {
    "render_dpi": "HANDWRITTEN_DOCS_RENDER_DPI",
    "di_features": "HANDWRITTEN_DOCS_DI_FEATURES",
}


def load_service_settings() -> ServiceSettings:
    """Read live targets from the environment only; never from files or the command line."""
    missing = [
        name for name in SERVICE_ENVIRONMENT.values() if not os.environ.get(name, "").strip()
    ]
    if missing:
        raise ValueError("missing live recognition settings: " + ", ".join(missing))
    values: dict = {key: os.environ[name].strip() for key, name in SERVICE_ENVIRONMENT.items()}
    if dpi := os.environ.get(SERVICE_OPTIONS["render_dpi"], "").strip():
        values["render_dpi"] = dpi
    if (features := os.environ.get(SERVICE_OPTIONS["di_features"])) is not None:
        values["di_features"] = tuple(f.strip() for f in features.split(",") if f.strip())
    return ServiceSettings(**values)
