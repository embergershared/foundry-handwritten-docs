"""One configuration boundary; only the recognize and index stages read live targets."""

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


# Comparison page (compare.py): units of different runs sharing at least this much of their boxes
# (intersection over union) are the same row. Kept out of Settings: it never changes an analysis.
COMPARE_UNIT_OVERLAP = 0.5

# Named recognition inputs: the page image sent to DI and the vision model. Switch with
# HANDWRITTEN_DOCS_RECOGNITION_PROFILE to compare runs (docs/handwriting-poc.md, "Recognition
# inputs measured"). The first one is the default (it reads the measured page best, #43); a new
# profile is one more entry here.
RECOGNITION_PROFILES: dict[str, dict[str, Any]] = {
    "300dpi-ocrhighres": {"render_dpi": 300, "di_features": ("ocrHighResolution",)},
    "144dpi": {"render_dpi": 144, "di_features": ()},
}
DEFAULT_RECOGNITION_PROFILE = next(iter(RECOGNITION_PROFILES))

# Named vision models: the deployment that reads each unit and how it is called. Switch with
# HANDWRITTEN_DOCS_VISION_MODEL to compare runs (docs/handwriting-poc.md, "Vision models
# compared"). The first one is the default. Each entry names the
# azd outputs holding its endpoint and deployment (infra/main.bicep). Reasoning models take
# `max_completion_tokens`, which also covers their hidden reasoning tokens, and no temperature;
# they are called through the v1 API, which carries `reasoning_effort`. Azure counts the output
# cap in each request's token estimate, so a model's requests per minute and its deployment's
# capacity are sized together: 30 requests of about 1,100 prompt tokens plus a 4,000-token cap
# need about 153,000 tokens a minute.
VISION_MODELS: dict[str, dict[str, Any]] = {
    # The default since #29: the most accurate on the measured page (docs/handwriting-poc.md).
    # GPT-6.2 is not offered in the main region, so it lives in a second Foundry account.
    "gpt-6.2-sol": {
        "endpoint_env": "AZURE_VISION_COMPARE_OPENAI_ENDPOINT",
        "deployment_env": "AZURE_VISION_GPT62_SOL_DEPLOYMENT",
        "openai_api_version": "v1",
        "vision_reasoning_effort": "medium",
        "vision_max_output_tokens": 4000,
        "vision_requests_per_minute": 30,
    },
    # The earlier default, regional Standard in the main account.
    "gpt-4.1": {
        "endpoint_env": "AZURE_OPENAI_ENDPOINT",
        "deployment_env": "AZURE_VISION_DEPLOYMENT",
        "openai_api_version": "2024-10-21",
        "vision_reasoning_effort": None,
        "vision_max_output_tokens": 400,
        "vision_requests_per_minute": 30,
    },
    "gpt-6-astra": {
        "endpoint_env": "AZURE_OPENAI_ENDPOINT",
        "deployment_env": "AZURE_VISION_GPT6_ASTRA_DEPLOYMENT",
        "openai_api_version": "v1",
        "vision_reasoning_effort": "medium",
        "vision_max_output_tokens": 4000,
        "vision_requests_per_minute": 30,
    },
    "gpt-6.1-sol": {
        "endpoint_env": "AZURE_OPENAI_ENDPOINT",
        "deployment_env": "AZURE_VISION_GPT61_SOL_DEPLOYMENT",
        "openai_api_version": "v1",
        "vision_reasoning_effort": "medium",
        "vision_max_output_tokens": 4000,
        "vision_requests_per_minute": 30,
    },
    "gpt-6.2-astra": {
        "endpoint_env": "AZURE_VISION_COMPARE_OPENAI_ENDPOINT",
        "deployment_env": "AZURE_VISION_GPT62_ASTRA_DEPLOYMENT",
        "openai_api_version": "v1",
        "vision_reasoning_effort": "medium",
        "vision_max_output_tokens": 4000,
        "vision_requests_per_minute": 30,
    },
}
DEFAULT_VISION_MODEL = next(iter(VISION_MODELS))


