from collections.abc import Awaitable, Callable
from datetime import datetime, time
from html import escape
import logging
import re
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

from aiogram import Bot, F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InputMediaPhoto, Message
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.keyboards.common import (
    admin_legal_links_keyboard,
    admin_menu,
    admin_restaurant_links_keyboard,
    admin_restaurants_keyboard,
    back_keyboard,
    birthday_greeting_keyboard,
    document_edit_keyboard,
    mailing_actions,
    mailing_input_back,
    mailing_image_keyboard,
    mailing_purge_keyboard,
    mailing_list_keyboard,
    mailing_history_keyboard,
    mailing_run_keyboard,
    marketing_card_keyboard,
    marketing_code_keyboard,
    marketing_overview_keyboard,
    restaurant_link_edit_keyboard,
    visit_reminder_keyboard,
)
from app.bot.media import resolve_mailing_photo
from app.bot.mailing_report import mailing_report, mailing_run_report
from app.bot.mailing_transport import send_mailing
from app.bot.navigation import (
    answer_with_buttons,
    clear_inline_keyboard,
)
from app.bot.states import (
    ApplicationDocumentEdit,
    BirthdayGreetingEdit,
    MailingCreate,
    MailingEdit,
    MailingSchedule,
    MarketingLinkCreate,
    MarketingLinkEdit,
    RestaurantLinkEdit,
    VisitReminderEdit,
)
from app.config import Settings
from app.repositories import UserRepository
from app.services import (
    ApplicationSettingsService,
    MailingService,
    MarketingLinkSummary,
    MarketingOverview,
    MarketingService,
    PhoneNormalizationService,
    RestaurantService,
)
from app.services.birthdays import BirthdayGreetingService, NAME_PLACEHOLDER
from app.services.visit_reminders import (
    MAX_INACTIVITY_DAYS,
    MIN_INACTIVITY_DAYS,
    VisitReminderService,
)
from app.services.mailing_content import (
    MailingContent,
    normalize_mailing_content,
    utf16_length,
    validate_mailing_content,
)
from app.services.mailings import utc
from app.models.entities import RunStatus

router = Router(name="admin")
logger = logging.getLogger(__name__)
RESTAURANT_LINK_FIELDS = {
    "booking_url": "🍽 Бронирование, если iiko не передал ссылку",
    "delivery_url": "🛵 Доставка",
    "reviews_url": "⭐ Отзывы / Яндекс Карты",
    "contact_phone": "📞 Телефон",
}
APPLICATION_DOCUMENTS = {
    ApplicationSettingsService.PRIVACY_POLICY: "🔒 Политика обработки персональных данных",
    ApplicationSettingsService.LOYALTY_RULES: "📜 Правила программы лояльности",
}
LEGACY_DOCUMENT_KEYS = {
    "privacy_policy_url": ApplicationSettingsService.PRIVACY_POLICY,
    "loyalty_rules_url": ApplicationSettingsService.LOYALTY_RULES,
}
BIRTHDAY_PHOTO_PROMPT = "Отправьте изображение как фото."
BIRTHDAY_TIME_PROMPT = "Введите время в формате ЧЧ:ММ. Например, 09:30."
VISIT_REMINDER_DAYS_PROMPT = (
    f"Введите количество дней без визита от {MIN_INACTIVITY_DAYS} "
    f"до {MAX_INACTIVITY_DAYS}. Например, 45."
)


def allowed(user_id: int, settings: Settings) -> bool:
    return user_id in settings.admin_ids


async def deny(event, settings):
    if allowed(event.from_user.id, settings):
        return False
    if isinstance(event, CallbackQuery):
        await event.answer("Доступ запрещён", show_alert=True)
    else:
        await event.answer("Доступ запрещён")
    return True


def mailing_item_actions(item, list_page: int):
    latest = max((run.id for run in getattr(item, "runs", [])), default=0)
    return mailing_actions(
        item.id,
        item.status.value,
        list_page,
        latest,
        bool(getattr(item, "archived_at", None)),
    )


async def show_mailing_card(message: Message, item, list_page: int = 0):
    await answer_with_buttons(
        message,
        f"Рассылка «{item.name}»",
        reply_markup=mailing_item_actions(item, list_page),
        parse_mode=None,
    )


async def send_mailing_preview(
    message: Message, item, settings: Settings, list_page: int = 0
):
    """Expand the text beneath the heading in the existing mailing card."""
    reply_markup = mailing_item_actions(item, list_page)
    content = normalize_mailing_content(
        item.text, getattr(item, "entities", None), item.image_file_id
    )
    heading = f"Рассылка «{item.name}»\n\n"
    text = heading + content.text
    entities = [
        entity.model_copy(update={"offset": entity.offset + utf16_length(heading)})
        for entity in content.telegram_entities()
    ]
    if (
        getattr(message, "text", None) == text
        or getattr(message, "caption", None) == text
    ):
        return
    photo = resolve_mailing_photo(item.image_file_id, settings.assets_dir)
    if photo:
        await message.edit_media(
            media=InputMediaPhoto(
                media=photo, caption=text, caption_entities=entities, parse_mode=None
            ),
            reply_markup=reply_markup,
        )
    else:
        await message.edit_text(
            text,
            reply_markup=reply_markup,
            entities=entities,
            parse_mode=None,
        )


@router.message(Command("removeme"))
async def remove_me(
    message: Message,
    state: FSMContext,
    session: AsyncSession,
    settings: Settings,
):
    if await deny(message, settings):
        return
    removed = await UserRepository(session).delete_by_telegram_id(message.from_user.id)
    await state.clear()
    await state.update_data(admin_local_registration_only=True)
    text = (
        "Локальный профиль удалён. Данные в iiko не изменены."
        if removed
        else "Локальный профиль уже отсутствует. Данные в iiko не изменены."
    )
    await message.answer(
        f"{text}\n\nОтправьте /start и пройдите регистрацию заново. "
        "Бот подключит только уже существующего гостя iiko."
    )


@router.message(F.text == "⚙️ Админ-панель")
async def open_admin(message: Message, settings: Settings):
    if await deny(message, settings):
        return
    await answer_with_buttons(
        message, "⚙️ Административное меню", reply_markup=admin_menu()
    )


@router.callback_query(F.data == "menu:admin")
async def open_admin_callback(callback: CallbackQuery, settings: Settings):
    if await deny(callback, settings):
        return
    await answer_with_buttons(
        callback.message, "⚙️ Административное меню", reply_markup=admin_menu()
    )
    await callback.answer()


@router.callback_query(F.data == "admin:back")
async def admin_back(callback: CallbackQuery, settings: Settings):
    if await deny(callback, settings):
        return
    await answer_with_buttons(
        callback.message, "⚙️ Административное меню", reply_markup=admin_menu()
    )
    await callback.answer()


async def show_birthday_greeting(
    message: Message,
    state: FSMContext,
    service: BirthdayGreetingService,
    settings: Settings,
):
    await state.clear()
    greeting = await service.get()
    status = "Отправка включена" if greeting.enabled else "Отправка отключена"
    await answer_with_buttons(
        message,
        f"🎂 Поздравления с днём рождения\n\n{status}.\n"
        f"Ежедневно в {greeting.send_time:%H:%M} ({settings.timezone}).",
        reply_markup=birthday_greeting_keyboard(
            greeting.enabled, bool(greeting.template.image_file_id)
        ),
    )


