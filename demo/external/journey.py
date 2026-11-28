"""Check that the receipt honors the price displayed at checkout."""


async def prepare(page, url, identity, *, phase="baseline", cohort="canary"):
    await page.set_extra_http_headers({"X-Lab-Identity": identity})
    async with page.expect_response(
        lambda response: (
            response.url == url + "/api/quotes" and response.request.method == "POST"
        )
    ) as received:
        await page.goto(url + "/builds/current/")
    response = await received.value
    assert response.ok, f"Quote failed with HTTP {response.status}"
    quote = await response.json()
    assert quote["evaluation"]["identity"] == identity
    assert quote["evaluation"]["app_version"] == "2.0.0"
    await page.locator('#checkout-view[data-ready="true"]').wait_for()
    quoted = await page.locator("#quote-total").inner_text()
    is_canary = cohort == "canary"
    expected = (
        "$31.99"
        if is_canary and phase in {"candidate_fresh", "before_rollback"}
        else "$28.99"
    )
    assert quoted == expected, f"Expected quote {expected}, got {quoted}"
    return quoted


async def verify(page, quoted, *, phase="candidate_warm"):
    async with page.expect_response(
        lambda response: (
            response.url.endswith("/api/orders") and response.request.method == "POST"
        )
    ) as received:
        await page.locator("#place-order").click()
    response = await received.value
    assert response.ok, f"Order failed with HTTP {response.status}"
    order = await response.json()
    assert order["evaluation"]["app_version"] == "2.0.0"
    await page.locator("#order-status").wait_for(state="visible")
    receipt = await page.locator("#order-status").inner_text()
    assert receipt == f"Order placed · Charged {quoted}", (
        f"Customer saw {quoted}, but receipt says {receipt}"
    )
