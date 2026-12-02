from datetime import date, datetime, time, timedelta, timezone
from io import StringIO
from pathlib import Path
import runpy
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from zoneinfo import ZoneInfo

from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import CallbackQuery, Message
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import (
    BigInteger,
    Column,
    Integer,
    MetaData,
    String,
    Table,
    create_engine,
    inspect,
    select,
)
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.bot.handlers import admin
from app.bot.states import VisitReminderEdit
from app.config import Settings
from app.integrations.iiko.exceptions import IikoUnavailableError
from app.models.entities import LoyaltyAccount, User
from app.scheduler import jobs
from app.services.mailing_content import MailingContent
from app.services.visit_reminders import VisitReminder, VisitReminderService
from tests.iiko_double import IikoTestDouble


def _inbound_message(user_id=42, **kwargs):
    return MagicMock(
        spec=Message,
        from_user=SimpleNamespace(id=user_id, first_name="Ольга"),
        reply_markup=None,
        answer=AsyncMock(),
        **kwargs,
    )


def _callback(data, user_id=42):
    message = _inbound_message(user_id)
    return MagicMock(
        spec=CallbackQuery,
        from_user=message.from_user,
        data=data,
        answer=AsyncMock(),
        message=message,
    )


def _callbacks(message):
    markup = message.answer.await_args.kwargs["reply_markup"]
    return [button.callback_data for row in markup.inline_keyboard for button in row]


def test_visit_reminder_placeholder_substitution_preserves_entity_offsets():
    text = "Привет, {name}! Ждём вас в гости."
    entities = [{"type": "bold", "offset": 16, "length": 8}]
    reminder = VisitReminder(
        enabled=True,
        template=MailingContent(text=text, entities=entities),
    )

    rendered = reminder.for_recipient("Александра")
    assert rendered.text == "Привет, Александра! Ждём вас в гости."
    assert rendered.entities == [{"type": "bold", "offset": 20, "length": 8}]


async def test_visit_reminders_use_only_olap_when_available_and_prevent_spam(
    session, monkeypatch
):
    iiko = IikoTestDouble()
    customer_info_spy = AsyncMock(side_effect=iiko.get_customer_info)
    monkeypatch.setattr(iiko, "get_customer_info", customer_info_spy)

    now = datetime(2026, 12, 2, 13, 0, tzinfo=ZoneInfo("Europe/Minsk"))
    old_created = datetime(2026, 9, 1, 10, 0, tzinfo=timezone.utc)
    recent_created = datetime(2026, 11, 20, 10, 0, tzinfo=timezone.utc)

    # 1. Active visitor in OLAP by card number -> skipped
    c1 = iiko.seed_customer("+375291000001")
    u1 = User(
        telegram_id=101,
        phone="+375291000001",
        first_name="Анна",
        created_at=old_created,
        loyalty_account=LoyaltyAccount(
            iiko_customer_id=c1.id,
            card_number=c1.cards[0].number,
        ),
    )
    iiko.seed_sales_visit(open_date=date(2026, 11, 25), card_number=c1.cards[0].number)

    # 2. Recently registered user -> skipped
    c2 = iiko.seed_customer("+375291000002")
    u2 = User(
        telegram_id=102,
        phone="+375291000002",
        first_name="Борис",
        created_at=recent_created,
        loyalty_account=LoyaltyAccount(
            iiko_customer_id=c2.id,
            card_number=c2.cards[0].number,
        ),
    )

    # 3. Inactive user -> receives 1 reminder without per-user customer/info call
    c3 = iiko.seed_customer("+375291000003")
    u3 = User(
        telegram_id=103,
        phone="+375291000003",
        first_name="Виктор",
        created_at=old_created,
        loyalty_account=LoyaltyAccount(
            iiko_customer_id=c3.id,
            card_number=c3.cards[0].number,
        ),
    )

    session.add_all([u1, u2, u3])
    await session.commit()

    service = VisitReminderService(session)
    await service.set_enabled(True)
    await service.set_inactivity_days(30)
    await service.set_send_time(time(13, 0))

    delivered: list[tuple[int, MailingContent]] = []

    async def fake_send(uid: int, content: MailingContent) -> None:
        delivered.append((uid, content))

    sent = await service.run_delivery(
        now,
        iiko=iiko,
        default_organization_id=iiko.default_organization_id,
        send_fn=fake_send,
    )
    assert sent == 1
    assert iiko.sales_visits_calls == 1
    customer_info_spy.assert_not_awaited()
    assert len(delivered) == 1
    assert delivered[0][0] == 103
    assert "Виктор" in delivered[0][1].text

    # 35 days later without any new visit:
    # - u1 and u2 have now aged past 30 days and receive their first reminder
    # - u3 (Виктор) was already reminded -> anti-spam skips him
    delivered.clear()
    later = now + timedelta(days=35)
    sent_again = await service.run_delivery(
        later,
        iiko=iiko,
        default_organization_id=iiko.default_organization_id,
        send_fn=fake_send,
    )
    assert sent_again == 2
    assert {uid for uid, _ in delivered} == {101, 102}
    customer_info_spy.assert_not_awaited()

    # Виктор visits the restaurant, then goes inactive for 35 days -> eligible once more
    delivered.clear()
    iiko.seed_sales_visit(open_date=date(2027, 1, 10), card_number=c3.cards[0].number)
    mid_day = datetime(2027, 1, 15, 13, 0, tzinfo=ZoneInfo("Europe/Minsk"))
    assert (
        await service.run_delivery(
            mid_day,
            iiko=iiko,
            default_organization_id=iiko.default_organization_id,
            send_fn=fake_send,
        )
        == 0
    )

    after_cycle = datetime(2027, 2, 20, 13, 0, tzinfo=ZoneInfo("Europe/Minsk"))
    sent_next_cycle = await service.run_delivery(
        after_cycle,
        iiko=iiko,
        default_organization_id=iiko.default_organization_id,
        send_fn=fake_send,
    )
    assert sent_next_cycle == 1
    assert delivered[0][0] == 103


