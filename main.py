import os
import sqlite3
from datetime import datetime
import pytz
from pyrogram import Client, filters
from pyrogram.types import Message, InlineKeyboardMarkup, InlineKeyboardButton, CallbackQuery
from dotenv import load_dotenv

load_dotenv()

BOT_TOKEN = os.getenv("FEEDBACK_BOT_TOKEN")
GROUP_ID = int(os.getenv("GROUP_ID", -1003031761659))

# ПАРСИНГ СПИСКА АДМИНОВ
raw_admins = os.getenv("ADMIN_IDS")
ADMIN_IDS = [int(x.strip()) for x in raw_admins.split(",") if x.strip().isdigit()]

DB_PATH = "feedback_base.db"

bot = Client("arcade_feedback_bot", api_id=os.getenv("API_ID"), api_hash=os.getenv("API_HASH"), bot_token=BOT_TOKEN)

user_states = {}

CATEGORIES = {
    "ask": {"title": "❓ Задать вопрос", "text": "Приветствую! Задайте вопрос нашей модерации одним следующим сообщением. Модерация обязательно ответит Вам в порядке очереди. Спасибо."},
    "complaint": {"title": "🚨 Жалоба на администрацию", "text": "Приветствую! В данном пункте вы можете пожаловаться на администратора ТГК или группы ArcadePhoneGet. Приложите доказательства в виде скриншота или видео и описание ситуации. Модерация обязательно ответит Вам в порядке очереди. Спасибо."},
    "collab": {"title": "🤝 Заявка на сотрудничество", "text": "Приветствую! В данном пункте вы можете подать свою заявку на сотрудничество с каналом ArcadePhoneGet."},
    "suggest": {"title": "💡 Предложение по улучшению", "text": "Приветствую! Расскажите, где и что вы хотите усовершенствовать или добавить? Модерация обязательно ответит Вам в порядке очереди. Спасибо."},
    "admin_apply": {"title": "👔 Заявка на должность админа", "text": "Приветствую! Здесь вы можете оставить свою заявку на должность администратора. Модерация обязательно ответит Вам в порядке очереди. Спасибо."}
}

# --- КРАСИВОЕ ЛОГИРОВАНИЕ В КОНСОЛЬ ---
def log_terminal(status_type, username, user_id, info, content):
    now = datetime.now(pytz.timezone("Europe/Moscow")).strftime("%d.%m.%Y %H:%M:%S")
    user_str = f"@{username}" if username else "NoUsername"
    border = "═" * 60
    
    if status_type == "INBOUND":
        print(f"\n⚡️ [{now}] 📥 [ВХОДЯЩЕЕ ОБРАЩЕНИЕ] ⚡️\n{border}")
        print(f"👤 От кого: {user_str} | ID: {user_id}")
        print(f"🗂 Категория: {info}")
        print(f"📝 Текст/Медиа: {content}\n{border}\n")
    elif status_type == "OUTBOUND":
        print(f"\n✨ [{now}] 📤 [ОТПРАВЛЕН ОТВЕТ] ✨\n{border}")
        print(f"👔 Модератор: {user_str} | ID: {user_id}")
        print(f"🎯 Кому доставлено (ID юзера): {info}")
        print(f"💬 Ответ: {content}\n{border}\n")
    elif status_type == "BAN":
        print(f"\n🚫 [{now}] 🔒 [ПОЛЬЗОВАТЕЛЬ ЗАБАНЕН] 🚫\n{border}")
        print(f"👔 Админ: {user_str} | ID: {user_id}")
        print(f"🎯 ID Цели: {info}")
        print(f"📝 Причина: {content}\n{border}\n")
    elif status_type == "UNBAN":
        print(f"\n✅ [{now}] 🔓 [ПОЛЬЗОВАТЕЛЬ РАЗБАНИН] ✅\n{border}")
        print(f"👔 Админ: {user_str} | ID: {user_id}")
        print(f"🎯 ID Цели: {info}\n{border}\n")

