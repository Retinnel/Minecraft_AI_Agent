"""Хроника миров: что решатель выводит о каждом сохранении.

Сохранение — это факты игры: инвентарь, счётчики, достижения. Администратор миров не
пересказывает их, а отвечает на вопросы, ради которых игрок открывает список миров:
на чём я здесь остановился, что дальше и в какой мир стоит вернуться.

    ступень и следующий шаг   solver.progression по инвентарю из level.dat;
    что делается сразу        solver.worldfacts — рецепты, выполнимые из инвентаря;
    сводка одной фразой       правила по ступени, давности и счётчикам, без модели;
    куда вернуться            сравнение миров: где до следующей ступени ближе всего.

Вывод тот же, что в чате, — только инвентарь приходит не от мода, а из файла сохранения,
поэтому мир можно разобрать, не запуская игру.
"""

from __future__ import annotations

import time
from typing import Any, Dict, List, Optional

from saves.scan import Save

DAY_MS = 86_400_000
TOP = 3
# Сюжетные достижения по порядку: по последнему пройденному видно, как далеко зашёл мир.
STORY = (
    ("minecraft:story/mine_stone", "добыт камень"),
    ("minecraft:story/upgrade_tools", "каменные инструменты"),
    ("minecraft:story/smelt_iron", "выплавлено железо"),
    ("minecraft:story/iron_tools", "железные инструменты"),
    ("minecraft:story/mine_diamond", "найдены алмазы"),
    ("minecraft:story/enter_the_nether", "открыт Незер"),
    ("minecraft:story/enchant_item", "зачарован предмет"),
    ("minecraft:story/follow_ender_eye", "найдена крепость"),
    ("minecraft:story/enter_the_end", "открыт Край"),
    ("minecraft:end/kill_dragon", "побеждён дракон"),
)


def _ago(last_played: Optional[int], now_ms: float) -> Optional[int]:
    return None if not last_played else max(0, int((now_ms - last_played) // DAY_MS))


def _days_word(days: int) -> str:
    if days == 0:
        return "сегодня"
    if days == 1:
        return "вчера"
    tail = days % 10
    word = "день" if tail == 1 and days % 100 != 11 else (
        "дня" if 2 <= tail <= 4 and not 12 <= days % 100 <= 14 else "дней")
    return f"{days} {word} назад"


def _top(table: Dict[str, int], kb: Any) -> List[Dict[str, Any]]:
    ranked = sorted(table.items(), key=lambda pair: -pair[1])[:TOP]
    return [{"label": kb.label(item) or item.split(":", 1)[-1], "count": count}
            for item, count in ranked]


def chronicle(save: Save, kb: Any, progression: Any, world_facts: Any = None,
              assistant: Optional[Dict[str, Any]] = None,
              now_ms: Optional[float] = None) -> Dict[str, Any]:
    """Карточка мира: факты сохранения, вывод решателя и память ассистента."""
    now_ms = now_ms if now_ms is not None else time.time() * 1000
    inventory = {item: count for item, count in save.inventory.items() if kb.exists(item)}
    report = progression.assess(inventory)
    steps = len(report.next_plan.actions()) if report.next_plan is not None else None
    feasible = bool(report.next_plan and report.next_plan.feasible)
    next_label = kb.label(report.next_tool) if report.next_tool else None
    story = [title for key, title in STORY if key in save.advancements]
    ready = []
    if world_facts is not None and inventory:
        try:
            ready = [kb.label(item) or item for item in world_facts.available(inventory).items][:5]
        except Exception:
            ready = []
    ago = _ago(save.last_played, now_ms)
    card = {
        "folder": save.folder, "world_id": save.world_id, "name": save.name,
        "mode": "хардкор" if save.hardcore else save.mode,
        "difficulty": save.difficulty, "version": save.version, "day": save.day,
        "last_played": save.last_played, "days_ago": ago,
        "played": _days_word(ago) if ago is not None else None,
        "play_minutes": save.play_minutes,
        "player": {"health": save.health, "food": save.food, "level": save.level,
                   "dimension": save.dimension, "position": save.position},
        "inventory": [{"label": kb.label(item) or item, "count": count}
                      for item, count in sorted(inventory.items(), key=lambda pair: -pair[1])][:12],
        "stage": {"rank": report.rank, "label": report.label,
                  "tool": kb.label(report.tool) if report.tool else None,
                  "next": next_label, "steps": steps, "feasible": feasible,
                  "final": report.final},
        "ready_now": ready,
        "story": story,
        "stats": {"deaths": save.deaths, "walked_km": save.walked_km,
                  "mined_total": sum(save.mined.values()), "mined": _top(save.mined, kb),
                  "crafted": _top(save.crafted, kb), "killed": _top(save.killed, kb),
                  "killed_by": _top(save.killed_by, kb)},
        "assistant": assistant or {},
    }
    card["summary"] = summary(card)
    return card


def summary(card: Dict[str, Any]) -> str:
    """Мир одной фразой — по правилам, из тех же фактов, что в карточке."""
    stage = card["stage"]
    parts: List[str] = []
    if card["mode"] == "творческий":
        parts.append("Творческий мир")
    elif stage["rank"] < 0 and card["story"]:
        # Мир пройден далеко, а кирки с собой нет: это не начало, а пустые руки.
        parts.append("Кирки с собой нет")
    elif stage["rank"] < 0:
        parts.append("Самое начало: кирки ещё нет")
    else:
        parts.append(f"Ступень — {stage['label'].lower()}")
    if card["story"]:
        parts[-1] += f", по сюжету — {card['story'][-1]}"
    if stage["next"] and card["mode"] != "творческий":
        if stage["feasible"] and stage["steps"]:
            parts.append(f"до «{stage['next']}» шагов — {stage['steps']}")
        elif stage["feasible"]:
            parts.append(f"«{stage['next']}» можно сделать прямо сейчас")
    killers = card["stats"]["killed_by"]
    if card["stats"]["deaths"] and killers:
        parts.append(f"гибелей — {card['stats']['deaths']}, чаще всего от «{killers[0]['label']}»")
    elif card["stats"]["deaths"]:
        parts.append(f"гибелей — {card['stats']['deaths']}")
    if card["days_ago"] is not None and card["days_ago"] >= 7:
        parts.append(f"заброшен: последний заход {card['played']}")
    return "; ".join(parts) + "."


def recommend(cards: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """В какой мир вернуться: выживание, где до следующей ступени меньше всего шагов;
    при равенстве — тот, в который заходили позже. Основание называется."""
    open_worlds = [card for card in cards if card["mode"] != "творческий"
                   and card["stage"]["next"] and card["stage"]["feasible"]
                   and card["stage"]["steps"] is not None]
    if not open_worlds:
        return None
    best = min(open_worlds, key=lambda card: (card["stage"]["steps"], -(card["last_played"] or 0)))
    return {"folder": best["folder"], "name": best["name"],
            "reason": (f"до «{best['stage']['next']}» здесь ближе всего: шагов — "
                       f"{best['stage']['steps']}")}


def where_is(cards_inventory: List[Dict[str, Any]], item: str) -> List[Dict[str, Any]]:
    """Миры, в инвентаре которых лежит предмет: [{name, count}]."""
    found = [{"name": entry["name"], "count": entry["inventory"].get(item, 0)}
             for entry in cards_inventory if entry["inventory"].get(item, 0) > 0]
    return sorted(found, key=lambda entry: -entry["count"])
