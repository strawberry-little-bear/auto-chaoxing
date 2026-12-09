"""学习通滑块验证码自动求解（参考 ChaoxingSignFaker 的实现）。

流程：
1. ``get_conf`` 拿到时间戳 ``t``；
2. 按 App 端的算法本地构造 ``captchaKey`` / ``iv`` / ``token``，
   调 ``get/verification/image`` 拿到滑块背景图（shadeImage）；
3. 用 ONNX 模型（captcha.ort，YOLO 结构）预测缺口位置；
4. 带 ``textClickArr`` 提交 ``check/verification/result``，换回 ``validate``；
5. 把 ``validate`` 加进签到提交参数。

App 端构造（ChaoxingSigner.getCaptchaImageV2）：
    captchaKey = md5(f"{t}{uuid}")
    iv         = md5(f"{captchaId}{type}{now_ms}{uuid}")
    token      = md5(f"{t}{captchaId}{type}{captchaKey}") + ":" + str(t + 300000)
"""

import json
import time
import uuid
from pathlib import Path
from typing import Any

import httpx

from .config import CAPTCHA_MODEL_PATH


class CaptchaError(RuntimeError):
    pass


CAPTCHA_ID = "Qt9FIw9o4pwRjOyqM6yizZBh682qN2TU"
URL_CAPTCHA_CONF = "https://captcha.chaoxing.com/captcha/get/conf"
URL_CAPTCHA_IMAGE = "https://captcha.chaoxing.com/captcha/get/verification/image"
URL_CAPTCHA_RESULT = "https://captcha.chaoxing.com/captcha/check/verification/result"

# ChaoxingSignFaker CaptchaHandlerDialog 中的滑块换算：
#   normalized = (sliderPosition / sliderMax) * 280 - 8
# 模型给出的是背景图上的像素 x，官方滑块轨道 -8 ~ 272（共 280 单位），
# 因此把像素 x 换算到同一坐标系后直接提交。
TRACK_RANGE = 280.0
TRACK_OFFSET = 8.0

# 模型输出最多保留一个缺口框；App 端 EDGE_OFFSET=4。
MODEL_INPUT_SIZE = 640
SCORE_THRESHOLD = 0.25
NMS_IOU_THRESHOLD = 0.45
EDGE_OFFSET = 4


def _md5_hex(value: str) -> str:
    import hashlib

    return hashlib.md5(value.encode("utf-8")).hexdigest()


def _strip_callback(body: str) -> str:
    return body.replace("cx_captcha_function(", "").rstrip(");").rstrip(")")


