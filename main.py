import asyncio
import os
import sqlite3
from datetime import datetime, date

from typing import Any, Awaitable, Callable, Dict

import aiohttp
from aiogram import BaseMiddleware, Bot, Dispatcher, F, types
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, TelegramObject

# ========== CONFIG ==========
BOT_TOKEN = os.environ["BOT_TOKEN"]
CRYPTO_PAY_TOKEN = os.environ["CRYPTO_PAY_TOKEN"]
ADMIN_ID = int(os.environ["ADMIN_ID"])

DB_PATH = os.environ.get("TASK_BOT_DB", "task_bot.db")

# ========== INIT ==========
bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()


# ========== DATABASE ==========
def init_db():
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute('''
        CREATE TABLE IF NOT EXISTS users (
            user_id INTEGER PRIMARY KEY,
            balance REAL DEFAULT 0,
            total_earned REAL DEFAULT 0,
            tasks_created INTEGER DEFAULT 0,
            tasks_completed INTEGER DEFAULT 0,
            joined_date TEXT,
            last_active TEXT
        )
    ''')
    cur.execute('''
        CREATE TABLE IF NOT EXISTS tasks (
            task_id INTEGER PRIMARY KEY AUTOINCREMENT,
            creator_id INTEGER,
            reward REAL,
            description TEXT,
            status TEXT DEFAULT 'pending',
            created_at TEXT
        )
    ''')
    cur.execute('''
        CREATE TABLE IF NOT EXISTS completed_tasks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            task_id INTEGER,
            user_id INTEGER,
            completed_at TEXT
        )
    ''')
    cur.execute('''
        CREATE TABLE IF NOT EXISTS stats (
            key TEXT PRIMARY KEY,
            value TEXT
        )
    ''')
    cur.execute('''
        CREATE TABLE IF NOT EXISTS invoices (
            invoice_id INTEGER PRIMARY KEY,
            user_id INTEGER,
            amount REAL,
            status TEXT DEFAULT 'active',
            created_at TEXT
        )
    ''')
    cur.execute('''
        CREATE TABLE IF NOT EXISTS required_channels (
            chat_id INTEGER PRIMARY KEY,
            username TEXT,
            title TEXT
        )
    ''')
    cur.execute(
        "INSERT OR IGNORE INTO stats (key, value) VALUES ('start_date', ?)",
        (datetime.now().isoformat(),),
    )
    cur.execute(
        "INSERT OR IGNORE INTO stats (key, value) VALUES ('total_paid', '0')"
    )
    cur.execute(
        "INSERT OR IGNORE INTO stats (key, value) VALUES ('currency', 'USDT')"
    )
    cur.execute(
        "INSERT OR IGNORE INTO stats (key, value) VALUES ('total_deposited', '0')"
    )
    cur.execute(
        "INSERT OR IGNORE INTO stats (key, value) VALUES ('total_withdrawn', '0')"
    )
    conn.commit()
    conn.close()


# ========== SETTINGS / CHANNELS ==========
_currency_cache: Dict[str, Any] = {"value": None}


def get_currency() -> str:
    if _currency_cache["value"] is None:
        conn = sqlite3.connect(DB_PATH)
        cur = conn.cursor()
        cur.execute("SELECT value FROM stats WHERE key = 'currency'")
        row = cur.fetchone()
        conn.close()
        _currency_cache["value"] = row[0] if row else "USDT"
    return _currency_cache["value"]


def set_currency(value: str) -> None:
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute(
        "INSERT OR REPLACE INTO stats (key, value) VALUES ('currency', ?)",
        (value,),
    )
    conn.commit()
    conn.close()
    _currency_cache["value"] = value


def get_required_channels():
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("SELECT chat_id, username, title FROM required_channels")
    rows = cur.fetchall()
    conn.close()
    return rows


def add_required_channel(chat_id: int, username: str, title: str) -> None:
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute(
        "INSERT OR REPLACE INTO required_channels (chat_id, username, title) VALUES (?, ?, ?)",
        (chat_id, username, title),
    )
    conn.commit()
    conn.close()


def remove_required_channel(chat_id: int) -> None:
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("DELETE FROM required_channels WHERE chat_id = ?", (chat_id,))
    conn.commit()
    conn.close()


def get_user(user_id):
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("SELECT * FROM users WHERE user_id = ?", (user_id,))
    user = cur.fetchone()
    conn.close()
    return user


def register_user(user_id):
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute('''
        INSERT OR IGNORE INTO users (user_id, joined_date, last_active)
        VALUES (?, ?, ?)
    ''', (user_id, datetime.now().isoformat(), datetime.now().isoformat()))
    conn.commit()
    conn.close()


