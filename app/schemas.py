from pydantic import BaseModel, Field


class AccountIn(BaseModel):
    username: str = Field(min_length=1, max_length=128)
    password: str = Field(min_length=1, max_length=256)


class SettingsIn(BaseModel):
    poll_interval: int = Field(default=60, ge=30, le=3600)
    course_filter: str = Field(default="", max_length=100)
    auto_sign: bool = True
    auto_homework: bool = True
    require_sign_approval: bool = False
    auto_answer: bool = False
    auto_quiz: bool = True
    allow_quiz_submit: bool = False
    auto_quiz_submit: bool = False
    ai_provider: str = Field(default="openai-compatible", max_length=40)
    ai_base_url: str = Field(default="http://127.0.0.1:8317/v1", max_length=500)
    ai_api_key: str = Field(default="", max_length=500)
    ai_model: str = Field(default="gpt-4o-mini", max_length=200)
    latitude: float = Field(default=-1, ge=-90, le=90)
    longitude: float = Field(default=-1, ge=-180, le=180)
    address: str = Field(default="", max_length=200)
    sign_name: str = Field(default="", max_length=100)


class CoursePatch(BaseModel):
    enabled: bool


class AnswerIn(BaseModel):
    answers: dict[str, str]


class SignIn(BaseModel):
    sign_code: str = Field(default="", max_length=32)
    enc: str = Field(default="", max_length=4096)
    use_location: bool = False
    latitude: float | None = Field(default=None, ge=-90, le=90)
    longitude: float | None = Field(default=None, ge=-180, le=180)
    address: str | None = Field(default=None, max_length=200)
