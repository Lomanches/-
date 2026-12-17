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

SLA15_RATE = 35.0                 # Оплата за 1 заказ SLA15
SLA30_RATE = 45.0                 # Оплата за 1 заказ SLA30+
HAPPY_STOP_RATE = 30.0            # Оплата за 1 счастливый стоп
HEAVY_ROUTE_RATE = 50.0           # Оплата за 1 тяжёлый маршрут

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

# Пошаговый сценарий ввода смены
INPUT_STEPS = [
    ("hours", "Сколько часов отработано?", "float", "Например: 10 или 8.5"),
    ("sla15", "Сколько заказов SLA15 доставлено?", "int", "Например: 15 (или 0)"),
    ("sla30", "Сколько заказов SLA30+ доставлено?", "int", "Например: 10 (или 0)"),
    ("happy_stops", "Сколько счастливых стопов?", "int", "Например: 3 (или 0)"),
    ("heavy_routes", "Сколько тяжёлых маршрутов доставлено?", "int", "Например: 2 (или 0)"),
    ("weather_bonus", "Доплата за погодные условия (в рублях)?", "float", "Например: 400 (или 0)"),
]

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

# Пошаговое состояние ввода смены:
# {user_id: {"weekday": int, "step": int, "data": dict}}
input_sessions: Dict[int, dict] = {}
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
    weekday: int,
    settings: dict,
    hours: float,
    sla15: int,
    sla30: int,
    happy_stops: int,
    heavy_routes: int,
    weather_bonus: float,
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
    sla15_pay = round(sla15 * SLA15_RATE, 2)
    sla30_pay = round(sla30 * SLA30_RATE, 2)
    happy_stops_pay = round(happy_stops * HAPPY_STOP_RATE, 2)
    heavy_routes_pay = round(heavy_routes * HEAVY_ROUTE_RATE, 2)
    weather_bonus = round(weather_bonus, 2)

    total_pay = round(
        hours_pay + sla15_pay + sla30_pay + happy_stops_pay + heavy_routes_pay + weather_bonus,
        2,
    )

    return {
        "weekday": weekday,
        "role": role_key,
        "hours": hours,
        "sla15": sla15,
        "sla30": sla30,
        "happy_stops": happy_stops,
        "heavy_routes": heavy_routes,
        "base_hourly": base_hourly,
        "day_bonus": day_bonus,
        "long_bonus": long_bonus,
        "hourly_rate": hourly_rate,
        "hours_pay": hours_pay,
        "sla15_pay": sla15_pay,
        "sla30_pay": sla30_pay,
        "happy_stops_pay": happy_stops_pay,
        "heavy_routes_pay": heavy_routes_pay,
        "weather_bonus": weather_bonus,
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
        return float(token.strip().replace(",", "."))
    except ValueError:
        return None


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


def build_step_keyboard(weekday: int, step_idx: int, has_saved: bool) -> Attachment:
    rows = []
    if step_idx > 0:
        rows.append(
            [
                CallbackButton(
                    text="⏭ Пропустить (0)",
                    payload="step_zero",
                    intent=Intent.DEFAULT,
                )
            ]
        )

    bottom_row = []
    if step_idx == 0 and has_saved:
        bottom_row.append(
            CallbackButton(
                text=f"❌ Удалить {WEEKDAYS_SHORT[weekday]}",
                payload=f"day_delete:{weekday}",
                intent=Intent.NEGATIVE,
            )
        )
    bottom_row.append(
        CallbackButton(
            text="🔙 В меню",
            payload="back_menu",
            intent=Intent.DEFAULT,
        )
    )
    rows.append(bottom_row)
    return Attachment(type="inline_keyboard", payload=ButtonsPayload(buttons=rows))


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
        "• Велокурьер: 100 ₽/ч · акция 10+ ч: +40 ₽/ч\n"
        "• Электровелокурьер: 120 ₽/ч · акция 10+ ч: +60 ₽/ч\n\n"
        f"Заказы: SLA15 — {int(SLA15_RATE)} ₽ · SLA30+ — {int(SLA30_RATE)} ₽\n"
        f"Допы: счастливый стоп — {int(HAPPY_STOP_RATE)} ₽ · тяжёлый маршрут — {int(HEAVY_ROUTE_RATE)} ₽"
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
        f"Ставка: {int(role['hourly_rate'])} ₽/ч · +{int(MON_SUN_BONUS_PER_HOUR)} ₽/ч (Пн, Вс) · {bonus_text}\n"
        f"Заказы: SLA15 — {int(SLA15_RATE)} ₽ · SLA30+ — {int(SLA30_RATE)} ₽\n"
        f"Допы: стоп — {int(HAPPY_STOP_RATE)} ₽ · тяжёлый маршрут — {int(HEAVY_ROUTE_RATE)} ₽\n\n"
        f"{status}"
    )


