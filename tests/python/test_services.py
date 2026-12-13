"""Network-free adapter doubles: no credentials, endpoints or document uploads."""

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest
from azure.core.exceptions import ServiceRequestError
from openai import (
    BadRequestError,
    ContentFilterFinishReasonError,
    LengthFinishReasonError,
    RateLimitError,
)

from handwritten_docs.services import (
    CONTRADICTION_REASON,
    FILTERED_REASON,
    TRUNCATED_REASON,
    Authorization,
    DocumentIntelligence,
    FoundryVision,
    UnitResponse,
)


def grant() -> Authorization:
    return Authorization(
        source_sha256="a" * 64,
        endpoint="https://example.invalid",
        approved_pages=[1],
        target_reference="synthetic",
        data_permission_reference="synthetic",
    )


def test_di_checkpoint_resume_uses_same_operation(tmp_path: Path) -> None:
    failed = SimpleNamespace(
        result=AsyncMock(side_effect=ServiceRequestError("synthetic")),
        continuation_token=lambda: "synthetic-operation-token",
    )
    raw = {"apiVersion": "2024-11-30", "modelId": "prebuilt-layout"}
    done = SimpleNamespace(
        result=AsyncMock(return_value=SimpleNamespace(as_dict=lambda: raw)),
        continuation_token=lambda: "synthetic-operation-token",
    )
    client = SimpleNamespace(begin_analyze_document=AsyncMock(side_effect=[failed, done]))
    adapter = DocumentIntelligence(client, grant(), "https://example.invalid", "a" * 64, 1)
    checkpoint = tmp_path / "operation.json"
    with pytest.raises(ServiceRequestError):
        asyncio.run(adapter.recognize(b"synthetic-image", checkpoint))
    result = asyncio.run(adapter.recognize(b"synthetic-image", checkpoint))
    assert result["stringIndexType"] == "unicodeCodePoint"
    assert client.begin_analyze_document.call_args_list[1].kwargs["continuation_token"] == (
        "synthetic-operation-token"
    )
    assert client.begin_analyze_document.call_args_list[0].kwargs["string_index_type"] == (
        "unicodeCodePoint"
    )
    with pytest.raises(ValueError, match="another request"):
        asyncio.run(adapter.recognize(b"changed-image", checkpoint))


def test_ambiguous_di_post_never_silently_submitted_twice(tmp_path: Path) -> None:
    client = SimpleNamespace(
        begin_analyze_document=AsyncMock(side_effect=ServiceRequestError("synthetic"))
    )
    adapter = DocumentIntelligence(client, grant(), "https://example.invalid", "a" * 64, 1)
    checkpoint = tmp_path / "operation.json"
    with pytest.raises(ServiceRequestError):
        asyncio.run(adapter.recognize(b"synthetic-image", checkpoint))
    with pytest.raises(ValueError, match="outcome unknown"):
        asyncio.run(adapter.recognize(b"synthetic-image", checkpoint))
    assert client.begin_analyze_document.call_count == 1


def vision(
    parse: AsyncMock,
    sleep: AsyncMock | None = None,
    retries: int = 2,
    reasoning_effort: str | None = None,
) -> FoundryVision:
    client = SimpleNamespace(
        beta=SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(parse=parse)))
    )
    return FoundryVision(
        client,
        grant(),
        "https://example.invalid",
        "a" * 64,
        1,
        "synthetic-deployment",
        max_output_tokens=400,
        rate_limit_retries=retries,
        rate_limit_max_wait=60,
        sleep=sleep or AsyncMock(),
        reasoning_effort=reasoning_effort,
    )


def answer(**changes: object) -> SimpleNamespace:
    values = {
        "unit_id": "L001",
        "status": "complete",
        "empty": False,
        "text": "Check clearance",
        "kind": "text",
        "uncertainty": [],
        "alternatives": [],
    } | changes
    message = SimpleNamespace(refusal=None, parsed=UnitResponse(**values))
    return SimpleNamespace(
        choices=[SimpleNamespace(finish_reason="stop", message=message)],
        model="synthetic-model",
        usage=SimpleNamespace(model_dump=lambda: {"prompt_tokens": 7, "completion_tokens": 3}),
    )


def rate_limited(headers: dict[str, str]) -> RateLimitError:
    request = httpx.Request("POST", "https://example.invalid/")
    response = httpx.Response(429, headers=headers, request=request)
    return RateLimitError("synthetic", response=response, body=None)


def test_vision_reads_one_unit_with_a_bounded_answer() -> None:
    parse = AsyncMock(return_value=answer())
    reading = asyncio.run(vision(parse).read("L001", b"band"))
    assert (reading.text, reading.empty, reading.model) == (
        "Check clearance",
        False,
        "synthetic-model",
    )
    payload = parse.call_args.kwargs
    assert payload["messages"][1]["content"][0]["text"] == "unit_id: L001"
    assert payload["messages"][1]["content"][1]["image_url"]["detail"] == "high"
    assert payload["response_format"] is UnitResponse
    assert payload["temperature"] == 0 and payload["max_tokens"] == 400
    assert "reasoning_effort" not in payload and "max_completion_tokens" not in payload


def test_a_reasoning_model_gets_its_effort_and_a_completion_cap_and_no_temperature() -> None:
    parse = AsyncMock(return_value=answer())
    asyncio.run(vision(parse, reasoning_effort="medium").read("L001", b"band"))
    payload = parse.call_args.kwargs
    assert payload["reasoning_effort"] == "medium" and payload["max_completion_tokens"] == 400
    assert "temperature" not in payload and "max_tokens" not in payload


def test_an_empty_answer_counts_as_read() -> None:
    parse = AsyncMock(return_value=answer(empty=True, text=""))
    assert asyncio.run(vision(parse).read("L001", b"band")).empty is True


