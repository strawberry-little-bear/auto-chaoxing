import json
from urllib.parse import parse_qs

import httpx
import pytest

from app.chaoxing import ChaoxingClient
from app.face import (
    FaceError,
    build_device_info,
    build_face_result,
    build_user_agent,
    decrypt_client_id,
    encrypt_by_aes,
    encrypt_device_info,
)
from app.face import AppSession


def test_build_user_agent_matches_chaoxing_app_format():
    ua = build_user_agent("unique1", "V2309A")
    assert "com.chaoxing.mobile/ChaoXingStudy_3_6.7.5_android_phone_10941_314" in ua
    assert "(@Kalimdor)_unique1" in ua
    assert ua.count("(schild:") == 1
    assert ua.startswith("Dalvik/2.1.0 (Linux; U; Android 13; V2309A Build/")


def test_device_info_roundtrip_encrypts_to_rsa_blocks():
    info = build_device_info("unique1", "V2309A", "ab12cd34ef567890", "aGVsbG8=")
    encrypted = encrypt_device_info(info)
    import base64

    raw = base64.b64decode(encrypted)
    assert len(raw) % 128 == 0
    assert json.loads(json.dumps(info))["model"] == "V2309A"


def test_build_face_result_contains_liveness_and_device_signature():
    face_result = build_face_result("obj123", "cxcid-abc", "sc-secret", cxtime="1700000000000")
    payload = json.loads(face_result)
    assert payload["currentFaceId"] == "obj123"
    assert payload["LiveDetectionStatus"] == 1
    assert payload["collectStatus"] == 1
    assert payload["cxtime"] == "1700000000000"
    assert payload["cxcid"] == "cxcid-abc"
    import hashlib

    fields = {
        "currentFaceId": "obj123",
        "LiveDetectionStatus": "1",
        "collectStatus": "1",
        "cxtime": "1700000000000",
        "cxcid": "cxcid-abc",
    }
    raw = "".join(f"{name}{fields[name]}" for name in sorted(fields)) + "sc-secret"
    assert payload["signToken"] == hashlib.md5(raw.encode()).hexdigest()


def test_decrypt_client_id_rejects_invalid_payloads():
    import base64

    assert decrypt_client_id("not-base64!!") is None
    assert decrypt_client_id(base64.b64encode(b"short").decode()) is None
    assert decrypt_client_id("") is None


def test_encrypt_by_aes_is_deterministic_block_cipher():
    value = encrypt_by_aes("pass1234")
    assert len(value) > 0
    assert encrypt_by_aes("pass1234") == value
    assert encrypt_by_aes("pass1234") != encrypt_by_aes("pass1235")


def _mock_session(monkeypatch, responses):
    """Build an AppSession with a mocked HTTP transport."""
    session = AppSession("user", "pass", unique_id="unique1", device_model="V2309A")

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("fanyalogin"):
            return httpx.Response(200, json=responses.get("login", {"status": True}))
        if path.endswith("userLogin4Uname.do"):
            return httpx.Response(200, json={"msg": {"clientId": responses.get("client_id", "cid")}})
        if path.endswith("collectionfilephotoEnc"):
            return httpx.Response(200, json={"data": {"oldObjectId": responses.get("object_id", "obj123")}})
        if path.endswith("check-face-result"):
            return httpx.Response(200, json=responses.get("face_result", {"enc": "enc-token", "code": "code1"}))
        return httpx.Response(404)

    session.http = httpx.Client(transport=httpx.MockTransport(handler))
    return session


def test_app_session_login_and_face_credentials(monkeypatch):
    monkeypatch.setattr("app.face.decrypt_client_id", lambda client_id: {"cid": "cxcid-abc", "sc": "sc-secret"})
    session = _mock_session(monkeypatch, {})
    session.login()
    assert session.logged_in is True
    session.fetch_client_id()
    assert session.client_id == "cid"
    assert session.cxcid == "cxcid-abc"
    assert session.sc == "sc-secret"
    assert session.profile_face_id() == "obj123"
    enc, code = session.check_face_result("obj123", "123", "https://example.com/referer")
    assert enc == "enc-token"
    assert code == "code1"
    session.close()


def test_app_session_login_failure_raises_face_error(monkeypatch):
    session = _mock_session(monkeypatch, {"login": {"status": False, "msg2": "密码错误"}})
    with pytest.raises(FaceError, match="密码错误"):
        session.login()


def test_app_session_missing_client_id_raises(monkeypatch):
    session = _mock_session(monkeypatch, {"client_id": ""})
    session.logged_in = True
    with pytest.raises(FaceError, match="clientId"):
        session.fetch_client_id()


def test_app_session_missing_face_photo_raises(monkeypatch):
    session = _mock_session(monkeypatch, {"object_id": ""})
    session.logged_in = True
    with pytest.raises(FaceError, match="人脸照片"):
        session.profile_face_id()


