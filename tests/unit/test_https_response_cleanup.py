"""Response admission and detached-stream cleanup through real HTTP classes."""

import http.client
import io
import json
import socket
import traceback

import pytest

from axis_evo.planning_adapter import (
    OpenAICompatiblePlanningAdapter, PlanningResponse, PlanningTransportError,
)


KEY_ENV = "AXIS_EVO_TEST_RESPONSE_CLEANUP_KEY"
SECRET = "synthetic-response-cleanup-secret-0123456789"
BODY_MARKER = "private-response-body-marker"
CONTENT = "synthetic-assistant-content"
REQUEST = '{"core_policy":"Synthetic response admission and cleanup check."}'


def _payload(content=CONTENT):
    return json.dumps({"choices": [{"index": 0, "finish_reason": "stop", "message": {
        "role": "assistant", "content": content}}]}, separators=(",", ":")).encode()


def _wire(headers, body, status=b"200 OK"):
    return (b"HTTP/1.1 " + status + b"\r\nConnection: close\r\n"
            + b"Content-Type: application/json\r\n" + headers + b"\r\n" + body)


def _chunked(raw):
    return f"{len(raw):x}\r\n".encode() + raw + b"\r\n0\r\n\r\n"


@pytest.fixture
def detached_https(monkeypatch):
    """A real getresponse() detaches a will-close response from its connection."""
    real_https, real_response = http.client.HTTPSConnection, http.client.HTTPResponse
    state = {"connections": 0, "requests": 0, "response": None, "stream": None,
             "socketClosed": False, "wire": b""}
    monkeypatch.setenv(KEY_ENV, SECRET)

    def forbidden_network(*args, **kwargs):
        raise AssertionError("Network is forbidden in the response cleanup regression")

    monkeypatch.setattr(socket, "create_connection", forbidden_network)
    monkeypatch.setattr(socket, "getaddrinfo", forbidden_network)
    monkeypatch.setattr(socket.socket, "connect", forbidden_network)
    monkeypatch.setattr(socket.socket, "connect_ex", forbidden_network)

    class BytesSocket:
        def sendall(self, data):
            if data.startswith(b"POST /v1/chat/completions HTTP/1.1\r\n"):
                state["requests"] += 1
                assert b"Authorization: Bearer " + SECRET.encode() in data

        def makefile(self, mode):
            assert mode == "rb"
            state["stream"] = io.BytesIO(state["wire"])
            return state["stream"]

        def close(self):
            # socket.makefile() owns its own lifetime. Closing the socket must
            # not close this stream, or this fixture would hide the regression.
            state["socketClosed"] = True

    def response_class(*args, **kwargs):
        state["response"] = real_response(*args, **kwargs)
        return state["response"]

    def connection_factory(host, port=None, *, timeout=None, **kwargs):
        state["connections"] += 1
        assert host == "provider.invalid"
        connection = real_https(host, port, timeout=timeout, **kwargs)
        connection.sock = BytesSocket()
        connection.response_class = response_class
        state["connection"] = connection
        return connection

    monkeypatch.setattr(OpenAICompatiblePlanningAdapter, "_connection", lambda adapter, parsed:
        connection_factory(parsed.hostname, parsed.port, timeout=adapter.timeout_seconds))
    try:
        yield state
    finally:
        # Teardown only: assertions inspect the production cleanup first, even
        # on RED, while the test itself leaves no detached stream behind.
        if state["stream"] is not None:
            state["stream"].close()
        if "connection" in state:
            state["connection"].close()


def _invoke(state, wire):
    state["wire"] = wire
    adapter = OpenAICompatiblePlanningAdapter(
        endpoint="https://provider.invalid/v1/chat/completions", model_id="synthetic-model",
        api_key_env=KEY_ENV, adapter_name="response-cleanup-audit", timeout_seconds=1,
    )
    value, retained_error = None, None
    try:
        value = adapter.plan(REQUEST)
    except PlanningTransportError as error:
        retained_error = error
    assert state["connections"] == state["requests"] == 1
    assert state["socketClosed"] is True
    assert state["connection"].sock is None
    assert type(state["response"]) is http.client.HTTPResponse
    assert state["response"].will_close is True
    return value, retained_error


