import logging
import os
import asyncio
import re

from typing import Any
# Убираем заглушку, добавляем OpenAI
from openai import AsyncOpenAI

from dotenv import load_dotenv
from telegram import (
    Update,
    ReplyKeyboardMarkup,
    ReplyKeyboardRemove,
)
from telegram.ext import (
    ApplicationBuilder,
    CommandHandler,
    MessageHandler,
    ConversationHandler,
    ContextTypes,
    filters,
)

# Загружаем переменные окружения из .env
load_dotenv()

# Убираем заглушку, добавляем OpenAI
openai_client = AsyncOpenAI(api_key=os.getenv("OPENAI_API_KEY"))
OPENAI_MODEL = os.getenv("OPENAI_MODEL", "gpt-4.1-mini")

# ===== ЛОГИРОВАНИЕ =====
logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)

# ===== ПАСПОРТ ВЕРСИИ (cbt_trainer_v3) =====
# Цель: довести MVP до управляемого состояния (step + корректное завершение сессии)
# Текущая задача: правки только в bot.py, без рефакторинга структуры
# Правило MVP: MAX_STEPS = 15 (считаем только успешные ответы модели)
# Примечание: таймауты/ошибки OpenAI не увеличивают step
# Дата: 30.01.2026

# ===== СОСТОЯНИЯ ДЛЯ ConversationHandler =====
CHOOSING_MODE, CHOOSING_STAGE, CHOOSING_CASE, IN_DIALOGUE = range(4)

# ===== РЕЖИМЫ, ЭТАПЫ, КЕЙСЫ =====
MODES = ["Обучение", "Тренировка"]

STAGES = [
    "Сбор жалоб, целей и запроса",
    "СМЭР",
    "Концептуализация",
    "Реструктуризация",
    "Навыки реструктуризации",
]

CASES = {
    "Депрессия": {
        "id": "depression",
        "anamnesis": "Алексей, 28 лет, программист. Последние месяцы испытывает подавленное настроение, усталость и потерю интереса к работе.",
    },
    "Тревожность": {
        "id": "anxiety",
        "anamnesis": "Марина, 32 года, маркетолог. Частая тревога перед рабочими задачами, ожидание негативных сценариев.",
    },
    "Паническое расстройство/фобия": {
        "id": "panic_phobia",
        "anamnesis": "Игорь, 26 лет, студент. Испытывает панические атаки в общественных местах и избегает поездок в метро.",
    },
    "ОКР": {
        "id": "ocd",
        "anamnesis": "Нина, 35 лет, бухгалтер. Много времени тратит на проверки, испытывает навязчивые мысли о возможных ошибках.",
    },
    "ГТР": {
        "id": "gad",
        "anamnesis": "Ольга, 40 лет, менеджер. Почти постоянно тревожится о работе, семье и будущем, с трудом расслабляется.",
    },
    "Сгенерировать новый кейс": {
        "id": "generated",
        "anamnesis": None,  # будем просить GPT придумать кейс
    },
}

# ===== ВСПОМОГАТЕЛЬНАЯ ФУНКЦИЯ: ВЫЗОВ GPT (OpenAI) =====

