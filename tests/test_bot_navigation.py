from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock
from decimal import Decimal

import pytest
from aiogram.types import InlineKeyboardMarkup

from app.bot.handlers import user as user_handlers
from app.bot.handlers import admin as admin_handlers
from app.bot.keyboards.common import (
    action_keyboard,
    admin_legal_links_keyboard,
    admin_menu,
    admin_restaurant_links_keyboard,
    admin_restaurants_keyboard,
    document_edit_keyboard,
    main_menu,
    mailing_actions,
    mailing_input_back,
    mailing_list_keyboard,
    phone_keyboard,
    profile_keyboard,
    purchases_keyboard,
    restaurant_keyboard,
    restaurant_button_name,
    restaurant_link_edit_keyboard,
)
from app.bot.navigation import clear_inline_keyboard
from app.models.entities import MailingRun, RunStatus


def callback_data(markup):
    return [
        button.callback_data
        for row in markup.inline_keyboard
        for button in row
        if button.callback_data
    ]


async def test_immediate_mailing_includes_admins_and_shows_breakdown(monkeypatch):
    run = MailingRun(
        total_count=12,
        sent_count=12,
        failed_count=0,
        status=RunStatus.sent,
        audience_summary=dict(total_users=33, included_admins=1, excluded_inactive=1),
    )
    service = SimpleNamespace(send=AsyncMock(return_value=run))
    monkeypatch.setattr(admin_handlers, "MailingService", lambda session: service)
    monkeypatch.setattr(admin_handlers, "clear_inline_keyboard", AsyncMock())
    callback = SimpleNamespace(
        data="mail:send:7:0",
        from_user=SimpleNamespace(id=42),
        answer=AsyncMock(),
        message=SimpleNamespace(answer=AsyncMock()),
    )
    await admin_handlers.send_now(
        callback, object(), object(), SimpleNamespace(admin_ids=(42,))
    )
    service.send.assert_awaited_once()
    assert service.send.await_args.kwargs["include_telegram_ids"] == (42,)
    report = callback.message.answer.await_args.args[0]
    assert "Пользователей в базе: 33" in report
    assert "Администраторов включено: 1" in report
    assert "Получателей: 12" in report


async def test_open_mailing_shows_card_without_saved_report(monkeypatch):
    from datetime import timezone

    runs = [
        MailingRun(
            id=number,
            total_count=number,
            sent_count=number,
            failed_count=0,
            status=RunStatus.sent,
            finished_at=datetime.now(timezone.utc),
        )
        for number in (2, 1)
    ]
    item = SimpleNamespace(id=7, runs=runs)
    service = SimpleNamespace(get=AsyncMock(return_value=item))
    preview = AsyncMock()
    monkeypatch.setattr(admin_handlers, "MailingService", lambda session: service)
    monkeypatch.setattr(admin_handlers, "show_mailing_card", preview)
    callback = SimpleNamespace(
        data="mail:open:7:0",
        from_user=SimpleNamespace(id=42),
        answer=AsyncMock(),
        message=SimpleNamespace(answer=AsyncMock()),
    )
    await admin_handlers.open_mailing(
        callback, object(), SimpleNamespace(admin_ids=(42,))
    )
    preview.assert_awaited_once()
    callback.message.answer.assert_not_awaited()


def test_restaurant_button_names_use_public_branding():
    assert restaurant_button_name("Рыба и гады") == "Ресторан «Рыба и Гады»"
    assert restaurant_button_name("Бистро Рыба и гады") == "Бистро «Рыба и Гады»"


@pytest.mark.asyncio
async def test_removeme_deletes_only_admin_local_profile(monkeypatch):
    repository = SimpleNamespace(delete_by_telegram_id=AsyncMock(return_value=True))
    monkeypatch.setattr(admin_handlers, "UserRepository", lambda session: repository)
    message = SimpleNamespace(
        from_user=SimpleNamespace(id=42),
        answer=AsyncMock(),
    )
    state = SimpleNamespace(clear=AsyncMock(), update_data=AsyncMock())

    await admin_handlers.remove_me(
        message,
        state,
        object(),
        SimpleNamespace(admin_ids=(42,)),
    )

    repository.delete_by_telegram_id.assert_awaited_once_with(42)
    state.clear.assert_awaited_once_with()
    state.update_data.assert_awaited_once_with(admin_local_registration_only=True)
    assert "Данные в iiko не изменены" in message.answer.await_args.args[0]


@pytest.mark.asyncio
async def test_removeme_is_denied_for_non_admin(monkeypatch):
    repository_factory = AsyncMock()
    monkeypatch.setattr(admin_handlers, "UserRepository", repository_factory)
    message = SimpleNamespace(
        from_user=SimpleNamespace(id=41),
        answer=AsyncMock(),
    )
    state = SimpleNamespace(clear=AsyncMock(), update_data=AsyncMock())

    await admin_handlers.remove_me(
        message,
        state,
        object(),
        SimpleNamespace(admin_ids=(42,)),
    )

    repository_factory.assert_not_called()
    state.clear.assert_not_awaited()
    message.answer.assert_awaited_once_with("Доступ запрещён")