def _assert_safe_rejection(error):
    assert error is not None, "An invalid response was accepted"
    # Keep the exception and its traceback alive while testing stream cleanup.
    assert error.__traceback__ is not None
    rendered = "".join(traceback.format_exception(error))
    for forbidden in (SECRET, BODY_MARKER):
        assert forbidden not in str(error)
        assert forbidden not in repr(error)
        assert forbidden not in rendered


PRIVATE_PAYLOAD = _payload(BODY_MARKER + "/" + SECRET)
PRIVATE_LENGTH = str(len(PRIVATE_PAYLOAD)).encode()


@pytest.mark.parametrize("headers", [
    b"Content-Length : 999\r\n",
    b"Broken-header\r\nContent-Length: 999\r\n",
], ids=["whitespace-before-colon", "malformed-line-hides-length"])
def test_defective_real_headers_cannot_fall_back_to_eof_admission(detached_https, headers):
    value, error = _invoke(detached_https, _wire(headers, PRIVATE_PAYLOAD))
    assert detached_https["response"].headers.defects
    _assert_safe_rejection(error)
    assert value is None
    assert detached_https["stream"].closed


@pytest.mark.parametrize("encoding", [
    b"Content-Encoding: gzip\r\n",
    b"Content-Encoding: identity\r\nContent-Encoding: gzip\r\n",
    b"Content-Encoding: identity\r\nContent-Encoding: identity\r\n",
], ids=["gzip-with-plain-json", "conflicting-encoding", "duplicate-encoding"])
def test_unsupported_or_duplicate_content_encoding_is_rejected(detached_https, encoding):
    value, error = _invoke(detached_https, _wire(
        encoding + b"Content-Length: " + PRIVATE_LENGTH + b"\r\n", PRIVATE_PAYLOAD))
    _assert_safe_rejection(error)
    assert value is None
    assert detached_https["stream"].closed


@pytest.mark.parametrize("wire", [
    _wire(b"Content-Length: 1\r\nContent-Length: 2\r\n", PRIVATE_PAYLOAD),
    _wire(b"Transfer-Encoding: chunked\r\n", f"{len(PRIVATE_PAYLOAD):x}\r\n".encode() + PRIVATE_PAYLOAD + b"XY0\r\n\r\n"),
    _wire(b"Content-Length: " + PRIVATE_LENGTH + b"\r\n", PRIVATE_PAYLOAD, b"401 Unauthorized"),
], ids=["framing-rejected-before-read", "chunk-rejected-during-read", "http-error-before-read"])
def test_detached_response_is_closed_even_with_retained_error_traceback(detached_https, wire):
    value, retained_error = _invoke(detached_https, wire)
    _assert_safe_rejection(retained_error)
    assert value is None
    assert detached_https["stream"].closed
    assert detached_https["response"].isclosed()


def test_detached_successful_chunked_response_is_explicitly_closed(detached_https):
    value, error = _invoke(detached_https, _wire(b"Transfer-Encoding: chunked\r\n", _chunked(_payload())))
    assert error is None
    assert value == PlanningResponse(CONTENT, "response-cleanup-audit", "synthetic-model")
    assert detached_https["stream"].closed
    assert detached_https["response"].isclosed()


@pytest.mark.parametrize("framing", ["content-length", "eof"])
def test_identity_encoding_preserves_complete_legacy_response(detached_https, framing):
    raw = _payload()
    headers = b"Content-Encoding: identity\r\n"
    if framing == "content-length":
        headers += f"Content-Length: {len(raw)}\r\n".encode()
    value, error = _invoke(detached_https, _wire(headers, raw))
    assert error is None
    assert value == PlanningResponse(CONTENT, "response-cleanup-audit", "synthetic-model")
    assert detached_https["stream"].closed
