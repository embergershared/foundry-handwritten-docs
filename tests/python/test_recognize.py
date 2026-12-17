"""The opt-in recognize stage with fake clients: no credentials, endpoints or uploads."""

import asyncio
import base64
import copy
import io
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
from openai import (
    APIConnectionError,
    BadRequestError,
    ContentFilterFinishReasonError,
    LengthFinishReasonError,
)
from openai.lib._parsing._completions import type_to_response_format_param
from PIL import Image

from handwritten_docs.config import (
    DEFAULT_VISION_MODEL,
    SERVICE_ENVIRONMENT,
    SERVICE_OPTIONS,
    VISION_MODELS,
    ServiceSettings,
    Settings,
    load_service_settings,
)
from handwritten_docs.demo import generate
from handwritten_docs.layout import PROFILE_VERSION
from handwritten_docs.pipeline import analyze
from handwritten_docs.recognize import (
    SDK_LOGGERS,
    UNATTESTED,
    Pacer,
    main,
    open_clients,
    recognize_pages,
)
from handwritten_docs.services import (
    CONTRADICTION_REASON,
    FILTERED_REASON,
    TRUNCATED_REASON,
    Authorization,
    RecognitionAuthorization,
    UnitResponse,
)
from handwritten_docs.storage import file_hash, read_json, write_json

DI_ENDPOINT = "https://di.example.invalid/"
OPENAI_ENDPOINT = "https://openai.example.invalid/"
TARGETS = {
    "tenant_id": "synthetic-tenant",
    "di_endpoint": DI_ENDPOINT,
    "openai_endpoint": OPENAI_ENDPOINT,
    "vision_deployment": "synthetic-deployment",
}
# Most tests render at the analysis dpi with no add-on (profile 144dpi); the default profile
# (300dpi-ocrhighres) is checked on its own.
SERVICE = ServiceSettings(**TARGETS, recognition_profile="144dpi")
HIGH_RESOLUTION = ServiceSettings(**TARGETS, recognition_profile="300dpi-ocrhighres")
# The synthetic page: a printed heading, three handwritten DI lines and one drawing DI does
# not read. Every DI line is a unit, whatever DI's handwriting label.
READINGS = {
    "L001": "Printed heading",
    "L002": "Check clearance",
    "L003": "42 mm",
    "L004": "Crossing text",
    "S001": "",
}
UNITS = list(READINGS)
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


def completion(unit_id: str, text: str) -> SimpleNamespace:
    parsed = UnitResponse(
        unit_id=unit_id,
        status="complete",
        empty=not text,
        text=text,
        kind="text" if text else "unknown",
        uncertainty=[],
        alternatives=[],
    )
    return SimpleNamespace(
        choices=[
            SimpleNamespace(
                finish_reason="stop", message=SimpleNamespace(refusal=None, parsed=parsed)
            )
        ],
        model="synthetic-model",
        usage=SimpleNamespace(model_dump=lambda: {"prompt_tokens": 10, "completion_tokens": 5}),
    )


def unit_of(call: Any) -> str:
    return call.kwargs["messages"][1]["content"][0]["text"].removeprefix("unit_id: ")


def band_of(call: Any) -> Image.Image:
    url = call.kwargs["messages"][1]["content"][1]["image_url"]["url"]
    return Image.open(io.BytesIO(base64.b64decode(url.split(",", 1)[1])))


