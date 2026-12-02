from datetime import date
from pathlib import Path
import runpy
from types import SimpleNamespace
from unittest.mock import AsyncMock

from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage
from alembic.migration import MigrationContext
from alembic.operations import Operations
import pytest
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

from app.bot.handlers import admin as admin_handlers
from app.bot.handlers import user as user_handlers
from app.bot.keyboards.common import (
    marketing_card_keyboard,
    marketing_overview_keyboard,
)
from app.bot.states import MarketingLinkCreate, MarketingLinkEdit
from app.models import MarketingLink, User
from app.repositories import UserRepository
from app.services import MarketingService, RegistrationService, suggest_campaign_code
from tests.iiko_double import IikoTestDouble


def _callback_data(markup):
    return [
        button.callback_data
        for row in markup.inline_keyboard
        for button in row
        if button.callback_data
    ]


def test_suggest_campaign_code_transliterates_and_normalizes():
    assert suggest_campaign_code("ВК Таргет") == "vk_target"
    assert (
        suggest_campaign_code("Instagram Stories — Май 2026!")
        == "instagram_stories_may_2026"
    )
    assert suggest_campaign_code("🔥🎉") == "campaign"


async def test_marketing_service_create_validation_and_auto_collision(session):
    service = MarketingService(session)
    first = await service.create_link("ВК Таргет", code="vk_target")
    assert first.name == "ВК Таргет"
    assert first.code == "vk_target"

    second = await service.create_link("ВК Таргет")
    assert second.code == "vk_target_2"

    extracted = await service.create_link(
        "Telegram Ads", code="https://t.me/ribaigadibot?start=tg_ads_1"
    )
    assert extracted.code == "tg_ads_1"

    with pytest.raises(ValueError, match="уже занята"):
        await service.create_link("Дубликат", code="vk_target")

    with pytest.raises(ValueError, match="латинские буквы"):
        await service.create_link("Плохая метка", code="пробел и кириллица")


async def test_marketing_attribution_tracks_clicks_and_registrations(session):
    service = MarketingService(session)
    vk_link = await service.create_link("ВК Таргет", code="vk_target")
    ig_link = await service.create_link("Instagram", code="insta_promo")

    # Organic user registered before clicking any ad link
    organic_user = await UserRepository(session).create_local(
        telegram_id=1001,
        phone="+375291000001",
        first_name="Ольга",
        last_name="Иванова",
    )
    await session.commit()
    assert organic_user.marketing_link_id is None

    # Organic user clicks vk_target later: counted as a visit, but keeps organic attribution
    await service.track_start(1001, "vk_target", is_registered=True)
    # Unknown code is ignored safely
    assert await service.track_start(1002, "unknown_code", is_registered=False) is None

    # New user 1002 opens vk_target twice, then completes registration
    await service.track_start(1002, "vk_target", is_registered=False)
    await service.track_start(1002, "vk_target", is_registered=False)

    iiko = IikoTestDouble()
    reg_service = RegistrationService(
        session,
        iiko,
        default_organization_id=iiko.default_organization_id,
    )
    new_user = await reg_service.complete(
        telegram_id=1002,
        phone="+375291000002",
        first_name="Алексей",
        last_name="Петров",
        middle_name=None,
        birthday=date(1995, 5, 10),
        email=None,
        consent=True,
    )
    assert new_user.marketing_link_id == vk_link.id

    # New user 1003 clicks vk_target, then clicks insta_promo -> last-touch attribution
    await service.track_start(1003, "vk_target", is_registered=False)
    await service.track_start(1003, "insta_promo", is_registered=False)
    # Existing iiko customer path via RegistrationService.start()
    iiko.seed_customer("+375291000003")
    start_res = await reg_service.start(1003, "+375291000003")
    assert start_res.user is not None
    assert start_res.user.marketing_link_id == ig_link.id

    # Visitor 1004 clicked vk_target but never registered
    await service.track_start(1004, "vk_target", is_registered=False)

    overview = await service.overview_page(0)
    assert overview.total_users == 3
    assert overview.attributed_users == 2
    assert overview.organic_users == 1

    vk_card = await service.get_card(vk_link.id)
    assert vk_card is not None
    assert vk_card.stats.unique_visitors == 4  # 1001, 1002, 1003, 1004
    assert vk_card.stats.total_clicks == 5  # 1002 clicked twice
    assert vk_card.stats.already_registered_visitors == 1  # 1001
    assert vk_card.stats.new_visitors == 3  # 1002, 1003, 1004
    assert vk_card.stats.registered_users == 1  # only 1002
    assert vk_card.stats.not_registered_visitors == 2  # 1003, 1004
    assert vk_card.stats.conversion_percent == 33  # 1 / 3 (excluding 1001)

    ig_card = await service.get_card(ig_link.id)
    assert ig_card is not None
    assert ig_card.stats.unique_visitors == 1
    assert ig_card.stats.already_registered_visitors == 0
    assert ig_card.stats.registered_users == 1
    assert ig_card.stats.not_registered_visitors == 0
    assert ig_card.stats.conversion_percent == 100


