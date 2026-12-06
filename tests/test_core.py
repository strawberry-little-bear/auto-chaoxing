import json
import time
from pathlib import Path
from urllib.parse import parse_qs

import httpx
import pytest

from app.chaoxing import ChaoxingClient, ChaoxingError, encrypt_password, parse_qr_payload
from app.service import AutomationService


def test_password_uses_expected_des_hex():
    value = encrypt_password("test")
    assert value == value.upper()
    assert len(value) % 16 == 0


def test_login_accepts_chaoxing_status_flag():
    def handler(request):
        return httpx.Response(200, json={"status": True, "name": "同学"}, headers={"set-cookie": "_uid=42; Path=/"})

    client = ChaoxingClient()
    client.client.close()
    client.client = httpx.Client(transport=httpx.MockTransport(handler))
    result = client.login("user", "pass")
    assert result["authenticated"] is True
    assert result["name"] == "同学"


def test_login_rejects_explicit_failure():
    def handler(request):
        return httpx.Response(200, json={"status": False})

    client = ChaoxingClient()
    client.client.close()
    client.client = httpx.Client(transport=httpx.MockTransport(handler))
    import pytest
    from app.chaoxing import LoginError
    with pytest.raises(LoginError):
        client.login("user", "wrong")


def test_utf8_response_without_charset_is_decoded_correctly():
    from app.chaoxing import text

    response = httpx.Response(200, content="作业".encode("utf-8"), headers={"Content-Type": "text/html"})
    assert text(response) == "作业"
    assert text(response) == "作业"


def test_request_retries_connection_failure_with_fresh_client(monkeypatch):
    attempts = []

    def failed(request):
        attempts.append(request.url)
        raise httpx.ConnectError("connection reset", request=request)

    client = ChaoxingClient()
    client.client.close()
    client.client = httpx.Client(transport=httpx.MockTransport(failed))
    replacement = httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(200, text="ok")))
    monkeypatch.setattr(client, "_new_client", lambda: replacement)
    assert client._request("GET", "https://example.com").text == "ok"
    assert len(attempts) == 1


def test_courses_are_deduplicated_and_flattened():
    payload = {
        "channelList": [{
            "cpi": "123", "content": {"id": "class-1", "name": "班级", "course": {"data": [
                {"id": "course-1", "name": "课程一"}, {"id": "course-1", "name": "重复课程"}
            ]}}
        }]
    }

    def handler(request):
        return httpx.Response(200, json=payload)

    client = ChaoxingClient()
    client.authenticated = True
    client.uid = "1"
    client.client.close()
    client.client = httpx.Client(transport=httpx.MockTransport(handler))
    courses = client.courses()
    assert len(courses) == 1
    assert courses[0]["course_id"] == "course-1"
    assert courses[0]["class_id"] == "class-1"


def test_activity_filters_non_sign_types():
    def handler(request):
        return httpx.Response(200, json={"result": 1, "data": {"activeList": [
            {"id": "1", "otherId": "0", "nameOne": "签到", "status": 1, "startTime": 0},
            {"id": "2", "otherId": 1, "nameOne": "讨论", "status": 1, "startTime": 0},
            {"id": "3", "otherId": "4", "nameOne": "已结束签到", "status": 2, "startTime": 0},
        ]}})

    client = ChaoxingClient()
    client.authenticated = True
    client.uid = "1"
    client.client.close()
    client.client = httpx.Client(transport=httpx.MockTransport(handler))
    activities = client.activities("c", "cl")
    assert len(activities) == 1
    assert activities[0]["active_id"] == "1"


def test_activity_surfaces_platform_rate_limit():
    def handler(request):
        return httpx.Response(200, json={"result": 0, "data": None, "errorMsg": "请勿频繁操作"})

    client = ChaoxingClient()
    client.authenticated = True
    client.uid = "1"
    client.client.close()
    client.client = httpx.Client(transport=httpx.MockTransport(handler))
    with pytest.raises(ChaoxingError, match="请勿频繁操作"):
        client.activities("c", "cl")