@pytest.mark.asyncio
async def test_admin_local_registration_never_creates_missing_iiko_customer(
    monkeypatch,
):
    service = SimpleNamespace(
        start=AsyncMock(
            return_value=SimpleNamespace(
                user=None,
                needs_form=True,
                iiko_available=True,
            )
        )
    )
    monkeypatch.setattr(
        user_handlers, "registration_service", lambda session, iiko, settings: service
    )
    message = SimpleNamespace(
        from_user=SimpleNamespace(id=42),
        contact=SimpleNamespace(user_id=42, phone_number="+375291111111"),
        answer=AsyncMock(),
    )
    state = SimpleNamespace(
        get_data=AsyncMock(return_value={"admin_local_registration_only": True}),
        clear=AsyncMock(),
        update_data=AsyncMock(),
        set_state=AsyncMock(),
    )

    await user_handlers.register(
        message,
        state,
        object(),
        object(),
        SimpleNamespace(admin_ids=(42,)),
    )

    assert "Локальный профиль не создан" in message.answer.await_args.args[0]
    state.set_state.assert_not_awaited()


@pytest.mark.asyncio
async def test_previous_inline_keyboard_is_removed_before_sending_next_screen():
    message = SimpleNamespace(
        reply_markup=object(),
        edit_reply_markup=AsyncMock(),
    )

    await clear_inline_keyboard(message)

    message.edit_reply_markup.assert_awaited_once_with(reply_markup=None)


def test_purchase_quantity_has_no_insignificant_zeroes():
    assert user_handlers.format_quantity(Decimal("1.000")) == "1"
    assert user_handlers.format_quantity(Decimal("1.500")) == "1.5"


def test_purchase_summary_displays_order_and_bonus_totals_without_items():
    purchase = SimpleNamespace(
        purchased_at=datetime(2026, 8, 21),
        restaurant=SimpleNamespace(name="Рыба и гады"),
        order_number="33066",
        amount=Decimal("22800"),
        bonus_earned=Decimal("684"),
        bonus_spent=Decimal("100"),
    )

    text = user_handlers.format_purchase(purchase)

    assert "Заказ №33066" in text
    assert "Состав заказа" not in text
    assert "Сумма: 22800.00 BYN" in text
    assert "Начислено баллов: 684" in text
    assert "Списано баллов: 100" in text


@pytest.mark.asyncio
async def test_new_screen_does_not_delete_or_edit_previous_photo_message(tmp_path):
    message = SimpleNamespace(
        photo=[object()],
        reply_markup=object(),
        edit_reply_markup=AsyncMock(),
        delete=AsyncMock(),
        answer=AsyncMock(),
        edit_text=AsyncMock(),
    )

    await user_handlers.send_visual(
        message, tmp_path / "missing.jpg", "Главное меню", reply_markup="keyboard"
    )

    message.edit_reply_markup.assert_awaited_once_with(reply_markup=None)
    message.delete.assert_not_awaited()
    message.answer.assert_awaited_once_with("Главное меню", reply_markup="keyboard")
    message.edit_text.assert_not_awaited()


def test_main_menu_is_inline_and_uses_callback_navigation():
    markup = main_menu(is_admin=True)

    assert isinstance(markup, InlineKeyboardMarkup)
    assert callback_data(markup) == [
        "menu:qr",
        "menu:profile",
        "menu:booking",
        "menu:delivery",
        "menu:reviews",
        "menu:contact",
        "menu:admin",
    ]
    assert [button.callback_data for button in markup.inline_keyboard[0]] == [
        "menu:qr",
        "menu:profile",
    ]
    assert markup.inline_keyboard[1][0].callback_data == "menu:booking"
    assert markup.inline_keyboard[1][1].callback_data == "menu:delivery"
    assert markup.inline_keyboard[2][0].callback_data == "menu:reviews"
    assert markup.inline_keyboard[0][0].text == "🔲 Мой QR-код"
    assert markup.inline_keyboard[1][0].text == "🍽 Забронировать стол"


def test_main_menu_delivery_opens_configured_url_directly():
    markup = main_menu(
        is_admin=False, delivery_url="https://eda.yandex.ru/restaurant/fish"
    )

    delivery = markup.inline_keyboard[1][1]
    assert delivery.url == "https://eda.yandex.ru/restaurant/fish"
    assert delivery.callback_data is None


def test_phone_keyboard_only_requests_contact():
    markup = phone_keyboard()

    assert len(markup.keyboard) == 1
    assert markup.keyboard[0][0].request_contact is True


