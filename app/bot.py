# app/bot.py
# ============================================
# Telegram-бот для AI CBT Trainer (MVP_v1) — корректное завершение /end
# Отмена «висящих» генераций, версия сессии, «спящий» режим
# ============================================

import sys, os, json, asyncio
from pathlib import Path
from datetime import datetime

from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command
from aiogram.types import Message, ReplyKeyboardMarkup, KeyboardButton, ReplyKeyboardRemove

# ---- path fix (импорт app.utils при запуске python app\bot.py)
BASE_DIR = Path(__file__).resolve().parents[1]
sys.path.append(str(BASE_DIR))

# ---- utils: логирование (fallback, если нет app.utils)
try:
    from app.utils import log_event as log_event_ext
except Exception:
    def log_event_ext(**kwargs):
        logs_dir = BASE_DIR / "data" / "logs"
        logs_dir.mkdir(parents=True, exist_ok=True)
        (logs_dir / f"log_{datetime.now().strftime('%Y%m%d')}.jsonl").open("a", encoding="utf-8").write(
            json.dumps({**kwargs, "ts": datetime.now().isoformat(timespec="seconds")}, ensure_ascii=False) + "\n"
        )

# ---- env
try:
    from dotenv import load_dotenv
    load_dotenv()
except Exception:
    pass

import re

def _safe_slug(s: str, max_len: int = 60) -> str:
    """Оставляем только латиницу/цифры/._- ; остальное заменяем на '_'."""
    s = re.sub(r"[^\w.\-]+", "_", s, flags=re.UNICODE)
    return s.strip("._-")[:max_len] or "topic"

# ---- состояние пользователей
USER_STATE: dict[int, dict] = {}     # {"topic": str|None, "history": list[dict], "step": int}
SLEEP_USERS: set[int] = set()        # «сон» после /end — игнорировать всё, кроме /start
SESS_VER: dict[int, int] = {}        # версия сессии на пользователя (растёт при /start и /end)
RUNNING_TASKS: dict[int, asyncio.Task] = {}  # текущая генерация (отменяем при /end)

# ---- промпт и темы
PROMPT_PATH = BASE_DIR / "prompts" / "prompt_cbt_trainer_v2.txt"
try:
    PROMPT_BASE = PROMPT_PATH.read_text(encoding="utf-8")
except Exception:
    PROMPT_BASE = (
        "Вы — ИИ-симулятор клиента КПТ и помощник преподавателя. Соблюдайте этические ограничения. "
        "Генерируйте реалистичную реплику клиента по выбранной теме и 4 варианта ответов терапевта (A–D) "
        "от корректного к менее корректному. Без баллов. Кратко, профессионально, по-русски."
    )

TOPICS = [
    "Прокрастинация и самокритика",
    "Повышенная личностная тревожность (например, тревожность перед публичными выступлениями)",
    "Страх неуспеха/неудачи",
    "Чувство вины (перед близкими/окружающими)",
    "Ревность и тревога в отношениях",
    "Страх перемен",
    "Проблемы выбора",
    "Проблемы в межличностных отношениях (с родителями, близкими, окружающими)",
    "Заниженная самооценка, неуверенность в собственной компетенции",
    "Психологическое выгорание",
    "Своя тема",
]

def topics_kb() -> ReplyKeyboardMarkup:
    # Кнопки «№. Короткое название» в 2 колонки
    def short(t: str) -> str:
        return (t[:28] + "…") if len(t) > 29 else t

    labels = [f"{i+1}. {short(t)}" for i, t in enumerate(TOPICS)]
    rows = []
    for i in range(0, len(labels), 2):
        pair = [KeyboardButton(text=labels[i])]
        if i + 1 < len(labels):
            pair.append(KeyboardButton(text=labels[i+1]))
        rows.append(pair)
    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True)

def topics_kb() -> ReplyKeyboardMarkup:
    # Кнопки 1..11 компактно
    rows = [
        [KeyboardButton(text=str(i)), KeyboardButton(text=str(i+1)), KeyboardButton(text=str(i+2))]
        for i in range(1, 10, 3)
    ]
    rows.append([KeyboardButton(text="10"), KeyboardButton(text="11")])
    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True)

def choice_kb() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="A"), KeyboardButton(text="B")],
            [KeyboardButton(text="C"), KeyboardButton(text="D")],
        ],
        resize_keyboard=True,
        one_time_keyboard=False,
    )

# ---- провайдеры и бот
PROVIDER = (os.getenv("PROVIDER") or "MISTRAL").strip().upper()
OPENAI_API_KEY = (os.getenv("OPENAI_API_KEY") or "").strip()
MISTRAL_API_KEY = (os.getenv("MISTRAL_API_KEY") or "").strip()
OPENAI_MODEL = os.getenv("OPENAI_MODEL", "gpt-4o-mini")
MISTRAL_MODEL = os.getenv("MISTRAL_MODEL", "mistral-small-latest")

