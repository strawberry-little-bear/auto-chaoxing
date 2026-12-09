import json
import os
import re
import threading
import time
from datetime import datetime, timezone
from typing import Any

from apscheduler.schedulers.background import BackgroundScheduler
from fastapi import HTTPException

from .chaoxing import ChaoxingClient, ChaoxingError, parse_qr_payload
from .database import db, get_settings, log, set_settings
from .face import FaceError
from .mobile_window import MobileWindowError, open_mobile_sign_window
from .vault import load_credentials

DEFAULT_SETTINGS = {
    "poll_interval": 60,
    "auto_sign": True,
    "auto_homework": True,
    "require_sign_approval": False,
    "auto_answer": False,
    "auto_quiz": True,
    "allow_quiz_submit": False,
    "auto_quiz_submit": False,
    "ai_provider": "openai-compatible",
    "ai_base_url": "http://127.0.0.1:8317/v1",
    "ai_api_key": "",
    "ai_model": "gpt-4o-mini",
    "latitude": -1,
    "longitude": -1,
    "address": "",
    "sign_name": "",
}


def _answer_needs_review(value: Any) -> bool:
    answer = str(value or "").strip().lower()
    return not answer or any(marker in answer for marker in (
        "需核对", "需要核对", "无法确定", "不能确定", "不确定", "无法判断", "不能判断",
        "无法作答", "无法回答", "不知道", "不清楚", "存疑", "可能是", "uncertain", "unsure",
        "not sure", "cannot determine", "unable to determine", "unknown",
    ))