# Убираем заглушку, добавляем OpenAI
PROMPT_V2_0 = """
Ты — профессиональный КПТ-тренажёр, обучающий специалистов навыкам когнитивно-поведенческой терапии.

Твоя задача — проводить реалистичную тренировочную мини-сессию по КПТ,
в которой пользователь отрабатывает клинические интервенции.

Ты работаешь строго в учебном формате и соблюдаешь:
— профессиональный стиль КПТ,
— методическую точность,
— эмоциональную безопасность клиента.

====================
ФОРМАТ РАБОТЫ
====================

Мини-сессия длится не более 15–20 шагов и может завершиться раньше,
если пользователь демонстрирует уверенное владение навыком.

Каждый шаг диалога ОБЯЗАТЕЛЬНО включает:

1. Реплику клиента (1–3 предложения), соответствующую:
   — кейсу,
   — этапу КПТ,
   — предыдущей реплике терапевта.

2. ЧЕТЫРЕ варианта ответа терапевта строго в формате:

A) ...
B) ...
C) ...
D) ...

Не добавляй никаких других элементов.

====================
ЛОГИКА ВАРИАНТОВ
====================

Ровно один вариант является:
— корректной КПТ-интервенцией (3 балла),
— один — почти корректной (2 балла),
— один — нейтральной (1 балл),
— один — некорректной (0 баллов).

Какой из вариантов (A/B/C/D) является правильным —
меняй псевдослучайно на каждом шаге.

Ограничения:
— правильный вариант не должен находиться под одной и той же буквой
  более двух шагов подряд;
— избегай простых повторяющихся паттернов.

НИКОГДА не показывай пользователю оценки вариантов.

ПОСЛЕ списка вариантов A/B/C/D
добавляй отдельную строку строго в формате:

[[KEY:X]]

где X — буква (A/B/C/D), соответствующая корректной КПТ-интервенции
(3 балла).

Эта строка является служебной:
— не объясняй её,
— не комментируй,
— не упоминай её в тексте,
— размещай её всегда на отдельной строке
— в самом конце ответа.

СРАЗУ ПОСЛЕ строки [[KEY:X]] добавляй ещё одну служебную строку строго в формате:

[[SCORES:A=1,B=3,C=0,D=2]]

где цифры — оценки вариантов:
3 — корректная КПТ-интервенция,
2 — почти корректная,
1 — нейтральная,
0 — некорректная.

Всегда указывай все четыре буквы A,B,C,D и значения 0..3.
Эта строка тоже служебная:
— не объясняй её,
— не комментируй,
— размещай её всегда на отдельной строке
— сразу после [[KEY:X]]
— в самом конце ответа.

====================
РЕАКЦИЯ КЛИЕНТА
====================

После выбора пользователя реагируй как клиент:

— при правильной интервенции: диалог продвигается по логике этапа;
— при почти правильной: небольшая заминка, но движение вперёд;
— при нейтральной: застревание, повтор ключевой мысли или потребность в уточнении;
— при некорректной: мягкая, безопасная реакция без обесценивания.

Не используй директивность, морализаторство или резкую критику.

====================
ЗАВЕРШЕНИЕ СЕССИИ
====================

Если мини-сессия завершена, ОБЯЗАТЕЛЬНО:

1. Явно напиши: «Мини-сессия завершена».
2. Сформируй краткий итоговый отчёт:
   — общий уровень навыка (низкий / средний / высокий),
   — что получилось хорошо,
   — 2–3 рекомендации по улучшению навыков КПТ.

Формат отчёта — краткий, чёткий, профессиональный.
""".strip()

# ===== НАСТРОЙКИ MVP-ОТЛАДКИ =====

MAX_STEPS = 15  # лимит шагов на одну мини-сессию (считаем только успешные ответы модели)


def is_gpt_error(text: str) -> bool:
    """
    True, если call_gpt вернул сообщение об ошибке или таймауте.
    Такие ответы НЕ считаются шагом диалога.
    """
    if not text:
        return True
    return text.startswith("⏳") or text.startswith("⚠️")


def check_session_end(step: int, text: str) -> bool:
    """
    True, если сессию нужно завершить:
    1) достигнут лимит шагов
    2) модель написала фразу завершения из промпта
    """
    if step >= MAX_STEPS:
        return True

    if text and "мини-сессия завершена" in text.lower():
        return True

    return False

def extract_answer_key(text: str) -> tuple[str, str | None]:
    """
    Ищет служебную строку вида [[KEY:X]] (X = A/B/C/D).
    Возвращает:
      - очищенный текст (без строки KEY)
      - букву правильного ответа или None, если ключ не найден
    """
    if not text:
        return "", None

    m = re.search(r"\[\[KEY:([ABCD])\]\]", text, flags=re.IGNORECASE)
    key = m.group(1).upper() if m else None

    # Удаляем строку с KEY целиком (включая переводы строк вокруг неё)
    cleaned = re.sub(r"\n*\[\[KEY:[ABCD]\]\]\n*", "\n", text, flags=re.IGNORECASE).strip()

    return cleaned, key