class Fakes:
    """Fake DI and vision clients: DI replays the synthetic demo evidence, and the vision
    fake answers each unit from `readings` (an empty string is an EMPTY answer)."""

    def __init__(self, demo_evidence: Path, readings: dict[str, str] | None = None) -> None:
        raw = read_json(demo_evidence, 20_000_000)["pages"][0]["di"]
        poller = SimpleNamespace(
            result=AsyncMock(
                return_value=SimpleNamespace(as_dict=lambda: copy.deepcopy(raw)),
            ),
            continuation_token=lambda: "synthetic-operation",
        )
        self.di = SimpleNamespace(begin_analyze_document=AsyncMock(return_value=poller))
        self.readings = dict(READINGS if readings is None else readings)
        self.completion = completion("L001", READINGS["L001"])
        self.parse = AsyncMock(side_effect=self.answer)
        self.openai = SimpleNamespace(
            beta=SimpleNamespace(
                chat=SimpleNamespace(completions=SimpleNamespace(parse=self.parse))
            )
        )
        self.opened = 0

    async def answer(self, **kwargs: Any) -> SimpleNamespace:
        unit = unit_of(SimpleNamespace(kwargs=kwargs))
        return completion(unit, self.readings[unit])

    @asynccontextmanager
    async def factory(
        self, service: ServiceSettings, settings: Settings
    ) -> AsyncIterator[tuple[Any, Any]]:
        self.opened += 1
        yield self.di, self.openai


async def no_sleep(seconds: float) -> None:
    return None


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
            source,
            "1",
            output,
            Settings(),
            service,
            authorization,
            fakes.factory,
            sleep=kwargs.pop("sleep", no_sleep),
        )
    )


def test_unit_response_schema_meets_strict_structured_outputs() -> None:
    schema = type_to_response_format_param(UnitResponse)["json_schema"]["schema"]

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
    assert page["vision"]["prompt_version"] == "literal-v4"
    assert evidence["provenance"]["mode"] == "live"
    assert page["vision"]["usage"]["units"] == len(UNITS)
    assert evidence["provenance"]["usage"]["prompt_tokens"] == 10 * len(UNITS)
    text = (output / "evidence.json").read_text(encoding="utf-8")
    assert "example.invalid" not in text and "synthetic-tenant" not in text
    assert fakes.di.begin_analyze_document.call_args.args[0] == "prebuilt-layout"
    assert fakes.parse.call_args.kwargs["response_format"] is UnitResponse
    analysis = analyze(source, output / "evidence.json", tmp_path / "run", "1", Settings())
    assert analysis.pages[0].annotations
    assert analysis.pages[0].protection_complete is False


def test_every_unit_is_read_once_and_bound_to_its_words_by_index(
    demo: tuple, tmp_path: Path
) -> None:
    source, fakes = demo
    evidence = run(source, tmp_path / "recognized", fakes)
    assert [unit_of(call) for call in fakes.parse.call_args_list] == UNITS
    # Every request is one full-width band of the page; DI's text is never sent.
    for call in fakes.parse.call_args_list:
        assert band_of(call).width == 600
        sent = json.dumps(call.kwargs["messages"][1]["content"][0])
        assert all(t not in sent for t in READINGS.values() if t)
    proposals = {p["id"]: p for p in evidence["pages"][0]["vision"]["proposals"]}
    assert [proposals[u]["word_indexes"] for u in UNITS] == [[0], [1], [2], [3], []]
    assert proposals["S001"]["empty"] is True and proposals["S001"]["text"] == ""
    assert evidence["pages"][0]["vision"]["protected"] == []


def test_readings_reach_review_and_empty_ones_never_erase(tmp_path: Path) -> None:
    source, evidence_path = generate(tmp_path / "input")
    readings = READINGS | {"L002": "Check clearence", "L003": "", "S001": "zigzag"}
    fakes = Fakes(evidence_path, readings)
    run(source, tmp_path / "recognized", fakes)
    analysis = analyze(
        source, tmp_path / "recognized" / "evidence.json", tmp_path / "run", "1", Settings()
    )
    by_words = {tuple(a.word_indexes): a for a in analysis.pages[0].annotations}
    assert "DI/vision transcription disagreement" in by_words[(1,)].reasons
    # An EMPTY answer on a DI line keeps DI's text and goes to the reviewer.
    empty = by_words[(2,)]
    assert empty.text == "42 mm" and empty.ocr_text == "42 mm"
    assert "vision saw no handwriting where Document Intelligence read text" in empty.reasons
    assert by_words[(3,)].text == "Crossing text" and by_words[(3,)].grounded
    # The printed heading is read too, but stays review-only (never removal geometry).
    heading = by_words[(0,)]
    assert heading.grounded is False
    assert "Document Intelligence labels this text printed" in heading.reasons
    # The drawing DI missed is read by vision: one ungrounded item, not a second ink flag.
    spot = by_words[()]
    assert spot.text == "zigzag" and spot.grounded is False
    assert sum(1 for a in analysis.pages[0].annotations if not a.word_indexes) == 1