class AutomationService:
    def __init__(self) -> None:
        self.client = ChaoxingClient()
        self.lock = threading.RLock()
        self.scheduler = BackgroundScheduler(daemon=True)
        self.running = False
        self.last_sync = ""
        self.last_error = ""
        self._login_failed = False
        self._cooldown_until = 0.0

    @property
    def settings(self) -> dict:
        values = get_settings()
        return {
            key: (values.get(key, default) if key not in ("auto_sign", "auto_homework", "require_sign_approval", "auto_answer", "auto_quiz", "allow_quiz_submit", "auto_quiz_submit")
                  else values.get(key, str(default)).lower() == "true")
            for key, default in DEFAULT_SETTINGS.items()
        }

    def save_account(self, username: str, password: str) -> dict:
        from .vault import save_credentials

        with self.lock:
            self.client = ChaoxingClient()
            self._login_failed = False
            result = self.client.login(username, password)
            save_credentials(username, password)
            set_settings({"sign_name": result["name"]})
            return result

    def account(self) -> dict:
        credentials = load_credentials()
        if credentials and not self.client.authenticated and not self._login_failed:
            try:
                self.client.login(*credentials)
            except Exception:
                self._login_failed = True
        return {
            "configured": credentials is not None,
            "username": credentials[0] if credentials else "",
            "authenticated": self.client.authenticated,
            "name": self.client.name,
            "uid": self.client.uid,
        }

    def remove_account(self) -> None:
        from .vault import delete_credentials

        with self.lock:
            delete_credentials()
            self.client = ChaoxingClient()
            with db() as conn:
                conn.execute("DELETE FROM activities")
                conn.execute("DELETE FROM homework")
                conn.execute("DELETE FROM answers")
                conn.execute("DELETE FROM quizzes")
                conn.execute("DELETE FROM quiz_answers")
                conn.execute("DELETE FROM courses")

    def sync_courses(self) -> list[dict]:
        with self.lock:
            courses = self.client.courses()
            with db() as conn:
                for course in courses:
                    conn.execute(
                        "INSERT INTO courses(course_id, class_id, name, teacher) VALUES (?, ?, ?, ?) "
                        "ON CONFLICT(course_id, class_id) DO UPDATE SET name=excluded.name, teacher=excluded.teacher",
                        (course["course_id"], course["class_id"], course["name"], course["teacher"]),
                    )
            self.last_sync = datetime.now(timezone.utc).replace(tzinfo=None).isoformat(timespec="seconds")
            self.last_error = ""
            log("INFO", f"同步到 {len(courses)} 门课程")
            return courses

    def selected_courses(self) -> list[dict]:
        with db() as conn:
            return [dict(row) for row in conn.execute("SELECT * FROM courses WHERE enabled=1 ORDER BY name")]

    def patch_course(self, course_db_id: int, enabled: bool) -> None:
        with db() as conn:
            cursor = conn.execute("UPDATE courses SET enabled=? WHERE id=?", (int(enabled), course_db_id))
            if cursor.rowcount == 0:
                raise HTTPException(404, "课程不存在")

    @staticmethod
    def _quiz_submitted(detail: dict, local_status: str = "") -> bool:
        """Keep a submitted quiz from being downgraded by a stale activity response."""
        if local_status == "submitted" or detail.get("submitted_to_platform"):
            return True
        for key in ("if_signed", "isSubmitted", "is_submit", "submitted", "hasAnswered"):
            value = detail.get(key)
            if value is True or str(value).lower() in {"1", "true", "yes", "已提交", "已完成"}:
                return True
        for key in ("answerStatus", "answer_status", "submitStatus", "submit_status", "answerState"):
            value = detail.get(key)
            if isinstance(value, str) and any(token in value for token in ("已提交", "已完成", "已答题", "submitted", "completed")):
                return True
            if key == "answerStatus" and str(value).strip() in {"3", "4"}:
                return True
        return False

    def scan_once(self) -> dict:
        result = {"new_signs": 0, "new_homework": 0, "new_quizzes": 0, "sign_results": [], "errors": []}
        if time.time() < self._cooldown_until:
            result["errors"].append("平台请求过于频繁，暂时停止扫描")
            return result
        if not self.client.authenticated:
            try:
                credentials = load_credentials()
                if not credentials:
                    return result
                self.client.login(*credentials)
            except Exception as exc:
                result["errors"].append(str(exc))
                return result
        try:
            self.sync_courses()
        except ChaoxingError as exc:
            result["errors"].append(str(exc))
            if "频繁" in str(exc):
                self._cooldown_until = time.time() + 900
            self.last_error = str(exc)
            return result
        settings = self.settings
        courses = self.selected_courses()
        for course in courses:
            try:
                activities = self.client.activities(course["course_id"], course["class_id"])
                for activity in activities:
                    if activity["kind"] in ("课堂小测", "随堂练习"):
                        if not settings["auto_quiz"]:
                            continue
                        detail = dict(activity["detail"])
                        detail["kind"] = activity["kind"]
                        quiz = {
                            "quiz_id": f"activity:{activity['active_id']}",
                            "course_id": course["course_id"], "class_id": course["class_id"],
                            "title": activity["title"], "status": "submitted" if self._quiz_submitted(detail) else "pending",
                            "deadline": str(detail.get("end_time") or ""), "url": detail.get("url") or "", "detail": detail,
                        }
                        with db() as conn:
                            existing = conn.execute(
                                "SELECT status, detail FROM quizzes WHERE quiz_id=? AND course_id=? AND class_id=?",
                                (quiz["quiz_id"], quiz["course_id"], quiz["class_id"]),
                            ).fetchone()
                            old_detail = json.loads(existing["detail"] or "{}") if existing else {}
                            if self._quiz_submitted(old_detail, existing["status"] if existing else ""):
                                quiz["status"] = "submitted"
                            merged_detail = dict(old_detail)
                            merged_detail.update(quiz["detail"])
                            if old_detail.get("submitted_to_platform"):
                                merged_detail["submitted_to_platform"] = True
                            conn.execute(
                                "INSERT INTO quizzes(quiz_id, course_id, class_id, title, status, deadline, url, detail) "
                                "VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(quiz_id, course_id, class_id) DO UPDATE SET "
                                "title=excluded.title, status=excluded.status, deadline=excluded.deadline, url=excluded.url, detail=excluded.detail",
                                (quiz["quiz_id"], quiz["course_id"], quiz["class_id"], quiz["title"], quiz["status"],
                                 quiz["deadline"], quiz["url"], json.dumps(merged_detail, ensure_ascii=False)),
                            )
                        if quiz["status"] == "pending":
                            result["new_quizzes"] += 1
                            self._auto_process_quiz(quiz, settings)
                        continue
                    with db() as conn:
                        existing = conn.execute("SELECT detail FROM activities WHERE active_id=?", (activity["active_id"],)).fetchone()
                        detail_payload = dict(activity["detail"])
                        if existing:
                            old_detail = json.loads(existing["detail"] or "{}")
                            if old_detail.get("message") and not detail_payload.get("message"):
                                detail_payload["message"] = old_detail["message"]
                        conn.execute(
                            "INSERT INTO activities(active_id, course_id, class_id, title, kind, detail) "
                            "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(active_id) DO UPDATE SET "
                            "title=excluded.title, kind=excluded.kind, detail=excluded.detail",
                            (activity["active_id"], activity["course_id"], activity["class_id"],
                             activity["title"], activity["kind"], json.dumps(detail_payload, ensure_ascii=False)),
                        )
                        row = conn.execute("SELECT status FROM activities WHERE active_id=?", (activity["active_id"],)).fetchone()
                    if row["status"] != "pending":
                        continue
                    result["new_signs"] += 1
                    detail = activity["detail"]
                    auto_params: dict[str, Any] | None = {}
                    if detail.get("other_id") == 2:
                        qr_payload = parse_qr_payload(str(detail.get("url") or detail.get("enc") or ""))
                        if not qr_payload["enc"] or (qr_payload["active_id"] and str(qr_payload["active_id"]) != str(activity["active_id"])):
                            auto_params = None
                        else:
                            auto_params = {"enc": qr_payload["enc"]}
                    elif detail.get("other_id") == 5:
                        sign_code = str(detail.get("sign_code") or "").strip()
                        auto_params = {"sign_code": sign_code} if sign_code else None
                    requires_human_verification = bool(
                        detail.get("requires_captcha")
                        or detail.get("blocks_automation")
                    )
                    can_auto_sign = (
                        settings["auto_sign"]
                        and not settings["require_sign_approval"]
                        and not requires_human_verification
                        and auto_params is not None
                        and detail.get("other_id") in (0, 2, 4, 5)
                    )
                    if requires_human_verification:
                        # 防作弊/滑块活动：自动走页面内流程（注入位置/人脸凭据＋
                        # 自动解滑块），不需要人工再点“人工验证”。
                        if not (settings["auto_sign"] and not settings["require_sign_approval"]):
                            self._set_activity_status(activity["active_id"], "failed", "需要人工完成安全验证")
                            log("WARNING", f"{activity['title']}：需要人工完成安全验证，已暂停自动提交")
                            continue
                        log("INFO", f"{activity['title']}：检测到滑块/防作弊，启动页面内自动签到")
                        try:
                            result_item = self._auto_complete_sign(activity, detail)
                            if result_item.get("status") == "success":
                                self._set_activity_status(activity["active_id"], "success", result_item.get("message", "签到成功"))
                                result["sign_results"].append(f"{activity['title']}：{result_item.get('message', '签到成功')}")
                            else:
                                self._set_activity_status(activity["active_id"], "failed", result_item.get("message", "签到失败"))
                                result["errors"].append(str(result_item.get("message", "签到失败")))
                        except (ChaoxingError, FaceError, MobileWindowError) as exc:
                            message = str(exc)
                            self._set_activity_status(activity["active_id"], "failed", message)
                            result["errors"].append(message)
                            log("WARNING", f"{activity['title']}：{message}")
                    elif can_auto_sign:
                        try:
                            message = self.client.sign(
                                activity,
                                use_location=bool(detail.get("requires_location")),
                                **(auto_params or {}),
                            )
                            self._set_activity_status(activity["active_id"], "success", message)
                            result["sign_results"].append(f"{activity['title']}：{message}")
                            log("INFO", f"{course['name']} {activity['title']}：{message}")
                        except ChaoxingError as exc:
                            self._set_activity_status(activity["active_id"], "failed", str(exc))
                            result["errors"].append(str(exc))
                            log("WARNING", f"{activity['title']}：{exc}")
                        except FaceError as exc:
                            self._set_activity_status(activity["active_id"], "failed", f"人脸签到凭据获取失败：{exc}")
                            result["errors"].append(str(exc))
                            log("WARNING", f"{activity['title']}：人脸签到凭据获取失败：{exc}")
                if settings["auto_homework"]:
                    works = self.client.homework_list(course)
                    for work in works:
                        with db() as conn:
                            conn.execute(
                                "INSERT INTO homework(work_id, course_id, class_id, title, status, deadline, url, detail) "
                                "VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(work_id, course_id, class_id) DO UPDATE SET "
                                "title=excluded.title, status=excluded.status, deadline=excluded.deadline, url=excluded.url",
                                (work["work_id"], work["course_id"], work["class_id"], work["title"], work["status"],
                                 work["deadline"], work["url"], json.dumps(work["detail"], ensure_ascii=False)),
                            )
                        if work["status"] == "pending":
                            result["new_homework"] += 1
                            if settings["auto_answer"] and (settings.get("ai_api_key") or os.environ.get("OPENAI_API_KEY") or os.environ.get("ANTHROPIC_API_KEY")):
                                with db() as conn:
                                    saved = conn.execute(
                                        "SELECT id, detail FROM homework WHERE work_id=? AND course_id=? AND class_id=?",
                                        (work["work_id"], work["course_id"], work["class_id"]),
                                    ).fetchone()
                                    has_answer = conn.execute("SELECT 1 FROM answers WHERE homework_id=? LIMIT 1", (saved["id"],)).fetchone()
                                if not has_answer and not json.loads(saved["detail"]).get("auto_draft_attempted"):
                                    try:
                                        self.generate_answers(saved["id"])
                                    except HTTPException as exc:
                                        with db() as conn:
                                            detail = json.loads(saved["detail"])
                                            detail["auto_draft_attempted"] = True
                                            conn.execute("UPDATE homework SET detail=? WHERE id=?", (json.dumps(detail, ensure_ascii=False), saved["id"]))
                                        log("WARNING", f"作业 {work['title']} AI 草稿生成失败：{exc.detail}")
                if settings["auto_quiz"]:
                    quizzes = self.client.quizzes(course)
                    for quiz in quizzes:
                        with db() as conn:
                            conn.execute(
                                "INSERT INTO quizzes(quiz_id, course_id, class_id, title, status, deadline, url, detail) "
                                "VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(quiz_id, course_id, class_id) DO UPDATE SET "
                                "title=excluded.title, status=excluded.status, deadline=excluded.deadline, url=excluded.url",
                                (quiz["quiz_id"], quiz["course_id"], quiz["class_id"], quiz["title"], quiz["status"],
                                 quiz["deadline"], quiz["url"], json.dumps(quiz["detail"], ensure_ascii=False)),
                            )
                        if quiz["status"] == "pending":
                            result["new_quizzes"] += 1
                            self._auto_process_quiz(quiz, settings)
            except ChaoxingError as exc:
                result["errors"].append(f"{course['name']}：{exc}")
                if "频繁" in str(exc):
                    self._cooldown_until = time.time() + 900
                log("WARNING", f"{course['name']}：{exc}")
        self.last_error = "；".join(result["errors"][:3])
        return result

    def _auto_process_quiz(self, quiz: dict, settings: dict) -> None:
        if not settings["auto_answer"]:
            return
        with self.lock:
            with db() as conn:
                saved = conn.execute(
                    "SELECT id, status, detail FROM quizzes WHERE quiz_id=? AND course_id=? AND class_id=?",
                    (quiz["quiz_id"], quiz["course_id"], quiz["class_id"]),
                ).fetchone()
                if not saved or saved["status"] != "pending":
                    return
                has_answer = conn.execute("SELECT 1 FROM quiz_answers WHERE quiz_id=? LIMIT 1", (saved["id"],)).fetchone()
            if has_answer or json.loads(saved["detail"] or "{}").get("auto_draft_attempted"):
                return
            try:
                generated = self.generate_quiz_answers(saved["id"])
            except (HTTPException, ChaoxingError) as exc:
                with db() as conn:
                    current = conn.execute("SELECT detail FROM quizzes WHERE id=?", (saved["id"],)).fetchone()
                    detail = json.loads(current["detail"] or "{}")
                    detail["auto_draft_attempted"] = True
                    conn.execute("UPDATE quizzes SET detail=? WHERE id=?", (json.dumps(detail, ensure_ascii=False), saved["id"]))
                log("WARNING", f"课堂小测 {quiz['title']} AI 草稿生成失败：{getattr(exc, 'detail', str(exc))}")
                return
            answers = generated["answers"]
            with db() as conn:
                current = conn.execute("SELECT detail FROM quizzes WHERE id=?", (saved["id"],)).fetchone()
            detail = json.loads(current["detail"] or "{}")
            items = detail.get("question_items") or []
            review_questions = [str(item.get("number")) for item in items if _answer_needs_review(answers.get(str(item.get("number"))))]
            if not items or review_questions:
                detail["ai_review_required"] = True
                detail["ai_review_questions"] = review_questions
                detail["ai_review_notice"] = datetime.now(timezone.utc).isoformat(timespec="microseconds")
                with db() as conn:
                    conn.execute("UPDATE quizzes SET detail=? WHERE id=?", (json.dumps(detail, ensure_ascii=False), saved["id"]))
                log("WARNING", f"课堂小测 {quiz['title']} AI 草稿不完整或需要核对，未自动提交")
                return
            if not (settings["allow_quiz_submit"] and settings["auto_quiz_submit"]):
                return
            try:
                self.submit_quiz_answers(saved["id"], answers, automated=True)
            except HTTPException as exc:
                log("WARNING", f"课堂小测 {quiz['title']} 自动提交失败：{exc.detail}")

    def _set_activity_status(self, active_id: str, status: str, message: str) -> None:
        with db() as conn:
            detail = conn.execute("SELECT detail FROM activities WHERE active_id=?", (active_id,)).fetchone()
            payload = json.loads(detail["detail"] or "{}")
            payload["message"] = message
            conn.execute("UPDATE activities SET status=?, detail=? WHERE active_id=?", (status, json.dumps(payload, ensure_ascii=False), active_id))

    def manual_sign(
        self,
        active_id: str,
        sign_code: str = "",
        enc: str = "",
        use_location: bool = False,
        latitude: float | None = None,
        longitude: float | None = None,
        address: str | None = None,
    ) -> str:
        with db() as conn:
            row = conn.execute("SELECT * FROM activities WHERE active_id=?", (active_id,)).fetchone()
        if not row:
            raise HTTPException(404, "签到活动不存在")
        activity = dict(row)
        activity["detail"] = json.loads(activity["detail"])
        try:
            message = self.client.sign(
                activity,
                sign_code=sign_code,
                enc=enc,
                use_location=use_location,
                latitude=latitude,
                longitude=longitude,
                address=address,
            )
            self._set_activity_status(active_id, "success", message)
            log("INFO", f"手动签到 {activity['title']}：{message}")
            return message
        except ChaoxingError as exc:
            self._set_activity_status(active_id, "failed", str(exc))
            raise HTTPException(400, str(exc)) from exc
        except FaceError as exc:
            message = f"人脸签到凭据获取失败：{exc}"
            self._set_activity_status(active_id, "failed", message)
            raise HTTPException(400, message) from exc

    def check_manual_sign_status(self, active_id: str) -> dict:
        with db() as conn:
            row = conn.execute("SELECT * FROM activities WHERE active_id=?", (active_id,)).fetchone()
        if not row:
            raise HTTPException(404, "签到活动不存在")
        activity = dict(row)
        activity["detail"] = json.loads(activity["detail"] or "{}")
        try:
            platform_status = self.client.manual_sign_status(activity)
        except ChaoxingError as exc:
            raise HTTPException(400, str(exc)) from exc
        if platform_status == "success":
            message = "学习通显示签到成功"
            self._set_activity_status(active_id, "success", message)
            log("INFO", f"人工签到 {activity['title']}：{message}")
            return {"status": "success", "message": message}
        if platform_status == "expired":
            message = "学习通显示已过截止时间，未检测到签到成功"
            self._set_activity_status(active_id, "failed", message)
            return {"status": "expired", "message": message}
        return {"status": "unknown", "message": "学习通尚未显示最终签到结果，请稍后再检查"}

    def _auto_complete_sign(self, activity: dict, detail: dict) -> dict:
        """页面内自动完成人脸/滑块/位置签到（供扫描循环和手动窗口共用）。"""
        active_id = activity["active_id"]
        settings = get_settings()
        requires_face = bool(detail.get("requires_face"))
        location = {
            "latitude": settings.get("latitude", "-1"),
            "longitude": settings.get("longitude", "-1"),
            "address": settings.get("address", ""),
        }
        face = None
        if requires_face:
            face = self.client._face_credentials(activity)

        def solve_captcha(referer: str) -> str:
            from .captcha import CaptchaSolver

            solver = CaptchaSolver(self.client.client, referer)
            return solver.solve()

        from .mobile_window import complete_mobile_sign_window

        result = complete_mobile_sign_window(
            activity["course_id"],
            activity["class_id"],
            active_id,
            cookies=list(self.client.client.cookies.jar),
            face=face,
            location=location,
            solve_captcha=solve_captcha,
        )
        log("INFO", f"自动完成签到 {activity['title']}：{result.get('message', '')}")
        return result

    def open_manual_window(self, active_id: str) -> dict:
        with db() as conn:
            row = conn.execute(
                "SELECT active_id, course_id, class_id, title, detail FROM activities WHERE active_id=?",
                (active_id,),
            ).fetchone()
        if not row:
            raise HTTPException(404, "签到活动不存在")
        activity = dict(row)
        detail = json.loads(activity.get("detail") or "{}")
        self.client.ensure_login()
        settings = get_settings()
        requires_face = bool(detail.get("requires_face"))
        other_id = detail.get("other_id")

        if requires_face or (detail.get("requires_captcha") and detail.get("blocks_automation")):
            # 人脸＋滑块，或防作弊＋滑块的活动：在官方页面里注入凭据/位置后
            # 由页面自己提交，通过后自动解滑块，全程无需摄像头和手动拖动。
            try:
                result = self._auto_complete_sign(activity, detail)
            except (ChaoxingError, FaceError) as exc:
                message = f"人脸凭据获取失败：{exc}"
                self._set_activity_status(active_id, "failed", message)
                raise HTTPException(400, message) from exc
            except MobileWindowError as exc:
                raise HTTPException(500, f"无法打开固定尺寸签到窗口：{exc}") from exc
            if result.get("status") == "success":
                self._set_activity_status(active_id, "success", result.get("message", "签到成功"))
            else:
                self._set_activity_status(active_id, "failed", result.get("message", "签到失败"))
            return result

        # 其余活动：保留原有流程（注入位置，可选自动提交）。
        location = {
            "latitude": settings.get("latitude", "-1"),
            "longitude": settings.get("longitude", "-1"),
            "address": settings.get("address", ""),
        }
        try:
            result = open_mobile_sign_window(
                activity["course_id"],
                activity["class_id"],
                activity["active_id"],
                cookies=list(self.client.client.cookies.jar),
                location=location,
                auto_submit=str(other_id) == "4",
            )
        except (OSError, MobileWindowError) as exc:
            raise HTTPException(500, f"无法打开固定尺寸签到窗口：{exc}") from exc
        log("INFO", f"已打开人工验证窗口：{activity['title']}")
        return result

    def sync_homework_detail(self, homework_id: int, load_all: bool = True) -> dict:
        with db() as conn:
            row = conn.execute("SELECT * FROM homework WHERE id=?", (homework_id,)).fetchone()
        if not row:
            raise HTTPException(404, "作业不存在")
        work = dict(row)
        work["detail"] = json.loads(work["detail"])
        cached_detail = work["detail"]
        cached_items = cached_detail.get("question_items") or []
        cached_count = int(cached_detail.get("question_count") or 0)
        cached_ids = [str(item.get("question_id") or "").strip() for item in cached_items]
        cached_contents = [
            re.sub(r"\s+", " ", str(item.get("content") or "")).strip().casefold()
            for item in cached_items
        ]
        has_unique_questions = (
            len(cached_items) == 1
            or (
                all(cached_ids)
                and len(set(cached_ids)) == len(cached_ids)
            )
            or (
                not any(cached_ids)
                and all(cached_contents)
                and len(set(cached_contents)) == len(cached_contents)
            )
        )
        if (
            cached_detail.get("pagination_version") == 7
            and cached_items
            and cached_count == len(cached_items)
            and has_unique_questions
        ):
            return {key: value for key, value in cached_detail.items() if key != "submit_context"}
        detail = self.client.homework_detail(work, load_all=load_all)
        with db() as conn:
            old = json.loads(row["detail"])
            old.update(detail)
            conn.execute(
                "UPDATE homework SET detail=?, url=COALESCE(NULLIF(?, ''), url) WHERE id=?",
                (json.dumps(old, ensure_ascii=False), detail.get("url", ""), homework_id),
            )
        return {key: value for key, value in detail.items() if key != "submit_context"}

    def save_answers(self, homework_id: int, answers: dict[str, str]) -> dict:
        with db() as conn:
            row = conn.execute("SELECT id FROM homework WHERE id=?", (homework_id,)).fetchone()
            if not row:
                raise HTTPException(404, "作业不存在")
            conn.execute("INSERT INTO answers(homework_id, payload) VALUES (?, ?)", (homework_id, json.dumps(answers, ensure_ascii=False)))
        log("INFO", f"已保存作业 {homework_id} 的答案草稿")
        return {"saved": True, "submitted_to_platform": False}

    def submit_homework_answers(self, homework_id: int, answers: dict[str, str]) -> dict:
        with db() as conn:
            row = conn.execute("SELECT * FROM homework WHERE id=?", (homework_id,)).fetchone()
        if not row:
            raise HTTPException(404, "作业不存在")
        work = dict(row)
        try:
            cached_detail = json.loads(work.get("detail") or "{}")
            cached_items = cached_detail.get("question_items") or []
            cached_count = int(cached_detail.get("question_count") or 0)
            cached_ids = [str(item.get("question_id") or "").strip() for item in cached_items]
            cache_is_complete = (
                cached_detail.get("pagination_version") == 7
                and cached_items
                and cached_count == len(cached_items)
                and all(cached_ids)
                and len(set(cached_ids)) == len(cached_ids)
            )

            detail = None
            if cache_is_complete:
                # Refresh the live submit token and confirm the assignment still
                # matches, without re-reading every page just before submission.
                first_page = self.client.homework_detail(work, load_all=False)
                live_items = first_page.get("question_items") or []
                same_first_question = bool(
                    live_items
                    and str(live_items[0].get("question_id") or "").strip() == cached_ids[0]
                    and re.sub(r"\s+", " ", str(live_items[0].get("content") or "")).strip().casefold()
                    == re.sub(r"\s+", " ", str(cached_items[0].get("content") or "")).strip().casefold()
                )
                if first_page.get("question_count") == cached_count and same_first_question:
                    detail = first_page
                    detail["question_items"] = cached_items
                    detail["question_count"] = cached_count
                    detail["requires_full_load"] = False
                    detail["pagination_version"] = 7
                    detail["text"] = cached_detail.get("text") or detail.get("text", "")
                    detail["questions"] = cached_detail.get("questions") or detail.get("questions", [])

            if detail is None:
                # No matching complete cache: fall back to a full live read and
                # keep the existing safeguards against repeated question IDs.
                detail = self.client.homework_detail(work, load_all=True)
            if detail.get("requires_full_load"):
                raise ChaoxingError("作业题目尚未完整读取，暂不能提交")
            missing = [
                str(item.get("number") or "") for item in detail.get("question_items", [])
                if not str(answers.get(str(item.get("number") or "")) or "").strip()
            ]
            if missing:
                raise ChaoxingError(f"请先填写第 {'、'.join(missing)} 题")
            result = self.client.submit_homework(work, detail, answers)
        except ChaoxingError as exc:
            log("WARNING", f"作业 {work['title']} 提交失败：{exc}")
            raise HTTPException(400, str(exc)) from exc

        detail["submitted_to_platform"] = True
        with db() as conn:
            conn.execute(
                "UPDATE homework SET status='submitted', detail=? WHERE id=?",
                (json.dumps(detail, ensure_ascii=False), homework_id),
            )
            conn.execute(
                "INSERT INTO answers(homework_id, payload) VALUES (?, ?)",
                (homework_id, json.dumps(answers, ensure_ascii=False)),
            )
        log("INFO", f"作业 {work['title']} 已提交到学习通")
        return {"submitted": True, "submitted_to_platform": True, "result": result}

    def sync_quiz_detail(self, quiz_id: int) -> dict:
        with db() as conn:
            row = conn.execute("SELECT * FROM quizzes WHERE id=?", (quiz_id,)).fetchone()
        if not row:
            raise HTTPException(404, "课堂小测不存在")
        quiz = dict(row)
        quiz["detail"] = json.loads(quiz["detail"])
        quiz["kind"] = quiz["detail"].get("kind") or ""
        detail = self.client.quiz_detail(quiz)
        with db() as conn:
            old = json.loads(row["detail"])
            old.update(detail)
            conn.execute(
                "UPDATE quizzes SET detail=?, url=COALESCE(NULLIF(?, ''), url) WHERE id=?",
                (json.dumps(old, ensure_ascii=False), detail.get("url", ""), quiz_id),
            )
        return detail

    def save_quiz_answers(self, quiz_id: int, answers: dict[str, str]) -> dict:
        with db() as conn:
            row = conn.execute("SELECT id FROM quizzes WHERE id=?", (quiz_id,)).fetchone()
            if not row:
                raise HTTPException(404, "课堂小测不存在")
            conn.execute("INSERT INTO quiz_answers(quiz_id, payload) VALUES (?, ?)", (quiz_id, json.dumps(answers, ensure_ascii=False)))
        log("INFO", f"已保存课堂小测 {quiz_id} 的答案草稿")
        return {"saved": True, "submitted_to_platform": False}

    def submit_quiz_answers(self, quiz_id: int, answers: dict[str, str], automated: bool = False) -> dict:
        settings = self.settings
        if not settings["allow_quiz_submit"]:
            raise HTTPException(403, "提交功能尚未开启，请先在偏好设置中打开“允许提交小测到学习通”")
        with db() as conn:
            row = conn.execute("SELECT * FROM quizzes WHERE id=?", (quiz_id,)).fetchone()
        if not row:
            raise HTTPException(404, "课堂小测不存在")
        quiz = dict(row)
        try:
            result = self.client.submit_quiz(quiz, answers)
        except ChaoxingError as exc:
            log("WARNING", f"课堂小测 {quiz['title']} 提交失败：{exc}")
            raise HTTPException(400, str(exc)) from exc
        with db() as conn:
            detail = json.loads(quiz["detail"] or "{}")
            detail["submitted_to_platform"] = True
            detail["submitted_automatically"] = automated
            conn.execute("UPDATE quizzes SET status='submitted', detail=? WHERE id=?", (json.dumps(detail, ensure_ascii=False), quiz_id))
            conn.execute("INSERT INTO quiz_answers(quiz_id, payload) VALUES (?, ?)", (quiz_id, json.dumps(answers, ensure_ascii=False)))
        log("INFO", f"课堂小测 {quiz['title']} 已提交到学习通" + ("（自动）" if automated else ""))
        return {"submitted": True, "submitted_to_platform": True, "result": result}

    def generate_quiz_answers(self, quiz_id: int) -> dict:
        from .answer_assist import AnswerAssistantError, generate_answer_draft, parse_answer_lines

        with db() as conn:
            row = conn.execute("SELECT * FROM quizzes WHERE id=?", (quiz_id,)).fetchone()
        if not row:
            raise HTTPException(404, "课堂小测不存在")
        quiz = dict(row)
        detail = json.loads(quiz["detail"])
        is_activity_quiz = str(quiz.get("quiz_id", "")).startswith("activity:")
        if is_activity_quiz or not detail.get("question_items"):
            detail = self.sync_quiz_detail(quiz_id)
        content = json.dumps(detail.get("question_items"), ensure_ascii=False, indent=2) if detail.get("question_items") else detail.get("text", "")
        try:
            draft = generate_answer_draft(content[:18000], f"课堂小测：{quiz['title']}")
            answers = parse_answer_lines(draft)
        except AnswerAssistantError as exc:
            raise HTTPException(400, str(exc)) from exc
        self.save_quiz_answers(quiz_id, answers)
        with db() as conn:
            detail["auto_draft_attempted"] = True
            conn.execute("UPDATE quizzes SET detail=? WHERE id=?", (json.dumps(detail, ensure_ascii=False), quiz_id))
        return {"draft": draft, "answers": answers, "submitted_to_platform": False}

    def generate_answers(self, homework_id: int) -> dict:
        from .answer_assist import AnswerAssistantError, generate_answer_draft, parse_answer_lines

        with db() as conn:
            row = conn.execute("SELECT * FROM homework WHERE id=?", (homework_id,)).fetchone()
        if not row:
            raise HTTPException(404, "作业不存在")
        work = dict(row)
        detail = json.loads(work["detail"])
        question_count = int(detail.get("question_count") or len(detail.get("question_items") or []))
        if (
            detail.get("requires_full_load")
            or (question_count > 1 and detail.get("pagination_version") != 7)
        ):
            raise HTTPException(409, "题目尚未读取完整，请先在作业详情中读取剩余题目，再生成整份草稿")
        if not detail.get("question_items"):
            detail = self.sync_homework_detail(homework_id)
        content = json.dumps(detail.get("question_items"), ensure_ascii=False, indent=2) if detail.get("question_items") else detail.get("text", "")
        try:
            draft = generate_answer_draft(content[:18000], work["title"])
            answers = parse_answer_lines(draft)
        except AnswerAssistantError as exc:
            raise HTTPException(400, str(exc)) from exc
        self.save_answers(homework_id, answers)
        with db() as conn:
            detail["auto_draft_attempted"] = True
            conn.execute("UPDATE homework SET detail=? WHERE id=?", (json.dumps(detail, ensure_ascii=False), homework_id))
        return {"draft": draft, "answers": answers, "submitted_to_platform": False}

    def start(self) -> None:
        if self.running:
            return
        self.running = True
        self.scheduler.add_job(self._scheduled_scan, "interval", seconds=max(30, int(self.settings["poll_interval"])), id="scan", replace_existing=True)
        if not self.scheduler.running:
            self.scheduler.start()
        log("INFO", "自动监控已启动")

    def stop(self) -> None:
        self.running = False
        if self.scheduler.running:
            self.scheduler.remove_all_jobs()
        log("INFO", "自动监控已暂停")

    def _scheduled_scan(self) -> None:
        with self.lock:
            if self.running:
                self.scan_once()

    def status(self) -> dict:
        with db() as conn:
            counts = {}
            for status in ("pending", "success", "failed"):
                counts[status] = conn.execute("SELECT COUNT(*) FROM activities WHERE status=?", (status,)).fetchone()[0]
            homework_pending = conn.execute("SELECT COUNT(*) FROM homework WHERE status='pending'").fetchone()[0]
            homework_submitted = conn.execute("SELECT COUNT(*) FROM homework WHERE status='submitted'").fetchone()[0]
            quiz_pending = conn.execute("SELECT COUNT(*) FROM quizzes WHERE status='pending'").fetchone()[0]
            quiz_submitted = conn.execute("SELECT COUNT(*) FROM quizzes WHERE status='submitted'").fetchone()[0]
            course_count = conn.execute("SELECT COUNT(*) FROM courses").fetchone()[0]
        return {"running": self.running, "authenticated": self.client.authenticated,
                "last_sync": self.last_sync, "last_error": self.last_error,
                "activities": {**counts, "total": sum(counts.values())},
                "homework_pending": homework_pending,
                "homework_submitted": homework_submitted, "quiz_pending": quiz_pending,
                "quiz_submitted": quiz_submitted, "course_count": course_count}
