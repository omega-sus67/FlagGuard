import json
import unittest
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

from fastapi.testclient import TestClient

from client_compatibility_lab.checkout import ORDER_PATH, QUOTE_PATH, create_checkout


class DemoFlagsmith:
    def __init__(self):
        self.config = {"delivery_fee_cents": 499, "quote_policy": "hold"}
        self.calls = []

    def get_identity_flags(self, identity, traits, *, transient):
        self.calls.append((identity, traits, transient))
        return self

    def get_flag(self, name):
        return SimpleNamespace(
            enabled=True, value=json.dumps(self.config), reason="STATIC"
        )


class CheckoutTests(unittest.TestCase):
    def setUp(self):
        self.sdk = DemoFlagsmith()
        self.client = TestClient(
            create_checkout(self.sdk, "checkout", SimpleNamespace(), {})
        )
        self.addCleanup(self.client.close)
        self.headers = {"X-Lab-Identity": "canary", "X-Client-Version": "2.0.0"}

    def create_quote(self):
        result = self.client.post(QUOTE_PATH, headers=self.headers)
        self.assertEqual(201, result.status_code)
        self.assertEqual(2899, result.json()["total_cents"])
        return {"quote_id": result.json()["quote_id"]}

    def test_open_quote_pays_the_quote_even_when_latest_config_has_new_fee(self):
        quote = self.create_quote()
        self.sdk.config = {"delivery": {"fee_cents": 799}, "quote_policy": "hold"}
        response = self.client.post(ORDER_PATH, headers=self.headers, json=quote)
        self.assertEqual(201, response.status_code)
        self.assertEqual(2899, response.json()["charged_total_cents"])
        self.assertEqual(self.sdk.config, response.json()["evaluation"]["config"])
        self.assertEqual(
            [("canary", {"app_version": "2.0.0"}, True)] * 2, self.sdk.calls
        )

    def test_a_duplicate_order_returns_the_same_receipt_without_repricing(self):
        quote = self.create_quote()
        first = self.client.post(ORDER_PATH, headers=self.headers, json=quote)
        self.sdk.config = {"delivery": {"fee_cents": 799}, "quote_policy": "reprice"}
        replay = self.client.post(ORDER_PATH, headers=self.headers, json=quote)
        self.assertEqual((201, 200), (first.status_code, replay.status_code))
        self.assertEqual(first.json(), replay.json())
        self.assertEqual(2, len(self.sdk.calls))

    def test_quote_belongs_to_the_original_identity_and_version(self):
        quote = self.create_quote()
        for changes in ({"X-Lab-Identity": "holdback"}, {"X-Client-Version": "1.9.0"}):
            with self.subTest(changes=changes):
                response = self.client.post(
                    ORDER_PATH, headers={**self.headers, **changes}, json=quote
                )
                self.assertEqual(404, response.status_code)
        self.assertEqual(1, len(self.sdk.calls))

    def test_concurrent_submissions_create_one_order(self):
        quote = self.create_quote()

        def submit():
            return self.client.post(ORDER_PATH, headers=self.headers, json=quote)

        with ThreadPoolExecutor(max_workers=2) as executor:
            first = executor.submit(submit)
            second = executor.submit(submit)
            results = [first.result(), second.result()]
        self.assertEqual([200, 201], sorted(result.status_code for result in results))
        self.assertEqual(results[0].json(), results[1].json())

    def test_boolean_fee_is_rejected(self):
        self.sdk.config = {"delivery_fee_cents": True, "quote_policy": "hold"}
        response = self.client.post(QUOTE_PATH, headers=self.headers)
        self.assertEqual(502, response.status_code)


if __name__ == "__main__":
    unittest.main()