def test_a_contradicting_answer_does_not_stop_the_run_and_goes_to_review(
    demo: tuple, tmp_path: Path
) -> None:
    source, fakes = demo
    fakes.readings["L003"] = " "  # not EMPTY, yet no text: the same on every rerun (#42)
    run(source, tmp_path / "recognized", fakes)
    analysis = analyze(
        source, tmp_path / "recognized" / "evidence.json", tmp_path / "run", "1", Settings()
    )
    line = {tuple(a.word_indexes): a for a in analysis.pages[0].annotations}[(2,)]
    # Read as EMPTY: DI's text is kept, and both reasons send the item to the reviewer.
    assert line.text == "42 mm"
    assert CONTRADICTION_REASON in line.reasons
    assert "vision saw no handwriting where Document Intelligence read text" in line.reasons
    assert fakes.parse.call_count == len(UNITS)


@pytest.mark.parametrize(
    "error,reason",
    [
        (lambda: LengthFinishReasonError(completion=completion("L003", "")), TRUNCATED_REASON),
        (lambda: ContentFilterFinishReasonError(), FILTERED_REASON),
    ],
)
def test_a_truncated_or_filtered_answer_does_not_stop_the_run_and_goes_to_review(
    demo: tuple, tmp_path: Path, error: Any, reason: str
) -> None:
    source, fakes = demo

    async def runaway(**kwargs: Any) -> SimpleNamespace:
        unit = unit_of(SimpleNamespace(kwargs=kwargs))
        if unit == "L003":  # the same on every rerun (#42)
            raise error()
        return completion(unit, fakes.readings[unit])

    fakes.parse.side_effect = runaway
    output = tmp_path / "recognized"
    run(source, output, fakes)
    run(source, output, fakes)  # a rerun reuses the saved answer: nothing is sent again
    assert fakes.parse.call_count == len(UNITS)
    analysis = analyze(source, output / "evidence.json", tmp_path / "run", "1", Settings())
    line = {tuple(a.word_indexes): a for a in analysis.pages[0].annotations}[(2,)]
    assert line.text == "42 mm" and reason in line.reasons


def test_an_empty_answer_on_missed_ink_keeps_the_ink_flag(demo: tuple, tmp_path: Path) -> None:
    source, fakes = demo
    run(source, tmp_path / "recognized", fakes)
    analysis = analyze(
        source, tmp_path / "recognized" / "evidence.json", tmp_path / "run", "1", Settings()
    )
    spots = [a for a in analysis.pages[0].annotations if not a.word_indexes]
    assert len(spots) == 1
    assert (
        spots[0].text == "" and "ink not recognized by Document Intelligence" in spots[0].reasons
    )


def test_the_default_profile_is_300_dpi_with_ocr_high_resolution(
    demo: tuple, tmp_path: Path
) -> None:
    source, fakes = demo
    default = ServiceSettings(**TARGETS)
    assert (default.recognition_profile, default.render_dpi, default.di_features) == (
        "300dpi-ocrhighres",
        300,
        ("ocrHighResolution",),
    )
    evidence = run(source, tmp_path / "recognized", fakes, service=default)
    assert fakes.di.begin_analyze_document.call_args.kwargs["features"] == ["ocrHighResolution"]
    # Page-type profiles (#36) are on by default and recorded with their version.
    assert evidence["provenance"]["recognition"] == {
        "profile": "300dpi-ocrhighres",
        "render_dpi": 300,
        "di_features": ["ocrHighResolution"],
        "page_profiles": True,
        "profile_version": PROFILE_VERSION,
    }


