"""One configuration boundary; only the separate recognize stage reads live targets."""

import os
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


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
    # Table-of-contents profile (layout.py): a row's indent level starts a new level where its
    # left edge is more than this far right of the previous one.
    toc_indent_points: float = Field(default=8, gt=0, le=72)
    ocr_threshold: float = Field(default=0.99, ge=0, le=1)
    style_threshold: float = Field(default=0.99, ge=0, le=1)
    # Repeated-word check (repeats.py): across the selected pages, a word one letter away (two
    # letters from `repeat_long_length` letters) from a spelling both readings agree on in
    # another item is flagged, with that spelling offered. Shorter words are not compared.
    repeat_min_length: int = Field(default=3, ge=1, le=20)
    repeat_long_length: int = Field(default=8, ge=2, le=40)
    repeat_max_length: int = Field(default=40, ge=2, le=200)
    repeat_skip_plural: bool = True
    repeat_strip_characters: str = ".,;:!?()[]\"'/&-"
    calibration_id: str | None = None
    algorithm: str = "uniform-mask-v1"
    prompt_version: str = "literal-v4"
    di_api_version: str = "2024-11-30"
    font_path: Path | None = None
    font_license_path: Path | None = None


def load_settings(path: Path | None = None) -> Settings:
    """Read configuration once; no secret files are loaded."""
    settings = Settings.model_validate_json(path.read_bytes()) if path else Settings()
    font = os.environ.get("HANDWRITTEN_DOCS_FONT")
    return settings.model_copy(update={"font_path": Path(font)}) if font else settings


# Named recognition inputs: the page image sent to DI and the vision model. Switch with
# HANDWRITTEN_DOCS_RECOGNITION_PROFILE to compare runs (docs/handwriting-poc.md, "Recognition
# inputs measured"). The first one is the default (it reads the measured page best, #43); a new
# profile is one more entry here.
RECOGNITION_PROFILES: dict[str, dict[str, Any]] = {
    "300dpi-ocrhighres": {"render_dpi": 300, "di_features": ("ocrHighResolution",)},
    "144dpi": {"render_dpi": 144, "di_features": ()},
}
DEFAULT_RECOGNITION_PROFILE = next(iter(RECOGNITION_PROFILES))


class ServiceSettings(BaseModel):
    """Live recognition targets. Kept out of Settings so analysis digests do not change."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    tenant_id: str = Field(min_length=1)
    di_endpoint: str = Field(min_length=1)
    openai_endpoint: str = Field(min_length=1)
    vision_deployment: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
    openai_api_version: str = "2024-10-21"
    # The vision pass reads every unit (a DI line, or ink DI did not read) in its
    # own request: a full-width row band, `band_margin_points` above and below the unit, with
    # the unit marked by a red rectangle `target_padding_points` outside its ink.
    max_units_per_page: int = Field(default=150, ge=0, le=500)
    band_margin_points: float = Field(default=12, ge=0, le=72)
    target_padding_points: float = Field(default=2, ge=0, le=12)
    target_line_points: float = Field(default=1, gt=0, le=4)
    # Pacing for the deployment's limits (50 capacity units: 50 requests and 50,000 tokens a
    # minute). Azure counts `max_tokens` in each request's token estimate, and one request is
    # about 1,500 estimated tokens, so tokens bind first: 30 a minute stays under both.
    vision_requests_per_minute: int = Field(default=30, ge=1, le=10_000)
    vision_max_output_tokens: int = Field(default=400, ge=50, le=4000)
    # A 429 was not processed, so resending it is safe; bounded, and logged on every wait.
    vision_rate_limit_retries: int = Field(default=4, ge=0, le=10)
    vision_rate_limit_max_wait_seconds: float = Field(default=60, gt=0, le=600)
    # Filled from the profile. Separate from the analysis `Settings.dpi`, which drives export
    # masks; DI coordinates are scaled by page size, so the two may differ.
    recognition_profile: str = DEFAULT_RECOGNITION_PROFILE
    render_dpi: int = Field(ge=72, le=300)
    di_features: tuple[Literal["ocrHighResolution", "formulas"], ...]
    # Page-type profiles (layout.py): a unit in a known page layout (a table of contents) gets a
    # context line saying which column it is in. On by default on measured evidence (#36,
    # docs/handwriting-poc.md, "Page-type profiles measured"); HANDWRITTEN_DOCS_PAGE_PROFILES=off.
    page_profiles: bool = True

    @model_validator(mode="before")
    @classmethod
    def apply_profile(cls, data: Any) -> Any:
        """Fill the render dpi and DI add-ons from the named profile."""
        if isinstance(data, dict):
            profile = data.get("recognition_profile", DEFAULT_RECOGNITION_PROFILE)
            if profile not in RECOGNITION_PROFILES:
                raise ValueError(
                    "unknown recognition profile; use one of: " + ", ".join(RECOGNITION_PROFILES)
                )
            data = RECOGNITION_PROFILES[profile] | data
        return data


# The azd environment exposes these names as provisioning outputs.
SERVICE_ENVIRONMENT = {
    "tenant_id": "AZURE_TENANT_ID",
    "di_endpoint": "AZURE_DOCUMENT_INTELLIGENCE_ENDPOINT",
    "openai_endpoint": "AZURE_OPENAI_ENDPOINT",
    "vision_deployment": "AZURE_VISION_DEPLOYMENT",
}
# Optional recognition tuning; unset keeps the ServiceSettings defaults.
SERVICE_OPTIONS = {
    "recognition_profile": "HANDWRITTEN_DOCS_RECOGNITION_PROFILE",
    "page_profiles": "HANDWRITTEN_DOCS_PAGE_PROFILES",
}


def load_service_settings() -> ServiceSettings:
    """Read live targets from the environment only; never from files or the command line."""
    missing = [
        name for name in SERVICE_ENVIRONMENT.values() if not os.environ.get(name, "").strip()
    ]
    if missing:
        raise ValueError("missing live recognition settings: " + ", ".join(missing))
    values: dict = {key: os.environ[name].strip() for key, name in SERVICE_ENVIRONMENT.items()}
    if profile := os.environ.get(SERVICE_OPTIONS["recognition_profile"], "").strip():
        values["recognition_profile"] = profile
    if switch := os.environ.get(SERVICE_OPTIONS["page_profiles"], "").strip().lower():
        if switch not in ("on", "off"):
            raise ValueError(SERVICE_OPTIONS["page_profiles"] + " must be on or off")
        values["page_profiles"] = switch == "on"
    return ServiceSettings(**values)
