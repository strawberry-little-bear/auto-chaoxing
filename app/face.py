"""学习通人脸签到流程（参考 ChaoxingSignFaker 的设备签名实现）。

思路不是“打开摄像头拍照上传”，而是：

1. 用学习通 App 的身份（App UA + RSA 加密的设备信息）在 sso 上换取 ``clientId``；
2. ``clientId`` 是服务端用私钥签名的设备凭据，用内置公钥解开得到 ``cxcid`` 和 ``sc``；
3. 用账号里已存的人脸照片 ID（``currentFaceId``）调用 ``check-face-result``，
   提交 ``LiveDetectionStatus=1``（活体检测通过）、``collectStatus=1``（采集完成）
   加上设备签名 ``signToken``（cxcid + sc + MD5），换回 ``faceEnc``；
4. 把 ``currentFaceId`` / ``faceEnc`` / ``faceCode`` 带进签到请求。
"""

import base64
import hashlib
import json
import time
import uuid
from typing import Any

import httpx
from Crypto.Cipher import AES, PKCS1_v1_5
from Crypto.PublicKey import RSA
from Crypto.Util.Padding import pad


class FaceError(RuntimeError):
    pass


# ChaoxingSignFaker 内置的学习通设备信息公钥（1024 位 RSA，DER SPKI 的 Base64）。
DEVICE_INFO_PUBLIC_KEY = (
    "MIGfMA0GCSqGSIb3DQEBAQUAA4GNADCBiQKBgQC79d8Ot0hCbxxSISC6x8SCwTBspFSzlLKHJUYqoFNu1"
    "TSRaw4hEYkOnvEaL1VyoxV6HXcDrzwYvaFZaZaPQPFnfCHZy5dQwxcmifgSHqS+oKXw40Ys4cVIqnU5d9"
    "0S7EWSRdBglX489jlqVaNcQSkDx2TYmC+DbAq9FV/BU09ISQIDAQAB"
)
RSA_PLAIN_BLOCK_SIZE = 117

# 学习通 App（com.chaoxing.mobile）的客户端身份。
APP_PACKAGE_NAME = "com.chaoxing.mobile"
APP_VERSION_NAME = "6.7.5"
APP_VERSION_CODE = "10941"
APP_PRODUCT_ID = "3"
APP_API_VERSION = "314"
APP_SIGNATURE_DIGEST = "1e27068798b6697821abbeb44a17da5483c4fb7fad7b9ce7890465ed04d0cbe0"
UA_SCHILD_SALT = "ipL$TkeiEmfy1gTXb2XHrdLN0a@7c^vu"

# App 登录口令传输密钥（AES-CBC，IV 与密钥相同）。
TRANSFER_KEY = b"u2oh6Vu^HWe4_AES"

URL_LOGIN = "https://passport2.chaoxing.com/fanyalogin"
URL_USER_INFO = "https://sso.chaoxing.com/apis/login/userLogin4Uname.do"
URL_PROFILE_FACE = "https://mobilelearn.chaoxing.com/v2/apis/sign/collectionfilephotoEnc"
URL_CHECK_FACE_RESULT = "https://mobilelearn.chaoxing.com/pptSign/check-face-result"


def _md5_hex(value: str) -> str:
    return hashlib.md5(value.encode("utf-8")).hexdigest()


