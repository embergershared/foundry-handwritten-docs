"""The opt-in recognize stage with fake clients: no credentials, endpoints or uploads."""

import asyncio
import copy
import json
import logging
import subprocess
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest
from openai import APIConnectionError, ContentFilterFinishReasonError, LengthFinishReasonError
from openai.lib._parsing._completions import type_to_response_format_param

from handwritten_docs.config import (
    SERVICE_ENVIRONMENT,
    SERVICE_OPTIONS,
    ServiceSettings,
    Settings,
    load_service_settings,
)
from handwritten_docs.demo import generate
from handwritten_docs.models import Box, Geometry, Word
from handwritten_docs.pipeline import analyze
from handwritten_docs.recognize import (
    SDK_LOGGERS,
    UNATTESTED,
    crop_regions,
    main,
    open_clients,
    recognize_pages,
)
from handwritten_docs.services import Authorization, RecognitionAuthorization, VisionResponse
from handwritten_docs.storage import file_hash, read_json, write_json

DI_ENDPOINT = "https://di.example.invalid/"
OPENAI_ENDPOINT = "https://openai.example.invalid/"
TARGETS = {
    "tenant_id": "synthetic-tenant",
    "di_endpoint": DI_ENDPOINT,
    "openai_endpoint": OPENAI_ENDPOINT,
    "vision_deployment": "synthetic-deployment",
}
# The default profile renders at the analysis dpi with no add-on.
SERVICE = ServiceSettings(**TARGETS)
HIGH_RESOLUTION = ServiceSettings(**TARGETS, recognition_profile="300dpi-ocrhighres")
# The synthetic page renders upright at the default dpi: overview pixels per display point.
SCALE = Settings().dpi / 72
# A protected box as the vision fake reports it at the default dpi (10,15,20,25 in points).
PROTECTED_PIXELS = {"x0": 20.0, "y0": 30.0, "x1": 40.0, "y1": 50.0}
# Azure OpenAI strict structured outputs reject these keywords (Microsoft Learn,
# "Structured outputs", JSON Schema support and limitations).
UNSUPPORTED = {
    "minLength",
    "maxLength",
    "pattern",
    "format",
    "minimum",
    "maximum",
    "multipleOf",
    "minItems",
    "maxItems",
    "uniqueItems",
    "patternProperties",
    "minProperties",
    "maxProperties",
    "default",
}


def in_pixels(proposals: list[dict], scale: float) -> list[dict]:
    """Display-point boxes as overview-image pixels: how the live model answers."""
    return [p | {"box": {k: v * scale for k, v in p["box"].items()}} for p in proposals]


class Fakes:
    """Fake DI and vision clients that replay the synthetic demo evidence.

    The vision fake answers in overview pixels, as GPT-4.1 did in the first live smoke test.
    """

    def __init__(self, demo_evidence: Path, scale: float = SCALE) -> None:
        page = read_json(demo_evidence, 20_000_000)["pages"][0]
        self.display_proposals = page["vision"]["proposals"]
        raw = page["di"]
        poller = SimpleNamespace(
            result=AsyncMock(
                return_value=SimpleNamespace(as_dict=lambda: copy.deepcopy(raw)),
            ),
            continuation_token=lambda: "synthetic-operation",
        )
        self.di = SimpleNamespace(begin_analyze_document=AsyncMock(return_value=poller))
        parsed = VisionResponse(
            status="complete",
            proposals=in_pixels(self.display_proposals, scale),
            protected=[{k: v * scale / SCALE for k, v in PROTECTED_PIXELS.items()}],
            protection_complete=False,
        )
        self.completion = SimpleNamespace(
            choices=[
                SimpleNamespace(
                    finish_reason="stop", message=SimpleNamespace(refusal=None, parsed=parsed)
                )
            ],
            model="synthetic-model",
            usage=SimpleNamespace(
                model_dump=lambda: {"prompt_tokens": 10, "completion_tokens": 5}
            ),
        )
        self.parse = AsyncMock(return_value=self.completion)
        self.openai = SimpleNamespace(
            beta=SimpleNamespace(
                chat=SimpleNamespace(completions=SimpleNamespace(parse=self.parse))
            )
        )
        self.opened = 0

    @asynccontextmanager
    async def factory(
        self, service: ServiceSettings, settings: Settings
    ) -> AsyncIterator[tuple[Any, Any]]:
        self.opened += 1
        yield self.di, self.openai