def test_activity_recognizes_quiz_by_title():
    def handler(request):
        return httpx.Response(200, json={"result": 1, "data": {"activeList": [
            {"id": "10", "otherId": 42, "nameOne": "随堂小测", "status": 1, "startTime": 0, "url": "https://example.com/quiz/10"},
        ]}})

    client = ChaoxingClient()
    client.authenticated = True
    client.uid = "1"
    client.client.close()
    client.client = httpx.Client(transport=httpx.MockTransport(handler))
    activities = client.activities("c", "cl")
    assert activities[0]["kind"] == "课堂小测"
    assert activities[0]["detail"]["url"].endswith("/10")


def test_activity_recognizes_practice_by_title():
    def handler(request):
        return httpx.Response(200, json={"result": 1, "data": {"activeList": [
            {"id": "17", "otherId": 42, "nameOne": "随堂练习", "status": 1, "startTime": 0, "url": "https://example.com/practice/17"},
        ]}})

    client = ChaoxingClient()
    client.authenticated = True
    client.uid = "1"
    client.client.close()
    client.client = httpx.Client(transport=httpx.MockTransport(handler))
    activities = client.activities("c", "cl")
    assert activities[0]["kind"] == "随堂练习"
    assert activities[0]["detail"]["sign_mode"] == "practice"
    assert activities[0]["detail"]["url"].endswith("/17")


def test_activity_distinguishes_qr_and_code_with_location():
    def handler(request):
        return httpx.Response(200, json={"result": 1, "data": {"activeList": [
            {"id": "11", "otherId": 2, "nameOne": "二维码签到", "status": 1, "startTime": 0, "ifLocation": 1},
            {"id": "12", "otherId": 5, "nameOne": "签到码签到", "status": 1, "startTime": 0, "latitude": 32.06, "longitude": 118.78},
            {"id": "14", "otherId": 3, "nameOne": "手势签到", "status": 1, "startTime": 0, "ifLocation": 1},
            {"id": "13", "otherId": 2, "nameOne": "二维码签到", "status": 1, "startTime": 0},
        ]}})

    client = ChaoxingClient()
    client.authenticated = True
    client.uid = "1"
    client.client.close()
    client.client = httpx.Client(transport=httpx.MockTransport(handler))
    activities = client.activities("c", "cl")
    assert activities[0]["kind"] == "二维码签到＋位置"
    assert activities[0]["detail"]["requires_location"] is True
    assert activities[1]["kind"] == "签到码＋位置"
    assert activities[1]["detail"]["location"]["latitude"] == 32.06
    assert activities[2]["kind"] == "手势签到＋位置"
    assert activities[2]["detail"]["requires_location"] is True
    assert activities[3]["kind"] == "二维码签到"
    assert activities[3]["detail"]["requires_location"] is False


def test_activity_uses_detail_endpoint_for_location_requirements():
    def handler(request):
        if request.url.path.endswith("getPPTActiveInfo"):
            return httpx.Response(200, json={"result": 1, "data": {
                "ifopenAddress": 1,
                "locationRange": "500",
                "locationText": "南京大学鼓楼校区",
                "latitude": -1,
                "longitude": -1,
            }})
        return httpx.Response(200, json={"result": 1, "data": {"activeList": [
            {"id": "15", "otherId": 5, "nameOne": "签到码签到", "status": 1, "startTime": 0},
        ]}})

    client = ChaoxingClient()
    client.authenticated = True
    client.uid = "1"
    client.client.close()
    client.client = httpx.Client(transport=httpx.MockTransport(handler))
    activities = client.activities("c", "cl")
    assert activities[0]["kind"] == "签到码＋位置"
    assert activities[0]["detail"]["requires_location"] is True
    assert activities[0]["detail"]["location"]["locationRange"] == "500"
    assert activities[0]["detail"]["location"]["locationText"] == "南京大学鼓楼校区"


