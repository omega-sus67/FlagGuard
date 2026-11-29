import json
import unittest

import httpx

from client_compatibility_lab.flagsmith_lab import LabError
from client_compatibility_lab.observer import EvaluationObserver


class ObserverTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.calls = []

        def upstream(request):
            self.calls.append(request)
            return httpx.Response(
                200,
                json={
                    "flags": [
                        {
                            "feature": {"name": "checkout"},
                            "enabled": True,
                            "feature_state_value": "updated",
                            "reason": "DEFAULT",
                        }
                    ]
                },
                headers={"X-Flagsmith-Updated-At": "100"},
            )

        self.observer = EvaluationObserver(
            "http://flagsmith.test/", "rehearsal-key", "checkout"
        )
        await self.observer.client.aclose()
        self.observer.client = httpx.AsyncClient(
            base_url="http://flagsmith.test/", transport=httpx.MockTransport(upstream)
        )
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.observer.app),
            base_url="http://observer.test",
        )

    async def asyncTearDown(self):
        await self.client.aclose()
        await self.observer.close()

    async def test_forwards_python_sdk_request_and_records_expected_flag(self):
        body = {
            "identifier": "user-1",
            "traits": [{"trait_key": "app_version", "trait_value": "2.0.0"}],
            "transient": True,
        }
        response = await self.client.post(
            "/api/v1/identities/",
            headers={"X-Environment-Key": "rehearsal-key"},
            json=body,
        )
        self.assertEqual(200, response.status_code)
        self.assertEqual(body, json.loads(self.calls[0].content))
        self.assertEqual("100", response.headers["x-flagsmith-updated-at"])
        expected = {"name": "checkout", "enabled": True, "value": "updated"}
        matching = self.observer.require_evaluation(
            0, "user-1", {"app_version": "2.0.0"}, expected
        )
        self.assertEqual(1, len(matching))
        self.assertNotIn("rehearsal-key", json.dumps(self.observer.events))

    async def test_wrong_environment_is_rejected_without_forwarding(self):
        response = await self.client.post(
            "/api/v1/identities/", headers={"X-Environment-Key": "source-key"}, json={}
        )
        self.assertEqual(403, response.status_code)
        self.assertEqual([], self.calls)

    async def test_missing_or_wrong_traits_cannot_count_as_evidence(self):
        await self.client.post(
            "/api/v1/identities/",
            headers={"X-Environment-Key": "rehearsal-key"},
            json={"identifier": "user-1", "traits": [], "transient": True},
        )
        with self.assertRaisesRegex(LabError, "No app Flagsmith identity evaluation"):
            self.observer.require_evaluation(
                0,
                "user-1",
                {"app_version": None},
                {"name": "checkout", "enabled": True, "value": "updated"},
            )
        with self.assertRaisesRegex(LabError, "unexpected Flagsmith evaluation"):
            self.observer.require_evaluation(
                0, "user-1", {}, {"name": "checkout", "enabled": True, "value": "wrong"}
            )

    async def test_boolean_and_number_traits_are_not_interchangeable(self):
        await self.client.post(
            "/api/v1/identities/",
            headers={"X-Environment-Key": "rehearsal-key"},
            json={
                "identifier": "user-1",
                "traits": [{"trait_key": "number", "trait_value": True}],
            },
        )
        with self.assertRaisesRegex(LabError, "No app Flagsmith identity evaluation"):
            self.observer.require_evaluation(
                0,
                "user-1",
                {"number": 1},
                {"name": "checkout", "enabled": True, "value": "updated"},
            )

    async def test_unsupported_sdk_endpoint_fails_closed(self):
        response = await self.client.get(
            "/api/v1/environment-document/",
            headers={"X-Environment-Key": "rehearsal-key"},
        )
        self.assertEqual(404, response.status_code)
        self.assertEqual([], self.calls)


class MultiFlagObserverTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.flags = []
        self.observer = EvaluationObserver(
            "http://flagsmith.test/", "test-key", ["checkout", "payment"]
        )

        def upstream(_request):
            return httpx.Response(200, json={"flags": self.flags})

        await self.observer.client.aclose()
        self.observer.client = httpx.AsyncClient(
            base_url="http://flagsmith.test/", transport=httpx.MockTransport(upstream)
        )
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.observer.app),
            base_url="http://observer.test",
        )

    async def asyncTearDown(self):
        await self.client.aclose()
        await self.observer.close()

    async def send(self):
        await self.client.post(
            "/api/v1/identities/",
            headers={"X-Environment-Key": "test-key"},
            json={"identifier": "person", "traits": []},
        )

    async def test_multiple_responses_cannot_be_combined_as_one_observation(self):
        checkout = {
            "feature": {"name": "checkout"},
            "enabled": True,
            "feature_state_value": None,
        }
        payment = {
            "feature": {"name": "payment"},
            "enabled": False,
            "feature_state_value": "hold",
        }
        expected = {
            "checkout": {"enabled": True, "value": None},
            "payment": {"enabled": False, "value": "hold"},
        }
        self.flags = [checkout]
        await self.send()
        self.flags = [payment]
        await self.send()
        with self.assertRaises(LabError):
            self.observer.require_evaluation(0, "person", {}, expected)
        self.flags = [checkout, payment]
        await self.send()
        self.assertEqual(
            1, len(self.observer.require_evaluation(2, "person", {}, expected))
        )

    async def test_flag_named_name_is_a_valid_multiple_flag_expectation(self):
        self.observer.flag_names = ["name"]
        self.observer.flag = "name"
        self.flags = [
            {
                "feature": {"name": "name"},
                "enabled": True,
                "feature_state_value": "hello",
            }
        ]
        await self.send()
        self.assertEqual(
            1,
            len(
                self.observer.require_evaluation(
                    0, "person", {}, {"name": {"enabled": True, "value": "hello"}}
                )
            ),
        )

    async def test_duplicate_flags_fail_closed(self):
        row = {
            "feature": {"name": "checkout"},
            "enabled": True,
            "feature_state_value": None,
        }
        self.flags = [row, row]
        await self.send()
        with self.assertRaises(LabError):
            self.observer.require_evaluation(
                0, "person", {}, {"checkout": {"enabled": True, "value": None}}
            )


if __name__ == "__main__":
    unittest.main()