async def test_visit_reminders_skip_cleanly_when_iiko_unavailable(session):
    iiko = IikoTestDouble(unavailable=True)
    user = User(
        telegram_id=201,
        phone="+375291000201",
        first_name="Елена",
        created_at=datetime(2026, 9, 1, 10, 0, tzinfo=timezone.utc),
        loyalty_account=LoyaltyAccount(
            iiko_customer_id="cust-201",
            card_number="98980201",
        ),
    )
    session.add(user)
    await session.commit()

    service = VisitReminderService(session)
    await service.set_enabled(True)
    await service.set_send_time(time(13, 0))
    send_mock = AsyncMock()

    sent = await service.run_delivery(
        datetime(2026, 12, 2, 13, 0, tzinfo=ZoneInfo("Europe/Minsk")),
        iiko=iiko,
        default_organization_id=iiko.default_organization_id,
        send_fn=send_mock,
    )
    assert sent == 0
    send_mock.assert_not_awaited()


async def test_visit_reminders_fall_back_to_customer_info_when_only_olap_fails(
    session, monkeypatch
):
    iiko = IikoTestDouble()
    old_created = datetime(2026, 9, 1, 10, 0, tzinfo=timezone.utc)

    c_inactive = iiko.seed_customer("+375291000301")
    u_inactive = User(
        telegram_id=301,
        phone="+375291000301",
        first_name="Олег",
        created_at=old_created,
        loyalty_account=LoyaltyAccount(
            iiko_customer_id=c_inactive.id,
            card_number=c_inactive.cards[0].number,
        ),
    )

    c_recent = iiko.seed_customer("+375291000302")
    c_recent.last_processed_order_date = datetime(
        2026, 11, 29, 18, 0, tzinfo=timezone.utc
    )
    u_recent = User(
        telegram_id=302,
        phone="+375291000302",
        first_name="Светлана",
        created_at=old_created,
        loyalty_account=LoyaltyAccount(
            iiko_customer_id=c_recent.id,
            card_number=c_recent.cards[0].number,
        ),
    )

    session.add_all([u_inactive, u_recent])
    await session.commit()

    async def broken_olap(**kwargs):
        raise IikoUnavailableError("OLAP 503")

    monkeypatch.setattr(iiko, "get_recent_sales_visits", broken_olap)

    service = VisitReminderService(session)
    await service.set_enabled(True)
    await service.set_inactivity_days(30)
    await service.set_send_time(time(13, 0))

    delivered: list[tuple[int, MailingContent]] = []

    async def fake_send(uid: int, content: MailingContent) -> None:
        delivered.append((uid, content))

    sent = await service.run_delivery(
        datetime(2026, 12, 2, 13, 0, tzinfo=ZoneInfo("Europe/Minsk")),
        iiko=iiko,
        default_organization_id=iiko.default_organization_id,
        send_fn=fake_send,
    )
    assert sent == 1
    assert [uid for uid, _ in delivered] == [301]


async def test_visit_reminder_schedule_refresher(session):
    factory = async_sessionmaker(session.bind, expire_on_commit=False)
    settings = SimpleNamespace(
        timezone="Europe/Minsk",
        iiko_default_organization_id="org",
        iiko_transaction_history_days=365,
        iiko_transaction_page_size=100,
        iiko_card_number_prefix="9898",
        iiko_card_number_length=8,
        iiko_card_generation_attempts=10,
        admin_ids=(42,),
        assets_dir=Path("."),
    )
    scheduler = jobs.configure_scheduler(
        bot=object(), session_factory=factory, iiko=object(), settings=settings
    )
    refresh = jobs.make_visit_reminder_schedule_refresher(scheduler, factory)
    service = VisitReminderService(session)

    await refresh()
    scheduler.start(paused=True)
    try:
        assert scheduler.get_job("visit_reminders").next_run_time is None

        await service.set_enabled(True)
        await service.set_send_time(time(14, 15))
        await refresh()
        assert scheduler.get_job("visit_reminders").next_run_time.time() == time(14, 15)

        await service.set_enabled(False)
        await refresh()
        assert scheduler.get_job("visit_reminders").next_run_time is None
    finally:
        scheduler.shutdown(wait=False)


