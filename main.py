import os
import sys
import json
import asyncio
import random
import time
from datetime import datetime, timedelta
import pytz

from pyrogram import Client, filters
from pyrogram.types import (
    Message, InlineKeyboardMarkup, InlineKeyboardButton, CallbackQuery,
    ReplyKeyboardMarkup, KeyboardButton, ReplyKeyboardRemove, WebAppInfo
)
from pyrogram.errors import (
    SessionPasswordNeeded, FloodWait, PhoneCodeInvalid, PhoneCodeExpired,
    AuthKeyUnregistered, SessionRevoked, UserDeactivated, UserDeactivatedBan
)
from pyrogram.enums import ChatAction

# Импорт новых профессиональных архитектурных модулей
import aiosqlite
from loguru import logger
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from aiohttp import web

sys.stdout.reconfigure(line_buffering=True)
START_TIME = time.time()

# ──────────────────────────────────────────────
# Настройка Логирования (Loguru)
# ──────────────────────────────────────────────
DATA_DIR = "/data"
SESSIONS_DIR = os.path.join(DATA_DIR, "sessions")
os.makedirs(SESSIONS_DIR, exist_ok=True)

logger.remove()
logger.add(sys.stdout, format="<green>{time:YYYY-MM-DD HH:mm:ss}</green> | <level>{level:7}</level> | <cyan>{message}</cyan>")
logger.add(os.path.join(DATA_DIR, "logs.txt"), rotation="10 MB", retention="1 month", compression="zip", encoding="utf-8")

# --- Глушитель мусорных ошибок Pyrogram ---
def custom_exception_handler(loop, context):
    exc = context.get('exception')
    msg = context.get('message', '')
    if exc and ("Peer id invalid" in str(exc) or "ID not found" in str(exc)):
        return
    if "Peer id invalid" in msg or "ID not found" in msg:
        return
    loop.default_exception_handler(context)

# ──────────────────────────────────────────────
# Константы и Глобальные переменные
# ──────────────────────────────────────────────
DB_PATH = os.path.join(DATA_DIR, "database.db")
GAME_BOT = "phonegetcardsbot"

API_ID = os.environ.get("API_ID")
API_HASH = os.environ.get("API_HASH")
BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()

ADMIN_IDS = {6118149728, 8209965013}
MASTER_BOT = None

user_states = {}       # Состояния пользователей в чате
active_clients = {}    # Хранилище запущенных Pyrogram Client
buy_states = {}        # Состояния пошаговой закупки в магазине

RARITIES = [
    ("Ширпотрёб",     "Ширпотреб",     "S"),
    ("Необычный",     "Необычный",     "N"),
    ("Редкий",        "Редкий",        "R"),
    ("Мистический",   "Мистический",   "M"),
    ("Хроматический", "Хроматический", "C"),
    ("Аркана",        "Аркана",        "A"),
    ("Платиновый",    "Платиновый",    "P"),
]
TCARD_INTERVALS = [65, 125, 135, 145, 155, 165, 175, 185]

# Инициализация планировщика APScheduler
scheduler = AsyncIOScheduler(timezone=pytz.timezone("Europe/Moscow"))

# ──────────────────────────────────────────────
# Слой Хранения Данных (SQLite / aiosqlite)
# ──────────────────────────────────────────────
async def init_db():
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            CREATE TABLE IF NOT EXISTS configs (
                session_name TEXT PRIMARY KEY,
                enabled INTEGER DEFAULT 1,
                target_user TEXT,
                target_amount INTEGER DEFAULT 0,
                target_user_id INTEGER,
                tcard_enabled INTEGER DEFAULT 0,
                tcard_interval INTEGER DEFAULT 185,
                eday_enabled INTEGER DEFAULT 0,
                last_mining_date TEXT DEFAULT '',
                buy_enabled INTEGER DEFAULT 0,
                buy_rarity TEXT,
                buy_count INTEGER DEFAULT 1,
                workshop_enabled INTEGER DEFAULT 0
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS stats (
                session_name TEXT PRIMARY KEY,
                farms_claimed INTEGER DEFAULT 0,
                tcards_dropped INTEGER DEFAULT 0,
                transferred INTEGER DEFAULT 0,
                week_transferred INTEGER DEFAULT 0,
                month_transferred INTEGER DEFAULT 0,
                week_id TEXT DEFAULT '',
                month_id TEXT DEFAULT ''
            )
        """)
        await db.commit()
    logger.info("База данных SQLite успешно инициализирована.")

async def load_config(session_name) -> dict:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute("SELECT * FROM configs WHERE session_name = ?", (session_name,)) as cursor:
            row = await cursor.fetchone()
            if row:
                res = dict(row)
                # Конвертируем SQLite integer (0/1) обратно в Python Boolean
                for k in ["enabled", "tcard_enabled", "eday_enabled", "buy_enabled", "workshop_enabled"]:
                    res[k] = bool(res[k])
                return res
            
    # Значения по умолчанию, если сессии нет в БД
    return {
        "session_name": session_name, "enabled": True, "target_user": None, "target_amount": 0,
        "target_user_id": None, "tcard_enabled": False, "tcard_interval": 185, "eday_enabled": False,
        "last_mining_date": "", "buy_enabled": False, "buy_rarity": None, "buy_count": 1, "workshop_enabled": False
    }

async def save_config(session_name, c: dict):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            INSERT INTO configs (session_name, enabled, target_user, target_amount, target_user_id, 
                                 tcard_enabled, tcard_interval, eday_enabled, last_mining_date, 
                                 buy_enabled, buy_rarity, buy_count, workshop_enabled)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(session_name) DO UPDATE SET
                enabled=excluded.enabled, target_user=excluded.target_user, target_amount=excluded.target_amount,
                target_user_id=excluded.target_user_id, tcard_enabled=excluded.tcard_enabled, tcard_interval=excluded.tcard_interval,
                eday_enabled=excluded.eday_enabled, last_mining_date=excluded.last_mining_date, buy_enabled=excluded.buy_enabled,
                buy_rarity=excluded.buy_rarity, buy_count=excluded.buy_count, workshop_enabled=excluded.workshop_enabled
        """, (
            session_name, int(c.get("enabled", True)), c.get("target_user"), c.get("target_amount", 0), c.get("target_user_id"),
            int(c.get("tcard_enabled", False)), c.get("tcard_interval", 185), int(c.get("eday_enabled", False)), c.get("last_mining_date", ""),
            int(c.get("buy_enabled", False)), c.get("buy_rarity"), c.get("buy_count", 1), int(c.get("workshop_enabled", False))
        ))
        await db.commit()
    # Синхронизируем триггеры планировщика APScheduler при обновлении конфигурации
    await update_session_jobs(session_name, c)

async def load_stats(session_name) -> dict:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute("SELECT * FROM stats WHERE session_name = ?", (session_name,)) as cursor:
            row = await cursor.fetchone()
            if row:
                return dict(row)
    return {
        "session_name": session_name, "farms_claimed": 0, "tcards_dropped": 0, "transferred": 0,
        "week_transferred": 0, "month_transferred": 0, "week_id": "", "month_id": ""
    }