def update_balance(user_id, amount):
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute(
        "UPDATE users SET balance = balance + ? WHERE user_id = ?",
        (amount, user_id),
    )
    if amount > 0:
        cur.execute(
            "UPDATE users SET total_earned = total_earned + ? WHERE user_id = ?",
            (amount, user_id),
        )
        cur.execute(
            "UPDATE stats SET value = CAST(value AS REAL) + ? WHERE key = 'total_paid'",
            (amount,),
        )
    conn.commit()
    conn.close()
    return True


def get_today_users_count():
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    today = date.today().isoformat()
    cur.execute(
        "SELECT COUNT(*) FROM users WHERE DATE(joined_date) = ?", (today,)
    )
    count = cur.fetchone()[0]
    conn.close()
    return count


def get_total_tasks_count():
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("SELECT COUNT(*) FROM tasks WHERE status = 'pending'")
    count = cur.fetchone()[0]
    conn.close()
    return count


def get_statistics():
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("SELECT COUNT(*) FROM users")
    total_users = cur.fetchone()[0]
    cur.execute("SELECT value FROM stats WHERE key = 'start_date'")
    start_date = cur.fetchone()[0]
    cur.execute("SELECT value FROM stats WHERE key = 'total_paid'")
    total_paid = cur.fetchone()[0]
    conn.close()
    return total_users, start_date, float(total_paid)


# ========== CRYPTO ==========
CRYPTO_PAY_API = "https://pay.crypt.bot/api"


async def create_crypto_check(amount: float, user_id: int, action: str):
    """Create a Crypto Pay check (used for withdrawals — bot pays user)."""
    url = f"{CRYPTO_PAY_API}/createCheck"
    headers = {"Crypto-Pay-API-Token": CRYPTO_PAY_TOKEN}
    data = {
        "asset": get_currency(),
        "amount": str(amount),
        "pin_to_user_id": user_id,
    }
    async with aiohttp.ClientSession() as session:
        async with session.post(url, headers=headers, data=data) as resp:
            res = await resp.json()
            if res.get("ok"):
                return res["result"]["bot_check_url"]
            print(f"createCheck failed: {res}")
            return None


async def create_crypto_invoice(amount: float, user_id: int):
    """Create a Crypto Pay invoice (used for deposits — user pays bot)."""
    url = f"{CRYPTO_PAY_API}/createInvoice"
    headers = {"Crypto-Pay-API-Token": CRYPTO_PAY_TOKEN}
    data = {
        "asset": get_currency(),
        "amount": str(amount),
        "description": f"Пополнение баланса TaskBot для {user_id}",
        "payload": str(user_id),
        "expires_in": 3600,
    }
    async with aiohttp.ClientSession() as session:
        async with session.post(url, headers=headers, data=data) as resp:
            res = await resp.json()
            if res.get("ok"):
                return res["result"]
            print(f"createInvoice failed: {res}")
            return None


async def get_paid_invoices():
    """Fetch the latest paid invoices from Crypto Pay."""
    url = f"{CRYPTO_PAY_API}/getInvoices"
    headers = {"Crypto-Pay-API-Token": CRYPTO_PAY_TOKEN}
    params = {"status": "paid", "count": 100}
    async with aiohttp.ClientSession() as session:
        async with session.get(url, headers=headers, params=params) as resp:
            res = await resp.json()
            if res.get("ok"):
                return res["result"].get("items", [])
            return []


async def poll_invoices_loop():
    """Background task: every 15s, credit users for newly paid invoices."""
    await asyncio.sleep(5)
    while True:
        try:
            paid = await get_paid_invoices()
            for inv in paid:
                inv_id = int(inv["invoice_id"])
                conn = sqlite3.connect(DB_PATH)
                cur = conn.cursor()
                cur.execute(
                    "SELECT user_id, status FROM invoices WHERE invoice_id = ?",
                    (inv_id,),
                )
                row = cur.fetchone()
                if not row or row[1] != "active":
                    conn.close()
                    continue
                user_id = row[0]
                try:
                    amount = float(inv.get("amount", 0))
                except (TypeError, ValueError):
                    amount = 0
                if amount <= 0 or not user_id:
                    conn.close()
                    continue
                cur.execute(
                    "UPDATE invoices SET status = 'paid' WHERE invoice_id = ?",
                    (inv_id,),
                )
                cur.execute(
                    "UPDATE users SET balance = balance + ?, total_earned = total_earned + ? "
                    "WHERE user_id = ?",
                    (amount, amount, user_id),
                )
                cur.execute(
                    "UPDATE stats SET value = CAST(value AS REAL) + ? WHERE key = 'total_deposited'",
                    (amount,),
                )
                conn.commit()
                conn.close()
                try:
                    await bot.send_message(
                        user_id,
                        f"✅ Баланс пополнен на {amount:.2f} {get_currency()}",
                    )
                except Exception:
                    pass
        except Exception as e:
            print(f"poll_invoices error: {e}")
        await asyncio.sleep(15)


