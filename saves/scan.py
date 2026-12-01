"""Сохранения Minecraft на диске: что игра сама записала о каждом мире.

Источников три, все читаются и никогда не пишутся:

    level.dat             название, режим, сложность, день, инвентарь и состояние игрока;
    stats/<игрок>.json    сколько наиграно, добыто, скрафчено, убито, сколько раз погиб;
    advancements/*.json   пройденные достижения сюжетной ветки.

Папки сохранений задаёт раздел `saves` в `settings.json`; по умолчанию — сохранения
dev-клиента мода и обычная установка игры.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

from saves import nbt

ROOT = Path(__file__).resolve().parent.parent
SETTINGS_PATH = ROOT / "settings.json"
TICKS_PER_SECOND = 20
TICKS_PER_DAY = 24000
MODES = {0: "выживание", 1: "творческий", 2: "приключение", 3: "наблюдатель"}
DIFFICULTIES = {0: "мирная", 1: "лёгкая", 2: "нормальная", 3: "сложная"}
DIMENSIONS = {"minecraft:overworld": "Верхний мир", "minecraft:the_nether": "Незер",
              "minecraft:the_end": "Край"}
# Сколько сохранений разбирать: в установке игры их бывают сотни.
MAX_SAVES = 60


@dataclass
class Save:
    folder: str
    path: Path
    name: str
    mode: str
    hardcore: bool
    difficulty: str
    version: Optional[str]
    last_played: Optional[int]          # миллисекунды эпохи
    day: int                            # какой идёт игровой день
    inventory: Dict[str, int] = field(default_factory=dict)
    health: Optional[float] = None
    food: Optional[int] = None
    level: int = 0
    dimension: Optional[str] = None
    position: Optional[List[int]] = None
    play_minutes: int = 0
    deaths: int = 0
    killed: Dict[str, int] = field(default_factory=dict)
    killed_by: Dict[str, int] = field(default_factory=dict)
    mined: Dict[str, int] = field(default_factory=dict)
    crafted: Dict[str, int] = field(default_factory=dict)
    walked_km: float = 0.0
    advancements: List[str] = field(default_factory=list)

    @property
    def world_id(self) -> str:
        """Идентификатор мира, каким его называет мод при входе игрока."""
        return f"sp:{self.folder}"


def directories(settings_path: Optional[Path] = None) -> List[Path]:
    """Папки сохранений: из настроек, иначе dev-клиент мода и установка игры."""
    try:
        raw = json.loads(Path(settings_path or SETTINGS_PATH).read_text(encoding="utf-8"))
        listed = (raw.get("saves") or {}).get("dirs") or []
    except (OSError, json.JSONDecodeError, AttributeError):
        listed = []
    found = [Path(os.path.expandvars(str(item))).expanduser() for item in listed if item]
    if not found:
        found = [ROOT / "mod" / "minecraft-mod" / "run" / "saves"]
        appdata = os.environ.get("APPDATA")
        if appdata:
            found.append(Path(appdata) / ".minecraft" / "saves")
    return [path for path in found if path.is_dir()]


def _add(total: Dict[str, int], part: Any) -> None:
    for key, value in (part or {}).items():
        try:
            total[key] = total.get(key, 0) + int(value)
        except (TypeError, ValueError):
            pass


def _stats(world: Path, save: Save) -> None:
    """Счётчики игры. Файлов может быть несколько (по одному на учётную запись) —
    складываются: администратору важен мир, а не то, под каким именем в него заходили."""
    custom: Dict[str, int] = {}
    for path in sorted((world / "stats").glob("*.json")) if (world / "stats").is_dir() else []:
        try:
            stats = json.loads(path.read_text(encoding="utf-8")).get("stats") or {}
        except (OSError, json.JSONDecodeError, AttributeError):
            continue
        _add(custom, stats.get("minecraft:custom"))
        _add(save.killed, stats.get("minecraft:killed"))
        _add(save.killed_by, stats.get("minecraft:killed_by"))
        _add(save.mined, stats.get("minecraft:mined"))
        _add(save.crafted, stats.get("minecraft:crafted"))
    save.play_minutes = round(custom.get("minecraft:play_time", 0) / TICKS_PER_SECOND / 60)
    save.deaths = custom.get("minecraft:deaths", 0)
    centimetres = sum(value for key, value in custom.items() if key.endswith("_one_cm"))
    save.walked_km = round(centimetres / 100_000, 1)


def _advancements(world: Path, save: Save) -> None:
    done = set()
    folder = world / "advancements"
    for path in sorted(folder.glob("*.json")) if folder.is_dir() else []:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        for key, value in data.items():
            # Рецепты — служебные записи; интересны сюжет, Незер, Край, приключения.
            if isinstance(value, dict) and value.get("done") and "recipes/" not in key:
                done.add(key)
    save.advancements = sorted(done)


def read(world: Path) -> Optional[Save]:
    """Одно сохранение; None — папка не является миром или файл повреждён."""
    try:
        data = nbt.load(world / "level.dat").get("Data") or {}
    except nbt.NbtError:
        return None
    player = data.get("Player") or {}
    inventory: Dict[str, int] = {}
    for item in player.get("Inventory") or []:
        if isinstance(item, dict) and item.get("id"):
            inventory[str(item["id"])] = inventory.get(str(item["id"]), 0) + int(item.get("Count") or 0)
    position = player.get("Pos") or []
    save = Save(
        folder=world.name, path=world,
        name=str(data.get("LevelName") or world.name),
        mode=MODES.get(int(data.get("GameType") or 0), "выживание"),
        hardcore=bool(data.get("hardcore")),
        difficulty=DIFFICULTIES.get(int(data.get("Difficulty") or 0), "нормальная"),
        version=(data.get("Version") or {}).get("Name"),
        last_played=int(data["LastPlayed"]) if data.get("LastPlayed") else None,
        day=int(data.get("DayTime") or 0) // TICKS_PER_DAY + 1,
        inventory=inventory,
        health=player.get("Health"), food=player.get("foodLevel"),
        level=int(player.get("XpLevel") or 0),
        dimension=DIMENSIONS.get(str(player.get("Dimension")), player.get("Dimension")),
        position=[round(value) for value in position] if len(position) == 3 else None,
    )
    _stats(world, save)
    _advancements(world, save)
    return save


def scan(folders: Optional[List[Path]] = None) -> List[Save]:
    """Все сохранения, от недавно сыгранных к давним."""
    found: List[Save] = []
    for folder in folders if folders is not None else directories():
        for world in folder.iterdir():
            if world.is_dir() and (world / "level.dat").exists():
                save = read(world)
                if save is not None:
                    found.append(save)
    found.sort(key=lambda save: save.last_played or 0, reverse=True)
    return found[:MAX_SAVES]
