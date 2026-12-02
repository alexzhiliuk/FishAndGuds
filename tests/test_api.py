from contextlib import asynccontextmanager
import hashlib
import hmac
from io import BytesIO
import json
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import urlencode

import httpx
import pytest

from app.api.app import create_api, verify_telegram_webapp_admin
from app.services import ApplicationSettingsService, MarketingService


@pytest.mark.asyncio
async def test_healthcheck_without_bot_does_not_expose_webhook():
    app = create_api()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/healthz")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
    business_paths = {
        route.path
        for route in app.routes
        if not route.path.startswith("/docs")
        and route.path != "/openapi.json"
        and route.path != "/redoc"
    }
    assert business_paths == {"/healthz", "/registration", "/marketing"}


@pytest.mark.asyncio
async def test_registration_page_is_served():
    app = create_api()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/registration")
    assert response.status_code == 200
    assert "Анкета участника" in response.text
    assert 'type="date"' not in response.text
    assert 'aria-haspopup="dialog"' in response.text
    assert 'aria-label="Месяц"' in response.text
    assert 'aria-label="Год"' in response.text
    assert '<button id="submit" type="submit">' in response.text
    assert '<span class="required-star">*</span>' in response.text


@pytest.mark.asyncio
async def test_registration_uses_same_admin_pdf_documents(session):
    service = ApplicationSettingsService(session)
    await service.update_document(
        service.PRIVACY_POLICY, "privacy-file-id", "privacy.pdf"
    )

    @asynccontextmanager
    async def session_factory():
        yield session

    bot = SimpleNamespace(
        download=AsyncMock(return_value=BytesIO(b"%PDF-1.4 test policy"))
    )
    app = create_api(bot=bot, session_factory=session_factory)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        config = await client.get("/registration/config")
        document = await client.get("/registration/documents/privacy_policy")

    assert config.json() == {
        "privacy_policy_url": "/registration/documents/privacy_policy",
        "loyalty_rules_url": None,
    }
    assert document.status_code == 200
    assert document.headers["content-type"] == "application/pdf"
    assert document.content.startswith(b"%PDF-")
    bot.download.assert_awaited_once_with("privacy-file-id")


class DispatcherStub:
    def __init__(self):
        self.updates = []

    async def feed_update(self, bot, update):
        self.updates.append((bot, update))


class CacheStub:
    def __init__(self):
        self.keys = set()

    async def ping(self):
        return True

    async def claim(self, key, ttl_seconds):
        if key in self.keys:
            return False
        self.keys.add(key)
        return True


@pytest.mark.asyncio
async def test_telegram_webhook_checks_secret_and_feeds_update():
    bot = object()
    dispatcher = DispatcherStub()
    app = create_api(bot=bot, dispatcher=dispatcher, webhook_secret="test_secret")
    transport = httpx.ASGITransport(app=app)

    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        forbidden = await client.post("/telegram/webhook", json={"update_id": 1})
        accepted = await client.post(
            "/telegram/webhook",
            json={"update_id": 2},
            headers={"X-Telegram-Bot-Api-Secret-Token": "test_secret"},
        )

    assert forbidden.status_code == 403
    assert accepted.status_code == 200
    assert accepted.json() == {"ok": True}
    assert len(dispatcher.updates) == 1
    assert dispatcher.updates[0][0] is bot
    assert dispatcher.updates[0][1].update_id == 2


@pytest.mark.asyncio
async def test_telegram_webhook_rejects_invalid_update():
    app = create_api(
        bot=object(), dispatcher=DispatcherStub(), webhook_secret="test_secret"
    )
    transport = httpx.ASGITransport(app=app)

    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/telegram/webhook",
            content=b"not-json",
            headers={"X-Telegram-Bot-Api-Secret-Token": "test_secret"},
        )

    assert response.status_code == 400


@pytest.mark.asyncio
async def test_telegram_webhook_deduplicates_update_id():
    dispatcher = DispatcherStub()
    app = create_api(
        bot=object(),
        dispatcher=dispatcher,
        webhook_secret="test_secret",
        cache=CacheStub(),
    )
    transport = httpx.ASGITransport(app=app)
    headers = {"X-Telegram-Bot-Api-Secret-Token": "test_secret"}

    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        first = await client.post(
            "/telegram/webhook", json={"update_id": 10}, headers=headers
        )
        duplicate = await client.post(
            "/telegram/webhook", json={"update_id": 10}, headers=headers
        )

    assert first.status_code == 200
    assert duplicate.status_code == 200
    assert len(dispatcher.updates) == 1