# ========== KEYBOARDS ==========
def main_keyboard():
    return types.ReplyKeyboardMarkup(
        keyboard=[
            [types.KeyboardButton(text="📋 Задания")],
            [
                types.KeyboardButton(text="💰 Баланс"),
                types.KeyboardButton(text="📊 Статистика"),
            ],
        ],
        resize_keyboard=True,
    )


def tasks_keyboard():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="➕ Создать задание", callback_data="create_task")],
        [InlineKeyboardButton(text="✅ Выполнить задания", callback_data="do_tasks")],
    ])


def balance_inline():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="💎 Пополнить", callback_data="deposit")],
        [InlineKeyboardButton(text="💸 Вывести", callback_data="withdraw")],
    ])


def admin_inline():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="👑 Связаться с админом", callback_data="contact_admin")],
    ])


# ========== FSM ==========
class CreateTaskStates(StatesGroup):
    waiting_for_reward = State()
    waiting_for_description = State()


class AdminTopUpStates(StatesGroup):
    waiting_for_user_id = State()
    waiting_for_amount = State()


class AdminFreeTaskStates(StatesGroup):
    waiting_for_reward = State()
    waiting_for_description = State()


class DepositStates(StatesGroup):
    waiting_for_amount = State()


class WithdrawStates(StatesGroup):
    waiting_for_amount = State()


class AdminAddChannelStates(StatesGroup):
    waiting_for_username = State()


class AdminBroadcastStates(StatesGroup):
    waiting_for_message = State()


# ========== ADMIN HELPERS ==========
def is_admin(user_id: int) -> bool:
    return user_id == ADMIN_ID


SUPPORTED_CURRENCIES = ["USDT", "TON", "BTC", "ETH", "BNB", "USDC", "BUSD", "TRX", "LTC"]


def admin_panel_keyboard():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="💰 Пополнить баланс пользователя", callback_data="admin_topup")],
        [InlineKeyboardButton(text="🆓 Создать задание бесплатно", callback_data="admin_free_task")],
        [InlineKeyboardButton(text="📊 Статистика платежей", callback_data="admin_stats")],
        [InlineKeyboardButton(text=f"💱 Валюта: {get_currency()}", callback_data="admin_currency")],
        [InlineKeyboardButton(text="📢 Каналы подписки", callback_data="admin_channels")],
        [InlineKeyboardButton(text="📣 Рассылка", callback_data="admin_broadcast")],
    ])


def currency_keyboard():
    rows = []
    current = get_currency()
    for i in range(0, len(SUPPORTED_CURRENCIES), 3):
        chunk = SUPPORTED_CURRENCIES[i:i + 3]
        rows.append([
            InlineKeyboardButton(
                text=("✅ " + c) if c == current else c,
                callback_data=f"setcur_{c}",
            ) for c in chunk
        ])
    return InlineKeyboardMarkup(inline_keyboard=rows)


# ========== SUBSCRIPTION MIDDLEWARE ==========
async def _check_user_subscriptions(user_id: int):
    channels = get_required_channels()
    if not channels:
        return []
    not_subscribed = []
    for chat_id, username, title in channels:
        try:
            member = await bot.get_chat_member(chat_id, user_id)
            if member.status in ("left", "kicked"):
                not_subscribed.append((chat_id, username, title))
        except Exception:
            continue
    return not_subscribed


