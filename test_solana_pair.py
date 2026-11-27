import http.client
import json
import threading
import time
import unittest

from solana_pair import PairSession


ADDRESS = "2UWuPRCUZHgDt4PdiarRx8YPBD5gUMaVA5EcPeg1sVzL"


class PairTest(unittest.TestCase):
    def setUp(self):
        self.session = PairSession(0)
        server_thread = threading.Thread(target=self.session.serve_forever, kwargs={"poll_interval": .02})
        server_thread.start()
        self.addCleanup(self.session.server_close)
        self.addCleanup(server_thread.join)
        self.addCleanup(self.session.shutdown)

    def post(self, payload=None, path="/pair", **overrides):
        headers = {"Host": self.session.host, "Origin": self.session.origin,
                   "Authorization": "Bearer " + self.session.token, "Content-Type": "application/json"}
        headers.update(overrides)
        data = {"address": ADDRESS, "chain": "solana:devnet"} if payload is None else payload
        client = http.client.HTTPConnection("127.0.0.1", self.session.server_port, timeout=3)
        try:
            client.request("POST", path, json.dumps(data), headers)
            return client.getresponse().status
        finally:
            client.close()

    def test_one_public_address_per_launch(self):
        self.assertEqual(self.post(), 200)
        self.assertEqual(self.session.selected, ADDRESS)
        self.assertEqual(self.post(), 410)

    def test_purchase_requires_current_review_and_matching_payer(self):
        sheet = {"payer": ADDRESS, "state": "pending"}
        def read(address):
            if address != ADDRESS:
                raise LookupError
            return sheet.copy()
        self.session.order_reader = read
        self.assertEqual(self.post(), 409)
        self.assertEqual(self.post(path="/review", Authorization=""), 403)
        self.assertEqual(self.post({"chain":"solana:devnet","address":"11111111111111111111111111111111"}, path="/review"), 422)
        self.assertEqual(self.post(path="/review"), 200)
        sheet["state"] = "credited"
        self.assertEqual(self.post(), 409)
        self.assertIsNone(self.session.selected)
        self.assertEqual(self.post(path="/review"), 200)
        self.assertEqual(self.post(), 200)

    def test_requires_local_origin_host_and_launcher_session(self):
        for headers in ({"Origin": "http://example.invalid"}, {"Host": "example.invalid"},
                        {"Authorization": "Bearer expired"}):
            self.assertEqual(self.post(**headers), 403)
        self.assertIsNone(self.session.selected)

    def test_payload_is_exactly_a_devnet_public_address(self):
        for payload in ({"address": ADDRESS, "chain": "solana:mainnet"},
                        {"address": "invalid", "chain": "solana:devnet"},
                        {"address": ADDRESS, "chain": "solana:devnet", "amount": "1"}):
            self.assertEqual(self.post(payload), 400)
        self.assertIsNone(self.session.selected)

    def test_expiry_and_preview_cannot_pair(self):
        self.session.expires = time.monotonic() - 1
        with self.assertRaisesRegex(TimeoutError, "expired"):
            self.session.run_pairing()
        self.assertEqual(self.post(), 410)
        self.session.token = ""
        self.assertEqual(self.post(), 403)
        self.assertIsNone(self.session.selected)

    def test_one_listener_owns_the_launcher_port(self):
        with self.assertRaises(OSError):
            PairSession(self.session.server_port)
