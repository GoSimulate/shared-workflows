import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import notify


class NotificationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.enterContext(patch.dict(os.environ, {
            "SLACK_BOT_TOKEN": "test-secret",
            "SLACK_CHANNEL_ID": "C123",
            "NOTIFICATION_STATUS": "failure",
            "NOTIFICATION_MESSAGE": 'Deployment "failed"\n<!channel>',
            "GITHUB_SERVER_URL": "https://github.com",
            "GITHUB_REPOSITORY": "GoSimulate/example",
            "GITHUB_RUN_ID": "123",
            "GITHUB_RUN_NUMBER": "42",
            "GITHUB_WORKFLOW": "Deploy",
            "GITHUB_REF_NAME": "main",
            "GITHUB_SHA": "abcdef12345",
        }))
        self.connection = self.enterContext(patch.object(notify, "HTTPSConnection")).return_value
        self.response = self.connection.getresponse.return_value
        self.response.status = 200
        self.response.read.return_value = b'{"ok":true}'

    def test_failure_includes_run_link_and_literal_details(self) -> None:
        notify.main()
        method, path, body, headers = self.connection.request.call_args.args
        self.assertEqual((method, path), ("POST", "/api/chat.postMessage"))
        self.assertEqual(headers["Authorization"], "Bearer test-secret")
        self.assertNotIn("test-secret", body)
        payload = json.loads(body)
        self.assertEqual(payload["channel"], "C123")
        self.assertFalse(payload["mrkdwn"])
        summary, details, link = payload["blocks"]
        self.assertEqual(summary["text"]["text"], "Deploy #42 · failure\nGoSimulate/example · main · abcdef1")
        self.assertEqual(details["text"], {"type": "plain_text", "text": 'Deployment "failed"\n<!channel>'})
        self.assertIn("https://github.com/GoSimulate/example/actions/runs/123", link["elements"][0]["text"])

    def test_optional_details(self) -> None:
        os.environ["NOTIFICATION_MESSAGE"] = ""
        for status in ("success", "cancelled", "skipped"):
            with self.subTest(status=status):
                os.environ["NOTIFICATION_STATUS"] = status
                notify.main()
                payload = json.loads(self.connection.request.call_args.args[2])
                self.assertEqual(len(payload["blocks"]), 2)
                self.assertIn(status, payload["text"])

    def test_invalid_inputs_never_post(self) -> None:
        for key, value in [
            ("SLACK_BOT_TOKEN", ""), ("SLACK_CHANNEL_ID", ""),
            ("NOTIFICATION_STATUS", "unknown"), ("NOTIFICATION_MESSAGE", "a" * 3001),
        ]:
            with self.subTest(key=key), patch.dict(os.environ, {key: value}):
                with self.assertRaises(SystemExit):
                    notify.main()
                self.connection.request.assert_not_called()

    def test_slack_rejection(self) -> None:
        self.response.read.return_value = b'{"ok":false,"error":"not_in_channel"}'
        with self.assertRaisesRegex(SystemExit, "not_in_channel"):
            notify.main()

    def test_rate_limit(self) -> None:
        self.response.status = 429
        with self.assertRaisesRegex(SystemExit, "HTTP 429"):
            notify.main()

    def test_transport_error_does_not_echo_credentials(self) -> None:
        self.connection.request.side_effect = ValueError("Bearer test-secret")
        with self.assertRaisesRegex(SystemExit, "Slack request failed") as failure:
            notify.main()
        self.assertNotIn("test-secret", str(failure.exception))