def test_activity_ignores_negative_one_location_sentinels():
    def handler(request):
        if request.url.path.endswith("getPPTActiveInfo"):
            return httpx.Response(200, json={"result": 1, "data": {
                "ifopenAddress": 0,
                "latitude": -1,
                "longitude": -1,
            }})
        return httpx.Response(200, json={"result": 1, "data": {"activeList": [
            {"id": "16", "otherId": 3, "nameOne": "手势签到", "status": 1, "startTime": 0},
        ]}})

    client = ChaoxingClient()
    client.authenticated = True
    client.uid = "1"
    client.client.close()
    client.client = httpx.Client(transport=httpx.MockTransport(handler))
    activities = client.activities("c", "cl")
    assert activities[0]["kind"] == "手势签到"
    assert activities[0]["detail"]["requires_location"] is False
    assert activities[0]["detail"]["location"] == {}


def test_parse_qr_payload_accepts_link_json_and_plain_enc():
    link = "https://mobilelearn.chaoxing.com/newsign/preSign?activeId=123&enc=abc%2Bdef"
    assert parse_qr_payload(link) == {"enc": "abc+def", "active_id": "123"}
    assert parse_qr_payload('{"url":"' + link + '"}') == {"enc": "abc+def", "active_id": "123"}
    assert parse_qr_payload("plain-enc") == {"enc": "plain-enc", "active_id": ""}


@pytest.mark.parametrize("other_id", [2, 3, 5])
def test_sign_submits_qr_code_or_gesture_together_with_location(monkeypatch, other_id):
    submitted = []
    checks = []
    gesture_steps = []

    def handler(request):
        if other_id == 3:
            if request.url.path.endswith("newsign/preSign") and request.url.host == "mobilelearn.chaoxing.com":
                raise AssertionError("gesture flow must use the data-xxt pre-sign endpoint")
            if request.url.path.endswith("newsign/preSign"):
                assert request.method == "POST"
                assert request.url.params["activePrimaryId"] == "123"
                assert b"ext=ext-token" in request.content
                gesture_steps.append("preSign")
                return httpx.Response(200, text="")
            if request.url.path.endswith("pptSign/analysis"):
                gesture_steps.append("analysis")
                return httpx.Response(200, text="code='+'abc123'")
        if request.url.path.endswith("/widget/weixin/sign/stuSignController/preSign"):
            if other_id == 3:
                gesture_steps.append("token")
            assert request.url.params["activeId"] == "123"
            assert request.url.params["puid"] == "1"
            return httpx.Response(200, text='<input id="signCode" value="platform-token">')
        if request.url.path.endswith("checkSignCode"):
            if other_id == 3:
                gesture_steps.append("check")
            checks.append(dict(request.url.params))
            return httpx.Response(200, json={"result": "1" if other_id == 3 else 1})
        if request.url.path.endswith("stuSignajax"):
            if other_id == 3:
                gesture_steps.append("submit")
            if request.method == "POST":
                params = {key: values[0] for key, values in parse_qs(request.content.decode()).items()}
            else:
                params = dict(request.url.params)
            submitted.append((request.method, params))
            return httpx.Response(200, text="success")
        return httpx.Response(200, text="")

    monkeypatch.setattr("app.chaoxing.get_settings", lambda: {
        "sign_name": "同学", "latitude": "-1", "longitude": "-1", "address": "",
    })
    client = ChaoxingClient()
    client.authenticated = True
    client.uid = "1"
    client.client.close()
    client.client = httpx.Client(transport=httpx.MockTransport(handler))
    activity = {
        "active_id": "123",
        "course_id": "course-1",
        "detail": {"other_id": other_id, "requires_location": True, "extContent": "ext-token"},
    }
    result = client.sign(
        activity,
        sign_code="123456" if other_id == 5 else "",
        enc="https://example.com/sign?activeId=123&enc=qr-enc" if other_id == 2 else "",
        latitude=32.06143,
        longitude=118.786007,
        address="南京大学鼓楼校区",
    )
    assert result == "签到成功"
    assert len(submitted) == 1
    method, params = submitted[0]
    assert json.loads(params["location"])["latitude"] == "32.06143"
    assert params["address"] == "南京大学鼓楼校区"
    if other_id == 2:
        assert method == "GET"
        assert params["enc"] == "qr-enc"
    elif other_id == 5:
        assert method == "GET"
        assert params["signCode"] == "123456"
        assert checks == [{"signCode": "123456", "activeId": "123"}]
    else:
        assert method == "POST"
        assert params["signCode"] == "platform-token"
        assert params["courseId"] == "course-1"
        assert len(params["deviceCode"]) == 32
        assert checks == [{"signCode": "platform-token", "activeId": "123"}]
        assert gesture_steps == ["preSign", "analysis", "token", "check", "submit"]
        assert json.loads(params["locationResult"])["latitude"] == 32.06143
        assert "code" not in params
        assert "enc" not in params