class CaptchaSolver:
    """一次实例对应一次验证码会话（token/captchaKey/iv 绑定同一张图）。"""

    def __init__(self, http: httpx.Client, referer: str) -> None:
        self.http = http
        self.referer = referer
        self.token = ""
        self.captcha_key = ""
        self.iv = ""
        self.shade_image_url = ""
        self.cutout_image_url = ""

    # -- step 1: conf ------------------------------------------------------

    def get_conf(self) -> int:
        response = self.http.get(
            URL_CAPTCHA_CONF,
            params={"callback": "cx_captcha_function", "captchaId": CAPTCHA_ID, "_": int(time.time() * 1000)},
            headers={"Referer": self.referer},
        )
        response.raise_for_status()
        payload = json.loads(_strip_callback(response.text))
        t = payload.get("t")
        if not isinstance(t, int):
            raise CaptchaError("获取验证码配置失败")
        return t

    # -- step 2: image -----------------------------------------------------

    def load_image(self) -> None:
        t = self.get_conf()
        captcha_type = "slide"
        self.captcha_key = _md5_hex(f"{t}{uuid.uuid4()}")
        self.iv = _md5_hex(f"{CAPTCHA_ID}{captcha_type}{int(time.time() * 1000)}{uuid.uuid4()}")
        self.token = f"{_md5_hex(f'{t}{CAPTCHA_ID}{captcha_type}{self.captcha_key}')}:{t + 300000}"
        response = self.http.get(
            URL_CAPTCHA_IMAGE,
            params={
                "callback": "cx_captcha_function",
                "captchaId": CAPTCHA_ID,
                "type": captcha_type,
                "version": "1.1.20",
                "captchaKey": self.captcha_key,
                "token": self.token,
                "referer": self.referer,
                "iv": self.iv,
                "_": int(time.time() * 1000),
            },
            headers={"Referer": self.referer},
        )
        response.raise_for_status()
        payload = json.loads(_strip_callback(response.text))
        image = payload.get("imageVerificationVo") or {}
        # 校验必须使用服务端在图片响应里返回的 token，而不是我们本地构造的。
        server_token = str(payload.get("token") or "").strip()
        if server_token:
            self.token = server_token
        self.shade_image_url = str(image.get("shadeImage") or "")
        self.cutout_image_url = str(image.get("cutoutImage") or "")
        if not self.shade_image_url:
            raise CaptchaError("获取滑块图片失败")

    # -- step 3: predict ---------------------------------------------------

    def _download_shade_image(self) -> bytes:
        response = self.http.get(self.shade_image_url, headers={"Referer": self.referer})
        response.raise_for_status()
        return response.content

    def predict_slider_x(self) -> int | None:
        """用 ONNX 模型预测缺口在背景图上的像素 x 坐标。"""
        image_bytes = self._download_shade_image()
        offset = _predict_offset_onnx(image_bytes)
        return offset

    # -- step 4: check -----------------------------------------------------

    def check(self, x_position: float) -> str | None:
        """提交滑块位置；通过时返回 validate，失败返回 None。"""
        text_click_arr = json.dumps([{"x": int(round(x_position))}], separators=(",", ":"))
        response = self.http.get(
            URL_CAPTCHA_RESULT,
            params={
                "callback": "cx_captcha_function",
                "captchaId": CAPTCHA_ID,
                "type": "slide",
                "token": self.token,
                "textClickArr": text_click_arr,
                "coordinate": "[]",
                "runEnv": "10",
                "version": "1.1.20",
                "t": "a",
                "iv": self.iv,
                "_": int(time.time() * 1000),
            },
            headers={"Referer": self.referer},
        )
        response.raise_for_status()
        payload = json.loads(_strip_callback(response.text))
        if payload.get("error") == 1:
            # "verification error[cc]" 是位置错误的普通失败；返回 None 让上层
            # 重试，其他错误码仍然抛出。
            message = str(payload.get("msg") or "")
            if "verification error" in message:
                return None
            raise CaptchaError(message or "验证码校验失败")
        if not payload.get("result"):
            return None
        extra = payload.get("extraData")
        if isinstance(extra, str):
            extra = json.loads(extra.replace('\\"', '"'))
        validate = str((extra or {}).get("validate") or "")
        return validate or None

    def solve(self, max_attempts: int = 4) -> str:
        """加载图片 → 预测 → 校验，失败自动刷新重试。

        参考实现的坐标换算（CaptchaHandlerDialog）：
            normalized = (sliderPosition / sliderMax) * 280 - 8
        其中 sliderPosition 是滑块在 (容器宽 - 56px) 轨道上的像素位置。
        等价地，背景图 320px 宽上的缺口 x 映射为：
            track = x / 320 * 280 - 8
        官方脚本注释里还有 "(-8 ~ 272) + 28" 的偏移写法，含义是
        滑块自身宽 56、拼块悬出 28 时提交坐标 = 图上 x + 28。
        这里按次序尝试这几种映射，命中即返回。
        """
        last_error: CaptchaError | None = None
        for _ in range(max_attempts):
            self.load_image()
            offset = self.predict_slider_x()
            if offset is None:
                last_error = CaptchaError("模型未能识别滑块缺口位置")
                continue
            for position in self._candidate_positions(offset):
                validate = self.check(position)
                if validate:
                    return validate
        raise last_error or CaptchaError("滑块验证未通过")

    def _candidate_positions(self, offset: int) -> list[float]:
        """把背景图像素坐标换算成提交用的滑块轨道坐标。

        参考实现（CaptchaHandlerDialog）：
            normalized = (sliderPosition / sliderMax) * 280 - 8
        其中 sliderPosition 是拼块左缘在 320px 容器中的像素位置，
        sliderMax = 320 - 56 = 264。模型给出的 x 是缺口左缘，
        拼块左缘对齐缺口左缘，因此 sliderPosition = x。
        其余映射作为兜底依次尝试。
        """
        image_width = 320.0
        slider_max = image_width - 56.0
        return [
            offset / slider_max * TRACK_RANGE - TRACK_OFFSET,
            float(offset),
            offset + 28,
            offset * TRACK_RANGE / image_width - TRACK_OFFSET,
        ]