@pytest.mark.asyncio
async def test_registration_prompt_includes_consent_and_configured_policy(
    monkeypatch, tmp_path
):
    class FakeApplicationSettingsService:
        PRIVACY_POLICY = "privacy_policy"

        def __init__(self, session):
            pass

        async def get_document(self, key):
            return SimpleNamespace(file_id="privacy-file-id", file_name="privacy.pdf")

    send_visual = AsyncMock()
    monkeypatch.setattr(
        user_handlers, "ApplicationSettingsService", FakeApplicationSettingsService
    )
    monkeypatch.setattr(user_handlers, "send_visual", send_visual)
    settings = SimpleNamespace(assets_dir=tmp_path)

    message = SimpleNamespace(answer_document=AsyncMock())
    await user_handlers.send_registration_prompt(message, settings, session=object())

    text = send_visual.await_args.args[2]
    assert "Добро пожаловать в клуб гедонистических привилегий" in text
    assert "Отправляя данные, вы соглашаетесь" in text
    assert "reply_markup" not in send_visual.await_args.kwargs
    assert send_visual.await_args.kwargs["parse_mode"] == "HTML"
    message.answer_document.assert_awaited_once_with(
        "privacy-file-id",
        caption="Политика обработки персональных данных",
        reply_markup=message.answer_document.await_args.kwargs["reply_markup"],
    )
    assert (
        message.answer_document.await_args.kwargs["reply_markup"]
        .keyboard[0][0]
        .request_contact
    )


@pytest.mark.asyncio
async def test_found_card_is_confirmed_once_with_main_menu(monkeypatch):
    service = SimpleNamespace(
        start=AsyncMock(return_value=SimpleNamespace(user=object()))
    )
    send_main_menu = AsyncMock()
    monkeypatch.setattr(
        user_handlers, "registration_service", lambda session, iiko, settings: service
    )
    monkeypatch.setattr(user_handlers, "send_main_menu", send_main_menu)
    message = SimpleNamespace(
        from_user=SimpleNamespace(id=42),
        contact=SimpleNamespace(user_id=42, phone_number="+79818977766"),
        answer=AsyncMock(),
    )

    state = SimpleNamespace(clear=AsyncMock())
    await user_handlers.register(
        message,
        state=state,
        session=object(),
        iiko=object(),
        settings=SimpleNamespace(),
    )

    message.answer.assert_not_awaited()
    state.clear.assert_awaited_once_with()
    send_main_menu.assert_awaited_once()
    assert send_main_menu.await_args.kwargs["text"] == user_handlers.CONNECTED_TEXT


@pytest.mark.asyncio
async def test_registered_start_opens_menu_without_intermediate_message(monkeypatch):
    service = SimpleNamespace(get_local_user=AsyncMock(return_value=object()))
    send_main_menu = AsyncMock()
    monkeypatch.setattr(
        user_handlers, "registration_service", lambda session, iiko, settings: service
    )
    monkeypatch.setattr(user_handlers, "send_main_menu", send_main_menu)
    message = SimpleNamespace(from_user=SimpleNamespace(id=42), answer=AsyncMock())
    settings = SimpleNamespace()

    session = object()
    await user_handlers.start(message, session, settings, object())

    message.answer.assert_not_awaited()
    send_main_menu.assert_awaited_once_with(message, 42, settings, session)


@pytest.mark.asyncio
async def test_contact_button_shows_clickable_restaurant_phone(monkeypatch):
    item = SimpleNamespace(id=2, name="Рыба и гады", contact_phone="+79818977766")
    service = SimpleNamespace(get=AsyncMock(return_value=item))
    monkeypatch.setattr(user_handlers, "RestaurantService", lambda session: service)
    message = SimpleNamespace(answer=AsyncMock())
    callback = SimpleNamespace(
        data="restaurant:contact:2", message=message, answer=AsyncMock()
    )

    await user_handlers.restaurant_action(callback, object(), SimpleNamespace())

    text = message.answer.await_args.args[0]
    assert 'href="tel:+79818977766"' in text
    assert callback_data(message.answer.await_args.kwargs["reply_markup"]) == [
        "restaurants:contact"
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["menu:qr", "profile:qr"])
async def test_qr_is_sent_without_an_intermediate_text_message(monkeypatch, source):
    class FakeLoyaltyService:
        init_args = None

        def __init__(self, *args):
            FakeLoyaltyService.init_args = args

        async def get_profile(self, telegram_id):
            return {
                "card": SimpleNamespace(qr_payload="98981234", card_number="98981234")
            }

        @staticmethod
        def generate_qr(payload):
            return b"png"

    monkeypatch.setattr(user_handlers, "LoyaltyService", FakeLoyaltyService)
    callback = SimpleNamespace(
        data=source,
        from_user=SimpleNamespace(id=42),
        message=SimpleNamespace(
            photo=None,
            edit_text=AsyncMock(),
            answer=AsyncMock(),
            answer_photo=AsyncMock(),
        ),
        answer=AsyncMock(),
    )

    session, iiko = object(), object()
    settings = SimpleNamespace(iiko_default_organization_id="organization-id")

    await user_handlers.qr(callback, session=session, settings=settings, iiko=iiko)

    if source == "menu:qr":
        markup = callback.message.answer_photo.await_args.kwargs["reply_markup"]
        assert callback_data(markup) == ["nav:main"]
    else:
        callback.message.edit_text.assert_not_awaited()
        markup = callback.message.answer_photo.await_args.kwargs["reply_markup"]
        assert callback_data(markup) == ["nav:profile"]
    callback.message.edit_text.assert_not_awaited()
    callback.message.answer.assert_not_awaited()
    assert FakeLoyaltyService.init_args == (session, iiko, "organization-id")