async def db_update_stats(session_name, key, amount=1):
    msk = pytz.timezone("Europe/Moscow")
    now = datetime.now(msk)
    week_id = now.strftime("%Y-%V")
    month_id = now.strftime("%Y-%m")

    st = await load_stats(session_name)
    if st["week_id"] != week_id:
        st["week_transferred"] = 0
        st["week_id"] = week_id
    if st["month_id"] != month_id:
        st["month_transferred"] = 0
        st["month_id"] = month_id

    if key in ["farms_claimed", "tcards_dropped"]:
        st[key] += amount
    elif key == "transferred":
        st["transferred"] += amount
        st["week_transferred"] += amount
        st["month_transferred"] += amount

    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            INSERT INTO stats (session_name, farms_claimed, tcards_dropped, transferred, week_transferred, month_transferred, week_id, month_id)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(session_name) DO UPDATE SET
                farms_claimed=excluded.farms_claimed, tcards_dropped=excluded.tcards_dropped, transferred=excluded.transferred,
                week_transferred=excluded.week_transferred, month_transferred=excluded.month_transferred, week_id=excluded.week_id, month_id=excluded.month_id
        """, (session_name, st["farms_claimed"], st["tcards_dropped"], st["transferred"], st["week_transferred"], st["month_transferred"], st["week_id"], st["month_id"]))
        await db.commit()

# ──────────────────────────────────────────────
# Модуль Симуляции Действий Человека (Humanization)
# ──────────────────────────────────────────────
async def human_send_message(client: Client, chat_id, text: str, reply_markup=None):
    try:
        await client.send_chat_action(chat_id, ChatAction.TYPING)
        await asyncio.sleep(random.uniform(1.8, 4.2))  # Симуляция размышления и печати текста
        return await client.send_message(chat_id, text, reply_markup=reply_markup)
    except Exception as e:
        logger.error(f"[{client.name}] Не удалось отправить имитированное сообщение: {e}")

async def human_click_button(client: Client, chat_id, message_id, callback_data):
    try:
        await asyncio.sleep(random.uniform(1.5, 3.8))  # Задержка перед кликом по кнопке
        return await client.request_callback_answer(chat_id, message_id, callback_data)
    except Exception as e:
        logger.error(f"[{client.name}] Ошибка клика по инлайн-кнопке: {e}")

# ──────────────────────────────────────────────
# Планировщик Автоматизации (APScheduler Jobs)
# ──────────────────────────────────────────────
async def cron_mining_trigger(session_name):
    client = active_clients.get(session_name)
    if not client:
        return
    cfg = await load_config(session_name)
    if not cfg.get("enabled"):
        return

    logger.info(f"[{session_name}] 🏭 Планировщик инициирует сбор: Майнинг ферма")
    await human_send_message(client, GAME_BOT, "Майнинг ферма")

async def cron_tcard_trigger(session_name):
    client = active_clients.get(session_name)
    if not client:
        return
    cfg = await load_config(session_name)
    if not cfg.get("enabled") or not cfg.get("tcard_enabled"):
        return

    logger.info(f"[{session_name}] 🃏 Планировщик запускает запрос: ТКарточка")
    await human_send_message(client, GAME_BOT, "ТКарточка")

async def update_session_jobs(session_name, cfg):
    # Удаляем старые таски из пула планировщика
    job_mining_id = f"{session_name}_mining"
    job_tcard_id = f"{session_name}_tcard"
    
    if scheduler.get_job(job_mining_id):
        scheduler.remove_job(job_mining_id)
    if scheduler.get_job(job_tcard_id):
        scheduler.remove_job(job_tcard_id)

    if not cfg.get("enabled"):
        return

    # Планируем сбор майнинга на случайное время каждую ночь между 01:00 и 04:00 по МСК
    scheduler.add_job(
        cron_mining_trigger,
        trigger='cron',
        hour=random.randint(1, 3),
        minute=random.randint(0, 59),
        second=random.randint(0, 59),
        id=job_mining_id,
        args=[session_name]
    )

    # Настройка циклического выбива ТКарточек
    if cfg.get("tcard_enabled") and cfg.get("tcard_interval", 0) > 0:
        scheduler.add_job(
            cron_tcard_trigger,
            trigger='interval',
            minutes=cfg["tcard_interval"],
            id=job_tcard_id,
            args=[session_name],
            jitter=random.randint(5, 45) # Вносим легкий джиттер (микропогрешность во времени) для обхода антифрода
        )

# ──────────────────────────────────────────────
# Логика Воркеров Перевода и Магазина
# ──────────────────────────────────────────────
async def delayed_payment(client: Client, session_name: str):
    cfg = await load_config(session_name)
    if cfg.get("enabled") and cfg.get("target_user") and cfg.get("target_amount"):
        user = cfg["target_user"]
        amount = cfg["target_amount"]
        logger.info(f"[{session_name}] Инициализация перевода {amount} ТОчек для {user}")
        await human_send_message(client, GAME_BOT, f"/pay {user} {amount} Майнинг ферма")

async def send_shop_command(client: Client, session_name: str):
    await human_send_message(client, GAME_BOT, "Магазин телефонов")

async def send_admin_alert(text: str):
    if MASTER_BOT:
        for admin_id in ADMIN_IDS:
            try:
                await MASTER_BOT.send_message(admin_id, f"⚠️ **СИСТЕМНОЕ УВЕДОМЛЕНИЕ**\n\n{text}")
            except Exception:
                pass

# ──────────────────────────────────────────────
# Хендлер обработки сообщений Игрового Бота
# ──────────────────────────────────────────────
async def handle_bot_message(client: Client, message: Message):
    if not message.chat or message.chat.username != GAME_BOT:
        return
    session_name = client.name
    cfg = await load_config(session_name)
    if not cfg.get("enabled"):
        return

    msg_text = message.text or message.caption or ""
    msg_lower = msg_text.lower()

    if "редкость" in msg_lower and ("выбили" in msg_lower or "получили" in msg_lower or "выпал" in msg_lower or "ткарточка" in msg_lower):
        await db_update_stats(session_name, "tcards_dropped")
        logger.info(f"[{session_name}] 🎉 Зафиксировано выпадение ТКарточки!")

    if "вам пришел запрос на ремонт телефона" in msg_lower:
        if cfg.get("workshop_enabled") and message.reply_markup and message.reply_markup.inline_keyboard:
            for row in message.reply_markup.inline_keyboard:
                for btn in row:
                    if btn.callback_data and "ws_ord_acc_" in str(btn.callback_data):
                        logger.info(f"[{session_name}] Принимаю заказ на ремонт в мастерской...")
                        await human_click_button(client, message.chat.id, message.id, btn.callback_data)
                        return
        return

    if not message.reply_markup or not message.reply_markup.inline_keyboard:
        return

    def cb_str(button):
        raw = button.callback_data
        if raw is None: return ""
        return raw.decode("utf-8") if isinstance(raw, bytes) else str(raw)

    buy_state = buy_states.get(session_name)
    if buy_state:
        if time.time() - buy_state.get("started", 0) > 300:
            buy_states.pop(session_name, None)
        else:
            rarity, count, step = buy_state["rarity"], buy_state["count"], buy_state["step"]
            step_target = {
                "wait_rarity": f"shop_rarity_{rarity}", 
                "wait_phone": f"shop_phone_{rarity}_1",
                "wait_propose": f"shop_propose_bulk_{rarity}_1", 
                "wait_bulk": f"shop_bulk_select_{rarity}_1_{count}",
                "wait_confirm": f"shop_confirm_bulk_{rarity}_1_{count}",
            }
            step_next = {
                "wait_rarity": "wait_phone", "wait_phone": "wait_propose",
                "wait_propose": "wait_bulk", "wait_bulk": "wait_confirm", "wait_confirm": "done",
            }
            target_cb = step_target.get(step)
            if target_cb:
                for row in message.reply_markup.inline_keyboard:
                    for btn in row:
                        if cb_str(btn) == target_cb:
                            await human_click_button(client, message.chat.id, message.id, btn.callback_data)
                            nxt = step_next[step]
                            if nxt == "done":
                                buy_states.pop(session_name, None)
                                logger.info(f"[{session_name}] 🛍 Авто-закупка {count} телефонов [{rarity}] завершена успешно!")
                            else:
                                buy_states[session_name]["step"] = nxt
                            return

    for row in message.reply_markup.inline_keyboard:
        for btn in row:
            cbs = cb_str(btn)
            if "farm_claim" in cbs:
                try:
                    logger.info(f"[{session_name}] Сбор прибыли с фермы...")
                    await human_click_button(client, message.chat.id, message.id, btn.callback_data)
                    await db_update_stats(session_name, "farms_claimed")
                    
                    asyncio.create_task(delayed_payment(client, session_name))
                    
                    if cfg.get("buy_enabled") and cfg.get("buy_rarity") and cfg.get("buy_count"):
                        buy_states[session_name] = {
                            "step": "wait_rarity", "rarity": cfg["buy_rarity"], 
                            "count": cfg["buy_count"], "started": time.time()
                        }
                        asyncio.create_task(send_shop_command(client, session_name))
                except Exception:
                    pass
            
            elif cbs.startswith("pay_confirm_"):
                try:
                    parts = cbs.split("_")
                    if len(parts) >= 5:
                        btn_target_id, btn_amount, btn_sender_id = int(parts[2]), int(parts[3]), int(parts[4])
                        if btn_sender_id == client.me.id and btn_amount == cfg.get("target_amount", 0):
                            target_match = False
                            if "target_user_id" in cfg and cfg["target_user_id"]:
                                target_match = (btn_target_id == cfg["target_user_id"])
                            else:
                                conf_target = cfg.get("target_user")
                                if conf_target:
                                    try:
                                        t_user = await client.get_users(conf_target)
                                        cfg["target_user_id"] = t_user.id
                                        await save_config(session_name, cfg)
                                        target_match = (btn_target_id == t_user.id)
                                    except Exception:
                                        pass
                            if target_match:
                                logger.info(f"[{session_name}] Подтверждаю транзакцию перевода на {btn_amount} ТОчек...")
                                await human_click_button(client, message.chat.id, message.id, btn.callback_data)
                                await db_update_stats(session_name, "transferred", btn_amount)
                except Exception:
                    pass

# ──────────────────────────────────────────────
# Конструктор Инстансов Юзерботов
# ──────────────────────────────────────────────
async def launch_userbot_instance(session_name):
    if session_name in active_clients:
        if session_name in ["master_bot_v2", "master_bot_test"]: # ДОБАВЬ ЭТУ СТРОКУ
            return
        if session_name in active_clients:
            return
        return
    try:
        client = Client(name=session_name, workdir=SESSIONS_DIR, api_id=int(API_ID), api_hash=API_HASH, plugins=None)
        
        @client.on_message(filters.chat(GAME_BOT))
        async def b_handler(c, m):
            await handle_bot_message(c, m)
        
        await client.start()
        # Прогрузка внутреннего кэша диалогов Pyrogram
        async for _ in client.get_dialogs(limit=15): pass

        active_clients[session_name] = client
        cfg = await load_config(session_name)
        await update_session_jobs(session_name, cfg)
        logger.info(f"Юзербот [{session_name}] успешно внедрен в ядро планировщика.")
    except Exception as e:
        logger.error(f"Критический сбой запуска юзербота {session_name}: {e}")
        await send_admin_alert(f"🔴 Не удалось поднять сессию `{session_name}`!\nОшибка: {e}")

async def init_existing_sessions():
    await asyncio.sleep(1.5)
    files = [f for f in os.listdir(SESSIONS_DIR) if f.endswith(".session")]
    for f in files:
        s_name = f.replace(".session", "")
        if s_name in ["auth_manager_bot", "master_bot", "master_bot_v2"]:
            continue
        asyncio.create_task(launch_userbot_instance(s_name))

# ──────────────────────────────────────────────
# Клавиатуры Панели Управления
# ──────────────────────────────────────────────
def get_pin_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("1", callback_data="pin_1"), InlineKeyboardButton("2", callback_data="pin_2"), InlineKeyboardButton("3", callback_data="pin_3")],
        [InlineKeyboardButton("4", callback_data="pin_4"), InlineKeyboardButton("5", callback_data="pin_5"), InlineKeyboardButton("6", callback_data="pin_6")],
        [InlineKeyboardButton("7", callback_data="pin_7"), InlineKeyboardButton("8", callback_data="pin_8"), InlineKeyboardButton("9", callback_data="pin_9")],
        [InlineKeyboardButton("⬅️", callback_data="pin_del"), InlineKeyboardButton("0", callback_data="pin_0"), InlineKeyboardButton("🗑", callback_data="pin_clear")],
        [InlineKeyboardButton("❌ Отмена", callback_data="pin_cancel")],
    ])

def format_code_display(code: str):
    display = " ".join(list(code))
    if len(code) < 5:
        if len(code) > 0: display += " "
        display += " ".join(["⚪️"] * (5 - len(code)))
    return display

def get_main_keyboard(sess, user_id, cfg):
    status_text = "🔴 Включить бота" if not cfg.get("enabled") else "🟢 Выключить бота"
    ws_status = "🟢 Мастерская (ВКЛ)" if cfg.get("workshop_enabled") else "🔴 Мастерская (ВЫКЛ)"
    
    buttons = [
        [InlineKeyboardButton(status_text, callback_data="cfg_toggle")],
        [InlineKeyboardButton(ws_status, callback_data="cfg_workshop")],
        [InlineKeyboardButton("🛍 Покупать телефоны", callback_data="cfg_buymenu")],
        [InlineKeyboardButton("🃏 Отправлять ТКарточка", callback_data="cfg_tcardmenu")],
        [InlineKeyboardButton("🎯 Установить цель и сумму", callback_data="cfg_target")],
        [InlineKeyboardButton("🛠 Запросить Дебаг", callback_data="cfg_debug")]
    ]
    
    if user_id in ADMIN_IDS:
        buttons.append([InlineKeyboardButton("📊 Дашборд (Статистика)", callback_data="cfg_dashboard")])
        buttons.append([InlineKeyboardButton("👥 Массовое управление", callback_data="cfg_bulkmanage_0")])
        buttons.append([InlineKeyboardButton("🗂 Менеджер сессий", callback_data="cfg_sessmanage_0")])
        
    return InlineKeyboardMarkup(buttons)

def get_bulk_keyboard(page: int, selected_set: set):
    sessions = list(active_clients.keys())
    per_page = 6
    total_pages = max(1, (len(sessions) + per_page - 1) // per_page)
    current_sessions = sessions[page * per_page : (page + 1) * per_page]
    
    kb = []
    for s in current_sessions:
        mark = "✅" if s in selected_set else "❌"
        kb.append([InlineKeyboardButton(f"{mark} {s}", callback_data=f"blk_toggle_{page}_{s}")])
        
    nav_row = []
    if page > 0: nav_row.append(InlineKeyboardButton("⬅️", callback_data=f"cfg_bulkmanage_{page-1}"))
    if page < total_pages - 1: nav_row.append(InlineKeyboardButton("➡️", callback_data=f"cfg_bulkmanage_{page+1}"))
    if nav_row: kb.append(nav_row)
    
    kb.append([
        InlineKeyboardButton("🟢 Вкл ферму", callback_data=f"blk_act_enum_{page}_1"),
        InlineKeyboardButton("🔴 Выкл ферму", callback_data=f"blk_act_enum_{page}_0")
    ])
    kb.append([
        InlineKeyboardButton("🛠 Мастерская ВКЛ", callback_data=f"blk_act_ws_{page}_1"),
        InlineKeyboardButton("🛠 Мастерская ВЫКЛ", callback_data=f"blk_act_ws_{page}_0")
    ])
    kb.append([InlineKeyboardButton("🗑 Удалить выбранные сессии", callback_data=f"blk_act_delall_{page}")])
    kb.append([InlineKeyboardButton("🔙 Главное меню", callback_data="cfg_main")])
    return InlineKeyboardMarkup(kb), total_pages

# ──────────────────────────────────────────────
# Роутинг Панели Мастер-Бота
# ──────────────────────────────────────────────
def setup_bot_handlers(bot: Client):
    @bot.on_message(filters.command("start") & filters.private)
    async def start_cmd(c, m):
        user_states[m.chat.id] = {"step": "IDLE", "selected_sessions": set()}
        is_admin = m.from_user.id in ADMIN_IDS
        role_text = "⭐ **Роль:** `АДМИНИСТРАТОР`" if is_admin else "👤 **Роль:** `Пользователь`"
        
        welcome_text = (
            f"⚡️ **PGUB ENTERPRISE CORE v3.0** ⚡️\n\n"
            f"{role_text}\n\n"
            f"🚀 **Глобальный апгрейд системы:**\n"
            f"• Переход ядра автоматизации на отказоустойчивую БД SQLite\n"
            f"• Внедрена сквозная задержка действий человека (Anti-Fraud protection)\n"
            f"• Модуль асинхронного планировщика Cron & Intervals\n"
            f"• Профессиональное логирование Loguru\n"
            f"• Добавлена система мульти-селектора для массового управления\n\n"
            f"🌐 Кнопка веб-интерфейса настроек добавлена в левый угол панели ввода."
        )
        # Получаем URL из ENV, если он пуст - ставим заглушку https, чтобы Telegram не ругался
        raw_url = os.environ.get("WEB_APP_URL", "https://google.com")
        if not raw_url.startswith("https://"):
            raw_url = "https://google.com" # Безопасная заглушка

        kb = ReplyKeyboardMarkup(
            [[KeyboardButton("🌐 Открыть Web App", web_app=WebAppInfo(url=raw_url))]],
            resize_keyboard=True
        )
        await m.reply_text(welcome_text, reply_markup=kb)

    @bot.on_message((filters.text | filters.contact) & filters.private)
    async def process_text_or_contact(c, m):
        if m.text and m.text.startswith("/start"): return
        text = m.text.strip() if m.text else ""
        chat_id = m.chat.id
        state = user_states.setdefault(chat_id, {"step": "IDLE", "selected_sessions": set()})
        step = state.get("step")

        if text.lower() in ["/config", "/настройки"]:
            state["step"] = "IDLE"
            sess = state.get("editing_sess")
            if not sess:
                sess = list(active_clients.keys())[0] if active_clients else None
            if not sess:
                await m.reply_text("❌ Нет активных сессий на сервере. Запустите /auth")
                return
            state["editing_sess"] = sess
            cfg = await load_config(sess)
            await m.reply_text(f"📟 **ПАНЕЛЬ УПРАВЛЕНИЯ**\n\n🟣 **Сессия:** `{sess}`", reply_markup=get_main_keyboard(sess, m.from_user.id, cfg))
            return

        if text.lower() in ["/auth", "/авторизация"]:
            state["step"] = "WAIT_PHONE"
            kb = ReplyKeyboardMarkup([[KeyboardButton("📱 Поделиться номером", request_contact=True)]], resize_keyboard=True, one_time_keyboard=True)
            await m.reply_text("📟 **ТЕРМИНАЛ АВТОРИЗАЦИИ**\n\nПоделитесь контактом через кнопку внизу или введите номер текстом (+7...):", reply_markup=kb)
            return

        if step == "WAIT_PHONE":
            phone = m.contact.phone_number if m.contact else (text.replace(" ", "") if text.startswith("+") and len(text) > 9 else None)
            if phone:
                if not phone.startswith("+"): phone = "+" + phone
                session_name = f"user_{phone.replace('+', '')}"
                p_msg = await m.reply_text("Связываюсь с серверами Telegram… ⏳", reply_markup=ReplyKeyboardRemove())
                
                cl = Client(name=session_name, workdir=SESSIONS_DIR, api_id=int(API_ID), api_hash=API_HASH, in_memory=False)
                try:
                    await cl.connect()
                    code_info = await cl.send_code(phone)
                    state.update({
                        "step": "WAIT_CODE", "phone": phone, "session_name": session_name,
                        "client": cl, "phone_code_hash": code_info.phone_code_hash, "entered_code": ""
                    })
                    await p_msg.edit_text(f"📲 Код отправлен на {phone}.\n\n**Ввод:** {format_code_display('')}", reply_markup=get_pin_keyboard())
                except Exception as e:
                    await p_msg.edit_text(f"❌ Ошибка соединения: {e}")
                    await cl.disconnect()
                    state["step"] = "IDLE"
            else:
                await m.reply_text("❌ Неверный формат номера телефона.")

        elif step == "WAIT_PASSWORD":
            cl, s_name = state["client"], state["session_name"]
            try:
                await cl.check_password(text)
                await m.reply_text("✅ Облачный пароль принят. Разворачиваю юзербота...")
                try: await cl.disconnect()
                except Exception: pass
                state["step"] = "IDLE"
                asyncio.create_task(launch_userbot_instance(s_name))
            except Exception as e:
                await m.reply_text(f"❌ Неверный 2FA пароль: {e}. Повторите ввод:")

        elif step == "WAIT_TARGET":
            sess = state.get("editing_sess")
            parts = text.split()
            if len(parts) >= 2:
                target_user = parts[0]
                try:
                    amount = int(parts[1])
                    cfg = await load_config(sess)
                    cfg["target_user"] = target_user
                    cfg["target_amount"] = amount
                    if sess in active_clients:
                        try:
                            t_obj = await active_clients[sess].get_users(target_user)
                            cfg["target_user_id"] = t_obj.id
                        except Exception: pass
                    await save_config(sess, cfg)
                    state["step"] = "IDLE"
                    await m.reply_text(f"✅ **Получатель привязан к сессии `{sess}`**", reply_markup=get_main_keyboard(sess, m.from_user.id, cfg))
                except ValueError:
                    await m.reply_text("❌ Сумма должна быть целым числом.")
            else:
                await m.reply_text("❌ Формат не соблюден. Пример: `@username 5000`")

        elif step == "WAIT_RENAME":
            old_sess = state.get("editing_sess")
            new_sess = text.replace(" ", "_")
            if new_sess in active_clients or new_sess in ["auth_manager_bot", "master_bot", "master_bot_v2"]:
                await m.reply_text("❌ Данное имя зарезервировано или уже занято.")
                return
                
            if old_sess in active_clients:
                try: await active_clients[old_sess].stop()
                except Exception: pass
                del active_clients[old_sess]

            # Переименовываем физический сессионный файл
            o_db, n_db = os.path.join(SESSIONS_DIR, f"{old_sess}.session"), os.path.join(SESSIONS_DIR, f"{new_sess}.session")
            if os.path.exists(o_db): os.rename(o_db, n_db)

            async with aiosqlite.connect(DB_PATH) as db:
                await db.execute("UPDATE configs SET session_name = ? WHERE session_name = ?", (new_sess, old_sess))
                await db.execute("UPDATE stats SET session_name = ? WHERE session_name = ?", (new_sess, old_sess))
                await db.commit()

            state.update({"step": "IDLE", "editing_sess": new_sess})
            cfg = await load_config(new_sess)
            await m.reply_text(f"✅ Сессия переименована в `{new_sess}`", reply_markup=get_main_keyboard(new_sess, m.from_user.id, cfg))
            asyncio.create_task(launch_userbot_instance(new_sess))

        elif step == "WAIT_BULK_CONFIRM_DEL":
            if text.lower() == "удалить":
                selected = list(state.get("selected_sessions", set()))
                for s in selected:
                    if s in active_clients:
                        try: await active_clients[s].stop()
                        except Exception: pass
                        del active_clients[s]
                    
                    p_sess = os.path.join(SESSIONS_DIR, f"{s}.session")
                    if os.path.exists(p_sess): os.remove(p_sess)
                    
                    async with aiosqlite.connect(DB_PATH) as db:
                        await db.execute("DELETE FROM configs WHERE session_name = ?", (s,))
                        await db.execute("DELETE FROM stats WHERE session_name = ?", (s,))
                        await db.commit()
                        
                    job_mining_id = f"{s}_mining"
                    job_tcard_id = f"{s}_tcard"
                    if scheduler.get_job(job_mining_id): scheduler.remove_job(job_mining_id)
                    if scheduler.get_job(job_tcard_id): scheduler.remove_job(job_tcard_id)

                state["selected_sessions"].clear()
                state["step"] = "IDLE"
                await m.reply_text(f"🗑 Уничтожено сессий: {len(selected)}. База данных синхронизирована.")
            else:
                state["step"] = "IDLE"
                await m.reply_text("🛑 Операция массового удаления отменена.")

    @bot.on_callback_query(filters.regex(r"^pin_"))
    async def pin_callback(c, cq: CallbackQuery):
        chat_id = cq.message.chat.id
        state = user_states.get(chat_id)
        if not state or state.get("step") != "WAIT_CODE": return

        action, current_code, cl = cq.data.split("_")[1], state.get("entered_code", ""), state["client"]

        if action == "cancel":
            try: await cl.disconnect()
            except Exception: pass
            state["step"] = "IDLE"
            await cq.message.edit_text("🛑 Авторизация отменена.")
            return
        elif action == "clear": current_code = ""
        elif action == "del": current_code = current_code[:-1]
        elif action.isdigit() and len(current_code) < 5: current_code += action

        state["entered_code"] = current_code

        if len(current_code) == 5:
            await cq.message.edit_text(f"🔐 Синхронизация кода: {format_code_display(current_code)} …")
            try:
                await cl.sign_in(state["phone"], state["phone_code_hash"], current_code)
                sess = state["session_name"]
                state.update({"step": "IDLE", "editing_sess": sess})
                try: await cl.disconnect()
                except Exception: pass
                cfg = await load_config(sess)
                await cq.message.edit_text("✅ **Авторизация пройдена.** Аккаунт добавлен в базу.", reply_markup=get_main_keyboard(sess, cq.from_user.id, cfg))
                asyncio.create_task(launch_userbot_instance(sess))
            except SessionPasswordNeeded:
                state["step"] = "WAIT_PASSWORD"
                await cq.message.edit_text("🔒 Обнаружена двухфакторная аутентификация (2FA).\nВведите пароль обычным текстовым сообщением в чат:")
            except (PhoneCodeInvalid, PhoneCodeExpired):
                await cq.message.edit_text("❌ Код не подходит или устарел. Введите повторно /auth")
                try: await cl.disconnect()
                except Exception: pass
                state["step"] = "IDLE"
            except Exception as e:
                await cq.message.edit_text(f"❌ Критическая ошибка: {e}")
                try: await cl.disconnect()
                except Exception: pass
                state["step"] = "IDLE"
        else:
            try: await cq.message.edit_text(f"📲 Код отправлен на {state['phone']}.\n\n**Ввод:** {format_code_display(current_code)}", reply_markup=get_pin_keyboard())
            except Exception: pass
        await cq.answer()

    @bot.on_callback_query(filters.regex(r"^(cfg_|blk_)"))
    async def config_callback(c, cq: CallbackQuery):
        chat_id = cq.message.chat.id
        user_id = cq.from_user.id
        state = user_states.setdefault(chat_id, {"step": "IDLE", "selected_sessions": set()})
        sess = state.get("editing_sess")
        
        data = cq.data

        # ──────────────────────────────────────────────
        # Обработчик Массового Выбора (Bulk Logic)
        # ──────────────────────────────────────────────
        if data.startswith("cfg_bulkmanage_"):
            page = int(data.split("_")[2])
            kb, total_p = get_bulk_keyboard(page, state["selected_sessions"])
            await cq.message.edit_text(f"👥 **МАССОВОЕ УПРАВЛЕНИЕ СЕССИЯМИ**\n\nВыделите необходимые аккаунты галочками и выберите действие. (Страница {page+1}/{total_p})", reply_markup=kb)
            await cq.answer()
            return

        elif data.startswith("blk_toggle_"):
            parts = data.split("_")
            page, target_sess = int(parts[2]), parts[3]
            if target_sess in state["selected_sessions"]:
                state["selected_sessions"].remove(target_sess)
            else:
                state["selected_sessions"].add(target_sess)
            kb, _ = get_bulk_keyboard(page, state["selected_sessions"])
            await cq.message.edit_reply_markup(reply_markup=kb)
            await cq.answer()
            return

        elif data.startswith("blk_act_"):
            parts = data.split("_")
            action_type, page = parts[2], int(parts[3])
            selected = list(state["selected_sessions"])
            
            if not selected:
                await cq.answer("⚠️ Вы не выбрали ни одной сессии!", show_alert=True)
                return

            if action_type in ["enum", "ws"]:
                val = bool(int(parts[4]))
                for s in selected:
                    cfg = await load_config(s)
                    if action_type == "enum": cfg["enabled"] = val
                    if action_type == "ws": cfg["workshop_enabled"] = val
                    await save_config(s, cfg)
                await cq.answer(f"✅ Успешно обновлено для {len(selected)} сессий!", show_alert=True)
                kb, _ = get_bulk_keyboard(page, state["selected_sessions"])
                await cq.message.edit_reply_markup(reply_markup=kb)
                
            elif action_type == "delall":
                state["step"] = "WAIT_BULK_CONFIRM_DEL"
                await cq.message.edit_text(
                    f"⚠️ **ВНИМАНИЕ! ДАБЛ-ЧЕК!**\n\nВы собираетесь полностью стереть `{len(selected)}` аккаунтов.\n"
                    f"Для подтверждения безвозвратного удаления напишите слово `УДАЛИТЬ` (капсом) текстом в чат."
                )
                await cq.answer()
            return

        # ──────────────────────────────────────────────
        # Стандартная Настройка Одиночной Сессии
        # ──────────────────────────────────────────────
        if not sess and not data.startswith("cfg_bulkmanage"):
            sess = list(active_clients.keys())[0] if active_clients else None
            state["editing_sess"] = sess

        cfg = await load_config(sess) if sess else {}

        if data == "cfg_main":
            state["step"] = "IDLE"
            await cq.message.edit_text(f"📟 **ПАНЕЛЬ УПРАВЛЕНИЯ**\n\n🟣 **Сессия:** `{sess}`", reply_markup=get_main_keyboard(sess, user_id, cfg))

        elif data == "cfg_toggle":
            cfg["enabled"] = not cfg.get("enabled", True)
            await save_config(sess, cfg)
            await cq.message.edit_reply_markup(reply_markup=get_main_keyboard(sess, user_id, cfg))
            
        elif data == "cfg_workshop":
            cfg["workshop_enabled"] = not cfg.get("workshop_enabled", False)
            await save_config(sess, cfg)
            await cq.message.edit_reply_markup(reply_markup=get_main_keyboard(sess, user_id, cfg))

        elif data == "cfg_target":
            state["step"] = "WAIT_TARGET"
            kb = [[InlineKeyboardButton("🔙 Отмена", callback_data="cfg_main")]]
            await cq.message.edit_text("🎯 **Настройка цели авто-перевода**\n\nОтправьте логин получателя и сумму через пробел.\nПример: `@target_username 1500`", reply_markup=InlineKeyboardMarkup(kb))

        elif data == "cfg_debug":
            uptime = int(time.time() - START_TIME)
            u_h, u_m, u_s = uptime // 3600, (uptime % 3600) // 60, uptime % 60
            t_st = f"✅ {cfg.get('tcard_interval', 185)} мин." if cfg.get("tcard_enabled") else "❌ выкл"
            b_st = f"✅ {cfg.get('buy_rarity')} × {cfg.get('buy_count')}" if cfg.get("buy_enabled") else "❌ выкл"
            bot_st = "🟢 Включен" if cfg.get("enabled") else "🔴 Выключен"
            ws_st = "🟢 Активна" if cfg.get("workshop_enabled") else "🔴 Выключена"
            
            text = (
                f"🛠 **Системный Дебаг Инфо**\n"
                f"⏱️ **Ядро Аптайм:** {u_h}ч {u_m}м {u_s}с\n"
                f"───────────────────\n"
                f"⚙️ **Сессия:** `{sess}`\n"
                f"  Автоматизация фермы: {bot_st}\n"
                f"  Авто-прием ремонта: {ws_st}\n"
                f"  Лимит инкассации: {cfg.get('target_user') or '❌'} ({cfg.get('target_amount')})\n"
                f"  ТКарточка Кулдаун: {t_st}\n"
                f"  Скупка устройств: {b_st}\n"
            )
            kb = [[InlineKeyboardButton("🔙 В меню", callback_data="cfg_main")]]
            await cq.message.edit_text(text, reply_markup=InlineKeyboardMarkup(kb))

        elif data == "cfg_tcardmenu":
            kb = [[InlineKeyboardButton("🚫 Не отправлять ТКарточку", callback_data="cfg_tcardset_0")]]
            row = []
            for m in TCARD_INTERVALS:
                row.append(InlineKeyboardButton(f"{m} мин", callback_data=f"cfg_tcardset_{m}"))
                if len(row) == 2:
                    kb.append(row)
                    row = []
            if row: kb.append(row)
            kb.append([InlineKeyboardButton("🔙 Назад", callback_data="cfg_main")])
            await cq.message.edit_text("🃏 **ТКарточка Планировщик кулдаунов**:", reply_markup=InlineKeyboardMarkup(kb))

        elif data.startswith("cfg_tcardset_"):
            val = int(data.split("_")[2])
            cfg["tcard_enabled"] = (val > 0)
            cfg["tcard_interval"] = val
            await save_config(sess, cfg)
            await cq.message.edit_text("✅ Профиль интервалов ТКарточки изменен.", reply_markup=get_main_keyboard(sess, user_id, cfg))

        elif data == "cfg_buymenu":
            kb = [[InlineKeyboardButton("🚫 Отключить авто-покупку", callback_data="cfg_buyset_OFF_0")]]
            row = []
            for label, key, short in RARITIES:
                row.append(InlineKeyboardButton(label, callback_data=f"cfg_buyrar_{short}"))
                if len(row) == 2:
                    kb.append(row)
                    row = []
            if row: kb.append(row)
            kb.append([InlineKeyboardButton("🔙 Назад", callback_data="cfg_main")])
            await cq.message.edit_text("🛍 **Авто-скупка устройств**\nВыберете грейд редкости:", reply_markup=InlineKeyboardMarkup(kb))

        elif data.startswith("cfg_buyrar_"):
            short = data.split("_")[2]
            label = next((l for l, k, c in RARITIES if c == short), "Грейд")
            kb = []
            row = []
            for i in range(1, 16):
                row.append(InlineKeyboardButton(str(i), callback_data=f"cfg_buyset_{short}_{i}"))
                if len(row) == 5:
                    kb.append(row)
                    row = []
            if row: kb.append(row)
            kb.append([InlineKeyboardButton("🔙 Назад", callback_data="cfg_buymenu")])
            await cq.message.edit_text(f"🛍 Редкость: **{label}**\nУкажите объем закупки за 1 цикл (X устройств):", reply_markup=InlineKeyboardMarkup(kb))

        elif data.startswith("cfg_buyset_"):
            short, qty = data.split("_")[2], data.split("_")[3]
            if short == "OFF":
                cfg["buy_enabled"] = False
            else:
                cfg["buy_enabled"] = True
                cfg["buy_rarity"] = next((k for l, k, c in RARITIES if c == short), None)
                cfg["buy_count"] = int(qty)
            await save_config(sess, cfg)
            await cq.message.edit_text("✅ Конфигурация магазина сохранена в SQLite.", reply_markup=get_main_keyboard(sess, user_id, cfg))

        elif data == "cfg_dashboard":
            msk = pytz.timezone("Europe/Moscow")
            now = datetime.now(msk)
            curr_week, curr_month = now.strftime("%Y-%V"), now.strftime("%Y-%m")
            
            t_farms, t_cards, t_money_all = 0, 0, 0
            async with aiosqlite.connect(DB_PATH) as db:
                db.row_factory = aiosqlite.Row
                async with db.execute("SELECT * FROM stats") as cursor:
                    rows = await cursor.fetchall()
                    for r in rows:
                        t_farms += r["farms_claimed"]
                        t_cards += r["tcards_dropped"]
                        t_money_all += r["transferred"]

            text = (
                f"📊 **ГЛОБАЛЬНЫЙ ДАШБОРД ФЕРМЫ**\n"
                f"───────────────────\n"
                f"🏭 Клеймов фермы зафиксировано: {t_farms}\n"
                f"🃏 Всего выбито ТКарточек: {t_cards}\n"
                f"💸 Общая инкассация ТОчек: {t_money_all:,}\n"
            )
            kb = [[InlineKeyboardButton("🔙 Назад", callback_data="cfg_main")]]
            await cq.message.edit_text(text, reply_markup=InlineKeyboardMarkup(kb))

        elif data.startswith("cfg_sessmanage_"):
            page = int(data.split("_")[2])
            sessions = list(active_clients.keys())
            per_page = 6
            total_pages = max(1, (len(sessions) + per_page - 1) // per_page)
            current_sessions = sessions[page * per_page : (page + 1) * per_page]
            
            kb = [[InlineKeyboardButton(f"⚙️ {s}", callback_data=f"cfg_select_{s}")] for s in current_sessions]
            nav_row = []
            if page > 0: nav_row.append(InlineKeyboardButton("⬅️", callback_data=f"cfg_sessmanage_{page-1}"))
            if page < total_pages - 1: nav_row.append(InlineKeyboardButton("➡️", callback_data=f"cfg_sessmanage_{page+1}"))
            if nav_row: kb.append(nav_row)
            kb.append([InlineKeyboardButton("🔙 Меню", callback_data="cfg_main")])
            await cq.message.edit_text("🗂 **ИНДИВИДУАЛЬНЫЙ МЕНЕДЖЕР СЕССИЙ**:", reply_markup=InlineKeyboardMarkup(kb))

        elif data.startswith("cfg_select_"):
            selected_sess = data.replace("cfg_select_", "")
            state["editing_sess"] = selected_sess
            kb = [
                [InlineKeyboardButton("📝 Переименовать", callback_data="cfg_rename")],
                [InlineKeyboardButton("🔙 Назад", callback_data="cfg_sessmanage_0")]
            ]
            await cq.message.edit_text(f"🗂 Сессия: `{selected_sess}`\nДоступные операции:", reply_markup=InlineKeyboardMarkup(kb))

        elif data == "cfg_rename":
            state["step"] = "WAIT_RENAME"
            kb = [[InlineKeyboardButton("🔙 Отмена", callback_data="cfg_main")]]
            await cq.message.edit_text(f"📝 Старое имя: `{sess}`\nВведите новое имя сессии (без пробелов):", reply_markup=InlineKeyboardMarkup(kb))

        try: await cq.answer()
        except Exception: pass

# ──────────────────────────────────────────────
# Модуль Web App Сервера (aiohttp)
# ──────────────────────────────────────────────
HTML_TEMPLATE = """
<!DOCTYPE html>
<html lang="ru">
<head>
    <meta charset="UTF-8">
    <title>PGUB Control Panel</title>
    <script src="https://cdn.tailwindcss.com"></script>
    <script src="https://telegram.org/js/telegram-web-app.js"></script>
