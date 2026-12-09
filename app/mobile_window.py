"""Open and prepare the official Chaoxing sign page in a fixed Edge window."""

import json
import os
import subprocess
import threading
import time
from http.cookiejar import Cookie
from pathlib import Path
from urllib.parse import urlencode

import httpx
from websockets.sync.client import connect

from .config import DATA_DIR


DEBUG_PORT = 9223
PROFILE_DIR = DATA_DIR / "edge-mobile-profile"
_WINDOW_LOCK = threading.Lock()


class MobileWindowError(RuntimeError):
    pass


def mobile_sign_url(course_id: str, class_id: str, active_id: str) -> str:
    query = urlencode({
        "courseId": course_id,
        "classId": class_id,
        "activePrimaryId": active_id,
        "general": "1",
        "sys": "1",
        "ls": "1",
        "appType": "15",
        "ut": "s",
    })
    return f"https://mobilelearn.chaoxing.com/newsign/preSign?{query}"


def _edge_executable() -> Path:
    candidates = []
    for root_name in ("PROGRAMFILES(X86)", "PROGRAMFILES", "LOCALAPPDATA"):
        root = os.environ.get(root_name)
        if root:
            candidates.append(Path(root) / "Microsoft" / "Edge" / "Application" / "msedge.exe")
    candidates.extend([
        Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
        Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"),
    ])
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    raise FileNotFoundError("未找到 Microsoft Edge")


def _page_targets() -> list[dict]:
    try:
        response = httpx.get(f"http://127.0.0.1:{DEBUG_PORT}/json/list", timeout=1)
        response.raise_for_status()
        payload = response.json()
    except (httpx.HTTPError, ValueError):
        return []
    return [item for item in payload if item.get("type") == "page" and item.get("webSocketDebuggerUrl")]


def _preferred_page_target(targets: list[dict]) -> dict:
    for target in targets:
        title = str(target.get("title") or "")
        url = str(target.get("url") or "")
        if title == "签到" or "/newsign/preSign" in url:
            return target
    for target in targets:
        if str(target.get("url") or "").startswith("about:"):
            return target
    for target in targets:
        if not str(target.get("url") or "").startswith("edge://"):
            return target
    return targets[0]


def _ensure_browser() -> dict:
    targets = _page_targets()
    if targets:
        return _preferred_page_target(targets)

    PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    edge = _edge_executable()
    subprocess.Popen(
        [
            str(edge),
            f"--remote-debugging-port={DEBUG_PORT}",
            "--remote-debugging-address=127.0.0.1",
            f"--user-data-dir={PROFILE_DIR}",
            "--app=about:blank",
            "--window-size=430,900",
            "--force-device-scale-factor=1",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-sync",
            "--new-window",
        ],
        close_fds=True,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "DETACHED_PROCESS", 0),
    )
    for _ in range(50):
        targets = _page_targets()
        if targets:
            return _preferred_page_target(targets)
        time.sleep(0.1)
    raise MobileWindowError("固定尺寸签到窗口启动超时")


class _CdpSession:
    def __init__(self, websocket) -> None:
        self.websocket = websocket
        self.command_id = 0

    def send(self, method: str, params: dict | None = None, timeout: float = 8) -> dict:
        self.command_id += 1
        command_id = self.command_id
        self.websocket.send(json.dumps({
            "id": command_id,
            "method": method,
            "params": params or {},
        }))
        while True:
            message = json.loads(self.websocket.recv(timeout=timeout))
            if message.get("id") == command_id:
                if "error" in message:
                    raise MobileWindowError(str(message["error"].get("message") or "浏览器调试命令失败"))
                return message.get("result") or {}


def _wait_for_page(session: _CdpSession) -> None:
    for _ in range(30):
        result = session.send("Runtime.evaluate", {
            "expression": "document.readyState",
            "returnByValue": True,
        })
        if result.get("result", {}).get("value") == "complete":
            return
        time.sleep(0.1)
    raise MobileWindowError("学习通签到页面加载超时")


def _set_cookies(session: _CdpSession, cookies: list[Cookie]) -> None:
    session.send("Network.enable")
    session.send("Network.clearBrowserCookies")
    for cookie in cookies:
        payload = {
            "name": cookie.name,
            "value": cookie.value,
            "path": cookie.path or "/",
            "secure": bool(cookie.secure),
            "httpOnly": bool(cookie.has_nonstandard_attr("HttpOnly")),
        }
        if cookie.domain:
            payload["domain"] = cookie.domain
        else:
            payload["url"] = "https://mobilelearn.chaoxing.com/"
        if cookie.expires:
            payload["expires"] = float(cookie.expires)
        session.send("Network.setCookie", payload)