async def test_admin_can_configure_and_preview_visit_reminders(session):
    settings = Settings(_env_file=None, admin_ids=(42,))
    state = FSMContext(MemoryStorage(), StorageKey(bot_id=1, chat_id=42, user_id=42))
    service = VisitReminderService(session)
    refresh = AsyncMock()

    session.add(
        User(
            telegram_id=42,
            phone="+375291234567",
            first_name="Иван",
        )
    )
    await session.commit()

    opened = _callback("visit_reminder:open")
    await admin.visit_reminder_open(opened, state, session, settings)
    assert "visit_reminder:enable" in _callbacks(opened.message)
    assert "visit_reminder:edit_days" in _callbacks(opened.message)
    assert "visit_reminder:toggle_balance" not in _callbacks(opened.message)
    assert _callbacks(opened.message)[-1] == "admin:list"
    assert "45 дн." in opened.message.answer.await_args.args[0]

    await admin.visit_reminder_edit(
        _callback("visit_reminder:edit_days"), state, settings
    )
    assert await state.get_state() == VisitReminderEdit.inactivity_days.state
    await admin.visit_reminder_save_days(
        _inbound_message(text="0"), state, session, settings
    )
    assert await state.get_state() == VisitReminderEdit.inactivity_days.state
    await admin.visit_reminder_save_days(
        _inbound_message(text="60"), state, session, settings
    )
    assert await state.get_state() is None
    assert (await service.get()).inactivity_days == 60

    await admin.visit_reminder_edit(
        _callback("visit_reminder:edit_text"), state, settings
    )
    await admin.visit_reminder_save_text(
        _inbound_message(text="Ждём вас, {name}!", entities=[]),
        state,
        session,
        settings,
    )
    await admin.visit_reminder_edit(
        _callback("visit_reminder:edit_time"), state, settings
    )
    await admin.visit_reminder_save_time(
        _inbound_message(text="15:30"), state, session, settings, refresh
    )
    assert (await service.get()).send_time == time(15, 30)
    refresh.assert_awaited_once_with()

    await admin.visit_reminder_action(
        _callback("visit_reminder:enable"), state, session, settings, refresh
    )
    assert (await service.get()).enabled is True
    assert refresh.await_count == 2

    bot = SimpleNamespace(send_message=AsyncMock())
    await admin.visit_reminder_preview(
        _callback("visit_reminder:preview"), session, bot, settings
    )
    bot.send_message.assert_awaited_once_with(
        42,
        "Ждём вас, Иван!",
        entities=[],
        parse_mode=None,
    )


def test_visit_reminders_migration_upgrade_downgrade_and_postgres_sql():
    migration = runpy.run_path(
        str(
            Path(__file__).resolve().parents[1]
            / "alembic/versions/0012_visit_reminders.py"
        )
    )
    engine = create_engine("sqlite:///:memory:")
    metadata = MetaData()
    users = Table(
        "users",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("telegram_id", BigInteger, nullable=False),
        Column("phone", String(32), nullable=False),
        Column("first_name", String(100), nullable=False),
    )
    metadata.create_all(engine)
    with engine.begin() as conn:
        conn.execute(
            users.insert().values(
                id=1, telegram_id=777, phone="+375291112233", first_name="Иван"
            )
        )
        with Operations.context(MigrationContext.configure(conn)):
            migration["upgrade"]()

        inspector = inspect(conn)
        assert "visit_reminder_settings" in inspector.get_table_names()
        user_cols = {col["name"] for col in inspector.get_columns("users")}
        assert {"last_visit_at", "last_visit_reminder_at"}.issubset(user_cols)

        with Operations.context(MigrationContext.configure(conn)):
            migration["downgrade"]()

        inspector = inspect(conn)
        assert "visit_reminder_settings" not in inspector.get_table_names()
        user_cols = {col["name"] for col in inspector.get_columns("users")}
        assert "last_visit_at" not in user_cols
        assert "last_visit_reminder_at" not in user_cols
        assert conn.execute(select(users)).one().first_name == "Иван"
    engine.dispose()

    output = StringIO()
    pg_ctx = MigrationContext.configure(
        dialect_name="postgresql", opts={"as_sql": True, "output_buffer": output}
    )
    with Operations.context(pg_ctx):
        migration["upgrade"]()
    sql = output.getvalue()
    assert "CREATE TABLE visit_reminder_settings" in sql
    assert "only_with_balance" not in sql
    assert "last_visit_at" in sql
    assert "last_visit_reminder_at" in sql