def build_step_text(weekday: int, step_idx: int, saved: Optional[dict] = None) -> str:
    _, question, _, example = INPUT_STEPS[step_idx]
    wd_full = WEEKDAYS_FULL[weekday]
    day_note = f" (+{int(MON_SUN_BONUS_PER_HOUR)} ₽/ч за {WEEKDAYS_SHORT[weekday]})" if weekday in (0, 6) else ""

    header = f"📅 {wd_full}{day_note} · Шаг {step_idx + 1}/{len(INPUT_STEPS)}"
    extra = ""
    if step_idx == 0 and saved:
        extra = f"\n(Сейчас сохранено: {format_hours(saved['hours'])} ч, итог {format_rub(saved['total_pay'])})\n"

    return f"{header}{extra}\n\n{question}\n({example})"


def build_shift_text(calc: dict) -> str:
    wd_full = WEEKDAYS_FULL[calc["weekday"]]
    bonuses = []
    if calc["day_bonus"] > 0:
        bonuses.append(f"+{int(calc['day_bonus'])} ₽/ч ({WEEKDAYS_SHORT[calc['weekday']]})")
    if calc["long_bonus"] > 0:
        bonuses.append(f"+{int(calc['long_bonus'])} ₽/ч (10+ ч)")
    bonus_note = f" ({', '.join(bonuses)})" if bonuses else ""

    lines = [
        f"✅ Итог за {wd_full}:",
        f"• Часы: {format_hours(calc['hours'])} ч × {int(calc['hourly_rate'])} ₽{bonus_note} = {format_rub(calc['hours_pay'])}",
        f"• SLA15: {calc['sla15']} шт. × {int(SLA15_RATE)} ₽ = {format_rub(calc['sla15_pay'])}",
        f"• SLA30+: {calc['sla30']} шт. × {int(SLA30_RATE)} ₽ = {format_rub(calc['sla30_pay'])}",
    ]
    if calc["happy_stops"] > 0:
        lines.append(
            f"• Счастливые стопы: {calc['happy_stops']} шт. × {int(HAPPY_STOP_RATE)} ₽ = {format_rub(calc['happy_stops_pay'])}"
        )
    if calc["heavy_routes"] > 0:
        lines.append(
            f"• Тяжёлые маршруты: {calc['heavy_routes']} шт. × {int(HEAVY_ROUTE_RATE)} ₽ = {format_rub(calc['heavy_routes_pay'])}"
        )
    if calc["weather_bonus"] > 0:
        lines.append(f"• Погода: {format_rub(calc['weather_bonus'])}")
    lines.append(f"💰 Итого за день: {format_rub(calc['total_pay'])}")
    return "\n".join(lines)


