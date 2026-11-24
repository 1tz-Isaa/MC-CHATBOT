import json
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient
from langchain_core.documents import Document

import web


def ask(question: str) -> list[dict]:
    # Not used as a context manager, so the background refresh never starts.
    response = TestClient(web.app, base_url="http://127.0.0.1").post("/api/chat", json={"question": question})
    assert response.status_code == 200, response.text
    return [json.loads(line) for line in response.text.splitlines() if line]


class WebChatTests(unittest.TestCase):
    def test_calendar_skips_models_and_retriever(self):
        with patch.object(web.chatbot, "calendar_answer_for_question", return_value="Girls varsity soccer at 4 PM."), \
             patch("Vector.get_retriever") as retrieve, patch.object(web, "_get_chain") as chain:
            events = ask("When is the next girls varsity soccer game?")
        retrieve.assert_not_called()
        chain.assert_not_called()
        self.assertEqual(events, [
            {"type": "token", "text": "Girls varsity soccer at 4 PM."},
            {"type": "done"},
        ])

    def test_general_answer_streams_tokens_then_sources(self):
        docs = [Document(page_content="Windows 11 laptops are required.", metadata={
            "source": "database/Q&A.csv", "dataset": "Q&A", "row": 2,
            "source_url": "https://www.maldencatholic.org/admissions/mc-faq",
            "verified_at": "2026-08-23",
        })]
        retriever = Mock()
        retriever.invoke.return_value = docs
        chain = Mock()
        chain.stream.return_value = iter([
            SimpleNamespace(content="Windows 11"), SimpleNamespace(content=" is required. [1]"),
        ])
        with patch.object(web.chatbot, "calendar_answer_for_question", return_value=None), \
             patch("Vector.get_retriever", return_value=retriever), \
             patch.object(web, "_get_chain", return_value=chain):
            events = ask("What laptop is required?")
        answer = "".join(event["text"] for event in events if event["type"] == "token")
        self.assertEqual(answer, "Windows 11 is required. [1]")
        self.assertIn("[1] Source: database/Q&A.csv", chain.stream.call_args.args[0]["data"])
        self.assertEqual(events[-2], {"type": "sources", "sources": [{
            "number": 1, "source": "database/Q&A.csv", "row": 2,
            "url": "https://www.maldencatholic.org/admissions/mc-faq",
            "notes": ["source verified: 2026-08-23"],
        }]})
        self.assertEqual(events[-1], {"type": "done"})

    def test_local_file_paths_are_not_sent_to_the_browser(self):
        retriever = Mock()
        retriever.invoke.return_value = [Document(page_content="Room 101", metadata={"source": "database/Rooms.csv"})]
        chain = Mock()
        chain.stream.return_value = iter([SimpleNamespace(content="Room 101 [1]")])
        with patch.object(web.chatbot, "calendar_answer_for_question", return_value=None), \
             patch("Vector.get_retriever", return_value=retriever), \
             patch.object(web, "_get_chain", return_value=chain):
            events = ask("Where is room 101?")
        self.assertNotIn("path", events[-2]["sources"][0])
        self.assertNotIn(str(web.chatbot.PROJECT_DIR), json.dumps(events))

    def test_model_failure_becomes_an_error_event(self):
        with patch.object(web.chatbot, "calendar_answer_for_question", return_value=None), \
             patch("Vector.get_retriever", side_effect=ConnectionError("secret detail")):
            events = ask("Question")
        self.assertEqual([event["type"] for event in events], ["status", "error", "done"])
        self.assertIn("Check that Ollama is running", events[1]["text"])
        self.assertNotIn("secret detail", events[1]["text"])

    def test_empty_question_is_rejected(self):
        response = TestClient(web.app, base_url="http://127.0.0.1").post("/api/chat", json={"question": ""})
        self.assertEqual(response.status_code, 422)


class WebPageTests(unittest.TestCase):
    def test_page_and_assets_are_served(self):
        client = TestClient(web.app, base_url="http://127.0.0.1")
        self.assertIn("MChatbot", client.get("/").text)
        self.assertEqual(client.get("/static/app.js").status_code, 200)
        self.assertEqual(client.get("/static/styles.css").status_code, 200)

    def test_status_reports_each_source(self):
        fake = {"sports": {"status": "ready", "message": "Current.", "last_success": "2026-11-01T08:00:00-04:00",
                           "coverage_start": "2026-11-01"},
                "outlook": {"status": "config_missing", "message": "Not configured.", "last_success": None}}
        with patch.object(web, "source_status", return_value=fake):
            data = TestClient(web.app, base_url="http://127.0.0.1").get("/api/status").json()
        self.assertEqual(data["sports"], {
            "status": "ready", "message": "Current.", "last_success": "2026-11-01T08:00:00-04:00",
        })
        self.assertEqual(data["outlook"]["status"], "config_missing")



class HostAndOriginTests(unittest.TestCase):
    def test_unknown_host_is_rejected(self):
        client = TestClient(web.app, base_url="http://attacker.example")
        self.assertEqual(client.get("/api/status").status_code, 400)
        self.assertEqual(client.get("/").status_code, 400)

    def test_allowed_extra_host_is_accepted(self):
        with patch.object(web, "ALLOWED_HOSTS", web.LOOPBACK_HOSTS | {"mc-chatbot.local"}):
            client = TestClient(web.app, base_url="http://mc-chatbot.local:8000")
            self.assertEqual(client.get("/").status_code, 200)

    def test_post_from_another_website_is_rejected(self):
        client = TestClient(web.app, base_url="http://127.0.0.1")
        response = client.post("/api/sync", headers={"Origin": "https://evil.example"})
        self.assertEqual(response.status_code, 403)

    def test_post_from_own_page_is_allowed(self):
        client = TestClient(web.app, base_url="http://127.0.0.1")
        with patch.object(web, "_background", Mock()):
            response = client.post("/api/sync", headers={"Origin": "http://127.0.0.1:8000"})
        self.assertEqual(response.status_code, 200)