class ServiceSettings(BaseModel):
    """Live recognition targets. Kept out of Settings so analysis digests do not change."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    tenant_id: str = Field(min_length=1)
    di_endpoint: str = Field(min_length=1)
    openai_endpoint: str = Field(min_length=1)
    vision_deployment: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
    # Filled from VISION_MODELS; "v1" is the versionless v1 API.
    vision_model: str = DEFAULT_VISION_MODEL
    openai_api_version: str = Field(min_length=1)
    vision_reasoning_effort: Literal["none", "low", "medium", "high", "xhigh"] | None
    # The vision pass reads every unit (a DI line, or ink DI did not read) in its
    # own request: a full-width row band, `band_margin_points` above and below the unit, with
    # the unit marked by a red rectangle `target_padding_points` outside its ink.
    max_units_per_page: int = Field(default=150, ge=0, le=500)
    band_margin_points: float = Field(default=12, ge=0, le=72)
    target_padding_points: float = Field(default=2, ge=0, le=12)
    target_line_points: float = Field(default=1, gt=0, le=4)
    # Pacing for the deployment's limits, filled from VISION_MODELS (GPT-4.1 at 50 capacity
    # units: 50 requests and 50,000 tokens a minute; Azure counts the output cap in each
    # request's token estimate, about 1,500 tokens, so 30 a minute stays under both).
    vision_requests_per_minute: int = Field(ge=1, le=10_000)
    vision_max_output_tokens: int = Field(ge=50, le=32_000)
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
        """Fill the render dpi, DI add-ons and vision request from the named profile and model."""
        if isinstance(data, dict):
            profile = data.get("recognition_profile", DEFAULT_RECOGNITION_PROFILE)
            if profile not in RECOGNITION_PROFILES:
                raise ValueError(
                    "unknown recognition profile; use one of: " + ", ".join(RECOGNITION_PROFILES)
                )
            model = data.get("vision_model", DEFAULT_VISION_MODEL)
            if model not in VISION_MODELS:
                raise ValueError("unknown vision model; use one of: " + ", ".join(VISION_MODELS))
            request = {
                key: value
                for key, value in VISION_MODELS[model].items()
                if key not in ("endpoint_env", "deployment_env")
            }
            data = RECOGNITION_PROFILES[profile] | request | data
        return data


class SaveSettings(BaseModel):
    """What people save in the reader (saves.py). Kept out of Settings: it changes no analysis."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    # A saved line is found again in another run when one line overlaps its box at least this much
    # (intersection over union). Measured on 2026-12-17 on the seven pages with several runs: with
    # the same recognition profile 0 to 2.4% of a page's lines are then left for a person, with the
    # other profile 0 to 24%. A higher value leaves more of them and makes no match safer.
    same_place: float = Field(default=0.7, gt=0.5, le=1)
    # A box drawn by a person, in points: a smaller one is a slip of the pointer.
    smallest_box_points: float = Field(default=3, gt=0, le=72)
    lock_wait_seconds: float = Field(default=5, ge=0, le=60)


# The name saves are signed with. Unset: the account the Azure CLI is signed in with.
REVIEWER_ENVIRONMENT = "HANDWRITTEN_DOCS_REVIEWER"


def load_reviewer() -> str:
    """The reviewer's name from the environment, or nothing."""
    return os.environ.get(REVIEWER_ENVIRONMENT, "").strip()


class ReaderSettings(BaseModel):
    """The side-by-side reader's page (reader.py). Kept out of Settings: it changes no analysis."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    port: int = Field(default=8765, ge=0, le=65535)
    # Letters are shrunk to fit their line, never below this size on screen; then they are cut.
    smallest_text_px: float = Field(default=9, ge=6, le=20)
    # A tall box is often a short word with room around it.
    largest_text_pt: float = Field(default=20, ge=8, le=72)
    # The share of a line's height and width its letters may fill.
    line_fill: float = Field(default=0.75, gt=0, le=1)
    width_fill: float = Field(default=0.97, gt=0, le=1)
    # 1 fits the page to its side. A page opens at the first of these, from 1 up, where a PDF point
    # takes at least this many pixels.
    smallest_point_px: float = Field(default=0.7, gt=0, le=4)
    zooms: list[float] = [0.5, 0.75, 1, 1.25, 1.5, 2, 2.5, 3, 4]
    # Pages this many screens above and below the view are filled; the others are emptied.
    near_screens: float = Field(default=1.5, ge=0, le=5)
    load_delay_ms: int = Field(default=80, ge=0, le=1000)
    # The line's part of the scan above its editor, at most this high.
    crop_height_px: int = Field(default=110, ge=20, le=400)
    # One line of text, its box and its IDs; a text holds at most 4,000 characters.
    max_save_bytes: int = Field(default=32_000, ge=1_000, le=1_000_000)
    # How long to wait for the Azure CLI's answer about who is signed in.
    sign_in_wait_seconds: float = Field(default=20, gt=0, le=120)


class BatchSettings(BaseModel):
    """Reading a long document (batch.py). Kept out of Settings and of the page keys."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    # A service failure on this many pages in a row stops the run: the service is down or accepts
    # none of the requests, and each further page could cost or be left with an unknown outcome.
    max_service_failures: int = Field(default=3, ge=1, le=20)
    # The estimate shown before a start: averages of the seven pages read with the default model
    # and profile on 2026-12-13 (574 units), and their densest page. A unit is a line or a mark.
    units_per_page: int = Field(default=82, ge=1)
    dense_units_per_page: int = Field(default=133, ge=1)
    seconds_per_unit: float = Field(default=2.2, gt=0)
    prompt_tokens_per_unit: int = Field(default=750, ge=1)
    completion_tokens_per_unit: int = Field(default=55, ge=1)


