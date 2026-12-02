from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta, timezone
import logging

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.integrations.iiko.client import IikoClient
from app.integrations.iiko.dto import SalesVisitRecord
from app.integrations.iiko.exceptions import IikoError
from app.models.entities import Purchase, User, VisitReminderSettings
from app.repositories import UserRepository
from app.services.birthdays import NAME_PLACEHOLDER
from app.services.mailing_content import (
    MailingContent,
    normalize_mailing_content,
    render_named_template,
    validate_mailing_content,
)
from app.services.mailings import utc
from app.services.phone import PhoneNormalizationService

logger = logging.getLogger(__name__)

DEFAULT_INACTIVITY_DAYS = 45
DEFAULT_SEND_TIME = time(13)
MIN_INACTIVITY_DAYS = 1
MAX_INACTIVITY_DAYS = 365
DEFAULT_TEXT = (
    f"👋 {NAME_PLACEHOLDER}, давно не виделись в «Рыба и Гады»! "
    "Заглядывайте в гости — будем рады видеть вас снова."
)
SETTINGS_ID = 1


@dataclass(frozen=True)
class VisitReminder:
    enabled: bool
    template: MailingContent
    inactivity_days: int = DEFAULT_INACTIVITY_DAYS
    send_time: time = DEFAULT_SEND_TIME

    def for_recipient(self, name: str) -> MailingContent:
        return render_named_template(self.template, name, NAME_PLACEHOLDER)