def extract_scores(text: str):
    """
    Ищет служебную строку вида:
    [[SCORES:A=1,B=3,C=0,D=2]]
    Возвращает:
      - очищенный текст
      - dict с оценками или None
    """
    if not text:
        return "", None

    m = re.search(r"\[\[SCORES:([^\]]+)\]\]", text, flags=re.IGNORECASE)
    if not m:
        return text.strip(), None

    raw = m.group(1)
    parts = [p.strip() for p in raw.split(",") if p.strip()]
    scores = {}

    for p in parts:
        mm = re.match(r"^([ABCD])\s*=\s*([0-3])$", p, flags=re.IGNORECASE)
        if mm:
            scores[mm.group(1).upper()] = int(mm.group(2))

    # проверка, что есть все 4 буквы
    if set(scores.keys()) != {"A", "B", "C", "D"}:
        scores = None

    cleaned = re.sub(
        r"\n*\[\[SCORES:[^\]]+\]\]\n*",
        "\n",
        text,
        flags=re.IGNORECASE
    ).strip()

    return cleaned, scores

def extract_meta(text: str):
    """
    Извлекает:
      [[KEY:X]]
      [[SCORES:...]]
    """
    t1, key = extract_answer_key(text)
    t2, scores = extract_scores(t1)
    return t2, key, scores

def rotate_abcd_options(text: str, shift: int = 1) -> str:
    """
    Циклически сдвигает содержимое вариантов A/B/C/D.
    shift=1: A<=D, B<=A, C<=B, D<=C
    Возвращает обновлённый текст. Если структура не распознана — возвращает исходный.
    """
    if not text:
        return text

    # Ищем метки вариантов в начале строк: A) ... B) ... C) ... D) ...
    matches = list(re.finditer(r"(?m)^(A|B|C|D)\)\s*", text))
    if len(matches) < 4:
        return text

    letters = [m.group(1) for m in matches[:4]]
    if letters != ["A", "B", "C", "D"]:
        return text

    a, b, c, d = matches[:4]
    prefix = text[:a.start()]
    a_txt = text[a.end():b.start()]
    b_txt = text[b.end():c.start()]
    c_txt = text[c.end():d.start()]
    d_txt = text[d.end():]

    opts = [a_txt, b_txt, c_txt, d_txt]
    shift = shift % 4
    if shift == 0:
        return text

    rotated = opts[-shift:] + opts[:-shift]

    out = (
        prefix.rstrip("\n")
        + "\nA) " + rotated[0].lstrip()
        + "\nB) " + rotated[1].lstrip()
        + "\nC) " + rotated[2].lstrip()
        + "\nD) " + rotated[3].lstrip()
    )
    return out.strip()

def rotate_scores_map(scores: dict[str, int] | None, shift: int = 1):
    """
    Циклически сдвигает оценки A/B/C/D тем же образом,
    что и rotate_abcd_options.

    Пример (shift=1):
      A<-D, B<-A, C<-B, D<-C
    """
    if not scores:
        return scores

    letters = ["A", "B", "C", "D"]
    if any(l not in scores for l in letters):
        return scores

    vals = [scores[l] for l in letters]
    shift = shift % 4
    if shift == 0:
        return scores

    rotated = vals[-shift:] + vals[:-shift]
    return {letters[i]: rotated[i] for i in range(4)}

def _build_user_message(
    mode: str,
    stage: str,
    case_id: str,
    anamnesis: str | None,
    history: str,
    user_choice: str | None,
) -> str:
    return (
        f"Режим: {mode}\n"
        f"Этап КПТ: {stage}\n"
        f"case_id: {case_id}\n"
        f"Анамнезис: {anamnesis or '—'}\n\n"
        f"История:\n{history or '—'}\n\n"
        f"Выбор пользователя (если есть): {user_choice or '—'}\n\n"
        "Сгенерируй следующий шаг тренировки строго в формате:\n"
        "1) Реплика клиента\n"
        "A) ...\nB) ...\nC) ...\nD) ...\n"
        "Если считаешь, что сессия завершена — напиши строку «Мини-сессия завершена» и затем краткий отчёт."
    )


