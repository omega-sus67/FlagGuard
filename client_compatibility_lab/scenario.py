"""Declarative browser journeys for an existing application."""

import re
from typing import Annotated, Literal

from playwright.async_api import expect as expect_locator
from pydantic import Field, JsonValue, field_validator, model_validator

from .models import Input

NonEmpty = Annotated[str, Field(min_length=1)]
VariableName = Annotated[str, Field(pattern=r"^[a-zA-Z_][a-zA-Z0-9_]*$")]
TOKEN = re.compile(r"{{\s*([a-zA-Z_][a-zA-Z0-9_]*)\s*}}")


class BeforeChange(Input):
    wait: NonEmpty
    remember: dict[VariableName, NonEmpty] = Field(min_length=1)


class AfterChange(Input):
    expected_state: JsonValue = None
    wait_after_first_click: NonEmpty | None = None
    click: NonEmpty | Annotated[list[NonEmpty], Field(min_length=1)]
    expect: dict[NonEmpty, NonEmpty] = Field(default_factory=dict)
    expect_contains: dict[NonEmpty, NonEmpty] = Field(default_factory=dict)
    expect_by_phase: dict[
        Literal[
            "baseline_control",
            "candidate_fresh",
            "candidate_warm",
            "rollback",
            "rollback_warm",
        ],
        dict[NonEmpty, NonEmpty],
    ] = Field(default_factory=dict)

    @model_validator(mode="after")
    def has_assertions(self):
        if not self.expect and not self.expect_contains:
            raise ValueError("At least one expectation is required")
        return self


class Scenario(Input):
    open: NonEmpty
    baseline_open: NonEmpty | None = None
    timeout_ms: Annotated[int, Field(strict=True, gt=0, le=120_000)] = 5000
    identity: NonEmpty | None = None
    traits: dict[NonEmpty, str | bool | int | float | None] = Field(
        default_factory=dict
    )
    headers: dict[NonEmpty, NonEmpty] = Field(default_factory=dict)
    before_change: BeforeChange
    after_change: AfterChange

    @field_validator("open", "baseline_open")
    @classmethod
    def local_path(cls, value):
        if value is None:
            return value
        if not value.startswith("/") or value.startswith("//") or "\\" in value:
            raise ValueError("open must be an absolute path on the app's origin")
        return value

    @model_validator(mode="after")
    def valid_templates(self):
        if "identity" in self.before_change.remember:
            raise ValueError("identity is reserved for the selected test identity")
        variables = set(self.before_change.remember) | {"identity"}
        for template in [
            *self.headers.values(),
            *self.after_change.expect.values(),
            *self.after_change.expect_contains.values(),
            *(
                value
                for checks in self.after_change.expect_by_phase.values()
                for value in checks.values()
            ),
        ]:
            if set(TOKEN.findall(template)) - variables:
                raise ValueError("A template references an unknown remembered value")
        for template in self.headers.values():
            if set(TOKEN.findall(template)) - {"identity"}:
                raise ValueError("Headers can only reference identity")
        return self


def render(template: str, variables: dict[str, str]) -> str:
    return TOKEN.sub(lambda match: variables[match.group(1)], template)


async def prepare(page, app_url: str, identity: str, scenario: Scenario):
    variables = {"identity": identity}
    await page.set_extra_http_headers(
        {name: render(value, variables) for name, value in scenario.headers.items()}
    )
    navigation = await page.goto(app_url.rstrip("/") + scenario.open)
    if not navigation or not navigation.ok:
        raise AssertionError("Application page did not load successfully")
    await page.locator(scenario.before_change.wait).wait_for(state="visible")
    for name, selector in scenario.before_change.remember.items():
        variables[name] = (await page.locator(selector).inner_text()).strip()
    return variables


async def verify(
    page,
    variables: dict[str, str],
    scenario: Scenario,
    record_state=None,
    *,
    phase=None,
):
    clicks = scenario.after_change.click
    selectors = [clicks] if isinstance(clicks, str) else clicks
    if record_state:
        await record_state("before")
    await page.locator(selectors[0]).click()
    if scenario.after_change.wait_after_first_click:
        await page.locator(scenario.after_change.wait_after_first_click).wait_for(
            state="visible"
        )
    if record_state:
        await record_state("after")
    for selector in selectors[1:]:
        await page.locator(selector).click()
    checks = []
    if scenario.after_change.expect_by_phase and phase is None:
        raise ValueError("A phase is required for phase-specific expectations")
    for contains, assertions in (
        (False, scenario.after_change.expect),
        (True, scenario.after_change.expect_contains),
        (False, scenario.after_change.expect_by_phase.get(phase, {})),
    ):
        for selector, template in assertions.items():
            locator = page.locator(selector)
            expected = render(template, variables)
            try:
                await expect_locator(locator).to_be_visible(timeout=scenario.timeout_ms)
                if contains:
                    await expect_locator(locator).to_contain_text(
                        expected, timeout=scenario.timeout_ms
                    )
                else:
                    await expect_locator(locator).to_have_text(
                        expected, timeout=scenario.timeout_ms
                    )
            except AssertionError:
                pass
            actual = (
                (await locator.inner_text()).strip()
                if await locator.is_visible()
                else None
            )
            passed = actual is not None and (
                expected in actual if contains else expected == actual
            )
            checks.append(
                {
                    "selector": selector,
                    "expected": expected,
                    "actual": actual,
                    "comparison": "contains" if contains else "equals",
                    "passed": passed,
                }
            )
    return checks