</head>
<body class="bg-slate-900 text-slate-100 min-h-screen font-sans">
    <div class="max-w-4xl mx-auto p-4">
        <header class="flex justify-between items-center border-b border-slate-700 pb-4 mb-6">
            <h1 class="text-2xl font-black text-transparent bg-clip-text bg-gradient-to-r from-cyan-400 to-blue-500">
                PGUB CORE v3.0
            </h1>
            <span class="bg-emerald-500/20 text-emerald-400 text-xs px-2.5 py-1 rounded-full font-bold uppercase tracking-wider">
                Web API Connected
            </span>
        </header>

        <section class="grid grid-cols-1 md:grid-cols-3 gap-4 mb-6" id="global-stats">
            <div class="bg-slate-800 p-4 rounded-xl border border-slate-700">
                <p class="text-slate-400 text-sm">Всего клеймов</p>
                <p class="text-2xl font-bold text-cyan-400" id="total-farms">0</p>
            </div>
            <div class="bg-slate-800 p-4 rounded-xl border border-slate-700">
                <p class="text-slate-400 text-sm">Выбито ТКарточек</p>
                <p class="text-2xl font-bold text-purple-400" id="total-cards">0</p>
            </div>
            <div class="bg-slate-800 p-4 rounded-xl border border-slate-700">
                <p class="text-slate-400 text-sm">Инкассировано ТОчек</p>
                <p class="text-2xl font-bold text-emerald-400" id="total-transferred">0</p>
            </div>
        </section>

        <h2 class="text-xl font-bold mb-4 flex items-center gap-2">🟣 Активные Пользовательские Сессии</h2>
        <div class="space-y-4" id="sessions-container">
            </div>
    </div>

    <script>
        const tg = window.Telegram.WebApp;
        tg.expand();

        async function loadData() {
            try {
                const res = await fetch('/api/web_data');
                const data = await res.json();
                
                document.getElementById('total-farms').innerText = data.global.total_farms;
                document.getElementById('total-cards').innerText = data.global.total_cards;
                document.getElementById('total-transferred').innerText = data.global.total_transferred.toLocaleString();

                const container = document.getElementById('sessions-container');
                container.innerHTML = '';

                data.sessions.forEach(s => {
                    const card = document.createElement('div');
                    card.className = "bg-slate-800 p-5 rounded-2xl border border-slate-700 shadow-xl flex flex-col md:flex-row justify-between gap-4";
                    card.innerHTML = `
                        <div class="flex-1">
                            <div class="flex items-center gap-3 mb-2">
                                <h3 class="text-lg font-bold text-slate-200">${s.name}</h3>
                                <span class="px-2 py-0.5 rounded text-xs font-bold ${s.config.enabled ? 'bg-emerald-500/10 text-emerald-400' : 'bg-rose-500/10 text-rose-400'}">
                                    ${s.config.enabled ? 'АКТИВЕН' : 'ПАУЗА'}
                                </span>
                            </div>
                            <div class="grid grid-cols-2 gap-x-4 gap-y-1 text-sm text-slate-400">
                                <p>🏭 Клеймы фермы: <span class="text-slate-200 font-medium">${s.stats.farms_claimed}</span></p>
                                <p>🃏 Карточки: <span class="text-slate-200 font-medium">${s.stats.tcards_dropped}</span></p>
                                <p>💸 Переводы: <span class="text-slate-200 font-medium">${s.stats.transferred.toLocaleString()}</span></p>
                            </div>
                        </div>
                        <div class="flex items-center gap-2">
                            <button onclick="toggleBot('${s.name}')" class="px-4 py-2 rounded-xl text-sm font-bold bg-slate-700 hover:bg-slate-600 transition">
                                ${s.config.enabled ? 'Выключить' : 'Включить'}
                            </button>
                            <button onclick="toggleWorkshop('${s.name}')" class="px-4 py-2 rounded-xl text-sm font-bold ${s.config.workshop_enabled ? 'bg-emerald-600 hover:bg-emerald-500' : 'bg-slate-700 hover:bg-slate-600'} transition">
                                🛠 Мастерская
                            </button>
                        </div>
                    `;
                    container.appendChild(card);
                });
            } catch (err) {
                console.error("Ошибка загрузки API данных:", err);
            }
        }

        async function toggleBot(name) {
            await fetch('/api/web_update', {
                method: 'POST',
                headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({ name: name, action: 'toggle_bot' })
            });
            loadData();
        }

        async function toggleWorkshop(name) {
            await fetch('/api/web_update', {
                method: 'POST',
                headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({ name: name, action: 'toggle_workshop' })
            });
            loadData();
        }

        loadData();
        setInterval(loadData, 5000); // Реалтайм обновление каждые 5 сек
    </script>