class LoginTests(unittest.TestCase):
    def setUp(self):
        patcher = patch.multiple(web, PASSWORD="correct horse", _sessions={}, _failed_logins={})
        patcher.start()
        self.addCleanup(patcher.stop)
        sleep = patch("web.time.sleep")
        sleep.start()
        self.addCleanup(sleep.stop)
        self.client = TestClient(web.app, base_url="http://127.0.0.1")

    def test_api_needs_sign_in_but_page_loads(self):
        self.assertEqual(self.client.get("/").status_code, 200)
        self.assertEqual(self.client.get("/api/status").status_code, 401)
        self.assertEqual(self.client.post("/api/chat", json={"question": "Hi"}).status_code, 401)
        self.assertEqual(self.client.get("/api/session").json(), {"login_required": True, "signed_in": False})

    def test_wrong_password_is_refused(self):
        response = self.client.post("/api/login", json={"password": "wrong"})
        self.assertEqual(response.status_code, 401)
        self.assertNotIn(web.SESSION_COOKIE, response.cookies)
        self.assertEqual(self.client.get("/api/status").status_code, 401)

    def test_correct_password_signs_in_and_logout_signs_out(self):
        response = self.client.post("/api/login", json={"password": "correct horse"})
        self.assertEqual(response.status_code, 200)
        self.assertIn("httponly", response.headers["set-cookie"].lower())
        self.assertIn("samesite=strict", response.headers["set-cookie"].lower())
        with patch.object(web, "source_status", return_value={}):
            self.assertEqual(self.client.get("/api/status").status_code, 200)
        self.client.post("/api/logout")
        self.assertEqual(self.client.get("/api/status").status_code, 401)

    def test_made_up_cookie_is_refused(self):
        self.client.cookies.set(web.SESSION_COOKIE, "guessed-token")
        self.assertEqual(self.client.get("/api/status").status_code, 401)

    def test_expired_sign_in_is_refused(self):
        self.client.post("/api/login", json={"password": "correct horse"})
        for token in web._sessions:
            web._sessions[token] = 0
        self.assertEqual(self.client.get("/api/status").status_code, 401)

    def test_repeated_wrong_passwords_are_blocked(self):
        for _ in range(web.LOGIN_LIMIT):
            self.client.post("/api/login", json={"password": "wrong"})
        response = self.client.post("/api/login", json={"password": "correct horse"})
        self.assertEqual(response.status_code, 429)

    def test_no_password_means_no_sign_in(self):
        with patch.object(web, "PASSWORD", ""):
            self.assertEqual(self.client.get("/api/session").json(), {"login_required": False, "signed_in": True})
            with patch.object(web, "source_status", return_value={}):
                self.assertEqual(self.client.get("/api/status").status_code, 200)


class FeedbackTests(unittest.TestCase):
    def setUp(self):
        import tempfile
        from pathlib import Path

        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.file = Path(self.temporary.name) / ".private" / "feedback.jsonl"
        patcher = patch.object(web, "FEEDBACK_FILE", self.file)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.client = TestClient(web.app, base_url="http://127.0.0.1")

    def test_report_is_saved_with_question_answer_and_sources(self):
        response = self.client.post("/api/feedback", json={
            "rating": "report", "question": "Where is room 101?", "answer": "Second floor [1]",
            "note": "It is on the first floor.",
            "sources": [{"number": 1, "source": "database/Rooms.csv", "row": 4}],
        })
        self.assertEqual(response.status_code, 200)
        self.assertIn("report was saved", response.json()["message"])
        saved = [json.loads(line) for line in self.file.read_text().splitlines()]
        self.assertEqual(len(saved), 1)
        self.assertEqual(saved[0]["rating"], "report")
        self.assertEqual(saved[0]["note"], "It is on the first floor.")
        self.assertEqual(saved[0]["sources"], [{"number": 1, "source": "database/Rooms.csv", "row": 4}])
        self.assertIn("received", saved[0])

    def test_entries_are_appended(self):
        for rating in ("up", "down"):
            self.client.post("/api/feedback", json={"rating": rating, "question": "Q", "answer": "A"})
        self.assertEqual(len(self.file.read_text().splitlines()), 2)

    def test_unknown_rating_and_huge_note_are_rejected(self):
        self.assertEqual(self.client.post("/api/feedback", json={
            "rating": "spam", "question": "Q", "answer": "A"}).status_code, 422)
        self.assertEqual(self.client.post("/api/feedback", json={
            "rating": "report", "question": "Q", "answer": "A", "note": "x" * 5000}).status_code, 422)
        self.assertFalse(self.file.exists())


class IndexNotReadyTests(unittest.TestCase):
    def test_message_is_shown_to_the_user(self):
        from Vector import IndexNotReady

        with patch.object(web.chatbot, "calendar_answer_for_question", return_value=None), \
             patch("Vector.get_retriever", side_effect=IndexNotReady("Still being prepared.")):
            events = ask("Question")
        self.assertEqual(events[1], {"type": "error", "text": "Still being prepared."})


class WidgetTests(unittest.TestCase):
    def test_widget_and_test_page_are_served(self):
        client = TestClient(web.app, base_url="http://127.0.0.1")
        self.assertIn("embed=1", client.get("/static/widget.js").text)
        self.assertIn("widget.js", client.get("/static/widget-demo.html").text)

if __name__ == "__main__":
    unittest.main()