# -- ONNX 预测（懒加载，模型缺失或 onnxruntime 不可用时退化为不可用） ----------

_session_cache: Any = None
_session_error: str = ""


def _get_onnx_session():
    global _session_cache, _session_error
    if _session_cache is not None:
        return _session_cache
    if _session_error:
        return None
    try:
        import onnxruntime as ort  # type: ignore

        model = Path(CAPTCHA_MODEL_PATH)
        if not model.is_file():
            _session_error = f"模型文件不存在：{model}"
            return None
        # 优先 DML（Windows GPU）；该模型是 ORT 格式且含 MatMul-int8 注意力，
        # CPU EP 在 1.20.x 无法实现该算子，DML EP 可以。
        try:
            _session_cache = ort.InferenceSession(
                str(model), providers=["DmlExecutionProvider", "CPUExecutionProvider"]
            )
        except Exception:
            _session_cache = ort.InferenceSession(
                str(model), providers=["CPUExecutionProvider"]
            )
        return _session_cache
    except Exception as exc:  # onnxruntime 未安装或模型损坏
        _session_error = str(exc)
        return None


def _predict_offset_onnx(image_bytes: bytes) -> int | None:
    session = _get_onnx_session()
    if session is None:
        return None
    import io

    import numpy as np  # type: ignore
    from PIL import Image  # type: ignore

    try:
        image = Image.open(io.BytesIO(image_bytes)).convert("RGB")
    except Exception:
        return None
    # 按模型要求 pad 成正方形再缩放到 640。
    width, height = image.size
    side = max(width, height)
    padded = Image.new("RGB", (side, side), (0, 0, 0))
    padded.paste(image, (0, 0))
    scaled = padded.resize((MODEL_INPUT_SIZE, MODEL_INPUT_SIZE))
    array = np.asarray(scaled, dtype=np.float32) / 255.0  # HWC
    tensor = array.transpose(2, 0, 1)[np.newaxis, ...]  # 1x3x640x640
    output = session.run(None, {"images": tensor})[0][0]  # [5, N]
    center_xs, center_ys, widths, heights, scores = output[0], output[1], output[2], output[3], output[4]
    candidates = []
    for index in range(len(scores)):
        if scores[index] < SCORE_THRESHOLD:
            continue
        candidates.append((
            center_xs[index] - widths[index] / 2,
            center_ys[index] - heights[index] / 2,
            widths[index],
            heights[index],
            scores[index],
        ))
    kept = _non_max_suppression(candidates)
    if not kept:
        return None
    best = max(kept, key=lambda item: item[4])
    x = best[0]
    return int(x * side / MODEL_INPUT_SIZE - EDGE_OFFSET + 0.5)


def _non_max_suppression(detections: list[tuple[float, float, float, float, float]]):
    sorted_items = sorted(detections, key=lambda item: item[4], reverse=True)
    kept: list[tuple[float, float, float, float, float]] = []
    while sorted_items:
        current = sorted_items.pop(0)
        kept.append(current)
        sorted_items = [item for item in sorted_items if _iou(current, item) <= NMS_IOU_THRESHOLD]
    return kept


def _iou(a, b) -> float:
    intersect_w = min(a[0] + a[2], b[0] + b[2]) - max(a[0], b[0])
    intersect_h = min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1])
    if intersect_w <= 0 or intersect_h <= 0:
        return 0.0
    intersection = intersect_w * intersect_h
    union = a[2] * a[3] + b[2] * b[3] - intersection
    return intersection / union if union else 0.0


def captcha_available() -> bool:
    return _get_onnx_session() is not None


def captcha_unavailable_reason() -> str:
    _get_onnx_session()
    return _session_error