# USD list prices, pay as you go, from https://prices.azure.com/api/retail/prices on 2026-12-17.
# An estimate for a person to agree to, never the bill: offers, taxes and cached input are not in
# it. Document Intelligence S0, per page: "Pre-built Pages" (layout) and "Add-on for Pages".
LAYOUT_PAGE_PRICE = 10 / 1000
ADD_ON_PAGE_PRICE = 6 / 1000
# Vision models, per token (input, output): US Data Zone Standard, short context, US regions. A
# model without a price here is read all the same; its cost is then shown as not known.
VISION_TOKEN_PRICES: dict[str, tuple[float, float]] = {
    "gpt-6.2-sol": (2.2 / 1_000_000, 11.0 / 1_000_000),
}


# The azd environment exposes these names as provisioning outputs; the vision endpoint and
# deployment are read from the outputs the selected vision model names (VISION_MODELS).
SERVICE_ENVIRONMENT = {
    "tenant_id": "AZURE_TENANT_ID",
    "di_endpoint": "AZURE_DOCUMENT_INTELLIGENCE_ENDPOINT",
}
# Optional recognition tuning; unset keeps the ServiceSettings defaults.
SERVICE_OPTIONS = {
    "recognition_profile": "HANDWRITTEN_DOCS_RECOGNITION_PROFILE",
    "vision_model": "HANDWRITTEN_DOCS_VISION_MODEL",
    "page_profiles": "HANDWRITTEN_DOCS_PAGE_PROFILES",
    "max_units_per_page": "HANDWRITTEN_DOCS_MAX_UNITS_PER_PAGE",
}


def load_service_settings() -> ServiceSettings:
    """Read live targets from the environment only; never from files or the command line."""
    options = {
        key: value
        for key, name in SERVICE_OPTIONS.items()
        if (value := os.environ.get(name, "").strip())
    }
    model = options.get("vision_model", DEFAULT_VISION_MODEL)
    if model not in VISION_MODELS:
        raise ValueError("unknown vision model; use one of: " + ", ".join(VISION_MODELS))
    targets = SERVICE_ENVIRONMENT | {
        "openai_endpoint": VISION_MODELS[model]["endpoint_env"],
        "vision_deployment": VISION_MODELS[model]["deployment_env"],
    }
    missing = [name for name in targets.values() if not os.environ.get(name, "").strip()]
    if missing:
        raise ValueError(
            f"missing live recognition settings for vision model {model}: "
            + ", ".join(missing)
            + "; provision it, or name another model in HANDWRITTEN_DOCS_VISION_MODEL"
        )
    values: dict = {key: os.environ[name].strip() for key, name in targets.items()}
    if switch := options.pop("page_profiles", "").lower():
        if switch not in ("on", "off"):
            raise ValueError(SERVICE_OPTIONS["page_profiles"] + " must be on or off")
        values["page_profiles"] = switch == "on"
    return ServiceSettings(**values, **options)


class DocumentSettings(BaseModel):
    """The reader's document folder (document.py). Kept out of Settings: it changes no analysis."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    # The measured scans hold 200 dpi, so a finer image adds size and no detail.
    default_image_dpi: int = Field(default=200, ge=72, le=300)
    # None keeps the dpi a document already has.
    image_dpi: int | None = Field(default=None, ge=72, le=300)
    # Ink DI did not read: the model's answer belongs to a spot of the analysis when the two boxes
    # share at least this much (intersection over union).
    spot_overlap: float = Field(default=0.5, gt=0, le=1)
    saves: SaveSettings = SaveSettings()


class CorpusSettings(BaseModel):
    """How the offline record builder (corpus.py) cuts approved readings and printed text."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    # Crops for the image vectors are rendered finer than the analysis raster (quality first).
    crop_dpi: int = Field(default=300, ge=72, le=300)
    crop_padding_points: float = Field(default=4, ge=0, le=36)
    # UTF-8 bytes are an upper bound on tokens, so a text under this many bytes stays under
    # the embeddings' 8,192 tokens per input. Longer printed text is cut into several records;
    # a longer approved reading stops the run (it is never truncated).
    max_text_bytes: int = Field(default=8000, ge=100, le=8192)


