import json
import unittest
from unittest import mock

import send_random_sentence as sender


class FakeResponse:
    def __init__(self, status, document):
        self.status = status
        self._body = json.dumps(document).encode("utf-8")

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class GenerateSentenceTests(unittest.TestCase):
    def test_sentence_is_ascii_and_within_free_tier_limit(self):
        for _ in range(500):
            sentence = sender.generate_sentence()
            self.assertTrue(sentence.isascii())
            self.assertNotIn("@", sentence)
            self.assertTrue(sentence.endswith("."))
            self.assertLessEqual(len(sentence), 2000)
            self.assertGreaterEqual(len(sentence), 70)


class SendSentenceTests(unittest.TestCase):
    def test_sends_via_discovered_api_public_with_user_token(self):
        requests = []

        def fake_urlopen(request, timeout):
            requests.append(request)
            if request.full_url.endswith("/.well-known/fluxer"):
                return FakeResponse(
                    200, {"endpoints": {"api_public": "https://api.example.test"}}
                )
            return FakeResponse(200, {"id": "123456789"})

        with mock.patch.object(sender.urllib.request, "urlopen", fake_urlopen):
            status = sender.send_sentence(
                token="flx_" + "unit-test-token",
                channel_id="123456789",
                origin="https://example.test",
                sentence="A short test sentence.",
                sleep=lambda _: None,
            )

        self.assertEqual(status, 200)
        self.assertEqual(len(requests), 3)
        post = requests[1]
        self.assertEqual(
            post.full_url,
            "https://api.example.test/v1/channels/123456789/messages",
        )
        self.assertEqual(post.get_header("Authorization"), "flx_" + "unit-test-token")
        payload = json.loads(post.data.decode("utf-8"))
        self.assertEqual(payload["content"], "A short test sentence.")
        self.assertEqual(payload["allowed_mentions"], {"parse": [], "replied_user": False})
        self.assertLessEqual(len(payload["nonce"]), 32)
        delete = requests[2]
        self.assertEqual(delete.get_method(), "DELETE")
        self.assertEqual(
            delete.full_url,
            "https://api.example.test/v1/channels/123456789/messages/123456789",
        )
        self.assertEqual(delete.get_header("Authorization"), "flx_" + "unit-test-token")

    def test_rate_limit_retry_reuses_nonce(self):
        nonces = []
        attempts = {"post": 0}

        def fake_urlopen(request, timeout):
            if request.full_url.endswith("/.well-known/fluxer"):
                return FakeResponse(
                    200, {"endpoints": {"api_public": "https://api.example.test"}}
                )
            if request.get_method() == "DELETE":
                return FakeResponse(204, {})
            attempts["post"] += 1
            nonces.append(json.loads(request.data.decode("utf-8"))["nonce"])
            if attempts["post"] == 1:
                raise sender.urllib.error.HTTPError(
                    request.full_url,
                    429,
                    "rate limited",
                    hdrs=None,
                    fp=_Body(json.dumps({"code": "RATE_LIMITED", "retry_after": 0.1})),
                )
            return FakeResponse(200, {"id": "123456789"})

        with mock.patch.object(sender.urllib.request, "urlopen", fake_urlopen):
            status = sender.send_sentence(
                token="flx_" + "unit-test-token",
                channel_id="123456789",
                origin="https://example.test",
                sentence="A short test sentence.",
                sleep=lambda _: None,
            )

        self.assertEqual(status, 200)
        self.assertEqual(attempts["post"], 2)
        self.assertEqual(nonces[0], nonces[1])

    def test_rejection_error_does_not_echo_response_body(self):
        def fake_urlopen(request, timeout):
            if request.full_url.endswith("/.well-known/fluxer"):
                return FakeResponse(
                    200, {"endpoints": {"api_public": "https://api.example.test"}}
                )
            raise sender.urllib.error.HTTPError(
                request.full_url,
                403,
                "forbidden",
                hdrs=None,
                fp=_Body(
                    json.dumps(
                        {"code": "MISSING_PERMISSIONS", "message": "secret detail"}
                    )
                ),
            )

        with mock.patch.object(sender.urllib.request, "urlopen", fake_urlopen):
            with self.assertRaises(sender.FluxerError) as caught:
                sender.send_sentence(
                    token="flx_" + "unit-test-token",
                    channel_id="123456789",
                    origin="https://example.test",
                    sentence="A short test sentence.",
                    sleep=lambda _: None,
                )

        self.assertIn("MISSING_PERMISSIONS", str(caught.exception))
        self.assertNotIn("secret detail", str(caught.exception))

    def test_delete_failure_is_reported_without_echoing_body(self):
        def fake_urlopen(request, timeout):
            if request.full_url.endswith("/.well-known/fluxer"):
                return FakeResponse(
                    200, {"endpoints": {"api_public": "https://api.example.test"}}
                )
            if request.get_method() == "DELETE":
                raise sender.urllib.error.HTTPError(
                    request.full_url,
                    403,
                    "forbidden",
                    hdrs=None,
                    fp=_Body(
                        json.dumps(
                            {"code": "MISSING_PERMISSIONS", "message": "secret detail"}
                        )
                    ),
                )
            return FakeResponse(200, {"id": "123456789"})

        with mock.patch.object(sender.urllib.request, "urlopen", fake_urlopen):
            with self.assertRaises(sender.FluxerError) as caught:
                sender.send_sentence(
                    token="flx_" + "unit-test-token",
                    channel_id="123456789",
                    origin="https://example.test",
                    sentence="A short test sentence.",
                    sleep=lambda _: None,
                )

        self.assertIn("sent but deleting it failed", str(caught.exception))
        self.assertNotIn("secret detail", str(caught.exception))

    def test_missing_message_id_is_an_error(self):
        def fake_urlopen(request, timeout):
            if request.full_url.endswith("/.well-known/fluxer"):
                return FakeResponse(
                    200, {"endpoints": {"api_public": "https://api.example.test"}}
                )
            return FakeResponse(200, {})

        with mock.patch.object(sender.urllib.request, "urlopen", fake_urlopen):
            with self.assertRaises(sender.FluxerError) as caught:
                sender.send_sentence(
                    token="flx_" + "unit-test-token",
                    channel_id="123456789",
                    origin="https://example.test",
                    sentence="A short test sentence.",
                    sleep=lambda _: None,
                )

        self.assertIn("no message ID", str(caught.exception))

    def test_over_limit_sentence_is_refused_before_any_request(self):
        with mock.patch.object(sender.urllib.request, "urlopen") as urlopen:
            with self.assertRaises(sender.FluxerError):
                sender.send_sentence(
                    token="flx_" + "unit-test-token",
                    channel_id="123456789",
                    origin="https://example.test",
                    sentence="x" * 2001,
                    sleep=lambda _: None,
                )
        urlopen.assert_not_called()


class _Body:
    def __init__(self, text):
        self._data = text.encode("utf-8")

    def read(self):
        return self._data

    def close(self):
        pass


if __name__ == "__main__":
    unittest.main()