def test_gesture_sign_without_location_uses_platform_token_and_post(monkeypatch):
    submitted = []
    checked = []
    steps = []

    def handler(request):
        if request.url.path.endswith("newsign/preSign"):
            assert request.url.host == "data-xxt.aichaoxing.com"
            assert request.method == "POST"
            steps.append("preSign")
            return httpx.Response(200, text="")
        if request.url.path.endswith("pptSign/analysis"):
            steps.append("analysis")
            return httpx.Response(200, text="code='+'abc123'")
        if request.url.path.endswith("/widget/weixin/sign/stuSignController/preSign"):
            steps.append("token")
            return httpx.Response(200, text='<input id="signCode" value="platform-token">')
        if request.url.path.endswith("checkSignCode"):
            steps.append("check")
            checked.append(dict(request.url.params))
            return httpx.Response(200, json={"result": 1})
        if request.url.path.endswith("stuSignajax"):
            steps.append("submit")
            submitted.append({
                "method": request.method,
                "params": {key: values[0] for key, values in parse_qs(request.content.decode()).items()},
            })
            return httpx.Response(200, text="success")
        return httpx.Response(200, text="")

    monkeypatch.setattr("app.chaoxing.get_settings", lambda: {
        "sign_name": "同学", "latitude": "-1", "longitude": "-1", "address": "",
    })
    client = ChaoxingClient()
    client.authenticated = True
    client.uid = "1"
    client.client.close()
    client.client = httpx.Client(transport=httpx.MockTransport(handler))
    assert client.sign({"active_id": "123", "detail": {"other_id": 3}}) == "签到成功"
    assert checked == [{"signCode": "platform-token", "activeId": "123"}]
    assert steps == ["preSign", "analysis", "token", "check", "submit"]
    assert submitted[0]["method"] == "POST"
    assert submitted[0]["params"]["signCode"] == "platform-token"
    assert "location" not in submitted[0]["params"]


def test_gesture_sign_stops_when_platform_token_is_missing(monkeypatch):
    submitted = []

    def handler(request):
        if request.url.path.endswith("pptSign/analysis"):
            return httpx.Response(200, text="code='+'abc123'")
        if request.url.path.endswith("/widget/weixin/sign/stuSignController/preSign"):
            return httpx.Response(200, text='<input id="signCode" value="">')
        if request.url.path.endswith("stuSignajax"):
            submitted.append(request)
            return httpx.Response(200, text="success")
        return httpx.Response(200, text="")

    client = ChaoxingClient()
    client.authenticated = True
    client.uid = "1"
    client.client.close()
    client.client = httpx.Client(transport=httpx.MockTransport(handler))
    with pytest.raises(ChaoxingError, match="未获取到平台手势令牌"):
        client.sign({"active_id": "123", "detail": {"other_id": 3}})
    assert submitted == []


