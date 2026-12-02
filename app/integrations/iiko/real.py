import asyncio
import base64
import json
import logging
import math
import time
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from typing import Any

import httpx

from app.integrations.iiko.client import IikoClient
from app.integrations.iiko.dto import (
    CustomerCreate,
    CustomerInfo,
    IikoOrganization,
    LoyaltyTransaction,
    SalesVisitRecord,
)
from app.integrations.iiko.exceptions import (
    IikoAuthenticationError,
    IikoRequestError,
    IikoUnavailableError,
)

logger = logging.getLogger(__name__)


class RealIikoClient(IikoClient):
    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        app_id: str,
        client_secret: str,
        timeout: float = 15.0,
        request_interval: float = 1.0,
        rate_limit_retries: int = 3,
        max_rate_limit_wait: float = 30.0,
        transport=None,
    ):
        self._http = httpx.AsyncClient(
            base_url=base_url.rstrip("/"), timeout=timeout, transport=transport
        )
        self.api_key, self.app_id, self.client_secret = api_key, app_id, client_secret
        self._token: str | None = None
        self._token_expires_at: datetime | None = None
        self._request_interval = request_interval
        self._rate_limit_retries = rate_limit_retries
        self._max_rate_limit_wait = max_rate_limit_wait
        self._request_lock = asyncio.Lock()
        self._token_lock = asyncio.Lock()
        self._next_request_at = 0.0
        self._rate_limited_until = 0.0

    @staticmethod
    def _retry_after(response: httpx.Response, attempt: int) -> float:
        value = response.headers.get("Retry-After", "")
        try:
            delay = float(value)
        except ValueError:
            try:
                date = parsedate_to_datetime(value)
                if date.tzinfo is None:
                    date = date.replace(tzinfo=timezone.utc)
                delay = (date - datetime.now(timezone.utc)).total_seconds()
            except (ValueError, TypeError, OverflowError):
                delay = 2.0**attempt
        return max(0.0, delay) if math.isfinite(delay) else 2.0**attempt

    async def _post(
        self, endpoint: str, *, json: dict[str, Any], headers=None, retry_429=False
    ) -> httpx.Response:
        for attempt in range(self._rate_limit_retries + 1):
            async with self._request_lock:
                now = time.monotonic()
                cooldown = self._rate_limited_until - now
                if cooldown > self._max_rate_limit_wait:
                    # Preserve a long server cooldown without blocking a job for hours.
                    raise IikoRequestError(
                        f"iiko rate limit cooldown: {endpoint}", status_code=429
                    )
                delay = max(self._next_request_at, self._rate_limited_until) - now
                if delay > 0:
                    await asyncio.sleep(delay)
                self._next_request_at = time.monotonic() + self._request_interval
                response = await self._http.post(endpoint, json=json, headers=headers)
                if response.status_code != 429:
                    return response
                retry_after = self._retry_after(response, attempt)
                self._rate_limited_until = max(
                    self._rate_limited_until, time.monotonic() + retry_after
                )
                logger.warning(
                    "iiko rate limited endpoint=%s attempt=%s retry_after=%s",
                    endpoint,
                    attempt + 1,
                    retry_after,
                )
            if (
                not retry_429
                or attempt == self._rate_limit_retries
                or retry_after > self._max_rate_limit_wait
            ):
                return response
        raise AssertionError("Unreachable retry state")

    async def close(self):
        await self._http.aclose()

    @staticmethod
    def _jwt_expiry(token: str) -> datetime:
        try:
            payload = token.split(".")[1] + "=" * (-len(token.split(".")[1]) % 4)
            return datetime.fromtimestamp(
                json.loads(base64.urlsafe_b64decode(payload))["exp"], timezone.utc
            )
        except Exception:
            return datetime.now(timezone.utc) + timedelta(minutes=55)

    @staticmethod
    def _json(response: httpx.Response) -> dict[str, Any]:
        try:
            data = response.json()
            return data if isinstance(data, dict) else {}
        except ValueError:
            return {}

    async def get_access_token(self) -> str:
        async with self._token_lock:
            return await self._get_access_token()

    async def _get_access_token(self) -> str:
        now = datetime.now(timezone.utc)
        if (
            self._token
            and self._token_expires_at
            and self._token_expires_at > now + timedelta(minutes=2)
        ):
            return self._token
        try:
            response = await self._post(
                "/api/v2/access_token",
                json={
                    "apiKey": self.api_key,
                    "appId": self.app_id,
                    "clientSecret": self.client_secret,
                },
                retry_429=True,
            )
        except httpx.HTTPError as exc:
            raise IikoUnavailableError("iiko authentication is unavailable") from exc
        data = self._json(response)
        correlation_id = data.get("correlationId")
        logger.info(
            "iiko endpoint=/api/v2/access_token status=%s correlationId=%s",
            response.status_code,
            correlation_id,
        )
        if response.status_code == 429:
            raise IikoRequestError(
                "iiko authentication rate limited",
                status_code=429,
                correlation_id=correlation_id,
            )
        if response.status_code >= 400 or not data.get("token"):
            raise IikoAuthenticationError(
                f"iiko authentication failed, status={response.status_code}, correlationId={correlation_id}"
            )
        self._token = data["token"]
        self._token_expires_at = self._jwt_expiry(self._token)
        return self._token

    async def _request(
        self, endpoint: str, payload: dict[str, Any], *, retry_unauthorized: bool = True
    ) -> dict[str, Any]:
        token = await self.get_access_token()
        try:
            response = await self._post(
                endpoint,
                json=payload,
                headers={"Authorization": f"Bearer {token}"},
                retry_429=endpoint
                in {
                    "/api/1/organizations",
                    "/api/1/loyalty/iiko/customer/info",
                    "/api/1/loyalty/iiko/customer/transactions/by_date",
                    "/api/1/loyalty/iiko/customer/transactions/by_revision",
                    "/api/reporting/v1/olap/get",
                },
            )
        except (httpx.TimeoutException, httpx.NetworkError) as exc:
            raise IikoUnavailableError(
                f"iiko endpoint unavailable: {endpoint}"
            ) from exc
        data = self._json(response)
        correlation_id = data.get("correlationId")
        logger.info(
            "iiko endpoint=%s status=%s correlationId=%s organizationId=%s",
            endpoint,
            response.status_code,
            correlation_id,
            payload.get("organizationId"),
        )
        if response.status_code == 401 and retry_unauthorized:
            self._token = None
            self._token_expires_at = None
            return await self._request(endpoint, payload, retry_unauthorized=False)
        if response.status_code in (401, 403):
            raise IikoAuthenticationError(
                f"iiko authorization failed, status={response.status_code}, correlationId={correlation_id}"
            )
        if response.status_code >= 500:
            raise IikoUnavailableError(
                f"iiko server error, status={response.status_code}, correlationId={correlation_id}"
            )
        if response.status_code >= 400:
            detail = data.get("message") or data.get("description")
            if detail:
                logger.warning(
                    "iiko endpoint=%s status=%s detail=%s",
                    endpoint,
                    response.status_code,
                    detail,
                )
            raise IikoRequestError(
                f"iiko request failed: {endpoint}",
                status_code=response.status_code,
                correlation_id=correlation_id,
            )
        return data

    async def get_organizations(self):
        data = await self._request(
            "/api/1/organizations",
            {"returnAdditionalInfo": True, "includeDisabled": True},
        )
        return [
            IikoOrganization.model_validate(
                {**item, "is_active": not item.get("isDisabled", False)}
            )
            for item in data.get("organizations", [])
        ]

    async def get_customer_info(
        self,
        *,
        organization_id: str,
        phone: str | None = None,
        customer_id: str | None = None,
        card_number: str | None = None,
    ):
        criteria = [("phone", phone), ("id", customer_id), ("cardNumber", card_number)]
        selected = [(kind, value) for kind, value in criteria if value is not None]
        if len(selected) != 1:
            raise ValueError("Exactly one customer lookup criterion is required")
        criterion, value = selected[0]
        payload = {
            "organizationId": organization_id,
            "type": criterion,
            criterion: value,
        }
        try:
            data = await self._request("/api/1/loyalty/iiko/customer/info", payload)
        except IikoRequestError as exc:
            if exc.status_code in (400, 404):
                return None
            raise
        return CustomerInfo.model_validate(data)

    async def create_or_update_customer(
        self, *, organization_id: str, customer: CustomerCreate
    ) -> str:
        payload = customer.model_dump(by_alias=True, mode="json", exclude_none=True)
        if customer.birthday is not None:
            payload["birthday"] = customer.birthday.strftime("%Y-%m-%d %H:%M:%S.%f")[
                :-3
            ]
        payload["organizationId"] = organization_id
        data = await self._request(
            "/api/1/loyalty/iiko/customer/create_or_update", payload
        )
        customer_id = data.get("id")
        if not customer_id:
            raise IikoRequestError("iiko customer creation returned no id")
        return str(customer_id)

    async def add_card(
        self,
        *,
        customer_id: str,
        card_track: str,
        card_number: str,
        organization_id: str,
    ):
        await self._request(
            "/api/1/loyalty/iiko/customer/card/add",
            {
                "customerId": customer_id,
                "cardTrack": card_track,
                "cardNumber": card_number,
                "organizationId": organization_id,
            },
        )

    async def get_transactions_by_date(
        self,
        *,
        customer_id: str,
        date_from: datetime,
        date_to: datetime,
        page_number: int,
        page_size: int,
        organization_id: str,
    ):
        data = await self._request(
            "/api/1/loyalty/iiko/customer/transactions/by_date",
            {
                "customerId": customer_id,
                "dateFrom": date_from.strftime("%Y-%m-%d %H:%M:%S.%f")[:-3],
                "dateTo": date_to.strftime("%Y-%m-%d %H:%M:%S.%f")[:-3],
                "pageNumber": page_number,
                "pageSize": page_size,
                "organizationId": organization_id,
            },
        )
        return [
            LoyaltyTransaction.model_validate(item)
            for item in data.get("transactions", [])
        ]

    async def get_transactions_by_revision(
        self,
        *,
        customer_id: str,
        revision: int,
        last_transaction_id: str | None,
        page_size: int,
        organization_id: str,
    ):
        payload = {
            "customerId": customer_id,
            "revision": revision,
            "pageSize": page_size,
            "organizationId": organization_id,
        }
        if last_transaction_id:
            payload["lastTransactionId"] = last_transaction_id
        data = await self._request(
            "/api/1/loyalty/iiko/customer/transactions/by_revision", payload
        )
        return (
            [
                LoyaltyTransaction.model_validate(item)
                for item in data.get("transactions", [])
            ],
            int(data.get("lastRevision", revision)),
            data.get("lastTransactionId"),
        )

    async def get_recent_sales_visits(
        self,
        *,
        date_from: date,
        date_to: date,
    ) -> list[SalesVisitRecord]:
        max_window = timedelta(days=29)
        records: list[SalesVisitRecord] = []
        chunk_start = date_from
        while chunk_start <= date_to:
            chunk_end = min(chunk_start + max_window, date_to)
            data = await self._request(
                "/api/reporting/v1/olap/get",
                {
                    "reportType": "SALES",
                    "buildSummary": False,
                    "groupByRowFields": [
                        "Delivery.CustomerCardNumber",
                        "Delivery.CustomerPhone",
                        "OpenDate.Typed",
                    ],
                    "aggregateFields": ["UniqOrderId.OrdersCount"],
                    "filters": [
                        {
                            "name": "OpenDate.Typed",
                            "filterType": "DateRange",
                            "periodType": "CUSTOM",
                            "from": chunk_start.isoformat(),
                            "to": chunk_end.isoformat(),
                            "includeLow": True,
                            "includeHigh": True,
                        }
                    ],
                },
            )
            records.extend(
                SalesVisitRecord.model_validate(item) for item in data.get("data", [])
            )
            chunk_start = chunk_end + timedelta(days=1)
        return records
