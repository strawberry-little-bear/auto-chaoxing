"""Tests for the in-page face+slider sign flow (complete_mobile_sign_window)."""

import json
from unittest.mock import MagicMock

import pytest

from app.mobile_window import (
    MobileWindowError,
    _CdpSession,
    _inject_face_and_location,
    complete_mobile_sign_window,
)


class _FakeWebSocket:
    def __init__(self, script):
        self.script = script  # dict: expression -> value
        self.sent = []

    def send(self, payload):
        self.sent.append(json.loads(payload))

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class _RecordingSession(_CdpSession):
    """Stands in for a CDP session; evaluates expressions against a script map."""

    def __init__(self, websocket, script):
        super().__init__(websocket)
        self.script = script
        self.calls = []

    def send(self, method, params=None, timeout=8):
        if method == "Runtime.evaluate":
            expression = params["expression"]
            self.calls.append(expression)
            return {"result": {"value": self.script.get(expression, "")}}
        return {}


def _base_script():
    return {
        "document.readyState": "complete",
        "JSON.stringify(window.__signSubmits || [])": json.dumps([]),
    }


def test_inject_face_and_location_builds_expression():
    websocket = _FakeWebSocket({})
    session = _RecordingSession(websocket, {})
    face = {"faceEnc": "ENC", "faceCode": "CODE", "currentFaceId": "OBJ"}
    location = {"latitude": "32.0614", "longitude": "118.786", "address": "南京大学鼓楼校区"}
    _inject_face_and_location(session, face, location)
    joined = "\n".join(session.calls)
    assert "FACE_RECOGNITION_CHECK_RESULT" in joined
    assert '"ENC"' in joined
    assert '"OBJ"' in joined
    assert "checkFaceFinish = 1" in joined
    assert "LOCATION_RESULT" in joined
    assert "南京大学鼓楼校区" in joined
    assert "32.0614" in joined


def test_inject_location_only_skips_face_block():
    websocket = _FakeWebSocket({})
    session = _RecordingSession(websocket, {})
    location = {"latitude": "1.0", "longitude": "2.0", "address": "somewhere"}
    _inject_face_and_location(session, None, location)
    joined = "\n".join(session.calls)
    assert "FACE_RECOGNITION_CHECK_RESULT" not in joined
    assert "checkFaceFinish" not in joined
    assert "LOCATION_RESULT" in joined
    assert "__signSubmits" in joined


def test_complete_window_success_flow(monkeypatch):
    websocket = _FakeWebSocket({})
    responses = [
        json.dumps([{"resp": "validate", "body": ""}]),   # first poll
        json.dumps([
            {"resp": "validate", "body": ""},
            {"resp": "success", "body": ""},
        ]),
    ]
    script = {"document.readyState": "complete"}

    def poll_expression(expression):
        if "JSON.stringify(window.__signSubmits" in expression:
            return responses.pop(0) if responses else "[]"
        return script.get(expression, "")

    session = _RecordingSession(websocket, {})
    session.send = MagicMock(side_effect=lambda method, params=None, timeout=8: {
        "Runtime.evaluate": {"result": {"value": poll_expression(params["expression"])}},
    }.get(method, lambda: {})())
    # rebuild send that also records
    calls = []

    def fake_send(method, params=None, timeout=8):
        if method == "Runtime.evaluate":
            expression = params["expression"]
            calls.append(expression)
            return {"result": {"value": poll_expression(expression)}}
        return {}

    session.send = fake_send

    monkeypatch.setattr(
        "app.mobile_window._ensure_browser",
        lambda: {"webSocketDebuggerUrl": "ws://fake"},
    )
    monkeypatch.setattr("app.mobile_window._wait_for_page", lambda session: None)
    monkeypatch.setattr("app.mobile_window._set_cookies", lambda session, cookies: None)
    monkeypatch.setattr("app.mobile_window.connect", lambda *a, **kw: websocket)
    # bind the recording session to the websocket construction
    original_init = _CdpSession.__init__

    def patched_init(self, ws):
        original_init(self, ws)
        self.send = fake_send

    monkeypatch.setattr(_CdpSession, "__init__", patched_init)

    solved = []
    solver_calls = []

    def solve_captcha(referer):
        solver_calls.append(referer)
        return "validate_TOKEN"

    result = complete_mobile_sign_window(
        "course", "class", "active",
        cookies=[],
        face={"faceEnc": "ENC", "faceCode": "CODE", "currentFaceId": "OBJ"},
        location={"latitude": "1", "longitude": "2", "address": "addr"},
        solve_captcha=solve_captcha,
    )
    assert result["status"] == "success"
    assert solver_calls and "activePrimaryId=active" in solver_calls[0]
    joined = "\n".join(calls)
    assert "mySignCaptchaUtils.VALIDATE_CODE_STR" in joined
    assert "sendData2('/pptSign/stuSignajax')" in joined