def test_gesture_sign_stops_when_analysis_code_is_missing(monkeypatch):
    submitted = []

    def handler(request):
        if request.url.path.endswith("pptSign/analysis"):
            return httpx.Response(200, text="")
        if request.url.path.endswith("stuSignajax"):
            submitted.append(request)
            return httpx.Response(200, text="success")
        return httpx.Response(200, text="")

    client = ChaoxingClient()
    client.authenticated = True
    client.uid = "1"
    client.client.close()
    client.client = httpx.Client(transport=httpx.MockTransport(handler))
    with pytest.raises(ChaoxingError, match="无法解析签到分析数据"):
        client.sign({"active_id": "123", "detail": {"other_id": 3}})
    assert submitted == []


def test_gesture_sign_stops_when_platform_check_fails(monkeypatch):
    submitted = []

    def handler(request):
        if request.url.path.endswith("pptSign/analysis"):
            return httpx.Response(200, text="code='+'abc123'")
        if request.url.path.endswith("/widget/weixin/sign/stuSignController/preSign"):
            return httpx.Response(200, text='<input id="signCode" value="platform-token">')
        if request.url.path.endswith("checkSignCode"):
            return httpx.Response(200, json={
                "result": 0,
                "errorMsg": "验证失败！还剩2次签到机会，累计错误5次后锁定签到1小时",
            })
        if request.url.path.endswith("stuSignajax"):
            submitted.append(request)
            return httpx.Response(200, text="success")
        return httpx.Response(200, text="")

    client = ChaoxingClient()
    client.authenticated = True
    client.uid = "1"
    client.client.close()
    client.client = httpx.Client(transport=httpx.MockTransport(handler))
    with pytest.raises(ChaoxingError, match="还剩2次签到机会"):
        client.sign({"active_id": "123", "detail": {"other_id": 3}})
    assert submitted == []


def test_location_sign_rejects_missing_coordinates(monkeypatch):
    monkeypatch.setattr("app.chaoxing.get_settings", lambda: {
        "sign_name": "同学", "latitude": "-1", "longitude": "-1", "address": "",
    })
    client = ChaoxingClient()
    client.authenticated = True
    client.uid = "1"
    client.client.close()
    client.client = httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(200, text="")))
    with pytest.raises(ChaoxingError, match="有效坐标"):
        client.sign({"active_id": "123", "detail": {"other_id": 4}})


def test_homework_html_parser_extracts_work_and_status():
    html = '''<ul><li><div class="tit"><a href="/work/selectWorkQuestion?workId=88&courseId=1&classId=2">第一章作业</a></div><span class="fr">待做 2天</span></li></ul>'''

    def handler(request):
        return httpx.Response(200, text=html)

    client = ChaoxingClient()
    client.authenticated = True
    client.uid = "1"
    client.client.close()
    client.client = httpx.Client(transport=httpx.MockTransport(handler))
    works = client.homework_list({"course_id": "1", "class_id": "2"})
    assert works[0]["work_id"] == "88"
    assert works[0]["status"] == "pending"
    assert works[0]["title"] == "第一章作业"


def test_homework_html_parser_reads_aria_label_and_data_url():
    html = '''<ul><li data="/mooc-ans/work/task?workId=90&amp;answerId=91" aria-label="实验2;未交"><span>剩余2天</span></li><li data="/mooc-ans/work/task?workId=92" aria-label="实验1；已提交"><span>待批阅</span></li></ul>'''

    def handler(request):
        return httpx.Response(200, text=html)

    client = ChaoxingClient()
    client.authenticated = True
    client.uid = "1"
    client.client.close()
    client.client = httpx.Client(transport=httpx.MockTransport(handler))
    works = client.homework_list({"course_id": "1", "class_id": "2"})
    assert works[0]["work_id"] == "90"
    assert works[0]["title"] == "实验2"
    assert works[0]["status"] == "pending"
    assert works[0]["deadline"] == "剩余2天"
    assert works[1]["work_id"] == "92"
    assert works[1]["status"] == "submitted"