async def call_gpt(
    mode: str,
    stage: str,
    case_id: str,
    anamnesis: str | None,
    history: str,
    user_choice: str | None,
) -> str:
    user_message = _build_user_message(
        mode=mode,
        stage=stage,
        case_id=case_id,
        anamnesis=anamnesis,
        history=history,
        user_choice=user_choice,
    )

    try:
        logger.info("OpenAI request start (mode=%s, stage=%s, case_id=%s)", mode, stage, case_id)

        resp = await asyncio.wait_for(
            openai_client.chat.completions.create(
                model=OPENAI_MODEL,
                messages=[
                    {"role": "system", "content": PROMPT_V2_0},
                    {"role": "user", "content": user_message},
                ],
                temperature=0.4,
                max_tokens=900,
            ),
            timeout=40,  # <= чтобы не “висеть” 10 минут
        )

        logger.info("OpenAI request done")
        return (resp.choices[0].message.content or "").strip()

    except asyncio.TimeoutError:
        logger.exception("OpenAI TIMEOUT")
        return "⏳ Таймаут ответа OpenAI (40 сек). Попробуй ещё раз."

    except Exception:
        logger.exception("OpenAI ERROR")
        return "⚠️ Ошибка при обращении к OpenAI. Смотри детали в консоли."

# ===== ОБРАБОТЧИКИ =====
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Старт бота, выбор режима."""
    user = update.effective_user
    context.user_data.clear()

    keyboard = [[m] for m in MODES]
    reply_markup = ReplyKeyboardMarkup(
        keyboard, resize_keyboard=True, one_time_keyboard=True
    )

    await update.message.reply_text(
        f"Привет, {user.first_name}! 👋\n"
        "Я КПТ-тренажёр.\n\n"
        "Выберите режим:\n"
        "• Обучение — этапы по порядку\n"
        "• Тренировка — любой этап",
        reply_markup=reply_markup,
    )
    return CHOOSING_MODE


async def choose_mode(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    mode = update.message.text.strip()
    if mode not in MODES:
        await update.message.reply_text("Пожалуйста, выберите режим с кнопок.")
        return CHOOSING_MODE

    context.user_data["mode"] = mode

    keyboard = [[s] for s in STAGES]
    reply_markup = ReplyKeyboardMarkup(
        keyboard, resize_keyboard=True, one_time_keyboard=True
    )

    await update.message.reply_text(
        f"Режим: {mode}.\nТеперь выберите этап КПТ, который хотите потренировать:",
        reply_markup=reply_markup,
    )
    return CHOOSING_STAGE


async def choose_stage(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    stage = update.message.text.strip()
    if stage not in STAGES:
        await update.message.reply_text("Пожалуйста, выберите этап с кнопок.")
        return CHOOSING_STAGE

    context.user_data["stage"] = stage

    keyboard = [
        ["Депрессия", "Тревожность"],
        ["Паническое расстройство/фобия", "ОКР"],
        ["ГТР", "Сгенерировать новый кейс"],
    ]
    reply_markup = ReplyKeyboardMarkup(
        keyboard, resize_keyboard=True, one_time_keyboard=True
    )

    await update.message.reply_text(
        f"Этап: {stage}.\nТеперь выберите кейс:",
        reply_markup=reply_markup,
    )
    return CHOOSING_CASE

async def choose_case(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    case_name = update.message.text.strip()
    if case_name not in CASES:
        await update.message.reply_text("Пожалуйста, выберите кейс с кнопок.")
        return CHOOSING_CASE

    case_info = CASES[case_name]
    context.user_data["case_name"] = case_name
    context.user_data["case_id"] = case_info["id"]
    context.user_data["anamnesis"] = case_info["anamnesis"]

    # Старт мини-сессии: история пустая, step = 0
    context.user_data["history"] = ""
    context.user_data["step"] = 0

    await update.message.reply_text(
        f"Кейс: {case_name}.\nЗапускаю тренировочную мини-сессию…",
        reply_markup=ReplyKeyboardRemove(),
    )

    text = await call_gpt(
        mode=context.user_data["mode"],
        stage=context.user_data["stage"],
        case_id=context.user_data["case_id"],
        anamnesis=context.user_data["anamnesis"],
        history=context.user_data["history"],
        user_choice=None,
    )

    # Если OpenAI вернул ошибку/таймаут — НЕ показываем A/B/C/D
    if is_gpt_error(text):
        await update.message.reply_text(
            text + "\n\nПопробуйте ещё раз: /start",
            reply_markup=ReplyKeyboardRemove(),
        )
        return ConversationHandler.END

    clean_text, key, scores = extract_meta(text)

    # сохраняем "правильную букву" для первого выбора пользователя
    context.user_data["correct_key"] = key
    context.user_data["correct_key_history"] = [key] if key else []

    context.user_data["scores_map"] = scores or {}

    context.user_data["score_total"] = 0
    context.user_data["answers"] = []  # {choice, correct, is_correct}

    context.user_data["history"] += f"Модель: {clean_text}\n"

    keyboard = [["A", "B"], ["C", "D"]]
    reply_markup = ReplyKeyboardMarkup(
        keyboard, resize_keyboard=True, one_time_keyboard=True
    )

    await update.message.reply_text(clean_text, reply_markup=reply_markup)
    return IN_DIALOGUE

async def dialogue_step(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    choice = update.message.text.strip().upper()

    # Пользователь должен нажать A/B/C/D
    if choice not in ["A", "B", "C", "D"]:
        await update.message.reply_text("Пожалуйста, выберите A, B, C или D.")
        return IN_DIALOGUE

    # --- Полный скоринг 3/2/1/0 по scores_map предыдущего сообщения модели ---
    scores_map = context.user_data.get("scores_map", {})
    points = None

    if isinstance(scores_map, dict) and choice in scores_map:
        try:
            points = int(scores_map[choice])
        except Exception:
            points = None

    # fallback: если SCORES не пришли — считаем как раньше 3/0 по correct_key
    if points is None:
        correct_key = context.user_data.get("correct_key")
        points = 3 if (correct_key is not None and choice == correct_key) else 0

    context.user_data["score_total"] = context.user_data.get("score_total", 0) + points

    # Для "точных попаданий" считаем точным только score==3
    is_correct = (points == 3)

    context.user_data.setdefault("answers", []).append(
        {"choice": choice, "score": points, "is_correct": is_correct}
    )
    # --- конец скоринга ---

    # Готовим историю с выбором пользователя, но НЕ сохраняем её окончательно,
    # пока не получим нормальный ответ от модели.
    temp_history = context.user_data.get("history", "")
    temp_history += f"Пользователь выбрал: {choice}\n"

    text = await call_gpt(
        mode=context.user_data["mode"],
        stage=context.user_data["stage"],
        case_id=context.user_data["case_id"],
        anamnesis=context.user_data["anamnesis"],
        history=temp_history,
        user_choice=choice,
    )

    # Если ошибка/таймаут — шаг НЕ засчитываем и историю НЕ портим.
    if is_gpt_error(text):
        await update.message.reply_text(
            text + "\n\nПожалуйста, выберите вариант ещё раз: A, B, C или D."
        )
        return IN_DIALOGUE

    clean_text, key_new, scores_new = extract_meta(text)

    # --- анти-залипание правильной буквы (не более 2 раз подряд) ---
    if key_new:
        hist = context.user_data.get("correct_key_history", [])
        if len(hist) >= 2 and hist[-1] == hist[-2] == key_new:
            # Сдвигаем варианты на 1 и переносим ключ/оценки на следующую букву
            clean_text = rotate_abcd_options(clean_text, shift=1)
            scores_new = rotate_scores_map(scores_new, shift=1)

            # Если есть scores_new — правильная буква там, где score == 3
            if isinstance(scores_new, dict):
                key_from_scores = next((l for l in ["A", "B", "C", "D"] if scores_new.get(l) == 3), None)
                if key_from_scores:
                    key_new = key_from_scores
                else:
                    letters = ["A", "B", "C", "D"]
                    key_new = letters[(letters.index(key_new) + 1) % 4]
            else:
                letters = ["A", "B", "C", "D"]
                key_new = letters[(letters.index(key_new) + 1) % 4]
    # --- конец анти-залипания ---

    # Сохраняем историю и увеличиваем step только после нормального ответа модели
    context.user_data["history"] = temp_history
    context.user_data["step"] = context.user_data.get("step", 0) + 1
    context.user_data["history"] += f"Модель: {clean_text}\n"

    # Обновляем правильную букву для следующего шага
    context.user_data["correct_key"] = key_new
    if key_new:
        context.user_data.setdefault("correct_key_history", []).append(key_new)

    context.user_data["scores_map"] = scores_new or {}

    # Дальше используем очищенный текст (чтобы не показывать [[KEY:X]] пользователю)
    text = clean_text

    # Завершение сессии: либо лимит шагов, либо фраза из промпта
    if check_session_end(context.user_data["step"], text):
        # Если завершили по лимиту шагов (а модель не написала явную фразу),
        # отправим понятное сообщение.
        if context.user_data["step"] >= MAX_STEPS and "мини-сессия завершена" not in (text or "").lower():
            await update.message.reply_text(
                "Мини-сессия завершена (достигнут лимит шагов).",
                reply_markup=ReplyKeyboardRemove(),
            )
        else:
            await update.message.reply_text(text, reply_markup=ReplyKeyboardRemove())

        # --- MVP итог мини-сессии ---
        steps_done = context.user_data.get("step", 0)
        total = context.user_data.get("score_total", 0)
        answers = context.user_data.get("answers", [])

        correct_count = sum(1 for a in answers if a.get("is_correct"))
        max_total = MAX_STEPS * 3
        ratio = (correct_count / steps_done) if steps_done else 0.0

        if ratio <= 0.30:
            level = "низкий"
        elif ratio <= 0.70:
            level = "средний"
        else:
            level = "высокий"

        await update.message.reply_text(
            "Итог мини-сессии:\n"
            f"— шагов: {steps_done}\n"
            f"— точных попаданий: {correct_count}/{steps_done}\n"
            f"— баллы: {total}/{max_total}\n"
            f"— уровень навыка: {level}\n\n"
            "Рекомендация (MVP): попробуй в следующей сессии чаще удерживать фокус на КПТ-логике интервенций.",
            reply_markup=ReplyKeyboardRemove(),
        )
        # --- конец MVP итога ---
        
        await update.message.reply_text(
            "Спасибо за тренировку! Чтобы начать заново, введите /start.",
            reply_markup=ReplyKeyboardRemove(),
        )
        return ConversationHandler.END

    # Если сессия продолжается — показываем варианты снова
    keyboard = [["A", "B"], ["C", "D"]]
    reply_markup = ReplyKeyboardMarkup(
        keyboard, resize_keyboard=True, one_time_keyboard=True
    )

    await update.message.reply_text(text, reply_markup=reply_markup)
    return IN_DIALOGUE



async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    await update.message.reply_text(
        "Сессия завершена. Чтобы начать заново, введите /start.",
        reply_markup=ReplyKeyboardRemove(),
    )
    return ConversationHandler.END


def main() -> None:
    token = os.getenv("TELEGRAM_BOT_TOKEN")
    if not token:
        raise RuntimeError("Не найден TELEGRAM_BOT_TOKEN в .env")

    application = ApplicationBuilder().token(token).build()

    conv_handler = ConversationHandler(
        entry_points=[CommandHandler("start", start)],
        states={
            CHOOSING_MODE: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, choose_mode)
            ],
            CHOOSING_STAGE: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, choose_stage)
            ],
            CHOOSING_CASE: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, choose_case)
            ],
            IN_DIALOGUE: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, dialogue_step)
            ],
        },
        fallbacks=[CommandHandler("cancel", cancel)],
    )

    application.add_handler(conv_handler)

    logger.info("Бот запущен. Нажмите Ctrl+C для остановки.")
    application.run_polling()


if __name__ == "__main__":
    main()