async def birthday_callback_message(
    callback: CallbackQuery, settings: Settings
) -> Message | None:
    if await deny(callback, settings):
        return None
    if isinstance(callback.message, Message):
        return callback.message
    await callback.answer("Откройте раздел «День рождения» заново.", show_alert=True)
    return None


@router.callback_query(F.data == "birthday:open")
async def birthday_greeting_open(
    callback: CallbackQuery,
    state: FSMContext,
    session: AsyncSession,
    settings: Settings,
):
    message = await birthday_callback_message(callback, settings)
    if message is None:
        return
    await callback.answer()
    await show_birthday_greeting(
        message, state, BirthdayGreetingService(session), settings
    )


@router.callback_query(F.data == "birthday:preview")
async def birthday_greeting_preview(
    callback: CallbackQuery, session: AsyncSession, bot: Bot, settings: Settings
):
    if await deny(callback, settings):
        return
    sender = callback.from_user
    guest = await UserRepository(session).by_telegram_id(sender.id)
    first_name = guest.first_name if guest is not None else sender.first_name
    greeting = await BirthdayGreetingService(session).get()
    await callback.answer()
    await send_mailing(
        bot,
        settings,
        sender.id,
        greeting.for_recipient(first_name),
    )


@router.callback_query(
    F.data.in_({"birthday:enable", "birthday:disable", "birthday:remove_photo"})
)
async def birthday_greeting_action(
    callback: CallbackQuery,
    state: FSMContext,
    session: AsyncSession,
    settings: Settings,
    refresh_birthday_schedule: Callable[[], Awaitable[None]],
):
    message = await birthday_callback_message(callback, settings)
    if message is None:
        return
    service = BirthdayGreetingService(session)
    if callback.data == "birthday:remove_photo":
        await service.set_image(None)
    else:
        await service.set_enabled(callback.data == "birthday:enable")
        await refresh_birthday_schedule()
    await callback.answer()
    await show_birthday_greeting(message, state, service, settings)


@router.callback_query(
    F.data.in_({"birthday:edit_text", "birthday:edit_image", "birthday:edit_time"})
)
async def birthday_greeting_edit(
    callback: CallbackQuery, state: FSMContext, settings: Settings
):
    message = await birthday_callback_message(callback, settings)
    if message is None:
        return
    await state.clear()
    if callback.data == "birthday:edit_text":
        edit_state = BirthdayGreetingEdit.text
        prompt = (
            "Отправьте новый текст поздравления. "
            f"Вместо {NAME_PLACEHOLDER} бот подставит имя гостя."
        )
    elif callback.data == "birthday:edit_image":
        edit_state = BirthdayGreetingEdit.image
        prompt = BIRTHDAY_PHOTO_PROMPT
    else:
        edit_state = BirthdayGreetingEdit.send_time
        prompt = f"{BIRTHDAY_TIME_PROMPT}\nЧасовой пояс — {settings.timezone}."
    await state.set_state(edit_state)
    await callback.answer()
    await answer_with_buttons(
        message, prompt, reply_markup=mailing_input_back("birthday:open")
    )


@router.message(BirthdayGreetingEdit.text)
async def birthday_greeting_save_text(
    message: Message, state: FSMContext, session: AsyncSession, settings: Settings
):
    if await deny(message, settings):
        return
    service = BirthdayGreetingService(session)
    try:
        await service.set_text(message.text or "", message.entities)
    except ValueError as exc:
        await message.answer(str(exc))
        return
    await show_birthday_greeting(message, state, service, settings)


@router.message(BirthdayGreetingEdit.image)
async def birthday_greeting_save_image(
    message: Message, state: FSMContext, session: AsyncSession, settings: Settings
):
    if await deny(message, settings):
        return
    if not message.photo:
        await message.answer(BIRTHDAY_PHOTO_PROMPT)
        return
    service = BirthdayGreetingService(session)
    try:
        await service.set_image(message.photo[-1].file_id)
    except ValueError as exc:
        await message.answer(str(exc))
        return
    await show_birthday_greeting(message, state, service, settings)


@router.message(BirthdayGreetingEdit.send_time)
async def birthday_greeting_save_time(
    message: Message,
    state: FSMContext,
    session: AsyncSession,
    settings: Settings,
    refresh_birthday_schedule: Callable[[], Awaitable[None]],
):
    if await deny(message, settings):
        return
    value = (message.text or "").strip()
    if not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", value):
        await message.answer(BIRTHDAY_TIME_PROMPT)
        return
    service = BirthdayGreetingService(session)
    await service.set_send_time(time.fromisoformat(value))
    await refresh_birthday_schedule()
    await show_birthday_greeting(message, state, service, settings)


@router.callback_query(F.data == "admin:user_count")
async def admin_user_count(
    callback: CallbackQuery, session: AsyncSession, settings: Settings
):
    if await deny(callback, settings):
        return
    count = await UserRepository(session).count_all()
    await answer_with_buttons(
        callback.message,
        f"👥 Всего пользователей в базе: {count}",
        reply_markup=admin_menu(),
    )
    await callback.answer()


def legal_admin_text(documents: dict) -> str:
    lines = ["📄 Документы регистрации", ""]
    for key, label in APPLICATION_DOCUMENTS.items():
        document = documents.get(key)
        status = f"загружен файл {document.file_name}" if document else "не загружен"
        lines.append(f"{label}:\n{status}\n")
    lines.append("PDF-файлы отправляются пользователям через бота и доступны в анкете.")
    return "\n".join(lines)


@router.callback_query(F.data == "admin:legal")
async def admin_legal(
    callback: CallbackQuery,
    session: AsyncSession,
    state: FSMContext,
    settings: Settings,
):
    if await deny(callback, settings):
        return
    await callback.answer()
    await state.clear()
    documents = await ApplicationSettingsService(session).registration_documents()
    await answer_with_buttons(
        callback.message,
        legal_admin_text(documents),
        reply_markup=admin_legal_links_keyboard(),
    )


@router.callback_query(F.data.startswith("legal_document:clear:"))
async def legal_document_clear(
    callback: CallbackQuery,
    state: FSMContext,
    session: AsyncSession,
    settings: Settings,
):
    if await deny(callback, settings):
        return
    key = callback.data.rsplit(":", 1)[1]
    if key not in APPLICATION_DOCUMENTS:
        await callback.answer("Неизвестный документ", show_alert=True)
        return
    await ApplicationSettingsService(session).clear_document(key)
    await state.clear()
    documents = await ApplicationSettingsService(session).registration_documents()
    await callback.answer("Файл удалён")
    await answer_with_buttons(
        callback.message,
        legal_admin_text(documents),
        reply_markup=admin_legal_links_keyboard(),
    )


@router.callback_query(F.data.startswith("legal_document:"))
@router.callback_query(F.data.startswith("legal_link:"))
async def legal_document_start(
    callback: CallbackQuery, state: FSMContext, settings: Settings
):
    if await deny(callback, settings):
        return
    key = callback.data.split(":", 1)[1]
    key = LEGACY_DOCUMENT_KEYS.get(key, key)
    if key not in APPLICATION_DOCUMENTS:
        await callback.answer("Неизвестный документ", show_alert=True)
        return
    await callback.answer()
    await state.update_data(application_document_key=key)
    await state.set_state(ApplicationDocumentEdit.value)
    await answer_with_buttons(
        callback.message,
        f"Отправьте PDF-файл для раздела «{APPLICATION_DOCUMENTS[key]}».",
        reply_markup=document_edit_keyboard(key),
    )


