"""Pure helpers: tool JSON, SVG extraction, downstream error bodies, job id parsing."""

from __future__ import annotations

import json

import httpx
import pytest

from app.core.errors import AppError
from app.services.job_service import parse_job_id
from app.utils.api_error import generate_job_api_error_response
from app.utils.svg import extract_svg, find_value
from app.utils.tools_json import design_data_dict, extract_schematic, wrap_onocs_json


# ---------------------------------------------------------------------------------------- tools_json
def test_design_data_dict_always_has_the_four_keys():
    assert design_data_dict(None) is None
    assert design_data_dict({}) == {"version": None, "elements": None, "settings": None, "libraries": None}
    assert design_data_dict({"version": "v1", "elements": {"a": 1}, "junk": True}) == {
        "version": "v1", "elements": {"a": 1}, "settings": None, "libraries": None,
    }


def test_wrap_onocs_json_builds_the_tool_input():
    assert wrap_onocs_json({"version": "v1", "elements": {"a": 1}}) == {
        "input": {"onocsSchematic": {"version": "v1", "elements": {"a": 1}, "settings": None, "libraries": None}}
    }
    assert wrap_onocs_json(None) == {"input": {"onocsSchematic": None}}


def _job_info(schematic) -> str:
    return json.dumps({"finishedInfo": {"output": {"schematic": schematic}}, "other": 1})


def test_extract_schematic():
    result = extract_schematic(_job_info({"elements": {"e": {"t": 1}}, "settings": {"s": 2}, "ignored": 3}))
    assert result == {"version": "v1", "elements": {"e": {"t": 1}}, "settings": {"s": 2}, "libraries": None}


def test_extract_schematic_tolerates_missing_parts():
    assert extract_schematic(_job_info({})) == {"version": "v1", "elements": None, "settings": None, "libraries": None}
    assert extract_schematic(_job_info({"elements": {"a": 1}}))["settings"] is None


@pytest.mark.parametrize(
    "payload",
    [
        "{}",
        '{"finishedInfo": null}',
        '{"finishedInfo": {"output": {}}}',
        '{"finishedInfo": {"output": {"schematic": null}}}',
        '{"finishedInfo": "oops"}',
        "not json",
        "",
        _job_info({"elements": ["not", "an", "object"]}),
        _job_info({"settings": "nope"}),
    ],
)
def test_extract_schematic_rejects_unusable_answers(payload):
    with pytest.raises(AppError) as error:
        extract_schematic(payload)
    assert error.value.status_code == 502


# ---------------------------------------------------------------------------------------- svg
def test_find_value_is_depth_first_in_document_order_like_jackson():
    assert find_value({"svg": "top"}, "svg") == "top"
    assert find_value({"a": {"svg": "inner"}, "svg": "outer"}, "svg") == "inner"  # "a" is visited before "svg"
    assert find_value({"svg": "outer", "a": {"svg": "inner"}}, "svg") == "outer"
    assert find_value({"list": [{"x": 1}, {"deep": {"svg": "in-list"}}]}, "svg") == "in-list"
    assert find_value([{"svg": "first"}, {"svg": "second"}], "svg") == "first"
    assert find_value({"svg": None}, "svg") is None  # present but null is a *found* null, distinct from "missing"


def test_extract_svg():
    svg = "<svg>é</svg>"
    assert extract_svg(json.dumps({"finishedInfo": {"output": {"images": [{"svg": svg}]}}})) == svg
    assert extract_svg(json.dumps({"svg": 5})) == "5"  # Jackson asText() on a number
    assert extract_svg(json.dumps({"svg": True})) == "true"
    assert extract_svg(json.dumps({"svg": {"nested": 1}})) == ""  # containers have no text


@pytest.mark.parametrize("payload", ["{}", '{"svg": null}', '{"a": [1, 2]}', "not json", ""])
def test_extract_svg_failures_are_bad_gateway_errors(payload):
    with pytest.raises(AppError) as error:
        extract_svg(payload)
    assert error.value.status_code == 502


# ---------------------------------------------------------------------------------------- job id
@pytest.mark.parametrize(
    "raw, expected",
    [
        ('{"jobId": "abc-1"}', "abc-1"),
        ('{"jobId": 42}', "42"),
        ('{"jobId": "abc", "other": 1}', "abc"),
        ("plain-id", "plain-id"),
        ('{"noJobId": true}', '{"noJobId": true}'),  # unknown JSON shape: the body itself, like Spring
        ('{"jobId": null}', '{"jobId": null}'),
    ],
)
def test_parse_job_id(raw, expected):
    assert parse_job_id(raw) == expected


@pytest.mark.parametrize("raw", ["", "   ", None])
def test_parse_job_id_rejects_an_empty_answer(raw):
    with pytest.raises(AppError) as error:
        parse_job_id(raw)
    assert error.value.status_code == 502


# ---------------------------------------------------------------------------------------- error bodies
def _status_error(status: int, **kwargs) -> httpx.HTTPStatusError:
    request = httpx.Request("POST", "http://tools.test/x/openJob")
    response = httpx.Response(status, request=request, **kwargs)
    try:
        response.raise_for_status()
    except httpx.HTTPStatusError as exc:
        return exc
    raise AssertionError("expected an error status")


def test_downstream_body_with_payload_is_passed_through():
    body = {"message": "tool says no", "payload": {"type": "X", "details": "d"}}
    assert generate_job_api_error_response("Job start failed", _status_error(422, json=body)) == body


def test_downstream_body_with_payload_but_no_message_gets_one():
    body = {"payload": {"type": "X"}}
    result = generate_job_api_error_response("Job start failed", _status_error(500, json=body))
    assert result == {"payload": {"type": "X"}, "message": "Job start failed"}


def test_downstream_json_without_payload_is_wrapped_with_the_raw_body():
    error = _status_error(400, json={"error": "bad"})
    result = generate_job_api_error_response("Job start failed", error)
    assert result["message"] == "Job start failed"
    assert result["payload"]["type"] == "DownstreamError"
    assert json.loads(result["payload"]["details"]) == {"error": "bad"}


def test_downstream_plain_text_and_empty_bodies():
    text = generate_job_api_error_response("Job start failed", _status_error(503, text="Service unavailable"))
    assert text["payload"] == {"type": "DownstreamError", "details": "Service unavailable"}
    empty = generate_job_api_error_response("Job start failed", _status_error(502))
    assert empty["payload"]["type"] == "DownstreamError" and "502" in empty["payload"]["details"]


def test_non_object_json_body_is_treated_as_text():
    result = generate_job_api_error_response("m", _status_error(500, content=b"[1, 2]"))
    assert result["payload"] == {"type": "DownstreamError", "details": "[1, 2]"}


def test_other_errors_report_their_type_and_message():
    result = generate_job_api_error_response("Cannot connect to tools service", httpx.ConnectError("refused"))
    assert result == {
        "message": "Cannot connect to tools service",
        "payload": {"type": "ConnectError", "details": "refused"},
    }
    assert generate_job_api_error_response("", ValueError())["message"] == "internal error"
    assert generate_job_api_error_response("  ", ValueError())["payload"]["details"] == "ValueError"