def test_complete_window_captcha_required_without_solver(monkeypatch):
    websocket = _FakeWebSocket({})
    responses = [json.dumps([{"resp": "validate"}])]

    def poll_expression(expression):
        if "JSON.stringify(window.__signSubmits" in expression:
            return responses[0] if responses else "[]"
        return {"document.readyState": "complete"}.get(expression, "")

    calls = []

    def fake_send(method, params=None, timeout=8):
        if method == "Runtime.evaluate":
            expression = params["expression"]
            calls.append(expression)
            return {"result": {"value": poll_expression(expression)}}
        return {}

    monkeypatch.setattr("app.mobile_window._ensure_browser", lambda: {"webSocketDebuggerUrl": "ws://fake"})
    monkeypatch.setattr("app.mobile_window._wait_for_page", lambda session: None)
    monkeypatch.setattr("app.mobile_window._set_cookies", lambda session, cookies: None)
    monkeypatch.setattr("app.mobile_window.connect", lambda *a, **kw: websocket)
    original_init = _CdpSession.__init__

    def patched_init(self, ws):
        original_init(self, ws)
        self.send = fake_send

    monkeypatch.setattr(_CdpSession, "__init__", patched_init)

    result = complete_mobile_sign_window(
        "course", "class", "active",
        cookies=[],
        face={"faceEnc": "ENC", "faceCode": "CODE", "currentFaceId": "OBJ"},
        location=None,
        solve_captcha=None,
    )
    assert result["status"] == "captcha_required"


def test_complete_window_reports_environment_block(monkeypatch):
    websocket = _FakeWebSocket({})

    def poll_expression(expression):
        if "JSON.stringify(window.__signSubmits" in expression:
            return json.dumps([{"resp": "签到环境异常，请重新进入签到页"}])
        return {"document.readyState": "complete"}.get(expression, "")

    def fake_send(method, params=None, timeout=8):
        if method == "Runtime.evaluate":
            return {"result": {"value": poll_expression(params["expression"])}}
        return {}

    monkeypatch.setattr("app.mobile_window._ensure_browser", lambda: {"webSocketDebuggerUrl": "ws://fake"})
    monkeypatch.setattr("app.mobile_window._wait_for_page", lambda session: None)
    monkeypatch.setattr("app.mobile_window._set_cookies", lambda session, cookies: None)
    monkeypatch.setattr("app.mobile_window.connect", lambda *a, **kw: websocket)
    original_init = _CdpSession.__init__

    def patched_init(self, ws):
        original_init(self, ws)
        self.send = fake_send

    monkeypatch.setattr(_CdpSession, "__init__", patched_init)

    result = complete_mobile_sign_window(
        "course", "class", "active",
        cookies=[],
        face={"faceEnc": "ENC", "faceCode": "CODE", "currentFaceId": "OBJ"},
        location=None,
        solve_captcha=lambda referer: "token",
    )
    assert result["status"] == "blocked"