@router.message(ApplicationDocumentEdit.value)
async def legal_document_value(
    message: Message,
    state: FSMContext,
    session: AsyncSession,
    settings: Settings,
):
    if await deny(message, settings):
        return
    data = await state.get_data()
    key = data["application_document_key"]
    document = message.document
    file_name = document.file_name if document else None
    if (
        document is None
        or document.mime_type != "application/pdf"
        or not file_name
        or not file_name.lower().endswith(".pdf")
    ):
        await answer_with_buttons(
            message,
            "Нужен файл в формате PDF.",
            reply_markup=document_edit_keyboard(key),
        )
        return
    await ApplicationSettingsService(session).update_document(
        key, document.file_id, file_name
    )
    documents = await ApplicationSettingsService(session).registration_documents()
    await state.clear()
    await answer_with_buttons(
        message,
        "PDF-файл сохранён.\n\n" + legal_admin_text(documents),
        reply_markup=admin_legal_links_keyboard(),
    )


def restaurant_admin_text(item) -> str:
    lines = [
        f"🏪 {item.name}",
        item.address or "Адрес не указан",
        "",
        f"🌐 Бронирование из iiko: {item.website_url or 'не передано'}",
        "",
        "Настройки из админки:",
    ]
    for field, label in RESTAURANT_LINK_FIELDS.items():
        lines.append(f"{label}: {getattr(item, field) or 'не задана'}")
    lines.append("\nЭти значения настраиваются отдельно для каждого ресторана.")
    return "\n".join(lines)


@router.callback_query(F.data == "admin:restaurants")
async def admin_restaurants(
    callback: CallbackQuery,
    session: AsyncSession,
    state: FSMContext,
    settings: Settings,
):
    if await deny(callback, settings):
        return
    await callback.answer()
    await state.clear()
    items = await RestaurantService(session).list_all()
    text = "🏪 Выберите ресторан:" if items else "Ресторанов в базе пока нет."
    await answer_with_buttons(
        callback.message, text, reply_markup=admin_restaurants_keyboard(items)
    )


@router.callback_query(F.data.startswith("admin:restaurant:"))
async def admin_restaurant(
    callback: CallbackQuery,
    session: AsyncSession,
    state: FSMContext,
    settings: Settings,
):
    if await deny(callback, settings):
        return
    await callback.answer()
    await state.clear()
    item_id = int(callback.data.rsplit(":", 1)[1])
    item = await RestaurantService(session).get(item_id)
    if item is None:
        await answer_with_buttons(
            callback.message,
            "Ресторан не найден.",
            reply_markup=back_keyboard("admin:restaurants"),
        )
        return
    await answer_with_buttons(
        callback.message,
        restaurant_admin_text(item),
        reply_markup=admin_restaurant_links_keyboard(
            item.id, allow_delivery=item.delivery_configurable
        ),
    )


@router.callback_query(F.data.startswith("restaurant_link:clear:"))
async def restaurant_link_clear(
    callback: CallbackQuery,
    state: FSMContext,
    session: AsyncSession,
    settings: Settings,
):
    if await deny(callback, settings):
        return
    _, _, field, item_id = callback.data.split(":")
    if field not in RESTAURANT_LINK_FIELDS:
        await callback.answer("Неизвестное поле", show_alert=True)
        return
    if field == "delivery_url":
        restaurant = await RestaurantService(session).get(int(item_id))
        if restaurant is None or not restaurant.delivery_configurable:
            await callback.answer(
                "Доставка настраивается только для ресторана", show_alert=True
            )
            return
    item = await RestaurantService(session).update_local_link(int(item_id), field, None)
    await state.clear()
    await callback.answer("Поле очищено")
    await answer_with_buttons(
        callback.message,
        restaurant_admin_text(item),
        reply_markup=admin_restaurant_links_keyboard(
            item.id, allow_delivery=item.delivery_configurable
        ),
    )


@router.callback_query(F.data.startswith("restaurant_link:"))
async def restaurant_link_start(
    callback: CallbackQuery,
    state: FSMContext,
    session: AsyncSession,
    settings: Settings,
):
    if await deny(callback, settings):
        return
    _, field, item_id = callback.data.split(":")
    if field not in RESTAURANT_LINK_FIELDS:
        await callback.answer("Неизвестное поле", show_alert=True)
        return
    if field == "delivery_url":
        item = await RestaurantService(session).get(int(item_id))
        if item is None or not item.delivery_configurable:
            await callback.answer(
                "Доставка настраивается только для ресторана", show_alert=True
            )
            return
    await callback.answer()
    await state.update_data(restaurant_id=int(item_id), restaurant_link_field=field)
    await state.set_state(RestaurantLinkEdit.value)
    if field == "contact_phone":
        instruction = f"Отправьте номер для раздела «{RESTAURANT_LINK_FIELDS[field]}»."
    else:
        instruction = (
            f"Отправьте ссылку для раздела «{RESTAURANT_LINK_FIELDS[field]}».\n\n"
            "Разрешены ссылки http:// и https://."
        )
    await answer_with_buttons(
        callback.message,
        instruction,
        reply_markup=restaurant_link_edit_keyboard(field, int(item_id)),
    )


@router.message(RestaurantLinkEdit.value)
async def restaurant_link_value(
    message: Message, state: FSMContext, session: AsyncSession
):
    raw_value = (message.text or "").strip()
    data = await state.get_data()
    field = data["restaurant_link_field"]
    if raw_value.lower() in {"удалить", "очистить", "нет", "-"}:
        value = None
    elif field == "contact_phone":
        try:
            value = PhoneNormalizationService.normalize(raw_value)
        except ValueError:
            await answer_with_buttons(
                message,
                "Некорректный номер телефона. Отправьте номер с кодом страны.",
                reply_markup=restaurant_link_edit_keyboard(
                    field, data["restaurant_id"]
                ),
            )
            return
    else:
        parsed = urlparse(raw_value)
        if (
            len(raw_value) > 500
            or parsed.scheme not in {"http", "https"}
            or not parsed.netloc
        ):
            await answer_with_buttons(
                message,
                "Некорректная ссылка. Отправьте полный адрес, начинающийся с https://.",
                reply_markup=restaurant_link_edit_keyboard(
                    field, data["restaurant_id"]
                ),
            )
            return
        value = raw_value
    item = await RestaurantService(session).update_local_link(
        data["restaurant_id"], field, value
    )
    await state.clear()
    await answer_with_buttons(
        message,
        "Ссылка сохранена.\n\n" + restaurant_admin_text(item),
        reply_markup=admin_restaurant_links_keyboard(
            item.id, allow_delivery=item.delivery_configurable
        ),
    )


@router.callback_query(F.data == "admin:create")
async def create_start(callback: CallbackQuery, state: FSMContext, settings: Settings):
    if await deny(callback, settings):
        return
    await state.set_state(MailingCreate.name)
    await answer_with_buttons(
        callback.message,
        "Введите название рассылки:",
        reply_markup=mailing_input_back("mail:create_back"),
    )
    await callback.answer()


