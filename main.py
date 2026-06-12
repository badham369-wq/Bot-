import os
import random
import time
import threading
import logging

import telebot
from telebot import types
import requests
from flask import Flask

from words import WORDS_DATA

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------
BOT_TOKEN = os.environ.get("BOT_TOKEN", "8873408406:AAFqDnaHbghDY6IauH2nwV8dkD-pi8HuZ9k")
TEACHER_CHAT_ID = 6455710768

# Authorized user database
USER_DATABASE = {
    "theend70": {"name": "MsEzoza", "role": "Teacher"},
    "minotaur1": {"name": "Ahmad", "role": "Student"},
    "mlbbbbnn": {"name": "Adham", "role": "Student"},
}

# Teacher can also be matched by chat ID
TEACHER_CHAT_IDS = {6455710768}

# Attempt limit toggle — set to a positive integer to enforce, or None for unlimited
ATTEMPT_LIMIT = None

# Number of questions per test
QUESTIONS_PER_TEST = 30

# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Bot
# ---------------------------------------------------------------------------
bot = telebot.TeleBot(BOT_TOKEN, parse_mode="HTML")

# ---------------------------------------------------------------------------
# In-memory state
# user_states[user_id] = {
#   "unit": str,
#   "questions": list[dict],
#   "index": int,
#   "correct": int,
#   "incorrect": int,
#   "wrong_words": list[str],
#   "attempt": int,
#   "message_id": int,
#   "user_info": dict,
# }
# user_attempts[user_id] = int
# ---------------------------------------------------------------------------
user_states: dict[int, dict] = {}
user_attempts: dict[int, int] = {}

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
UNITS = list(WORDS_DATA.keys())


def get_user_record(user: types.User) -> dict | None:
    """Return the database record for an authorized user, or None."""
    if user.id in TEACHER_CHAT_IDS:
        return {"name": "MsEzoza", "role": "Teacher"}
    if user.username:
        return USER_DATABASE.get(user.username.lower())
    return None


def is_allowed(user: types.User) -> bool:
    """Return True if user is in the authorized database."""
    return get_user_record(user) is not None


def get_user_name(user: types.User) -> str:
    """Return the database name for a user."""
    record = get_user_record(user)
    return record["name"] if record else "Noma'lum"


def get_unit_wrong_pool(unit: str, correct_answer: str, target_lang: str) -> list[str]:
    """Get wrong answers from the same unit."""
    unit_words = list(WORDS_DATA[unit].items())
    if target_lang == "uzbek":
        pool = [u for e, u in unit_words if u != correct_answer]
    else:
        pool = [e for e, u in unit_words if e != correct_answer]
    return pool


def get_all_wrong_pool(correct_answer: str, target_lang: str) -> list[str]:
    """Get wrong answers from all units."""
    pool = []
    for words in WORDS_DATA.values():
        for e, u in words.items():
            if target_lang == "uzbek":
                if u != correct_answer:
                    pool.append(u)
            else:
                if e != correct_answer:
                    pool.append(e)
    return pool


def build_choices(unit: str, correct_answer: str, target_lang: str) -> list[str]:
    """
    Build 4 unique choices (1 correct + 3 wrong) from the same unit.
    target_lang: 'uzbek' if we need Uzbek translations, 'english' if we need English words.
    """
    wrong_pool = get_unit_wrong_pool(unit, correct_answer, target_lang)

    # Deduplicate and remove the correct answer
    wrong_pool = list(dict.fromkeys(wrong_pool))
    wrong_pool = [w for w in wrong_pool if w != correct_answer]

    # If not enough, pad from all units
    if len(wrong_pool) < 3:
        all_pool = get_all_wrong_pool(correct_answer, target_lang)
        all_pool = list(dict.fromkeys(all_pool))
        all_pool = [w for w in all_pool if w != correct_answer and w not in wrong_pool]
        random.shuffle(all_pool)
        wrong_pool += all_pool

    # Pick 3 unique wrong answers
    if len(wrong_pool) >= 3:
        wrong = random.sample(wrong_pool, 3)
    else:
        wrong = wrong_pool
        while len(wrong) < 3:
            wrong.append(correct_answer)

    choices = wrong + [correct_answer]
    random.shuffle(choices)
    return choices


def build_test_questions(unit: str, count: int = QUESTIONS_PER_TEST) -> list[dict]:
    """
    Generate a shuffled list of {count} questions from the unit.
    Each question has a random direction and unique shuffled choices.
    """
    words = list(WORDS_DATA[unit].items())
    if len(words) < count:
        count = len(words)

    selected = random.sample(words, count)
    questions = []

    for english, uzbek in selected:
        direction = random.choice(["en_to_uz", "uz_to_en"])

        if direction == "en_to_uz":
            question_text = english
            correct_answer = uzbek
            choices = build_choices(unit, correct_answer, "uzbek")
        else:
            question_text = uzbek
            correct_answer = english
            choices = build_choices(unit, correct_answer, "english")

        questions.append({
            "question_text": question_text,
            "correct_answer": correct_answer,
            "choices": choices,
            "direction": direction,
            "english": english,
            "uzbek": uzbek,
        })

    return questions