def build_week_summary_text(week: dict) -> str:
    lines = ["📊 Итоги недели:\n"]
    total_hours = 0.0
    total_sla15 = 0
    total_sla30 = 0
    total_stops = 0
    total_heavy = 0
    total_weather = 0.0
    grand_total = 0.0

    for idx in range(7):
        item = week.get(str(idx))
        if not item:
            continue
        hours = item.get("hours", 0.0)
        sla15 = item.get("sla15", item.get("orders", 0))
        sla30 = item.get("sla30", 0)
        stops = item.get("happy_stops", 0)
        heavy = item.get("heavy_routes", 0)
        weather = item.get("weather_bonus", 0.0)
        pay = item.get("total_pay", 0.0)

        total_hours += hours
        total_sla15 += sla15
        total_sla30 += sla30
        total_stops += stops
        total_heavy += heavy
        total_weather += weather
        grand_total += pay

        parts = [f"{format_hours(hours)} ч", f"SLA15: {sla15}", f"SLA30+: {sla30}"]
        if stops > 0:
            parts.append(f"стопы: {stops}")
        if heavy > 0:
            parts.append(f"тяж.: {heavy}")
        if weather > 0:
            parts.append(f"погода: {format_rub(weather)}")

        lines.append(f"• {WEEKDAYS_SHORT[idx]}: {', '.join(parts)} → {format_rub(pay)}")

    lines.append("")
    lines.append(f"Смен: {len(week)} | Часов: {format_hours(total_hours)}")
    lines.append(f"SLA15: {total_sla15} шт. | SLA30+: {total_sla30} шт.")
    if total_stops > 0 or total_heavy > 0:
        lines.append(f"Счастливые стопы: {total_stops} шт. | Тяжёлые маршруты: {total_heavy} шт.")
    if total_weather > 0:
        lines.append(f"Погодные надбавки: {format_rub(total_weather)}")
    lines.append(f"💰 Общий заработок за неделю: {format_rub(grand_total)}")
    return "\n".join(lines)


async def advance_input_session(user_id: int, chat_id: int, value) -> None:
    session = input_sessions.get(user_id)
    if not session:
        return

    step_idx = session["step"]
    field_key = INPUT_STEPS[step_idx][0]
    session["data"][field_key] = value
    next_step = step_idx + 1

    if next_step < len(INPUT_STEPS):
        session["step"] = next_step
        weekday = session["weekday"]
        has_saved = str(weekday) in get_user_week(user_id)
        await bot.send_message(
            chat_id=chat_id,
            text=build_step_text(weekday, next_step),
            attachments=[build_step_keyboard(weekday, next_step, has_saved)],
        )
        return

    # Все шаги заполнены — сохраняем смену
    weekday = session["weekday"]
    d = session["data"]
    input_sessions.pop(user_id, None)

    settings = get_user_settings(user_id)
    calc = calculate_shift(
        weekday=weekday,
        settings=settings,
        hours=float(d["hours"]),
        sla15=int(d["sla15"]),
        sla30=int(d["sla30"]),
        happy_stops=int(d["happy_stops"]),
        heavy_routes=int(d["heavy_routes"]),
        weather_bonus=float(d["weather_bonus"]),
    )
    save_user_day(user_id, weekday, calc)

    # 1) Отправляем итог дня ОТДЕЛЬНЫМ сообщением без кнопок — оно никогда не перезапишется
    await bot.send_message(
        chat_id=chat_id,
        text=build_shift_text(calc),
    )
    # 2) Отдельным сообщением отправляем меню ниже
    await bot.send_message(
        chat_id=chat_id,
        text=build_menu_text(user_id),
        attachments=[build_main_menu(user_id)],
    )


# ==========================================
# Обработчики MAX
# ==========================================
@dp.bot_started()
async def on_bot_started(event: BotStarted) -> None:
    user_id = event.user.user_id
    input_sessions.pop(user_id, None)
    pending_role.pop(user_id, None)
    await bot.send_message(
        chat_id=event.chat_id,
        text=build_role_text(),
        attachments=[build_role_keyboard()],
    )


@dp.message_created(Command("start"))
async def on_start(event: MessageCreated) -> None:
    user_id = event.message.sender.user_id
    input_sessions.pop(user_id, None)
    pending_role.pop(user_id, None)
    await bot.send_message(
        chat_id=event.message.recipient.chat_id,
        text=build_role_text(),
        attachments=[build_role_keyboard()],
    )


