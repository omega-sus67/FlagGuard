import asyncio
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from pydantic import ValidationError

from client_compatibility_lab.scenario import Scenario, render, verify


class ScenarioTests(unittest.TestCase):
    def input(self):
        return {
            "open": "/checkout",
            "traits": {"version": "2.0.0"},
            "headers": {"X-Identity": "{{ identity }}"},
            "before_change": {"wait": "#ready", "remember": {"quote": "#total"}},
            "after_change": {
                "click": "#pay",
                "expect_contains": {"#receipt": "{{ quote }}"},
            },
        }

    def test_valid_journey_and_literal_templates(self):
        scenario = Scenario.model_validate(self.input())
        self.assertEqual(
            "Paid ${{ untouched }}",
            render("Paid {{ quote }}", {"quote": "${{ untouched }}"}),
        )
        self.assertEqual("/checkout", scenario.open)

    def test_unknown_and_reserved_variables_rejected(self):
        data = self.input()
        data["after_change"]["expect_contains"]["#receipt"] = "{{ missing }}"
        with self.assertRaises(ValidationError):
            Scenario.model_validate(data)
        data = self.input()
        data["before_change"]["remember"]["identity"] = "#other"
        with self.assertRaises(ValidationError):
            Scenario.model_validate(data)

    def test_external_origin_and_missing_assertion_rejected(self):
        data = self.input()
        data["open"] = "//other.example/checkout"
        with self.assertRaises(ValidationError):
            Scenario.model_validate(data)
        data = self.input()
        data["after_change"]["expect_contains"] = {}
        with self.assertRaises(ValidationError):
            Scenario.model_validate(data)

    def test_baseline_control_path_stays_on_app_origin(self):
        data = self.input()
        data["baseline_open"] = "//outside.example/control"
        with self.assertRaises(ValidationError):
            Scenario.model_validate(data)

    def test_state_reads_bracket_first_committed_action(self):
        data = self.input()
        data["after_change"].update(
            click=["#save", "#return"], wait_after_first_click="#saved"
        )
        scenario = Scenario.model_validate(data)
        events = []
        page = MagicMock()

        def locator(selector):
            item = AsyncMock()
            item.inner_text.return_value = "10"
            item.is_visible.return_value = True
            item.click.side_effect = lambda: events.append(selector)
            item.wait_for.side_effect = lambda **kwargs: events.append(selector)
            return item

        page.locator.side_effect = locator

        async def read(moment):
            events.append(moment)

        with patch(
            "client_compatibility_lab.scenario.expect_locator", return_value=AsyncMock()
        ):
            asyncio.run(verify(page, {"quote": "10"}, scenario, read))
        self.assertEqual(["before", "#save", "#saved", "after", "#return"], events)

    def test_phase_specific_assertions_validate_and_use_phase(self):
        data = self.input()
        data["after_change"]["expect_by_phase"] = {
            "candidate_fresh": {"#path": "Checkout V2"},
        }
        scenario = Scenario.model_validate(data)
        page = MagicMock()

        def locator(selector):
            item = AsyncMock()
            item.inner_text.return_value = (
                "Checkout V2" if selector == "#path" else "Paid 10"
            )
            item.is_visible.return_value = True
            return item

        page.locator.side_effect = locator
        with patch(
            "client_compatibility_lab.scenario.expect_locator", return_value=AsyncMock()
        ):
            checks = asyncio.run(
                verify(page, {"quote": "10"}, scenario, phase="candidate_fresh")
            )
        self.assertTrue(all(check["passed"] for check in checks))
        self.assertEqual("#path", checks[-1]["selector"])
        with self.assertRaisesRegex(ValueError, "phase is required"):
            asyncio.run(verify(page, {"quote": "10"}, scenario))
        data["after_change"]["expect_by_phase"] = {"unknown": {"#path": "V2"}}
        with self.assertRaises(ValidationError):
            Scenario.model_validate(data)

    def test_multiple_actions_and_timeout(self):
        data = self.input()
        self.assertEqual(5000, Scenario.model_validate(data).timeout_ms)
        data["after_change"]["click"] = ["#save", "#settings"]
        data["timeout_ms"] = 30_000
        scenario = Scenario.model_validate(data)
        self.assertEqual(["#save", "#settings"], scenario.after_change.click)
        self.assertEqual(30_000, scenario.timeout_ms)
        data["after_change"]["click"] = []
        with self.assertRaises(ValidationError):
            Scenario.model_validate(data)


if __name__ == "__main__":
    unittest.main()
