import unittest
from types import SimpleNamespace
from unittest.mock import patch

from client_compatibility_lab.existing import select_identity
from client_compatibility_lab.existing_flagsmith import (
    authenticate,
    list_items,
    publish_snapshot,
    verify_snapshot,
    writable_state,
)
from client_compatibility_lab.flagsmith_lab import LabError
from client_compatibility_lab.scenario import Scenario


class ExistingProjectTests(unittest.TestCase):
    def test_empty_variants_are_omitted_without_mutating_snapshot(self):
        source = {
            "environment_default": {"enabled": True, "variants": []},
            "segment_overrides": [{"segment": {"id": 7}, "variants": []}],
        }
        writable = writable_state(source)
        self.assertNotIn("variants", writable["environment_default"])
        self.assertNotIn("variants", writable["segment_overrides"][0])
        self.assertEqual([], source["environment_default"]["variants"])

    def test_pages_are_requested_from_the_configured_server(self):
        class Lab:
            def request(self, method, path):
                if path == "/first":
                    return {
                        "results": [1],
                        "next": "https://other.invalid/first?page=2",
                    }
                if path == "/first?page=2":
                    return {"results": [2], "next": None}
                raise AssertionError(path)

        self.assertEqual([1, 2], list(list_items(Lab(), "/first")))

    def test_find_or_create_checks_all_pages_before_creating(self):
        from client_compatibility_lab.flagsmith_lab import FlagsmithLab

        class Lab:
            def request(self, method, path, payload=None):
                if method != "GET":
                    raise AssertionError("The existing item must not be created again")
                if path == "/features/":
                    return {
                        "results": [{"name": "other", "type": "STANDARD"}],
                        "next": "https://flagsmith.example/features/?page=2",
                    }
                self_path = "/features/?page=2"
                if path != self_path:
                    raise AssertionError(f"Unexpected page {path}")
                return {
                    "results": [{"name": "target", "type": "STANDARD"}],
                    "next": None,
                }

        result = FlagsmithLab.find_or_create(
            Lab(), "/features/", "target", type="STANDARD"
        )
        self.assertEqual("target", result["name"])

    def test_api_key_does_not_bootstrap_local_admin(self):
        lab = SimpleNamespace(
            client=SimpleNamespace(headers={}), connect=lambda: self.fail()
        )
        authenticate(lab, "test-key")
        self.assertEqual("Api-Key test-key", lab.client.headers["Authorization"])

    def test_unexpected_revision_blocks_write_and_verification(self):
        class Lab:
            def live_revision(self, env):
                return {"uuid": "newer", "live_from": "time"}

            def request(self, *args, **kwargs):
                self.fail("A drifted revision must not be read or written")

        env = SimpleNamespace(feature_path="/flags/1/")
        previous = {"uuid": "old", "live_from": "time"}
        with self.assertRaisesRegex(LabError, "changed unexpectedly"):
            verify_snapshot(Lab(), env, {}, previous)
        with self.assertRaisesRegex(LabError, "changed before publication"):
            publish_snapshot(Lab(), env, previous, {})

    def test_projection_preserves_clone_key_and_unrelated_flags(self):
        clone = {
            "api_key": "clone-key",
            "feature_states": [
                {"feature": {"id": 1}, "value": "old"},
                {"feature": {"id": 2}, "value": "unchanged"},
            ],
            "project": {
                "segments": [
                    {
                        "id": 3,
                        "feature_states": [
                            {"feature": {"id": 2}, "value": "unrelated"}
                        ],
                    }
                ]
            },
        }
        candidate = {
            "api_key": "candidate-key",
            "feature_states": [
                {"feature": {"id": 1}, "value": "new"},
                {"feature": {"id": 2}, "value": "candidate-other"},
            ],
            "project": {
                "segments": [
                    {
                        "id": 3,
                        "feature_states": [
                            {"feature": {"id": 1}, "value": "candidate-override"},
                            {"feature": {"id": 2}, "value": "candidate-unrelated"},
                        ],
                    }
                ]
            },
        }

        class Lab:
            def request(self, method, path):
                return clone if path == "/clone/document/" else candidate

        documents = []

        def sdk(*, offline_mode, offline_handler):
            documents.append(offline_handler.get_environment())
            return SimpleNamespace(document=documents[-1])

        def evaluate(client, flag, identity, traits):
            value = next(
                item["value"]
                for item in client.document["feature_states"]
                if item["feature"]["id"] == 1
            )
            return {"name": flag, "enabled": True, "value": value}

        scenario = Scenario.model_validate(
            {
                "open": "/",
                "traits": {"version": "2.0.0"},
                "before_change": {"wait": "#ready", "remember": {"amount": "#amount"}},
                "after_change": {
                    "click": "#buy",
                    "expect": {"#receipt": "{{ amount }}"},
                },
            }
        )
        with (
            patch("client_compatibility_lab.existing.Flagsmith", side_effect=sdk),
            patch("client_compatibility_lab.existing.evaluated", side_effect=evaluate),
        ):
            identity, before, after = select_identity(
                Lab(),
                SimpleNamespace(environment_path="/clone/", feature_id=1),
                SimpleNamespace(environment_path="/candidate/"),
                "checkout",
                scenario,
            )
        self.assertEqual("flagguard-witness-0001", identity)
        self.assertEqual(("old", "new"), (before["value"], after["value"]))
        projection = documents[1]
        self.assertEqual("clone-key", projection["api_key"])
        self.assertIn(
            {"feature": {"id": 2}, "value": "unchanged"}, projection["feature_states"]
        )
        self.assertNotIn(
            {"feature": {"id": 2}, "value": "candidate-other"},
            projection["feature_states"],
        )
        self.assertEqual(
            {"candidate-override", "unrelated"},
            {
                item["value"]
                for item in projection["project"]["segments"][0]["feature_states"]
            },
        )
        self.assertEqual("old", clone["feature_states"][0]["value"])


if __name__ == "__main__":
    unittest.main()
