import asyncio
import json
import logging
import os
from typing import Dict, Optional

from maxapi import Bot, Dispatcher, F
from maxapi.enums.intent import Intent
from maxapi.types import (
    Attachment,
    BotStarted,
    ButtonsPayload,
    CallbackButton,
    Command,
    MessageCallback,
    MessageCreated,
)

# ==========================================
# Настройки и тарифы
# ==========================================
# Вставьте сюда токен из личного кабинета MAX для бизнеса (в кавычках)
# Или задайте переменную окружения MAX_BOT_TOKEN на хостинге
BOT_TOKEN = os.getenv("MAX_BOT_TOKEN", "f9LHodD0cOL4_2TG6bxqlxlyN9039mD29VF3L-8moRaJkYJ0RIJfqLielMeYIMClTO0F17zCwg87w1Hd4C7u")

ORDER_RATE = 35.0                 # Оплата за 1 заказ (одинаково для всех)
MON_SUN_BONUS_PER_HOUR = 15.0     # Доплата за час в Пн и Вс
LONG_SHIFT_HOURS = 10.0           # Порог длинной смены (в часах)

ROLES = {
    "bike": {
        "name": "🚲 Велокурьер",
        "short": "Вело",
        "hourly_rate": 100.0,
        "long_bonus": 40.0,
    },
    "ebike": {
        "name": "⚡️ Электровелокурьер",
        "short": "Электровело",
        "hourly_rate": 120.0,
        "long_bonus": 60.0,
    },
}

DATA_FILE = "week_data.json"

WEEKDAYS_SHORT = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"]
WEEKDAYS_FULL = [
    "Понедельник",
    "Вторник",
    "Среда",
    "Четверг",
    "Пятница",
    "Суббота",
    "Воскресенье",
]

logging.basicConfig(level=logging.INFO)
bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()

# Состояние ожидания ввода: {user_id: weekday_index (0..6)}
awaiting_day: Dict[int, int] = {}
# Временный выбор роли при настройке: {user_id: "bike" | "ebike"}
pending_role: Dict[int, str] = {}