@router.callback_query(F.data == "mail:create_back")
async def create_back(callback: CallbackQuery, state: FSMContext, settings: Settings):
    if await deny(callback, settings):
        return
    await state.clear()
    await answer_with_buttons(
        callback.message, "⚙️ Административное меню", reply_markup=admin_menu()
    )
    await callback.answer()


@router.message(MailingCreate.name)
async def create_name(message: Message, state: FSMContext, settings: Settings):
    if await deny(message, settings):
        return
    if not message.text or len(message.text) > 200:
        await message.answer("Введите название от 1 до 200 символов.")
        return
    await state.update_data(name=message.text)
    await state.set_state(MailingCreate.text)
    await answer_with_buttons(
        message,
        "Введите текст рассылки. Ссылку можно оформить через меню Telegram или как [текст](https://example.com/):",
        reply_markup=mailing_input_back("mail:create_back"),
    )


@router.message(MailingCreate.text)
async def create_text(message: Message, state: FSMContext, settings: Settings):
    if await deny(message, settings):
        return
    try:
        content = normalize_mailing_content(message.text or "", message.entities)
        validate_mailing_content(content)
    except ValueError as exc:
        await message.answer(
            str(exc), reply_markup=mailing_input_back("mail:create_back")
        )
        return
    await state.update_data(text=content.text, entities=content.entities)
    await state.set_state(MailingCreate.image)
    await answer_with_buttons(
        message,
        "Отправьте изображение или нажмите «Без фото»:",
        reply_markup=mailing_image_keyboard(),
    )


@router.message(MailingCreate.image)
async def create_image(
    message: Message, state: FSMContext, session: AsyncSession, settings: Settings
):
    if await deny(message, settings):
        return
    image = message.photo[-1].file_id if message.photo else None
    if not image:
        await answer_with_buttons(
            message,
            "Отправьте фото или нажмите «Без фото».",
            reply_markup=mailing_image_keyboard(),
        )
        return
    await finish_mailing_creation(message, state, session, image)


@router.callback_query(F.data == "mail:without_photo")
async def create_without_photo(
    callback: CallbackQuery,
    state: FSMContext,
    session: AsyncSession,
    settings: Settings,
):
    if await deny(callback, settings):
        return
    if await state.get_state() != MailingCreate.image.state:
        await callback.answer(
            "Эта кнопка устарела. Откройте создание рассылки заново.", show_alert=True
        )
        return
    await callback.answer()
    await finish_mailing_creation(callback.message, state, session, None)


async def finish_mailing_creation(message, state, session, image):
    data = await state.get_data()
    try:
        item = await MailingService(session).create(
            data["name"], data["text"], image, entities=data.get("entities")
        )
    except ValueError as exc:
        await state.set_state(MailingCreate.text)
        await message.answer(
            str(exc), reply_markup=mailing_input_back("mail:create_back")
        )
        return
    await state.clear()
    await answer_with_buttons(
        message,
        f"Рассылка #{item.id} создана.",
        reply_markup=mailing_actions(item.id, item.status.value),
    )


async def show_mailing_list(
    message: Message, session: AsyncSession, page: int, archived: bool = False
):
    page = max(page, 0)
    service = MailingService(session)
    items, has_next = (
        await service.page(page, size=5, archived=True)
        if archived
        else await service.page(page)
    )
    if not items and page > 0:
        page -= 1
        items, has_next = (
            await service.page(page, size=5, archived=True)
            if archived
            else await service.page(page)
        )
    text = (
        ("🗃 Архив рассылок:" if items else "Архив пока пуст.")
        if archived
        else ("📨 Выберите рассылку по названию:" if items else "Рассылок пока нет.")
    )
    markup = mailing_list_keyboard(items, page, has_next, archived=archived)
    await answer_with_buttons(message, text, reply_markup=markup)


@router.callback_query(F.data == "admin:list")
@router.callback_query(F.data.startswith("admin:list:"))
async def list_mailings(
    callback: CallbackQuery, session: AsyncSession, settings: Settings
):
    if await deny(callback, settings):
        return
    page = int(callback.data.rsplit(":", 1)[1]) if callback.data.count(":") == 2 else 0
    await show_mailing_list(callback.message, session, page)
    await callback.answer()


@router.callback_query(F.data.startswith("admin:list_back:"))
async def mailing_list_back(
    callback: CallbackQuery, session: AsyncSession, settings: Settings
):
    if await deny(callback, settings):
        return
    page = int(callback.data.rsplit(":", 1)[1])
    await show_mailing_list(callback.message, session, page)
    await callback.answer()


@router.callback_query(F.data.startswith("mail:open:"))
@router.callback_query(F.data.startswith("mail:archived:"))
async def open_mailing(
    callback: CallbackQuery, session: AsyncSession, settings: Settings
):
    if await deny(callback, settings):
        return
    _, _, item_id, page = callback.data.split(":")
    item = await MailingService(session).get(int(item_id))
    if not item:
        await callback.answer("Рассылка не найдена", show_alert=True)
        return
    await show_mailing_card(callback.message, item, int(page))
    await callback.answer()


@router.callback_query(F.data.startswith("mail:preview:"))
async def preview_mailing(
    callback: CallbackQuery, session: AsyncSession, settings: Settings
):
    if await deny(callback, settings):
        return
    _, _, item_id, page = callback.data.split(":")
    item = await MailingService(session).get(int(item_id))
    if not item:
        await callback.answer("Рассылка не найдена", show_alert=True)
        return
    await callback.answer()
    await send_mailing_preview(callback.message, item, settings, int(page))


@router.callback_query(F.data.startswith("mail:edit_"))
async def edit_start(
    callback: CallbackQuery,
    state: FSMContext,
    settings: Settings,
    session: AsyncSession,
):
    if await deny(callback, settings):
        return
    _, action, item_id, *page_parts = callback.data.split(":")
    field = action.removeprefix("edit_")
    item = await MailingService(session).get(int(item_id))
    if item is None or item.archived_at is not None or item.status.value == "sending":
        await callback.answer(
            "Редактирование недоступно. Откройте рассылку заново.", show_alert=True
        )
        return
    list_page = int(page_parts[0]) if page_parts else 0
    states = {
        "name": MailingEdit.name,
        "text": MailingEdit.text,
        "image": MailingEdit.image,
    }
    await state.update_data(mailing_id=int(item_id), field=field, list_page=list_page)
    await state.set_state(states[field])
    await answer_with_buttons(
        callback.message,
        "Отправьте новое значение:"
        if field != "image"
        else "Отправьте новое изображение:",
        reply_markup=mailing_input_back(f"mail:input_back:{item_id}:{list_page}"),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("mail:input_back:"))
async def mailing_input_cancel(
    callback: CallbackQuery,
    state: FSMContext,
    session: AsyncSession,
    settings: Settings,
):
    if await deny(callback, settings):
        return
    _, _, item_id, page = callback.data.split(":")
    await state.clear()
    item = await MailingService(session).get(int(item_id))
    if not item:
        await callback.answer("Рассылка не найдена", show_alert=True)
        return
    await show_mailing_card(callback.message, item, int(page))
    await callback.answer()


