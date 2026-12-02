from aiogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
    WebAppInfo,
)


def restaurant_button_name(name: str) -> str:
    normalized = name.strip().casefold()
    if "бистро" in normalized and "рыба и гады" in normalized:
        return "Бистро «Рыба и Гады»"
    if normalized == "рыба и гады":
        return "Ресторан «Рыба и Гады»"
    return name


def phone_keyboard():
    rows = [[KeyboardButton(text="📱 Поделиться номером", request_contact=True)]]
    return ReplyKeyboardMarkup(
        keyboard=rows,
        resize_keyboard=True,
        one_time_keyboard=True,
    )


def registration_web_app_keyboard(url: str):
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="📝 Заполнить анкету", web_app=WebAppInfo(url=url))]
        ],
        resize_keyboard=True,
        one_time_keyboard=True,
    )


def main_menu(is_admin: bool = False, delivery_url: str | None = None):
    rows = [
        [
            InlineKeyboardButton(text="🔲 Мой QR-код", callback_data="menu:qr"),
            InlineKeyboardButton(
                text="👤 Личный кабинет", callback_data="menu:profile"
            ),
        ],
        [
            InlineKeyboardButton(
                text="🍽 Забронировать стол", callback_data="menu:booking"
            ),
            InlineKeyboardButton(
                text="🛵 Заказать доставку",
                **(
                    {"url": delivery_url}
                    if delivery_url
                    else {"callback_data": "menu:delivery"}
                ),
            ),
        ],
        [
            InlineKeyboardButton(
                text="⭐ Оставить отзыв", callback_data="menu:reviews"
            ),
            InlineKeyboardButton(
                text="📞 Связаться с рестораном", callback_data="menu:contact"
            ),
        ],
    ]
    if is_admin:
        rows.append(
            [InlineKeyboardButton(text="⚙️ Админ-панель", callback_data="menu:admin")]
        )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def profile_keyboard():
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="🔳 Показать QR", callback_data="profile:qr"),
                InlineKeyboardButton(
                    text="🧾 История покупок", callback_data="purchases:0"
                ),
            ],
            [
                InlineKeyboardButton(
                    text="📜 Условия программы", callback_data="profile:terms"
                )
            ],
            [InlineKeyboardButton(text="⬅️ Назад", callback_data="profile:main")],
        ]
    )


def restaurant_keyboard(
    restaurants, action: str, urls_by_id: dict[int, str | None] | None = None
):
    urls_by_id = urls_by_id or {}
    rows = [
        [
            InlineKeyboardButton(
                text=restaurant_button_name(r.name),
                **(
                    {"url": urls_by_id[r.id]}
                    if urls_by_id.get(r.id)
                    else {"callback_data": f"restaurant:{action}:{r.id}"}
                ),
            )
        ]
        for r in restaurants
    ]
    rows.append([InlineKeyboardButton(text="⬅️ Назад", callback_data="nav:main")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def action_keyboard(
    label: str, url: str | None, action: str, back_callback: str | None = None
):
    rows = []
    if url:
        rows.append([InlineKeyboardButton(text=label, url=url)])
    rows.append(
        [
            InlineKeyboardButton(
                text="⬅️ Назад",
                callback_data=back_callback or f"restaurants:{action}",
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def back_keyboard(callback_data: str):
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="⬅️ Назад", callback_data=callback_data)]
        ]
    )


def document_edit_keyboard(key: str):
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="🗑 Очистить", callback_data=f"legal_document:clear:{key}"
                )
            ],
            [InlineKeyboardButton(text="⬅️ Назад", callback_data="admin:legal")],
        ]
    )


def restaurant_link_edit_keyboard(field: str, item_id: int):
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="🗑 Очистить",
                    callback_data=f"restaurant_link:clear:{field}:{item_id}",
                )
            ],
            [
                InlineKeyboardButton(
                    text="⬅️ Назад", callback_data=f"admin:restaurant:{item_id}"
                )
            ],
        ]
    )


def mailing_input_back(callback_data: str):
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="⬅️ Назад", callback_data=callback_data)]
        ]
    )


def mailing_image_keyboard():
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="❌ Без фото", callback_data="mail:without_photo"
                )
            ],
            [InlineKeyboardButton(text="⬅️ Назад", callback_data="mail:create_back")],
        ]
    )