@pytest.mark.asyncio
async def test_telegram_webhook_acknowledges_handler_error_to_prevent_retries():
    class FailingDispatcher:
        async def feed_update(self, bot, update):
            raise RuntimeError("handler failed after a side effect")

    app = create_api(
        bot=object(),
        dispatcher=FailingDispatcher(),
        webhook_secret="test_secret",
        cache=CacheStub(),
    )
    transport = httpx.ASGITransport(app=app)

    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/telegram/webhook",
            json={"update_id": 11},
            headers={"X-Telegram-Bot-Api-Secret-Token": "test_secret"},
        )

    assert response.status_code == 200
    assert response.json() == {"ok": True}


def _build_webapp_init_data(
    *, bot_token: str, user_id: int, auth_date: int | None = None
) -> str:
    params = {
        "auth_date": str(auth_date if auth_date is not None else int(time.time())),
        "query_id": "AAHdF6IQAAAAAN0XohDhrOrc",
        "user": json.dumps(
            {"id": user_id, "first_name": "Admin"}, separators=(",", ":")
        ),
    }
    data_check_string = "\n".join(f"{k}={v}" for k, v in sorted(params.items()))
    secret_key = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
    params["hash"] = hmac.new(
        secret_key, data_check_string.encode(), hashlib.sha256
    ).hexdigest()
    return urlencode(params)


def test_verify_telegram_webapp_admin_checks_signature_age_and_admin_id():
    token = "123456:TEST_BOT_TOKEN"
    now = 1_700_000_000
    valid = _build_webapp_init_data(bot_token=token, user_id=42, auth_date=now - 60)

    assert verify_telegram_webapp_admin(valid, token, (42,), now_ts=now) == 42
    assert verify_telegram_webapp_admin(valid, token, (99,), now_ts=now) is None
    assert verify_telegram_webapp_admin(valid, "wrong:token", (42,), now_ts=now) is None
    assert verify_telegram_webapp_admin(valid + "x", token, (42,), now_ts=now) is None

    expired = _build_webapp_init_data(
        bot_token=token, user_id=42, auth_date=now - 90_000
    )
    assert verify_telegram_webapp_admin(expired, token, (42,), now_ts=now) is None


@pytest.mark.asyncio
async def test_marketing_widget_page_and_authorized_data_api(session):
    service = MarketingService(session)
    link = await service.create_link("ВК Таргет", code="vk_target")
    await service.track_start(7001, "vk_target", is_registered=False)

    @asynccontextmanager
    async def session_factory():
        yield session

    token = "123456:TEST_BOT_TOKEN"
    settings = SimpleNamespace(
        bot_token=token,
        admin_ids=(42,),
        timezone="Europe/Minsk",
    )
    app = create_api(session_factory=session_factory, settings=settings)
    transport = httpx.ASGITransport(app=app)

    admin_init = _build_webapp_init_data(bot_token=token, user_id=42)
    guest_init = _build_webapp_init_data(bot_token=token, user_id=777)

    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        page = await client.get("/marketing")
        no_auth = await client.get("/marketing/data")
        guest_auth = await client.get(
            "/marketing/data", headers={"X-Telegram-Init-Data": guest_init}
        )
        ok = await client.get(
            f"/marketing/data?days=14&link_id={link.id}",
            headers={"X-Telegram-Init-Data": admin_init},
        )

    assert page.status_code == 200
    assert "text/html" in page.headers["content-type"]
    assert "telegram-web-app.js" in page.text
    assert no_auth.status_code == 403
    assert guest_auth.status_code == 403
    assert ok.status_code == 200
    payload = ok.json()
    assert payload["summary"]["total_visits"] == 1
    assert payload["summary"]["new_visitors"] == 1
    assert len(payload["daily"]) == 14
    assert payload["campaigns"][0]["id"] == link.id
    assert str(link.id) in payload["daily_by_link"]

    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        ranged = await client.get(
            f"/marketing/data?start_date={payload['today']}&end_date={payload['today']}",
            headers={"X-Telegram-Init-Data": admin_init},
        )
    assert ranged.status_code == 200
    assert len(ranged.json()["daily"]) == 1