BOT_TOKEN = os.getenv("BOT_TOKEN") or os.getenv("TELEGRAM_BOT_TOKEN") or "REPLACE_ME"
bot = Bot(BOT_TOKEN)
dp = Dispatcher()

print(
    f"ENV check → PROVIDER= {PROVIDER} | MISTRAL= {'set' if MISTRAL_API_KEY else 'unset'} | "
    f"OPENAI= {'set' if OPENAI_API_KEY else 'unset'} | BOT_TOKEN= {'set' if BOT_TOKEN and BOT_TOKEN!='REPLACE_ME' else 'unset'}"
)
# ---- LLM клиенты
_openai_client = None
_mistral_client = None

def get_openai_client():
    global _openai_client
    if _openai_client is not None:
        return _openai_client
    if not OPENAI_API_KEY:
        return None
    try:
        from openai import OpenAI
        _openai_client = OpenAI(api_key=OPENAI_API_KEY)
        return _openai_client
    except Exception:
        return None

def get_mistral_client():
    global _mistral_client
    if _mistral_client is not None:
        return _mistral_client
    if not MISTRAL_API_KEY:
        return None
    try:
        from mistralai import Mistral
        _mistral_client = Mistral(api_key=MISTRAL_API_KEY)
        return _mistral_client
    except Exception:
        return None

# ---- отменяемый вызов LLM (через to_thread)
async def call_llm(messages: list[dict]) -> str:
    def _openai_call_sync():
        client = get_openai_client()
        if not client:
            raise RuntimeError("OPENAI client unavailable")
        resp = client.chat.completions.create(
            model=OPENAI_MODEL,
            messages=messages,
            temperature=0.6,
            top_p=0.9,
        )
        return resp.choices[0].message.content.strip()

    def _mistral_call_sync():
        client = get_mistral_client()
        if not client:
            raise RuntimeError("MISTRAL client unavailable")
        resp = client.chat.complete(
            model=MISTRAL_MODEL,
            messages=messages,
            temperature=0.6,
            top_p=0.9,
        )
        return resp.choices[0].message.content.strip()

    if PROVIDER == "OPENAI":
        try:
            return await asyncio.to_thread(_openai_call_sync)
        except Exception as e:
            try:
                return await asyncio.to_thread(_mistral_call_sync)
            except Exception as ee:
                raise RuntimeError(f"LLM both failed: OPENAI={e} | MISTRAL={ee}")
    else:
        try:
            return await asyncio.to_thread(_mistral_call_sync)
        except Exception as e:
            try:
                return await asyncio.to_thread(_openai_call_sync)
            except Exception as ee:
                raise RuntimeError(f"LLM both failed: MISTRAL={e} | OPENAI={ee}")
# ---- сборка сообщений
def build_messages(topic: str, history: list[dict], user_reply: str | None) -> list[dict]:
    sys_text = (
        PROMPT_BASE
        + "\n\nФормат ответа строго такой:\n"
          "Клиент: <короткая реалистичная реплика по теме>\n\n"
          "Варианты ответов терапевта (A–D):\n"
          "A) ...\nB) ...\nC) ...\nD) ...\n\n"
          "Только текст. Без оценочных баллов и без комментариев после D."
    )

    compact = []
    for turn in history[-6:]:
        compact.append(f"Клиент: {turn.get('client','')}")
        ur = turn.get('user')
        if ur:
            compact.append(f"Терапевт: {ur}")
    hist_text = "\n".join(compact).strip()

    hist_block = f"История:\n{hist_text}\n" if hist_text else ""
    reply_block = f"Последний ответ терапевта: {user_reply}\n" if user_reply else ""
    user_task = (
        f"Тема тренировки: {topic}\n"
        f"{hist_block}"
        f"{reply_block}"
        "Сгенерируй НОВУЮ короткую реплику клиента по теме, затем блок A–D (корректность убывает от A к D)."
    )

    return [
        {"role": "system", "content": sys_text},
        {"role": "user", "content": user_task},
    ]