def purchases_keyboard(page: int, has_next: bool):
    row = []
    if page:
        row.append(
            InlineKeyboardButton(
                text="◀️ Предыдущая", callback_data=f"purchases:{page - 1}"
            )
        )
    if has_next:
        row.append(
            InlineKeyboardButton(
                text="Следующая ▶️", callback_data=f"purchases:{page + 1}"
            )
        )
    rows = [row] if row else []
    rows.append([InlineKeyboardButton(text="⬅️ Назад", callback_data="purchases:back")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def admin_menu():
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="➕ Создать рассылку", callback_data="admin:create"
                )
            ],
            [InlineKeyboardButton(text="📨 Рассылки", callback_data="admin:list")],
            [
                InlineKeyboardButton(
                    text="📈 Маркетинг", callback_data="admin:marketing"
                )
            ],
            [
                InlineKeyboardButton(
                    text="👥 Количество пользователей",
                    callback_data="admin:user_count",
                )
            ],
            [
                InlineKeyboardButton(
                    text="🏪 Рестораны и ссылки", callback_data="admin:restaurants"
                )
            ],
            [
                InlineKeyboardButton(
                    text="📄 Политика и правила", callback_data="admin:legal"
                )
            ],
            [InlineKeyboardButton(text="⬅️ Назад", callback_data="nav:main")],
        ]
    )


def birthday_greeting_keyboard(enabled: bool, has_image: bool):
    rows = [
        [InlineKeyboardButton(text="👁 Предпросмотр", callback_data="birthday:preview")],
        [
            InlineKeyboardButton(text="✏️ Текст", callback_data="birthday:edit_text"),
            InlineKeyboardButton(
                text="🖼 Изображение", callback_data="birthday:edit_image"
            ),
        ],
        [InlineKeyboardButton(text="🕒 Время", callback_data="birthday:edit_time")],
    ]
    if has_image:
        rows.append(
            [
                InlineKeyboardButton(
                    text="🗑 Убрать фото", callback_data="birthday:remove_photo"
                )
            ]
        )
    rows.extend(
        [
            [
                InlineKeyboardButton(
                    text="⏸ Отключить" if enabled else "▶️ Включить",
                    callback_data="birthday:disable" if enabled else "birthday:enable",
                )
            ],
            [InlineKeyboardButton(text="⬅️ Назад", callback_data="admin:list")],
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def admin_legal_links_keyboard():
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="🔒 Политика обработки данных",
                    callback_data="legal_document:privacy_policy",
                )
            ],
            [
                InlineKeyboardButton(
                    text="📜 Правила программы лояльности",
                    callback_data="legal_document:loyalty_rules",
                )
            ],
            [InlineKeyboardButton(text="⬅️ Назад", callback_data="admin:back")],
        ]
    )