def test_quiz_list_normalizes_status_and_links():
    payload = {"code": 1, "data": [
        {"examId": 88, "title": "第一章小测", "answerStatus": 0, "endTime": "今天 18:00", "phoneEnterUrl": "https://example.com/exam/88"},
        {"id": 89, "name": "已结束小测", "answerStatus": 3, "score": 95},
    ]}

    def handler(request):
        return httpx.Response(200, json=payload)

    client = ChaoxingClient()
    client.authenticated = True
    client.uid = "1"
    client.client.close()
    client.client = httpx.Client(transport=httpx.MockTransport(handler))
    quizzes = client.quizzes({"course_id": "1", "class_id": "2"})
    assert quizzes[0]["quiz_id"] == "88"
    assert quizzes[0]["status"] == "pending"
    assert quizzes[0]["url"].endswith("/88")
    assert quizzes[1]["status"] == "submitted"


def test_quiz_list_allows_course_without_exam_feature():
    def handler(request):
        return httpx.Response(200, json={"code": 0, "message": "课程不存在"})

    client = ChaoxingClient()
    client.authenticated = True
    client.uid = "1"
    client.client.close()
    client.client = httpx.Client(transport=httpx.MockTransport(handler))
    assert client.quizzes({"course_id": "1", "class_id": "2"}) == []


def test_quiz_status_recognizes_platform_completion_flags():
    from app.chaoxing import _quiz_is_submitted

    assert _quiz_is_submitted({"answerStatus": 3}) is True
    assert _quiz_is_submitted({"answerStatus": "已提交"}) is True
    assert _quiz_is_submitted({"isSubmitted": 1}) is True
    assert _quiz_is_submitted({"answerStatus": 0}) is False


def test_service_quiz_status_preserves_local_submission():
    assert AutomationService._quiz_submitted({"submitted_to_platform": True}, "pending") is True
    assert AutomationService._quiz_submitted({}, "submitted") is True
    assert AutomationService._quiz_submitted({"if_signed": 1}) is True
    assert AutomationService._quiz_submitted({"if_signed": 0}) is False


def test_quiz_detail_parses_practice_question_list():
    html = '''<div class="top-box"><div class="question-list"><div class="topic-title">1. 随堂练习题</div><div class="topic-options">A. 甲 B. 乙</div></div><div class="question-list"><div class="topic-title">2. 第二题</div></div></div>'''

    def handler(request):
        return httpx.Response(200, text=html)

    client = ChaoxingClient()
    client.authenticated = True
    client.uid = "1"
    client.client.close()
    client.client = httpx.Client(transport=httpx.MockTransport(handler))
    detail = client.quiz_detail({"url": "https://example.com/practice/1"})
    assert len(detail["questions"]) == 2
    assert detail["kind"] == "随堂练习"
    assert "随堂练习题" in detail["questions"][0]
    assert "第二题" in detail["questions"][1]


def test_service_scan_respects_rate_limit_cooldown():
    service = AutomationService()
    service._cooldown_until = time.time() + 300
    result = service.scan_once()
    assert result["new_signs"] == 0
    assert "暂时停止扫描" in result["errors"][0]


def test_vault_round_trip_uses_local_files(tmp_path, monkeypatch):
    import app.vault as vault

    monkeypatch.setattr(vault, "DATA_DIR", tmp_path)
    monkeypatch.setattr(vault, "_CREDENTIALS", tmp_path / "credentials.enc")
    monkeypatch.setattr(vault, "_KEY", tmp_path / ".vault-key")
    vault.save_credentials("user", "secret")
    assert vault.load_credentials() == ("user", "secret")
    assert b"secret" not in (tmp_path / "credentials.enc").read_bytes()
    vault.delete_credentials()
    assert vault.load_credentials() is None