@router.message(MailingEdit.name)
@router.message(MailingEdit.text)
@router.message(MailingEdit.image)
async def edit_value(
    message: Message, state: FSMContext, session: AsyncSession, settings: Settings
):
    if await deny(message, settings):
        return
    data = await state.get_data()
    field = data["field"]
    value = (
        message.photo[-1].file_id
        if field == "image" and message.photo
        else message.text
    )
    if not value:
        await answer_with_buttons(
            message,
            "Некорректное значение.",
            reply_markup=mailing_input_back(
                f"mail:input_back:{data['mailing_id']}:{data.get('list_page', 0)}"
            ),
        )
        return
    changes = {"image_file_id": value} if field == "image" else {field: value}
    if field == "text":
        changes["entities"] = message.entities
    try:
        item = await MailingService(session).update(data["mailing_id"], **changes)
    except ValueError as exc:
        await message.answer(
            str(exc),
            reply_markup=mailing_input_back(
                f"mail:input_back:{data['mailing_id']}:{data.get('list_page', 0)}"
            ),
        )
        return
    await state.clear()
    item = await MailingService(session).get(item.id)
    await message.answer("Рассылка обновлена.")
    await show_mailing_card(message, item, data.get("list_page", 0))


@router.callback_query(F.data.startswith("mail:send:"))
async def send_now(
    callback: CallbackQuery, session: AsyncSession, bot: Bot, settings: Settings
):
    if await deny(callback, settings):
        return
    parts = callback.data.split(":")
    if len(parts) != 4:
        await callback.answer(
            "Откройте рассылку заново: эта кнопка устарела.", show_alert=True
        )
        return
    item_id, expected_run_id = int(parts[2]), int(parts[3])
    await callback.answer("Рассылка запущена")
    await clear_inline_keyboard(callback.message)
    await callback.message.answer(
        "Отправка выполняется. Прогресс доступен в истории.",
        reply_markup=mailing_actions(item_id, "sending"),
    )
    try:
        run = await MailingService(session).send(
            item_id,
            lambda uid, content: send_mailing(bot, settings, uid, content),
            include_telegram_ids=settings.admin_ids,
            expected_run_id=expected_run_id,
        )
    except ValueError as exc:
        await callback.message.answer(str(exc), reply_markup=admin_menu())
        return
    await callback.message.answer(mailing_report(run), reply_markup=admin_menu())


@router.callback_query(F.data.startswith("mail:schedule:"))
async def schedule_start(
    callback: CallbackQuery, state: FSMContext, settings: Settings
):
    if await deny(callback, settings):
        return
    _, _, item_id, *page_parts = callback.data.split(":")
    list_page = int(page_parts[0]) if page_parts else 0
    await state.update_data(mailing_id=int(item_id), list_page=list_page)
    await state.set_state(MailingSchedule.when)
    await answer_with_buttons(
        callback.message,
        "Введите дату и время в формате ДД.ММ.ГГГГ ЧЧ:ММ:",
        reply_markup=mailing_input_back(f"mail:input_back:{item_id}:{list_page}"),
    )
    await callback.answer()


@router.message(MailingSchedule.when)
async def schedule_value(
    message: Message, state: FSMContext, session: AsyncSession, settings: Settings
):
    if await deny(message, settings):
        return
    data = await state.get_data()
    back = mailing_input_back(
        f"mail:input_back:{data['mailing_id']}:{data.get('list_page', 0)}"
    )
    try:
        when = datetime.strptime(message.text, "%d.%m.%Y %H:%M").replace(
            tzinfo=ZoneInfo(settings.timezone)
        )
    except (TypeError, ValueError):
        await answer_with_buttons(
            message, "Неверный формат. Пример: 20.08.2026 14:30", reply_markup=back
        )
        return
    if when <= datetime.now(ZoneInfo(settings.timezone)):
        await answer_with_buttons(
            message, "Время должно быть в будущем.", reply_markup=back
        )
        return
    try:
        item = await MailingService(session).schedule(data["mailing_id"], when)
    except ValueError as exc:
        await message.answer(str(exc), reply_markup=back)
        return
    await state.clear()
    item = await MailingService(session).get(item.id)
    await message.answer(f"Рассылка запланирована на {when:%d.%m.%Y %H:%M}.")
    await show_mailing_card(message, item, data.get("list_page", 0))


@router.callback_query(F.data.startswith("mail:cancel:"))
async def cancel(callback: CallbackQuery, session: AsyncSession, settings: Settings):
    if await deny(callback, settings):
        return
    try:
        await MailingService(session).cancel(int(callback.data.rsplit(":", 1)[1]))
    except ValueError as exc:
        await callback.answer(str(exc), show_alert=True)
        return
    await clear_inline_keyboard(callback.message)
    await callback.message.answer("Рассылка отменена.")
    await callback.answer()


@router.callback_query(F.data.startswith("mail:archive:"))
async def archive(callback: CallbackQuery, session: AsyncSession, settings: Settings):
    if await deny(callback, settings):
        return
    _, _, item_id, *page_parts = callback.data.split(":")
    list_page = int(page_parts[0]) if page_parts else 0
    try:
        await MailingService(session).archive(int(item_id))
    except ValueError as exc:
        if str(exc) != "Рассылка не найдена":
            await callback.answer(str(exc), show_alert=True)
            return
    await callback.answer("Рассылка перенесена в архив")
    await clear_inline_keyboard(callback.message)
    await show_mailing_list(callback.message, session, list_page)


@router.callback_query(F.data.startswith("mail:archive_list:"))
async def archived_mailings(
    callback: CallbackQuery, session: AsyncSession, settings: Settings
):
    if await deny(callback, settings):
        return
    await show_mailing_list(
        callback.message, session, int(callback.data.rsplit(":", 1)[1]), archived=True
    )
    await callback.answer()


@router.callback_query(F.data.startswith("mail:purge_prompt:"))
async def prompt_purge_archived(
    callback: CallbackQuery, session: AsyncSession, settings: Settings
):
    if await deny(callback, settings):
        return
    _, _, item_id, page = callback.data.split(":")
    item = await MailingService(session).get(int(item_id))
    if item is None:
        await callback.answer("Рассылка уже удалена", show_alert=True)
        return
    if item.archived_at is None:
        await callback.answer(
            "Окончательное удаление доступно только из архива", show_alert=True
        )
        return
    await answer_with_buttons(
        callback.message,
        f"Удалить рассылку «{item.name}» навсегда?\n\n"
        "Шаблон и вся история отправок будут удалены без возможности восстановления.\n"
        "Отправленные сообщения останутся у получателей. Удалить их через бота после этого будет невозможно.",
        reply_markup=mailing_purge_keyboard(item.id, int(page)),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("mail:purge_confirm:"))
async def purge_archived(
    callback: CallbackQuery, session: AsyncSession, settings: Settings
):
    if await deny(callback, settings):
        return
    _, _, item_id, page = callback.data.split(":")
    try:
        deleted = await MailingService(session).purge_archived(int(item_id))
    except ValueError as exc:
        await callback.answer(str(exc), show_alert=True)
        return
    await callback.answer(
        "Рассылка удалена навсегда" if deleted else "Рассылка уже удалена"
    )
    await show_mailing_list(callback.message, session, int(page), archived=True)


