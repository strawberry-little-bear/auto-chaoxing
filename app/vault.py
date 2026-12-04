import json
from pathlib import Path

from cryptography.fernet import Fernet

from .config import DATA_DIR

_CREDENTIALS = DATA_DIR / "credentials.enc"
_KEY = DATA_DIR / ".vault-key"


class VaultError(RuntimeError):
    pass


def _key_path() -> Path:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    if not _KEY.exists():
        _KEY.write_bytes(Fernet.generate_key())
        try:
            _KEY.chmod(0o600)
        except OSError:
            pass
    return _KEY


def save_credentials(username: str, password: str) -> None:
    if not username or not password:
        raise VaultError("账号和密码不能为空")
    key = _key_path().read_bytes()
    cipher = Fernet(key)
    _CREDENTIALS.write_bytes(cipher.encrypt(json.dumps({
        "username": username,
        "password": password,
    }).encode("utf-8")))
    try:
        _CREDENTIALS.chmod(0o600)
    except OSError:
        pass


def load_credentials() -> tuple[str, str] | None:
    if not _CREDENTIALS.exists():
        return None
    try:
        payload = json.loads(Fernet(_key_path().read_bytes()).decrypt(_CREDENTIALS.read_bytes()))
        return payload["username"], payload["password"]
    except (OSError, KeyError, ValueError, json.JSONDecodeError) as exc:
        raise VaultError("凭据文件无法读取，请重新保存账号") from exc


def delete_credentials() -> None:
    _CREDENTIALS.unlink(missing_ok=True)