def _sha256_hex(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def build_user_agent(unique_id: str, device_model: str) -> str:
    """构造学习通 App 的 User-Agent（含 schild 设备签名段）。"""
    core = (
        f"(device:{device_model}) Language/zh_CN {APP_PACKAGE_NAME}/"
        f"ChaoXingStudy_{APP_PRODUCT_ID}_{APP_VERSION_NAME}"
        f"_android_phone_{APP_VERSION_CODE}_{APP_API_VERSION} (@Kalimdor)_{unique_id}"
    )
    schild = _md5_hex(f"(schild:{UA_SCHILD_SALT}) {core}")
    http_agent = f"Dalvik/2.1.0 (Linux; U; Android 13; {device_model} Build/TQ3A.230903.001)"
    return f"{http_agent} (schild:{schild}) {core}"


def build_device_info(unique_id: str, device_model: str, android_id: str, media_drm_id: str) -> dict[str, Any]:
    """构造上传给 sso 的 Android 设备信息（对应 App 的 buildDeviceInfo）。"""
    fingerprint = f"{device_model}/k69v1_64_k4gu/k:13/TQ3A.230903.001/{APP_PACKAGE_NAME}/10941:user/release-keys"
    device_unique_id = _sha256_hex(f"{APP_PACKAGE_NAME}:{android_id}:{fingerprint}")
    return {
        "deviceUniqueId": device_unique_id,
        "cdid": device_unique_id,
        "device_id": device_unique_id,
        "android_id": android_id,
        "mediaDrmId": media_drm_id,
        "oaid": "",
        "platform": "android",
        "os_name": "android",
        "os_ver": "13",
        "os_lang": "zh-CN",
        "brand": "vivo",
        "board": "k69v1_64_k4gu",
        "hardware": "mediatek",
        "model": device_model,
        "cpu_ar": "arm64-v8a,armeabi-v7a,armeabi",
        "app_name": APP_PACKAGE_NAME,
        "app_ver": APP_VERSION_NAME,
        "versionCode": APP_VERSION_CODE,
        "signatures": APP_SIGNATURE_DIGEST,
        "resolution": "1080*2400",
        "dpi": "3.0",
        "time_stamp": int(time.time() * 1000),
    }


def encrypt_device_info(payload: dict[str, Any]) -> str:
    """RSA/ECB/PKCS1Padding 分块加密设备信息 JSON，返回 Base64。"""
    key = RSA.import_key(base64.b64decode(DEVICE_INFO_PUBLIC_KEY))
    cipher = PKCS1_v1_5.new(key)
    plain = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    output = bytearray()
    for offset in range(0, len(plain), RSA_PLAIN_BLOCK_SIZE):
        output += cipher.encrypt(plain[offset:offset + RSA_PLAIN_BLOCK_SIZE])
    return base64.b64encode(bytes(output)).decode("ascii")


def decrypt_client_id(client_id: str) -> dict[str, Any] | None:
    """用公钥解开服务端签发的 clientId（PKCS#1 type-1 填充），失败返回 None。"""
    try:
        encrypted = base64.b64decode(client_id)
        key = RSA.import_key(base64.b64decode(DEVICE_INFO_PUBLIC_KEY))
        block_size = (key.n.bit_length() + 7) // 8
        output = bytearray()
        for offset in range(0, len(encrypted), block_size):
            block = encrypted[offset:offset + block_size]
            value = pow(int.from_bytes(block, "big"), key.e, key.n)
            raw = value.to_bytes(block_size, "big")
            if len(raw) < 3 or raw[0] != 0 or raw[1] != 1:
                return None
            separator = raw.find(b"\x00", 2)
            if separator <= 2:
                return None
            output += raw[separator + 1:]
        return json.loads(output.decode("utf-8"))
    except (ValueError, TypeError, json.JSONDecodeError):
        return None


def encrypt_by_aes(message: str) -> str:
    """App 登录口令的 AES-CBC 加密（密钥与 IV 均为 TRANSFER_KEY）。"""
    cipher = AES.new(TRANSFER_KEY, AES.MODE_CBC, iv=TRANSFER_KEY)
    return base64.b64encode(cipher.encrypt(pad(message.encode("utf-8"), AES.block_size))).decode("ascii")


def build_face_result(object_id: str, cxcid: str, sc: str, cxtime: str | None = None) -> str:
    """构造 check-face-result 的 faceResult 参数（含设备签名 signToken）。"""
    cxtime = cxtime or str(int(time.time() * 1000))
    signed_fields = {
        "currentFaceId": object_id,
        "LiveDetectionStatus": "1",
        "collectStatus": "1",
        "cxtime": cxtime,
        "cxcid": cxcid,
    }
    raw = "".join(f"{name}{signed_fields[name]}" for name in sorted(signed_fields)) + sc
    payload = {
        "currentFaceId": object_id,
        "LiveDetectionStatus": 1,
        "collectStatus": 1,
        "cxtime": cxtime,
        "cxcid": cxcid,
        "signToken": _md5_hex(raw),
    }
    return json.dumps(payload, separators=(",", ":"))


class AppSession:
    """以学习通 App 身份登录的会话：用于获取设备签名和人脸校验凭据。"""

    def __init__(self, username: str, password: str, unique_id: str | None = None, device_model: str | None = None) -> None:
        self.username = username
        self.password = password
        self.unique_id = unique_id or uuid.uuid4().hex
        self.device_model = device_model or "V2309A"
        self.android_id = uuid.uuid4().hex[:16]
        self.media_drm_id = base64.b64encode(uuid.uuid4().bytes + uuid.uuid4().bytes).decode("ascii")
        self.client_id = ""
        self.cxcid = ""
        self.sc = ""
        self.logged_in = False
        self.http = httpx.Client(
            timeout=25,
            follow_redirects=True,
            headers={
                "User-Agent": build_user_agent(self.unique_id, self.device_model),
                "Accept": "application/json, text/plain, */*",
            },
        )

    def close(self) -> None:
        self.http.close()

    def login(self) -> None:
        """用 App 身份执行 fanyalogin，为 sso 接口准备会话 Cookie。"""
        response = self.http.post(
            URL_LOGIN,
            data={
                "fid": "-1",
                "uname": encrypt_by_aes(self.username),
                "password": encrypt_by_aes(self.password),
                "refer": "https://i.chaoxing.com",
                "t": "true",
                "forbidotherlogin": "0",
                "validate": "",
                "doubleFactorLogin": "0",
                "independentId": "0",
                "independentNameId": "0",
            },
            headers={"Referer": "https://passport2.chaoxing.com/"},
        )
        response.raise_for_status()
        try:
            payload = response.json()
        except ValueError as exc:
            raise FaceError("学习通 App 登录返回了非 JSON 内容") from exc
        if payload.get("status") is not True:
            message = str(payload.get("msg2") or payload.get("msg") or "账号或密码错误，或平台要求额外验证")
            raise FaceError(f"学习通 App 登录失败：{message}")
        self.logged_in = True

    def fetch_client_id(self) -> None:
        """提交加密设备信息换取 clientId，并解出 cxcid / sc 设备签名密钥。"""
        device_info = build_device_info(self.unique_id, self.device_model, self.android_id, self.media_drm_id)
        response = self.http.post(
            URL_USER_INFO,
            data={"data": encrypt_device_info(device_info)},
            headers={"Referer": "https://sso.chaoxing.com/"},
        )
        response.raise_for_status()
        try:
            payload = response.json()
        except ValueError as exc:
            raise FaceError("获取 clientId 失败：学习通返回了非 JSON 内容") from exc
        message = payload.get("msg") if isinstance(payload, dict) else None
        client_id = str((message or {}).get("clientId") or "").strip()
        if not client_id:
            raise FaceError("获取 clientId 失败：学习通未返回设备标识，请确认账号已在 App 端可正常登录")
        device = decrypt_client_id(client_id)
        if not device or not device.get("cid") or not device.get("sc"):
            raise FaceError("clientId 无法解出设备签名密钥（cxcid/sc）")
        self.client_id = client_id
        self.cxcid = str(device["cid"])
        self.sc = str(device["sc"])

    def profile_face_id(self) -> str:
        """读取账号里已存的人脸照片 ID（collectionfilephotoEnc → oldObjectId）。"""
        response = self.http.get(
            URL_PROFILE_FACE,
            params={"DB_STRATEGY": "DEFAULT"},
            headers={"Referer": "https://mobilelearn.chaoxing.com/"},
        )
        response.raise_for_status()
        try:
            payload = response.json()
        except ValueError as exc:
            raise FaceError("读取人脸照片 ID 失败：学习通返回了非 JSON 内容") from exc
        data = payload.get("data") if isinstance(payload, dict) else None
        object_id = str((data or {}).get("oldObjectId") or "").strip()
        if not object_id:
            raise FaceError("账号中还没有采集人脸照片，请先在学习通 App 中完成一次人脸采集")
        return object_id

    def check_face_result(self, object_id: str, active_id: str, referer: str) -> tuple[str, str]:
        """提交活体检测结果换取 faceEnc / faceCode。"""
        face_result = build_face_result(object_id, self.cxcid, self.sc)
        response = self.http.get(
            URL_CHECK_FACE_RESULT,
            params={
                "DB_STRATEGY": "PRIMARY_KEY",
                "STRATEGY_PARA": "activeId",
                "activeId": str(active_id),
                "faceResult": face_result,
            },
            headers={"Referer": referer},
        )
        response.raise_for_status()
        try:
            payload = response.json()
        except ValueError as exc:
            raise FaceError("获取 faceEnc 失败：学习通返回了非 JSON 内容") from exc
        enc = str((payload or {}).get("enc") or "").strip()
        if not enc:
            code = str((payload or {}).get("code") or "")
            detail = json.dumps(payload, ensure_ascii=False)[:200]
            if code == "CFR006":
                raise FaceError("人脸签名校验失败（CFR006）：设备签名未被平台接受，无法换取 faceEnc")
            if code == "CFR007":
                raise FaceError("人脸校验会话不匹配（CFR007）：当前会话没有先打开签到页，请重试")
            raise FaceError(f"获取 faceEnc 失败：{detail or '学习通未返回人脸凭据'}")
        return enc, str(payload.get("code") or "")
