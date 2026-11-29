import tempfile
import unittest
from copy import deepcopy
from pathlib import Path

import yaml

from client_compatibility_lab.flagsmith_lab import json_bytes
from client_compatibility_lab.models import digest
from client_compatibility_lab.verify_evidence import verify_evidence


def fixture(directory):
    path = Path(directory)
    flag = {
        "id": 1,
        "environment_default": {"enabled": False, "value": None},
        "ordinary_overrides": [],
        "prerequisites": [],
    }
    baseline = {
        "project_id": 1,
        "selected_flags": ["checkout"],
        "flags": {"checkout": flag},
    }
    candidate = deepcopy(baseline)
    candidate["flags"]["checkout"]["environment_default"]["enabled"] = True
    scenario = {
        "open": "/",
        "before_change": {"wait": "#quote", "remember": {"quote": "#quote"}},
        "after_change": {
            "click": "#buy",
            "expected_state": ["saved"],
            "expect": {"#receipt": "{{ quote }}"},
        },
    }
    for filename, value in (("baseline.json", baseline), ("candidate.json", candidate)):
        (path / filename).write_bytes(json_bytes(value))
    (path / "scenario.yml").write_text(yaml.safe_dump(scenario))
    hashes = {
        name: digest((path / filename).read_bytes())
        for name, filename in (
            ("baseline_sha256", "baseline.json"),
            ("candidate_sha256", "candidate.json"),
            ("scenario_sha256", "scenario.yml"),
        )
    }
    journal = [
        {
            "phase": "publish",
            "action": "update_flag",
            "flag": "checkout",
            "status": "confirmed",
            "before_uuid": "a",
            "after_uuid": "b",
            "before": baseline["flags"]["checkout"],
            "after": candidate["flags"]["checkout"],
        },
        {
            "phase": "restore",
            "action": "update_flag",
            "flag": "checkout",
            "status": "confirmed",
            "before_uuid": "b",
            "after_uuid": "c",
            "before": candidate["flags"]["checkout"],
            "after": baseline["flags"]["checkout"],
        },
    ]
    (path / "operations.json").write_bytes(json_bytes({"operations": journal}))
    revisions = {}
    for stage, revision, hash_key in (
        ("baseline", "a", "baseline_sha256"),
        ("candidate", "b", "candidate_sha256"),
        ("rollback", "c", "baseline_sha256"),
    ):
        revisions[stage] = {
            "verified": True,
            "stage": stage,
            "snapshot_sha256": hashes[hash_key],
            "flags": {"checkout": {"uuid": revision, "live_from": "now"}},
        }
    expected = {
        "baseline": {"checkout": {"enabled": False, "value": None}},
        "candidate": {"checkout": {"enabled": True, "value": None}},
    }
    stages = {
        "baseline_control": "baseline",
        "baseline": "baseline",
        "candidate_fresh": "candidate",
        "candidate_warm": "candidate",
        "before_rollback": "candidate",
        "rollback": "rollback",
        "rollback_warm": "rollback",
    }
    steps = {}
    sequence = 0
    transitions = {}
    for phase, stage in stages.items():
        if phase == "candidate_fresh":
            transitions["publish"] = {"start": sequence, "end": sequence}
        if phase == "rollback":
            transitions["restore"] = {"start": sequence, "end": sequence}
        evaluation = expected["candidate" if stage == "candidate" else "baseline"]
        two_windows = phase in ("baseline_control", "candidate_fresh", "rollback")
        events = [
            {
                "sequence": number,
                "http_status": 200,
                "identity": "person",
                "traits": {},
                "flags": deepcopy(evaluation),
            }
            for number in range(sequence, sequence + (2 if two_windows else 1))
        ]
        step = {
            "status": "PASS",
            "release_stage": stage,
            "revision_uuids": {
                "checkout": revisions[stage]["flags"]["checkout"]["uuid"]
            },
            "expected_evaluation": deepcopy(evaluation),
            "observations": events,
            "windows": {
                "open": [sequence, sequence + 1],
                "complete": [sequence + 1, sequence + 2],
            }
            if two_windows
            else {"action": [sequence, sequence + 1]},
        }
        if phase in (
            "baseline_control",
            "candidate_fresh",
            "candidate_warm",
            "rollback",
            "rollback_warm",
        ):
            step["checks"] = [
                {
                    "selector": "#receipt",
                    "comparison": "equals",
                    "expected": "ok",
                    "actual": "ok",
                    "passed": True,
                }
            ]
            step["persisted_state"] = {"after": ["saved"]}
        if phase in (
            "baseline_control",
            "candidate_fresh",
            "baseline",
            "before_rollback",
            "rollback",
        ):
            step["remembered"] = {"identity": "person", "quote": "ok"}
        steps[phase] = step
        sequence += 2 if two_windows else 1
    report = {
        "transition_windows": transitions,
        "transition_observations": {"publish": [], "restore": []},
        "schema_version": 2,
        "mode": "existing",
        "status": "PASS",
        "recovery": {"status": "VERIFIED", "management_verified": True},
        **hashes,
        "selected_flags": ["checkout"],
        "tracked_flags": ["checkout"],
        "change": {"baseline": baseline, "candidate": candidate},
        "operations": journal,
        "revisions": revisions,
        "expected": expected,
        "cases": {"journey": {"identity": "person", "traits": {}, "steps": steps}},
    }
    (path / "report.json").write_bytes(json_bytes(report))
    return report


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name)
        self.report = fixture(self.path)

    def save_report(self):
        (self.path / "report.json").write_bytes(json_bytes(self.report))

    def test_complete_evidence_passes(self):
        self.assertEqual(self.report["candidate_sha256"], verify_evidence(self.path))

    def test_missing_flag_response_fails(self):
        event = self.report["cases"]["journey"]["steps"]["candidate_fresh"][
            "observations"
        ][0]
        event["flags"] = {}
        self.save_report()
        with self.assertRaisesRegex(ValueError, "Unexpected observed"):
            verify_evidence(self.path)

    def test_wrong_persisted_state_fails(self):
        self.report["cases"]["journey"]["steps"]["rollback_warm"]["persisted_state"][
            "after"
        ] = []
        self.save_report()
        with self.assertRaisesRegex(ValueError, "Persisted state"):
            verify_evidence(self.path)

    def test_broken_revision_chain_fails(self):
        self.report["operations"][1]["before_uuid"] = "wrong"
        self.save_report()
        (self.path / "operations.json").write_bytes(
            json_bytes({"operations": self.report["operations"]})
        )
        with self.assertRaisesRegex(ValueError, "Broken revision"):
            verify_evidence(self.path)

    def test_phase_specific_checkout_path_mismatch_fails(self):
        scenario_path = self.path / "scenario.yml"
        scenario = yaml.safe_load(scenario_path.read_text())
        scenario["after_change"]["expect_by_phase"] = {
            "candidate_fresh": {"#checkout-path": "Checkout V2"}
        }
        scenario_path.write_text(yaml.safe_dump(scenario))
        self.report["scenario_sha256"] = digest(scenario_path.read_bytes())
        self.report["cases"]["journey"]["steps"]["candidate_fresh"]["checks"].append(
            {
                "selector": "#checkout-path",
                "comparison": "equals",
                "expected": "Checkout V2",
                "actual": "Checkout V1",
                "passed": True,
            }
        )
        self.save_report()
        with self.assertRaisesRegex(ValueError, "Journey check mismatch"):
            verify_evidence(self.path)

    def test_transition_overlap_fails(self):
        self.report["transition_windows"]["publish"]["end"] += 1
        self.save_report()
        with self.assertRaisesRegex(ValueError, "overlap"):
            verify_evidence(self.path)

    def test_changed_snapshot_bytes_fail(self):
        (self.path / "candidate.json").write_text("{}")
        with self.assertRaisesRegex(ValueError, "Digest mismatch"):
            verify_evidence(self.path)

    def test_missing_phase_fails(self):
        del self.report["cases"]["journey"]["steps"]["rollback_warm"]
        self.save_report()
        with self.assertRaises(KeyError):
            verify_evidence(self.path)


if __name__ == "__main__":
    unittest.main()