def test_restaurant_admin_text_explains_iiko_and_admin_sources():
    item = SimpleNamespace(
        name="Рыба и гады",
        address="Минск",
        website_url=None,
        booking_url=None,
        delivery_url=None,
        reviews_url=None,
        contact_phone=None,
    )

    text = admin_handlers.restaurant_admin_text(item)

    assert "Бронирование из iiko" in text
    assert "Настройки из админки" in text
    assert "бд" not in text.lower()


def test_main_menu_welcome_text_is_shared_and_complete():
    assert user_handlers.MAIN_MENU_TEXT.startswith(
        "<b>Добро пожаловать в клуб гедонистических привилегий"
    )
    assert "Здесь ваше удовольствие превращается в приятные бонусы." in (
        user_handlers.MAIN_MENU_TEXT
    )
    assert "— Узнать информацию по вашей карте лояльности" in (
        user_handlers.MAIN_MENU_TEXT
    )
    assert "— Связаться с рестораном" in user_handlers.MAIN_MENU_TEXT
    assert user_handlers.MAIN_MENU_TEXT.endswith("Море волнуется без вас!")


def test_main_menu_text_does_not_duplicate_keyboard_actions():
    assert "Выберите действие:" not in user_handlers.MAIN_MENU_TEXT
    assert "🔳 QR-код" not in user_handlers.MAIN_MENU_TEXT
    assert "⚙️ Админ-панель" not in user_handlers.MAIN_MENU_TEXT


def test_main_menu_return_uses_visible_title_without_repeating_welcome():
    assert user_handlers.MENU_ONLY_TEXT == "Главное меню"
    assert "Добро пожаловать" not in user_handlers.MENU_ONLY_TEXT


def test_admin_menu_exposes_users_count_button():
    assert callback_data(admin_menu()) == [
        "admin:create",
        "admin:list",
        "admin:marketing",
        "admin:user_count",
        "admin:restaurants",
        "admin:legal",
        "nav:main",
    ]


def test_admin_can_upload_registration_documents():
    assert callback_data(admin_legal_links_keyboard()) == [
        "legal_document:privacy_policy",
        "legal_document:loyalty_rules",
        "admin:back",
    ]


def test_admin_document_and_restaurant_fields_have_clear_buttons():
    assert callback_data(document_edit_keyboard("privacy_policy")) == [
        "legal_document:clear:privacy_policy",
        "admin:legal",
    ]
    assert callback_data(restaurant_link_edit_keyboard("delivery_url", 5)) == [
        "restaurant_link:clear:delivery_url:5",
        "admin:restaurant:5",
    ]


@pytest.mark.asyncio
async def test_admin_uploads_pdf_document(monkeypatch):
    stored = SimpleNamespace(file_id="policy-id", file_name="policy.pdf")
    service = SimpleNamespace(
        update_document=AsyncMock(return_value=stored),
        registration_documents=AsyncMock(
            return_value={"privacy_policy": stored, "loyalty_rules": None}
        ),
    )
    monkeypatch.setattr(
        admin_handlers, "ApplicationSettingsService", lambda session: service
    )
    message = SimpleNamespace(
        from_user=SimpleNamespace(id=42),
        document=SimpleNamespace(
            file_id="policy-id",
            file_name="policy.pdf",
            mime_type="application/pdf",
        ),
        reply_markup=None,
        answer=AsyncMock(),
    )
    state = SimpleNamespace(
        get_data=AsyncMock(return_value={"application_document_key": "privacy_policy"}),
        clear=AsyncMock(),
    )

    await admin_handlers.legal_document_value(
        message, state, object(), SimpleNamespace(admin_ids=(42,))
    )

    service.update_document.assert_awaited_once_with(
        "privacy_policy", "policy-id", "policy.pdf"
    )
    state.clear.assert_awaited_once_with()
    assert "PDF-файл сохранён" in message.answer.await_args.args[0]


@pytest.mark.asyncio
async def test_admin_clears_pdf_with_button(monkeypatch):
    service = SimpleNamespace(
        clear_document=AsyncMock(),
        registration_documents=AsyncMock(
            return_value={"privacy_policy": None, "loyalty_rules": None}
        ),
    )
    monkeypatch.setattr(
        admin_handlers, "ApplicationSettingsService", lambda session: service
    )
    callback = SimpleNamespace(
        data="legal_document:clear:privacy_policy",
        from_user=SimpleNamespace(id=42),
        message=SimpleNamespace(reply_markup=None, answer=AsyncMock()),
        answer=AsyncMock(),
    )
    state = SimpleNamespace(clear=AsyncMock())

    await admin_handlers.legal_document_clear(
        callback, state, object(), SimpleNamespace(admin_ids=(42,))
    )

    service.clear_document.assert_awaited_once_with("privacy_policy")
    callback.answer.assert_awaited_once_with("Файл удалён")


@pytest.mark.asyncio
async def test_policy_button_sends_same_admin_pdf(monkeypatch):
    document = SimpleNamespace(file_id="policy-id", file_name="policy.pdf")

    class FakeApplicationSettingsService:
        PRIVACY_POLICY = "privacy_policy"

        def __init__(self, session):
            pass

        async def get_document(self, key):
            return document

    monkeypatch.setattr(
        user_handlers, "ApplicationSettingsService", FakeApplicationSettingsService
    )
    message = SimpleNamespace(answer_document=AsyncMock())

    await user_handlers.privacy_policy(message, object())

    message.answer_document.assert_awaited_once()
    assert message.answer_document.await_args.args[0] == "policy-id"
    assert (
        message.answer_document.await_args.kwargs["reply_markup"]
        .keyboard[0][0]
        .request_contact
    )