@router.callback_query(F.data.startswith("mail:history:"))
async def mailing_history(
    callback: CallbackQuery, session: AsyncSession, settings: Settings
):
    if await deny(callback, settings):
        return
    _, _, item_id, page, list_page, _archived = callback.data.split(":")
    service = MailingService(session)
    item = await service.get(int(item_id))
    if item is None:
        await callback.answer("Рассылка не найдена", show_alert=True)
        return
    page_num = max(int(page), 0)
    runs, has_next = await service.runs_page(item.id, page_num)
    if not runs and page_num:
        page_num -= 1
        runs, has_next = await service.runs_page(item.id, page_num)
    markup = mailing_history_keyboard(
        item.id,
        runs,
        page_num,
        has_next,
        int(list_page),
        item.archived_at is not None,
        ZoneInfo(settings.timezone),
    )
    await answer_with_buttons(
        callback.message,
        f"📜 История отправок: {item.name}\n"
        + ("Выберите запуск:" if runs else "Отправок пока нет."),
        reply_markup=markup,
    )
    await callback.answer()


async def show_mailing_run(
    message, service, run, settings, history_page, list_page, archived
):
    counts, _deadline = await service.deletion_summary(run.id)
    if run.snapshot_text is not None:
        content = MailingContent(
            run.snapshot_text, run.snapshot_entities or [], run.snapshot_image_file_id
        )
        photo = resolve_mailing_photo(content.image_file_id, settings.assets_dir)
        if photo:
            await message.answer_photo(
                photo,
                caption=content.text,
                caption_entities=content.telegram_entities(),
                parse_mode=None,
            )
        else:
            await message.answer(
                content.text, entities=content.telegram_entities(), parse_mode=None
            )
    markup = mailing_run_keyboard(
        run,
        history_page,
        list_page,
        archived,
        counts["available"] > 0
        and run.status != RunStatus.sending
        and run.deletion_status != "deleting",
    )
    await answer_with_buttons(
        message, mailing_run_report(run, counts, settings.timezone), reply_markup=markup
    )


@router.callback_query(F.data.startswith("mail:run:"))
async def open_mailing_run(
    callback: CallbackQuery, session: AsyncSession, settings: Settings
):
    if await deny(callback, settings):
        return
    _, _, run_id, history_page, list_page, _archived = callback.data.split(":")
    service = MailingService(session)
    try:
        run = await service.refresh_run(int(run_id))
    except ValueError as exc:
        await callback.answer(str(exc), show_alert=True)
        return
    item = await service.get(run.mailing_id)
    await callback.answer()
    await show_mailing_run(
        callback.message,
        service,
        run,
        settings,
        int(history_page),
        int(list_page),
        item.archived_at is not None,
    )


@router.callback_query(F.data.startswith("mail:remove:"))
async def confirm_mailing_removal(
    callback: CallbackQuery, session: AsyncSession, settings: Settings
):
    if await deny(callback, settings):
        return
    _, _, run_id, history_page, list_page, _archived = callback.data.split(":")
    service = MailingService(session)
    try:
        run = await service.refresh_run(int(run_id))
    except ValueError as exc:
        await callback.answer(str(exc), show_alert=True)
        return
    counts, _deadline = await service.deletion_summary(run.id)
    if (
        not counts["available"]
        or run.snapshot_text is None
        or run.status == RunStatus.sending
        or run.deletion_status == "deleting"
    ):
        await callback.answer(
            "Сейчас нет сообщений, доступных для удаления. Обновите статус запуска.",
            show_alert=True,
        )
        return
    item = await service.get(run.mailing_id)
    date = utc(run.started_at).astimezone(ZoneInfo(settings.timezone))
    await answer_with_buttons(
        callback.message,
        f"Удалить сообщения запуска #{run.id} «{run.snapshot_name}» от {date:%d.%m.%Y %H:%M}?\n"
        f"Доступно сообщений: {counts['available']}.\nОстальные запуски этой рассылки сохранятся.",
        reply_markup=mailing_run_keyboard(
            run,
            int(history_page),
            int(list_page),
            item.archived_at is not None,
            True,
            confirm=True,
        ),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("mail:confirm:"))
async def remove_mailing_messages(
    callback: CallbackQuery, session: AsyncSession, bot: Bot, settings: Settings
):
    if await deny(callback, settings):
        return
    _, _, run_id, history_page, list_page, _archived = callback.data.split(":")
    await callback.answer("Удаление запущено")
    await clear_inline_keyboard(callback.message)
    service = MailingService(session)
    try:
        pending_run = await service.get_run(int(run_id))
        progress = await callback.message.answer(
            "Удаление выполняется. Можно обновить статус запуска.",
            reply_markup=mailing_run_keyboard(
                pending_run,
                int(history_page),
                int(list_page),
                bool(int(_archived)),
                False,
            ),
        )
        run = await service.delete_messages(
            int(run_id),
            lambda chat_id, message_id: bot.delete_message(chat_id, message_id),
        )
    except ValueError as exc:
        await callback.message.answer(str(exc), reply_markup=admin_menu())
        return
    item = await service.get(run.mailing_id)
    await show_mailing_run(
        progress,
        service,
        run,
        settings,
        int(history_page),
        int(list_page),
        item.archived_at is not None,
    )


async def get_bot_username(bot: Bot | None) -> str:
    if bot is not None:
        me = await bot.get_me()
        if getattr(me, "username", None):
            return me.username
    return "ribaigadibot"


def marketing_overview_text(overview: MarketingOverview) -> str:
    lines = [
        "📈 <b>Маркетинг и источники трафика</b>",
        "",
        f"Пришли по рекламным ссылкам: {overview.attributed_users}",
        f"Без метки (органика): {overview.organic_users}",
    ]
    if not overview.items:
        lines.extend(["", "Рекламных ссылок пока нет. Нажмите «➕ Создать ссылку»."])
    else:
        lines.append("")
        lines.append("<b>Кампании (переходы / регистрации):</b>")
        for entry in overview.items:
            lines.append(
                f"• <b>{escape(entry.link.name)}</b> (<code>{escape(entry.link.code)}</code>) — "
                f"перешли: {entry.stats.unique_visitors}, "
                f"зарег.: {entry.stats.registered_users} ({entry.stats.conversion_percent}%)"
            )
    return "\n".join(lines)


def marketing_card_text(
    summary: MarketingLinkSummary, bot_username: str, tz_name: str
) -> str:
    link = summary.link
    stats = summary.stats
    url = MarketingService.build_url(bot_username, link.code)
    created_text = (
        f"{utc(link.created_at).astimezone(ZoneInfo(tz_name)):%d.%m.%Y %H:%M}"
    )
    return (
        f"📢 <b>Кампания «{escape(link.name)}»</b>\n\n"
        f"Ссылка (нажмите, чтобы скопировать):\n<code>{escape(url)}</code>\n\n"
        f"Метка: <code>{escape(link.code)}</code>\n"
        f"Создана: {created_text}\n\n"
        f"<b>Статистика:</b>\n"
        f"• Всего перешло: {stats.unique_visitors}\n"
        f"• Зарегистрировались: {stats.registered_users}\n"
        f"• Не зарегистрировались: {stats.not_registered_visitors}\n"
        f"• Уже были зарегистрированы: {stats.already_registered_visitors}\n"
        f"• Конверсия в регистрацию: {stats.conversion_percent}%"
    )


async def show_marketing_overview(
    message: Message,
    session: AsyncSession,
    page: int = 0,
    settings: Settings | None = None,
):
    overview = await MarketingService(session).overview_page(page)
    web_app_url = getattr(settings, "marketing_web_app_url", "") or None
    await answer_with_buttons(
        message,
        marketing_overview_text(overview),
        reply_markup=marketing_overview_keyboard(
            overview.items, overview.page, overview.has_next, web_app_url=web_app_url
        ),
        parse_mode="HTML",
    )