def test_the_144_dpi_profile_renders_without_add_ons(demo: tuple, tmp_path: Path) -> None:
    source, fakes = demo
    assert (SERVICE.render_dpi, SERVICE.di_features) == (144, ())
    evidence = run(source, tmp_path / "recognized", fakes)
    assert fakes.di.begin_analyze_document.call_args.kwargs["features"] == []
    assert evidence["provenance"]["recognition"] == {
        "profile": "144dpi",
        "render_dpi": 144,
        "di_features": [],
        "page_profiles": True,
        "profile_version": PROFILE_VERSION,
    }


def test_high_resolution_profile_reaches_the_services(demo: tuple, tmp_path: Path) -> None:
    source, fakes = demo
    evidence = run(source, tmp_path / "recognized", fakes, service=HIGH_RESOLUTION)
    assert fakes.di.begin_analyze_document.call_args.kwargs["features"] == ["ocrHighResolution"]
    # The 300 x 400 point page renders 1250 x 1667 pixels at 300 dpi.
    assert {band_of(call).width for call in fakes.parse.call_args_list} == {1250}
    assert evidence["provenance"]["recognition"] == {
        "profile": "300dpi-ocrhighres",
        "render_dpi": 300,
        "di_features": ["ocrHighResolution"],
        "page_profiles": True,
        "profile_version": PROFILE_VERSION,
    }
    # The analysis raster keeps its own dpi; DI coordinates scale by page size, and the
    # missed-ink spot found at 300 dpi still matches the one found at 144.
    analysis = analyze(
        source, tmp_path / "recognized" / "evidence.json", tmp_path / "run", "1", Settings()
    )
    assert sum(1 for a in analysis.pages[0].annotations if not a.word_indexes) == 1