def grants(source: Path, **changes: Any) -> RecognitionAuthorization:
    def grant(endpoint: str) -> Authorization:
        values = {
            "source_sha256": file_hash(source),
            "endpoint": endpoint,
            "approved_pages": [1],
            "target_reference": "synthetic target",
            "data_permission_reference": "synthetic data only",
        }
        return Authorization(**(values | changes))

    return RecognitionAuthorization(
        document_intelligence=grant(DI_ENDPOINT), vision=grant(OPENAI_ENDPOINT)
    )


@pytest.fixture
def demo(tmp_path: Path) -> tuple[Path, Fakes]:
    source, evidence = generate(tmp_path / "input")
    return source, Fakes(evidence)


def run(source: Path, output: Path, fakes: Fakes, **kwargs: Any) -> dict:
    authorization = kwargs.pop("authorization", None) or grants(source)
    service = kwargs.pop("service", SERVICE)
    return asyncio.run(
        recognize_pages(
            source, "1", output, Settings(), service, authorization, fakes.factory, **kwargs
        )
    )


def test_vision_response_schema_meets_strict_structured_outputs() -> None:
    schema = type_to_response_format_param(VisionResponse)["json_schema"]["schema"]

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            assert not UNSUPPORTED & node.keys()
            if node.get("type") == "object":
                assert node.get("additionalProperties") is False
                assert set(node.get("required", [])) == set(node["properties"])
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(schema)


def test_live_evidence_is_accepted_by_offline_analyze(demo: tuple, tmp_path: Path) -> None:
    source, fakes = demo
    output = tmp_path / "recognized"
    evidence = run(source, output, fakes)
    assert evidence == read_json(output / "evidence.json", 20_000_000)
    page = evidence["pages"][0]
    assert page["local_review"] == UNATTESTED
    assert page["vision"]["prompt_version"] == "literal-v2"
    assert evidence["provenance"]["mode"] == "live"
    assert evidence["provenance"]["usage"]["prompt_tokens"] == 10
    text = (output / "evidence.json").read_text(encoding="utf-8")
    assert "example.invalid" not in text and "synthetic-tenant" not in text
    assert fakes.di.begin_analyze_document.call_args.args[0] == "prebuilt-layout"
    content = fakes.parse.call_args.kwargs["messages"][1]["content"]
    assert len(content) >= 5  # context, the page overview and at least one crop
    assert fakes.parse.call_args.kwargs["response_format"] is VisionResponse
    analysis = analyze(source, output / "evidence.json", tmp_path / "run", "1", Settings())
    assert analysis.pages[0].annotations
    assert analysis.pages[0].protection_complete is False


def test_vision_boxes_in_overview_pixels_become_display_points(
    demo: tuple, tmp_path: Path
) -> None:
    source, fakes = demo
    evidence = run(source, tmp_path / "recognized", fakes)
    vision = evidence["pages"][0]["vision"]
    expected = [p["box"] for p in fakes.display_proposals]
    boxes = [p["box"] for p in vision["proposals"]]
    assert len(boxes) == len(expected)
    assert all(box == pytest.approx(want) for box, want in zip(boxes, expected, strict=True))
    assert vision["protected"] == [{"x0": 10.0, "y0": 15.0, "x1": 20.0, "y1": 25.0}]
    context = fakes.parse.call_args.kwargs["messages"][1]["content"][0]["text"]
    assert "'image_width': 600" in context and "'image_height': 800" in context
    assert "page overview image pixels" in context
    labels = [part["text"] for part in fakes.parse.call_args.kwargs["messages"][1]["content"]
              if part["type"] == "text" and part["text"].startswith("crop ")]  # fmt: skip
    assert labels and all("overview pixel box" in label for label in labels)