# Request limits, from the services' documentation; a request is cut to whichever comes first.
# Azure OpenAI embeddings: 2,048 inputs, 8,192 tokens per input and 300,000 tokens per request
# (https://learn.microsoft.com/azure/ai-foundry/openai/reference#embeddings).
# Search push: 1,000 documents or 16 MB per batch
# (https://learn.microsoft.com/azure/search/search-how-to-load-search-index).
# Cohere Embed v5 (Cohere's own v2 embed reference, https://docs.cohere.com/reference/embed;
# Microsoft Learn gives none for Foundry): 96 inputs and 20 MB of images per request.
TextEmbeddingModel = Literal[
    "text-embedding-3-large", "text-embedding-3-small", "text-embedding-ada-002"
]


class IndexSettings(BaseModel):
    """Live knowledge-index targets (index.py). Kept out of Settings: analysis digests stay."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    tenant_id: str = Field(min_length=1)
    search_endpoint: str = Field(min_length=1)
    index_name: str = Field(default="handwritten-docs", pattern=r"^[a-z0-9][a-z0-9-]{1,127}$")
    openai_endpoint: str = Field(min_length=1)
    text_deployment: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
    # The native Search vectorizer accepts only these model names.
    text_model: TextEmbeddingModel
    text_model_version: str = Field(min_length=1)
    text_dimensions: int = Field(default=3072, ge=1, le=3072)
    models_endpoint: str = Field(min_length=1)
    image_deployment: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
    image_model: str = Field(min_length=1)
    image_model_version: str = Field(min_length=1)
    # Cohere Embed v5 output sizes; the largest, for quality.
    image_dimensions: Literal[256, 512, 768, 1024, 1536, 2048] = 2048
    # Foundry serves Cohere's own v2 embed API under this path of the account's models endpoint.
    image_route: str = "/providers/cohere/v2/embed"
    text_max_inputs: int = Field(default=2048, ge=1, le=2048)
    text_max_request_tokens: int = Field(default=300_000, ge=1, le=300_000)
    image_max_inputs: int = Field(default=96, ge=1, le=96)
    image_max_request_bytes: int = Field(default=20_000_000, ge=1, le=20_000_000)
    search_max_documents: int = Field(default=1000, ge=1, le=1000)
    search_max_request_bytes: int = Field(default=16_000_000, ge=1, le=16_000_000)
    # A 429 was not processed, so resending it is safe; bounded, and logged on every wait.
    rate_limit_retries: int = Field(default=4, ge=0, le=10)
    rate_limit_max_wait_seconds: float = Field(default=60, gt=0, le=600)
    request_timeout_seconds: float = Field(default=120, gt=0, le=600)
    corpus: CorpusSettings = CorpusSettings()


# azd provisioning outputs (infra/main.bicep) for the index stage.
INDEX_ENVIRONMENT = {
    "tenant_id": "AZURE_TENANT_ID",
    "search_endpoint": "AZURE_SEARCH_ENDPOINT",
    "openai_endpoint": "AZURE_OPENAI_ENDPOINT",
    "text_deployment": "AZURE_TEXT_EMBEDDING_DEPLOYMENT",
    "text_model": "AZURE_TEXT_EMBEDDING_MODEL",
    "text_model_version": "AZURE_TEXT_EMBEDDING_MODEL_VERSION",
    "models_endpoint": "AZURE_AI_MODELS_ENDPOINT",
    "image_deployment": "AZURE_EMBEDDING_DEPLOYMENT",
    "image_model": "AZURE_EMBEDDING_MODEL",
    "image_model_version": "AZURE_EMBEDDING_MODEL_VERSION",
}
# Optional; unset keeps the IndexSettings default.
INDEX_OPTIONS = {"index_name": "HANDWRITTEN_DOCS_SEARCH_INDEX"}


def load_index_settings() -> IndexSettings:
    """Read the index stage's targets from the environment only."""
    missing = [name for name in INDEX_ENVIRONMENT.values() if not os.environ.get(name, "").strip()]
    if missing:
        raise ValueError(
            "missing knowledge index settings: "
            + ", ".join(missing)
            + "; provision with the aiSearch feature on (docs/handwriting-azure.md)"
        )
    values = {key: os.environ[name].strip() for key, name in INDEX_ENVIRONMENT.items()}
    options = {
        key: value
        for key, name in INDEX_OPTIONS.items()
        if (value := os.environ.get(name, "").strip())
    }
    return IndexSettings(**values, **options)