async def show_marketing_card(
    message: Message,
    session: AsyncSession,
    link_id: int,
    settings: Settings,
    bot: Bot | None,
    page: int = 0,
):
    summary = await MarketingService(session).get_card(link_id)
    if summary is None:
        await show_marketing_overview(message, session, page, settings)
        return False
    bot_username = await get_bot_username(bot or getattr(message, "bot", None))
    web_app_url = getattr(settings, "marketing_web_app_url", "") or None
    await answer_with_buttons(
        message,
        marketing_card_text(summary, bot_username, settings.timezone),
        reply_markup=marketing_card_keyboard(
            summary.link.id, page, web_app_url=web_app_url
        ),
        parse_mode="HTML",
    )
    return True


@router.callback_query(F.data == "admin:marketing")
@router.callback_query(F.data.startswith("marketing:page:"))
async def marketing_overview(
    callback: CallbackQuery,
    state: FSMContext,
    session: AsyncSession,
    settings: Settings,
):
    if await deny(callback, settings):
        return
    await callback.answer()
    await state.clear()
    page = (
        int(callback.data.rsplit(":", 1)[1])
        if callback.data.startswith("marketing:page:")
        else 0
    )
    await show_marketing_overview(callback.message, session, page, settings)


@router.callback_query(F.data == "marketing:cancel")
async def marketing_cancel(
    callback: CallbackQuery,
    state: FSMContext,
    session: AsyncSession,
    settings: Settings,
):
    if await deny(callback, settings):
        return
    await callback.answer()
    await state.clear()
    await show_marketing_overview(callback.message, session, 0, settings)


@router.callback_query(F.data == "marketing:create")
async def marketing_create_start(
    callback: CallbackQuery, state: FSMContext, settings: Settings
):
    if await deny(callback, settings):
        return
    await callback.answer()
    await state.clear()
    await state.set_state(MarketingLinkCreate.name)
    await answer_with_buttons(
        callback.message,
        "Введите название рекламной кампании (например: «ВК Таргет», «Листовки»):",
        reply_markup=mailing_input_back("marketing:cancel"),
    )


@router.message(MarketingLinkCreate.name)
async def marketing_create_name(
    message: Message, state: FSMContext, session: AsyncSession, settings: Settings
):
    if await deny(message, settings):
        return
    try:
        clean_name = MarketingService.validate_name(message.text or "")
    except ValueError as exc:
        await answer_with_buttons(
            message, str(exc), reply_markup=mailing_input_back("marketing:cancel")
        )
        return
    suggested_code = await MarketingService(session).generate_unique_code(clean_name)
    await state.update_data(campaign_name=clean_name, suggested_code=suggested_code)
    await state.set_state(MarketingLinkCreate.code)
    await answer_with_buttons(
        message,
        "Введите метку для ссылки <code>?start=...</code> "
        "(латинские буквы, цифры, <code>_</code> и <code>-</code>, например: <code>vk_target</code>)\n\n"
        "Или нажмите кнопку ниже, чтобы сгенерировать автоматически:",
        reply_markup=marketing_code_keyboard(suggested_code),
        parse_mode="HTML",
    )


@router.callback_query(F.data == "marketing:auto_code")
async def marketing_create_auto_code(
    callback: CallbackQuery,
    state: FSMContext,
    session: AsyncSession,
    settings: Settings,
    bot: Bot | None = None,
):
    if await deny(callback, settings):
        return
    if await state.get_state() != MarketingLinkCreate.code.state:
        await callback.answer(
            "Эта кнопка устарела. Начните создание ссылки заново.", show_alert=True
        )
        return
    data = await state.get_data()
    item = await MarketingService(session).create_link(data["campaign_name"], code=None)
    await state.clear()
    await callback.answer("Ссылка создана")
    await show_marketing_card(
        callback.message,
        session,
        item.id,
        settings,
        bot or getattr(callback, "bot", None),
        0,
    )


@router.message(MarketingLinkCreate.code)
async def marketing_create_code(
    message: Message,
    state: FSMContext,
    session: AsyncSession,
    settings: Settings,
    bot: Bot | None = None,
):
    if await deny(message, settings):
        return
    data = await state.get_data()
    campaign_name = data["campaign_name"]
    suggested_code = data.get("suggested_code") or await MarketingService(
        session
    ).generate_unique_code(campaign_name)
    try:
        item = await MarketingService(session).create_link(
            campaign_name, code=message.text or ""
        )
    except ValueError as exc:
        await answer_with_buttons(
            message,
            str(exc),
            reply_markup=marketing_code_keyboard(suggested_code),
        )
        return
    await state.clear()
    await show_marketing_card(
        message,
        session,
        item.id,
        settings,
        bot or getattr(message, "bot", None),
        0,
    )


@router.callback_query(F.data.startswith("marketing:open:"))
async def marketing_open(
    callback: CallbackQuery,
    state: FSMContext,
    session: AsyncSession,
    settings: Settings,
    bot: Bot | None = None,
):
    if await deny(callback, settings):
        return
    await state.clear()
    _, _, link_id, page = callback.data.split(":")
    found = await show_marketing_card(
        callback.message,
        session,
        int(link_id),
        settings,
        bot or getattr(callback, "bot", None),
        int(page),
    )
    if not found:
        await callback.answer("Ссылка не найдена", show_alert=True)
        return
    await callback.answer()


@router.callback_query(F.data.startswith("marketing:edit_name:"))
async def marketing_edit_name_start(
    callback: CallbackQuery, state: FSMContext, settings: Settings
):
    if await deny(callback, settings):
        return
    _, _, link_id, page = callback.data.split(":")
    await state.clear()
    await state.update_data(marketing_link_id=int(link_id), list_page=int(page))
    await state.set_state(MarketingLinkEdit.name)
    await callback.answer()
    await answer_with_buttons(
        callback.message,
        "Введите новое название рекламной кампании:",
        reply_markup=mailing_input_back(f"marketing:open:{link_id}:{page}"),
    )


@router.message(MarketingLinkEdit.name)
async def marketing_edit_name_save(
    message: Message,
    state: FSMContext,
    session: AsyncSession,
    settings: Settings,
    bot: Bot | None = None,
):
    if await deny(message, settings):
        return
    data = await state.get_data()
    link_id = data["marketing_link_id"]
    page = data.get("list_page", 0)
    try:
        await MarketingService(session).rename_link(link_id, message.text or "")
    except ValueError as exc:
        await answer_with_buttons(
            message,
            str(exc),
            reply_markup=mailing_input_back(f"marketing:open:{link_id}:{page}"),
        )
        return
    await state.clear()
    await show_marketing_card(
        message,
        session,
        link_id,
        settings,
        bot or getattr(message, "bot", None),
        page,
    )


