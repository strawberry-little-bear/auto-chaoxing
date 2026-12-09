import html
import json
import math
import re
import time
import uuid
from datetime import datetime
from typing import Any
from urllib.parse import parse_qs, quote, urlencode, urljoin, urlparse

import httpx
from bs4 import BeautifulSoup
from Crypto.Cipher import DES
from Crypto.Util.Padding import pad

from .database import get_settings, log


class ChaoxingError(RuntimeError):
    pass


class LoginError(ChaoxingError):
    pass


SIGN_TYPES = {0: "普通签到", 2: "二维码签到", 3: "手势签到", 4: "位置签到", 5: "签到码签到"}

PRACTICE_KEYWORDS = ("随堂练习", "课堂练习", "章节练习", "随堂测验", "课堂测验", "练习")
QUIZ_KEYWORDS = ("课堂小测", "小测", "测验")
QUIZ_FIELD_NAMES = ("activeType", "activityType", "taskType", "contentType", "type", "module", "sourceType")
QUIZ_TYPE_LABELS = {
    0: "单选题", 1: "多选题", 2: "填空题", 3: "判断题", 4: "简答题", 5: "名词解释题",
    6: "论述题", 7: "计算题", 9: "录音题", 10: "信息题", 16: "判断题", 18: "口语题",
}
HOMEWORK_TYPE_LABELS = {
    0: "单选题", 1: "多选题", 2: "填空题", 3: "判断题", 4: "简答题", 5: "名词解释题",
    6: "论述题", 7: "计算题", 9: "录音题", 10: "信息题", 16: "判断题", 18: "口语题",
}


def _as_int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _quiz_is_submitted(item: dict) -> bool:
    """Normalize the several completion flags used by the quiz list APIs."""
    for key in ("isSubmitted", "is_submit", "submitted", "hasAnswered"):
        value = item.get(key)
        if value is True or str(value).strip().lower() in {"1", "true", "yes", "已提交", "已完成"}:
            return True
    for key in ("answerStatus", "answer_status", "submitStatus", "submit_status", "status", "answerState"):
        value = item.get(key)
        if isinstance(value, str) and any(token in value.lower() for token in ("已提交", "已完成", "已答题", "submitted", "completed")):
            return True
        if key == "answerStatus" and str(value).strip() in {"3", "4"}:
            return True
    return False


def _timestamp(value: Any) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0
    return number / 1000 if number > 10_000_000_000 else number


def _activity_title(item: dict) -> str:
    for key in ("nameOne", "name", "title", "activityName"):
        value = str(item.get(key) or "").strip()
        if value:
            return value
    return "课堂活动"


def _activity_kind(item: dict, title: str, other_id: int | None) -> str | None:
    if other_id in SIGN_TYPES:
        return sign_kind_label(other_id)

    # 课堂小测的活动列表记录在不同版本接口中没有统一的 otherId；
    # 有些版本只返回标题或 activityType/taskType 等类型字段。
    searchable = " ".join(
        str(item.get(key) or "") for key in ("nameOne", "nameTwo", "nameThree", "nameFour", *QUIZ_FIELD_NAMES, "description", "remark")
    ).lower()
    if any(keyword in searchable for keyword in (*PRACTICE_KEYWORDS, *QUIZ_KEYWORDS)) or any(
        keyword in searchable for keyword in ("quiz", "exam", "test", "practice")
    ):
        return "随堂练习" if any(keyword in searchable for keyword in PRACTICE_KEYWORDS) else "课堂小测"

    # 学习通新活动记录会把课堂小测作为 unknown activity 返回：
    # otherId 为空、存在课堂活动类型字段、且活动仍处于开放状态。
    # 没有类型线索时保留为 None，避免把抢答、选人等活动误收为小测。
    if other_id is None and any(str(item.get(key) or "").strip() for key in QUIZ_FIELD_NAMES):
        return "课堂小测"
    return None


def _quiz_type_label(value: Any) -> str:
    try:
        return QUIZ_TYPE_LABELS.get(int(value), "其他题型")
    except (TypeError, ValueError):
        return "其他题型"


def encrypt_password(password: str) -> str:
    cipher = DES.new(b"u2oh6Vu^", DES.MODE_ECB)
    return cipher.encrypt(pad(password.encode("utf-8"), 8)).hex().upper()


def text(response: httpx.Response) -> str:
    # Chaoxing HTML responses often omit a charset and httpx then assumes Latin-1.
    if response.encoding and response.encoding.lower() not in ("iso-8859-1", "latin-1", "ascii"):
        return response.text
    try:
        response.content.decode("utf-8")
        response.encoding = "utf-8"
    except UnicodeDecodeError:
        response.encoding = response.encoding or "utf-8"
    return response.text


def _visible_rich_text(value: Any) -> str:
    soup = BeautifulSoup(str(value or ""), "html.parser")
    for image in soup.select("img"):
        formula = ""
        if "ans-formula-moudle" in image.get("class", []):
            try:
                formula_data = json.loads(str(image.get("data") or "{}"))
            except (TypeError, ValueError, json.JSONDecodeError):
                formula_data = {}
            formula = str(formula_data.get("formula") or "").strip()
        replacement = formula or str(image.get("alt") or image.get("title") or "").strip()
        if replacement:
            image.replace_with(replacement)
        else:
            image.decompose()
    return soup.get_text(" ", strip=True)


def as_json(response: httpx.Response) -> Any:
    try:
        return response.json()
    except ValueError as exc:
        raise ChaoxingError(f"学习通返回了非 JSON 内容（HTTP {response.status_code}）") from exc