def test_admin_can_select_restaurant_and_each_local_link():
    items = [SimpleNamespace(id=5, name="Рыба и гады")]

    assert (
        admin_restaurants_keyboard(items).inline_keyboard[0][0].text
        == "Ресторан «Рыба и Гады»"
    )
    assert callback_data(admin_restaurants_keyboard(items)) == [
        "admin:restaurant:5",
        "admin:back",
    ]
    assert callback_data(admin_restaurant_links_keyboard(5)) == [
        "restaurant_link:booking_url:5",
        "restaurant_link:delivery_url:5",
        "restaurant_link:reviews_url:5",
        "restaurant_link:contact_phone:5",
        "admin:restaurants",
    ]
    assert callback_data(admin_restaurant_links_keyboard(6, allow_delivery=False)) == [
        "restaurant_link:booking_url:6",
        "restaurant_link:reviews_url:6",
        "restaurant_link:contact_phone:6",
        "admin:restaurants",
    ]


@pytest.mark.asyncio
async def test_admin_restaurant_phone_is_normalized_and_saved(monkeypatch):
    item = SimpleNamespace(
        id=5,
        name="Рыба и гады",
        address="Большая Конюшенная, 5",
        website_url=None,
        booking_url=None,
        delivery_url=None,
        reviews_url=None,
        contact_phone="+79818977766",
        delivery_configurable=True,
    )
    service = SimpleNamespace(update_local_link=AsyncMock(return_value=item))
    monkeypatch.setattr(admin_handlers, "RestaurantService", lambda session: service)
    state = SimpleNamespace(
        get_data=AsyncMock(
            return_value={
                "restaurant_id": 5,
                "restaurant_link_field": "contact_phone",
            }
        ),
        clear=AsyncMock(),
    )
    message = SimpleNamespace(text="8 (981) 897-77-66", answer=AsyncMock())

    await admin_handlers.restaurant_link_value(message, state, object())

    service.update_local_link.assert_awaited_once_with(
        5, "contact_phone", "+79818977766"
    )
    state.clear.assert_awaited_once_with()


def test_booking_prefers_iiko_website_and_falls_back_to_admin():
    item = SimpleNamespace(
        website_url="https://iiko.example.com/booking",
        booking_url="https://admin.example.com/booking",
    )

    assert user_handlers.restaurant_action_url(item, "booking") == (
        "https://iiko.example.com/booking"
    )
    item.website_url = None
    assert user_handlers.restaurant_action_url(item, "booking") == (
        "https://admin.example.com/booking"
    )


def test_sent_mailing_remains_editable_and_resendable():
    actions = callback_data(mailing_actions(7, "sent"))
    assert actions == [
        "mail:preview:7:0",
        "mail:edit_name:7:0",
        "mail:edit_text:7:0",
        "mail:edit_image:7:0",
        "mail:send:7:0",
        "mail:schedule:7:0",
        "mail:history:7:0:0:0",
        "mail:archive:7:0",
        "admin:list_back:0",
    ]


def test_mailing_input_has_back_navigation():
    assert callback_data(mailing_input_back("mail:input_back:7:2")) == [
        "mail:input_back:7:2"
    ]


def test_mailing_edit_actions_preserve_list_page():
    actions = callback_data(mailing_actions(7, "draft", list_page=2))
    assert "mail:edit_name:7:2" in actions
    assert "mail:edit_text:7:2" in actions
    assert "mail:edit_image:7:2" in actions
    assert "mail:schedule:7:2" in actions
    assert "mail:archive:7:2" in actions
    assert "admin:list_back:2" in actions


@pytest.mark.asyncio
async def test_mailing_input_back_clears_state_and_returns_to_card(monkeypatch):
    item = SimpleNamespace(id=7, status=SimpleNamespace(value="draft"))
    service = SimpleNamespace(get=AsyncMock(return_value=item))
    preview = AsyncMock()
    monkeypatch.setattr(admin_handlers, "MailingService", lambda session: service)
    monkeypatch.setattr(admin_handlers, "show_mailing_card", preview)
    message = SimpleNamespace(delete=AsyncMock())
    callback = SimpleNamespace(
        data="mail:input_back:7:2",
        from_user=SimpleNamespace(id=42),
        message=message,
        answer=AsyncMock(),
    )
    state = SimpleNamespace(clear=AsyncMock())
    settings = SimpleNamespace(
        admin_ids=(42,), booking_url=None, delivery_url=None, reviews_url=None
    )

    await admin_handlers.mailing_input_cancel(callback, state, object(), settings)

    state.clear.assert_awaited_once_with()
    message.delete.assert_not_awaited()
    preview.assert_awaited_once_with(message, item, 2)
    callback.answer.assert_awaited_once_with()