@pytest.mark.parametrize(
    "other",
    [
        HIGH_RESOLUTION,
        SERVICE.model_copy(update={"render_dpi": 300}),
        SERVICE.model_copy(update={"di_features": ("ocrHighResolution",)}),
        SERVICE.model_copy(update={"band_margin_points": 24}),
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
    assert fakes.parse.call_count == len(UNITS)
    assert second["provenance"]["usage"]["reused_pages"] == 1
    assert second["pages"] == first["pages"]


def test_another_vision_model_never_reuses_saved_readings(demo: tuple, tmp_path: Path) -> None:
    source, fakes = demo
    output = tmp_path / "recognized"
    run(source, output, fakes)
    other = ServiceSettings(**TARGETS | {"vision_model": "gpt-6-astra"})
    with pytest.raises(ValueError, match="belongs to another request"):
        run(source, output, fakes, service=other)
    evidence = run(source, tmp_path / "astra", fakes, service=other)
    vision = evidence["provenance"]["vision"]
    assert (vision["model_profile"], vision["reasoning_effort"]) == ("gpt-6-astra", "medium")
    assert fakes.parse.call_args.kwargs["max_completion_tokens"] == 4000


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


def test_an_ambiguous_unit_stops_the_page_and_a_rerun_resumes_only_missing_units(
    demo: tuple, tmp_path: Path
) -> None:
    source, fakes = demo
    output = tmp_path / "recognized"
    request = httpx.Request("POST", OPENAI_ENDPOINT)
    answers = [completion("L001", READINGS["L001"]), APIConnectionError(request=request)]
    fakes.parse.side_effect = answers
    with pytest.raises(APIConnectionError):
        run(source, output, fakes)
    units = output / "recognition" / "page-1-units"
    assert (units / "L001.json").exists() and (units / "L002-submission.json").exists()
    # The page is not complete: nothing is cached as a page or written as evidence.
    assert not (output / "recognition" / "page-1.json").exists()
    assert not (output / "evidence.json").exists()
    fakes.parse.side_effect = fakes.answer
    with pytest.raises(ValueError, match="outcome unknown"):
        run(source, output, fakes)
    assert fakes.parse.call_count == 2
    # After checking the service usage, the owner deletes the marker deliberately.
    (units / "L002-submission.json").unlink()
    run(source, output, fakes)
    assert [unit_of(call) for call in fakes.parse.call_args_list[2:]] == UNITS[1:]
    assert fakes.di.begin_analyze_document.call_count == 1


def test_known_vision_failure_allows_a_deliberate_rerun(demo: tuple, tmp_path: Path) -> None:
    source, fakes = demo
    output = tmp_path / "recognized"

    async def wrong_unit(**kwargs: Any) -> SimpleNamespace:
        # An answer for another unit is rejected: a known outcome.
        unit = unit_of(SimpleNamespace(kwargs=kwargs))
        return completion("L999" if unit == "L002" else unit, fakes.readings[unit])

    fakes.parse.side_effect = wrong_unit
    with pytest.raises(ValueError):
        run(source, output, fakes)
    assert not list((output / "recognition" / "page-1-units").glob("*-submission.json"))
    assert not (output / "recognition" / "page-1.json").exists()
    fakes.parse.side_effect = fakes.answer
    run(source, output, fakes)
    assert fakes.parse.call_count == 2 + len(UNITS) - 1


def test_requests_are_paced_to_the_deployment_limit(demo: tuple, tmp_path: Path) -> None:
    source, fakes = demo
    waits: list[float] = []

    async def sleep(seconds: float) -> None:
        waits.append(seconds)

    service = SERVICE.model_copy(update={"vision_requests_per_minute": 6})
    run(source, tmp_path / "recognized", fakes, service=service, sleep=sleep)
    # 6 a minute is one every 10 s; the fake sleep returns at once, so the waits add up.
    assert len(waits) == len(UNITS) - 1
    assert 9 < waits[0] <= 10


def test_pacer_spreads_requests_evenly() -> None:
    now = [100.0]
    waits: list[float] = []

    async def sleep(seconds: float) -> None:
        waits.append(seconds)
        now[0] += seconds

    pace = Pacer(30, sleep, clock=lambda: now[0])

    async def three() -> None:
        await pace()
        await pace()
        now[0] += 5
        await pace()

    asyncio.run(three())
    assert waits == [2.0]


def test_unit_limit_fails_before_the_vision_call(demo: tuple, tmp_path: Path) -> None:
    source, fakes = demo
    service = SERVICE.model_copy(update={"max_units_per_page": 3})
    with pytest.raises(ValueError, match="max_units_per_page"):
        run(source, tmp_path / "recognized", fakes, service=service)
    assert fakes.parse.call_count == 0


def test_offline_stages_load_no_network_clients() -> None:
    code = (
        "import sys; sys.path.insert(0, 'src');"
        "import handwritten_docs.cli, handwritten_docs.pipeline, handwritten_docs.demo,"
        " handwritten_docs.corpus, handwritten_docs.document;"
        "bad = [m for m in sys.modules if m.startswith(('openai', 'azure.identity',"
        " 'azure.ai.documentintelligence', 'azure.search', 'httpx', 'starlette', 'uvicorn',"
        " 'handwritten_docs.services', 'handwritten_docs.recognize', 'handwritten_docs.batch',"
        " 'handwritten_docs.index', 'handwritten_docs.reader'))];"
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


DEFAULT_TARGETS = VISION_MODELS[DEFAULT_VISION_MODEL]


def set_targets(monkeypatch: pytest.MonkeyPatch, deployment: str = "dep") -> None:
    """The default vision model's targets, as the azd environment exposes them."""
    values = {
        "AZURE_TENANT_ID": "t",
        "AZURE_DOCUMENT_INTELLIGENCE_ENDPOINT": DI_ENDPOINT,
        DEFAULT_TARGETS["endpoint_env"]: OPENAI_ENDPOINT,
        DEFAULT_TARGETS["deployment_env"]: deployment,
    }
    for name, value in values.items():
        monkeypatch.setenv(name, value)
    for name in SERVICE_OPTIONS.values():
        monkeypatch.delenv(name, raising=False)


def test_service_settings_come_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in [
        *SERVICE_ENVIRONMENT.values(),
        DEFAULT_TARGETS["endpoint_env"],
        *SERVICE_OPTIONS.values(),
    ]:
        monkeypatch.delenv(name, raising=False)
    # The message names the model and the way out, never a value.
    with pytest.raises(ValueError, match=DEFAULT_TARGETS["endpoint_env"]) as missing:
        load_service_settings()
    assert DEFAULT_VISION_MODEL in str(missing.value)
    assert "HANDWRITTEN_DOCS_VISION_MODEL" in str(missing.value)
    set_targets(monkeypatch)
    loaded = load_service_settings()
    assert loaded.openai_endpoint == OPENAI_ENDPOINT
    assert (loaded.recognition_profile, loaded.render_dpi, loaded.di_features) == (
        "300dpi-ocrhighres",
        300,
        ("ocrHighResolution",),
    )
    variable = SERVICE_OPTIONS["recognition_profile"]
    monkeypatch.setenv(variable, " 144dpi ")
    loaded = load_service_settings()
    assert (loaded.render_dpi, loaded.di_features) == (144, ())
    monkeypatch.setenv(variable, "")
    assert load_service_settings().recognition_profile == "300dpi-ocrhighres"
    monkeypatch.setenv(variable, "600dpi")
    with pytest.raises(ValueError, match="300dpi-ocrhighres, 144dpi"):
        load_service_settings()
    monkeypatch.delenv(variable)
    switch = SERVICE_OPTIONS["page_profiles"]
    assert load_service_settings().page_profiles is True
    monkeypatch.setenv(switch, " ON ")
    assert load_service_settings().page_profiles is True
    monkeypatch.setenv(switch, "off")
    assert load_service_settings().page_profiles is False
    monkeypatch.setenv(switch, "yes")
    with pytest.raises(ValueError, match="on or off"):
        load_service_settings()


def test_the_vision_model_is_switched_by_name_and_reads_its_own_targets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    set_targets(monkeypatch)
    for name in ("AZURE_OPENAI_ENDPOINT", "AZURE_VISION_DEPLOYMENT"):
        monkeypatch.delenv(name, raising=False)
    default = load_service_settings()
    # The default since #29: GPT-6.2 Sol, a reasoning model on the v1 API.
    assert (default.vision_model, default.vision_deployment) == ("gpt-6.2-sol", "dep")
    assert (default.openai_endpoint, default.openai_api_version) == (OPENAI_ENDPOINT, "v1")
    assert default.vision_reasoning_effort == "medium"
    assert (default.vision_max_output_tokens, default.vision_requests_per_minute) == (4000, 30)

    variable = SERVICE_OPTIONS["vision_model"]
    monkeypatch.setenv(variable, "gpt-4.1")
    with pytest.raises(ValueError, match="AZURE_OPENAI_ENDPOINT"):
        load_service_settings()
    other = "https://main.example.invalid/"
    monkeypatch.setenv("AZURE_OPENAI_ENDPOINT", other)
    monkeypatch.setenv("AZURE_VISION_DEPLOYMENT", "vision")
    loaded = load_service_settings()
    assert (loaded.openai_endpoint, loaded.vision_deployment) == (other, "vision")
    assert (loaded.openai_api_version, loaded.vision_reasoning_effort) == ("2024-10-21", None)
    assert loaded.vision_max_output_tokens == 400

    monkeypatch.setenv(variable, "gpt-6.2-astra")
    with pytest.raises(ValueError, match="AZURE_VISION_GPT62_ASTRA_DEPLOYMENT"):
        load_service_settings()

    monkeypatch.setenv(variable, "gpt-9")
    with pytest.raises(ValueError, match="gpt-6.2-sol, gpt-4.1"):
        load_service_settings()


def test_every_vision_model_target_is_a_provisioning_output() -> None:
    bicep = (Path(__file__).parents[2] / "infra" / "main.bicep").read_text(encoding="utf-8")
    for model in VISION_MODELS.values():
        for name in (model["endpoint_env"], model["deployment_env"]):
            assert f"output {name} string" in bicep, name


def test_the_default_vision_model_deploys_with_foundry_not_the_comparison() -> None:
    # A default deployment (AZURE_VISION_COMPARISON=false) must still expose the default model.
    bicep = (Path(__file__).parents[2] / "infra" / "main.bicep").read_text(encoding="utf-8")
    for name in (DEFAULT_TARGETS["endpoint_env"], DEFAULT_TARGETS["deployment_env"]):
        line = next(x for x in bicep.splitlines() if x.startswith(f"output {name} string"))
        assert "= deployAiFoundry ?" in line, name


def test_main_writes_evidence_and_logs_failures_without_details(
    demo: tuple,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    source, fakes = demo
    set_targets(monkeypatch, SERVICE.vision_deployment)
    approval = tmp_path / "approval.json"
    write_json(approval, grants(source))
    args = [str(source), "--output", str(tmp_path / "ok"), "--pages", "1"]
    assert main([*args, "--authorization", str(approval)], fakes.factory, no_sleep) == 0
    assert json.loads((tmp_path / "ok" / "evidence.json").read_text(encoding="utf-8"))

    write_json(approval, grants(source, endpoint="https://other.example.invalid/"))
    bad = [str(source), "--output", str(tmp_path / "bad"), "--pages", "1"]
    with caplog.at_level(logging.ERROR):
        assert main([*bad, "--authorization", str(approval)], fakes.factory, no_sleep) == 1
    assert "PermissionError" in caplog.text
    assert "example.invalid" not in caplog.text and str(source) not in caplog.text

    caplog.clear()
    monkeypatch.delenv(DEFAULT_TARGETS["endpoint_env"])
    with caplog.at_level(logging.ERROR):
        assert main([*bad, "--authorization", str(approval)], fakes.factory, no_sleep) == 1
    assert DEFAULT_TARGETS["endpoint_env"] in caplog.text

    caplog.clear()
    monkeypatch.setenv(DEFAULT_TARGETS["endpoint_env"], OPENAI_ENDPOINT)
    monkeypatch.setenv(
        DEFAULT_TARGETS["deployment_env"], "not a valid name https://leak.example.invalid"
    )
    with caplog.at_level(logging.ERROR):
        assert main([*bad, "--authorization", str(approval)], fakes.factory, no_sleep) == 1
    assert "invalid" in caplog.text and "leak.example.invalid" not in caplog.text


def test_a_rejected_request_is_a_known_outcome_and_a_clean_exit(
    demo: tuple, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A truncated or filtered answer is no failure: it is saved as no reading (#42, above).
    source, fakes = demo
    response = httpx.Response(400, request=httpx.Request("POST", "https://example.invalid/"))
    fakes.parse.side_effect = BadRequestError(
        "synthetic", response=response, body={"code": "invalid_image"}
    )
    set_targets(monkeypatch, SERVICE.vision_deployment)
    approval = tmp_path / "approval.json"
    write_json(approval, grants(source))
    output = tmp_path / "recognized"
    args = [str(source), "--output", str(output), "--pages", "1"]
    assert main([*args, "--authorization", str(approval)], fakes.factory, no_sleep) == 1
    assert not list(output.glob("recognition/page-1-units/*-submission.json"))
    assert all(logging.getLogger(name).level == logging.WARNING for name in SDK_LOGGERS)


def test_open_clients_builds_entra_clients_without_any_request() -> None:
    dated = ServiceSettings(**TARGETS | {"vision_model": "gpt-4.1"})

    async def build() -> Any:
        async with open_clients(dated, Settings()) as (di_client, openai_client):
            assert di_client._config.api_version == "2024-11-30"
            assert di_client._config.retry_policy.total_retries == 0
            transport = type(di_client._client._pipeline._transport).__name__
            assert transport == "AsyncioRequestsTransport"
            assert openai_client.max_retries == 0
            assert openai_client._api_version == dated.openai_api_version
            assert not openai_client.is_closed()
        return openai_client

    assert asyncio.run(build()).is_closed()


def test_open_clients_uses_the_v1_api_for_a_reasoning_model() -> None:
    reasoning = ServiceSettings(**TARGETS | {"vision_model": "gpt-6-astra"})

    async def build() -> Any:
        async with open_clients(reasoning, Settings()) as (_, openai_client):
            assert str(openai_client.base_url) == OPENAI_ENDPOINT.rstrip("/") + "/openai/v1/"
            assert openai_client.max_retries == 0
        return openai_client

    assert asyncio.run(build()).is_closed()


def table_of_contents(fakes: Fakes) -> None:
    """Make the fake DI page a synthetic table of contents: the first line becomes its title,
    and a table puts L002 in the DESCRIPTION column and L003 in the PAGE column."""
    poller = fakes.di.begin_analyze_document.return_value
    raw = poller.result.return_value.as_dict()
    lines = raw["pages"][0]["lines"]
    lines[0]["content"] = "Table of contents"

    def cell(row: int, column: int, line: dict | None, name: str = "") -> dict:
        source = line or lines[1]
        return {
            "rowIndex": row,
            "columnIndex": column,
            "content": line["content"] if line else name,
            "kind": "content" if line else "columnHeader",
            "spans": line["spans"] if line else [],
            "boundingRegions": [{"pageNumber": 1, "polygon": source["polygon"]}],
        }

    start = lines[1]["spans"][0]["offset"]
    end = lines[2]["spans"][0]["offset"] + lines[2]["spans"][0]["length"]
    raw["tables"] = [
        {
            "rowCount": 2,
            "columnCount": 2,
            "spans": [{"offset": start, "length": end - start}],
            "cells": [
                cell(0, 0, None, "DESCRIPTION"),
                cell(0, 1, None, "PAGE"),
                cell(1, 0, lines[1]),
                cell(1, 1, lines[2]),
            ],
        }
    ]
    poller.result.return_value = SimpleNamespace(as_dict=lambda: copy.deepcopy(raw))


def contexts(fakes: Fakes) -> dict[str, str]:
    return {
        unit_of(call): part["text"]
        for call in fakes.parse.call_args_list
        for part in call.kwargs["messages"][1]["content"][1:]
        if part["type"] == "text"
    }


def test_page_profiles_tell_table_units_their_column(demo: tuple, tmp_path: Path) -> None:
    source, fakes = demo
    table_of_contents(fakes)
    evidence = run(source, tmp_path / "on", fakes)
    found = contexts(fakes)
    assert set(found) == {"L002", "L003"}
    assert "DESCRIPTION column" in found["L002"] and "PAGE column" in found["L003"]
    assert evidence["provenance"]["recognition"]["page_profiles"] is True
    assert evidence["pages"][0]["vision"]["usage"]["context_units"] == 2
    analysis = analyze(source, tmp_path / "on" / "evidence.json", tmp_path / "a", "1", Settings())
    assert analysis.pages[0].layout["page_type"] == "table_of_contents"


def test_page_profiles_off_sends_no_context(demo: tuple, tmp_path: Path) -> None:
    source, fakes = demo
    table_of_contents(fakes)
    service = ServiceSettings(**TARGETS, page_profiles=False)
    evidence = run(source, tmp_path / "off", fakes, service=service)
    assert contexts(fakes) == {}
    assert evidence["provenance"]["recognition"]["page_profiles"] is False
    assert evidence["pages"][0]["vision"]["usage"]["context_units"] == 0


def test_switching_page_profiles_never_reuses_a_result(demo: tuple, tmp_path: Path) -> None:
    source, fakes = demo
    table_of_contents(fakes)
    run(source, tmp_path / "run", fakes)
    with pytest.raises(ValueError, match="another request"):
        run(
            source,
            tmp_path / "run",
            fakes,
            service=ServiceSettings(**TARGETS, page_profiles=False),
        )