def _flag(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    return str(value or "").strip().lower() in {"1", "true", "yes", "y", "on"}


def parse_qr_payload(value: str) -> dict[str, str]:
    raw = str(value or "").strip()
    if not raw:
        return {"enc": "", "active_id": ""}
    if raw.startswith("{"):
        try:
            payload = json.loads(raw)
        except ValueError as exc:
            raise ChaoxingError("二维码内容不是有效的 JSON") from exc
        raw = str(payload.get("url") or payload.get("link") or payload.get("qrUrl") or payload.get("enc") or "").strip()
    match = re.search(r"https?://[^\s\"'<>]+", raw)
    candidate = match.group(0) if match else raw
    if "enc=" in candidate or "activeId=" in candidate or candidate.startswith("id="):
        query_text = candidate.split("?", 1)[1] if "?" in candidate else candidate
        query_text = query_text.split("#", 1)[0]
        query = parse_qs(query_text)
        return {
            "enc": (query.get("enc") or [""])[0],
            "active_id": (query.get("activeId") or query.get("id") or [""])[0],
        }
    return {"enc": candidate, "active_id": ""}


def _coordinate_present(value: Any) -> bool:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return False
    return math.isfinite(number) and number != -1


def _location_metadata(item: dict, title: str) -> tuple[bool, dict]:
    location: dict[str, Any] = {}
    for key in ("latitude", "lat", "longitude", "lng", "lon", "address", "location", "locationName", "locationText", "range", "signRange", "locationRange"):
        value = item.get(key)
        if value in (None, ""):
            continue
        if key in ("latitude", "lat", "longitude", "lng", "lon") and not _coordinate_present(value):
            continue
        location[key] = value
    location_text = " ".join(str(item.get(key) or "") for key in ("nameOne", "nameTwo", "nameFour", "description", "remark", "locationText"))
    requires_location = (
        any(_flag(item.get(key)) for key in ("ifLocation", "isLocation", "locationSign", "needLocation", "hasLocation", "locationRequired", "ifopenAddress"))
        or any(_coordinate_present(item.get(key)) for key in ("latitude", "lat", "longitude", "lng", "lon"))
        or any(item.get(key) not in (None, "") for key in ("signRange", "locationName", "locationText", "locationRange"))
        or "位置" in title
        or "定位" in location_text
    )
    return requires_location, location


def sign_kind_label(other_id: int, requires_location: bool = False) -> str:
    label = SIGN_TYPES.get(other_id, "签到")
    if requires_location and other_id == 2:
        return "二维码签到＋位置"
    if requires_location and other_id == 3:
        return "手势签到＋位置"
    if requires_location and other_id == 5:
        return "签到码＋位置"
    return label


class ChaoxingClient:
    def __init__(self) -> None:
        self.client = self._new_client()
        self.username = ""
        self.name = ""
        self.uid = ""
        self.fid = "-1"
        self.cpi = ""
        self.device_code = uuid.uuid4().hex
        self.authenticated = False

    def _new_client(self) -> httpx.Client:
        return httpx.Client(
            timeout=25,
            follow_redirects=True,
            headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
                "Accept": "text/html,application/json,application/xhtml+xml,*/*;q=0.8",
            },
        )

    @property
    def cookies(self) -> dict[str, str]:
        return {cookie.name: cookie.value for cookie in self.client.cookies.jar}

    def _request(self, method: str, url: str, **kwargs) -> httpx.Response:
        for attempt in range(2):
            try:
                response = self.client.request(method, url, **kwargs)
                response.raise_for_status()
                return response
            except httpx.HTTPStatusError as exc:
                endpoint = url.split("?", 1)[0]
                raise ChaoxingError(
                    f"学习通接口返回 HTTP {exc.response.status_code}：{method.upper()} {endpoint}"
                ) from exc
            except httpx.ConnectError as exc:
                if attempt == 1:
                    raise ChaoxingError(f"无法连接学习通：{type(exc).__name__}") from exc
                cookies = self.cookies
                self.client.close()
                self.client = self._new_client()
                for name, value in cookies.items():
                    self.client.cookies.set(name, value)
            except httpx.HTTPError as exc:
                raise ChaoxingError(f"无法连接学习通：{type(exc).__name__}") from exc
        raise ChaoxingError("无法连接学习通")

    def login(self, username: str, password: str) -> dict:
        refer = quote("https://mobile.chaoxing.com/", safe="")
        response = self._request(
            "POST",
            "https://passport2.chaoxing.com/fanyalogin",
            data={
                "uname": username,
                "password": encrypt_password(password),
                "fid": "-1",
                "t": "true",
                "refer": refer,
                "forbidotherlogin": "0",
                "validate": "",
                "doublePassLogin": "false",
            },
            headers={"X-Requested-With": "XMLHttpRequest", "Referer": "https://passport2.chaoxing.com/"},
        )
        body = text(response)
        try:
            payload = json.loads(body)
        except ValueError:
            payload = {}
        if payload:
            if payload.get("result") is False or payload.get("status") is False:
                raise LoginError("登录失败：账号或密码错误，或平台要求额外验证")
            if payload.get("result") is not True and payload.get("status") is not True:
                raise LoginError("登录失败：学习通未返回登录成功状态")
        elif not self.client.cookies.get("_uid") and '"result":true' not in body.replace(" ", ""):
            raise LoginError("登录失败：账号或密码错误，或平台要求额外验证")
        self.username = username
        self.uid = self.client.cookies.get("_uid", "")
        self.fid = self.client.cookies.get("fid", "-1")
        self.authenticated = bool(self.uid)
        self.name = payload.get("name") or payload.get("nickname") or ""
        if not self.name:
            match = re.search(r'<span[^>]*class=["\']nm["\'][^>]*>\s*([^<]+?)\s*<', body)
            self.name = html.unescape(match.group(1)).strip() if match else username
        log("INFO", "学习通登录成功")
        return {"username": username, "name": self.name, "uid": self.uid, "fid": self.fid, "authenticated": True}

    def ensure_login(self) -> None:
        if self.authenticated and self.uid:
            return
        from .vault import load_credentials

        credentials = load_credentials()
        if not credentials:
            raise LoginError("尚未保存学习通账号")
        self.login(*credentials)

    def courses(self) -> list[dict]:
        self.ensure_login()
        response = self._request("GET", "https://mooc1-api.chaoxing.com/mycourse/backclazzdata?rss=1")
        payload = as_json(response)
        if isinstance(payload, dict) and payload.get("result") is False:
            raise LoginError("登录状态已失效，请重新保存账号")
        channel_list = payload.get("channelList", []) if isinstance(payload, dict) else []
        courses = []
        seen = set()
        for channel in channel_list:
            content = channel.get("content") or {}
            class_id = str(content.get("id", ""))
            cpi = str(channel.get("cpi", ""))
            if cpi and not self.cpi:
                self.cpi = cpi
            for course in content.get("course", {}).get("data", []):
                course_id = str(course.get("id", ""))
                key = (course_id, class_id)
                if not course_id or not class_id or key in seen:
                    continue
                seen.add(key)
                courses.append({
                    "course_id": course_id,
                    "class_id": class_id,
                    "name": str(course.get("name", "未命名课程")),
                    "teacher": str(course.get("teacherName") or content.get("teacherName") or ""),
                    "cpi": cpi,
                })
        return courses

    def active_info(self, active_id: str) -> dict:
        self.ensure_login()
        response = self._request(
            "GET",
            "https://mobilelearn.chaoxing.com/v2/apis/active/getPPTActiveInfo",
            params={"activeId": active_id},
        )
        payload = as_json(response)
        data = payload.get("data") if isinstance(payload, dict) else None
        return data if isinstance(data, dict) else {}

    def manual_sign_status(self, activity: dict) -> str:
        """Read the official sign page without submitting another sign request."""
        self.ensure_login()
        response = self._request(
            "GET",
            "https://mobilelearn.chaoxing.com/newsign/preSign",
            params={
                "courseId": activity.get("course_id", ""),
                "classId": activity.get("class_id", ""),
                "activePrimaryId": activity["active_id"],
                "general": "1",
                "sys": "1",
                "ls": "1",
                "appType": "15",
                "ut": "s",
            },
        )
        soup = BeautifulSoup(text(response), "html.parser")
        for node in soup(["script", "style"]):
            node.decompose()
        visible = soup.get_text(" ", strip=True)
        status_node = soup.select_one("#statuscontent")
        address_node = soup.select_one("#address")
        if "签到成功" in visible or (status_node and address_node):
            return "success"
        if "已过教师设置的截止时间" in visible:
            return "expired"
        return "unknown"

    def gesture_token(self, active_id: str) -> str:
        self.ensure_login()
        response = self._request(
            "GET",
            "https://mobilewx.chaoxing.com/widget/weixin/sign/stuSignController/preSign",
            params={"activeId": active_id, "puid": self.uid},
            headers={"Referer": "https://mobilewx.chaoxing.com/"},
        )
        soup = BeautifulSoup(text(response), "html.parser")
        node = soup.select_one("#signCode")
        token = str(node.get("value") or "").strip() if node else ""
        if not token:
            match = re.search(r'id=["\']signCode["\'][^>]*value=["\']([^"\']+)', text(response))
            token = match.group(1).strip() if match else ""
        if not token:
            raise ChaoxingError("未获取到平台手势令牌，活动可能已结束、尚未开放或账号已被锁定")
        return token

    def _gesture_pre_sign(self, activity: dict) -> None:
        active_id = activity["active_id"]
        params = {
            "courseId": activity.get("course_id", ""),
            "classId": activity.get("class_id", ""),
            "activePrimaryId": active_id,
            "general": "1",
            "sys": "1",
            "ls": "1",
            "appType": "15",
            "tid": "",
            "uid": self.uid,
            "ut": "s",
        }
        self._request(
            "GET",
            "https://mobilelearn.chaoxing.com/newsign/preSign",
            params=params,
            headers={
                "X-Requested-With": "XMLHttpRequest",
                "Referer": "https://mobilelearn.chaoxing.com/",
            },
        )
        analysis = self._request(
            "GET",
            "https://mobilelearn.chaoxing.com/pptSign/analysis",
            params={"vs": "1", "DB_STRATEGY": "RANDOM", "aid": active_id},
        )
        code_match = re.search(r"code='\+'([a-f0-9]+)'", text(analysis), re.IGNORECASE)
        if not code_match:
            raise ChaoxingError("无法解析签到分析数据，请稍后重试")
        self._request(
            "GET",
            "https://mobilelearn.chaoxing.com/pptSign/analysis2",
            params={"DB_STRATEGY": "RANDOM", "code": code_match.group(1)},
        )

    def activities(self, course_id: str, class_id: str) -> list[dict]:
        self.ensure_login()
        response = self._request(
            "GET",
            "https://mobilelearn.chaoxing.com/v2/apis/active/student/activelist",
            params={"fid": "0", "courseId": course_id, "classId": class_id, "_": int(time.time() * 1000)},
        )
        payload = as_json(response)
        if isinstance(payload, dict) and payload.get("result") not in (None, 1, "1", True):
            message = str(payload.get("errorMsg") or payload.get("msg") or "活动列表读取失败")
            raise ChaoxingError(message)
        data = payload.get("data", payload) if isinstance(payload, dict) else {}
        items = data.get("activeList", []) if isinstance(data, dict) else []
        result = []
        for item in items:
            if item.get("status") != 1:
                continue
            other_id = _as_int(item.get("otherId"))
            active_id = str(item.get("id") or item.get("activeId") or "")
            if not active_id:
                continue
            title = _activity_title(item)
            kind = _activity_kind(item, title, other_id)
            if kind is None:
                continue
            if kind in ("课堂小测", "随堂练习"):
                requires_location = False
                location: dict[str, Any] = {}
                metadata = item
            else:
                metadata = item
                try:
                    metadata = {**item, **self.active_info(active_id)}
                except ChaoxingError:
                    pass
                requires_location, location = _location_metadata(metadata, title)
                kind = sign_kind_label(other_id, requires_location)
            started_at = _timestamp(item.get("startTime"))
            end_at = _timestamp(item.get("endTime"))
            # 有些课堂小测可以开放一天以上。开始时间超过两小时不代表已结束，
            # 只有明确超过截止时间才丢弃；没有截止时间时才使用两小时兜底。
            if end_at and time.time() > end_at:
                continue
            if not end_at and started_at and time.time() - started_at > 7200:
                continue
            result.append({
                "active_id": active_id,
                "course_id": course_id,
                "class_id": class_id,
                "title": title,
                "kind": kind,
                "status": item.get("status"),
                "start_time": item.get("startTime"),
                "detail": {
                    "other_id": other_id,
                        "activity_type": {key: item.get(key) for key in QUIZ_FIELD_NAMES if item.get(key) not in (None, "")},
                    "url": metadata.get("url") or "",
                    "if_signed": item.get("isSigned") or 0,
                    "end_time": metadata.get("endTime") or item.get("endTime") or "",
                    "requires_location": requires_location,
                    "location": location,
                    "requires_captcha": _flag(metadata.get("ifNeedVCode")) or _flag(metadata.get("showVCode")),
                    "requires_face": _flag(metadata.get("openCheckFaceFlag")),
                    "blocks_automation": _flag(metadata.get("openPreventCheatFlag")),
                    "extContent": metadata.get("extContent") or metadata.get("ext") or item.get("extContent") or item.get("ext") or "",
                    "sign_mode": "quiz" if kind == "课堂小测" else "practice" if kind == "随堂练习" else ("qr" if other_id == 2 else "code" if other_id == 5 else "location" if other_id == 4 else "gesture" if other_id == 3 else "normal"),
                },
            })
        return result

    def _sign_common(self, activity: dict) -> dict:
        settings = get_settings()
        return {
            "activeId": activity["active_id"],
            "uid": self.uid,
            "clientip": "",
            "appType": "15",
            "fid": self.fid if self.fid != "-1" else "0",
            "name": settings.get("sign_name") or self.name,
            "latitude": str(settings.get("latitude", "-1")),
            "longitude": str(settings.get("longitude", "-1")),
            "address": settings.get("address", ""),
            "ifTiJiao": "1",
        }

    def _face_credentials(self, activity: dict) -> dict[str, str]:
        """获取人脸签到凭据（currentFaceId/faceEnc/faceCode）。

        参考 ChaoxingSignFaker 的做法：用学习通 App 身份换取设备签名，
        再拿账号里已存的人脸照片 ID 调 check-face-result 换回 faceEnc。
        """
        from .face import AppSession

        active_id = str(activity["active_id"])
        referer = (
            "https://mobilelearn.chaoxing.com/newsign/preSign"
            f"?courseId={quote(str(activity.get('course_id') or ''), safe='')}"
            f"&classId={quote(str(activity.get('class_id') or ''), safe='')}"
            f"&activePrimaryId={quote(active_id, safe='')}&general=1&sys=1&ls=1&appType=15"
        )
        session = AppSession(self.username, self._password_for_face())
        try:
            if not session.logged_in:
                session.login()
            session.fetch_client_id()
            object_id = session.profile_face_id()
            face_enc, face_code = session.check_face_result(object_id, active_id, referer)
        finally:
            session.close()
        return {
            "currentFaceId": object_id,
            "faceEnc": face_enc,
            "faceCode": face_code,
            "ifCFP": "0",
            "faceFailConfirmed": "0",
        }

    def _password_for_face(self) -> str:
        from .vault import load_credentials

        credentials = load_credentials()
        if not credentials:
            raise ChaoxingError("尚未保存学习通账号，无法完成人脸签到")
        if credentials[0] != self.username and self.username:
            # App 会话必须使用当前登录账号的口令，否则换取的凭据无效。
            raise ChaoxingError("保存的账号与当前登录账号不一致，请重新保存账号")
        return credentials[1]

    def sign(
        self,
        activity: dict,
        sign_code: str = "",
        enc: str = "",
        use_location: bool = False,
        latitude: float | None = None,
        longitude: float | None = None,
        address: str | None = None,
    ) -> str:
        self.ensure_login()
        active_id = activity["active_id"]
        detail = activity.get("detail", {})
        other_id = detail.get("other_id", 0)
        if other_id in (2, 3, 4, 5):
            try:
                fresh_info = self.active_info(active_id)
                requires_location, location = _location_metadata(fresh_info, str(activity.get("title") or ""))
                detail = {**detail, "requires_location": requires_location, "location": location}
            except ChaoxingError:
                pass
        qr_payload = parse_qr_payload(enc) if other_id == 2 else {"enc": "", "active_id": ""}
        if other_id == 2:
            enc = qr_payload["enc"]
            if not enc:
                raise ChaoxingError("二维码签到需要提供二维码链接或 enc 参数")
            if qr_payload["active_id"] and str(qr_payload["active_id"]) != str(active_id):
                raise ChaoxingError("二维码对应的活动与当前签到不一致，请重新识别")
        sign_code = str(sign_code or "").strip()
        if other_id == 3:
            self._gesture_pre_sign(activity)
        else:
            try:
                pre_sign_params: dict[str, Any] = {"id": active_id}
                if other_id == 2 and enc:
                    pre_sign_params["enc"] = enc
                self._request("GET", "https://mobilelearn.chaoxing.com/newsign/preSign", params=pre_sign_params)
            except ChaoxingError:
                # Some accounts receive a 500 from preSign while the sign flow remains available.
                pass
            analysis = self._request(
                "GET",
                "https://mobilelearn.chaoxing.com/pptSign/analysis",
                params={"vs": "1", "DB_STRATEGY": "RANDOM", "aid": active_id},
            )
            code_match = re.search(r"code='\+'([^']+)", text(analysis)) or re.search(r'"code"\s*:\s*"([^"]+)"', text(analysis))
            if code_match:
                self._request("GET", "https://mobilelearn.chaoxing.com/pptSign/analysis2", params={"DB_STRATEGY": "RANDOM", "code": code_match.group(1)})
                time.sleep(0.5)
        captcha_referer = (
            "https://mobilelearn.chaoxing.com/newsign/preSign"
            f"?courseId={quote(str(activity.get('course_id') or ''), safe='')}"
            f"&classId={quote(str(activity.get('class_id') or ''), safe='')}"
            f"&activePrimaryId={quote(str(active_id), safe='')}&general=1&sys=1&ls=1&appType=15"
        )
        captcha_tried = False
        params = self._sign_common(activity)
        if other_id in (3, 5):
            credential = sign_code
            if not credential:
                raise ChaoxingError("手势签到需要填写手势轨迹编码，请在签到窗口中输入后重试" if other_id == 3 else "该签到需要签到码，请在活动详情中填写后重试")
            check = self._request(
                "GET",
                "https://mobilelearn.chaoxing.com/widget/sign/pcStuSignController/checkSignCode",
                params={"signCode": credential, "activeId": active_id},
            )
            check_payload = as_json(check)
            if not _flag(check_payload.get("result")):
                message = str(check_payload.get("errorMsg") or check_payload.get("msg") or "")
                if message:
                    raise ChaoxingError(message)
                raise ChaoxingError("手势令牌校验失败" if other_id == 3 else "签到码校验失败")
            params["signCode"] = credential
            params["courseId"] = activity.get("course_id", "")
            if other_id == 3:
                params["deviceCode"] = self.device_code
        elif other_id == 2:
            params["enc"] = enc

        include_location = other_id == 4 or bool(detail.get("requires_location")) or bool(use_location)
        face_credentials: dict[str, str] | None = None
        # 只有平台明确要求人脸校验时才去换凭据。本项目的 other_id=0 是普通签到，
        # 不是拍照签到，不能据此触发人脸流程。
        if detail.get("requires_face"):
            face_credentials = self._face_credentials(activity)
        if face_credentials:
            params.update(face_credentials)
        if include_location:
            settings = get_settings()
            location = detail.get("location") or {}

            def pick(override: Any, *fallbacks: Any) -> Any:
                if override is not None:
                    return override
                for fallback in fallbacks:
                    if fallback not in (None, ""):
                        return fallback
                return ""

            lat_value = pick(latitude, location.get("latitude"), location.get("lat"), settings.get("latitude", -1))
            lon_value = pick(longitude, location.get("longitude"), location.get("lng"), location.get("lon"), settings.get("longitude", -1))
            address_value = str(pick(address, location.get("address"), location.get("location"), location.get("locationName"), settings.get("address", ""))).strip()
            try:
                lat = float(lat_value)
                lon = float(lon_value)
            except (TypeError, ValueError) as exc:
                raise ChaoxingError("位置签到需要有效的纬度和经度") from exc
            if not math.isfinite(lat) or not math.isfinite(lon) or lat == -1 or lon == -1 or not (-90 <= lat <= 90 and -180 <= lon <= 180):
                raise ChaoxingError("位置签到需要先在偏好设置或签到窗口中填写有效坐标")
            if not address_value:
                raise ChaoxingError("位置签到需要填写签到地址")
            params["latitude"] = str(lat)
            params["longitude"] = str(lon)
            params["address"] = address_value
            params["location"] = json.dumps({
                "result": 1, "address": address_value, "latitude": str(lat),
                "longitude": str(lon), "altitude": 0,
            }, ensure_ascii=False)
            if other_id == 3:
                params["locationResult"] = json.dumps({
                    "result": 1, "latitude": lat, "longitude": lon,
                    "address": address_value,
                    "mockData": json.dumps({"strategy": 0, "probability": -1}),
                }, ensure_ascii=False)

        if other_id == 3:
            response = self._request(
                "POST",
                "https://mobilelearn.chaoxing.com/pptSign/stuSignajax",
                data=params,
                headers={
                    "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
                    "X-Requested-With": "XMLHttpRequest",
                    "Referer": f"https://mobilelearn.chaoxing.com/newsign/preSign?id={active_id}",
                },
            )
        else:
            response = self._request("GET", "https://mobilelearn.chaoxing.com/pptSign/stuSignajax", params=params)
        result = text(response).strip()
        if result == "validate":
            # 学习通要求滑块校验：解出 validate 后带上重试一次。
            from .captcha import CaptchaError, CaptchaSolver

            if not captcha_tried:
                captcha_tried = True
                solver = CaptchaSolver(self.client, captcha_referer)
                validate_token = solver.solve()
                params["validate"] = validate_token
                if other_id == 3:
                    response = self._request(
                        "POST",
                        "https://mobilelearn.chaoxing.com/pptSign/stuSignajax",
                        data=params,
                        headers={
                            "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
                            "X-Requested-With": "XMLHttpRequest",
                            "Referer": f"https://mobilelearn.chaoxing.com/newsign/preSign?id={active_id}",
                        },
                    )
                else:
                    response = self._request("GET", "https://mobilelearn.chaoxing.com/pptSign/stuSignajax", params=params)
                result = text(response).strip()
            else:
                raise ChaoxingError("滑块验证未通过，请重试或改用人工验证")
        if result in {"success", "success2"}:
            return "签到成功"
        if result != "success":
            if "已经" in result or "已签到" in result:
                return "已经签到，无需重复提交"
            if result.startswith("checkFace_"):
                # 学习通要求先走一次人脸校验流程，用返回的 enc2 令牌重试一次。
                token = result.removeprefix("checkFace_").strip()
                if token and face_credentials is not None and "enc2" not in params:
                    params = {key: value for key, value in params.items() if key not in ("faceEnc", "faceCode")}
                    params["enc2"] = token
                    if other_id == 3:
                        retry = self._request(
                            "POST",
                            "https://mobilelearn.chaoxing.com/pptSign/stuSignajax",
                            data=params,
                            headers={
                                "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
                                "X-Requested-With": "XMLHttpRequest",
                                "Referer": f"https://mobilelearn.chaoxing.com/newsign/preSign?id={active_id}",
                            },
                        )
                    else:
                        retry = self._request("GET", "https://mobilelearn.chaoxing.com/pptSign/stuSignajax", params=params)
                    retry_result = text(retry).strip()
                    if retry_result in {"success", "success2"}:
                        return "签到成功"
                    if "已经" in retry_result or "已签到" in retry_result:
                        return "已经签到，无需重复提交"
                    result = retry_result
            if result.startswith("faceFail_"):
                code = result.removeprefix("faceFail_").strip()
                reason = "活体检测失败" if code == "2" else "未通过人脸校验"
                raise ChaoxingError(f"人脸签到未通过：{reason}")
            if result.startswith("[face]"):
                raise ChaoxingError(f"人脸签到未通过：{result.removeprefix('[face]')[:100]}")
            if "环境异常" in result:
                raise ChaoxingError(
                    "学习通判定签到环境异常：该活动开启了防作弊或滑块验证，"
                    "平台要求使用学习通客户端真实设备指纹提交，网页端无法通过。"
                    "请打开人工验证窗口，在官方页面完成滑块后签到"
                )
            if "签到码" in result or "90002" in result:
                raise ChaoxingError("签到码无效或已过期")
            raise ChaoxingError(f"签到提交失败：{result[:100] or '未知返回'}")
        return "签到成功"

    def homework_list(self, course: dict) -> list[dict]:
        self.ensure_login()
        response = self._request(
            "GET",
            "https://mooc1-api.chaoxing.com/work/task-list",
            params={"courseId": course["course_id"], "classId": course["class_id"], "cpi": course.get("cpi") or self.cpi},
        )
        soup = BeautifulSoup(text(response), "html.parser")
        works = []
        seen = set()
        for item in soup.select("li"):
            anchor = item.select_one("a[href*='workId'], a[href*='selectWorkQuestion'], div.tit a")
            raw_url = str(anchor.get("href") if anchor else item.get("data") or item.get("data-url") or "").strip()
            href = urljoin("https://mooc1.chaoxing.com/", raw_url) if raw_url else ""
            query = parse_qs(urlparse(href).query) if href else {}
            work_id = (query.get("workId") or query.get("taskrefId") or query.get("id") or [""])[0]
            work_id = str(
                work_id or item.get("data1") or item.get("data-work-id") or item.get("data-workid")
                or item.get("data-id") or ""
            ).strip()
            if not href and work_id:
                href = (
                    "https://mooc1.chaoxing.com/work/selectWorkQuestion"
                    f"?workId={quote(work_id)}&courseId={quote(str(course['course_id']))}"
                    f"&classId={quote(str(course['class_id']))}"
                )
            if not work_id or work_id in seen:
                continue
            seen.add(work_id)
            aria_label = str(item.get("aria-label") or "").strip()
            label_title, _, label_status = aria_label.partition(";")
            if not label_status:
                label_title, _, label_status = aria_label.partition("；")
            title_node = item.select_one("div[role='text'] p, div.tit, .work-title, a")
            title = label_title.strip() or (title_node.get_text(" ", strip=True) if title_node else (anchor.get_text(" ", strip=True) if anchor else ""))
            status_node = item.select_one("div[role='text'] span, span.fr, .status")
            status_text = label_status.strip() or (status_node.get_text(" ", strip=True) if status_node else "")
            item_text = item.get_text(" ", strip=True)
            remaining = re.search(r"(?:剩余|截止|截止时间)[^；;]{0,40}", item_text)
            status = "submitted" if any(word in status_text for word in ("已完成", "已提交", "待批阅", "已交")) else "pending"
            works.append({
                "work_id": str(work_id), "course_id": course["course_id"], "class_id": course["class_id"],
                "title": title or "未命名作业", "status": status,
                "deadline": remaining.group(0).strip() if remaining else status_text,
                "url": href,
                "detail": {"source_text": item_text[:1000], "aria_label": aria_label, "source": "work/task-list"},
            })
        return works

    def quizzes(self, course: dict) -> list[dict]:
        self.ensure_login()
        response = self._request(
            "GET",
            "https://tsjy.chaoxing.com/plaza/api/exam/stu-exam-list",
            params={"courseId": course["course_id"], "classId": course["class_id"]},
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json, text/plain, */*",
                "Referer": "https://tsjy.chaoxing.com/plaza/app.html",
            },
        )
        payload = as_json(response)
        if not isinstance(payload, dict):
            raise ChaoxingError("课堂小测接口返回了异常数据")
        if payload.get("code") != 1:
            message = str(payload.get("message") or "未知错误")
            if "课程不存在" in message:
                return []
            raise ChaoxingError(f"课堂小测读取失败：{message}")
        data = payload.get("data") or []
        if isinstance(data, dict):
            data = data.get("list") or data.get("examList") or []
        result = []
        for item in data:
            if not isinstance(item, dict):
                continue
            quiz_id = str(item.get("id") or item.get("examId") or item.get("taskId") or item.get("examTaskId") or "")
            if not quiz_id:
                continue
            result.append({
                "quiz_id": quiz_id,
                "course_id": course["course_id"],
                "class_id": course["class_id"],
                "title": str(item.get("title") or item.get("name") or "课堂小测"),
                "status": "submitted" if _quiz_is_submitted(item) else "pending",
                "deadline": str(item.get("endTime") or item.get("leftTime") or item.get("deadline") or ""),
                "url": str(item.get("phoneEnterUrl") or item.get("url") or ""),
                "detail": item,
            })
        return result

    def quiz_detail(self, quiz: dict) -> dict:
        self.ensure_login()
        url = quiz.get("url")
        active_id = str(quiz.get("quiz_id", "")).removeprefix("activity:")
        platform_url = url
        questions: list[str] = []
        question_items: list[dict] = []
        kind = "随堂练习" if str(quiz.get("kind") or "") == "随堂练习" else ""
        if active_id and str(quiz.get("quiz_id", "")).startswith("activity:"):
            response = self._request(
                "GET",
                "https://mobilelearn.chaoxing.com/v2/apis/studentQuestion/getAnswerResult",
                params={"activeId": active_id},
            )
            payload = as_json(response)
            if not isinstance(payload, dict) or payload.get("result") != 1:
                raise ChaoxingError(str((payload or {}).get("errorMsg") or "课堂小测题目读取失败"))
            data = payload.get("data") or {}
            question_items = data.get("questionList") or []
            active = data.get("active") or {}
            course_id = quiz.get("course_id") or active.get("courseId") or ""
            class_id = quiz.get("class_id") or active.get("clazzid") or ""
            platform_url = (
                "https://mobilelearn.chaoxing.com/page/quiz/stu/quizStudentQuestion"
                f"?courseId={course_id}&classId={class_id}&activeId={active_id}&fid=0&viewType=2"
            )
            raw_question_items = question_items
            question_items = []
            for index, item in enumerate(raw_question_items, 1):
                content = _visible_rich_text(item.get("content"))
                options = item.get("options") or item.get("answer") or []
                if isinstance(options, str):
                    try:
                        options = json.loads(options)
                    except ValueError:
                        options = []
                safe_options = []
                option_text = []
                for option in options if isinstance(options, list) else []:
                    if isinstance(option, dict):
                        name = str(option.get("name") or "").strip()
                        value = _visible_rich_text(option.get("content"))
                        safe_options.append({"name": name, "content": value})
                        option_text.append(f"{name}. {value}" if name else value)
                question_items.append({
                    "number": index,
                    "type": item.get("type"),
                    "type_label": _quiz_type_label(item.get("type")),
                    "content": content,
                    "options": safe_options,
                })
                question = f"{index}. {content}"
                if option_text:
                    question += "\n" + "\n".join(option_text)
                if content or option_text:
                    questions.append(question)
            page_text = "\n\n".join(questions)
        else:
            response = self._request("GET", url)
            soup = BeautifulSoup(text(response), "html.parser")
            for tag in soup(["script", "style"]):
                tag.decompose()
            page_text = soup.get_text("\n", strip=True)
            for node in soup.select(".question-list, .question, .questionLi, .TiMu, .qt, .question-item, .exam-question"):
                question_text = node.get_text(" ", strip=True)
                if 3 < len(question_text) < 5000 and question_text not in questions:
                    questions.append(question_text)
            if not questions:
                lines = [line.strip() for line in page_text.splitlines() if line.strip()]
                questions = lines[:100]
            if not kind:
                kind = "随堂练习" if soup.select_one(".top-box") else "课堂小测"
        return {
            "text": page_text[:20000],
            "questions": questions[:100],
            "question_items": question_items[:100],
            "kind": kind or "课堂小测",
            "url": platform_url or "https://mobile.chaoxing.com/",
        }

    def _quiz_question_list(self, active_id: str) -> list[dict]:
        """Read the full student question objects used by the native submit page."""
        response = self._request(
            "GET",
            "https://mobilelearn.chaoxing.com/v2/apis/quiz/quizDetail2",
            params={
                "activeId": active_id,
                "moreClassAttendEnc": "",
                "DB_STRATEGY": "PRIMARY_KEY",
                "STRATEGY_PARA": "activeId",
            },
            headers={"Referer": "https://mobilelearn.chaoxing.com/"},
        )
        payload = as_json(response)
        if not isinstance(payload, dict) or payload.get("result") != 1:
            raise ChaoxingError(str((payload or {}).get("errorMsg") or "课堂小测提交页面读取失败"))
        data = payload.get("data") or {}
        question_list = data.get("questionlist") or data.get("questionList") or []
        if not isinstance(question_list, list) or not question_list:
            raise ChaoxingError("学习通没有返回可提交的题目")
        return [dict(item) for item in question_list if isinstance(item, dict)]

    @staticmethod
    def _answer_for_question(question: dict, value: str) -> dict:
        question_type = _as_int(question.get("type"))
        value = str(value or "").strip()
        if question_type in (0, 1, 3, 16):
            person_answer = dict(question.get("personAnswer") or {})
            options = question.get("answer") if isinstance(question.get("answer"), list) else []
            option_names = {str(option.get("name") or "").strip() for option in options if isinstance(option, dict)}
            option_names.discard("")
            # The UI accepts “正确/错误” for judgment questions. The platform
            # actually expects the option name, which can be A/B on some quizzes.
            if question_type in (3, 16) and value in {"正确", "错误", "对", "错", "true", "false", "True", "False"}:
                wanted = "正确" if value in {"正确", "对", "true", "True"} else "错误"
                for option in options:
                    if not isinstance(option, dict):
                        continue
                    content = BeautifulSoup(str(option.get("content") or ""), "html.parser").get_text(" ", strip=True)
                    if content in {wanted, "对" if wanted == "正确" else "错"}:
                        value = str(option.get("name") or value).strip()
                        break
            elif question_type == 1 and "," in value:
                value = "".join(part.strip() for part in value.split(","))
            if option_names and question_type in (0, 1, 3, 16):
                selected = list(value) if question_type == 1 and value.isalpha() else [value]
                if all(item in option_names for item in selected):
                    value = "".join(selected) if question_type == 1 else selected[0]
            person_answer["myoption"] = value
            return person_answer
        if question_type in (2, 9, 10):
            definitions = question.get("answer")
            definitions = definitions if isinstance(definitions, list) else []
            parts = [part.strip() for part in re.split(r"\s*\|\s*|\r?\n", value)]
            if not parts:
                parts = [value]
            blank_answer = []
            count = len(definitions) or 1
            for index in range(count):
                definition = definitions[index] if index < len(definitions) else {}
                name = str(definition.get("name") or index + 1) if isinstance(definition, dict) else str(index + 1)
                blank_answer.append({"name": name, "content": parts[index] if index < len(parts) else ""})
            return {"blankAnswer": blank_answer}
        return {"content": value, "recs": []}

    def submit_quiz(self, quiz: dict, answers: dict[str, str]) -> dict:
        self.ensure_login()
        quiz_id = str(quiz.get("quiz_id") or "")
        active_id = quiz_id.removeprefix("activity:")
        if not active_id:
            raise ChaoxingError("课堂小测缺少 activeId，无法提交")
        question_list = self._quiz_question_list(active_id)
        missing = []
        payload = []
        for index, question in enumerate(question_list, 1):
            value = answers.get(str(index))
            if value is None:
                value = answers.get(str(question.get("id")), "")
            value = str(value or "").strip()
            if not value:
                missing.append(str(index))
            question["personAnswer"] = self._answer_for_question(question, value)
            payload.append(question)
        if missing:
            raise ChaoxingError("还有未填写的题目：" + ", ".join(missing))
        endpoint = "reDoQuestionAnswering" if str(quiz.get("status")) == "submitted" else "doQuestionAnswering"
        response = self._request(
            "POST",
            f"https://mobilelearn.chaoxing.com/v2/apis/studentQuestion/{endpoint}",
            params={
                "activeId": active_id,
                "courseId": quiz.get("course_id") or "",
                "classId": quiz.get("class_id") or "",
                "DB_STRATEGY": "PRIMARY_KEY",
                "STRATEGY_PARA": "activeId",
            },
            headers={
                "Content-Type": "application/json",
                "Referer": "https://mobilelearn.chaoxing.com/page/quiz/stu/answerQuestion2",
            },
            json=payload,
        )
        result = as_json(response)
        if not isinstance(result, dict) or result.get("result") != 1:
            raise ChaoxingError(str((result or {}).get("errorMsg") or "学习通拒绝了课堂小测提交"))
        return result

    @staticmethod
    def _homework_type(content: str, class_text: str, options: list[dict]) -> tuple[int, str]:
        searchable = f"{class_text} {content}".lower()
        markers = (
            (("多选", "multiple", "multi-choice"), 1), (("单选", "single", "single-choice"), 0),
            (("判断", "true-false", "judge"), 3), (("填空", "blank", "fill"), 2),
            (("名词解释", "noun"), 5), (("论述", "argumentative", "essay"), 6),
            (("计算", "calculate", "calculation"), 7), (("口语", "oral", "speaking"), 18),
            (("录音", "audio", "record"), 9), (("信息题", "information"), 10),
            (("简答", "short-answer", "shortanswer"), 4),
        )
        for keywords, question_type in markers:
            if any(keyword in searchable for keyword in keywords):
                return question_type, HOMEWORK_TYPE_LABELS[question_type]
        option_contents = {str(option.get("content") or "").strip() for option in options}
        if option_contents and option_contents <= {"正确", "错误", "对", "错", "√", "×", "是", "否"}:
            return 3, HOMEWORK_TYPE_LABELS[3]
        if options:
            return 0, HOMEWORK_TYPE_LABELS[0]
        return 4, HOMEWORK_TYPE_LABELS[4]

    @staticmethod
    def _homework_question_items(soup: BeautifulSoup) -> list[dict]:
        def option_text(node: Any, label_selectors: tuple[str, ...]) -> str:
            option_soup = BeautifulSoup(str(node), "html.parser")
            for label_node in option_soup.select(", ".join(label_selectors)):
                label_node.decompose()
            for image in option_soup.select("img"):
                formula = ""
                if "ans-formula-moudle" in image.get("class", []):
                    try:
                        formula_data = json.loads(str(image.get("data") or "{}"))
                    except (TypeError, ValueError, json.JSONDecodeError):
                        formula_data = {}
                    formula = str(formula_data.get("formula") or "").strip()
                replacement = formula or str(image.get("alt") or image.get("title") or "").strip()
                if replacement:
                    image.replace_with(replacement)
                else:
                    image.decompose()
            return option_soup.get_text(" ", strip=True)

        homework_form = soup.select_one("form.ans-cc-work, form#submitTest")
        if homework_form:
            question_node = homework_form.select_one(".ans-cc.timuStyle.fontLabel.workWrap")
            if question_node is None:
                question_node = homework_form

            prompt_soup = BeautifulSoup(str(question_node), "html.parser")
            for option_node in prompt_soup.select(".Answer.workTextWrap, .AnswerCard"):
                option_node.decompose()
            content = prompt_soup.get_text(" ", strip=True)
            content = re.sub(r"^\s*\d+\s*[.、:)）-]\s*", "", content).strip()

            options = []
            for option_node in homework_form.select(".Answer.workTextWrap"):
                # Chaoxing renders the choice label and its value in separate
                # elements: span.choose.check contains A/B/C/D, while the
                # following .centerSpan contains the visible value (which may
                # itself contain text, an image, or a formula).
                letter_node = option_node.select_one(".choose.check, .choose, .option-label, .option-letter")
                name = letter_node.get_text(" ", strip=True) if letter_node else ""
                if not name:
                    value_node = option_node.select_one(".centerSpan")
                    name = str(value_node.get("id") or "").strip() if value_node else ""
                option_content = option_text(
                    option_node,
                    (".choose.check", ".choose", ".option-label", ".option-letter"),
                )
                options.append({"name": name, "content": option_content})

            type_node = homework_form.select_one('input[name^="type"]')
            question_type = _as_int(type_node.get("value")) if type_node else None
            question_id_node = homework_form.select_one('input[name="questionId"]')
            question_id = str(question_id_node.get("value") or "").strip() if question_id_node else ""
            score_node = homework_form.select_one(f'input[name="score{question_id}"]') if question_id else None
            if question_type is None:
                question_type, type_label = ChaoxingClient._homework_type(
                    content, " ".join(question_node.get("class", [])), options
                )
            else:
                type_label = HOMEWORK_TYPE_LABELS.get(question_type, "其他题型")
            if content:
                blank_inputs = homework_form.select(f'input[name^="answer{question_id}"]') if question_id else []
                blank_count = max(
                    [
                        _as_int(re.sub(rf"^answer{re.escape(question_id)}", "", str(node.get("name") or ""))) or 0
                        for node in blank_inputs
                    ]
                    or [0]
                )
                return [{
                    "number": 1,
                    "type": question_type,
                    "type_label": type_label,
                    "content": content,
                    "options": options,
                    "question_id": question_id,
                    "question_score": str(score_node.get("value") or "").strip() if score_node else "",
                    "blank_count": blank_count,
                }]

        candidates = soup.select(
            ".questionLi, .question-item, .question-box, .TiMu, .qt, .exam-question, .question, "
            ".ans-cc.timuStyle.fontLabel.workWrap"
        )
        items: list[dict] = []
        seen: set[str] = set()
        for node in candidates:
            classes = {str(value).lower() for value in node.get("class", [])}
            if any("list" in value or "container" in value for value in classes):
                continue
            raw_text = node.get_text(" ", strip=True)
            if len(raw_text) < 3 or len(raw_text) > 12000:
                continue
            title_node = node.select_one(
                ".topic-title, .topic-title-con, .topic-txt, .question-title, .question-name, .title, .tit, .TiMu"
            )
            content = title_node.get_text(" ", strip=True) if title_node else raw_text
            content = re.sub(r"^\s*\d+\s*[.、:)）-]\s*", "", content).strip()
            if not content:
                continue
            options: list[dict] = []
            option_seen: set[tuple[str, str]] = set()
            option_nodes = node.select(
                ".option-list li, .option-list .option, .topic-option-list li, "
                ".topic-option-list .option, .options li, .options .option, .answer-option, .option"
            )
            for option in option_nodes:
                name_node = option.select_one(".option-letter, .option-name, .letter, .option-label")
                name = name_node.get_text(" ", strip=True) if name_node else ""
                visible_text = option_text(option, (".option-letter", ".option-name", ".letter", ".option-label"))
                if not visible_text:
                    continue
                if not name:
                    match = re.match(r"^([A-Za-zＡ-Ｚａ-ｚ]|[一二三四五六七八九十])\s*[.、:：)）]", visible_text)
                    name = match.group(1) if match else ""
                option_content = visible_text[len(name):].lstrip(" .、:：)）") if name and visible_text.startswith(name) else visible_text
                option_key = (name, option_content)
                if option_key in option_seen:
                    continue
                option_seen.add(option_key)
                options.append({"name": name, "content": option_content})
            dedup_key = f"{content}|{'|'.join(item['name'] + item['content'] for item in options)}"
            if dedup_key in seen:
                continue
            seen.add(dedup_key)
            question_type, type_label = ChaoxingClient._homework_type(raw_text, " ".join(node.get("class", [])), options)
            items.append({
                "number": len(items) + 1,
                "type": question_type,
                "type_label": type_label,
                "content": content,
                "options": options,
            })
        return items[:100]

    def homework_detail(self, work: dict, load_all: bool = True) -> dict:
        self.ensure_login()
        url = work.get("url")
        if not url:
            raise ChaoxingError("作业详情链接缺失")
        response = self._request("GET", url)
        soup = BeautifulSoup(text(response), "html.parser")
        landing_text = soup.get_text(" ", strip=True)
        landing_scripts = "\n".join(
            script.string or script.get_text() for script in soup.select("script:not([src])")
        )
        jump_match = re.search(
            r"function\s+jump\s*\(\s*\)\s*\{[\s\S]*?location\.origin\s*\+\s*_CP_\s*\+\s*['\"]([^'\"]*doHomeWork[^'\"]*)['\"]",
            landing_scripts,
        )
        if jump_match:
            prefix = urlparse(str(response.url)).path.strip("/").split("/", 1)[0]
            origin = f"{urlparse(str(response.url)).scheme}://{urlparse(str(response.url)).netloc}/"
            target_url = urljoin(origin, f"{prefix}{jump_match.group(1)}")
            response = self._request("GET", target_url)
            soup = BeautifulSoup(text(response), "html.parser")

        question_items = self._homework_question_items(soup)
        submit_context = {}
        homework_form = soup.select_one("form.ans-cc-work, form#submitTest")
        if homework_form:
            for field, input_name in {
                "course_id": "courseId",
                "class_id": "classId",
                "work_id": "workRelationId",
                "work_answer_id": "workRelationAnswerId",
                "knowledge_id": "knowledgeid",
                "enc": "enc",
                "enc_work": "encWork",
                "source": "source",
                "vx": "vx",
                "api": "api",
                "job_id": "jobid",
                "old_work_id": "oldWorkId",
                "old_school_id": "oldSchoolId",
                "total_question_num": "totalQuestionNum",
                "answer_id": "answerId",
                "full_score": "fullScore",
            }.items():
                node = homework_form.select_one(f'input[name="{input_name}"]')
                if not node and field == "enc_work":
                    node = homework_form.select_one('input[name="enc_work"]')
                if node and node.get("value"):
                    submit_context[field] = str(node.get("value"))
            submit_context["user_id"] = self.uid
            submit_context["referer"] = str(response.url)
        page_text = soup.get_text("\n", strip=True)
        question_count_match = re.search(r"共包含\s*(\d+)\s*道题目", landing_text)
        if not question_count_match:
            answer_card = soup.select_one(".AnswerCard")
            card_text = answer_card.get_text(" ", strip=True) if answer_card else ""
            question_count_match = re.search(r"\d+\s*/\s*(\d+)", card_text)
        question_count = min(_as_int(question_count_match.group(1)) or 0, 100) if question_count_match else 0

        entry_url = url
        if load_all and question_items and question_count > len(question_items):
            pages = []
            original_page_text = page_text
            original_question_soup = BeautifulSoup(str(soup), "html.parser")
            form = soup.select_one("form.ans-cc-work, form#submitTest")
            if not form:
                raise ChaoxingError("学习通未返回作业题目表单")

            def hidden_value(name: str, default: str = "") -> str:
                node = form.select_one(f'input[name="{name}"]')
                return str(node.get("value") or default) if node else default

            answer_id = hidden_value("workRelationAnswerId")
            if not answer_id:
                raise ChaoxingError("学习通未提供作业作答上下文，无法翻阅后续题目")
            current_url = urlparse(str(response.url))
            context_path = current_url.path.split("/work/phone/", 1)[0]
            page_url = f"{current_url.scheme}://{current_url.netloc}{context_path}/work/phone/doHomeWork"
            for page_index in range(question_count):
                if page_index == 0:
                    page_soup = original_question_soup
                else:
                    params = {
                        "courseId": hidden_value("courseId"),
                        "classId": hidden_value("classId"),
                        "workId": hidden_value("workRelationId"),
                        "workAnswerId": answer_id,
                        "knowledgeid": hidden_value("knowledgeid", "0"),
                        "enc": hidden_value("enc"),
                        "mooc": "1",
                        "source": "0",
                        "index": str(page_index),
                        "keyboardDisplayRequiresUserAction": "1",
                    }
                    if hidden_value("vx") == "1":
                        params["vx"] = "1"
                    page_response = self._request("GET", page_url, params=params)
                    page_soup = BeautifulSoup(text(page_response), "html.parser")

                page_items = self._homework_question_items(page_soup)
                if not page_items:
                    raise ChaoxingError(f"学习通未能读取第 {page_index + 1} 题")
                page_items[0]["number"] = page_index + 1
                pages.extend(page_items[:1])

            question_ids = [str(item.get("question_id") or "") for item in pages]
            if all(question_ids) and len(set(question_ids)) != len(question_ids):
                raise ChaoxingError("学习通分页返回了重复题目编号，已停止读取，避免把同一道题当成整份作业")
            question_items = pages
            soup = original_question_soup
            page_text = original_page_text

        for tag in soup(["script", "style"]):
            tag.decompose()
        questions = []
        for node in soup.select(".question, .questionLi, .qt, .question-item, .question-list, [class*='question']"):
            question_text = node.get_text(" ", strip=True)
            if 3 < len(question_text) < 5000 and question_text not in questions:
                questions.append(question_text)
        if not questions:
            lines = [line.strip() for line in page_text.splitlines() if line.strip()]
            questions = lines[:100]
        if question_items and not questions:
            questions = [
                f"{item['number']}. {item['content']}" + ("\n" + "\n".join(f"{opt['name']}. {opt['content']}" for opt in item["options"]) if item["options"] else "")
                for item in question_items
            ]
        return {
            "text": page_text[:20000],
            "questions": questions[:100],
            "question_items": question_items,
            "submit_context": submit_context,
            "question_count": question_count or len(question_items),
            "requires_temporary_save": False,
            "requires_full_load": question_count > len(question_items),
            "pagination_version": 7 if load_all and question_count <= len(question_items) else 0,
            "kind": "作业",
            "url": entry_url,
        }

    def submit_homework(self, work: dict, detail: dict, answers: dict[str, str]) -> dict:
        """Save each paged answer and finalize using the same flow as the homework page."""
        self.ensure_login()
        context = detail.get("submit_context") or {}
        items = detail.get("question_items") or []
        if detail.get("requires_full_load") or not items:
            raise ChaoxingError("作业题目尚未完整读取，暂不能提交")
        if not context.get("work_answer_id") or not context.get("work_id"):
            raise ChaoxingError("学习通未提供作业提交上下文，请重新读取作业后重试")
        question_ids = []
        prepared_answers = {}
        for item in items:
            number = str(item.get("number") or "")
            value = str(answers.get(number) or "").strip()
            question_id = str(item.get("question_id") or "").strip()
            if not value:
                raise ChaoxingError(f"请先填写第 {number} 题")
            if not question_id:
                raise ChaoxingError(f"第 {number} 题缺少学习通题目编号，无法安全提交")
            question_ids.append(question_id)
            question_type = _as_int(item.get("type"))
            if question_type in (0, 1):
                option_names = {str(option.get("name") or "").strip() for option in item.get("options", [])}
                selected = [part.strip() for part in re.split(r"[,，\s]+", value) if part.strip()]
                if selected and option_names and all(part in option_names for part in selected):
                    value = "".join(selected)
            elif question_type in (3, 16):
                if value in {"正确", "对", "是", "√", "true", "True"}:
                    value = "true"
                elif value in {"错误", "错", "否", "×", "false", "False"}:
                    value = "false"
            prepared_answers[question_id] = {"value": value, "type": question_type, "item": item}

        if len(set(question_ids)) != len(question_ids):
            raise ChaoxingError("作业题目编号重复，已停止提交")

        referer = str(context.get("referer") or "")
        referer_parts = urlparse(referer)
        if not referer_parts.scheme or not referer_parts.netloc or "/work/phone/" not in referer_parts.path:
            raise ChaoxingError("学习通未提供有效的作业答题页面地址，请重新读取作业")
        context_path = referer_parts.path.split("/work/phone/", 1)[0]
        page_url = f"{referer_parts.scheme}://{referer_parts.netloc}{context_path}/work/phone/doHomeWork"
        submit_url = f"{referer_parts.scheme}://{referer_parts.netloc}{context_path}/work/phone/doNormalHomeWorkSubmit"
        page_params = {
            "courseId": context.get("course_id") or work.get("course_id") or "",
            "classId": context.get("class_id") or work.get("class_id") or "",
            "workId": context.get("work_id"),
            "workAnswerId": context.get("work_answer_id"),
            "knowledgeid": context.get("knowledge_id") or "0",
            "enc": context.get("enc") or "",
            "mooc": "1",
            "source": "0",
            "keyboardDisplayRequiresUserAction": "1",
        }
        if context.get("vx") == "1":
            page_params["vx"] = "1"

        def get_page(index: int, answer_id: str) -> tuple[BeautifulSoup, str]:
            query = {**page_params, "workAnswerId": answer_id, "index": str(index)}
            page_response = self._request("GET", page_url, params=query)
            page_soup = BeautifulSoup(text(page_response), "html.parser")
            form = page_soup.select_one("form#submitTest, form.ans-cc-work")
            question_node = form.select_one('input[name="questionId"]') if form else None
            if not form or not question_node or not question_node.get("value"):
                raise ChaoxingError(f"学习通未返回第 {index + 1} 题的提交表单")
            return page_soup, str(question_node.get("value")).strip()

        # Validate every page before writing any answer to the platform. Then
        # follow the page's own save flow, carrying forward its returned answerId.
        for index, expected_id in enumerate(question_ids):
            _, live_id = get_page(index, str(context.get("work_answer_id")))
            if live_id != expected_id:
                raise ChaoxingError(f"学习通第 {index + 1} 页题目已变化，请重新读取后再提交")

        def form_fields(form: Any, question_id: str, answer_id: str, temp_save: bool) -> list[tuple[str, str]]:
            item_answer = prepared_answers[question_id]
            value = item_answer["value"]
            question_type = item_answer["type"]
            if question_type in (2, 9, 10):
                answer_parts = [part.strip() for part in re.split(r"\s*\|\s*|\r?\n", value)]
            else:
                answer_parts = [value]
            controls = form.select("input[name], textarea[name], select[name]")
            answer_control_names = {
                str(control.get("name") or "") for control in controls
                if str(control.get("name") or "").startswith(f"answer{question_id}")
            }
            if question_type not in (2, 9, 10) and not answer_control_names:
                answer_control_names = {"answerEditor", "editorValue"} & {
                    str(control.get("name") or "") for control in controls
                }
            if not answer_control_names:
                raise ChaoxingError(f"学习通第 {item_answer['item'].get('number')} 题表单缺少答案字段")

            pairs = []
            blank_index = 0
            for control in controls:
                name = str(control.get("name") or "")
                if not name or control.has_attr("disabled"):
                    continue
                if control.name == "input":
                    input_type = str(control.get("type") or "text").lower()
                    if input_type in {"button", "submit", "reset", "file", "image"}:
                        continue
                    if input_type in {"checkbox", "radio"} and not control.has_attr("checked"):
                        continue
                    value_from_form = str(control.get("value") or "")
                elif control.name == "textarea":
                    value_from_form = control.get_text()
                else:
                    selected_option = control.select_one("option[selected]") or control.select_one("option")
                    value_from_form = str(selected_option.get("value") or "") if selected_option else ""

                if name == "workRelationAnswerId":
                    value_from_form = answer_id
                elif name == "questionId":
                    value_from_form = question_id
                elif name == "tempSave":
                    value_from_form = "true" if temp_save else "false"
                elif name in answer_control_names:
                    if question_type in (2, 9, 10):
                        suffix = name.removeprefix(f"answer{question_id}")
                        if suffix.isdigit():
                            blank_index = int(suffix)
                            value_from_form = answer_parts[blank_index - 1] if blank_index <= len(answer_parts) else ""
                        elif suffix == "":
                            value_from_form = answer_parts[0] if answer_parts else ""
                    else:
                        value_from_form = value
                pairs.append((name, value_from_form))
            return pairs

        def decode_result(response: httpx.Response, submitting: bool) -> dict:
            payload = as_json(response)
            if isinstance(payload, dict):
                status = str(payload.get("status", payload.get("result", ""))).strip().lower()
                if status in {"1", "true", "success", "ok"}:
                    return payload
                message = str(payload.get("msg") or payload.get("message") or payload.get("errorMsg") or "学习通未确认作业提交")
                raise ChaoxingError(message)
            body = text(response).strip()
            if body.lower() in {"1", "true", "success", "ok"}:
                return {"status": 1, "message": "作业已提交" if submitting else "答案已暂存"}
            raise ChaoxingError("学习通未确认作业提交，请打开平台核对提交状态")

        current_answer_id = str(context.get("work_answer_id"))
        last_form = None
        last_referer = referer
        for index, question_id in enumerate(question_ids):
            page_soup, live_id = get_page(index, current_answer_id)
            if live_id != question_id:
                raise ChaoxingError(f"学习通第 {index + 1} 页题目已变化，已停止提交")
            form = page_soup.select_one("form#submitTest, form.ans-cc-work")
            post_data = form_fields(form, question_id, current_answer_id, temp_save=True)
            page_referer = f"{page_url}?" + urlencode({**page_params, "workAnswerId": current_answer_id, "index": str(index)})
            response = self._request(
                "POST", submit_url, params={"tempSave": "true"}, data=urlencode(post_data),
                headers={
                    "Referer": page_referer,
                    "X-Requested-With": "XMLHttpRequest",
                    "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
                },
            )
            result = decode_result(response, submitting=False)
            next_answer_id = str(result.get("answerId") or result.get("answerid") or "").strip()
            if not next_answer_id:
                raise ChaoxingError(f"学习通已保存第 {index + 1} 题，但没有返回下一页作答编号")
            current_answer_id = next_answer_id
            last_form = form
            last_referer = page_referer

        if last_form is None:
            raise ChaoxingError("没有可提交的作业题目")
        final_question_id = question_ids[-1]
        final_data = form_fields(last_form, final_question_id, current_answer_id, temp_save=False)
        final_response = self._request(
            "POST", submit_url, params={"tempSave": "false"}, data=urlencode(final_data),
            headers={
                "Referer": last_referer,
                "X-Requested-With": "XMLHttpRequest",
                "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
            },
        )
        return decode_result(final_response, submitting=True)
