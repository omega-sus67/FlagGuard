from contextlib import asynccontextmanager
from datetime import UTC, datetime
from uuid import uuid4

from playwright.async_api import Error as BrowserError

from .checkout import BASKET_CENTS, ORDER_PATH, QUOTE_PATH
from .flagsmith_lab import LabError, json_bytes


def money(cents: int) -> str:
    dollars, remainder = divmod(cents, 100)
    return f"${dollars:,}.{remainder:02d}"


def check(step: dict, label: str, expected, actual) -> None:
    step["checks"].append(
        {
            "label": label,
            "expected": expected,
            "actual": actual,
            "passed": json_bytes(expected) == json_bytes(actual),
        }
    )


@asynccontextmanager
async def checkout_session(browser, url, case, build, identity, output, label):
    context = await browser.new_context(
        viewport={"width": 620, "height": 510},
        extra_http_headers={"X-Lab-Identity": identity},
    )
    async with context:
        await context.tracing.start(screenshots=True, snapshots=True, sources=True)
        page = await context.new_page()
        page.set_default_timeout(5000)
        if case.cohort == "missing-version":

            async def omit_version(route):
                headers = await route.request.all_headers()
                headers.pop("x-client-version", None)
                await route.continue_(headers=headers)

            await page.route(f"{url}/api/**", omit_version)

        checkout = CheckoutSession(page, url, case, build, identity, output)
        try:
            yield checkout
        finally:
            trace = f"{case.id}-{label}.zip"
            await context.tracing.stop(path=output / trace)
            for step in checkout.steps:
                step["trace"] = trace


