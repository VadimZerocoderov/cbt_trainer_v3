# tools/verify_bot.py
from pathlib import Path
import re

p = Path(__file__).resolve().parents[1] / "app" / "bot.py"
code = p.read_text(encoding="utf-8", errors="ignore")
lines = code.splitlines()

def find(pattern, flags=0):
    return list(re.finditer(pattern, code, flags))

def has(pattern):
    return bool(find(pattern, re.MULTILINE))

def line_no(m):
    return code.count("\n", 0, m.start()) + 1

def report(title, ok, extra=""):
    print(f"{'✅' if ok else '❌'} {title}" + (f"  {extra}" if extra else ""))

print(f"Файл: {p}\nСтрок: {len(lines)}")
print("="*60)

# 1. Ключевые структуры состояния
report("USER_STATE есть", "USER_STATE" in code)
report("SLEEP_USERS есть", "SLEEP_USERS" in code)
report("SESS_VER есть", "SESS_VER" in code)
report("RUNNING_TASKS есть", "RUNNING_TASKS" in code)

# 2. Ключевые функции
report("def cmd_start", has(r"^@dp\.message\(Command\(\"start\"\)\)\s*\ndef\s+cmd_start"))
report("def cmd_end",   has(r"^@dp\.message\(Command\(\"end\"\)\)\s*\ndef\s+cmd_end"))
report("def dialog_flow", has(r"^@dp\.message\(F\.text\)\s*\ndef\s+dialog_flow"))

# 3. Отмена задач при /end и в раннем стопе
end_block = find(r"@dp\.message\(Command\(\"end\"\)\)[\s\S]+?def\s", re.MULTILINE)
if end_block:
    eb_code = code[end_block[0].start():end_block[0].end()]
    report("В /end есть cancel()", "task.cancel()" in eb_code)
else:
    report("В /end есть cancel()", False, "блок /end не найден")

stop_block = find(r"def\s+dialog_flow[\s\S]+?if\s+_is_stop_cmd", re.MULTILINE)
if stop_block:
    db_code = code[stop_block[0].start():]  # от начала функции
    # возьмём сам блок stop (до первого return)
    m = re.search(r"if\s+_is_stop_cmd\(text\):([\s\S]+?)return", db_code)
    report("В раннем stop есть cancel()", bool(m and "task.cancel()" in m.group(1)))
else:
    report("В раннем stop есть cancel()", False, "dialog_flow не найден")

# 4. Версионирование: проверки «устаревшей» генерации
ver_checks = find(r"if\s+uid\s+in\s+SLEEP_USERS\s+or\s+SESS_VER\.get\(uid,\s*-?1\)\s*!=\s*curr_ver\s*:\s*return")
report("Проверки curr_ver присутствуют (>=2 места)", len(ver_checks) >= 2, f"найдено: {len(ver_checks)}")

# 5. Первый ход: return после отправки A–D
m_first = re.search(r"#\s*---\s*первый ход[\s\S]+?await message\.answer\([\s\S]+?D\)\"]\s*\)\s*\)\s*\s*return", code)
report("В первом ходе есть return после A–D", bool(m_first))

# 6. Обычный ход: логика отправки
send_turns = find(r"await message\.answer\(f\"Клиент:", re.MULTILINE)
report("Есть отправка клиенсткой реплики", bool(send_turns), f"вхождений: {len(send_turns)}")

# 7. Темы/промпт (быстрая проверка)
report("Ф-ции сборки сообщений есть", all(k in code for k in ["build_messages", "generate_turn", "parse_client_and_options"]))
report("Путь к PROMPT_BASE указан", "PROMPT_PATH" in code)

print("="*60)
# Подсказка, где патчить
if len(ver_checks) < 2:
    print("→ Добавь проверку `if uid in SLEEP_USERS or SESS_VER.get(uid, -1) != curr_ver: return` сразу после await generate_turn(...) и перед отправкой сообщения (в обоих ходах).")
if not m_first:
    print("→ После второго message.answer(...) с A–D в первом ходе нужен `return`.")