def test_the_default_profile_is_144_dpi_without_add_ons(demo: tuple, tmp_path: Path) -> None:
    source, fakes = demo
    assert (SERVICE.recognition_profile, SERVICE.render_dpi, SERVICE.di_features) == (
        "144dpi",
        144,
        (),
    )
    evidence = run(source, tmp_path / "recognized", fakes)
    assert fakes.di.begin_analyze_document.call_args.kwargs["features"] == []
    assert evidence["provenance"]["recognition"] == {
        "profile": "144dpi",
        "render_dpi": 144,
        "di_features": [],
    }


def test_high_resolution_profile_reaches_the_services(tmp_path: Path) -> None:
    source, evidence_path = generate(tmp_path / "input")
    # The image is 1250 x 1667 pixels, so its vertical scale differs from 300/72 by rounding;
    # the fake answers at 300/72 and the boxes come back within that rounding.
    fakes = Fakes(evidence_path, scale=HIGH_RESOLUTION.render_dpi / 72)
    evidence = run(source, tmp_path / "recognized", fakes, service=HIGH_RESOLUTION)
    assert fakes.di.begin_analyze_document.call_args.kwargs["features"] == ["ocrHighResolution"]
    assert evidence["provenance"]["recognition"] == {
        "profile": "300dpi-ocrhighres",
        "render_dpi": 300,
        "di_features": ["ocrHighResolution"],
    }
    context = fakes.parse.call_args.kwargs["messages"][1]["content"][0]["text"]
    assert "'image_width': 1250" in context and "'image_height': 1667" in context
    vision = evidence["pages"][0]["vision"]
    expected = [p["box"] for p in fakes.display_proposals]
    boxes = [p["box"] for p in vision["proposals"]]
    assert all(
        box == pytest.approx(want, rel=1e-3) for box, want in zip(boxes, expected, strict=True)
    )
    assert vision["protected"] == [
        pytest.approx({"x0": 10, "y0": 15, "x1": 20, "y1": 25}, rel=1e-3)
    ]
    # The analysis raster keeps its own dpi; DI coordinates scale by page size.
    analysis = analyze(source, tmp_path / "recognized" / "evidence.json", tmp_path / "run", "1",
                       Settings())  # fmt: skip
    assert analysis.pages[0].annotations


@pytest.mark.parametrize(
    "other",
    [
        HIGH_RESOLUTION,
        SERVICE.model_copy(update={"render_dpi": 300}),
        SERVICE.model_copy(update={"di_features": ("ocrHighResolution",)}),
    ],
)
def test_changed_recognition_inputs_never_reuse_a_result(
    demo: tuple, tmp_path: Path, other: ServiceSettings
) -> None:
    source, fakes = demo
    output = tmp_path / "recognized"
    run(source, output, fakes)
    with pytest.raises(ValueError, match="another request"):
        run(source, output, fakes, service=other)
    assert fakes.di.begin_analyze_document.call_count == 1


def test_completed_pages_are_reused_without_service_calls(demo: tuple, tmp_path: Path) -> None:
    source, fakes = demo
    output = tmp_path / "recognized"
    first = run(source, output, fakes)
    second = run(source, output, fakes)
    assert fakes.di.begin_analyze_document.call_count == 1
    assert fakes.parse.call_count == 1
    assert second["provenance"]["usage"]["reused_pages"] == 1
    assert second["pages"] == first["pages"]


@pytest.mark.parametrize(
    "changes",
    [
        {"endpoint": "https://other.example.invalid/"},
        {"source_sha256": "b" * 64},
        {"approved_pages": [2]},
    ],
)
def test_authorization_is_checked_before_any_client_exists(
    demo: tuple, tmp_path: Path, changes: dict
) -> None:
    source, fakes = demo
    with pytest.raises(PermissionError):
        run(source, tmp_path / "recognized", fakes, authorization=grants(source, **changes))
    assert fakes.opened == 0
    assert fakes.di.begin_analyze_document.call_count == 0