def build_inline_markup(choices: list[str]) -> types.InlineKeyboardMarkup:
    """Build a 2×2 inline keyboard from 4 choices."""
    labels = ["A", "B", "C", "D"]
    markup = types.InlineKeyboardMarkup(row_width=2)
    buttons = []
    for i, label in enumerate(labels):
        buttons.append(
            types.InlineKeyboardButton(f"{label}) {choices[i]}", callback_data=f"ans_{i}")
        )
    markup.add(*buttons)
    return markup


def send_main_menu(chat_id: int, text: str = "Unitni tanlang:") -> None:
    markup = types.ReplyKeyboardMarkup(resize_keyboard=True, row_width=2)
    buttons = [types.KeyboardButton(unit) for unit in UNITS]
    markup.add(*buttons)
    bot.send_message(chat_id, text, reply_markup=markup)


def send_question_edit(chat_id: int, message_id: int, state: dict) -> None:
    """Edit the existing quiz message to show the current question."""
    idx = state["index"]
    questions = state["questions"]

    if idx >= len(questions):
        return

    q = questions[idx]
    total = len(questions)
    progress = f"[{idx + 1}/{total}]"

    text = f"{progress} So'zni toping:\n\n<b>{q['question_text']}</b>"
    markup = build_inline_markup(q["choices"])

    try:
        bot.edit_message_text(
            text,
            chat_id=chat_id,
            message_id=message_id,
            reply_markup=markup,
        )
    except Exception as e:
        logger.error("Failed to edit question message: %s", e)
        msg = bot.send_message(chat_id, text, reply_markup=markup)
        state["message_id"] = msg.message_id


def send_question_new(chat_id: int, state: dict) -> int:
    """Send a new quiz message and return its message_id."""
    idx = state["index"]
    questions = state["questions"]
    total = len(questions)
    progress = f"[{idx + 1}/{total}]"

    q = questions[idx]
    text = f"{progress} So'zni toping:\n\n<b>{q['question_text']}</b>"
    markup = build_inline_markup(q["choices"])

    msg = bot.send_message(chat_id, text, reply_markup=markup)
    return msg.message_id


def finish_test(chat_id: int, user_id: int) -> None:
    state = user_states.pop(user_id, {})
    correct = state.get("correct", 0)
    incorrect = state.get("incorrect", 0)
    unit = state.get("unit", "?")
    attempt = state.get("attempt", 1)
    wrong_words = state.get("wrong_words", [])
    total_questions = len(state.get("questions", []))

    user_info = state.get("user_info", {})
    db_name = user_info.get("db_name", "Noma'lum")
    username = user_info.get("username", "yo'q")

    # Result to student
    result_text = (
        f"✅ Test yakunlandi!\n\n"
        f"Unit: <b>{unit}</b>\n"
        f"Urinish: <b>{attempt}</b>\n"
        f"To'g'ri: <b>{correct}</b> / {total_questions}\n"
        f"Noto'g'ri: <b>{incorrect}</b> / {total_questions}\n\n"
        f"Natijangiz tekshirish uchun muvaffaqiyatli tarzda ustozga yuborildi! 🤝"
    )
    send_main_menu(chat_id, result_text)

    # Teacher report
    if wrong_words:
        wrong_lines = "\n".join(f"{i + 1}. {w}" for i, w in enumerate(wrong_words))
    else:
        wrong_lines = "Xatolar mavjud emas! Mukammal!"

    teacher_report = (
        f"📊 Yangi test natijalari\n\n"
        f"👤 Ism: {db_name}\n"
        f"🔗 Username: @{username}\n"
        f"📚 Unit: {unit}\n"
        f"🔢 Urinish: {attempt}\n"
        f"✅ To'g'ri: {correct} / {total_questions}\n"
        f"❌ Noto'g'ri: {incorrect} / {total_questions}\n\n"
        f"❌ Xato qilingan so'zlar ro'yxati:\n"
        f"{wrong_lines}"
    )

    try:
        bot.send_message(TEACHER_CHAT_ID, teacher_report)
    except Exception as e:
        logger.error("Could not send report to teacher: %s", e)


# ---------------------------------------------------------------------------
# Handlers
# ---------------------------------------------------------------------------
@bot.message_handler(commands=["start", "help"])
def handle_start(message: types.Message) -> None:
    if not is_allowed(message.from_user):
        bot.send_message(
            message.chat.id,
            "Ushbu bot faqat maxsus foydalanuvchilar uchun xizmat ko'rsatadi.",
        )
        return

    db_name = get_user_name(message.from_user)
    if db_name == "MsEzoza":
        send_main_menu(
            message.chat.id,
            "👋 Xush kelibsiz, ustoz MsEzoza\n\nO'quvchilar test topshirganida natijalar sizga avtomatik yuboriladi.\n\nSiz ham test yechmoqchimisiz? Unitni tanlang:",
        )
    else:
        send_main_menu(
            message.chat.id,
            f"Salom, <b>{db_name}</b>! 👋\nQaysi unitni test qilmoqchisiz?",
        )


