"""Администратор миров: `/api/saves/`, страница `/worlds`, вопросы о мирах в чате.

Соединяет три источника сведений об одном мире: что записала игра (`saves/scan.py`), что
выводит решатель (`saves/chronicle.py`) и что помнит ассистент (`data/worlds/<мир>/`:
разговор, память мира, кампания). Сохранения только читаются.
"""

from __future__ import annotations

import asyncio
import json
import re
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from fastapi import APIRouter

from saves import chronicle as chronicles
from saves import scan

router = APIRouter(prefix="/api/saves", tags=["saves"])

MEMORY_KINDS = {"resource": "жил и руд", "container": "хранилищ", "place": "мест",
                "death": "мест гибели", "note": "заметок"}

# Разбор сохранения стоит десятки миллисекунд (план до следующей ступени); карточка
# пересчитывается, только когда игра переписала level.dat.
_cache: Dict[str, Tuple[float, Dict[str, Any]]] = {}

WORLDS_QUESTION = re.compile(
    r"^\s*(?:покажи\s+|расскажи\s+(?:про|о)\s+)?(?:мои\s+миры|мои\s+сохранения|что\s+(?:у\s+меня\s+)?"
    r"(?:в|с)\s+(?:моих\s+)?(?:мирах|сохранениях)|в\s+какой\s+мир\s+(?:мне\s+)?(?:вернуться|зайти))"
    r"\s*[?.!]*\s*$", re.IGNORECASE)
WHERE_QUESTION = re.compile(
    r"^\s*в\s+как(?:ом|их)\s+(?:мире|мирах|сохранении|сохранениях)\s+(?:у\s+меня\s+)?"
    r"(?:есть|лежит|лежат|остал[а-я]*|был[а-я]*)\s+(.+?)\s*[?.!]*\s*$", re.IGNORECASE)


def _assistant_memory(world_id: str) -> Dict[str, Any]:
    """Что ассистент помнит о мире: число реплик, факты памяти по видам, цель кампании."""
    from api import worlds
    folder = worlds.WORLDS_DIR / worlds.folder_name(world_id)
    if not folder.is_dir():
        return {}
    info: Dict[str, Any] = {"known": True}
    try:
        info["messages"] = sum(1 for line in (folder / "dialogue.jsonl").open(encoding="utf-8")
                               if line.strip())
    except OSError:
        info["messages"] = 0
    kinds: Counter = Counter()
    try:
        for line in (folder / "memory.jsonl").open(encoding="utf-8"):
            try:
                kinds[str(json.loads(line).get("kind") or "")] += 1
            except json.JSONDecodeError:
                continue
    except OSError:
        pass
    info["memory"] = [{"kind": MEMORY_KINDS[kind], "count": count}
                      for kind, count in kinds.most_common() if kind in MEMORY_KINDS]
    try:
        campaign = json.loads((folder / "campaign_state.json").read_text(encoding="utf-8"))
        active = campaign.get("active") or {}
        goal = active.get("goal_label") or active.get("goal") or None
        if goal and ":" in str(goal):
            from api import advice
            goal = advice._assistant_pipeline().kb.label(goal) or goal
        info["campaign"] = goal
    except (OSError, json.JSONDecodeError, AttributeError):
        info["campaign"] = None
    return info


def cards(folders: Optional[List[Path]] = None) -> List[Dict[str, Any]]:
    """Карточки всех сохранений; вывод решателя — на общей базе знаний сервера."""
    from api import advice
    from solver.progression import Progression
    from solver.worldfacts import WorldFacts
    pipeline = advice._assistant_pipeline()
    progression = Progression(pipeline.kb, pipeline.planner)
    facts = WorldFacts(pipeline.kb, pipeline.planner)
    found = []
    saves = scan.scan(folders)
    names = Counter(save.name for save in saves)
    claimed = set()
    for save in saves:
        try:
            stamp = (save.path / "level.dat").stat().st_mtime
        except OSError:
            continue
        key = str(save.path)
        if key not in _cache or _cache[key][0] != stamp:
            card = chronicles.chronicle(save, pipeline.kb, progression, facts)
            card["_inventory"] = dict(save.inventory)
            _cache[key] = (stamp, card)
        card = dict(_cache[key][1])
        # Одноимённые миры различаются папкой сохранения.
        if names[save.name] > 1 and save.folder != save.name:
            card["name"] = f"{save.name} [{save.folder}]"
        # Память ассистента меняется чаще сохранения, поэтому читается каждый раз. Мод
        # называет мир именем папки; если папки с таким именем лежат в двух местах,
        # память относится к той, в которую заходили позже.
        card["assistant"] = {} if save.world_id in claimed else _assistant_memory(save.world_id)
        claimed.add(save.world_id)
        found.append(card)
    return found


def overview(found: List[Dict[str, Any]]) -> Dict[str, Any]:
    public = [{key: value for key, value in card.items() if not key.startswith("_")}
              for card in found]
    return {"worlds": public, "recommend": chronicles.recommend(found),
            "folders": [str(path) for path in scan.directories()]}


def answer(text: str, found: Optional[List[Dict[str, Any]]] = None,
           resolve: Any = None) -> Optional[str]:
    """Ответ на вопрос о мирах шаблоном либо None, если реплика не о них.

    «Мои миры» — сводка и совет, куда вернуться. «В каком мире у меня есть алмазы» —
    поиск предмета по инвентарям сохранений; название определяет тот же резолвер."""
    where = WHERE_QUESTION.match(text or "")
    if not where and not WORLDS_QUESTION.match(text or ""):
        return None
    found = found if found is not None else cards()
    if not found:
        return "Сохранений Minecraft на этом компьютере я не нашёл."
    if where:
        resolution = resolve(where.group(1)) if resolve else None
        if resolution is None or not getattr(resolution, "ok", False):
            return f"Не понял, какой предмет искать по мирам: «{where.group(1)}». Назови точнее."
        holders = chronicles.where_is(
            [{"name": card["name"], "inventory": card["_inventory"]} for card in found],
            resolution.thing)
        label = resolution.label
        if not holders:
            return f"«{label}» нет в инвентаре ни в одном из сохранений: миров проверено — {len(found)}."
        return f"«{label}» есть в мирах: " + "; ".join(
            f"«{holder['name']}» — {holder['count']}" for holder in holders[:5]) + "."
    advice_line = chronicles.recommend(found)
    advice_text = (f"Вернуться советую в «{advice_line['name']}»: {advice_line['reason']}."
                   if advice_line else "")
    lines = [f"«{card['name']}» ({card['mode']}, {card['played'] or 'давно'}): {card['summary']}"
             for card in found[:3]]
    # Совет идёт первым: строка чата короткая, а спрашивают обычно ради него.
    return " ".join(part for part in (advice_text, f"Сохранений — {len(found)}.", *lines) if part)


@router.get("/")
async def get_saves() -> Dict[str, Any]:
    return overview(await asyncio.to_thread(cards))