def test_ambiguous_vision_submission_is_never_resent(demo: tuple, tmp_path: Path) -> None:
    source, fakes = demo
    output = tmp_path / "recognized"
    request = httpx.Request("POST", OPENAI_ENDPOINT)
    fakes.parse.side_effect = APIConnectionError(request=request)
    with pytest.raises(APIConnectionError):
        run(source, output, fakes)
    assert (output / "recognition" / "page-1-vision-submission.json").exists()
    fakes.parse.side_effect = None
    with pytest.raises(ValueError, match="outcome unknown"):
        run(source, output, fakes)
    assert fakes.parse.call_count == 1
    assert fakes.di.begin_analyze_document.call_count == 1


def test_known_vision_failure_allows_a_deliberate_rerun(demo: tuple, tmp_path: Path) -> None:
    source, fakes = demo
    output = tmp_path / "recognized"
    fakes.completion.choices[0].message.refusal = "refused"
    with pytest.raises(ValueError, match="refused or truncated"):
        run(source, output, fakes)
    assert not (output / "recognition" / "page-1-vision-submission.json").exists()
    fakes.completion.choices[0].message.refusal = None
    run(source, output, fakes)
    assert fakes.parse.call_count == 2


def test_crop_limit_fails_before_the_vision_call(demo: tuple, tmp_path: Path) -> None:
    source, fakes = demo
    service = SERVICE.model_copy(update={"max_crops_per_page": 0})
    with pytest.raises(ValueError, match="max_crops_per_page"):
        run(source, tmp_path / "recognized", fakes, service=service)
    assert fakes.parse.call_count == 0


def test_crop_regions_merge_nearby_handwriting_only() -> None:
    geom = Geometry(page=1, media=(0, 0, 200, 200), crop=(0, 0, 200, 200), rotation=0,
                    width=200, height=200)  # fmt: skip

    def word(x0: float, y0: float, handwritten: bool = True) -> Word:
        box = Box(x0=x0, y0=y0, x1=x0 + 20, y1=y0 + 10)
        return Word(text="w", box=box, confidence=1, offset=0, length=1,
                    handwritten=handwritten, style_confidence=1)  # fmt: skip

    regions = crop_regions(
        [word(10, 10), word(35, 10), word(10, 150), word(100, 100, handwritten=False)],
        geom,
        margin=5,
        limit=5,
    )
    assert regions == [Box(x0=5, y0=5, x1=60, y1=25), Box(x0=5, y0=145, x1=35, y1=165)]