class CheckoutSession:
    def __init__(self, page, url, case, build, identity, output):
        self.page = page
        self.url = url
        self.case = case
        self.build = build
        self.identity = identity
        self.version = None if case.cohort == "missing-version" else build.version
        self.output = output
        self.steps = []
        self.quote = {}
        self.requests = []
        self.navigations = []
        self.document_token = uuid4().hex
        page.on("request", self.record_request)
        page.on("framenavigated", self.record_navigation)

    def record_request(self, request):
        if request.url in {self.url + QUOTE_PATH, self.url + ORDER_PATH}:
            self.requests.append(request.url)

    def record_navigation(self, frame):
        if frame == self.page.main_frame:
            self.navigations.append(frame.url)

    @asynccontextmanager
    async def step(self, name, revision):
        result = {
            "revision_uuid": revision["uuid"],
            "started_at": datetime.now(UTC).isoformat(),
            "checks": [],
        }
        self.steps.append(result)
        try:
            yield result
        except (BrowserError, LabError, ValueError) as error:
            result.update(status="ERROR", error=str(error))
        else:
            result["status"] = (
                "PASS"
                if result["checks"] and all(item["passed"] for item in result["checks"])
                else "FAIL"
            )
        path = f"{self.case.id}-{name}.png"
        try:
            await self.page.screenshot(path=self.output / path, timeout=5000)
            result["screenshot"] = path
        except BrowserError as error:
            result["artifact_error"] = f"Screenshot: {error}"
            result["status"] = "ERROR"
        result["finished_at"] = datetime.now(UTC).isoformat()

    async def purchase(self, result, fee, payload, reason):
        await self.open_quote(result, fee, payload, reason)
        if all(item["passed"] for item in result["checks"]):
            await self.submit(result, fee, payload, reason)

    def expect(self, path):
        return self.page.expect_response(
            lambda response: (
                response.url == self.url + path and response.request.method == "POST"
            )
        )

    async def response(self, received, result, name):
        response = await received.value
        result[f"{name}_http_status"] = response.status
        if not response.ok:
            raise LabError(
                f"{name.capitalize()} HTTP {response.status}: {await response.text()}"
            )
        data = await response.json()
        if not isinstance(data, dict):
            raise LabError(f"The {name} response was not a JSON object")
        result[name] = data
        check(result, f"Sandbox {name} created", 201, response.status)
        return response, data

    async def visible(self, selector):
        locator = self.page.locator(selector)
        return (
            (await locator.inner_text()).strip() if await locator.is_visible() else None
        )

    def evaluation_checks(self, result, evaluation, payload, reason):
        check(
            result,
            "Synthetic identity used by Flagsmith",
            self.identity,
            evaluation.get("identity"),
        )
        check(
            result,
            "Version trait used by Flagsmith",
            self.version,
            evaluation.get("app_version"),
        )
        check(
            result,
            "Flagsmith targeting reason",
            reason,
            evaluation.get("targeting_reason"),
        )
        check(result, "Flagsmith payload", payload, evaluation.get("config"))

    async def open_quote(self, result, fee, payload, reason):
        build_url = f"{self.url}/builds/{self.case.build}/"
        async with self.expect(QUOTE_PATH) as received:
            navigation = await self.page.goto(build_url)
            if not navigation or not navigation.ok:
                raise LabError("The checkout build failed to load")
            check(result, "Build document URL", build_url, navigation.url)
            check(
                result,
                "Frozen build SHA-256",
                self.build.sha256,
                await navigation.header_value("x-lab-build-sha256"),
            )
        _, self.quote = await self.response(received, result, "quote")
        check(result, "Quote ID issued", True, bool(self.quote.get("quote_id")))
        check(
            result,
            "Sandbox basket in cents",
            BASKET_CENTS,
            self.quote.get("basket_cents"),
        )
        check(result, "Quoted delivery fee in cents", fee, self.quote.get("fee_cents"))
        check(
            result,
            "Sandbox quoted total in cents",
            BASKET_CENTS + fee,
            self.quote.get("total_cents"),
        )
        self.evaluation_checks(
            result, self.quote.get("evaluation", {}), payload, reason
        )
        await self.page.locator('#checkout-view[data-ready="true"]').wait_for(
            state="attached"
        )
        await self.page.evaluate(
            "(token) => { globalThis.labDocument = token; }", self.document_token
        )
        check(
            result,
            "Client version displayed",
            f"Client {self.build.version}",
            await self.visible("#build-version"),
        )
        await self.quote_view_checks(result, fee)

    async def quote_view_checks(self, result, fee):
        check(
            result,
            "Displayed delivery fee",
            money(fee),
            await self.visible("#delivery-fee"),
        )
        check(
            result,
            "Displayed checkout total",
            money(BASKET_CENTS + fee),
            await self.visible("#quote-total"),
        )
        button = self.page.locator("#place-order")
        check(
            result,
            "Order button available",
            True,
            await button.is_visible() and await button.is_enabled(),
        )

    async def submit(self, result, fee, payload, reason):
        if not self.quote.get("quote_id"):
            raise LabError("No original quote was captured for this checkout")
        result["original_quote_id"] = self.quote["quote_id"]
        result["displayed_total_before_submit"] = await self.visible("#quote-total")
        await self.quote_view_checks(result, fee)
        async with self.expect(ORDER_PATH) as received:
            await self.page.locator("#place-order").click()
        response, receipt = await self.response(received, result, "receipt")
        self.evaluation_checks(result, receipt.get("evaluation", {}), payload, reason)
        check(
            result,
            "Order request sent the original quote",
            {"quote_id": self.quote["quote_id"]},
            response.request.post_data_json,
        )
        check(
            result,
            "Receipt refers to the original quote",
            self.quote["quote_id"],
            receipt.get("quote_id"),
        )
        check(result, "Order ID issued", True, bool(receipt.get("order_id")))
        check(
            result,
            "Receipt preserves the sandbox quote in cents",
            BASKET_CENTS + fee,
            receipt.get("quoted_total_cents"),
        )
        check(
            result,
            "Delivery fee actually charged in cents",
            fee,
            receipt.get("charged_fee_cents"),
        )
        check(
            result,
            "Total actually charged in cents",
            BASKET_CENTS + fee,
            receipt.get("charged_total_cents"),
        )
        check(
            result,
            "Same checkout document",
            self.document_token,
            await self.page.evaluate("() => globalThis.labDocument ?? null"),
        )
        check(result, "Page navigations", 1, len(self.navigations))
        check(
            result, "Quote request count", 1, self.requests.count(self.url + QUOTE_PATH)
        )
        check(
            result, "Order request count", 1, self.requests.count(self.url + ORDER_PATH)
        )
        await self.page.locator("#order-status").wait_for(state="visible")
        check(
            result,
            "Visible receipt agrees with the server",
            f"Order placed · Charged {money(receipt['charged_total_cents'])}",
            await self.visible("#order-status"),
        )