@bot.message_handler(func=lambda m: m.text in UNITS)
def handle_unit_selection(message: types.Message) -> None:
    if not is_allowed(message.from_user):
        bot.send_message(
            message.chat.id,
            "Ushbu bot faqat maxsus foydalanuvchilar uchun xizmat ko'rsatadi.",
        )
        return

    unit = message.text
    user_id = message.from_user.id
    chat_id = message.chat.id

    # Check for empty unit
    if not WORDS_DATA[unit]:
        bot.send_message(chat_id, "Bu unit testlari hozircha mavjud emas.")
        send_main_menu(chat_id)
        return

    # Attempt limit check
    if ATTEMPT_LIMIT is not None:
        used = user_attempts.get(user_id, 0)
        if used >= ATTEMPT_LIMIT:
            bot.send_message(
                chat_id,
                f"Siz <b>{unit}</b> uchun maksimal urinishlar ({ATTEMPT_LIMIT}) soniga yetdingiz.",
            )
            send_main_menu(chat_id)
            return

    # Track attempts
    user_attempts[user_id] = user_attempts.get(user_id, 0) + 1
    attempt_num = user_attempts[user_id]

    # Build 30 random questions
    questions = build_test_questions(unit, QUESTIONS_PER_TEST)

    db_name = get_user_name(message.from_user)
    username = message.from_user.username or "yo'q"

    user_states[user_id] = {
        "unit": unit,
        "questions": questions,
        "index": 0,
        "correct": 0,
        "incorrect": 0,
        "wrong_words": [],
        "attempt": attempt_num,
        "message_id": None,
        "user_info": {
            "db_name": db_name,
            "username": username,
            "full_name": message.from_user.full_name,
        },
    }

    # Clear reply keyboard and start the quiz
    bot.send_message(
        chat_id,
        f"<b>{unit}</b> testi boshlanmoqda... 🚀",
        reply_markup=types.ReplyKeyboardRemove(),
    )

    # Send the first question as a new message
    msg_id = send_question_new(chat_id, user_states[user_id])
    user_states[user_id]["message_id"] = msg_id


@bot.callback_query_handler(func=lambda call: call.data.startswith("ans_"))
def handle_inline_answer(call: types.CallbackQuery) -> None:
    if not is_allowed(call.from_user):
        bot.answer_callback_query(call.id, "Ruxsat berilmagan.")
        return

    user_id = call.from_user.id
    chat_id = call.message.chat.id
    state = user_states.get(user_id)

    if not state or not state.get("questions"):
        bot.answer_callback_query(call.id, "Xatolik yuz berdi.")
        return

    idx = int(call.data.split("_")[1])
    q = state["questions"][state["index"]]
    user_answer = q["choices"][idx]
    correct = user_answer == q["correct_answer"]

    if correct:
        state["correct"] += 1
        feedback = "✅ To'g'ri!"
    else:
        state["incorrect"] += 1
        wrong_entry = f"{q['question_text']} — {user_answer} (To'g'ri javob: {q['correct_answer']})"
        state["wrong_words"].append(wrong_entry)
        feedback = "❌ Noto'g'ri!"

    bot.answer_callback_query(call.id, feedback)

    # Move to next question
    state["index"] += 1

    if state["index"] >= len(state["questions"]):
        # Test finished
        finish_test(chat_id, user_id)
    else:
        # Edit the same message to show the next question
        send_question_edit(chat_id, state["message_id"], state)


@bot.message_handler(func=lambda m: True)
def handle_unknown(message: types.Message) -> None:
    if not is_allowed(message.from_user):
        bot.send_message(
            message.chat.id,
            "Ushbu bot faqat maxsus foydalanuvchilar uchun xizmat ko'rsatadi.",
        )
        return

    # If user has an active quiz, remind them to use the inline buttons
    if message.from_user.id in user_states:
        bot.send_message(
            message.chat.id,
            "Iltimos, testni davom ettirish uchun savol ostidagi inline tugmalardan foydalaning.",
        )
        return

    send_main_menu(message.chat.id, "Iltimos, menyudan unitni tanlang.")


# ---------------------------------------------------------------------------
# Keep-alive Flask server
# ---------------------------------------------------------------------------
keep_alive_app = Flask(__name__)


@keep_alive_app.route("/")
def index():
    return "Bot is active!", 200


def run_flask():
    keep_alive_app.run(host="0.0.0.0", port=9000)


def ping_self():
    while True:
        time.sleep(30)
        try:
            requests.get("http://127.0.0.1:9000/", timeout=10)
        except Exception as e:
            logger.warning("Self-ping failed: %s", e)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    # Start Flask keep-alive in background
    flask_thread = threading.Thread(target=run_flask, daemon=True)
    flask_thread.start()

    # Start self-pinger in background
    ping_thread = threading.Thread(target=ping_self, daemon=True)
    ping_thread.start()

    logger.info("Bot started. Polling...")

    # Crash-proof polling loop
    while True:
        try:
            bot.infinity_polling(timeout=30, long_polling_timeout=20)
        except Exception as e:
            logger.error("Polling crashed: %s — restarting in 5 seconds...", e)
            time.sleep(5)