def test_offline_stages_load_no_network_clients() -> None:
    code = (
        "import sys; sys.path.insert(0, 'src');"
        "import handwritten_docs.cli, handwritten_docs.pipeline, handwritten_docs.demo;"
        "bad = [m for m in sys.modules if m.startswith(('openai', 'azure.identity',"
        " 'azure.ai.documentintelligence', 'handwritten_docs.services',"
        " 'handwritten_docs.recognize'))];"
        "print(bad); sys.exit(1 if bad else 0)"
    )
    result = subprocess.run(
        [sys.executable, "-I", "-c", code],
        cwd=Path(__file__).resolve().parents[2],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout


def test_service_settings_come_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in SERVICE_ENVIRONMENT.values():
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(ValueError, match="AZURE_OPENAI_ENDPOINT"):
        load_service_settings()
    values = dict(
        zip(SERVICE_ENVIRONMENT.values(), ["t", DI_ENDPOINT, OPENAI_ENDPOINT, "dep"], strict=True)
    )
    for name, value in values.items():
        monkeypatch.setenv(name, value)
    for name in SERVICE_OPTIONS.values():
        monkeypatch.delenv(name, raising=False)
    loaded = load_service_settings()
    assert loaded.openai_endpoint == OPENAI_ENDPOINT
    assert (loaded.recognition_profile, loaded.render_dpi, loaded.di_features) == (
        "144dpi",
        144,
        (),
    )
    variable = SERVICE_OPTIONS["recognition_profile"]
    monkeypatch.setenv(variable, " 300dpi-ocrhighres ")
    loaded = load_service_settings()
    assert (loaded.render_dpi, loaded.di_features) == (300, ("ocrHighResolution",))
    monkeypatch.setenv(variable, "")
    assert load_service_settings().recognition_profile == "144dpi"
    monkeypatch.setenv(variable, "600dpi")
    with pytest.raises(ValueError, match="144dpi, 300dpi-ocrhighres"):
        load_service_settings()


def test_main_writes_evidence_and_logs_failures_without_details(
    demo: tuple,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    source, fakes = demo
    values = [SERVICE.tenant_id, DI_ENDPOINT, OPENAI_ENDPOINT, SERVICE.vision_deployment]
    for name, value in zip(SERVICE_ENVIRONMENT.values(), values, strict=True):
        monkeypatch.setenv(name, value)
    approval = tmp_path / "approval.json"
    write_json(approval, grants(source))
    args = [str(source), "--output", str(tmp_path / "ok"), "--pages", "1"]
    assert main([*args, "--authorization", str(approval)], fakes.factory) == 0
    assert json.loads((tmp_path / "ok" / "evidence.json").read_text(encoding="utf-8"))

    write_json(approval, grants(source, endpoint="https://other.example.invalid/"))
    bad = [str(source), "--output", str(tmp_path / "bad"), "--pages", "1"]
    with caplog.at_level(logging.ERROR):
        assert main([*bad, "--authorization", str(approval)], fakes.factory) == 1
    assert "PermissionError" in caplog.text
    assert "example.invalid" not in caplog.text and str(source) not in caplog.text

    caplog.clear()
    monkeypatch.delenv("AZURE_OPENAI_ENDPOINT")
    with caplog.at_level(logging.ERROR):
        assert main([*bad, "--authorization", str(approval)], fakes.factory) == 1
    assert "AZURE_OPENAI_ENDPOINT" in caplog.text

    caplog.clear()
    monkeypatch.setenv("AZURE_OPENAI_ENDPOINT", OPENAI_ENDPOINT)
    monkeypatch.setenv("AZURE_VISION_DEPLOYMENT", "not a valid name https://leak.example.invalid")
    with caplog.at_level(logging.ERROR):
        assert main([*bad, "--authorization", str(approval)], fakes.factory) == 1
    assert "invalid" in caplog.text and "leak.example.invalid" not in caplog.text


@pytest.mark.parametrize(
    "make_error",
    [
        lambda fakes: LengthFinishReasonError(completion=fakes.completion),
        lambda fakes: ContentFilterFinishReasonError(),
    ],
)
def test_parse_helper_errors_are_known_outcomes_and_clean_exits(
    demo: tuple, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, make_error: Any
) -> None:
    source, fakes = demo
    fakes.parse.side_effect = make_error(fakes)
    values = [SERVICE.tenant_id, DI_ENDPOINT, OPENAI_ENDPOINT, SERVICE.vision_deployment]
    for name, value in zip(SERVICE_ENVIRONMENT.values(), values, strict=True):
        monkeypatch.setenv(name, value)
    approval = tmp_path / "approval.json"
    write_json(approval, grants(source))
    output = tmp_path / "recognized"
    args = [str(source), "--output", str(output), "--pages", "1"]
    assert main([*args, "--authorization", str(approval)], fakes.factory) == 1
    assert not (output / "recognition" / "page-1-vision-submission.json").exists()
    assert all(logging.getLogger(name).level == logging.WARNING for name in SDK_LOGGERS)


def test_open_clients_builds_entra_clients_without_any_request() -> None:
    async def build() -> Any:
        async with open_clients(SERVICE, Settings()) as (di_client, openai_client):
            assert di_client._config.api_version == "2024-11-30"
            assert di_client._config.retry_policy.total_retries == 0
            transport = type(di_client._client._pipeline._transport).__name__
            assert transport == "AsyncioRequestsTransport"
            assert openai_client.max_retries == 0
            assert openai_client._api_version == SERVICE.openai_api_version
            assert not openai_client.is_closed()
        return openai_client

    assert asyncio.run(build()).is_closed()