# ==========================================
# Хранение данных пользователя (JSON)
# ==========================================
def load_all_data() -> dict:
    if not os.path.exists(DATA_FILE):
        return {}
    try:
        with open(DATA_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_all_data(data: dict) -> None:
    with open(DATA_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def _normalize_user_entry(entry: dict) -> dict:
    if "days" in entry or "settings" in entry:
        return {
            "settings": entry.get("settings"),
            "days": entry.get("days", {}),
        }
    # Совместимость со старым форматом файла, где дни лежали в корне
    return {"settings": None, "days": entry}


def get_user_settings(user_id: int) -> Optional[dict]:
    data = load_all_data()
    raw = data.get(str(user_id))
    if not raw:
        return None
    return _normalize_user_entry(raw).get("settings")


def save_user_settings(user_id: int, role: str, use_long_bonus: bool) -> None:
    data = load_all_data()
    uid = str(user_id)
    entry = _normalize_user_entry(data.get(uid, {}))
    entry["settings"] = {
        "role": role,
        "use_long_bonus": bool(use_long_bonus),
    }
    data[uid] = entry
    save_all_data(data)


def get_user_week(user_id: int) -> dict:
    data = load_all_data()
    raw = data.get(str(user_id))
    if not raw:
        return {}
    return _normalize_user_entry(raw).get("days", {})


def save_user_day(user_id: int, weekday: int, shift_info: dict) -> None:
    data = load_all_data()
    uid = str(user_id)
    entry = _normalize_user_entry(data.get(uid, {}))
    entry["days"][str(weekday)] = shift_info
    data[uid] = entry
    save_all_data(data)


def delete_user_day(user_id: int, weekday: int) -> None:
    data = load_all_data()
    uid = str(user_id)
    if uid not in data:
        return
    entry = _normalize_user_entry(data[uid])
    if str(weekday) in entry["days"]:
        del entry["days"][str(weekday)]
        data[uid] = entry
        save_all_data(data)


def clear_user_week(user_id: int) -> None:
    data = load_all_data()
    uid = str(user_id)
    if uid not in data:
        return
    entry = _normalize_user_entry(data[uid])
    entry["days"] = {}
    data[uid] = entry
    save_all_data(data)


# ==========================================
# Расчёт и форматирование
# ==========================================
def calculate_shift(
    hours: float,
    orders: int,
    weekday: int,
    settings: dict,
    weather_bonus: float = 0.0,
) -> dict:
    role_key = settings["role"]
    use_long_bonus = settings["use_long_bonus"]
    role = ROLES[role_key]

    is_mon_or_sun = weekday in (0, 6)
    is_long_shift = use_long_bonus and (hours >= LONG_SHIFT_HOURS)

    base_hourly = role["hourly_rate"]
    day_bonus = MON_SUN_BONUS_PER_HOUR if is_mon_or_sun else 0.0
    long_bonus = role["long_bonus"] if is_long_shift else 0.0
    hourly_rate = base_hourly + day_bonus + long_bonus

    hours_pay = round(hours * hourly_rate, 2)
    orders_pay = round(orders * ORDER_RATE, 2)
    base_pay = round(hours_pay + orders_pay, 2)
    total_pay = round(base_pay + weather_bonus, 2)

    return {
        "weekday": weekday,
        "hours": hours,
        "orders": orders,
        "role": role_key,
        "base_hourly": base_hourly,
        "day_bonus": day_bonus,
        "long_bonus": long_bonus,
        "hourly_rate": hourly_rate,
        "hours_pay": hours_pay,
        "orders_pay": orders_pay,
        "base_pay": base_pay,
        "weather_bonus": round(weather_bonus, 2),
        "total_pay": total_pay,
    }


def format_rub(amount: float) -> str:
    if float(amount).is_integer():
        return f"{int(amount):,} ₽".replace(",", " ")
    return f"{amount:,.2f} ₽".replace(",", " ")


def format_hours(hours: float) -> str:
    if float(hours).is_integer():
        return str(int(hours))
    return f"{hours:g}"


def parse_number(token: str) -> Optional[float]:
    try:
        return float(token.replace(",", "."))
    except ValueError:
        return None


def parse_shift_numbers(text: str) -> Optional[tuple[float, int, float]]:
    """
    Разбирает ввод вида:
      '10 25'     -> 10 часов, 25 заказов, 0 погода
      '10 25 400' -> 10 часов, 25 заказов, 400 ₽ погода
    """
    parts = text.strip().split()
    if len(parts) not in (2, 3):
        return None

    hours = parse_number(parts[0])
    orders_num = parse_number(parts[1])
    if hours is None or orders_num is None or not orders_num.is_integer():
        return None
    if hours <= 0 or hours > 24 or orders_num < 0:
        return None

    weather_bonus = 0.0
    if len(parts) == 3:
        w = parse_number(parts[2])
        if w is None or w < 0:
            return None
        weather_bonus = w

    return hours, int(orders_num), weather_bonus


# ==========================================
# Клавиатуры (кнопки)
# ==========================================
def build_role_keyboard() -> Attachment:
    buttons = ButtonsPayload(
        buttons=[
            [
                CallbackButton(
                    text="🚲 Велокурьер (100 ₽/ч)",
                    payload="role:bike",
                    intent=Intent.DEFAULT,
                )
            ],
            [
                CallbackButton(
                    text="⚡️ Электровелокурьер (120 ₽/ч)",
                    payload="role:ebike",
                    intent=Intent.DEFAULT,
                )
            ],
        ]
    )
    return Attachment(type="inline_keyboard", payload=buttons)


def build_long_bonus_keyboard(role_key: str) -> Attachment:
    bonus = int(ROLES[role_key]["long_bonus"])
    buttons = ButtonsPayload(
        buttons=[
            [
                CallbackButton(
                    text=f"✅ Да, учитывать (+{bonus} ₽/ч)",
                    payload="long_bonus:yes",
                    intent=Intent.POSITIVE,
                )
            ],
            [
                CallbackButton(
                    text="❌ Нет, без акции",
                    payload="long_bonus:no",
                    intent=Intent.NEGATIVE,
                )
            ],
            [
                CallbackButton(
                    text="🔙 Назад к выбору роли",
                    payload="change_role",
                    intent=Intent.DEFAULT,
                )
            ],
        ]
    )
    return Attachment(type="inline_keyboard", payload=buttons)


def build_main_menu(user_id: int) -> Attachment:
    week = get_user_week(user_id)

    def day_btn(idx: int) -> CallbackButton:
        filled = str(idx) in week
        prefix = "✅ " if filled else "➕ "
        intent = Intent.POSITIVE if filled else Intent.DEFAULT
        return CallbackButton(
            text=f"{prefix}{WEEKDAYS_SHORT[idx]}",
            payload=f"day:{idx}",
            intent=intent,
        )

    buttons = ButtonsPayload(
        buttons=[
            [day_btn(0), day_btn(1), day_btn(2), day_btn(3)],
            [day_btn(4), day_btn(5), day_btn(6)],
            [
                CallbackButton(
                    text="📊 Посчитать итог недели",
                    payload="week_summary",
                    intent=Intent.POSITIVE,
                )
            ],
            [
                CallbackButton(
                    text="⚙️ Сменить тариф",
                    payload="change_role",
                    intent=Intent.DEFAULT,
                ),
                CallbackButton(
                    text="🗑 Очистить неделю",
                    payload="week_clear_ask",
                    intent=Intent.NEGATIVE,
                ),
            ],
        ]
    )
    return Attachment(type="inline_keyboard", payload=buttons)


def build_day_input_keyboard(weekday: int, has_saved: bool) -> Attachment:
    row = []
    if has_saved:
        row.append(
            CallbackButton(
                text=f"❌ Удалить {WEEKDAYS_SHORT[weekday]}",
                payload=f"day_delete:{weekday}",
                intent=Intent.NEGATIVE,
            )
        )
    row.append(
        CallbackButton(
            text="🔙 Назад в меню",
            payload="back_menu",
            intent=Intent.DEFAULT,
        )
    )
    return Attachment(type="inline_keyboard", payload=ButtonsPayload(buttons=[row]))


def build_summary_keyboard() -> Attachment:
    buttons = ButtonsPayload(
        buttons=[
            [
                CallbackButton(
                    text="🔙 К дням недели",
                    payload="back_menu",
                    intent=Intent.DEFAULT,
                ),
                CallbackButton(
                    text="🗑 Начать новую неделю",
                    payload="week_clear_ask",
                    intent=Intent.NEGATIVE,
                ),
            ]
        ]
    )
    return Attachment(type="inline_keyboard", payload=buttons)


def build_clear_confirm_keyboard() -> Attachment:
    buttons = ButtonsPayload(
        buttons=[
            [
                CallbackButton(
                    text="✅ Да, очистить",
                    payload="week_clear_confirm",
                    intent=Intent.NEGATIVE,
                ),
                CallbackButton(
                    text="Отмена",
                    payload="back_menu",
                    intent=Intent.DEFAULT,
                ),
            ]
        ]
    )
    return Attachment(type="inline_keyboard", payload=buttons)


# ==========================================
# Текстовые шаблоны
# ==========================================
def build_role_text() -> str:
    return (
        "🛵 Калькулятор зарплаты курьера Самоката\n\n"
        "Кем ты работаешь?\n"
        "• Велокурьер: 100 ₽/ч · 35 ₽/заказ · акция 10+ ч: +40 ₽/ч\n"
        "• Электровелокурьер: 120 ₽/ч · 35 ₽/заказ · акция 10+ ч: +60 ₽/ч"
    )


def build_long_bonus_text(role_key: str) -> str:
    role = ROLES[role_key]
    return (
        f"Выбрано: {role['name']}\n\n"
        f"Учитывать акцию за смены от {int(LONG_SHIFT_HOURS)} часов "
        f"(+{int(role['long_bonus'])} ₽/ч к каждому часу)?"
    )


def build_menu_text(user_id: int) -> str:
    settings = get_user_settings(user_id)
    role = ROLES[settings["role"]]
    bonus_text = (
        f"+{int(role['long_bonus'])} ₽/ч (от {int(LONG_SHIFT_HOURS)} ч)"
        if settings["use_long_bonus"]
        else "без акции 10+ ч"
    )

    week = get_user_week(user_id)
    filled_count = len(week)
    total_week = sum(item["total_pay"] for item in week.values())
    status = (
        f"Заполнено дней: {filled_count} из 7 | Накоплено: {format_rub(total_week)}"
        if filled_count > 0
        else "Неделя пока пустая — выбери день ниже."
    )

    return (
        "🛵 Калькулятор зарплаты курьера Самоката\n\n"
        f"Профиль: {role['name']}\n"
        f"Тарифы: {int(role['hourly_rate'])} ₽/ч · {int(ORDER_RATE)} ₽/заказ\n"
        f"Доплаты: +{int(MON_SUN_BONUS_PER_HOUR)} ₽/ч (Пн, Вс) · {bonus_text}\n\n"
        f"{status}"
    )


def build_shift_text(calc: dict) -> str:
    wd_full = WEEKDAYS_FULL[calc["weekday"]]
    bonuses = []
    if calc["day_bonus"] > 0:
        bonuses.append(f"+{int(calc['day_bonus'])} ₽/ч ({WEEKDAYS_SHORT[calc['weekday']]})")
    if calc["long_bonus"] > 0:
        bonuses.append(f"+{int(calc['long_bonus'])} ₽/ч (10+ ч)")
    bonus_note = f" ({', '.join(bonuses)})" if bonuses else ""

    lines = [
        f"✅ {wd_full} сохранён:",
        f"• Часы: {format_hours(calc['hours'])} ч × {int(calc['hourly_rate'])} ₽{bonus_note} = {format_rub(calc['hours_pay'])}",
        f"• Заказы: {calc['orders']} шт. × {int(ORDER_RATE)} ₽ = {format_rub(calc['orders_pay'])}",
    ]
    if calc["weather_bonus"] > 0:
        lines.append(f"• Погодная надбавка: {format_rub(calc['weather_bonus'])}")
    lines.append(f"💰 Итого за день: {format_rub(calc['total_pay'])}")
    return "\n".join(lines)


# ==========================================
# Обработчики MAX
# ==========================================
@dp.bot_started()
async def on_bot_started(event: BotStarted) -> None:
    user_id = event.user.user_id
    awaiting_day.pop(user_id, None)
    pending_role.pop(user_id, None)
    await bot.send_message(
        chat_id=event.chat_id,
        text=build_role_text(),
        attachments=[build_role_keyboard()],
    )


@dp.message_created(Command("start"))
async def on_start(event: MessageCreated) -> None:
    user_id = event.message.sender.user_id
    awaiting_day.pop(user_id, None)
    pending_role.pop(user_id, None)
    await bot.send_message(
        chat_id=event.message.recipient.chat_id,
        text=build_role_text(),
        attachments=[build_role_keyboard()],
    )


@dp.message_callback(F.callback.payload == "change_role")
async def on_change_role(event: MessageCallback) -> None:
    user_id = event.callback.user.user_id
    awaiting_day.pop(user_id, None)
    pending_role.pop(user_id, None)
    await event.answer(notification="Выбор тарифа")
    await event.message.edit(
        text=build_role_text(),
        attachments=[build_role_keyboard()],
    )


@dp.message_callback(F.callback.payload.startswith("role:"))
async def on_pick_role(event: MessageCallback) -> None:
    user_id = event.callback.user.user_id
    role_key = event.callback.payload.split(":", 1)[1]
    if role_key not in ROLES:
        await event.answer(notification="Неизвестная роль")
        return

    pending_role[user_id] = role_key
    await event.answer(notification=ROLES[role_key]["short"])
    await event.message.edit(
        text=build_long_bonus_text(role_key),
        attachments=[build_long_bonus_keyboard(role_key)],
    )


@dp.message_callback(F.callback.payload.startswith("long_bonus:"))
async def on_pick_long_bonus(event: MessageCallback) -> None:
    user_id = event.callback.user.user_id
    choice = event.callback.payload.split(":", 1)[1]
    role_key = pending_role.pop(user_id, None)

    if not role_key:
        current = get_user_settings(user_id)
        role_key = current["role"] if current else None

    if not role_key or role_key not in ROLES:
        await event.answer(notification="Сначала выбери роль")
        await event.message.edit(
            text=build_role_text(),
            attachments=[build_role_keyboard()],
        )
        return

    use_long_bonus = choice == "yes"
    save_user_settings(user_id, role_key, use_long_bonus)

    await event.answer(notification="Тариф сохранён")
    await event.message.edit(
        text=build_menu_text(user_id),
        attachments=[build_main_menu(user_id)],
    )


@dp.message_callback(F.callback.payload == "back_menu")
async def on_back_menu(event: MessageCallback) -> None:
    user_id = event.callback.user.user_id
    awaiting_day.pop(user_id, None)
    if not get_user_settings(user_id):
        await event.answer(notification="Выбери роль")
        await event.message.edit(
            text=build_role_text(),
            attachments=[build_role_keyboard()],
        )
        return

    await event.answer(notification="Меню")
    await event.message.edit(
        text=build_menu_text(user_id),
        attachments=[build_main_menu(user_id)],
    )


@dp.message_callback(F.callback.payload.startswith("day:"))
async def on_pick_day(event: MessageCallback) -> None:
    user_id = event.callback.user.user_id
    if not get_user_settings(user_id):
        await event.answer(notification="Сначала выбери роль")
        await event.message.edit(
            text=build_role_text(),
            attachments=[build_role_keyboard()],
        )
        return

    weekday = int(event.callback.payload.split(":", 1)[1])
    awaiting_day[user_id] = weekday

    week = get_user_week(user_id)
    saved = week.get(str(weekday))
    wd_full = WEEKDAYS_FULL[weekday]
    day_note = f" (+{int(MON_SUN_BONUS_PER_HOUR)} ₽/ч за {WEEKDAYS_SHORT[weekday]})" if weekday in (0, 6) else ""

    saved_info = ""
    if saved:
        saved_info = (
            f"\nСейчас записано: {format_hours(saved['hours'])} ч, {saved['orders']} зак."
            + (f", погода {format_rub(saved['weather_bonus'])}" if saved["weather_bonus"] > 0 else "")
            + f" = {format_rub(saved['total_pay'])}\n"
        )

    await event.answer(notification=wd_full)
    await event.message.edit(
        text=(
            f"📅 {wd_full}{day_note}{saved_info}\n"
            "Отправь одним сообщением через пробел:\n"
            "<часы> <заказы> [погода]\n\n"
            "Примеры:\n"
            "• 10 25 — 10 часов, 25 заказов\n"
            "• 10 25 400 — 10 часов, 25 заказов и 400 ₽ за погоду"
        ),
        attachments=[build_day_input_keyboard(weekday, has_saved=bool(saved))],
    )


@dp.message_callback(F.callback.payload.startswith("day_delete:"))
async def on_delete_day(event: MessageCallback) -> None:
    user_id = event.callback.user.user_id
    weekday = int(event.callback.payload.split(":", 1)[1])
    awaiting_day.pop(user_id, None)
    delete_user_day(user_id, weekday)

    await event.answer(notification=f"{WEEKDAYS_FULL[weekday]} удалён")
    await event.message.edit(
        text=build_menu_text(user_id),
        attachments=[build_main_menu(user_id)],
    )


@dp.message_callback(F.callback.payload == "week_summary")
async def on_week_summary(event: MessageCallback) -> None:
    user_id = event.callback.user.user_id
    awaiting_day.pop(user_id, None)
    week = get_user_week(user_id)

    if not week:
        await event.answer(notification="Сначала добавь хотя бы один день")
        return

    lines = ["📊 Итоги недели:\n"]
    total_hours = 0.0
    total_orders = 0
    total_weather = 0.0
    grand_total = 0.0

    for idx in range(7):
        item = week.get(str(idx))
        if not item:
            continue
        total_hours += item["hours"]
        total_orders += item["orders"]
        total_weather += item["weather_bonus"]
        grand_total += item["total_pay"]

        weather_str = f" + погода {format_rub(item['weather_bonus'])}" if item["weather_bonus"] > 0 else ""
        lines.append(
            f"• {WEEKDAYS_SHORT[idx]}: {format_hours(item['hours'])} ч, {item['orders']} зак."
            f"{weather_str} → {format_rub(item['total_pay'])}"
        )

    lines.append("")
    lines.append(f"Смен: {len(week)} | Часов: {format_hours(total_hours)} | Заказов: {total_orders}")
    if total_weather > 0:
        lines.append(f"Погодные надбавки: {format_rub(total_weather)}")
    lines.append(f"💰 Общий заработок за неделю: {format_rub(grand_total)}")

    await event.answer(notification="Итог недели")
    await event.message.edit(
        text="\n".join(lines),
        attachments=[build_summary_keyboard()],
    )


@dp.message_callback(F.callback.payload == "week_clear_ask")
async def on_clear_ask(event: MessageCallback) -> None:
    await event.answer(notification="Подтверждение")
    await event.message.edit(
        text="Точно очистить все дни текущей недели и начать заново?",
        attachments=[build_clear_confirm_keyboard()],
    )


@dp.message_callback(F.callback.payload == "week_clear_confirm")
async def on_clear_confirm(event: MessageCallback) -> None:
    user_id = event.callback.user.user_id
    awaiting_day.pop(user_id, None)
    clear_user_week(user_id)
    await event.answer(notification="Неделя очищена")
    await event.message.edit(
        text=build_menu_text(user_id),
        attachments=[build_main_menu(user_id)],
    )


@dp.message_created(F.message.body.text)
async def on_text_message(event: MessageCreated) -> None:
    text = event.message.body.text.strip()
    if text.startswith("/"):
        return

    user_id = event.message.sender.user_id
    chat_id = event.message.recipient.chat_id
    settings = get_user_settings(user_id)

    if not settings:
        await bot.send_message(
            chat_id=chat_id,
            text=build_role_text(),
            attachments=[build_role_keyboard()],
        )
        return

    if user_id not in awaiting_day:
        await bot.send_message(
            chat_id=chat_id,
            text="Сначала нажми на нужный день недели в меню ниже 👇",
            attachments=[build_main_menu(user_id)],
        )
        return

    parsed = parse_shift_numbers(text)
    if not parsed:
        weekday = awaiting_day[user_id]
        await bot.send_message(
            chat_id=chat_id,
            text=(
                f"Не понял формат для дня «{WEEKDAYS_FULL[weekday]}».\n"
                "Напиши через пробел: <часы> <заказы> [погода]\n"
                "Например: 10 25 или 10 25 350"
            ),
            attachments=[build_day_input_keyboard(weekday, has_saved=str(weekday) in get_user_week(user_id))],
        )
        return

    weekday = awaiting_day.pop(user_id)
    hours, orders, weather_bonus = parsed
    calc = calculate_shift(hours, orders, weekday, settings, weather_bonus)
    save_user_day(user_id, weekday, calc)

    await bot.send_message(
        chat_id=chat_id,
        text=f"{build_shift_text(calc)}\n\n{build_menu_text(user_id)}",
        attachments=[build_main_menu(user_id)],
    )


# ==========================================
# Запуск бота
# ==========================================
async def main() -> None:
    if BOT_TOKEN == "ВСТАВЬТЕ_СЮДА_ТОКЕН_БОТА":
        raise RuntimeError("Вставьте токен бота в BOT_TOKEN или переменную окружения MAX_BOT_TOKEN.")

    try:
        await bot.delete_webhook()
    except Exception:
        pass

    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())