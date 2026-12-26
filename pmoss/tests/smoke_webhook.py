"""Exercise the webhook endpoint of a running local Wrangler Worker."""

import hashlib
import hmac
import os
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen


class WebhookSmokeTest(unittest.TestCase):
    def test_signed_ping(self):
        secret = os.environ["PMOSS_SMOKE_WEBHOOK_SECRET"].encode("utf-8")
        port = int(os.environ.get("PMOSS_SMOKE_PORT", "8787"))
        url = f"http://127.0.0.1:{port}/webhook"
        body = '{"zen":"local synthetic test caf\u00e9"}'.encode("utf-8")
        signature = "sha256=" + hmac.new(secret, body, hashlib.sha256).hexdigest()
        cases = (
            ("valid", body, signature, 200),
            ("changed body", body.replace(b"local", b"other"), signature, 401),
            ("missing signature", body, None, 401),
        )
        for name, data, header, expected in cases:
            with self.subTest(name=name):
                headers = {"Content-Type": "application/json", "X-GitHub-Event": "ping"}
                if header is not None:
                    headers["X-Hub-Signature-256"] = header
                request = Request(url, data=data, headers=headers)
                try:
                    with urlopen(request, timeout=15) as response:
                        status = response.status
                except HTTPError as error:
                    status = error.code
                    error.close()
                self.assertEqual(status, expected)


if __name__ == "__main__":
    unittest.main()