def _prepare_sign_page(
    session: _CdpSession,
    url: str,
    location: dict | None,
    auto_submit: bool,
) -> dict:
    session.send("Page.enable")
    session.send("Page.navigate", {"url": url})
    _wait_for_page(session)

    filled = False
    if location:
        latitude = str(location.get("latitude", ""))
        longitude = str(location.get("longitude", ""))
        address = str(location.get("address", "")).strip()
        if latitude and longitude and address:
            expression = (
                "(() => {"
                f"const address={json.dumps(address, ensure_ascii=False)};"
                f"const latitude={json.dumps(latitude)};"
                f"const longitude={json.dumps(longitude)};"
                "const set=(id,value)=>{const el=document.querySelector(id);if(el)el.value=value;};"
                "set('#latitude',latitude);set('#longitude',longitude);set('#paramAddress',address);"
                "set('#locationText',address);set('#mapData',address);"
                "try{if(typeof LOCATION_RESULT!=='undefined'){"
                "LOCATION_RESULT=JSON.stringify({result:1,latitude:Number(latitude),longitude:Number(longitude),address:address,altitude:0});"
                "}}catch(e){}"
                "return document.querySelector('#paramAddress')?.value||'';"
                "})()"
            )
            result = session.send("Runtime.evaluate", {
                "expression": expression,
                "returnByValue": True,
            })
            filled = bool(result.get("result", {}).get("value"))

    if auto_submit and filled:
        time.sleep(0.2)
        session.send("Runtime.evaluate", {
            "expression": "document.querySelector('a[href=\"javascript:sign();\"]')?.click()",
            "returnByValue": True,
        })
        for _ in range(20):
            time.sleep(0.25)
            probe = session.send("Runtime.evaluate", {
                "expression": (
                    "(document.body?.innerText||'').includes('请完成安全验证')"
                    "||(document.body?.innerText||'').includes('向右拖动滑块')"
                ),
                "returnByValue": True,
            })
            if probe.get("result", {}).get("value"):
                break

    status = session.send("Runtime.evaluate", {
        "expression": (
            "({"
            "title:document.title,"
            "text:(document.body?.innerText||'').slice(0,500),"
            "hasCaptcha:(document.body?.innerText||'').includes('请完成安全验证')"
            "||(document.body?.innerText||'').includes('向右拖动滑块'),"
            "hasSignButton:!!document.querySelector('a[href=\"javascript:sign();\"]'),"
            "addressFilled:!!document.querySelector('#paramAddress')?.value"
            "})"
        ),
        "returnByValue": True,
    })
    return dict(status.get("result", {}).get("value") or {})


def open_mobile_sign_window(
    course_id: str,
    class_id: str,
    active_id: str,
    cookies: list[Cookie],
    location: dict | None = None,
    auto_submit: bool = False,
    width: int = 430,
    height: int = 900,
) -> dict:
    with _WINDOW_LOCK:
        url = mobile_sign_url(course_id, class_id, active_id)
        target = _ensure_browser()
        try:
            with connect(target["webSocketDebuggerUrl"], open_timeout=5, close_timeout=2) as websocket:
                session = _CdpSession(websocket)
                _set_cookies(session, cookies)
                status = _prepare_sign_page(session, url, location, auto_submit)
        except (OSError, TimeoutError) as exc:
            raise MobileWindowError(f"无法连接固定尺寸签到窗口：{exc}") from exc
        return {
            "url": url,
            "width": width,
            "height": height,
            "address_filled": status.get("addressFilled", False),
            "captcha_visible": status.get("hasCaptcha", False),
            "sign_button_visible": status.get("hasSignButton", False),
        }


def _page_evaluate(session: _CdpSession, expression: str):
    result = session.send("Runtime.evaluate", {"expression": expression, "returnByValue": True})
    return result.get("result", {}).get("value")