def get_message_preview(message: Message) -> str:
    # 1. Если есть текст или подпись к медиа
    if message.text: return message.text
    elif message.caption: return f"[Медиа с текстом]: {message.caption}"
    
    # 2. Если текста нет, разбираем контент по косточкам
    elif message.photo: return "[📸 Фотография]"
    elif message.video: return "[🎥 Видеозапись]"
    elif message.video_note: return "[⏺ Видеосообщение (Кружочек)]"
    elif message.voice: return "[🎙 Голосовое сообщение]"
    elif message.audio: return "[🎵 Аудиофайл (Музыка)]"
    elif message.document: return f"[📄 Документ: {message.document.file_name}]"
    elif message.sticker: return f"[🎨 Стикер: {message.sticker.emoji if message.sticker.emoji else ''}]"
    elif message.animation: return "[🎞 GIF-анимация]"
    elif message.poll: return f"[📊 Опрос: {message.poll.question}]"
    elif message.contact: return f"[📇 Контакт: {message.contact.first_name}]"
    elif message.location: return "[📍 Геолокация]"
    elif message.dice: return f"[🎲 Интерактивный эмодзи: {message.dice.emoji}]"
    
    # 3. Сервисные сообщения группы (входы, выходы, закрепы)
    elif message.new_chat_members: return "[👋 Пользователь зашел в группу]"
    elif message.left_chat_member: return "[🚪 Пользователь покинул группу]"
    elif message.pinned_message: return "[📌 Закреплено сообщение]"
    
    # 4. Неизвестный формат
    return "[📦 Неизвестный тип медиа]"

# --- РАБОТА С СУБД ИНИЦИАЛИЗАЦИЯ ---
def init_db():
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    # Таблица связей сообщений
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS messages (
            chat_id INTEGER,
            msg_id INTEGER,
            user_id INTEGER,
            PRIMARY KEY (chat_id, msg_id)
        )
    """)
    # Таблица банов
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS banned_users (
            user_id INTEGER PRIMARY KEY,
            reason TEXT,
            banned_at TEXT
        )
    """)
    conn.commit()
    conn.close()

def save_relation(chat_id, msg_id, user_id):
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute("INSERT OR REPLACE INTO messages (chat_id, msg_id, user_id) VALUES (?, ?, ?)", (chat_id, msg_id, user_id))
    conn.commit()
    conn.close()

def get_user_by_msg(chat_id, msg_id):
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute("SELECT user_id FROM messages WHERE chat_id = ? AND msg_id = ?", (chat_id, msg_id))
    row = cursor.fetchone()
    conn.close()
    return row[0] if row else None

def ban_user(user_id, reason):
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    banned_at = datetime.now(pytz.timezone("Europe/Moscow")).strftime("%d.%m.%Y %H:%M:%S")
    cursor.execute("INSERT OR REPLACE INTO banned_users (user_id, reason, banned_at) VALUES (?, ?, ?)", (user_id, reason, banned_at))
    conn.commit()
    conn.close()

def unban_user(user_id):
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute("DELETE FROM banned_users WHERE user_id = ?", (user_id,))
    conn.commit()
    conn.close()

def is_banned(user_id):
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute("SELECT 1 FROM banned_users WHERE user_id = ?", (user_id,))
    row = cursor.fetchone()
    conn.close()
    return row is not None

# --- КЛАВИАТУРЫ ---
def get_main_menu_keyboard():
    buttons = []
    for code, info in CATEGORIES.items():
        buttons.append([InlineKeyboardButton(info["title"], callback_data=f"set_cat_{code}")])
    return InlineKeyboardMarkup(buttons)

def get_cancel_keyboard():
    return InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Назад в меню", callback_data="back_to_menu")]])