def test_client_face_credentials_end_to_end(monkeypatch):
    monkeypatch.setattr("app.face.decrypt_client_id", lambda client_id: {"cid": "cxcid-abc", "sc": "sc-secret"})
    submitted = []
    face_calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("fanyalogin"):
            return httpx.Response(200, json={"status": True})
        if path.endswith("userLogin4Uname.do"):
            return httpx.Response(200, json={"msg": {"clientId": "cid", "name": "同学"}})
        if path.endswith("collectionfilephotoEnc"):
            return httpx.Response(200, json={"data": {"oldObjectId": "obj123"}})
        if path.endswith("check-face-result"):
            face_calls.append(dict(request.url.params))
            return httpx.Response(200, json={"enc": "enc-token", "code": "code1"})
        if path.endswith("newsign/preSign"):
            return httpx.Response(200, text="")
        if path.endswith("pptSign/analysis"):
            return httpx.Response(200, text="")
        if path.endswith("stuSignajax"):
            params = dict(request.url.params)
            submitted.append(params)
            return httpx.Response(200, text="success")
        return httpx.Response(200, text="")

    monkeypatch.setattr("app.chaoxing.get_settings", lambda: {
        "sign_name": "同学", "latitude": "-1", "longitude": "-1", "address": "",
    })
    monkeypatch.setattr("app.chaoxing.ChaoxingClient._password_for_face", lambda self: "pass")

    client = ChaoxingClient()
    client.authenticated = True
    client.uid = "1"
    client.username = "user"
    client.client.close()
    client.client = httpx.Client(transport=httpx.MockTransport(handler))

    import app.face as face_module
    original_client = face_module.httpx.Client

    def patched_client(**kwargs):
        kwargs.pop("transport", None)
        kwargs["transport"] = httpx.MockTransport(handler)
        return original_client(**kwargs)

    face_module.httpx.Client = patched_client
    try:
        activity = {
            "active_id": "123",
            "course_id": "course-1",
            "class_id": "class-1",
            "detail": {"other_id": 0, "requires_face": True},
        }
        result = client.sign(activity)
        assert result == "签到成功"
        assert len(submitted) == 1
        params = submitted[0]
        assert params["currentFaceId"] == "obj123"
        assert params["faceEnc"] == "enc-token"
        assert params["faceCode"] == "code1"
        assert params["ifCFP"] == "0"
        assert params["faceFailConfirmed"] == "0"
        face_call = face_calls[0]
        assert face_call["activeId"] == "123"
        face_result = json.loads(face_call["faceResult"])
        assert face_result["currentFaceId"] == "obj123"
        assert face_result["LiveDetectionStatus"] == 1
        assert face_result["collectStatus"] == 1
        assert "signToken" in face_result
    finally:
        face_module.httpx.Client = original_client


def test_sign_retries_with_enc2_when_check_face_required(monkeypatch):
    monkeypatch.setattr("app.face.decrypt_client_id", lambda client_id: {"cid": "cxcid-abc", "sc": "sc-secret"})
    submitted = []
    calls = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("fanyalogin"):
            return httpx.Response(200, json={"status": True})
        if path.endswith("userLogin4Uname.do"):
            return httpx.Response(200, json={"msg": {"clientId": "cid"}})
        if path.endswith("collectionfilephotoEnc"):
            return httpx.Response(200, json={"data": {"oldObjectId": "obj123"}})
        if path.endswith("check-face-result"):
            return httpx.Response(200, json={"enc": "enc-token", "code": "code1"})
        if path.endswith("newsign/preSign"):
            return httpx.Response(200, text="")
        if path.endswith("pptSign/analysis"):
            return httpx.Response(200, text="")
        if path.endswith("stuSignajax"):
            calls["count"] += 1
            params = dict(request.url.params)
            submitted.append(params)
            if calls["count"] == 1:
                return httpx.Response(200, text="checkFace_token123")
            return httpx.Response(200, text="success")
        return httpx.Response(200, text="")

    monkeypatch.setattr("app.chaoxing.get_settings", lambda: {
        "sign_name": "同学", "latitude": "-1", "longitude": "-1", "address": "",
    })
    monkeypatch.setattr("app.chaoxing.ChaoxingClient._password_for_face", lambda self: "pass")

    client = ChaoxingClient()
    client.authenticated = True
    client.uid = "1"
    client.username = "user"
    client.client.close()
    client.client = httpx.Client(transport=httpx.MockTransport(handler))

    import app.face as face_module
    original_client = face_module.httpx.Client

    def patched_client(**kwargs):
        kwargs.pop("transport", None)
        kwargs["transport"] = httpx.MockTransport(handler)
        return original_client(**kwargs)

    face_module.httpx.Client = patched_client
    try:
        activity = {
            "active_id": "123",
            "course_id": "course-1",
            "class_id": "class-1",
            "detail": {"other_id": 0, "requires_face": True},
        }
        result = client.sign(activity)
        assert result == "签到成功"
        assert calls["count"] == 2
        assert submitted[0]["faceEnc"] == "enc-token"
        assert submitted[1]["enc2"] == "token123"
        assert "faceEnc" not in submitted[1]
    finally:
        face_module.httpx.Client = original_client
