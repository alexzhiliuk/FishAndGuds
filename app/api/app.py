from datetime import date
import hashlib
import hmac
import json
import logging
from pathlib import Path
import time
from urllib.parse import parse_qsl

from aiogram import Bot, Dispatcher
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import Update
from fastapi import FastAPI, Header, HTTPException, Request, status
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import ValidationError

from app.cache import RedisJsonCache
from app.config import Settings
from app.services import ApplicationSettingsService, MarketingService

logger = logging.getLogger(__name__)
TELEGRAM_UPDATE_DEDUP_TTL_SECONDS = 86_400
TELEGRAM_WEBAPP_AUTH_TTL_SECONDS = 86_400


def verify_telegram_webapp_admin(
    init_data: str,
    bot_token: str,
    admin_ids: tuple[int, ...],
    *,
    now_ts: float | None = None,
) -> int | None:
    if not init_data or not bot_token or not admin_ids:
        return None
    pairs = parse_qsl(init_data, keep_blank_values=True)
    data = dict(pairs)
    received_hash = data.pop("hash", "")
    if not received_hash:
        return None
    auth_date_raw = data.get("auth_date")
    if not auth_date_raw or not auth_date_raw.isdigit():
        return None
    current_ts = time.time() if now_ts is None else now_ts
    if abs(current_ts - int(auth_date_raw)) > TELEGRAM_WEBAPP_AUTH_TTL_SECONDS:
        return None
    check_string = "\n".join(f"{key}={value}" for key, value in sorted(data.items()))
    secret_key = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
    expected_hash = hmac.new(
        secret_key, check_string.encode(), hashlib.sha256
    ).hexdigest()
    if not hmac.compare_digest(expected_hash, received_hash):
        return None
    user_raw = data.get("user")
    if not user_raw:
        return None
    try:
        user_payload = json.loads(user_raw)
        user_id = int(user_payload["id"])
    except (ValueError, TypeError, KeyError):
        return None
    return user_id if user_id in admin_ids else None


def create_api(
    *,
    bot: Bot | None = None,
    dispatcher: Dispatcher | None = None,
    webhook_path: str = "/telegram/webhook",
    webhook_secret: str | None = None,
    cache: RedisJsonCache | None = None,
    session_factory=None,
    settings: Settings | None = None,
) -> FastAPI:
    api = FastAPI(title="Restaurant Loyalty Bot", version="1.0.0")

    @api.get("/healthz")
    async def health():
        return {"status": "ok"}

    @api.get("/registration", include_in_schema=False)
    async def registration_page():
        return FileResponse(
            Path(__file__).resolve().parent.parent / "web" / "registration.html",
            media_type="text/html",
            headers={"Cache-Control": "no-store"},
        )

    @api.get("/marketing", include_in_schema=False)
    async def marketing_page():
        return FileResponse(
            Path(__file__).resolve().parent.parent / "web" / "marketing.html",
            media_type="text/html",
            headers={"Cache-Control": "no-store"},
        )

    if session_factory is not None:
        if settings is not None:

            @api.get("/marketing/data", include_in_schema=False)
            async def marketing_data(
                days: int | None = 30,
                link_id: int | None = None,
                start_date: date | None = None,
                end_date: date | None = None,
                x_telegram_init_data: str | None = Header(default=None),
            ):
                admin_id = verify_telegram_webapp_admin(
                    x_telegram_init_data or "",
                    settings.bot_token,
                    settings.admin_ids,
                )
                if admin_id is None:
                    raise HTTPException(
                        status_code=status.HTTP_403_FORBIDDEN,
                        detail="Admin Telegram WebApp authentication required",
                    )
                if days is not None and days <= 0:
                    days = None
                async with session_factory() as session:
                    return await MarketingService(session).dashboard_data(
                        days=days,
                        link_id=link_id,
                        start_date=start_date,
                        end_date=end_date,
                        tz_name=settings.timezone,
                    )

        @api.get("/registration/config", include_in_schema=False)
        async def registration_config():
            async with session_factory() as session:
                documents = await ApplicationSettingsService(
                    session
                ).registration_documents()
            return {
                "privacy_policy_url": (
                    "/registration/documents/privacy_policy"
                    if documents[ApplicationSettingsService.PRIVACY_POLICY]
                    else None
                ),
                "loyalty_rules_url": (
                    "/registration/documents/loyalty_rules"
                    if documents[ApplicationSettingsService.LOYALTY_RULES]
                    else None
                ),
            }

        if bot is not None:

            @api.get(
                "/registration/documents/{document_key}",
                include_in_schema=False,
            )
            async def registration_document(document_key: str):
                if document_key not in ApplicationSettingsService.DOCUMENT_KEYS:
                    raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
                async with session_factory() as session:
                    document = await ApplicationSettingsService(session).get_document(
                        document_key
                    )
                if document is None:
                    raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
                try:
                    content = await bot.download(document.file_id)
                except TelegramBadRequest as exc:
                    logger.warning(
                        "Registration PDF is unavailable document=%s", document_key
                    )
                    raise HTTPException(status_code=status.HTTP_404_NOT_FOUND) from exc
                if content is None:
                    raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
                content.seek(0)
                return StreamingResponse(
                    content,
                    media_type="application/pdf",
                    headers={"Content-Disposition": "inline"},
                )

    if cache is not None:

        @api.get("/readyz")
        async def readiness():
            if not await cache.ping():
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail="Redis is unavailable",
                )
            return {"status": "ready"}

    if bot is not None and dispatcher is not None and webhook_secret:

        @api.post(webhook_path, include_in_schema=False)
        async def telegram_webhook(
            request: Request,
            x_telegram_bot_api_secret_token: str | None = Header(default=None),
        ):
            received_secret = x_telegram_bot_api_secret_token or ""
            if not hmac.compare_digest(received_secret, webhook_secret):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Invalid webhook secret",
                )
            try:
                payload = await request.json()
                update = Update.model_validate(payload, context={"bot": bot})
            except (ValueError, ValidationError):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Invalid Telegram update",
                ) from None
            if cache is not None:
                claimed = await cache.claim(
                    f"telegram:update:{update.update_id}",
                    TELEGRAM_UPDATE_DEDUP_TTL_SECONDS,
                )
                if not claimed:
                    logger.info(
                        "Duplicate Telegram update ignored update_id=%s",
                        update.update_id,
                    )
                    return {"ok": True}
            try:
                await dispatcher.feed_update(bot, update)
            except TelegramBadRequest as exc:
                if "query is too old" not in str(exc).lower():
                    logger.exception(
                        "Telegram update failed update_id=%s", update.update_id
                    )
                else:
                    logger.warning(
                        "Expired Telegram callback ignored update_id=%s",
                        update.update_id,
                    )
            except Exception:
                # Telegram retries every non-2xx response. Since handlers can already
                # have committed side effects, acknowledge and log instead of
                # executing the same update repeatedly.
                logger.exception(
                    "Telegram update failed and will not be retried update_id=%s",
                    update.update_id,
                )
            return {"ok": True}

    return api