@dp.message_callback(F.callback.payload == "change_role")
async def on_change_role(event: MessageCallback) -> None:
    user_id = event.callback.user.user_id
    input_sessions.pop(user_id, None)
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
    input_sessions.pop(user_id, None)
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
    saved = get_user_week(user_id).get(str(weekday))
    input_sessions[user_id] = {"weekday": weekday, "step": 0, "data": {}}

    await event.answer(notification=WEEKDAYS_FULL[weekday])
    await event.message.edit(
        text=build_step_text(weekday, 0, saved=saved),
        attachments=[build_step_keyboard(weekday, 0, has_saved=bool(saved))],
    )


@dp.message_callback(F.callback.payload == "step_zero")
async def on_step_zero(event: MessageCallback) -> None:
    user_id = event.callback.user.user_id
    chat_id = event.message.recipient.chat_id
    session = input_sessions.get(user_id)
    if not session or session["step"] == 0:
        await event.answer(notification="Введите значение")
        return

    await event.answer(notification="0")
    await advance_input_session(user_id, chat_id, 0)


@dp.message_callback(F.callback.payload.startswith("day_delete:"))
async def on_delete_day(event: MessageCallback) -> None:
    user_id = event.callback.user.user_id
    weekday = int(event.callback.payload.split(":", 1)[1])
    input_sessions.pop(user_id, None)
    delete_user_day(user_id, weekday)

    await event.answer(notification=f"{WEEKDAYS_FULL[weekday]} удалён")
    await event.message.edit(
        text=build_menu_text(user_id),
        attachments=[build_main_menu(user_id)],
    )


@dp.message_callback(F.callback.payload == "week_summary")
async def on_week_summary(event: MessageCallback) -> None:
    user_id = event.callback.user.user_id
    chat_id = event.message.recipient.chat_id
    input_sessions.pop(user_id, None)
    week = get_user_week(user_id)

    if not week:
        await event.answer(notification="Сначала добавь хотя бы один день")
        return

    await event.answer(notification="Итог недели")

    # 1) Отправляем итоги недели ОТДЕЛЬНЫМ сообщением без кнопок — они останутся в чате навсегда
    await bot.send_message(
        chat_id=chat_id,
        text=build_week_summary_text(week),
    )
    # 2) Отдельным сообщением ниже отправляем актуальное меню
    await bot.send_message(
        chat_id=chat_id,
        text=build_menu_text(user_id),
        attachments=[build_main_menu(user_id)],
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
    input_sessions.pop(user_id, None)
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

    session = input_sessions.get(user_id)
    if not session:
        await bot.send_message(
            chat_id=chat_id,
            text="Сначала нажми на нужный день недели в меню ниже 👇",
            attachments=[build_main_menu(user_id)],
        )
        return

    step_idx = session["step"]
    field_key, question, kind, example = INPUT_STEPS[step_idx]
    weekday = session["weekday"]
    has_saved = str(weekday) in get_user_week(user_id)

    num = parse_number(text)
    if num is None or num < 0:
        await bot.send_message(
            chat_id=chat_id,
            text=f"Нужно ввести число (0 или больше).\n\n{question}\n({example})",
            attachments=[build_step_keyboard(weekday, step_idx, has_saved)],
        )
        return

    if field_key == "hours" and (num <= 0 or num > 24):
        await bot.send_message(
            chat_id=chat_id,
            text=f"Укажи количество часов от 0.5 до 24.\n\n{question}\n({example})",
            attachments=[build_step_keyboard(weekday, step_idx, has_saved)],
        )
        return

    if kind == "int":
        if not float(num).is_integer():
            await bot.send_message(
                chat_id=chat_id,
                text=f"Укажи целое число.\n\n{question}\n({example})",
                attachments=[build_step_keyboard(weekday, step_idx, has_saved)],
            )
            return
        value = int(num)
    else:
        value = float(num)

    await advance_input_session(user_id, chat_id, value)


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