def admin_restaurants_keyboard(items):
    rows = [
        [
            InlineKeyboardButton(
                text=restaurant_button_name(item.name)[:52],
                callback_data=f"admin:restaurant:{item.id}",
            )
        ]
        for item in items
    ]
    rows.append([InlineKeyboardButton(text="⬅️ Назад", callback_data="admin:back")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def admin_restaurant_links_keyboard(item_id: int, *, allow_delivery: bool = True):
    rows = [
        [
            InlineKeyboardButton(
                text="🍽 Бронирование (резерв)",
                callback_data=f"restaurant_link:booking_url:{item_id}",
            )
        ],
    ]
    if allow_delivery:
        rows.append(
            [
                InlineKeyboardButton(
                    text="🛵 Доставка",
                    callback_data=f"restaurant_link:delivery_url:{item_id}",
                )
            ]
        )
    rows.extend(
        [
            [
                InlineKeyboardButton(
                    text="⭐ Отзывы / Яндекс Карты",
                    callback_data=f"restaurant_link:reviews_url:{item_id}",
                )
            ],
            [
                InlineKeyboardButton(
                    text="📞 Телефон",
                    callback_data=f"restaurant_link:contact_phone:{item_id}",
                )
            ],
            [
                InlineKeyboardButton(
                    text="⬅️ К ресторанам", callback_data="admin:restaurants"
                )
            ],
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def mailing_list_keyboard(items, page: int, has_next: bool, archived: bool = False):
    open_action = "archived" if archived else "open"
    list_action = "mail:archive_list" if archived else "admin:list"
    rows = [
        [
            InlineKeyboardButton(
                text=f"📨 {item.name[:52]}",
                callback_data=f"mail:{open_action}:{item.id}:{page}",
            )
        ]
        for item in items
    ]
    pagination = []
    if page > 0:
        pagination.append(
            InlineKeyboardButton(
                text="◀️ Предыдущая", callback_data=f"{list_action}:{page - 1}"
            )
        )
    if has_next:
        pagination.append(
            InlineKeyboardButton(
                text="Следующая ▶️", callback_data=f"{list_action}:{page + 1}"
            )
        )
    if pagination:
        rows.append(pagination)
    if not archived:
        rows.append(
            [
                InlineKeyboardButton(
                    text="🎂 День рождения", callback_data="birthday:open"
                ),
                InlineKeyboardButton(
                    text="🔔 Напоминания", callback_data="visit_reminder:open"
                ),
            ]
        )
        rows.append(
            [InlineKeyboardButton(text="🗃 Архив", callback_data="mail:archive_list:0")]
        )
    rows.append([InlineKeyboardButton(text="⬅️ Назад", callback_data="admin:back")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def mailing_actions(
    item_id: int,
    status: str,
    list_page: int = 0,
    latest_run_id: int = 0,
    archived: bool = False,
):
    rows = [
        [
            InlineKeyboardButton(
                text="👁 Показать текст",
                callback_data=f"mail:preview:{item_id}:{list_page}",
            )
        ]
    ]
    if status != "sending" and not archived:
        rows += [
            [
                InlineKeyboardButton(
                    text="✏️ Название",
                    callback_data=f"mail:edit_name:{item_id}:{list_page}",
                ),
                InlineKeyboardButton(
                    text="✏️ Текст",
                    callback_data=f"mail:edit_text:{item_id}:{list_page}",
                ),
            ],
            [
                InlineKeyboardButton(
                    text="🖼 Изображение",
                    callback_data=f"mail:edit_image:{item_id}:{list_page}",
                )
            ],
            [
                InlineKeyboardButton(
                    text="🚀 Отправить сейчас",
                    callback_data=f"mail:send:{item_id}:{latest_run_id}",
                ),
                InlineKeyboardButton(
                    text="🕒 Запланировать",
                    callback_data=f"mail:schedule:{item_id}:{list_page}",
                ),
            ],
        ]
    if status == "scheduled" and not archived:
        rows.append(
            [
                InlineKeyboardButton(
                    text="⛔ Отменить", callback_data=f"mail:cancel:{item_id}"
                )
            ]
        )
    rows.append(
        [
            InlineKeyboardButton(
                text="📜 История отправок",
                callback_data=f"mail:history:{item_id}:0:{list_page}:{int(archived)}",
            )
        ]
    )
    if status != "sending" and not archived:
        rows.append(
            [
                InlineKeyboardButton(
                    text="🗃 В архив",
                    callback_data=f"mail:archive:{item_id}:{list_page}",
                )
            ]
        )
    if archived:
        rows.append(
            [
                InlineKeyboardButton(
                    text="🗑 Удалить навсегда",
                    callback_data=f"mail:purge_prompt:{item_id}:{list_page}",
                )
            ]
        )
    rows.append(
        [
            InlineKeyboardButton(
                text="⬅️ К списку",
                callback_data=f"mail:archive_list:{list_page}"
                if archived
                else f"admin:list_back:{list_page}",
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows) if rows else None


def mailing_purge_keyboard(item_id: int, list_page: int):
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="🗑 Да, удалить навсегда",
                    callback_data=f"mail:purge_confirm:{item_id}:{list_page}",
                )
            ],
            [
                InlineKeyboardButton(
                    text="Отмена", callback_data=f"mail:archived:{item_id}:{list_page}"
                )
            ],
        ]
    )


def mailing_history_keyboard(
    item_id, runs, page, has_next, list_page, archived, timezone
):
    rows = []
    for run in runs:
        date = run.started_at
        if date.tzinfo is None:
            from datetime import timezone as dt_timezone

            date = date.replace(tzinfo=dt_timezone.utc)
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"#{run.id} · {date.astimezone(timezone):%d.%m.%Y %H:%M} · {run.sent_count}/{run.total_count}",
                    callback_data=f"mail:run:{run.id}:{page}:{list_page}:{int(archived)}",
                )
            ]
        )
    pagination = []
    for target, label in ((page - 1, "◀️ Предыдущая"), (page + 1, "Следующая ▶️")):
        if (target < page and page > 0) or (target > page and has_next):
            pagination.append(
                InlineKeyboardButton(
                    text=label,
                    callback_data=f"mail:history:{item_id}:{target}:{list_page}:{int(archived)}",
                )
            )
    if pagination:
        rows.append(pagination)
    action = "archived" if archived else "open"
    rows.append(
        [
            InlineKeyboardButton(
                text="⬅️ К рассылке",
                callback_data=f"mail:{action}:{item_id}:{list_page}",
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def mailing_run_keyboard(
    run, history_page, list_page, archived, can_delete, confirm=False
):
    context = f"{run.id}:{history_page}:{list_page}:{int(archived)}"
    rows = []
    if confirm:
        rows.append(
            [
                InlineKeyboardButton(
                    text="✅ Подтвердить удаление",
                    callback_data=f"mail:confirm:{context}",
                )
            ]
        )
        rows.append(
            [InlineKeyboardButton(text="Отмена", callback_data=f"mail:run:{context}")]
        )
    else:
        if can_delete:
            rows.append(
                [
                    InlineKeyboardButton(
                        text="🗑 Удалить сообщения у всех",
                        callback_data=f"mail:remove:{context}",
                    )
                ]
            )
        rows.append(
            [
                InlineKeyboardButton(
                    text="🔄 Обновить статус", callback_data=f"mail:run:{context}"
                )
            ]
        )
        rows.append(
            [
                InlineKeyboardButton(
                    text="⬅️ Назад",
                    callback_data=f"mail:history:{run.mailing_id}:{history_page}:{list_page}:{int(archived)}",
                )
            ]
        )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def marketing_overview_keyboard(
    items, page: int, has_next: bool, *, web_app_url: str | None = None
):
    rows = []
    if web_app_url:
        rows.append(
            [
                InlineKeyboardButton(
                    text="📊 График и аналитика",
                    web_app=WebAppInfo(url=web_app_url),
                )
            ]
        )
    rows.append(
        [
            InlineKeyboardButton(
                text="➕ Создать ссылку", callback_data="marketing:create"
            )
        ]
    )
    for item in items:
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"🔗 {item.link.name[:34]} · {item.stats.unique_visitors}/{item.stats.registered_users}",
                    callback_data=f"marketing:open:{item.link.id}:{page}",
                )
            ]
        )
    pagination = []
    if page > 0:
        pagination.append(
            InlineKeyboardButton(
                text="◀️ Предыдущая", callback_data=f"marketing:page:{page - 1}"
            )
        )
    if has_next:
        pagination.append(
            InlineKeyboardButton(
                text="Следующая ▶️", callback_data=f"marketing:page:{page + 1}"
            )
        )
    if pagination:
        rows.append(pagination)
    rows.append(
        [
            InlineKeyboardButton(
                text="🔄 Обновить", callback_data=f"marketing:page:{page}"
            )
        ]
    )
    rows.append([InlineKeyboardButton(text="⬅️ Назад", callback_data="admin:back")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def marketing_code_keyboard(suggested_code: str):
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=f"✨ Сгенерировать: {suggested_code[:28]}",
                    callback_data="marketing:auto_code",
                )
            ],
            [InlineKeyboardButton(text="⬅️ Назад", callback_data="marketing:cancel")],
        ]
    )