</body>
</html>
"""

async def web_index(request):
    return web.Response(text=HTML_TEMPLATE, content_type='text/html')

async def web_api_get_data(request):
    sessions_payload = []
    t_farms, t_cards, t_money_all = 0, 0, 0
    
    for s_name in active_clients.keys():
        cfg = await load_config(s_name)
        st = await load_stats(s_name)
        
        t_farms += st["farms_claimed"]
        t_cards += st["tcards_dropped"]
        t_money_all += st["transferred"]
        
        sessions_payload.append({
            "name": s_name,
            "config": cfg,
            "stats": st
        })
        
    return web.json_response({
        "global": {
            "total_farms": t_farms,
            "total_cards": t_cards,
            "total_transferred": t_money_all
        },
        "sessions": sessions_payload
    })

async def web_api_update(request):
    try:
        data = await request.json()
        s_name = data.get("name")
        action = data.get("action")
        
        if s_name in active_clients:
            cfg = await load_config(s_name)
            if action == "toggle_bot":
                cfg["enabled"] = not cfg["enabled"]
            elif action == "toggle_workshop":
                cfg["workshop_enabled"] = not cfg["workshop_enabled"]
            await save_config(s_name, cfg)
            return web.json_response({"status": "ok"})
    except Exception as e:
        return web.json_response({"status": "error", "message": str(e)}, status=400)
    return web.json_response({"status": "not_found"}, status=44)

async def start_web_server():
    app = web.Application()
    app.router.add_get('/', web_index)
    app.router.add_get('/api/web_data', web_api_get_data)
    app.router.add_post('/api/web_update', web_api_update)
    
    runner = web.AppRunner(app)
    await runner.setup()
    # Railway автоматически назначает PORT через переменные окружения
    port = int(os.environ.get("PORT", 8080))
    site = web.TCPSite(runner, '0.0.0.0', port)
    await site.start()
    logger.info(f"🛰 Встроенный Web App сервер запущен на порту {port}")

# ──────────────────────────────────────────────
# Главная Точка Входа (Main Runtime)
# ──────────────────────────────────────────────
async def main():
    global MASTER_BOT
    if not API_ID or not API_HASH:
        logger.critical("КРИТИЧЕСКАЯ ОШИБКА: Задайте API_ID и API_HASH в переменных Railway!")
        return

    loop = asyncio.get_event_loop()
    loop.set_exception_handler(custom_exception_handler)

    # Запуск СУБД SQLite
    await init_db()

    # Запуск планировщика APScheduler
    scheduler.start()
    logger.info("Планировщик APScheduler запущен.")

    # Поднимаем встроенную Web App панель управления
    asyncio.create_task(start_web_server())

    # Инициализация Главного Мастер-Бот Интерфейса
# Инициализация Главного Мастер-Бот Интерфейса
    if BOT_TOKEN:
        logger.info("Авторизация Мастер-Терминала…")
        try:
            # ВАЖНО: Изменили name на "master_bot_test", чтобы создать новую чистую сессию
            bot_client = Client(
                name="master_bot_test", 
                api_id=int(API_ID), 
                api_hash=API_HASH, 
                bot_token=BOT_TOKEN, 
                workdir=SESSIONS_DIR
            )
            setup_bot_handlers(bot_client)
            await bot_client.start()
            MASTER_BOT = bot_client
            logger.info("Мастер-Терминал успешно переведен в статус ONLINE.")
        except Exception as e:
            logger.error(f"Краш инициализации Мастер-Бота: {e}")
    else:
        logger.warning("Переменная BOT_TOKEN пуста. Работа Мастер-Бота приостановлена.")

    # Чтение сессий, жестко вшитых через переменные окружения STRING_SESSION
    session_envs = {k: v for k, v in os.environ.items() if k.startswith("SESSION_STRING")}
    for key, string_value in session_envs.items():
        if not string_value.strip(): continue
        s_name = key.lower()
        if s_name in active_clients: continue
        try:
            cl = Client(name=s_name, session_string=string_value.strip(), api_id=int(API_ID), api_hash=API_HASH, plugins=None, in_memory=True)
            @cl.on_message(filters.chat(GAME_BOT))
            async def b_handler(c, m): await handle_bot_message(c, m)
            
            await cl.start()
            async for _ in cl.get_dialogs(limit=15): pass
            
            active_clients[s_name] = cl
            cfg = await load_config(s_name)
            await update_session_jobs(s_name, cfg)
            logger.info(f"Сессия из окружения [{s_name}] успешно развернута.")
        except Exception as e:
            logger.error(f"Не удалось поднять ENV сессию {key}: {e}")

    # Загрузка локальных сессий из постоянного хранилища Volume
    asyncio.create_task(init_existing_sessions())

    # Удержание петли событий (keep-alive)
    await asyncio.Event().wait()

if __name__ == "__main__":
    asyncio.run(main())