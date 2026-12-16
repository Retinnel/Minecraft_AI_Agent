"""Короткая версия презентации под защиту на 8 минут.

Полная презентация (15 слайдов) собирается `build_presentation.js`. На защите времени
восемь минут и вживую ничего не показывается: сначала слайды, затем ролик. Этот скрипт
переставляет слайды готового файла и скрывает лишние — они остаются в конце файла и
открываются на вопросах. Вставленные вручную снимки и ролик при этом сохраняются.

Слайды находятся по заголовкам, поэтому скрипт можно запускать повторно:
    .venv/Scripts/python.exe docs/defense/shorten_presentation.py
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

from pptx import Presentation

DECK = Path(__file__).resolve().parent / "presentation.pptx"

# Порядок показа: заголовок слайда, отведённое время и что сказать сверх заметки.
SHOWN = [
    ("Игровой ассистент", "0:00–0:15", None),
    ("Задача", "0:15–0:40", None),
    ("Одна нейросеть ошибается молча", "0:40–1:20",
     "Сюда же одной фразой — вторую крайность: одни правила молча ошибаются реже, но "
     "понимают только 29 реплик из 61. Нужны оба подхода."),
    ("Где нейросеть, а где правила", "1:20–1:50", None),
    ("Путь одной реплики", "1:50–2:25", None),
    ("База знаний из файлов игры", "2:25–2:55",
     "Про решатель здесь же: план выводится из этой базы от инвентаря игрока — "
     "это будет в ролике."),
    ("Ассистент действует в мире сам", "2:55–3:35", None),
    ("Ноль недопустимых действий", "3:35–4:15", None),
    ("Слабая модель — та же гарантия", "4:15–4:40",
     "Одной фразой о проверке: три уровня тестов, больше 900 автотестов, каждое сравнение — "
     "три прогона."),
    ("Демонстрация", "4:40–7:25",
     "Ролик 2:45, без звука, комментарий голосом. Докладчик 1: живая речь и уточнение; "
     "отказ по правилу; план от инвентаря; сравнение с той же моделью без базы знаний — "
     "счётчик слева растёт, справа ноль. Докладчик 2: помощник исполняет план решателя. "
     "Если ролик не запустился — пройти по списку справа словами, 40 секунд."),
    ("Нейросеть понимает, правила решают", "7:25–7:45", None),
]
# Заметка и рамка слайда с показом писались под показ вживую; теперь показ — это ролик.
REPLACED_NOTES = {"Демонстрация": "Оба. Вживую ничего не показывается: идёт ролик."}
REPLACED_TEXT = {"Ролик показа 3–4 минуты": "Нужен ролик\nРолик показа 2:45 — вставить поверх рамки: «Вставка → Видео», запуск по щелчку"}
TIMING = re.compile(r"^\[\d+:\d\d–\d+:\d\d\][^\n]*\n?")
EXTRA = "Дополнительно: "


def title_of(slide) -> str:
    for shape in slide.shapes:
        if shape.has_text_frame and shape.text_frame.text.strip():
            return shape.text_frame.text.strip().splitlines()[0]
    return ""


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    deck = Presentation(str(DECK))
    slides = {title_of(slide): slide for slide in deck.slides}
    missing = [title for title, _, _ in SHOWN if title not in slides]
    if missing:
        print("Слайды не найдены:", missing)
        return 1

    id_list = deck.slides._sldIdLst
    entries = {slide.slide_id: entry for slide, entry in zip(deck.slides, list(id_list))}
    shown_ids = [slides[title].slide_id for title, _, _ in SHOWN]
    hidden = [slide for slide in deck.slides if slide.slide_id not in shown_ids]

    hidden_ids = [slide.slide_id for slide in hidden]
    for entry in list(id_list):
        id_list.remove(entry)
    for slide_id in shown_ids + hidden_ids:
        id_list.append(entries[slide_id])

    for title, timing, extra in SHOWN:
        slide = slides[title]
        slide._element.attrib.pop("show", None)
        frame = slide.notes_slide.notes_text_frame
        text = TIMING.sub("", frame.text)
        text = text.split("\n" + EXTRA)[0].rstrip()
        text = REPLACED_NOTES.get(title, text)
        for shape in slide.shapes:
            for marker, replacement in REPLACED_TEXT.items():
                if shape.has_text_frame and marker in shape.text_frame.text:
                    lines = replacement.split("\n")
                    paragraphs = shape.text_frame.paragraphs
                    for paragraph, line in zip(paragraphs, lines):
                        runs = paragraph.runs
                        if runs:
                            runs[0].text = line
                            for run in runs[1:]:
                                run.text = ""
        frame.text = f"[{timing}]\n{text}" + (f"\n{EXTRA}{extra}" if extra else "")
    for slide in hidden:
        slide._element.set("show", "0")          # скрыт в показе, виден в редакторе

    deck.save(str(DECK))
    print("В показе:", len(SHOWN), "слайдов; скрыто для вопросов:",
          [title_of(slide) for slide in hidden])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
