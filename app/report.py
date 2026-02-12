# app/report.py
from docx import Document
from docx.shared import Pt
from pathlib import Path
import json

def load_sessions(jsonl_path: Path):
    items = []
    with jsonl_path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line: continue
            items.append(json.loads(line))
    return items

def generate_report(jsonl_path: str, out_path: str):
    jsonl = Path(jsonl_path)
    data = load_sessions(jsonl)
    if not data:
        raise ValueError("Лог пустой, генерировать нечего.")

    user_id = data[0]["user_id"]
    case_id = data[0]["case_id"]
    good = sum(1 for x in data if x["is_good"])
    total = len(data)

    doc = Document()
    doc.styles["Normal"].font.name = "Calibri"
    doc.styles["Normal"].font.size = Pt(11)

    doc.add_heading("Отчёт по тренировочной сессии КПТ", level=1)
    doc.add_paragraph(f"Пользователь: {user_id}")
    doc.add_paragraph(f"Кейс: {case_id}")
    doc.add_paragraph(f"Шагов: {total}, корректных: {good}, доля: {good}/{total}")

    doc.add_heading("Диалог и ответы", level=2)
    for i, item in enumerate(data, start=1):
        doc.add_paragraph(f"{i}) Клиент: {item['client']}")
        doc.add_paragraph(f"   Ответ: {item['reply']}")
        doc.add_paragraph(f"   Оценка: {'✅' if item['is_good'] else '❌'}")

    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    doc.save(out)
    return str(out)

if __name__ == "__main__":
    import sys
    if len(sys.argv) != 3:
        print("Usage: python app/report.py <path_to_jsonl> <out_docx>")
        sys.exit(1)
    print(generate_report(sys.argv[1], sys.argv[2]))