def _subscribe_keyboard(channels):
    rows = []
    for chat_id, username, title in channels:
        label = f"📢 {title or username or chat_id}"
        if username:
            rows.append([InlineKeyboardButton(
                text=label,
                url=f"https://t.me/{username.lstrip('@')}",
            )])
    rows.append([InlineKeyboardButton(text="✅ Я подписался", callback_data="check_sub")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


class SubscriptionMiddleware(BaseMiddleware):
    async def __call__(
        self,
        handler: Callable[[TelegramObject, Dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: Dict[str, Any],
    ) -> Any:
        user = data.get("event_from_user")
        if user is None or is_admin(user.id):
            return await handler(event, data)
        if isinstance(event, types.CallbackQuery) and event.data == "check_sub":
            return await handler(event, data)
        not_subscribed = await _check_user_subscriptions(user.id)
        if not not_subscribed:
            return await handler(event, data)
        text = "📢 Для использования бота подпишись на каналы:"
        kb = _subscribe_keyboard(not_subscribed)
        if isinstance(event, types.Message):
            await event.answer(text, reply_markup=kb)
        elif isinstance(event, types.CallbackQuery):
            await event.message.answer(text, reply_markup=kb)
            await event.answer()
        return None


# ========== HANDLERS ==========
@dp.message(Command("start"))
async def start(message: types.Message):
    register_user(message.from_user.id)
    await message.answer(
        "🤖 *Добро пожаловать в TaskBot\\!*\n\n"
        "✅ Создавай задания и плати другим\n"
        "✅ Выполняй задания и зарабатывай USDT\n"
        "✅ Мгновенный вывод через Crypto Bot\n\n"
        "👇 *Используй кнопки ниже*",
        reply_markup=main_keyboard(),
        parse_mode="MarkdownV2",
    )


@dp.message(F.text == "📋 Задания")
async def tasks_menu(message: types.Message):
    await message.answer(
        "📌 *Меню заданий*",
        reply_markup=tasks_keyboard(),
        parse_mode="MarkdownV2",
    )


@dp.message(F.text == "💰 Баланс")
async def show_balance(message: types.Message):
    user = get_user(message.from_user.id)
    if not user:
        register_user(message.from_user.id)
        user = get_user(message.from_user.id)
    balance, tasks_created, tasks_completed = user[1], user[3], user[4]
    await message.answer(
        f"💰 *Твой баланс:* `{balance:.2f} USDT`\n"
        f"📝 *Создано заданий:* {tasks_created}\n"
        f"✅ *Выполнено заданий:* {tasks_completed}",
        reply_markup=balance_inline(),
        parse_mode="MarkdownV2",
    )


@dp.message(F.text == "📊 Статистика")
async def show_stats(message: types.Message):
    total_users, start_date, total_paid = get_statistics()
    today_users = get_today_users_count()
    pending_tasks = get_total_tasks_count()
    start_date_formatted = datetime.fromisoformat(start_date).strftime("%d.%m.%Y %H:%M")
    cur = get_currency()
    await message.answer(
        f"📊 <b>Статистика бота</b>\n\n"
        f"👥 <b>Всего пользователей:</b> {total_users}\n"
        f"🆕 <b>Зашло сегодня:</b> {today_users}\n"
        f"📅 <b>Запуск:</b> {start_date_formatted}\n"
        f"📋 <b>Активных заданий:</b> {pending_tasks}\n"
        f"💸 <b>Выплачено всего:</b> {total_paid:.2f} {cur}",
        reply_markup=admin_inline(),
        parse_mode="HTML",
    )


# ========== CREATE TASK ==========
@dp.callback_query(F.data == "create_task")
async def start_create_task(callback: types.CallbackQuery, state: FSMContext):
    user = get_user(callback.from_user.id)
    if not user or user[1] < 1:
        await callback.answer("❌ У тебя недостаточно средств! Минимум 1 USDT", show_alert=True)
        return
    await callback.message.answer("💰 Введи сумму награды за задание (в USDT, минимум 1):")
    await state.set_state(CreateTaskStates.waiting_for_reward)
    await callback.answer()


@dp.callback_query(F.data == "do_tasks")
async def show_tasks(callback: types.CallbackQuery):
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("SELECT task_id, creator_id, reward, description FROM tasks WHERE status = 'pending'")
    tasks = cur.fetchall()
    conn.close()
    if not tasks:
        await callback.answer("😕 Нет доступных заданий", show_alert=True)
        return
    for task in tasks:
        task_id, creator_id, reward, desc = task
        keyboard = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="✅ Выполнил", callback_data=f"complete_{task_id}")],
        ])
        await callback.message.answer(
            f"📌 *Задание #{task_id}*\n💰 Награда: `{reward} USDT`\n📝 {desc}",
            reply_markup=keyboard,
            parse_mode="MarkdownV2",
        )
    await callback.answer()