@pytest.mark.asyncio
async def test_archive_mailing_returns_to_originating_list_page(monkeypatch):
    service = SimpleNamespace(archive=AsyncMock())
    show_list = AsyncMock()
    monkeypatch.setattr(admin_handlers, "MailingService", lambda session: service)
    monkeypatch.setattr(admin_handlers, "show_mailing_list", show_list)
    message = SimpleNamespace()
    callback = SimpleNamespace(
        data="mail:archive:7:2",
        from_user=SimpleNamespace(id=42),
        message=message,
        answer=AsyncMock(),
    )
    settings = SimpleNamespace(admin_ids=(42,))
    session = object()

    await admin_handlers.archive(callback, session, settings)

    service.archive.assert_awaited_once_with(7)
    show_list.assert_awaited_once_with(message, session, 2)
    callback.answer.assert_awaited_once_with("Рассылка перенесена в архив")


@pytest.mark.asyncio
async def test_retried_archive_of_missing_mailing_still_returns_to_list(monkeypatch):
    service = SimpleNamespace(
        archive=AsyncMock(side_effect=ValueError("Рассылка не найдена"))
    )
    show_list = AsyncMock()
    monkeypatch.setattr(admin_handlers, "MailingService", lambda session: service)
    monkeypatch.setattr(admin_handlers, "show_mailing_list", show_list)
    message = SimpleNamespace()
    callback = SimpleNamespace(
        data="mail:archive:7:1",
        from_user=SimpleNamespace(id=42),
        message=message,
        answer=AsyncMock(),
    )
    settings = SimpleNamespace(admin_ids=(42,))
    session = object()

    await admin_handlers.archive(callback, session, settings)

    show_list.assert_awaited_once_with(message, session, 1)


def test_mailing_name_list_has_selection_and_pagination():
    items = [
        SimpleNamespace(id=5, name="Летнее меню"),
        SimpleNamespace(id=6, name="День рождения"),
    ]
    markup = mailing_list_keyboard(items, page=1, has_next=True)
    assert callback_data(markup) == [
        "mail:open:5:1",
        "mail:open:6:1",
        "admin:list:0",
        "admin:list:2",
        "birthday:open",
        "visit_reminder:open",
        "mail:archive_list:0",
        "admin:back",
    ]
    assert [button.callback_data for button in markup.inline_keyboard[-3]] == [
        "birthday:open",
        "visit_reminder:open",
    ]


def test_profile_has_no_user_notification_settings():
    profile = profile_keyboard()
    assert "profile:main" in callback_data(profile)
    assert any(
        button.text == "🧾 История покупок"
        for row in profile.inline_keyboard
        for button in row
    )
    assert "notifications:show" not in callback_data(profile)
    assert all(
        "Уведомления" not in button.text
        for row in profile.inline_keyboard
        for button in row
    )
    assert "purchases:back" in callback_data(purchases_keyboard(page=0, has_next=False))


@pytest.mark.asyncio
async def test_profile_terms_sends_admin_pdf(monkeypatch):
    class FakeApplicationSettingsService:
        LOYALTY_RULES = "loyalty_rules"

        def __init__(self, session):
            pass

        async def get_document(self, key):
            return SimpleNamespace(file_id="rules-file-id", file_name="rules.pdf")

    monkeypatch.setattr(
        user_handlers, "ApplicationSettingsService", FakeApplicationSettingsService
    )
    callback = SimpleNamespace(
        message=SimpleNamespace(answer_document=AsyncMock()), answer=AsyncMock()
    )

    await user_handlers.terms(callback, session=object())

    callback.message.answer_document.assert_awaited_once()
    assert callback.message.answer_document.await_args.args[0] == "rules-file-id"
    assert callback.message.answer_document.await_args.kwargs["caption"].startswith(
        "📜 Правила"
    )


@pytest.mark.asyncio
async def test_profile_back_sends_main_menu_as_new_message(monkeypatch):
    service = SimpleNamespace(delivery_url=AsyncMock(return_value=None))
    monkeypatch.setattr(user_handlers, "RestaurantService", lambda session: service)
    message = SimpleNamespace(photo=None, edit_text=AsyncMock(), answer=AsyncMock())
    callback = SimpleNamespace(
        from_user=SimpleNamespace(id=42),
        message=message,
        answer=AsyncMock(),
    )
    settings = SimpleNamespace(
        admin_ids=(), booking_url=None, delivery_url=None, reviews_url=None
    )

    await user_handlers.profile_to_main(callback, settings, object())

    message.answer.assert_awaited_once()
    assert message.answer.await_args.args[0] == user_handlers.MENU_ONLY_TEXT
    message.edit_text.assert_not_awaited()


@pytest.mark.asyncio
async def test_profile_return_from_intermediate_screen_sends_new_message(monkeypatch):
    send_profile = AsyncMock()
    monkeypatch.setattr(user_handlers, "send_profile", send_profile)
    callback = SimpleNamespace(
        from_user=SimpleNamespace(id=42), message=SimpleNamespace(), answer=AsyncMock()
    )
    session, settings, iiko = object(), object(), object()

    await user_handlers.profile_back(callback, session, settings, iiko)

    send_profile.assert_awaited_once_with(callback.message, 42, session, settings, iiko)


