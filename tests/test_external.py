import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from client_compatibility_lab.external import invoke, replay, wait_for_app, witnesses
from client_compatibility_lab.flagsmith_lab import LabError
from client_compatibility_lab.rehearsal import Rehearsal


class JourneyContractTests(unittest.IsolatedAsyncioTestCase):
    async def test_app_without_root_route_can_start(self):
        client = AsyncMock()
        client.get.return_value = SimpleNamespace(status_code=404)
        client.__aenter__.return_value = client
        process = SimpleNamespace(poll=lambda: None)
        with patch(
            "client_compatibility_lab.external.httpx.AsyncClient", return_value=client
        ):
            await wait_for_app("http://localhost", process)

    async def test_old_and_phase_aware_hooks(self):
        async def old(page, state):
            return page, state

        async def aware(page, state, *, phase, cohort):
            return page, state, phase, cohort

        self.assertEqual(
            ("page", "state"),
            await invoke(old, "page", "state", phase="rollback", cohort="canary"),
        )
        self.assertEqual(
            ("page", "state", "rollback", "canary"),
            await invoke(aware, "page", "state", phase="rollback", cohort="canary"),
        )

    async def test_revision_drift_blocks_recovery(self):
        report = {"recovery": {}, "revisions": {}}
        rehearsal = Rehearsal(None, None, {}, {}, {}, report)
        rehearsal.verify = AsyncMock(side_effect=LabError("revision drifted"))
        rehearsal.publish = AsyncMock()
        with self.assertRaisesRegex(LabError, "revision drifted"):
            await rehearsal.restore()
        rehearsal.publish.assert_not_awaited()
        self.assertEqual("ERROR", report["recovery"]["status"])

    async def test_candidate_publication_error_is_preserved(self):
        page = SimpleNamespace(evaluate=AsyncMock())
        rehearsal = SimpleNamespace(
            baseline_state={},
            candidate_state={},
            verify=AsyncMock(),
            publish=AsyncMock(side_effect=LabError("candidate publish failed")),
            restore=AsyncMock(),
        )
        report = {
            "cases": {"canary": {"steps": {}}},
            "revisions": {},
            "recovery": {},
        }
        args = SimpleNamespace(out=None, app_url="http://localhost", version="2.0.0")

        async def step(report, case, name, *args):
            report["cases"][case]["steps"][name] = {"status": "PASS"}

        with (
            patch(
                "client_compatibility_lab.external.make_session",
                AsyncMock(return_value=page),
            ),
            patch("client_compatibility_lab.external.run_step", step),
            self.assertRaisesRegex(LabError, "candidate publish failed"),
        ):
            await replay(
                None,
                None,
                args,
                rehearsal,
                report,
                None,
                None,
                {},
                {"canary": "identity"},
                {"uuid": "baseline"},
                None,
            )
        self.assertEqual("UNKNOWN", report["recovery"]["status"])
        rehearsal.restore.assert_not_awaited()


class CohortTests(unittest.TestCase):
    def test_missing_cohort_is_an_error(self):
        sdk = SimpleNamespace(get_identity_segments=lambda identity, traits: [])
        with (
            patch("client_compatibility_lab.external.Flagsmith", return_value=sdk),
            self.assertRaisesRegex(LabError, "both canary and holdback"),
        ):
            witnesses({}, 1, "2.0.0")


if __name__ == "__main__":
    unittest.main()