def _inject_face_and_location(
    session: _CdpSession,
    face: dict[str, str] | None,
    location: dict | None,
) -> None:
    """把人脸凭据和位置注入官方签到页的 JS 上下文。

    页面原生的人脸流程要靠 App 的 jsBridge 回调（网页里永远不会发生），
    注入 FACE_RECOGNITION_CHECK_RESULT / currentFaceId / checkFaceFinish
    等价于 App 完成了人脸校验；提交由页面自己的 sendData2 发出，
    携带完整浏览器指纹，防作弊才放行（返回 validate 而不是环境异常）。
    ``face`` 传 None 时只注入位置（纯滑块+位置场景）。
    """
    latitude = str(location.get("latitude", "")).strip() if location else ""
    longitude = str(location.get("longitude", "")).strip() if location else ""
    address = str(location.get("address", "")).strip() if location else ""
    expression = (
        "(() => {"
        "window.chongfu = 0;"
        "window.__signSubmits = [];"
        "const origOpen = XMLHttpRequest.prototype.open;"
        "const origSend = XMLHttpRequest.prototype.send;"
        "XMLHttpRequest.prototype.open = function(m, u) { this.__url = u; return origOpen.apply(this, arguments); };"
        "XMLHttpRequest.prototype.send = function(body) {"
        "  this.addEventListener('load', () => {"
        "    if (String(this.__url || '').includes('stuSignajax')) {"
        "      window.__signSubmits.push({body: String(body || '').slice(0, 400), resp: String(this.responseText).slice(0, 200)});"
        "    }"
        "  });"
        "  return origSend.apply(this, arguments);"
        "};"
    )
    if face:
        enc = json.dumps(face.get("faceEnc", ""))
        code = json.dumps(face.get("faceCode", ""))
        object_id = json.dumps(face.get("currentFaceId", ""))
        expression += (
            f"window.FACE_RECOGNITION_CHECK_RESULT = {{enc: {enc}, code: {code}}};"
            f"window.currentFaceId = {object_id};"
            "window.checkFaceFinish = 1;"
        )
    if latitude and longitude and address:
        expression += (
            f"const set = (id, v) => {{ const el = document.querySelector(id); if (el) el.value = v; }};"
            f"set('#latitude', {json.dumps(latitude)}); set('#longitude', {json.dumps(longitude)});"
            f"set('#paramAddress', {json.dumps(address, ensure_ascii=False)});"
            f"set('#locationText', {json.dumps(address, ensure_ascii=False)});"
            f"set('#mapData', {json.dumps(address, ensure_ascii=False)});"
            f"window.LOCATION_RESULT = JSON.stringify({{result:1, latitude:Number({json.dumps(latitude)}), "
            f"longitude:Number({json.dumps(longitude)}), address:{json.dumps(address, ensure_ascii=False)}, altitude:0}});"
        )
    expression += "return 'ok';})()"
    _page_evaluate(session, expression)


def _collect_submit(session: _CdpSession, minimum: int, timeout: float = 12.0) -> list[dict]:
    deadline = time.time() + timeout
    while time.time() < deadline:
        time.sleep(1.0)
        raw = _page_evaluate(session, "JSON.stringify(window.__signSubmits || [])")
        submits = json.loads(raw or "[]")
        if len(submits) >= minimum:
            return submits
    return []


def complete_mobile_sign_window(
    course_id: str,
    class_id: str,
    active_id: str,
    cookies: list[Cookie],
    face: dict[str, str] | None,
    location: dict | None,
    solve_captcha=None,
) -> dict:
    """在官方页面里自动完成人脸＋滑块＋位置签到。

    ``face`` 传 None 时适用于纯滑块+位置活动：只注入位置后由页面提交，
    服务器返回 validate 后同样自动解滑块重提。``solve_captcha`` 是一个
    可调用对象（引用 app.captcha.CaptchaSolver.solve），由调用方传入
    以避免循环导入；返回 validate 令牌。
    """
    with _WINDOW_LOCK:
        url = mobile_sign_url(course_id, class_id, active_id)
        target = _ensure_browser()
        try:
            with connect(target["webSocketDebuggerUrl"], open_timeout=5, close_timeout=2) as websocket:
                session = _CdpSession(websocket)
                _set_cookies(session, list(cookies))
                session.send("Page.enable")
                session.send("Page.bringToFront")
                session.send("Page.navigate", {"url": url})
                _wait_for_page(session)

                _page_evaluate(session, f"localStorage.removeItem('pptactive{active_id}')")
                _inject_face_and_location(session, face, location)

                time.sleep(0.3)
                _page_evaluate(
                    session,
                    "document.querySelector('a[href=\"javascript:sign();\"]')?.click(); 'clicked'",
                )
                submits = _collect_submit(session, minimum=1)
                first = submits[-1] if submits else {}
                response = str(first.get("resp", ""))

                if response == "validate":
                    if solve_captcha is None:
                        return {
                            "url": url, "status": "captcha_required",
                            "message": "已通过校验，页面弹出滑块验证，请手动拖动滑块完成签到",
                        }
                    validate_token = solve_captcha(url)
                    _page_evaluate(
                        session,
                        f"mySignCaptchaUtils.VALIDATE_CODE_STR = {json.dumps(validate_token)}; 'set'",
                    )
                    time.sleep(0.3)
                    _page_evaluate(session, "sendData2('/pptSign/stuSignajax'); 'resubmitted'")
                    submits = _collect_submit(session, minimum=2)
                    second = submits[-1] if len(submits) >= 2 else {}
                    response = str(second.get("resp", ""))
                if response in ("success", "success2"):
                    return {"url": url, "status": "success", "message": "签到成功"}
                if "环境异常" in response:
                    return {
                        "url": url, "status": "blocked",
                        "message": "学习通判定签到环境异常（风控临时拦截，通常由频繁提交触发），请等待一段时间后重试",
                    }
                return {"url": url, "status": "failed", "message": f"签到提交返回：{response or '无响应'}"}
        except (OSError, TimeoutError) as exc:
            raise MobileWindowError(f"无法连接固定尺寸签到窗口：{exc}") from exc