async def test_purchase_callback_refreshes_the_requesting_user_and_acknowledges_first(
    monkeypatch,
):
    callback = SimpleNamespace(
        data="purchases:1",
        from_user=SimpleNamespace(id=42),
        message=SimpleNamespace(answer=AsyncMock()),
        answer=AsyncMock(),
    )

    async def page_for_telegram(uid, page):
        callback.answer.assert_awaited_once()
        assert (uid, page) == (42, 1)
        return [], False

    service = SimpleNamespace(
        page_for_telegram=AsyncMock(side_effect=page_for_telegram)
    )
    constructor_calls = []

    def make_service(*args, **kwargs):
        constructor_calls.append((args, kwargs))
        return service

    monkeypatch.setattr(user_handlers, "PurchaseService", make_service)
    monkeypatch.setattr(user_handlers, "answer_with_buttons", AsyncMock())
    session, iiko = object(), object()
    settings = SimpleNamespace(
        iiko_default_organization_id="org",
        iiko_transaction_history_days=365,
        iiko_transaction_page_size=100,
    )
    await user_handlers.purchases(callback, session, settings, iiko)
    assert constructor_calls == [
        ((session, iiko, "org"), dict(history_days=365, page_size=100))
    ]


@pytest.mark.asyncio
async def test_restaurant_navigation_always_sends_new_messages(monkeypatch):
    restaurants = [
        SimpleNamespace(
            id=7,
            name="Ресторан",
            website_url="https://iiko.example.com/booking",
            booking_url=None,
        )
    ]
    service = SimpleNamespace(list_active=AsyncMock(return_value=restaurants))
    monkeypatch.setattr(user_handlers, "RestaurantService", lambda session: service)
    message = SimpleNamespace(photo=None, edit_text=AsyncMock(), answer=AsyncMock())
    callback = SimpleNamespace(data="menu:booking", message=message, answer=AsyncMock())

    await user_handlers.choose_restaurant_callback(callback, object())

    message.answer.assert_awaited_once()
    message.edit_text.assert_not_awaited()

    message.edit_text.reset_mock()
    message.answer.reset_mock()
    callback.data = "restaurants:booking"
    await user_handlers.restaurants_back(callback, object())

    message.answer.assert_awaited_once()
    message.edit_text.assert_not_awaited()


@pytest.mark.asyncio
async def test_booking_restaurants_are_parsed_and_open_direct_location_urls(
    monkeypatch,
):
    restaurants = [
        SimpleNamespace(
            id=1,
            name="Бистро Рыба и гады",
            website_url="https://iiko.example.com/bistro-booking",
            booking_url="https://admin.example.com/unused",
        ),
        SimpleNamespace(
            id=2,
            name="Рыба и гады",
            website_url=None,
            booking_url="https://admin.example.com/restaurant-booking",
        ),
    ]
    service = SimpleNamespace(list_active=AsyncMock(return_value=restaurants))
    monkeypatch.setattr(user_handlers, "RestaurantService", lambda session: service)
    message = SimpleNamespace(answer=AsyncMock())

    await user_handlers.send_restaurants(message, object(), "booking")

    service.list_active.assert_awaited_once_with()
    markup = message.answer.await_args.kwargs["reply_markup"]
    assert [row[0].url for row in markup.inline_keyboard[:-1]] == [
        "https://iiko.example.com/bistro-booking",
        "https://admin.example.com/restaurant-booking",
    ]
    assert [row[0].text for row in markup.inline_keyboard[:-1]] == [
        "Бистро «Рыба и Гады»",
        "Ресторан «Рыба и Гады»",
    ]
    assert callback_data(markup) == ["nav:main"]


@pytest.mark.parametrize(
    ("action", "expected"),
    [
        ("booking", "Где хотите забронировать стол?"),
        ("delivery", "оформить доставку"),
        ("reviews", "оставить отзыв"),
        ("contact", "связаться"),
    ],
)
def test_restaurant_selection_prompt_explains_the_selected_action(action, expected):
    assert expected in user_handlers.RESTAURANT_PROMPTS[action]


@pytest.mark.asyncio
async def test_admin_navigation_always_sends_new_messages():
    message = SimpleNamespace(edit_text=AsyncMock(), answer=AsyncMock())
    callback = SimpleNamespace(
        from_user=SimpleNamespace(id=42), message=message, answer=AsyncMock()
    )
    settings = SimpleNamespace(
        admin_ids=(42,), booking_url=None, delivery_url=None, reviews_url=None
    )

    await admin_handlers.open_admin_callback(callback, settings)
    message.answer.assert_awaited_once()
    message.edit_text.assert_not_awaited()

    message.edit_text.reset_mock()
    message.answer.reset_mock()
    await admin_handlers.admin_back(callback, settings)
    message.answer.assert_awaited_once()
    message.edit_text.assert_not_awaited()


@pytest.mark.asyncio
async def test_old_notification_buttons_are_safe_noops():
    message = SimpleNamespace(answer=AsyncMock(), edit_text=AsyncMock())
    callback = SimpleNamespace(
        data="notifications:show",
        from_user=SimpleNamespace(id=42),
        message=message,
        answer=AsyncMock(),
    )

    await user_handlers.removed_notifications(callback)

    message.answer.assert_not_awaited()
    message.edit_text.assert_not_awaited()
    callback.answer.assert_awaited_once_with("Раздел уведомлений больше недоступен")