# ---- парсер клиента и опций A–D
def parse_client_and_options(text: str) -> tuple[str, list[str]]:
    client_line = ""
    options = ["", "", "", ""]
    lines = [l.strip() for l in text.splitlines() if l.strip()]

    for line in lines:
        if line.lower().startswith("клиент:"):
            client_line = line.split(":", 1)[1].strip()
            break

    for line in lines:
        low = line.lower()
        if low.startswith("a)"):
            options[0] = line.split(")", 1)[1].strip().strip('"')
        elif low.startswith("b)"):
            options[1] = line.split(")", 1)[1].strip().strip('"')
        elif low.startswith("c)"):
            options[2] = line.split(")", 1)[1].strip().strip('"')
        elif low.startswith("d)"):
            options[3] = line.split(")", 1)[1].strip().strip('"')

    if not client_line:
        client_line = "Мне тяжело с этим справляться. Не знаю, с чего начать."
    for i in range(4):
        if not options[i]:
            options[i] = ["Попробуем прояснить мысли и эмоции?",
                          "Давайте разложим задачу на маленькие шаги.",
                          "Опишите, что именно кажется самым трудным.",
                          "Все не так уж сложно, соберитесь."][i]
    return client_line, options

# ---- генерация одного хода
async def generate_turn(topic: str, history: list[dict], user_reply: str | None) -> tuple[str, list[str]]:
    msgs = build_messages(topic, history, user_reply)
    raw = await call_llm(msgs)
    client_line, options = parse_client_and_options(raw)
    return client_line, options

async def start_first_turn(message: Message, uid: int):
    state = USER_STATE.get(uid)
    if not state:
        return

    topic = state["topic"]
    history = state["history"]
    curr_ver = SESS_VER.get(uid, 0)

    # Генерация первого хода
    gen_task = asyncio.create_task(generate_turn(topic, history, user_reply=""))
    RUNNING_TASKS[uid] = gen_task
    try:
        client_line, options = await gen_task
    except asyncio.CancelledError:
        return
    finally:
        RUNNING_TASKS.pop(uid, None)

    # Защита: пока генерили, сессию могли закончить
    if uid in SLEEP_USERS or SESS_VER.get(uid, -1) != curr_ver:
        return

    # Сохраняем состояние и показываем варианты
    state["history"].append({"client": client_line})
    state["step"] = 1
    state["options"] = options

    await message.answer(f"Клиент: {client_line}\n(Ответьте и продолжим)")
    await message.answer(
        "Варианты ответов терапевта (A-D):\n\n"
        f"A) {options[0]}\n\nB) {options[1]}\n\nC) {options[2]}\n\nD) {options[3]}",
        reply_markup=choice_kb(),
    )

# ---- текст выбора тем
def topics_text() -> str:
    lines = [f"{i+1}. {t}" for i, t in enumerate(TOPICS)]
    return (
        "С какой темой вы хотите потренироваться?\n\n" +
        "\n".join(lines) +
        "\n\nВыберите тему, нажав кнопку ниже. Если выберете «11. Своя тема», пришлите её текст следующим сообщением."
    )

# ====== Команды ======
@dp.message(Command("start"))
async def cmd_start(message: Message):
    uid = message.from_user.id
    USER_STATE.pop(uid, None)
    SLEEP_USERS.discard(uid)
    task = RUNNING_TASKS.pop(uid, None)
    if task and not task.done():
        task.cancel()
    SESS_VER[uid] = SESS_VER.get(uid, 0) + 1

    await message.answer("Привет! Это тренажёр КПТ.", reply_markup=topics_kb())
    await message.answer(topics_text())

@dp.message(Command("end"))
async def cmd_end(message: Message):
    uid = message.from_user.id
    # отменяем текущую генерацию
    task = RUNNING_TASKS.pop(uid, None)
    if task and not task.done():
        task.cancel()

    # переводим в «сон», повышаем версию, очищаем состояние
    USER_STATE.pop(uid, None)
    SLEEP_USERS.add(uid)
    SESS_VER[uid] = SESS_VER.get(uid, 0) + 1

    await message.answer("Конец сессии. Для запуска нового чата нажмите /start", reply_markup=ReplyKeyboardRemove())

@dp.message(Command("start"))
async def cmd_start(message: Message):
    uid = message.from_user.id
    # Сброс состояния
    USER_STATE.pop(uid, None)
    SLEEP_USERS.discard(uid)
    task = RUNNING_TASKS.pop(uid, None)
    if task and not task.done():
        task.cancel()
    SESS_VER[uid] = SESS_VER.get(uid, 0) + 1

    # Приветствие + КНОПКИ тем
    await message.answer("Привет! Это тренажёр КПТ.", reply_markup=topics_kb())
    await message.answer(topics_text())

