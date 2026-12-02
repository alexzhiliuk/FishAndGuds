from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from datetime import datetime, time

from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.entities import BirthdayGreetingSettings
from app.services.mailing_content import (
    MailingContent,
    normalize_mailing_content,
    render_named_template,
    validate_mailing_content,
)

NAME_PLACEHOLDER = "{name}"
DEFAULT_TEXT = (
    f"🎉 {NAME_PLACEHOLDER}, поздравляем с днём рождения! Ждём вас в «Рыба и гады»."
)
SETTINGS_ID = 1


@dataclass(frozen=True)
class BirthdayGreeting:
    enabled: bool
    template: MailingContent
    send_time: time = time(10)

    def for_recipient(self, name: str) -> MailingContent:
        return render_named_template(self.template, name, NAME_PLACEHOLDER)


class BirthdayGreetingService:
    def __init__(self, session: AsyncSession):
        self.session = session

    @staticmethod
    def _snapshot(item: BirthdayGreetingSettings | None) -> BirthdayGreeting:
        if item is None:
            return BirthdayGreeting(True, MailingContent(DEFAULT_TEXT, []))
        return BirthdayGreeting(
            item.enabled,
            MailingContent(
                item.text or DEFAULT_TEXT, item.entities or [], item.image_file_id
            ),
            item.send_time,
        )

    async def get(self) -> BirthdayGreeting:
        item = await self.session.get(BirthdayGreetingSettings, SETTINGS_ID)
        return self._snapshot(item)

    async def _for_update(self) -> BirthdayGreetingSettings:
        # Concurrent first edits must create a single row before validating changes.
        insert = (
            postgres_insert
            if self.session.get_bind().dialect.name == "postgresql"
            else sqlite_insert
        )
        await self.session.execute(
            insert(BirthdayGreetingSettings)
            .values(id=SETTINGS_ID)
            .on_conflict_do_nothing(index_elements=[BirthdayGreetingSettings.id])
        )
        item = await self.session.get(
            BirthdayGreetingSettings,
            SETTINGS_ID,
            with_for_update=True,
            populate_existing=True,
        )
        assert item is not None
        return item

    @staticmethod
    def _validate(content: MailingContent) -> None:
        # User.first_name stores up to 100 Unicode characters, up to 200 UTF-16 units.
        longest_text = content.text.replace(NAME_PLACEHOLDER, "🙂" * 100)
        validate_mailing_content(replace(content, text=longest_text))

    @asynccontextmanager
    async def _edit(self) -> AsyncIterator[BirthdayGreetingSettings]:
        try:
            yield await self._for_update()
            await self.session.commit()
        except Exception:
            await self.session.rollback()
            raise

    async def set_enabled(self, enabled: bool) -> None:
        async with self._edit() as item:
            item.enabled = enabled

    async def set_send_time(self, send_time: time) -> None:
        async with self._edit() as item:
            item.send_time = send_time

    async def claim_for_delivery(self, now: datetime) -> BirthdayGreeting | None:
        day = now.date()
        minute = now.time().replace(second=0, microsecond=0)
        item = await self._for_update()
        greeting = self._snapshot(item)
        if (
            not greeting.enabled
            or greeting.send_time != minute
            or item.last_run_date == day
        ):
            await self.session.rollback()
            return None

        # Changing the time after delivery must not start a second run that day.
        item.last_run_date = day
        await self.session.commit()
        return greeting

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
