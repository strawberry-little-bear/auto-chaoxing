import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import app.database as database
from app.service import AutomationService


class AutoQuizTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path_patch = patch.object(database, "DATABASE_PATH", Path(self.temp.name) / "test.db")
        self.path_patch.start()
        database.init_db()
        database.set_settings({"auto_quiz": "true", "auto_answer": "true", "auto_homework": "false",
                               "allow_quiz_submit": "true", "auto_quiz_submit": "true"})
        with database.db() as conn:
            conn.execute("INSERT INTO courses(course_id,class_id,name,enabled) VALUES('c','cl','课程',1)")
        self.service = AutomationService()
        self.service.client.client.close()
        self.activity = {"active_id": "100", "course_id": "c", "class_id": "cl",
                         "title": "随堂练习", "kind": "随堂练习", "detail": {"if_signed": 0}}
        self.service.client = SimpleNamespace(authenticated=True, activities=lambda *args: [self.activity],
                                              quizzes=lambda course: [])
        self.service.sync_courses = lambda: None
        self.submitted = []

    def tearDown(self):
        self.path_patch.stop()
        self.temp.cleanup()

    def generate(self, answers):
        def generate_draft(quiz_id):
            with database.db() as conn:
                row = conn.execute("SELECT detail FROM quizzes WHERE id=?", (quiz_id,)).fetchone()
                detail = json.loads(row["detail"])
                detail.update({"question_items": [{"number": 1}, {"number": 2}], "auto_draft_attempted": True})
                conn.execute("UPDATE quizzes SET detail=? WHERE id=?", (json.dumps(detail), quiz_id))
                conn.execute("INSERT INTO quiz_answers(quiz_id,payload) VALUES(?,?)", (quiz_id, json.dumps(answers)))
            return {"answers": answers}
        self.service.generate_quiz_answers = generate_draft

    def test_complete_activity_quiz_submits_once(self):
        self.generate({"1": "A", "2": "B"})
        def submit(quiz_id, answers, automated=False):
            self.submitted.append((answers, automated))
            with database.db() as conn:
                conn.execute("UPDATE quizzes SET status='submitted' WHERE id=?", (quiz_id,))
        self.service.submit_quiz_answers = submit
        self.service.scan_once()
        self.service.scan_once()
        self.assertEqual(self.submitted, [({"1": "A", "2": "B"}, True)])

    def test_uncertain_answer_is_saved_and_flagged_without_submission(self):
        self.generate({"1": "A", "2": "不确定"})
        self.service.submit_quiz_answers = lambda *args, **kwargs: self.submitted.append(True)
        self.service.scan_once()
        self.service.scan_once()
        with database.db() as conn:
            row = conn.execute("SELECT status, detail FROM quizzes WHERE quiz_id='activity:100'").fetchone()
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM quiz_answers").fetchone()[0], 1)
        detail = json.loads(row["detail"])
        self.assertEqual(row["status"], "pending")
        self.assertTrue(detail["ai_review_required"])
        self.assertEqual(detail["ai_review_questions"], ["2"])
        self.assertTrue(detail["ai_review_notice"])
        self.assertEqual(self.submitted, [])

    def test_missing_answer_is_flagged_without_submission(self):
        self.generate({"1": "A"})
        self.service.submit_quiz_answers = lambda *args, **kwargs: self.submitted.append(True)
        self.service.scan_once()
        with database.db() as conn:
            detail = json.loads(conn.execute("SELECT detail FROM quizzes").fetchone()[0])
        self.assertEqual(detail["ai_review_questions"], ["2"])
        self.assertEqual(self.submitted, [])


if __name__ == "__main__":
    unittest.main()
