import asyncio
import json
import socket
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import uuid4

import uvicorn
from playwright.async_api import Error as BrowserError
from playwright.async_api import async_playwright

from .flagsmith_lab import LabError
from .gateway import CONFIG_PATH
from .models import Build, Case, Journey, Manifest


@asynccontextmanager
async def serve(app):
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        server = uvicorn.Server(
            uvicorn.Config(app, access_log=False, log_level="warning", lifespan="off")
        )
        task = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            async with asyncio.timeout(5):
                while not server.started:
                    if task.done():
                        await task
                        raise LabError("The client gateway exited during startup")
                    await asyncio.sleep(0.02)
            yield f"http://127.0.0.1:{port}"
        finally:
            server.should_exit = True
            await task


async def check_case(
    browser, url: str, case: Case, build: Build, journey: Journey, output: Path
) -> dict:
    result = {
        "id": case.id,
        "build_version": build.version,
        "build_sha256": build.sha256,
        "expected_version": "missing" if case.omit_version_header else build.version,
        "expected_payload": case.expected_payload,
        "checks": [],
    }
    context = await browser.new_context(
        viewport={"width": 640, "height": 540},
        extra_http_headers={"X-Lab-Identity": uuid4().hex},
    )
    async with context:
        await context.tracing.start(screenshots=True, snapshots=True, sources=True)
        page = await context.new_page()
        page.set_default_timeout(5000)
        if case.omit_version_header:

            async def omit_version(route):
                headers = await route.request.all_headers()
                headers.pop("x-client-version", None)
                await route.continue_(headers=headers)

            await page.route(f"{url}{CONFIG_PATH}", omit_version)

        try:
            async with page.expect_response(
                lambda response: (
                    response.url == f"{url}{CONFIG_PATH}"
                    and response.request.method == "GET"
                )
            ) as received:
                navigation = await page.goto(f"{url}/builds/{case.build}/")
                if not navigation or not navigation.ok:
                    raise LabError("The client build failed to load")
                result["observed_build_sha256"] = await navigation.header_value(
                    "x-lab-build-sha256"
                )
                if result["observed_build_sha256"] != build.sha256:
                    raise LabError("The page served a different client digest")

            response = await received.value
            result["http_status"] = response.status
            if not response.ok:
                detail = (await response.json()).get("detail", "Config request failed")
                raise LabError(
                    f"Config request returned HTTP {response.status}: {detail}"
                )
            result["observed_version"] = await response.header_value(
                "x-lab-evaluated-app-version"
            )
            result["payload"] = await response.json()
            await page.locator(journey.ready).wait_for(state="attached")

            def check(label, expected, actual):
                result["checks"].append(
                    {
                        "label": label,
                        "expected": expected,
                        "actual": actual,
                        "passed": json.dumps(expected, sort_keys=True)
                        == json.dumps(actual, sort_keys=True),
                    }
                )

            check(
                "Version used by Flagsmith",
                result["expected_version"],
                result["observed_version"],
            )
            check(
                "Payload consumed by the browser",
                case.expected_payload,
                result["payload"],
            )
            for selector, text in journey.text.items():
                locator = page.locator(selector)
                observed = (
                    (await locator.inner_text()).strip()
                    if await locator.is_visible()
                    else None
                )
                check(f"Visible text in {selector}", text, observed)
            for selector in journey.enabled:
                locator = page.locator(selector)
                enabled = await locator.is_visible() and await locator.is_enabled()
                check(f"Visible and enabled {selector}", True, enabled)
            result["status"] = (
                "PASS" if all(item["passed"] for item in result["checks"]) else "FAIL"
            )
        except (BrowserError, LabError, ValueError) as error:
            result.update(status="ERROR", error=str(error))
        finally:
            screenshot = f"{case.id}.png"
            trace = f"{case.id}.zip"
            artifact_errors = []
            try:
                await page.screenshot(path=output / screenshot, timeout=5000)
                result["screenshot"] = screenshot
            except BrowserError as error:
                artifact_errors.append(f"Screenshot: {error}")
            try:
                await context.tracing.stop(path=output / trace)
                result["trace"] = trace
            except BrowserError as error:
                artifact_errors.append(f"Trace: {error}")
            if artifact_errors:
                errors = [result["error"]] if "error" in result else []
                result.update(status="ERROR", error="\n".join(errors + artifact_errors))
    return result


async def run_cases(app, manifest: Manifest, output: Path) -> list[dict]:
    results = []
    async with serve(app) as url, async_playwright() as playwright:
        browser = await playwright.chromium.launch()
        try:
            for case in manifest.cases:
                result = await check_case(
                    browser,
                    url,
                    case,
                    manifest.builds[case.build],
                    manifest.checks[case.check],
                    output,
                )
                results.append(result)
                print(f"{result['status']:5} {case.id}", flush=True)
        finally:
            await browser.close()
    return results