async def test_user_start_tracks_deep_link_payload(session, monkeypatch):
    link = await MarketingService(session).create_link("ВК Таргет", code="vk_target")
    monkeypatch.setattr(user_handlers, "send_registration_prompt", AsyncMock())
    message = SimpleNamespace(
        from_user=SimpleNamespace(id=5555), text="/start vk_target"
    )
    settings = SimpleNamespace(
        iiko_default_organization_id="org-1",
        iiko_transaction_history_days=365,
        iiko_transaction_page_size=100,
        iiko_card_number_prefix="9898",
        iiko_card_number_length=8,
        iiko_card_generation_attempts=10,
    )
    await user_handlers.start(
        message,
        session,
        settings,
        object(),
        command=SimpleNamespace(args="vk_target"),
    )
    card = await MarketingService(session).get_card(link.id)
    assert card is not None
    assert card.stats.unique_visitors == 1
    assert card.stats.total_clicks == 1


async def test_admin_marketing_flow_create_rename_delete(session):
    settings = SimpleNamespace(admin_ids=(42,), timezone="Europe/Minsk")
    bot = SimpleNamespace(
        get_me=AsyncMock(return_value=SimpleNamespace(username="ribaigadibot"))
    )
    state = FSMContext(MemoryStorage(), StorageKey(bot_id=1, chat_id=42, user_id=42))

    msg = SimpleNamespace(
        from_user=SimpleNamespace(id=42),
        reply_markup=None,
        answer=AsyncMock(),
        bot=bot,
    )
    cb_open = SimpleNamespace(
        data="admin:marketing",
        from_user=SimpleNamespace(id=42),
        message=msg,
        answer=AsyncMock(),
        bot=bot,
    )
    await admin_handlers.marketing_overview(cb_open, state, session, settings)
    overview_text = msg.answer.await_args.args[0]
    assert "Маркетинг и источники трафика" in overview_text
    assert "Всего пользователей в базе" not in overview_text
    assert "marketing:create" in _callback_data(
        msg.answer.await_args.kwargs["reply_markup"]
    )

    # Create link with custom code vk_target
    cb_create = SimpleNamespace(
        data="marketing:create",
        from_user=SimpleNamespace(id=42),
        message=msg,
        answer=AsyncMock(),
        bot=bot,
    )
    await admin_handlers.marketing_create_start(cb_create, state, settings)
    assert await state.get_state() == MarketingLinkCreate.name.state

    name_msg = SimpleNamespace(
        from_user=SimpleNamespace(id=42),
        text="ВК Таргет",
        reply_markup=None,
        answer=AsyncMock(),
        bot=bot,
    )
    await admin_handlers.marketing_create_name(name_msg, state, session, settings)
    assert await state.get_state() == MarketingLinkCreate.code.state
    assert "marketing:auto_code" in _callback_data(
        name_msg.answer.await_args.kwargs["reply_markup"]
    )

    code_msg = SimpleNamespace(
        from_user=SimpleNamespace(id=42),
        text="vk_target",
        reply_markup=None,
        answer=AsyncMock(),
        bot=bot,
    )
    await admin_handlers.marketing_create_code(code_msg, state, session, settings, bot)
    assert await state.get_state() is None
    card_text = code_msg.answer.await_args.args[0]
    assert "https://t.me/ribaigadibot?start=vk_target" in card_text
    assert "ВК Таргет" in card_text
    assert "Всего перешло: 0" in card_text
    assert "Зарегистрировались: 0" in card_text
    assert "Не зарегистрировались: 0" in card_text
    assert "Уже были зарегистрированы: 0" in card_text
    assert "Всего открытий ссылки" not in card_text

    # Rename link
    link = await session.scalar(
        select(MarketingLink).where(MarketingLink.code == "vk_target")
    )
    assert link is not None
    cb_edit = SimpleNamespace(
        data=f"marketing:edit_name:{link.id}:0",
        from_user=SimpleNamespace(id=42),
        message=msg,
        answer=AsyncMock(),
        bot=bot,
    )
    await admin_handlers.marketing_edit_name_start(cb_edit, state, settings)
    assert await state.get_state() == MarketingLinkEdit.name.state

    rename_msg = SimpleNamespace(
        from_user=SimpleNamespace(id=42),
        text="ВК Реклама Осень",
        reply_markup=None,
        answer=AsyncMock(),
        bot=bot,
    )
    await admin_handlers.marketing_edit_name_save(
        rename_msg, state, session, settings, bot
    )
    assert "ВК Реклама Осень" in rename_msg.answer.await_args.args[0]

    # Create second link via auto_code button
    await admin_handlers.marketing_create_start(cb_create, state, settings)
    name_msg2 = SimpleNamespace(
        from_user=SimpleNamespace(id=42),
        text="Инстаграм Сторис",
        reply_markup=None,
        answer=AsyncMock(),
        bot=bot,
    )
    await admin_handlers.marketing_create_name(name_msg2, state, session, settings)
    cb_auto = SimpleNamespace(
        data="marketing:auto_code",
        from_user=SimpleNamespace(id=42),
        message=msg,
        answer=AsyncMock(),
        bot=bot,
    )
    await admin_handlers.marketing_create_auto_code(
        cb_auto, state, session, settings, bot
    )
    assert (
        "https://t.me/ribaigadibot?start=instagram_storis"
        in msg.answer.await_args.args[0]
    )

    # Delete first link preserves user in DB with marketing_link_id = None
    user = await UserRepository(session).create_local(
        telegram_id=999,
        phone="+375291999999",
        first_name="Тест",
        last_name="Гость",
        marketing_link_id=link.id,
    )
    await session.commit()

    user_id = user.id
    cb_del_confirm = SimpleNamespace(
        data=f"marketing:delete_confirm:{link.id}:0",
        from_user=SimpleNamespace(id=42),
        message=msg,
        answer=AsyncMock(),
        bot=bot,
    )
    await admin_handlers.marketing_delete_confirm(cb_del_confirm, session, settings)
    session.expire_all()
    kept_user = await session.get(User, user_id)
    assert kept_user is not None
    assert kept_user.marketing_link_id is None