@dp.callback_query(F.data.startswith("complete_"))
async def complete_task(callback: types.CallbackQuery):
    task_id = int(callback.data.split("_")[1])
    user_id = callback.from_user.id
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute(
        "SELECT creator_id, reward FROM tasks WHERE task_id = ? AND status = 'pending'",
        (task_id,),
    )
    task = cur.fetchone()
    if not task:
        await callback.answer("❌ Задание уже выполнено", show_alert=True)
        conn.close()
        return
    if task[0] == user_id:
        await callback.answer("❌ Нельзя выполнить свое задание", show_alert=True)
        conn.close()
        return
    cur.execute(
        "SELECT * FROM completed_tasks WHERE task_id = ? AND user_id = ?",
        (task_id, user_id),
    )
    if cur.fetchone():
        await callback.answer("❌ Ты уже выполнял это задание", show_alert=True)
        conn.close()
        return
    reward = task[1]
    cur.execute("UPDATE tasks SET status = 'completed' WHERE task_id = ?", (task_id,))
    cur.execute(
        "INSERT INTO completed_tasks (task_id, user_id, completed_at) VALUES (?, ?, ?)",
        (task_id, user_id, datetime.now().isoformat()),
    )
    cur.execute(
        "UPDATE users SET balance = balance + ?, tasks_completed = tasks_completed + 1, "
        "total_earned = total_earned + ? WHERE user_id = ?",
        (reward, reward, user_id),
    )
    cur.execute(
        "UPDATE stats SET value = CAST(value AS REAL) + ? WHERE key = 'total_paid'",
        (reward,),
    )
    conn.commit()
    conn.close()
    await callback.message.edit_text(
        f"✅ Задание #{task_id} выполнено! +{reward} USDT на баланс."
    )
    await callback.answer()


# ========== DEPOSIT / WITHDRAW ==========
@dp.callback_query(F.data == "deposit")
async def deposit_start(callback: types.CallbackQuery, state: FSMContext):
    cur = get_currency()
    await callback.message.answer(
        f"💎 Введи сумму пополнения в {cur} (минимум 1):"
    )
    await state.set_state(DepositStates.waiting_for_amount)
    await callback.answer()


@dp.message(DepositStates.waiting_for_amount)
async def deposit_amount(message: types.Message, state: FSMContext):
    try:
        amount = float(message.text.replace(",", "."))
        if amount < 1:
            await message.answer("❌ Минимальная сумма — 1")
            return
    except (ValueError, AttributeError):
        await message.answer("❌ Введи число, например: 5")
        return
    await state.clear()
    user_id = message.from_user.id
    register_user(user_id)
    invoice = await create_crypto_invoice(amount, user_id)
    cur = get_currency()
    if invoice:
        invoice_id = int(invoice["invoice_id"])
        pay_url = invoice.get("bot_invoice_url") or invoice.get("pay_url")
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        c.execute(
            "INSERT OR IGNORE INTO invoices (invoice_id, user_id, amount, created_at) "
            "VALUES (?, ?, ?, ?)",
            (invoice_id, user_id, amount, datetime.now().isoformat()),
        )
        conn.commit()
        conn.close()
        await message.answer(
            f"💎 Пополнение {amount} {cur}\n\n"
            f"👉 Оплатить счёт: {pay_url}\n\n"
            f"💡 После оплаты баланс пополнится автоматически в течение 1-2 минут",
            disable_web_page_preview=True,
        )
    else:
        await message.answer("❌ Ошибка. Попробуй позже.")


@dp.callback_query(F.data == "withdraw")
async def withdraw_start(callback: types.CallbackQuery, state: FSMContext):
    user = get_user(callback.from_user.id)
    cur = get_currency()
    if not user or user[1] < 1:
        await callback.answer(f"❌ Минимальная сумма вывода — 1 {cur}", show_alert=True)
        return
    await callback.message.answer(
        f"💸 У тебя {user[1]:.2f} {cur}\nВведи сумму для вывода (минимум 1):"
    )
    await state.set_state(WithdrawStates.waiting_for_amount)
    await callback.answer()


@dp.message(WithdrawStates.waiting_for_amount)
async def withdraw_amount(message: types.Message, state: FSMContext):
    try:
        amount = float(message.text.replace(",", "."))
        if amount < 1:
            await message.answer("❌ Минимальная сумма — 1")
            return
    except (ValueError, AttributeError):
        await message.answer("❌ Введи число")
        return
    user = get_user(message.from_user.id)
    cur = get_currency()
    if not user or user[1] < amount:
        balance = user[1] if user else 0
        await message.answer(f"❌ Недостаточно средств. Баланс: {balance:.2f} {cur}")
        await state.clear()
        return
    await state.clear()
    check_url = await create_crypto_check(amount, message.from_user.id, "withdraw")
    if check_url:
        update_balance(message.from_user.id, -amount)
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        c.execute(
            "UPDATE stats SET value = CAST(value AS REAL) + ? WHERE key = 'total_withdrawn'",
            (amount,),
        )
        conn.commit()
        conn.close()
        await message.answer(
            f"💸 Вывод {amount:.2f} {cur}\n\n"
            f"👉 Забрать деньги: {check_url}\n\n"
            f"⚠️ Чек активен 1 час",
            disable_web_page_preview=True,
        )
    else:
        await message.answer("❌ Ошибка. Проверь настройки Crypto Pay (нужен баланс на кошельке бота).")