@pytest.mark.asyncio
async def test_purchase_back_sends_new_profile(monkeypatch):
    send_profile = AsyncMock()
    monkeypatch.setattr(user_handlers, "send_profile", send_profile)
    callback = SimpleNamespace(
        data="purchases:back",
        from_user=SimpleNamespace(id=42),
        message=SimpleNamespace(),
        answer=AsyncMock(),
    )
    session, settings, iiko = object(), SimpleNamespace(), object()

    await user_handlers.purchases(callback, session, settings, iiko)

    send_profile.assert_awaited_once_with(callback.message, 42, session, settings, iiko)


@pytest.mark.parametrize("action", ["booking", "delivery", "reviews", "contact"])
def test_restaurant_flows_have_back_buttons(action):
    restaurants = [SimpleNamespace(id=7, name="Ресторан")]

    selection = restaurant_keyboard(restaurants, action)
    details = action_keyboard("Открыть", "https://example.com", action)
    unavailable = action_keyboard("Открыть", None, action)

    assert callback_data(selection) == [f"restaurant:{action}:7", "nav:main"]
    assert callback_data(details) == [f"restaurants:{action}"]
    assert callback_data(unavailable) == [f"restaurants:{action}"]


@pytest.mark.asyncio
async def test_registered_user_unknown_text_returns_main_menu(monkeypatch):
    message = SimpleNamespace(
        from_user=SimpleNamespace(id=42),
        answer=AsyncMock(),
    )
    settings = SimpleNamespace(
        admin_ids=(42,), booking_url=None, delivery_url=None, reviews_url=None
    )
    service = SimpleNamespace(
        get_local_user=AsyncMock(return_value=SimpleNamespace(id=1))
    )
    monkeypatch.setattr(
        user_handlers, "registration_service", lambda session, iiko, settings: service
    )
    restaurant_service = SimpleNamespace(delivery_url=AsyncMock(return_value=None))
    monkeypatch.setattr(
        user_handlers, "RestaurantService", lambda session: restaurant_service
    )

    await user_handlers.fallback(
        message, session=object(), settings=settings, iiko=object()
    )

    message.answer.assert_awaited_once()
    assert message.answer.await_args.args[0] == user_handlers.MENU_ONLY_TEXT
    markup = message.answer.await_args.kwargs["reply_markup"]
    assert "menu:admin" in callback_data(markup)


@pytest.mark.asyncio
async def test_unregistered_user_unknown_text_gets_contact_prompt(monkeypatch):
    message = SimpleNamespace(from_user=SimpleNamespace(id=42))
    settings = SimpleNamespace()
    service = SimpleNamespace(get_local_user=AsyncMock(return_value=None))
    prompt = AsyncMock()
    monkeypatch.setattr(
        user_handlers, "registration_service", lambda session, iiko, settings: service
    )
    monkeypatch.setattr(user_handlers, "send_registration_prompt", prompt)

    session = object()
    await user_handlers.fallback(
        message, session=session, settings=settings, iiko=object()
    )

    prompt.assert_awaited_once_with(message, settings, session)


@pytest.mark.asyncio
async def test_admin_mailing_preview_uses_photo_and_original_text(tmp_path):
    image = tmp_path / "promo.jpg"
    image.write_bytes(b"image")
    message = SimpleNamespace(edit_media=AsyncMock(), answer=AsyncMock())
    item = SimpleNamespace(
        id=5,
        name="Новое меню",
        text="Текст для получателя",
        image_file_id="asset:promo.jpg",
        status=SimpleNamespace(value="draft"),
    )
    settings = SimpleNamespace(assets_dir=tmp_path)

    await admin_handlers.send_mailing_preview(message, item, settings)

    message.edit_media.assert_awaited_once()
    media = message.edit_media.await_args.kwargs["media"]
    assert media.caption == f"Рассылка «Новое меню»\n\n{item.text}"
    message.answer.assert_not_awaited()


@pytest.mark.asyncio
async def test_mailing_list_shows_compact_names_before_preview(monkeypatch):
    item = SimpleNamespace(id=5, name="Новое меню")
    service = SimpleNamespace(page=AsyncMock(return_value=([item], False)))
    monkeypatch.setattr(admin_handlers, "MailingService", lambda session: service)
    message = SimpleNamespace(photo=None, edit_text=AsyncMock(), answer=AsyncMock())
    callback = SimpleNamespace(
        data="admin:list",
        from_user=SimpleNamespace(id=42),
        message=message,
        answer=AsyncMock(),
    )
    settings = SimpleNamespace(admin_ids=(42,))

    await admin_handlers.list_mailings(callback, object(), settings)

    service.page.assert_awaited_once_with(0)
    message.answer.assert_awaited_once()
    markup = message.answer.await_args.kwargs["reply_markup"]
    assert callback_data(markup) == [
        "mail:open:5:0",
        "birthday:open",
        "visit_reminder:open",
        "mail:archive_list:0",
        "admin:back",
    ]
    message.edit_text.assert_not_awaited()
