import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx

from client_compatibility_lab.flagsmith_lab import LabError, LabHTTPError
from client_compatibility_lab.release import (
    Release,
    operations,
    project_document,
    scope,
)


def flag(feature_id, enabled=False, prerequisites=()):
    return {
        "id": feature_id,
        "environment_default": {"enabled": enabled, "value": None},
        "ordinary_overrides": [],
        "prerequisites": list(prerequisites),
    }


def snapshots():
    baseline = {
        "project_id": 7,
        "selected_flags": ["checkout", "payment"],
        "flags": {
            "checkout": flag(1, True, ["old_payment"]),
            "old_payment": flag(2, True),
            "payment": flag(3),
        },
    }
    candidate = deepcopy(baseline)
    candidate["flags"]["checkout"]["prerequisites"] = ["payment"]
    candidate["flags"]["payment"]["environment_default"]["enabled"] = True
    return baseline, candidate


class ReleasePlanTests(unittest.TestCase):
    def test_plan_removes_before_adding_and_handles_dependency_only(self):
        baseline, candidate = snapshots()
        self.assertEqual(
            [
                {
                    "action": "remove_dependency",
                    "flag": "checkout",
                    "prerequisite": "old_payment",
                },
                {
                    "action": "add_dependency",
                    "flag": "checkout",
                    "prerequisite": "payment",
                },
                {"action": "update_flag", "flag": "payment"},
            ],
            operations(baseline, candidate),
        )

    def test_candidate_only_segment_is_projected_without_unrelated_states(self):
        baseline = {
            "api_key": "clone",
            "feature_states": [{"feature": {"id": 1}, "enabled": True}],
            "project": {
                "segments": [{"id": 8, "feature_states": [{"feature": {"id": 2}}]}]
            },
        }
        candidate = {
            "api_key": "candidate",
            "feature_states": [{"feature": {"id": 1}, "enabled": False}],
            "project": {
                "segments": [
                    {
                        "id": 9,
                        "feature_states": [
                            {"feature": {"id": 1}},
                            {"feature": {"id": 2}},
                        ],
                    }
                ]
            },
        }
        result = project_document(baseline, candidate, {1})
        self.assertEqual("clone", result["api_key"])
        self.assertEqual(
            [{"feature": {"id": 1}}], result["project"]["segments"][1]["feature_states"]
        )
        self.assertEqual(
            [{"feature": {"id": 2}}], result["project"]["segments"][0]["feature_states"]
        )
        self.assertEqual("clone", baseline["api_key"])
        self.assertEqual(1, len(baseline["project"]["segments"]))

    def test_scope_follows_prerequisites_and_dependents_across_environments(self):
        edge = {
            "feature": {"name": "checkout"},
            "prerequisite": {"name": "payment"},
            "segment": {
                "is_system": True,
                "rules": [
                    {
                        "type": "ANY",
                        "conditions": [
                            {
                                "property": '$.flags["payment"].enabled',
                                "operator": "NOT_EQUAL",
                                "value": "true",
                            }
                        ],
                        "rules": [],
                    }
                ],
            },
        }

        class Lab:
            def request(self, method, path):
                return {
                    "results": [edge]
                    if path.startswith("/candidate/") and "/features/1/" in path
                    else []
                }

        envs = [
            SimpleNamespace(environment_path="/source/"),
            SimpleNamespace(environment_path="/candidate/"),
        ]
        self.assertEqual(
            ["checkout", "payment"],
            scope(Lab(), envs, {"checkout": 1, "payment": 2}, ["checkout"]),
        )

    def test_partial_rejection_can_restore_only_confirmed_write(self):
        baseline = {
            "project_id": 7,
            "selected_flags": ["a", "b"],
            "flags": {"a": flag(1), "b": flag(2)},
        }
        candidate = deepcopy(baseline)
        for value in candidate["flags"].values():
            value["environment_default"]["enabled"] = True

        class Lab:
            def __init__(self):
                self.current = deepcopy(baseline)
                self.heads = {"a": "a0", "b": "b0"}
                self.parents = {}
                self.fail_b = True
                self.writes = []

            def live_revision(self, env):
                name = "a" if env.feature_id == 1 else "b"
                return {"uuid": self.heads[name], "live_from": "time"}

            def request(self, method, path, payload=None):
                if "/environment-feature-versions/" in path:
                    revision = path.split("/")[-2]
                    return {"previous_version_uuid": self.parents[revision]}
                if "/dependencies/" in path:
                    return {"results": []}
                name = "a" if "/features/1/" in path else "b"
                if method == "GET":
                    return {
                        "environment_default": self.current["flags"][name][
                            "environment_default"
                        ],
                        "segment_overrides": [],
                    }
                self.writes.append((method, path))
                if name == "b" and self.fail_b:
                    self.fail_b = False
                    raise LabHTTPError("rejected", 400)
                self.current["flags"][name]["environment_default"] = deepcopy(
                    payload["environment_default"]
                )
                previous = self.heads[name]
                revision = previous + "x"
                self.parents[revision] = previous
                self.heads[name] = revision
                return {}

        from client_compatibility_lab.flagsmith_lab import FlagEnvironment

        lab = Lab()
        env = FlagEnvironment(10, "clone", "clone", 7, 1, "")
        with tempfile.TemporaryDirectory() as output:
            release = Release(
                lab,
                env,
                env,
                env,
                {"a": 1, "b": 2},
                ["a", "b"],
                ["a", "b"],
                baseline,
                candidate,
                {},
                Path(output),
            )
            release.read = lambda environment: deepcopy(lab.current)
            release.verify_segments = lambda: None
            with self.assertRaisesRegex(LabError, "rejected"):
                release.apply(candidate, "publish")
            self.assertTrue(release.changed)
            self.assertFalse(release.uncertain)
            release.apply(baseline, "restore")
            self.assertEqual(baseline, lab.current)
            self.assertEqual(
                ["confirmed", "rejected", "confirmed"],
                [item["status"] for item in release.journal],
            )
            self.assertTrue(all("/clone/" in path for _, path in lab.writes))

    def test_inline_diff_describes_array_ids_and_handles_arbitrary_values(self):
        from client_compatibility_lab.existing import value_changes

        def default(value):
            return {
                "environment_default": {
                    "enabled": True,
                    "value": {"type": "string", "value": value},
                },
                "ordinary_overrides": [],
            }

        report = {
            "change": {
                "baseline": {
                    "flags": {
                        "options": default('[{"id":"old","name":"Old"}]'),
                        "policy": default("hold"),
                    }
                },
                "candidate": {
                    "flags": {
                        "options": default('[{"id":"new","name":"New"}]'),
                        "policy": default("reprice"),
                    }
                },
            }
        }
        result = value_changes(report)
        self.assertEqual(["Added: new", "Removed: old"], result["options"]["items"])
        self.assertEqual("hold", result["policy"]["before"]["value"]["value"])
        self.assertEqual("reprice", result["policy"]["after"]["value"]["value"])
        report["change"]["candidate"]["flags"]["policy"]["ordinary_overrides"] = [
            {
                "segment_id": 8,
                "rank": 0,
                "enabled": True,
                "value": {"type": "string", "value": "reprice"},
            }
        ]
        result = value_changes(report)
        self.assertEqual(8, result["policy"]["overrides"][0]["segment_id"])
        self.assertIsNone(result["policy"]["overrides"][0]["before"])

    def test_report_renders_when_an_older_release_has_no_diff_summary(self):
        from jinja2 import Environment, FileSystemLoader, select_autoescape

        templates = Environment(
            loader=FileSystemLoader(Path("client_compatibility_lab")),
            autoescape=select_autoescape(["html"]),
        )
        item = {"flags": {"checkout": {"prerequisites": []}}}
        report = {
            "status": "ERROR",
            "mode": "existing",
            "cases": {},
            "source": {"name": "baseline"},
            "candidate": {"name": "candidate"},
            "selected_flags": ["checkout"],
            "tracked_flags": ["checkout"],
            "change": {"baseline": item, "candidate": item},
            "revisions": {},
        }
        html = templates.get_template("journey_report.html").render(report=report)
        self.assertIn("checkout", html)
        self.assertIn("ERROR", html)

    def test_timeout_is_accepted_only_after_confirming_the_exact_commit(self):
        from client_compatibility_lab.flagsmith_lab import FlagEnvironment

        baseline = {
            "project_id": 7,
            "selected_flags": ["a"],
            "flags": {"a": flag(1)},
        }
        candidate = deepcopy(baseline)
        candidate["flags"]["a"]["environment_default"]["enabled"] = True

        class Lab:
            def __init__(self, commit):
                self.current = deepcopy(baseline)
                self.head = "initial"
                self.commit = commit

            def live_revision(self, _env):
                return {"uuid": self.head, "live_from": "time"}

            def request(self, method, path, payload=None):
                if "/environment-feature-versions/" in path:
                    return {"previous_version_uuid": "initial"}
                if path.endswith("/dependencies/"):
                    return {"results": []}
                if method == "GET":
                    return {
                        "environment_default": self.current["flags"]["a"][
                            "environment_default"
                        ],
                        "segment_overrides": [],
                    }
                if self.commit:
                    self.current = deepcopy(candidate)
                    self.head = "committed"
                raise httpx.ReadTimeout("test timeout")

        env = FlagEnvironment(10, "clone", "clone", 7, 1, "")
        for commit in (True, False):
            with self.subTest(commit=commit), tempfile.TemporaryDirectory() as output:
                lab = Lab(commit)
                release = Release(
                    lab,
                    env,
                    env,
                    env,
                    {"a": 1},
                    ["a"],
                    ["a"],
                    baseline,
                    candidate,
                    {},
                    Path(output),
                )
                release.read = lambda _env, lab=lab: deepcopy(lab.current)
                release.verify_segments = lambda: None
                if commit:
                    release.apply(candidate, "publish")
                    self.assertFalse(release.uncertain)
                    self.assertTrue(release.changed)
                    self.assertEqual("confirmed", release.journal[0]["status"])
                else:
                    with (
                        patch(
                            "client_compatibility_lab.release.monotonic",
                            side_effect=[0, 6],
                        ),
                        self.assertRaisesRegex(LabError, "uncertain"),
                    ):
                        release.apply(candidate, "publish")
                    self.assertTrue(release.uncertain)
                    self.assertEqual("ambiguous", release.journal[0]["status"])

    def test_custom_flag_reference_dependency_fails_closed(self):
        edge = {
            "feature": {"name": "checkout"},
            "prerequisite": {"name": "payment"},
            "segment": {"is_system": False},
        }

        class Lab:
            def request(self, method, path):
                return {"results": [edge]}

        with self.assertRaisesRegex(LabError, "Custom flag-reference"):
            scope(
                Lab(),
                [SimpleNamespace(environment_path="/source/")],
                {"checkout": 1, "payment": 2},
                ["checkout"],
            )


if __name__ == "__main__":
    unittest.main()