@dp.callback_query(F.data == "contact_admin")
async def contact_admin(callback: types.CallbackQuery):
    try:
        chat = await bot.get_chat(ADMIN_ID)
        username = chat.username or "admin"
    except Exception:
        username = "admin"
    await callback.message.answer(f"👑 *Связаться с админом:* @{username}")
    await callback.answer()


# ========== FSM HANDLERS ==========
@dp.message(CreateTaskStates.waiting_for_reward)
async def process_reward(message: types.Message, state: FSMContext):
    try:
        reward = float(message.text)
        if reward < 1:
            await message.answer("❌ Минимальная награда — 1 USDT")
            return
        await state.update_data(reward=reward)
        await message.answer("📝 Напиши описание задания:")
        await state.set_state(CreateTaskStates.waiting_for_description)
    except (ValueError, TypeError):
        await message.answer("❌ Введи число, например: 5")


@dp.message(CreateTaskStates.waiting_for_description)
async def process_description(message: types.Message, state: FSMContext):
    data = await state.get_data()
    reward = data['reward']
    description = message.text
    user_id = message.from_user.id
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("SELECT balance FROM users WHERE user_id = ?", (user_id,))
    row = cur.fetchone()
    balance = row[0] if row else 0
    if balance < reward:
        await message.answer("❌ Недостаточно средств!")
        await state.clear()
        conn.close()
        return
    cur.execute(
        'INSERT INTO tasks (creator_id, reward, description, created_at) VALUES (?, ?, ?, ?)',
        (user_id, reward, description, datetime.now().isoformat()),
    )
    cur.execute(
        "UPDATE users SET balance = balance - ?, tasks_created = tasks_created + 1 WHERE user_id = ?",
        (reward, user_id),
    )
    conn.commit()
    conn.close()
    await message.answer(f"✅ Задание создано! Награда: {reward} USDT")
    await state.clear()


# ========== ADMIN PANEL ==========
@dp.message(Command("admin"))
async def admin_panel(message: types.Message):
    if not is_admin(message.from_user.id):
        return
    await message.answer(
        "👑 *Админ\\-панель*",
        reply_markup=admin_panel_keyboard(),
        parse_mode="MarkdownV2",
    )