async def test_marketing_overview_pagination(session):
    service = MarketingService(session)
    for index in range(6):
        await service.create_link(f"Кампания {index + 1}", code=f"camp_{index + 1}")

    page0 = await service.overview_page(0)
    assert len(page0.items) == 5
    assert page0.has_next is True

    page1 = await service.overview_page(1)
    assert len(page1.items) == 1
    assert page1.has_next is False

    assert "marketing:page:1" in _callback_data(
        marketing_overview_keyboard(page0.items, page0.page, page0.has_next)
    )
    assert "marketing:page:0" in _callback_data(
        marketing_overview_keyboard(page1.items, page1.page, page1.has_next)
    )


async def test_marketing_dashboard_data_and_webapp_buttons(session):
    from datetime import datetime, timedelta, timezone
    from app.models import MarketingVisit

    service = MarketingService(session)
    vk = await service.create_link("ВК Таргет", code="vk_target")
    ig = await service.create_link("Инстаграм", code="insta")

    now = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)
    day_prev = now - timedelta(days=2)

    # Organic user
    organic = await UserRepository(session).create_local(
        telegram_id=2001,
        phone="+375292000001",
        first_name="Органика",
        last_name="Гость",
    )
    organic.created_at = day_prev

    # Already-registered user visits VK
    session.add(
        MarketingVisit(
            link_id=vk.id,
            telegram_id=2001,
            first_visited_at=day_prev,
            last_visited_at=day_prev,
            was_registered_on_first_visit=True,
        )
    )
    # New visitor 2002 visits VK and registers
    session.add(
        MarketingVisit(
            link_id=vk.id,
            telegram_id=2002,
            first_visited_at=now,
            last_visited_at=now,
            was_registered_on_first_visit=False,
        )
    )
    u2002 = await UserRepository(session).create_local(
        telegram_id=2002,
        phone="+375292000002",
        first_name="Новый",
        last_name="ВК",
        marketing_link_id=vk.id,
    )
    u2002.created_at = now

    # New visitor 2003 visits VK and does not register
    session.add(
        MarketingVisit(
            link_id=vk.id,
            telegram_id=2003,
            first_visited_at=now,
            last_visited_at=now,
            was_registered_on_first_visit=False,
        )
    )
    # New visitor 2004 visits IG and registers
    session.add(
        MarketingVisit(
            link_id=ig.id,
            telegram_id=2004,
            first_visited_at=day_prev,
            last_visited_at=day_prev,
            was_registered_on_first_visit=False,
        )
    )
    u2004 = await UserRepository(session).create_local(
        telegram_id=2004,
        phone="+375292000004",
        first_name="Новый",
        last_name="ИГ",
        marketing_link_id=ig.id,
    )
    u2004.created_at = day_prev
    await session.commit()

    all_data = await service.dashboard_data(days=7, now=now)
    assert all_data["summary"]["total_visits"] == 4
    assert all_data["summary"]["already_registered_visitors"] == 1
    assert all_data["summary"]["new_visitors"] == 3
    assert all_data["summary"]["registered_users"] == 2
    assert all_data["summary"]["not_registered_visitors"] == 1
    assert all_data["summary"]["conversion_percent"] == 67  # 2 / 3 (excludes 2001)
    assert all_data["summary"]["organic_users"] == 1
    assert len(all_data["daily"]) == 7
    assert len(all_data["campaigns"]) == 2
    assert all_data["daily"][-1]["visits"] == 2
    assert all_data["daily"][-1]["registered"] == 1

    vk_only = await service.dashboard_data(days=7, link_id=vk.id, now=now)
    assert vk_only["summary"]["total_visits"] == 3
    assert vk_only["summary"]["new_visitors"] == 2
    assert vk_only["summary"]["registered_users"] == 1
    assert vk_only["summary"]["already_registered_visitors"] == 1
    assert vk_only["summary"]["conversion_percent"] == 50

    all_time = await service.dashboard_data(days=None, now=now)
    assert len(all_time["daily"]) >= 3
    assert str(vk.id) in all_time["daily_by_link"]
    assert str(ig.id) in all_time["daily_by_link"]
    assert all_time["today"] == "2026-12-02"

    custom_range = await service.dashboard_data(
        start_date=date(2026, 12, 2),
        end_date=date(2026, 12, 2),
        now=now,
    )
    assert custom_range["start_date"] == "2026-12-02"
    assert custom_range["end_date"] == "2026-12-02"
    assert len(custom_range["daily"]) == 1
    assert custom_range["summary"]["total_visits"] == 2
    assert custom_range["summary"]["registered_users"] == 1

    overview_kb = marketing_overview_keyboard(
        [], 0, False, web_app_url="https://bot.example.com/marketing"
    )
    overview_webapp_urls = [
        btn.web_app.url
        for row in overview_kb.inline_keyboard
        for btn in row
        if btn.web_app is not None
    ]
    assert overview_webapp_urls == ["https://bot.example.com/marketing"]

    overview_no_webapp = marketing_overview_keyboard([], 0, False, web_app_url=None)
    assert not any(
        btn.web_app is not None
        for row in overview_no_webapp.inline_keyboard
        for btn in row
    )

    card_kb = marketing_card_keyboard(
        vk.id, 0, web_app_url="https://bot.example.com/marketing"
    )
    card_webapp_urls = [
        btn.web_app.url
        for row in card_kb.inline_keyboard
        for btn in row
        if btn.web_app is not None
    ]
    assert card_webapp_urls == [f"https://bot.example.com/marketing?link_id={vk.id}"]


def test_marketing_migration_upgrade_and_downgrade():
    migration = runpy.run_path(
        str(
            Path(__file__).resolve().parents[1]
            / "alembic/versions/0011_marketing_links.py"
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
                id=1, telegram_id=12345, phone="+375291112233", first_name="Иван"
            )
        )
        with Operations.context(MigrationContext.configure(conn)):
            migration["upgrade"]()

        inspector = inspect(conn)
        tables = set(inspector.get_table_names())
        assert {"marketing_links", "marketing_visits"}.issubset(tables)
        user_cols = {col["name"] for col in inspector.get_columns("users")}
        assert "marketing_link_id" in user_cols

        with Operations.context(MigrationContext.configure(conn)):
            migration["downgrade"]()

        inspector = inspect(conn)
        tables = set(inspector.get_table_names())
        assert "marketing_links" not in tables
        assert "marketing_visits" not in tables
        user_cols = {col["name"] for col in inspector.get_columns("users")}
        assert "marketing_link_id" not in user_cols
        assert conn.execute(select(users)).one().first_name == "Иван"
    engine.dispose()
