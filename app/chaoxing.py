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
                raise ChaoxingError(f"学习通接口返回 HTTP {exc.response.status_code}") from exc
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
        detail = activity.get("detail", {})
        params = {
            "courseId": activity.get("course_id", ""),
            "classId": activity.get("class_id", ""),
            "activePrimaryId": active_id,
            "general": "1",
            "sys": "1",
            "ls": "1",
            "appType": "15",
            "uid": self.uid,
            "isTeacherViewOpen": "0",
        }
        self._request(
            "POST",
            "https://data-xxt.aichaoxing.com/newsign/preSign",
            params=params,
            data={"ext": str(detail.get("extContent") or activity.get("ext_content") or "")},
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
            try:
                other_id = int(item.get("otherId"))
            except (TypeError, ValueError):
                continue
            active_id = str(item.get("id") or item.get("activeId") or "")
            if not active_id:
                continue
            if other_id not in SIGN_TYPES:
                title = str(item.get("nameOne") or "课堂活动")
                practice_keywords = ("随堂练习", "课堂练习", "章节练习", "随堂测验", "课堂测验")
                quiz_keywords = ("小测", "测验")
                if not any(keyword in title for keyword in (*practice_keywords, *quiz_keywords)):
                    continue
                kind = "随堂练习" if any(keyword in title for keyword in practice_keywords) else "课堂小测"
                requires_location = False
                location: dict[str, Any] = {}
                metadata = item
            else:
                title = str(item.get("nameOne") or "签到活动")
                metadata = item
                try:
                    metadata = {**item, **self.active_info(active_id)}
                except ChaoxingError:
                    pass
                requires_location, location = _location_metadata(metadata, title)
                kind = sign_kind_label(other_id, requires_location)
            started = item.get("startTime") or 0
            try:
                started_at = float(started) / 1000 if float(started) > 10_000_000_000 else float(started)
            except (TypeError, ValueError):
                started_at = 0
            if started_at and time.time() - started_at > 7200 and item.get("status") == 1:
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
                    "url": metadata.get("url") or "",
                    "if_signed": item.get("isSigned") or 0,
                    "end_time": metadata.get("endTime") or item.get("endTime") or "",
                    "requires_location": requires_location,
                    "location": location,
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
            gesture_token = self.gesture_token(active_id)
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
        params = self._sign_common(activity)
        if other_id in (3, 5):
            credential = gesture_token if other_id == 3 else sign_code
            if not credential:
                raise ChaoxingError("该签到需要签到码，请在活动详情中填写后重试")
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
        if result != "success":
            if "已经" in result or "已签到" in result:
                return "已经签到，无需重复提交"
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
            raw_url = str(anchor.get("href") if anchor else item.get("data") or "").strip()
            if not raw_url:
                continue
            href = urljoin("https://mooc1.chaoxing.com/", raw_url)
            query = parse_qs(urlparse(href).query)
            work_id = (query.get("workId") or query.get("id") or [""])[0]
            if not work_id or work_id in seen:
                continue
            seen.add(work_id)
            aria_label = str(item.get("aria-label") or "").strip()
            label_title, _, label_status = aria_label.partition(";")
            if not label_status:
                label_title, _, label_status = aria_label.partition("；")
            title_node = item.select_one("div.tit, .work-title, a")
            title = label_title.strip() or (title_node.get_text(" ", strip=True) if title_node else (anchor.get_text(" ", strip=True) if anchor else ""))
            status_node = item.select_one("span.fr, .status")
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
            answer_status = item.get("answerStatus")
            result.append({
                "quiz_id": quiz_id,
                "course_id": course["course_id"],
                "class_id": course["class_id"],
                "title": str(item.get("title") or item.get("name") or "课堂小测"),
                "status": "submitted" if answer_status == 3 else "pending",
                "deadline": str(item.get("endTime") or item.get("leftTime") or item.get("deadline") or ""),
                "url": str(item.get("phoneEnterUrl") or item.get("url") or ""),
                "detail": item,
            })
        return result

    def quiz_detail(self, quiz: dict) -> dict:
        self.ensure_login()
        url = quiz.get("url")
        if not url:
            raise ChaoxingError("课堂小测详情链接缺失")
        response = self._request("GET", url)
        soup = BeautifulSoup(text(response), "html.parser")
        for tag in soup(["script", "style"]):
            tag.decompose()
        page_text = soup.get_text("\n", strip=True)
        questions = []
        for node in soup.select(".question-list, .question, .questionLi, .TiMu, .qt, .question-item, .exam-question"):
            question_text = node.get_text(" ", strip=True)
            if 3 < len(question_text) < 5000 and question_text not in questions:
                questions.append(question_text)
        if not questions:
            lines = [line.strip() for line in page_text.splitlines() if line.strip()]
            questions = lines[:100]
        return {
            "text": page_text[:20000],
            "questions": questions[:100],
            "kind": "随堂练习" if soup.select_one(".top-box") else "课堂小测",
        }

    def homework_detail(self, work: dict) -> dict:
        self.ensure_login()
        url = work.get("url")
        if not url:
            raise ChaoxingError("作业详情链接缺失")
        response = self._request("GET", url)
        soup = BeautifulSoup(text(response), "html.parser")
        for tag in soup(["script", "style"]):
            tag.decompose()
        page_text = soup.get_text("\n", strip=True)
        questions = []
        for node in soup.select(".question, .questionLi, .qt, [class*='question']"):
            question_text = node.get_text(" ", strip=True)
            if 3 < len(question_text) < 5000 and question_text not in questions:
                questions.append(question_text)
        if not questions:
            lines = [line.strip() for line in page_text.splitlines() if line.strip()]
            questions = lines[:100]
        return {"text": page_text[:20000], "questions": questions[:100]}