@dp.callback_query(F.data == "admin_topup")
async def admin_topup_start(callback: types.CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Только для админа", show_alert=True)
        return
    await callback.message.answer("👤 Введи Telegram ID пользователя:")
    await state.set_state(AdminTopUpStates.waiting_for_user_id)
    await callback.answer()


@dp.message(AdminTopUpStates.waiting_for_user_id)
async def admin_topup_user_id(message: types.Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        await state.clear()
        return
    try:
        target_id = int(message.text.strip())
    except (ValueError, AttributeError):
        await message.answer("❌ ID должен быть числом. Попробуй ещё раз:")
        return
    await state.update_data(target_id=target_id)
    await message.answer("💰 Введи сумму пополнения в USDT (можно дробную, например 12.5):")
    await state.set_state(AdminTopUpStates.waiting_for_amount)


@dp.message(AdminTopUpStates.waiting_for_amount)
async def admin_topup_amount(message: types.Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        await state.clear()
        return
    try:
        amount = float(message.text.replace(",", "."))
    except (ValueError, AttributeError):
        await message.answer("❌ Введи число, например: 10 или 12.5")
        return
    data = await state.get_data()
    target_id = data["target_id"]
    register_user(target_id)
    update_balance(target_id, amount)
    await state.clear()
    await message.answer(
        f"✅ Баланс пользователя `{target_id}` пополнен на {amount:.2f} USDT",
        parse_mode="MarkdownV2",
    )
    try:
        await bot.send_message(
            target_id,
            f"💎 Админ начислил тебе {amount:.2f} USDT",
        )
    except Exception:
        pass


@dp.callback_query(F.data == "admin_free_task")
async def admin_free_task_start(callback: types.CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Только для админа", show_alert=True)
        return
    await callback.message.answer("💰 Введи сумму награды за задание (USDT, можно дробную):")
    await state.set_state(AdminFreeTaskStates.waiting_for_reward)
    await callback.answer()


@dp.message(AdminFreeTaskStates.waiting_for_reward)
async def admin_free_task_reward(message: types.Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        await state.clear()
        return
    try:
        reward = float(message.text.replace(",", "."))
        if reward <= 0:
            await message.answer("❌ Награда должна быть больше 0")
            return
    except (ValueError, AttributeError):
        await message.answer("❌ Введи число, например: 5")
        return
    await state.update_data(reward=reward)
    await message.answer("📝 Напиши описание задания:")
    await state.set_state(AdminFreeTaskStates.waiting_for_description)


@dp.message(AdminFreeTaskStates.waiting_for_description)
async def admin_free_task_description(message: types.Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        await state.clear()
        return
    data = await state.get_data()
    reward = data["reward"]
    description = message.text
    user_id = message.from_user.id
    register_user(user_id)
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute(
        'INSERT INTO tasks (creator_id, reward, description, created_at) VALUES (?, ?, ?, ?)',
        (user_id, reward, description, datetime.now().isoformat()),
    )
    cur.execute(
        "UPDATE users SET tasks_created = tasks_created + 1 WHERE user_id = ?",
        (user_id,),
    )
    task_id = cur.lastrowid
    conn.commit()
    conn.close()
    await state.clear()
    await message.answer(
        f"✅ Бесплатное задание #{task_id} создано! Награда: {reward} USDT"
    )


# ========== ADMIN: CURRENCY ==========
@dp.callback_query(F.data == "admin_currency")
async def admin_currency(callback: types.CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Только для админа", show_alert=True)
        return
    await callback.message.answer(
        f"💱 Текущая валюта: {get_currency()}\n\nВыбери новую:",
        reply_markup=currency_keyboard(),
    )
    await callback.answer()


@dp.callback_query(F.data.startswith("setcur_"))
async def admin_set_currency(callback: types.CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Только для админа", show_alert=True)
        return
    new_cur = callback.data.split("_", 1)[1]
    if new_cur not in SUPPORTED_CURRENCIES:
        await callback.answer("❌ Не поддерживается", show_alert=True)
        return
    set_currency(new_cur)
    await callback.message.edit_text(
        f"✅ Валюта бота изменена на {new_cur}.\nВсе новые счёт/чек/выплаты будут в {new_cur}."
    )
    await callback.answer()


# ========== ADMIN: REQUIRED CHANNELS ==========
@dp.callback_query(F.data == "admin_channels")
async def admin_channels(callback: types.CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Только для админа", show_alert=True)
        return
    channels = get_required_channels()
    if not channels:
        text = "📢 Обязательных каналов пока нет."
    else:
        lines = ["📢 Обязательные каналы для подписки:\n"]
        for chat_id, username, title in channels:
            handle = f"@{username}" if username else str(chat_id)
            lines.append(f"• {title or handle} ({handle})")
        text = "\n".join(lines)
    rows = [[InlineKeyboardButton(text="➕ Добавить канал", callback_data="ch_add")]]
    for chat_id, username, title in channels:
        rows.append([InlineKeyboardButton(
            text=f"❌ Удалить {title or username or chat_id}",
            callback_data=f"ch_del_{chat_id}",
        )])
    await callback.message.answer(text, reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))
    await callback.answer()


@dp.callback_query(F.data == "ch_add")
async def admin_ch_add_start(callback: types.CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Только для админа", show_alert=True)
        return
    await callback.message.answer(
        "Отправь @username канала.\n\n"
        "⚠️ Бот должен быть админом канала, иначе он не сможет проверять подписку."
    )
    await state.set_state(AdminAddChannelStates.waiting_for_username)
    await callback.answer()


@dp.message(AdminAddChannelStates.waiting_for_username)
async def admin_ch_add_process(message: types.Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        await state.clear()
        return
    raw = (message.text or "").strip()
    if not raw:
        await message.answer("❌ Пустой ввод. Отправь @username канала.")
        return
    handle = raw if raw.startswith("@") else "@" + raw
    try:
        chat = await bot.get_chat(handle)
    except Exception as e:
        await message.answer(f"❌ Не удалось найти канал: {e}")
        await state.clear()
        return
    try:
        me = await bot.get_me()
        member = await bot.get_chat_member(chat.id, me.id)
        if member.status not in ("administrator", "creator"):
            await message.answer(
                "⚠️ Бот не админ этого канала. Сделай его админом и попробуй ещё раз."
            )
            await state.clear()
            return
    except Exception:
        pass
    add_required_channel(chat.id, handle.lstrip("@"), chat.title or handle)
    await message.answer(f"✅ Канал {chat.title or handle} добавлен в обязательные.")
    await state.clear()


@dp.callback_query(F.data.startswith("ch_del_"))
async def admin_ch_del(callback: types.CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Только для админа", show_alert=True)
        return
    try:
        chat_id = int(callback.data.split("_")[2])
    except (ValueError, IndexError):
        await callback.answer("❌ Ошибка", show_alert=True)
        return
    remove_required_channel(chat_id)
    await callback.message.edit_text("✅ Канал удалён из обязательных.")
    await callback.answer()


# ========== SUBSCRIPTION CHECK CALLBACK ==========
@dp.callback_query(F.data == "check_sub")
async def check_sub(callback: types.CallbackQuery):
    not_subscribed = await _check_user_subscriptions(callback.from_user.id)
    if not not_subscribed:
        try:
            await callback.message.edit_text("✅ Спасибо за подписку! Используй /start или меню.")
        except Exception:
            await callback.message.answer("✅ Спасибо за подписку!")
        await callback.answer("Готово!")
    else:
        await callback.answer("❌ Ты ещё не подписан на все каналы", show_alert=True)


# ========== ADMIN: BROADCAST ==========
@dp.callback_query(F.data == "admin_broadcast")
async def admin_broadcast_start(callback: types.CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Только для админа", show_alert=True)
        return
    await callback.message.answer("📣 Отправь текст для рассылки всем пользователям бота:")
    await state.set_state(AdminBroadcastStates.waiting_for_message)
    await callback.answer()


@dp.message(AdminBroadcastStates.waiting_for_message)
async def admin_broadcast_send(message: types.Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        await state.clear()
        return
    text = message.text or message.caption
    if not text:
        await message.answer("❌ Пустое сообщение. Отправь текст.")
        return
    await state.clear()
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("SELECT user_id FROM users")
    user_ids = [r[0] for r in cur.fetchall()]
    conn.close()
    sent = 0
    failed = 0
    status = await message.answer(f"📣 Рассылка началась... 0/{len(user_ids)}")
    for i, uid in enumerate(user_ids, 1):
        try:
            await bot.send_message(uid, text)
            sent += 1
        except Exception:
            failed += 1
        if i % 25 == 0:
            try:
                await status.edit_text(f"📣 Рассылка... {i}/{len(user_ids)}")
            except Exception:
                pass
        await asyncio.sleep(0.05)
    await message.answer(f"✅ Готово!\nДоставлено: {sent}\nОшибок: {failed}")


# ========== ADMIN: PAYMENT STATS ==========
@dp.callback_query(F.data == "admin_stats")
async def admin_stats(callback: types.CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Только для админа", show_alert=True)
        return
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("SELECT value FROM stats WHERE key = 'total_deposited'")
    total_deposited = float((cur.fetchone() or [0])[0])
    cur.execute("SELECT value FROM stats WHERE key = 'total_withdrawn'")
    total_withdrawn = float((cur.fetchone() or [0])[0])
    cur.execute("SELECT value FROM stats WHERE key = 'total_paid'")
    total_paid = float((cur.fetchone() or [0])[0])
    cur.execute("SELECT COUNT(*), COALESCE(SUM(amount), 0) FROM invoices WHERE status = 'active'")
    pending_count, pending_sum = cur.fetchone()
    cur.execute("SELECT COUNT(*), COALESCE(SUM(amount), 0) FROM invoices WHERE status = 'paid'")
    paid_count, paid_sum = cur.fetchone()
    cur.execute("SELECT COUNT(*) FROM users")
    users_count = cur.fetchone()[0]
    cur.execute("SELECT COALESCE(SUM(balance), 0) FROM users")
    total_user_balance = cur.fetchone()[0]
    cur.execute("SELECT COUNT(*) FROM tasks WHERE status = 'pending'")
    active_tasks = cur.fetchone()[0]
    cur.execute("SELECT COUNT(*) FROM tasks WHERE status = 'completed'")
    completed_tasks = cur.fetchone()[0]
    conn.close()
    c = get_currency()
    text = (
        "📊 <b>Статистика платежей</b>\n\n"
        f"💎 <b>Всего пополнено:</b> {total_deposited:.2f} {c}\n"
        f"💸 <b>Всего выведено:</b> {total_withdrawn:.2f} {c}\n"
        f"💰 <b>Выплачено за задания:</b> {total_paid:.2f} {c}\n\n"
        f"📥 <b>Оплаченных счетов:</b> {paid_count} (на {paid_sum:.2f} {c})\n"
        f"⏳ <b>Ждут оплаты:</b> {pending_count} (на {pending_sum:.2f} {c})\n\n"
        f"👥 <b>Пользователей:</b> {users_count}\n"
        f"💼 <b>Сумма балансов всех юзеров:</b> {total_user_balance:.2f} {c}\n\n"
        f"📋 <b>Активных заданий:</b> {active_tasks}\n"
        f"✅ <b>Выполнено заданий:</b> {completed_tasks}"
    )
    await callback.message.answer(text, parse_mode="HTML")
    await callback.answer()


# ========== RUN ==========
async def main():
    init_db()
    dp.message.middleware(SubscriptionMiddleware())
    dp.callback_query.middleware(SubscriptionMiddleware())
    print("✅ Бот запущен!")
    asyncio.create_task(poll_invoices_loop())
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