class VisitReminderService:
    def __init__(self, session: AsyncSession):
        self.session = session

    @staticmethod
    def _snapshot(item: VisitReminderSettings | None) -> VisitReminder:
        if item is None:
            return VisitReminder(False, MailingContent(DEFAULT_TEXT, []))
        return VisitReminder(
            item.enabled,
            MailingContent(
                item.text or DEFAULT_TEXT, item.entities or [], item.image_file_id
            ),
            item.inactivity_days,
            item.send_time,
        )

    async def get(self) -> VisitReminder:
        item = await self.session.get(VisitReminderSettings, SETTINGS_ID)
        return self._snapshot(item)

    async def _for_update(self) -> VisitReminderSettings:
        insert = (
            postgres_insert
            if self.session.get_bind().dialect.name == "postgresql"
            else sqlite_insert
        )
        await self.session.execute(
            insert(VisitReminderSettings)
            .values(id=SETTINGS_ID)
            .on_conflict_do_nothing(index_elements=[VisitReminderSettings.id])
        )
        item = await self.session.get(
            VisitReminderSettings,
            SETTINGS_ID,
            with_for_update=True,
            populate_existing=True,
        )
        assert item is not None
        return item

    @staticmethod
    def _validate(content: MailingContent) -> None:
        longest_text = content.text.replace(NAME_PLACEHOLDER, "🙂" * 100)
        validate_mailing_content(replace(content, text=longest_text))

    @asynccontextmanager
    async def _edit(self) -> AsyncIterator[VisitReminderSettings]:
        try:
            yield await self._for_update()
            await self.session.commit()
        except Exception:
            await self.session.rollback()
            raise

    async def set_enabled(self, enabled: bool) -> None:
        async with self._edit() as item:
            item.enabled = enabled

    async def set_inactivity_days(self, days: int) -> None:
        if days < MIN_INACTIVITY_DAYS or days > MAX_INACTIVITY_DAYS:
            raise ValueError(
                f"Укажите количество дней от {MIN_INACTIVITY_DAYS} до {MAX_INACTIVITY_DAYS}."
            )
        async with self._edit() as item:
            item.inactivity_days = days

    async def set_send_time(self, send_time: time) -> None:
        async with self._edit() as item:
            item.send_time = send_time

    async def set_text(self, text: str, entities=None) -> None:
        async with self._edit() as item:
            content = normalize_mailing_content(text, entities, item.image_file_id)
            self._validate(content)
            item.text = content.text
            item.entities = content.entities

    async def set_image(self, file_id: str | None) -> None:
        async with self._edit() as item:
            content = replace(self._snapshot(item).template, image_file_id=file_id)
            self._validate(content)
            item.image_file_id = file_id

    async def claim_for_delivery(self, now: datetime) -> VisitReminder | None:
        day = now.date()
        minute = now.time().replace(second=0, microsecond=0)
        item = await self._for_update()
        reminder = self._snapshot(item)
        if (
            not reminder.enabled
            or reminder.send_time != minute
            or item.last_run_date == day
        ):
            await self.session.rollback()
            return None

        item.last_run_date = day
        await self.session.commit()
        return reminder

    @staticmethod
    def _index_olap_visits(
        olap_visits: list[SalesVisitRecord],
    ) -> tuple[dict[str, date], dict[str, date]]:
        card_last_date: dict[str, date] = {}
        phone_last_date: dict[str, date] = {}
        for row in olap_visits:
            if row.open_date is None:
                continue
            if row.card_number:
                prev = card_last_date.get(row.card_number)
                if prev is None or row.open_date > prev:
                    card_last_date[row.card_number] = row.open_date
            if row.phone:
                try:
                    normalized_phone = PhoneNormalizationService.normalize(row.phone)
                except ValueError:
                    normalized_phone = None
                if normalized_phone:
                    prev_phone = phone_last_date.get(normalized_phone)
                    if prev_phone is None or row.open_date > prev_phone:
                        phone_last_date[normalized_phone] = row.open_date
        return card_last_date, phone_last_date

    async def _is_candidate_still_inactive(
        self,
        user: User,
        *,
        iiko: IikoClient,
        default_organization_id: str,
        cutoff: datetime,
    ) -> bool:
        account = user.loyalty_account
        if account is None or not account.iiko_customer_id:
            return False
        try:
            customer = await iiko.get_customer_info(
                organization_id=default_organization_id,
                customer_id=account.iiko_customer_id,
            )
        except IikoError:
            logger.warning(
                "Visit reminder skipped user_id=%s: iiko customer/info failed",
                user.id,
            )
            return False
        if customer is None or customer.last_processed_order_date is None:
            return True

        order_dt = utc(customer.last_processed_order_date)
        if user.last_visit_at is None or order_dt > utc(user.last_visit_at):
            user.last_visit_at = order_dt
        if order_dt > cutoff or (
            user.last_visit_reminder_at is not None
            and utc(user.last_visit_reminder_at) >= order_dt
        ):
            await self.session.commit()
            return False
        return True

    async def run_delivery(
        self,
        now: datetime,
        *,
        iiko: IikoClient,
        default_organization_id: str,
        send_fn: Callable[[int, MailingContent], Awaitable[None]],
        reminder: VisitReminder | None = None,
    ) -> int:
        if reminder is None:
            reminder = await self.claim_for_delivery(now)
            if reminder is None:
                return 0

        date_to = now.date()
        date_from = date_to - timedelta(days=reminder.inactivity_days)
        olap_available = True
        try:
            olap_visits = await iiko.get_recent_sales_visits(
                date_from=date_from, date_to=date_to
            )
        except IikoError:
            olap_available = False
            olap_visits = []
            logger.warning(
                "iiko OLAP unavailable; falling back to per-candidate customer/info verification",
                exc_info=True,
            )

        card_last_date, phone_last_date = self._index_olap_visits(olap_visits)

        purchase_rows = await self.session.execute(
            select(Purchase.user_id, func.max(Purchase.purchased_at)).group_by(
                Purchase.user_id
            )
        )
        max_purchase_by_user = {
            int(user_id): utc(purchased_at)
            for user_id, purchased_at in purchase_rows.all()
            if purchased_at is not None
        }

        now_utc = utc(now)
        cutoff = now_utc - timedelta(days=reminder.inactivity_days)
        local_tz = now.tzinfo or timezone.utc
        candidates: list[User] = []

        for user in await UserRepository(self.session).active():
            account = user.loyalty_account
            matched_dates = []
            if (
                account
                and account.card_number
                and account.card_number in card_last_date
            ):
                matched_dates.append(card_last_date[account.card_number])
            if user.phone in phone_last_date:
                matched_dates.append(phone_last_date[user.phone])

            if matched_dates:
                olap_dt = datetime.combine(
                    max(matched_dates), time(23, 59, 59), tzinfo=local_tz
                ).astimezone(timezone.utc)
                if user.last_visit_at is None or olap_dt > utc(user.last_visit_at):
                    user.last_visit_at = olap_dt
                continue

            activity_dates = [utc(user.created_at)]
            if user.last_visit_at is not None:
                activity_dates.append(utc(user.last_visit_at))
            if user.id in max_purchase_by_user:
                activity_dates.append(max_purchase_by_user[user.id])
            last_activity = max(activity_dates)

            if last_activity > cutoff:
                continue
            if (
                user.last_visit_reminder_at is not None
                and utc(user.last_visit_reminder_at) >= last_activity
            ):
                continue
            candidates.append(user)

        await self.session.commit()

        sent_count = 0
        for user in candidates:
            if not olap_available and not await self._is_candidate_still_inactive(
                user,
                iiko=iiko,
                default_organization_id=default_organization_id,
                cutoff=cutoff,
            ):
                continue
            try:
                await send_fn(
                    user.telegram_id,
                    reminder.for_recipient(user.first_name),
                )
            except Exception:
                logger.exception("Visit reminder delivery failed user_id=%s", user.id)
                continue

            user.last_visit_reminder_at = now_utc
            await self.session.commit()
            sent_count += 1

        return sent_count
