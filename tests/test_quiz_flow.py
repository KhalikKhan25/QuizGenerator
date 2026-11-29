import json
import os
import tempfile
import unittest
from unittest.mock import Mock, patch

import app


class QuizFlowTests(unittest.TestCase):
    def setUp(self):
        self.original_database_path = app.database_path
        self.original_database_url = app.database_url
        self.original_api_key = app.api_key
        self.temp_dir = tempfile.TemporaryDirectory()
        app.database_url = None
        app.database_path = os.path.join(self.temp_dir.name, "quizzes.db")
        app.initialize_database()
        self.client = app.app.test_client()
        self.quiz = {
            "title": "Test Quiz",
            "description": "A short test.",
            "questions": [
                {
                    "question": "Which option is correct?",
                    "options": {"a": "Alpha", "b": "Beta", "c": "Gamma", "d": "Delta"},
                    "answer": "b",
                    "explanation": "Beta is correct for this test.",
                },
                {
                    "question": "Select the first number.",
                    "options": {"a": "One", "b": "Two", "c": "Three", "d": "Four"},
                    "answer": "a",
                    "explanation": "One is the first number in this list.",
                },
            ],
        }

    def tearDown(self):
        app.database_path = self.original_database_path
        app.database_url = self.original_database_url
        app.api_key = self.original_api_key
        self.temp_dir.cleanup()

    def test_static_assets_are_served_from_public_directory(self):
        for path in (
            "/static/style1.css",
            "/static/navigation.css",
            "/static/home.css",
            "/static/theme.css",
            "/static/theme.js",
        ):
            with self.subTest(path=path):
                response = self.client.get(path)
                try:
                    self.assertEqual(response.status_code, 200)
                finally:
                    response.close()

    def test_home_layout_and_back_control_on_every_other_page(self):
        home_html = self.client.get("/").get_data(as_text=True)
        self.assertIn('class="hero"', home_html)
        self.assertNotIn('class="page-back"', home_html)
        self.assertIn("data-theme-select", home_html)

        for path in ("/quiz", "/help", "/result"):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 200)
                page_html = response.get_data(as_text=True)
                self.assertIn('aria-label="Main navigation"', page_html)
                self.assertIn("Generate Quiz", page_html)
                self.assertIn('class="page-back"', page_html)
                self.assertIn("data-theme-select", page_html)

        quiz_id = app.store_quiz(self.quiz)
        attempt = self.client.get(f"/quiz/{quiz_id}")
        self.assertEqual(attempt.status_code, 200)
        attempt_html = attempt.get_data(as_text=True)
        self.assertIn('aria-label="Main navigation"', attempt_html)
        self.assertIn('class="page-back"', attempt_html)
        self.assertIn("data-theme-select", attempt_html)

    def test_postgres_queries_use_psycopg_placeholders(self):
        app.database_url = "postgresql://test"
        connection = Mock()

        app.execute_query(connection, "SELECT * FROM quizzes WHERE id = ?", ("quiz-id",))

        connection.execute.assert_called_once_with(
            "SELECT * FROM quizzes WHERE id = %s",
            ("quiz-id",),
        )

    def test_share_link_hides_answers_scores_attempt_and_allows_retry(self):
        empty_result = self.client.get("/result")
        self.assertIn("No quiz result yet", empty_result.get_data(as_text=True))

        with patch.object(app, "generate_quiz", return_value=self.quiz):
            response = self.client.post(
                "/generate",
                data={"topic": "test", "num_questions": "2"},
            )

        self.assertEqual(response.status_code, 200)
        self.assertNotIn("Answer:", response.get_json()["quiz"])
        self.assertNotIn("Explanation:", response.get_json()["quiz"])
        quiz_url = response.get_json()["quiz_url"]

        attempt = self.client.get(quiz_url)
        self.assertEqual(attempt.status_code, 200)
        attempt_html = attempt.get_data(as_text=True)
        self.assertIn("Which option is correct?", attempt_html)
        self.assertNotIn("Beta is correct for this test.", attempt_html)
        self.assertNotIn("Correct answer", attempt_html)

        result = self.client.post(
            "/result",
            data={"quiz_id": quiz_url.rsplit("/", 1)[-1], "question_0": "b", "question_1": "d"},
        )
        result_html = result.get_data(as_text=True)
        self.assertEqual(result.status_code, 200)
        self.assertIn("Score: 1 / 2", result_html)
        self.assertIn("Correct Answers:</strong> 1 / 2", result_html)
        self.assertIn("Beta is correct for this test.", result_html)
        self.assertIn("One is the first number in this list.", result_html)
        self.assertIn('class="explanation"', result_html)
        self.assertIn("Download Full Report PDF", result_html)
        self.assertIn("Retake Quiz", result_html)

        incomplete = self.client.post(
            "/result",
            data={"quiz_id": quiz_url.rsplit("/", 1)[-1], "question_0": "b"},
        )
        self.assertEqual(incomplete.status_code, 400)
        self.assertIn("Please answer every question", incomplete.get_data(as_text=True))

        retry = self.client.post(
            "/result",
            data={"quiz_id": quiz_url.rsplit("/", 1)[-1], "question_0": "b", "question_1": "a"},
        )
        self.assertIn("Score: 2 / 2", retry.get_data(as_text=True))

    def test_result_pdf_contains_score_answers_and_explanations(self):
        quiz_id = app.store_quiz(self.quiz)

        response = self.client.post(
            "/result/download",
            data={"quiz_id": quiz_id, "question_0": "b", "question_1": "d"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, "application/pdf")
        self.assertIn("quiz-performance.pdf", response.headers["Content-Disposition"])
        pdf = app.PyPDF2.PdfReader(response.data)
        report_text = "\n".join(page.extract_text() or "" for page in pdf.pages)
        self.assertIn("Score: 1 / 2", report_text)
        self.assertIn("Beta is correct for this test.", report_text)
        self.assertIn("One is the first number in this list.", report_text)
        self.assertIn("Your answer", report_text)

    def test_result_pdf_requires_all_answers(self):
        quiz_id = app.store_quiz(self.quiz)

        response = self.client.post(
            "/result/download",
            data={"quiz_id": quiz_id, "question_0": "b"},
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn("Please answer every question", response.get_data(as_text=True))

    def test_generate_quiz_parses_groq_structured_response(self):
        app.api_key = "test-key"
        response = Mock()
        response.json.return_value = {
            "choices": [{"message": {"content": json.dumps(self.quiz)}}],
        }

        with patch.object(app.requests, "post", return_value=response) as post:
            generated_quiz = app.generate_quiz("Example topic", 2)

        self.assertEqual(generated_quiz, self.quiz)
        self.assertTrue(post.call_args.kwargs["json"]["response_format"]["json_schema"]["strict"])


if __name__ == "__main__":
    unittest.main()
