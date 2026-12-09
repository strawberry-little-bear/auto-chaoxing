from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
DATABASE_PATH = DATA_DIR / "auto-chaoxing.db"
CAPTCHA_MODEL_PATH = DATA_DIR / "models" / "captcha.ort"
STATIC_DIR = BASE_DIR / "static"
HOST = "127.0.0.1"
PORT = 8765