@router.callback_query(F.data.startswith("marketing:delete_prompt:"))
async def marketing_delete_prompt(
    callback: CallbackQuery, session: AsyncSession, settings: Settings
):
    if await deny(callback, settings):
        return
    _, _, link_id, page = callback.data.split(":")
    summary = await MarketingService(session).get_card(int(link_id))
    if summary is None:
        await callback.answer("Ссылка не найдена", show_alert=True)
        return
    await callback.answer()
    await answer_with_buttons(
        callback.message,
        f"Удалить рекламную ссылку «{escape(summary.link.name)}» (<code>{escape(summary.link.code)}</code>)?\n\n"
        "Новые переходы по ней перестанут учитываться. Уже зарегистрированные пользователи останутся в базе без привязки к кампании.",
        reply_markup=marketing_card_keyboard(
            summary.link.id, int(page), confirm_delete=True
        ),
        parse_mode="HTML",
    )


@router.callback_query(F.data.startswith("marketing:delete_confirm:"))
async def marketing_delete_confirm(
    callback: CallbackQuery, session: AsyncSession, settings: Settings
):
    if await deny(callback, settings):
        return
    _, _, link_id, page = callback.data.split(":")
    deleted = await MarketingService(session).delete_link(int(link_id))
    await callback.answer("Ссылка удалена" if deleted else "Ссылка уже удалена")
    await show_marketing_overview(callback.message, session, int(page), settings)


async def show_visit_reminder(
    message: Message,
    state: FSMContext,
    service: VisitReminderService,
    settings: Settings,
):
    await state.clear()
    reminder = await service.get()
    status = "Отправка включена" if reminder.enabled else "Отправка отключена"
    await answer_with_buttons(
        message,
        f"🔔 Напоминания о визите\n\n"
        f"{status}.\n"
        f"Время отправки: {reminder.send_time:%H:%M} ({settings.timezone}).\n\n"
        f"Отправляется гостю 1 раз, если он не был {reminder.inactivity_days} дн. "
        "(повторно — только после нового визита).",
        reply_markup=visit_reminder_keyboard(
            reminder.enabled,
            bool(reminder.template.image_file_id),
            reminder.inactivity_days,
        ),
    )


async def visit_reminder_callback_message(
    callback: CallbackQuery, settings: Settings
) -> Message | None:
    if await deny(callback, settings):
        return None
    if isinstance(callback.message, Message):
        return callback.message
    await callback.answer(
        "Откройте раздел «Напоминания о визите» заново.", show_alert=True
    )
    return None


@router.callback_query(F.data == "visit_reminder:open")
async def visit_reminder_open(
    callback: CallbackQuery,
    state: FSMContext,
    session: AsyncSession,
    settings: Settings,
):
    message = await visit_reminder_callback_message(callback, settings)
    if message is None:
        return
    await callback.answer()
    await show_visit_reminder(message, state, VisitReminderService(session), settings)


@router.callback_query(F.data == "visit_reminder:preview")
async def visit_reminder_preview(
    callback: CallbackQuery, session: AsyncSession, bot: Bot, settings: Settings
):
    if await deny(callback, settings):
        return
    sender = callback.from_user
    guest = await UserRepository(session).by_telegram_id(sender.id)
    first_name = guest.first_name if guest is not None else sender.first_name
    reminder = await VisitReminderService(session).get()
    await callback.answer()
    await send_mailing(
        bot,
        settings,
        sender.id,
        reminder.for_recipient(first_name),
    )


@router.callback_query(
    F.data.in_(
        {
            "visit_reminder:enable",
            "visit_reminder:disable",
            "visit_reminder:remove_photo",
        }
    )
)
async def visit_reminder_action(
    callback: CallbackQuery,
    state: FSMContext,
    session: AsyncSession,
    settings: Settings,
    refresh_visit_reminder_schedule: Callable[[], Awaitable[None]],
):
    message = await visit_reminder_callback_message(callback, settings)
    if message is None:
        return
    service = VisitReminderService(session)
    if callback.data == "visit_reminder:remove_photo":
        await service.set_image(None)
    else:
        await service.set_enabled(callback.data == "visit_reminder:enable")
        await refresh_visit_reminder_schedule()
    await callback.answer()
    await show_visit_reminder(message, state, service, settings)


@router.callback_query(
    F.data.in_(
        {
            "visit_reminder:edit_text",
            "visit_reminder:edit_image",
            "visit_reminder:edit_time",
            "visit_reminder:edit_days",
        }
    )
)
async def visit_reminder_edit(
    callback: CallbackQuery, state: FSMContext, settings: Settings
):
    message = await visit_reminder_callback_message(callback, settings)
    if message is None:
        return
    await state.clear()
    if callback.data == "visit_reminder:edit_text":
        edit_state = VisitReminderEdit.text
        prompt = (
            "Отправьте новый текст напоминания. "
            f"Вместо {NAME_PLACEHOLDER} бот подставит имя гостя."
        )
    elif callback.data == "visit_reminder:edit_image":
        edit_state = VisitReminderEdit.image
        prompt = BIRTHDAY_PHOTO_PROMPT
    elif callback.data == "visit_reminder:edit_days":
        edit_state = VisitReminderEdit.inactivity_days
        prompt = VISIT_REMINDER_DAYS_PROMPT
    else:
        edit_state = VisitReminderEdit.send_time
        prompt = f"{BIRTHDAY_TIME_PROMPT}\nЧасовой пояс — {settings.timezone}."
    await state.set_state(edit_state)
    await callback.answer()
    await answer_with_buttons(
        message, prompt, reply_markup=mailing_input_back("visit_reminder:open")
    )


@router.message(VisitReminderEdit.text)
async def visit_reminder_save_text(
    message: Message, state: FSMContext, session: AsyncSession, settings: Settings
):
    if await deny(message, settings):
        return
    service = VisitReminderService(session)
    try:
        await service.set_text(message.text or "", message.entities)
    except ValueError as exc:
        await message.answer(str(exc))
        return
    await show_visit_reminder(message, state, service, settings)


@router.message(VisitReminderEdit.image)
async def visit_reminder_save_image(
    message: Message, state: FSMContext, session: AsyncSession, settings: Settings
):
    if await deny(message, settings):
        return
    if not message.photo:
        await message.answer(BIRTHDAY_PHOTO_PROMPT)
        return
    service = VisitReminderService(session)
    try:
        await service.set_image(message.photo[-1].file_id)
    except ValueError as exc:
        await message.answer(str(exc))
        return
    await show_visit_reminder(message, state, service, settings)


@router.message(VisitReminderEdit.inactivity_days)
async def visit_reminder_save_days(
    message: Message, state: FSMContext, session: AsyncSession, settings: Settings
):
    if await deny(message, settings):
        return
    raw = (message.text or "").strip()
    if not raw.isdigit():
        await message.answer(VISIT_REMINDER_DAYS_PROMPT)
        return
    service = VisitReminderService(session)
    try:
        await service.set_inactivity_days(int(raw))
    except ValueError as exc:
        await message.answer(str(exc))
        return
    await show_visit_reminder(message, state, service, settings)


@router.message(VisitReminderEdit.send_time)
async def visit_reminder_save_time(
    message: Message,
    state: FSMContext,
    session: AsyncSession,
    settings: Settings,
    refresh_visit_reminder_schedule: Callable[[], Awaitable[None]],
):
    if await deny(message, settings):
        return
    value = (message.text or "").strip()
    if not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", value):
        await message.answer(BIRTHDAY_TIME_PROMPT)
        return
    service = VisitReminderService(session)
    await service.set_send_time(time.fromisoformat(value))
    await refresh_visit_reminder_schedule()
    await show_visit_reminder(message, state, service, settings)
