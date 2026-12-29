"""Tests for announce.py, the marketplace step of the publish action."""

import io
import json
import sys
import unittest
import urllib.error
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import announce  # noqa: E402


class Response(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def http_error(code, body):
    return urllib.error.HTTPError(
        "https://plugins.example/v1/publish", code, "status", {}, io.BytesIO(body.encode())
    )


class Opener:
    """Answers each request with the next of `answers`; records requests."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.requests = []

    def __call__(self, request, timeout):
        self.requests.append(request)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return Response(json.dumps(answer).encode())


class PublishTests(unittest.TestCase):
    def call(self, opener):
        return announce.publish(
            "https://plugins.example", "v1.0.0", "hello-1.0.0.zip", "tok",
            opener=opener, sleep=lambda _: None,
        )

    def test_sends_tag_asset_and_token(self):
        opener = Opener({"version": "1.0.0"})
        self.assertEqual(self.call(opener), {"version": "1.0.0"})
        request = opener.requests[0]
        self.assertEqual(request.full_url, "https://plugins.example/v1/publish")
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(request.get_header("Authorization"), "Bearer tok")
        self.assertEqual(
            json.loads(request.data), {"tag": "v1.0.0", "asset": "hello-1.0.0.zip"}
        )

    def test_retries_server_errors_and_network_failures(self):
        opener = Opener(
            http_error(502, '{"error": "github_failed", "message": "GitHub failed"}'),
            urllib.error.URLError("connection refused"),
            {"version": "1.0.0"},
        )
        self.assertEqual(self.call(opener)["version"], "1.0.0")
        self.assertEqual(len(opener.requests), 3)

    def test_gives_up_after_the_last_attempt(self):
        opener = Opener(*[http_error(503, "down")] * announce.ATTEMPTS)
        with self.assertRaisesRegex(announce.Failure, "did not answer"):
            self.call(opener)

    def test_client_errors_fail_at_once_with_the_reason(self):
        opener = Opener(
            http_error(422, '{"error": "not_attested", "message": "no attestation"}')
        )
        with self.assertRaisesRegex(announce.Failure, "422 not_attested: no attestation"):
            self.call(opener)
        self.assertEqual(len(opener.requests), 1)

    def test_an_unregistered_repository_is_told_apart(self):
        opener = Opener(http_error(403, '{"error": "not_registered", "message": "who?"}'))
        with self.assertRaises(announce.NotRegistered):
            self.call(opener)


class MainTests(unittest.TestCase):
    def test_an_empty_marketplace_url_skips_the_step(self):
        self.assertEqual(announce.main({"MARKETPLACE_URL": ""}), 0)

    def test_without_id_token_permission_it_fails_with_a_hint(self):
        env = {"MARKETPLACE_URL": "https://plugins.example", "TAG": "v1", "ASSET": "a/b.zip"}
        self.assertEqual(announce.main(env), 1)


if __name__ == "__main__":
    unittest.main()
