"""Real HTTPResponse framing regressions; synthetic credentials and no network."""

import http.client
import io
import json
import socket
import traceback

import pytest

from axis_evo.planning_adapter import (
    MAX_RESPONSE_BYTES, OpenAICompatiblePlanningAdapter, PlanningResponse,
    PlanningTransportError,
)


KEY_ENV = "AXIS_EVO_TEST_FRAMING_KEY"
SECRET = "synthetic-framing-secret-0123456789"
BODY_MARKER = "private-provider-body-marker"
CONTENT = "bounded-assistant-content"
REQUEST = '{"core_policy":"Synthetic transport framing check."}'


def _payload(content=CONTENT, size=None):
    raw = json.dumps({"choices": [{"index": 0, "finish_reason": "stop", "message": {
        "role": "assistant", "content": content}}]}, separators=(",", ":")).encode()
    return raw if size is None else raw + b" " * (size - len(raw))


def _chunked(raw):
    return f"{len(raw):x}\r\n".encode() + raw + b"\r\n0\r\n\r\n"


def _response(headers, body, status=b"200 OK"):
    return b"HTTP/1.1 " + status + b"\r\nContent-Type: application/json\r\n" + headers + b"\r\n" + body


def _framed(raw, framing):
    if framing == "content-length":
        return _response(f"Content-Length: {len(raw)}\r\n".encode(), raw)
    if framing == "chunked":
        return _response(b"Transfer-Encoding: chunked\r\n", _chunked(raw))
    assert framing == "eof"
    return _response(b"Connection: close\r\n", raw)


@pytest.fixture
def transport(monkeypatch):
    state = {"connections": 0, "requests": 0, "responses": 0, "closed": 0, "wire": b""}
    monkeypatch.setenv(KEY_ENV, SECRET)

    def forbidden_network(*args, **kwargs):
        raise AssertionError("Network is forbidden in the framing regression")

    monkeypatch.setattr(socket, "create_connection", forbidden_network)
    monkeypatch.setattr(socket, "getaddrinfo", forbidden_network)
    monkeypatch.setattr(socket.socket, "connect", forbidden_network)
    monkeypatch.setattr(socket.socket, "connect_ex", forbidden_network)

    class BytesSocket:
        def makefile(self, mode):
            assert mode == "rb"
            return io.BytesIO(state["wire"])

    class Connection:
        response = None

        def __init__(self, host, port=None, *, timeout=None, **kwargs):
            state["connections"] += 1
            assert host == "provider.invalid"

        def request(self, method, path, body=None, headers=None, **kwargs):
            state["requests"] += 1
            assert (method, path) == ("POST", "/v1/chat/completions")
            assert headers["Authorization"] == "Bearer " + SECRET
            assert SECRET.encode() not in body

        def getresponse(self):
            state["responses"] += 1
            self.response = http.client.HTTPResponse(BytesSocket())
            self.response.begin()
            return self.response

        def close(self):
            state["closed"] += 1
            if self.response is not None:
                self.response.close()

    monkeypatch.setattr(http.client, "HTTPSConnection", Connection)
    return state


def _invoke(state, wire):
    state["wire"] = wire
    adapter = OpenAICompatiblePlanningAdapter(
        endpoint="https://provider.invalid/v1/chat/completions", model_id="synthetic-model",
        api_key_env=KEY_ENV, adapter_name="framing-audit", timeout_seconds=1,
    )
    response, error = None, None
    try:
        response = adapter.plan(REQUEST)
    except PlanningTransportError as caught:
        error = caught
    assert {key: state[key] for key in ("connections", "requests", "responses", "closed")} == {
        "connections": 1, "requests": 1, "responses": 1, "closed": 1,
    }
    return response, error


def _assert_safe_error(error):
    assert error is not None, "Malformed or oversized HTTP framing was accepted"
    assert type(error) is PlanningTransportError
    rendered = "".join(traceback.format_exception(error))
    for forbidden in (SECRET, BODY_MARKER):
        assert forbidden not in str(error)
        assert forbidden not in repr(error)
        assert forbidden not in rendered


_PRIVATE_PAYLOAD = _payload(BODY_MARKER + "/" + SECRET)
_LENGTH = str(len(_PRIVATE_PAYLOAD)).encode()
_CHUNK_PREFIX = f"{len(_PRIVATE_PAYLOAD):x}\r\n".encode() + _PRIVATE_PAYLOAD


@pytest.mark.parametrize("wire", [
    _response(b"Content-Length: " + str(len(_PRIVATE_PAYLOAD) + 15).encode() + b"\r\n", _PRIVATE_PAYLOAD),
    _response(b"Content-Length: " + _LENGTH + b"\r\nContent-Length: 1\r\n", _PRIVATE_PAYLOAD),
    _response(b"Content-Length: " + _LENGTH + b"\r\nContent-Length: " + _LENGTH + b"\r\n", _PRIVATE_PAYLOAD),
    _response(b"Transfer-Encoding: chunked\r\nContent-Length: " + _LENGTH + b"\r\n", _chunked(_PRIVATE_PAYLOAD)),
    _response(b"Transfer-Encoding: unknown\r\n", _PRIVATE_PAYLOAD),
    _response(b"Transfer-Encoding: chunked\r\n", _CHUNK_PREFIX + b"\r\n0\r\n"),
    _response(b"Transfer-Encoding: chunked\r\n", _CHUNK_PREFIX + b"\r\n"),
    _response(b"Transfer-Encoding: chunked\r\n", f"{len(_PRIVATE_PAYLOAD) + 5:x}\r\n".encode() + _PRIVATE_PAYLOAD),
    _response(b"Transfer-Encoding: chunked\r\n", _CHUNK_PREFIX + b"XY0\r\n\r\n"),
], ids=[
    "truncated-content-length", "conflicting-content-length", "duplicate-content-length",
    "transfer-encoding-plus-content-length", "unknown-transfer-encoding",
    "truncated-final-chunk-terminator", "missing-final-zero-chunk", "truncated-chunk-data",
    "invalid-chunk-data-delimiter",
])
def test_malformed_http_framing_is_rejected_without_retry_or_disclosure(transport, wire):
    response, error = _invoke(transport, wire)
    _assert_safe_error(error)
    assert response is None


@pytest.mark.parametrize("framing", ["content-length", "chunked", "eof"])
@pytest.mark.parametrize("size", [None, MAX_RESPONSE_BYTES], ids=["normal", "exact-byte-limit"])
def test_complete_http_framing_preserves_response_at_or_below_limit(transport, framing, size):
    response, error = _invoke(transport, _framed(_payload(size=size), framing))
    assert error is None
    assert response == PlanningResponse(CONTENT, "framing-audit", "synthetic-model")


@pytest.mark.parametrize("framing", ["content-length", "chunked", "eof"])
def test_http_response_above_byte_limit_is_rejected_without_retry_or_disclosure(transport, framing):
    raw = _payload(BODY_MARKER + "/" + SECRET, MAX_RESPONSE_BYTES + 1)
    response, error = _invoke(transport, _framed(raw, framing))
    _assert_safe_error(error)
    assert error.category == "oversized_response"
    assert response is None


def test_http_error_body_and_credentials_are_withheld_without_retry(transport):
    response, error = _invoke(transport, _response(b"Connection: close\r\n", _PRIVATE_PAYLOAD, b"401 Unauthorized"))
    _assert_safe_error(error)
    assert (error.category, error.status_code) == ("http", 401)
    assert response is None