# ХЕНДЛЕР ОТПРАВКИ СООБЩЕНИЙ/МЕДИА В ГРУППУ (ДОСТУПЕН ТОЛЬКО ДЛЯ ID 6118149728)
@bot.on_message(filters.private & filters.user(6118149728) & filters.command("g"))
async def send_to_group_handler(client: Client, message: Message):
    # Получаем текст из сообщения или подписи к медиафайлу
    text_content = message.text or message.caption or ""
    
    # Отрезаем команду /g, оставляя только чистый текст
    parts = text_content.split(None, 1)
    clean_text = parts[1] if len(parts) == 2 else ""
    
    try:
        # Если прикреплено фото
        if message.photo:
            await client.send_photo(
                chat_id=GROUP_ID, 
                photo=message.photo.file_id, 
                caption=clean_text
            )
        # Если прикреплено видео
        elif message.video:
            await client.send_video(
                chat_id=GROUP_ID, 
                video=message.video.file_id, 
                caption=clean_text
            )
        # Если это просто текстовое сообщение
        else:
            if not clean_text:
                await message.reply_text("⚠️ **Использование:** `/g Текст` или отправьте фото/видео с подписью `/g Текст`")
                return
            await client.send_message(chat_id=GROUP_ID, text=clean_text)
            
        await message.reply_text("✅ Успешно опубликовано в админ-группе!")
        
    except Exception as e:
        await message.reply_text(f"🔴 Не удалось отправить: {e}")

# --- НОВЫЙ ХЕНДЛЕР: ДУБЛИРОВАНИЕ СООБЩЕНИЙ ИЗ ГРУППЫ В ТЕРМИНАЛ ---
@bot.on_message(filters.group & filters.chat(GROUP_ID))
async def group_terminal_logger(client: Client, message: Message):
    # 1. Вычисляем отправителя (обычный юзер, премиум без юзернейма или анонимный админ/канал)
    if message.from_user:
        if message.from_user.username:
            user_str = f"@{message.from_user.username}"
        else:
            user_str = f"{message.from_user.first_name} (без @username)"
    elif message.sender_chat:
        # Если пишет анонимный админ от имени группы или канала
        user_str = f"[Канал/Группа] {message.sender_chat.title}"
    else:
        user_str = "Аноним"

    # 2. Получаем контент сообщения через нашу мощную функцию
    content = get_message_preview(message)
    
    # 3. Печатаем строго в одну строку без задержек буфера (flush=True)
    print(f"{user_str}: {content}", flush=True)

# --- ХЕНДЛЕРЫ: РЕЖИМ ЗАБАСТОВКИ ---

@bot.on_message(filters.private)
async def strike_mode_handler(client: Client, message: Message):
    chat_id = message.chat.id
    
    # 1. Собираем данные нарушителя спокойствия
    now = datetime.now(pytz.timezone("Europe/Moscow")).strftime("%d.%m.%Y %H:%M:%S")
    username = message.from_user.username
    user_str = f"@{username}" if username else "Скрыт"
    first_name = message.from_user.first_name or "Без имени"
    
    # 2. Красивый вывод в terminal
    print(f"🪧 [{now}] Входящее во время ЗАБАСТОВКИ")
    print(f"   ├ Кто: {first_name} ({user_str})")
    print(f"   ├ ID:  {chat_id}")
    print(f"   └ Что: {get_message_preview(message)}")
    print("   " + "═"*40)

    # 3. Красивая заглушка для Админов
    if chat_id in ADMIN_IDS:
        text_admin = (
            "⚠️ **ВНИМАНИЕ** ⚠️\n\n"
            "Привет, Администратор!\n"
            "Система обратной связи официально приостановлена.\n"
            "**спасибо Unncer**.\n\n"
            "Любые входящие сообщения от пользователей сейчас просто логгируются в терминал сервера, но никуда не пересылаются.\n\nПодпишись на https://t.me/safetyxnet"
        )
        await message.reply_text(text_admin)
        
    # 4. Красивая заглушка для Юзеров
    else:
        text_user = (
            "🚧 **ПРИЕМНАЯ ЗАКРЫТА** 🚧\n\n"
            "Приветствуем в ArcadePhoneGet!\n"
            "К сожалению, официальный бот обратной связи в данный момент не функционирует.\n"
            "**спасибо Unncer**.\n\n"
            "Ваше сообщение никуда не отправлено.\n\nПодпишись на https://t.me/safetyxnet"
        )
        await message.reply_text(text_user)

if __name__ == "__main__":
    init_db()
    print("🔴 ВНИМАНИЕ: Бот запущен в режиме ЗАБАСТОВКИ!")
    print("Все функции пересылки отключены. Включен мониторинг чатов.")
    bot.run()