def marketing_card_keyboard(
    link_id: int,
    page: int = 0,
    *,
    confirm_delete: bool = False,
    web_app_url: str | None = None,
):
    if confirm_delete:
        return InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text="🗑 Да, удалить",
                        callback_data=f"marketing:delete_confirm:{link_id}:{page}",
                    )
                ],
                [
                    InlineKeyboardButton(
                        text="Отмена", callback_data=f"marketing:open:{link_id}:{page}"
                    )
                ],
            ]
        )
    rows = []
    if web_app_url:
        rows.append(
            [
                InlineKeyboardButton(
                    text="📊 График кампании",
                    web_app=WebAppInfo(url=f"{web_app_url}?link_id={link_id}"),
                )
            ]
        )
    rows.extend(
        [
            [
                InlineKeyboardButton(
                    text="✏️ Изменить название",
                    callback_data=f"marketing:edit_name:{link_id}:{page}",
                ),
                InlineKeyboardButton(
                    text="🗑 Удалить",
                    callback_data=f"marketing:delete_prompt:{link_id}:{page}",
                ),
            ],
            [
                InlineKeyboardButton(
                    text="🔄 Обновить", callback_data=f"marketing:open:{link_id}:{page}"
                )
            ],
            [
                InlineKeyboardButton(
                    text="⬅️ К кампаниям", callback_data=f"marketing:page:{page}"
                )
            ],
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def visit_reminder_keyboard(
    enabled: bool,
    has_image: bool,
    inactivity_days: int,
):
    rows = [
        [
            InlineKeyboardButton(
                text="👁 Предпросмотр", callback_data="visit_reminder:preview"
            )
        ],
        [
            InlineKeyboardButton(
                text="✏️ Текст", callback_data="visit_reminder:edit_text"
            ),
            InlineKeyboardButton(
                text="🖼 Изображение", callback_data="visit_reminder:edit_image"
            ),
        ],
        [
            InlineKeyboardButton(
                text=f"📅 Дней: {inactivity_days}",
                callback_data="visit_reminder:edit_days",
            ),
            InlineKeyboardButton(
                text="🕒 Время", callback_data="visit_reminder:edit_time"
            ),
        ],
    ]
    if has_image:
        rows.append(
            [
                InlineKeyboardButton(
                    text="🗑 Убрать фото", callback_data="visit_reminder:remove_photo"
                )
            ]
        )
    rows.extend(
        [
            [
                InlineKeyboardButton(
                    text="⏸ Отключить" if enabled else "▶️ Включить",
                    callback_data=(
                        "visit_reminder:disable" if enabled else "visit_reminder:enable"
                    ),
                )
            ],
            [InlineKeyboardButton(text="⬅️ Назад", callback_data="admin:list")],
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)
