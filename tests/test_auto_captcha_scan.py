"""Tests for the scheduler auto-running the in-page flow on captcha activities."""

import tempfile
from pathlib import Path
from unittest.mock import MagicMock, patch

import app.database as database
from app.service import AutomationService

import pytest


@pytest.fixture()
def isolated_db():
    with tempfile.TemporaryDirectory() as temp:
        path_patch = patch.object(database, "DATABASE_PATH", Path(temp) / "test.db")
        path_patch.start()
        database.init_db()
        yield
        path_patch.stop()


def _make_service(monkeypatch, activity, settings_overrides=None):
    service = AutomationService()
    monkeypatch.setattr(service, "client", MagicMock())
    service.client.courses.return_value = [{
        "course_id": "c1", "class_id": "k1", "name": "课程", "teacher": "t", "cpi": "1",
    }]
    service.client.activities.return_value = [activity]
    service.client.homework_list.return_value = []
    settings = {
        "auto_sign": "true", "require_sign_approval": "false",
        "auto_homework": "false", "poll_interval": 60,
    }
    settings.update(settings_overrides or {})
    monkeypatch.setattr("app.service.get_settings", lambda: settings)
    service._set_activity_status = MagicMock()
    return service


def _activity(active_id):
    return {
        "active_id": active_id, "course_id": "c1", "class_id": "k1",
        "title": "位置签到", "kind": "位置签到",
        "detail": {
            "other_id": 4, "requires_captcha": True, "blocks_automation": True,
            "requires_face": False, "requires_location": True,
        },
    }


def test_scan_auto_completes_captcha_activity(monkeypatch, isolated_db):
    service = _make_service(monkeypatch, _activity("a1"))
    flow = MagicMock(return_value={"status": "success", "message": "签到成功"})
    monkeypatch.setattr(service, "_auto_complete_sign", flow)

    result = service.scan_once()

    assert result["new_signs"] == 1
    flow.assert_called_once()
    called_activity, called_detail = flow.call_args[0]
    assert called_activity["active_id"] == "a1"
    assert called_detail["requires_captcha"] is True
    service._set_activity_status.assert_called_once_with("a1", "success", "签到成功")


def test_scan_skips_flow_when_approval_required(monkeypatch, isolated_db):
    service = _make_service(monkeypatch, _activity("a2"), {"require_sign_approval": "true"})
    flow = MagicMock()
    monkeypatch.setattr(service, "_auto_complete_sign", flow)

    result = service.scan_once()

    flow.assert_not_called()
    service._set_activity_status.assert_called_once_with("a2", "failed", "需要人工完成安全验证")


def test_scan_marks_failure_when_flow_blocked(monkeypatch, isolated_db):
    service = _make_service(monkeypatch, _activity("a3"))
    monkeypatch.setattr(
        service, "_auto_complete_sign",
        MagicMock(return_value={"status": "blocked", "message": "风控拦截"}),
    )

    service.scan_once()

    service._set_activity_status.assert_called_once_with("a3", "failed", "风控拦截")