@pytest.mark.parametrize(
    "changes,message",
    [
        ({"unit_id": "L002"}, "another unit"),
        ({"status": "refused"}, "no complete"),
    ],
)
def test_a_wrong_answer_is_rejected(changes: dict, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        asyncio.run(vision(AsyncMock(return_value=answer(**changes))).read("L001", b"band"))


@pytest.mark.parametrize(
    "changes,empty,text",
    [
        ({"empty": True, "uncertainty": ["faint"]}, False, "Check clearance"),
        ({"text": " "}, True, ""),
    ],
)
def test_a_contradicting_answer_is_kept_by_its_text_and_sent_to_review(
    changes: dict, empty: bool, text: str
) -> None:
    # The same answer comes back on every rerun at temperature 0: failing would stop the run.
    reading = asyncio.run(vision(AsyncMock(return_value=answer(**changes))).read("L001", b"band"))
    assert (reading.empty, reading.text) == (empty, text)
    assert reading.uncertainty[-1] == CONTRADICTION_REASON
    assert reading.uncertainty[:-1] == changes.get("uncertainty", [])


def test_a_vision_refusal_is_an_error() -> None:
    message = SimpleNamespace(refusal="refused", parsed=None)
    completion = SimpleNamespace(choices=[SimpleNamespace(finish_reason="stop", message=message)])
    with pytest.raises(ValueError, match="refused or stopped early"):
        asyncio.run(vision(AsyncMock(return_value=completion)).read("L001", b"band"))


def bad_request(code: str) -> BadRequestError:
    request = httpx.Request("POST", "https://example.invalid/")
    response = httpx.Response(400, request=request)
    return BadRequestError("synthetic", response=response, body={"code": code})


def filtered_completion() -> SimpleNamespace:
    message = SimpleNamespace(refusal=None, parsed=None)
    return SimpleNamespace(
        choices=[SimpleNamespace(finish_reason="content_filter", message=message)],
        model="synthetic-model",
        usage=None,
    )


@pytest.mark.parametrize(
    "side_effect",
    [
        bad_request("content_policy_violation"),
        bad_request("content_filter"),
        ContentFilterFinishReasonError(),
        None,  # a returned answer with the content_filter finish reason
    ],
)
def test_a_content_filter_block_is_no_reading_and_goes_to_review(side_effect: Any) -> None:
    # The filter blocks the same crop on every rerun: failing would stop the run there.
    parse = AsyncMock(side_effect=side_effect, return_value=filtered_completion())
    reading = asyncio.run(vision(parse).read("L001", b"band"))
    assert (reading.empty, reading.text, reading.uncertainty) == (True, "", [FILTERED_REASON])
    assert parse.call_count == 1


def test_any_other_bad_request_still_fails() -> None:
    parse = AsyncMock(side_effect=bad_request("invalid_image"))
    with pytest.raises(BadRequestError):
        asyncio.run(vision(parse).read("L001", b"band"))


def truncated_completion() -> SimpleNamespace:
    message = SimpleNamespace(refusal=None, parsed=None)
    return SimpleNamespace(
        choices=[SimpleNamespace(finish_reason="length", message=message)],
        model="synthetic-model",
        usage=SimpleNamespace(model_dump=lambda: {"prompt_tokens": 7, "completion_tokens": 400}),
    )


@pytest.mark.parametrize("raised", [False, True])
def test_a_truncated_answer_is_no_reading_and_goes_to_review(raised: bool) -> None:
    # The same unit runs to the limit on every rerun at temperature 0: failing would stop it.
    completion = truncated_completion()
    parse = AsyncMock(
        side_effect=LengthFinishReasonError(completion=completion) if raised else None,
        return_value=completion,
    )
    reading = asyncio.run(vision(parse).read("L001", b"band"))
    assert (reading.empty, reading.text, reading.uncertainty) == (True, "", [TRUNCATED_REASON])
    assert (reading.model, reading.usage["completion_tokens"]) == ("synthetic-model", 400)
    assert parse.call_count == 1


def test_a_rate_limited_request_waits_as_asked_then_is_sent_again() -> None:
    sleep = AsyncMock()
    parse = AsyncMock(side_effect=[rate_limited({"retry-after-ms": "1500"}), answer()])
    assert asyncio.run(vision(parse, sleep).read("L001", b"band")).text == "Check clearance"
    assert parse.call_count == 2
    sleep.assert_awaited_once_with(1.5)


def test_rate_limit_retries_are_bounded() -> None:
    sleep = AsyncMock()
    parse = AsyncMock(side_effect=rate_limited({}))
    with pytest.raises(RateLimitError):
        asyncio.run(vision(parse, sleep, retries=2).read("L001", b"band"))
    assert parse.call_count == 3
    assert [c.args[0] for c in sleep.await_args_list] == [2.0, 4.0]


def test_a_page_profile_hint_is_one_more_text_part_and_none_leaves_the_request_unchanged() -> None:
    plain = AsyncMock(return_value=answer())
    asyncio.run(vision(plain).read("L001", b"band"))
    assert [part["type"] for part in plain.call_args.kwargs["messages"][1]["content"]] == [
        "text",
        "image_url",
    ]
    hinted = AsyncMock(return_value=answer())
    asyncio.run(vision(hinted).read("L001", b"band", "synthetic column context"))
    content = hinted.call_args.kwargs["messages"][1]["content"]
    assert content[0]["text"] == "unit_id: L001"
    assert content[1] == {"type": "text", "text": "context: synthetic column context"}
    assert content[2]["type"] == "image_url"
    assert hinted.call_args.kwargs["messages"][0] == plain.call_args.kwargs["messages"][0]