# ====== Главный хэндлер — диалог и выбор темы ======
@dp.message(F.text)
async def dialog_flow(message: Message):
    uid = message.from_user.id
    text_raw = (message.text or "").strip()
    text = text_raw.lower()

    # --- моментальный стоп (и отмена текущей генерации) ---
    def _is_stop_cmd(t: str) -> bool:
        if not t:
            return False
        first = t.split(maxsplit=1)[0]
        if "@" in first:
            first = first.split("@", 1)[0]
        return first in {"/end", "end", "/stop", "stop", "стоп", "/стоп"}

    if _is_stop_cmd(text):
        task = RUNNING_TASKS.pop(uid, None)
        if task and not task.done():
            task.cancel()
        USER_STATE.pop(uid, None)
        SLEEP_USERS.add(uid)
        SESS_VER[uid] = SESS_VER.get(uid, 0) + 1
        await message.answer("Конец сессии. Для запуска нового чата нажмите /start")
        return
    # -----------------------------------------------------

    # «сон»: молчим до /start
    if uid in SLEEP_USERS:
        return

    state = USER_STATE.get(uid)

    # --- выбор темы (первый вход) ---
    if not state:
        # 1) Кнопка формата "2. Название темы"
        if text and text[0].isdigit():
            try:
                num = int(text.split(".", 1)[0])
                if 1 <= num <= len(TOPICS):
                    topic = TOPICS[num - 1]
                    USER_STATE[uid] = {"topic": topic, "history": [], "step": 0}
                    await message.answer(f"Вы выбрали тему: {topic}")
                    await start_first_turn(message, uid)
                    return
                else:
                    return
            except Exception:
                pass
        # 2) Просто цифра "2"
        elif text.isdigit() and 1 <= int(text) <= len(TOPICS):
            topic = TOPICS[int(text) - 1]
            USER_STATE[uid] = {"topic": topic, "history": [], "step": 0}
            await message.answer(f"Вы выбрали тему: {topic}")
            await start_first_turn(message, uid)
            return
        # 3) Иначе — воспринимаем как «свою тему», если это не короткий мусор
        elif len(text_raw) > 3:
            USER_STATE[uid] = {"topic": text_raw, "history": [], "step": 0}
            await message.answer(f"Ваша тема: {text_raw}")
            await start_first_turn(message, uid)
            return  
        else:
            return

    # --- первый ход (отменяемая задача) ---
    state = USER_STATE.get(uid)
    topic = state["topic"]
    history = state["history"]
    curr_ver = SESS_VER.get(uid, 0)

    # Нормализуем букву A–D: лат/кирилл, любой регистр
    letter = text_raw.strip().lower()
    choice_map = {
        "a": 0, "а": 0,   # A / А
        "b": 1, "в": 1,   # B / В
        "c": 2, "с": 2,   # C / С
        "d": 3, "д": 3,   # D / Д
    }
    user_reply_effective = text_raw
    idx = choice_map.get(letter)
    if idx is not None and "options" in state and 0 <= idx < len(state["options"]):
        try:
            user_reply_effective = state["options"][idx]
        except Exception:
            user_reply_effective = text_raw

    # Запускаем генерацию с учётом подставленного ответа
    gen_task = asyncio.create_task(generate_turn(topic, history, user_reply=user_reply_effective))
    RUNNING_TASKS[uid] = gen_task
    try:
        client_line, options = await gen_task
    except asyncio.CancelledError:
        return
    finally:
        RUNNING_TASKS.pop(uid, None)

    # Если за время генерации пользователь завершил сессию — ничего не шлём
    if uid in SLEEP_USERS or SESS_VER.get(uid, -1) != curr_ver:
        return

    # Логируем ход (ВАЖНО: логируем именно user_reply_effective)
    last_client = history[-1]["client"] if history else ""

    safe_topic = _safe_slug(str(topic))  # ← добавлено для безопасного имени файла

    log_event_ext(
        user_id=uid,
        case_id=f"topic_{safe_topic}" if topic else "topic_unknown",
        step=len(history),
        client_text=last_client,
        user_reply=user_reply_effective,
        is_good=True,
    )

    # Обновляем историю и новые варианты A–D
    history.append({"client": client_line, "user": user_reply_effective})
    state["step"] = state.get("step", 0) + 1
    state["options"] = options  # новые варианты на следующий выбор

    # Финальная проверка перед отправкой
    if uid in SLEEP_USERS or SESS_VER.get(uid, -1) != curr_ver:
        return

    # Отправляем клиентскую реплику и варианты с клавиатурой A-D
    await message.answer(f"Клиент: {client_line}")
    await message.answer(
        "Варианты ответов терапевта (A-D):\n\n"
        f"A) {options[0]}\n\nB) {options[1]}\n\nC) {options[2]}\n\nD) {options[3]}",
        reply_markup=choice_kb(),
    )
    return

# ====== Точка входа ======
async def main():
    # reset на старте для чистоты
    USER_STATE.clear()
    SLEEP_USERS.clear()
    SESS_VER.clear()
    RUNNING_TASKS.clear()

    print("Bot polling started...")
    await dp.start_polling(bot)

if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("Bot stopped by user.")
