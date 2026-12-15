import asyncio
import logging
import os
from datetime import datetime
from typing import Optional

from maxapi import Bot, Dispatcher, F
from maxapi.types import BotStarted, Command, MessageCreated

# ==========================================
# Настройки и тарифы
# ==========================================
# Вставьте сюда токен, который получите в личном кабинете MAX для бизнеса
BOT_TOKEN = os.getenv("MAX_BOT_TOKEN", "f9LHodD0cOL4_2TG6bxqlxlyN9039mD29VF3L-8moRaJkYJ0RIJfqLielMeYIMClTO0F17zCwg87w1Hd4C7u")

BASE_HOURLY_RATE = 120.0        # Базовая ставка за час
ORDER_RATE = 35.0               # Оплата за 1 заказ
MON_SUN_BONUS_PER_HOUR = 15.0   # Доплата за час в понедельник и воскресенье
LONG_SHIFT_HOURS = 10.0         # Порог длинной смены (в часах)
LONG_SHIFT_BONUS_PER_HOUR = 60.0  # Доплата за час от 10 часов (в любой день недели)

WEEKDAY_NAMES = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"]

# Словарь для распознавания дня недели из текста
WEEKDAY_ALIASES = {
    "пн": 0, "пон": 0, "понедельник": 0,
    "вт": 1, "вторник": 1,
    "ср": 2, "среда": 2, "среду": 2,
    "чт": 3, "четверг": 3,
    "пт": 4, "пятница": 4, "пятницу": 4,
    "сб": 5, "суббота": 5, "субботу": 5,
    "вс": 6, "вск": 6, "воскресенье": 6,
}

logging.basicConfig(level=logging.INFO)
bot = Bot(BOT_TOKEN)
dp = Dispatcher()


# ==========================================
# Логика расчёта зарплаты
# ==========================================
def calculate_shift(hours: float, orders: int, weekday: int, weather_bonus: float = 0.0) -> dict:
    is_mon_or_sun = weekday in (0, 6)
    is_long_shift = hours >= LONG_SHIFT_HOURS

    day_bonus = MON_SUN_BONUS_PER_HOUR if is_mon_or_sun else 0.0
    long_bonus = LONG_SHIFT_BONUS_PER_HOUR if is_long_shift else 0.0
    hourly_rate = BASE_HOURLY_RATE + day_bonus + long_bonus

    hours_pay = round(hours * hourly_rate, 2)
    orders_pay = round(orders * ORDER_RATE, 2)
    total_pay = round(hours_pay + orders_pay + weather_bonus, 2)

    return {
        "weekday": weekday,
        "day_bonus": day_bonus,
        "long_bonus": long_bonus,
        "hourly_rate": hourly_rate,
        "hours_pay": hours_pay,
        "orders_pay": orders_pay,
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


def parse_shift_input(text: str) -> Optional[tuple[float, int, int, float]]:
    """
    Принимает строку вида:
      '10 25'           -> 10 часов, 25 заказов, сегодняшний день недели, 0 погода
      '10 25 вс'        -> 10 часов, 25 заказов, воскресенье, 0 погода
      '10 25 350'       -> 10 часов, 25 заказов, сегодня, 350 ₽ погода
      '10 25 пн 350'    -> 10 часов, 25 заказов, понедельник, 350 ₽ погода
    """
    parts = text.strip().lower().split()
    if len(parts) < 2:
        return None

    hours = parse_number(parts[0])
    orders_num = parse_number(parts[1])
    if hours is None or orders_num is None or not orders_num.is_integer():
        return None
    if hours <= 0 or hours > 24 or orders_num < 0:
        return None

    orders = int(orders_num)
    weekday = datetime.now().weekday()
    weather_bonus = 0.0

    for extra in parts[2:]:
        if extra in WEEKDAY_ALIASES:
            weekday = WEEKDAY_ALIASES[extra]
        else:
            val = parse_number(extra)
            if val is None or val < 0:
                return None
            weather_bonus = val

    return hours, orders, weekday, weather_bonus


def build_help_text() -> str:
    return (
        "Привет! Это калькулятор зарплаты курьера Самоката.\n\n"
        "Тарифы:\n"
        f"• База: {int(BASE_HOURLY_RATE)} ₽/час\n"
        f"• Заказ: {int(ORDER_RATE)} ₽\n"
        f"• Понедельник / воскресенье: +{int(MON_SUN_BONUS_PER_HOUR)} ₽/час\n"
        f"• Смена от {int(LONG_SHIFT_HOURS)} часов (в любой день): +{int(LONG_SHIFT_BONUS_PER_HOUR)} ₽/час\n\n"
        "Просто напиши мне данные смены через пробел:\n"
        "• 10 25 — 10 часов, 25 заказов (день недели возьмётся сегодняшний)\n"
        "• 10 25 вс — 10 часов, 25 заказов, воскресенье\n"
        "• 10 25 вт 400 — 10 часов, 25 заказов, вторник, погодная надбавка 400 ₽\n"
        "• 8.5 18 300 — 8.5 часов, 18 заказов, сегодня, погодная надбавка 300 ₽"
    )


# ==========================================
# Обработчики событий MAX
# ==========================================
@dp.bot_started()
async def on_bot_started(event: BotStarted) -> None:
    await event.bot.send_message(
        chat_id=event.chat_id,
        text=build_help_text(),
    )


@dp.message_created(Command("start"))
async def on_start(event: MessageCreated) -> None:
    await event.message.answer(build_help_text())


@dp.message_created(F.message.body.text)
async def on_text_message(event: MessageCreated) -> None:
    text = event.message.body.text.strip()
    if text.startswith("/"):
        await event.message.answer(build_help_text())
        return

    parsed = parse_shift_input(text)
    if not parsed:
        await event.message.answer(
            "Не понял формат. Напиши через пробел: <часы> <заказы> [день] [погода]\n"
            "Например: 10 25 или 10 25 вс 350"
        )
        return

    hours, orders, weekday, weather_bonus = parsed
    calc = calculate_shift(hours, orders, weekday, weather_bonus)
    wd_name = WEEKDAY_NAMES[calc["weekday"]]

    bonuses = []
    if calc["day_bonus"] > 0:
        bonuses.append(f"+{int(calc['day_bonus'])} ₽/ч ({wd_name})")
    if calc["long_bonus"] > 0:
        bonuses.append(f"+{int(calc['long_bonus'])} ₽/ч (10+ ч)")
    bonus_note = f" ({', '.join(bonuses)})" if bonuses else ""

    lines = [
        f"Расчёт за смену ({wd_name}):",
        f"• Часы: {format_hours(hours)} ч × {int(calc['hourly_rate'])} ₽{bonus_note} = {format_rub(calc['hours_pay'])}",
        f"• Заказы: {orders} шт. × {int(ORDER_RATE)} ₽ = {format_rub(calc['orders_pay'])}",
    ]
    if calc["weather_bonus"] > 0:
        lines.append(f"• Погодная надбавка: {format_rub(calc['weather_bonus'])}")
    lines.append(f"Итого: {format_rub(calc['total_pay'])}")

    await event.message.answer("\n".join(lines))


# ==========================================
# Запуск бота
# ==========================================
async def main() -> None:
    if BOT_TOKEN == "ВСТАВЬТЕ_СЮДА_ТОКЕН_БОТА":
        raise RuntimeError("Вставьте токен бота в переменную BOT_TOKEN или в файл кода.")
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())