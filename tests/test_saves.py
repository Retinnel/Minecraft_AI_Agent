"""Администратор миров: чтение сохранений, вывод решателя по ним, вопросы о мирах."""

import gzip
import json
import struct
import tempfile
import unittest
from pathlib import Path

from api import saves as world_admin
from kb.graph import KnowledgeBase
from resolver.resolve import Resolver
from saves import chronicle, nbt, scan
from solver.planner import Planner
from solver.progression import Progression


def _tag(name, value):
    """Минимальная запись NBT для тестовых сохранений: числа, строки, списки, составные."""
    def payload(item):
        if isinstance(item, bool):
            return nbt.BYTE, struct.pack(">b", int(item))
        if isinstance(item, int):
            return (nbt.LONG, struct.pack(">q", item)) if abs(item) > 2 ** 31 - 1 else (
                nbt.INT, struct.pack(">i", item))
        if isinstance(item, float):
            return nbt.DOUBLE, struct.pack(">d", item)
        if isinstance(item, str):
            raw = item.encode("utf-8")
            return nbt.STRING, struct.pack(">H", len(raw)) + raw
        if isinstance(item, list):
            parts = [payload(entry) for entry in item]
            kind = parts[0][0] if parts else nbt.END
            return nbt.LIST, bytes([kind]) + struct.pack(">i", len(parts)) + b"".join(p[1] for p in parts)
        body = b"".join(_tag(key, entry) for key, entry in item.items())
        return nbt.COMPOUND, body + bytes([nbt.END])

    kind, data = payload(value)
    raw = name.encode("utf-8")
    return bytes([kind]) + struct.pack(">H", len(raw)) + raw + data


def make_save(root: Path, folder: str, *, name=None, inventory=None, game_type=0,
              last_played=1_795_000_000_000, stats=None, advancements=None, day_time=30000):
    world = root / folder
    world.mkdir(parents=True)
    data = {"Data": {
        "LevelName": name or folder, "GameType": game_type, "Difficulty": 2, "hardcore": False,
        "LastPlayed": last_played, "DayTime": day_time, "Version": {"Name": "1.20.1"},
        "Player": {"Health": 18.0, "foodLevel": 17, "XpLevel": 3,
                   "Dimension": "minecraft:overworld", "Pos": [10.5, 64.0, -3.2],
                   "Inventory": [{"id": item, "Count": count} for item, count in
                                 (inventory or {}).items()]},
    }}
    with gzip.open(world / "level.dat", "wb") as target:
        target.write(_tag("", data))
    if stats:
        (world / "stats").mkdir()
        (world / "stats" / "player.json").write_text(json.dumps({"stats": stats}), encoding="utf-8")
    if advancements:
        (world / "advancements").mkdir()
        (world / "advancements" / "player.json").write_text(
            json.dumps({key: {"done": True} for key in advancements}), encoding="utf-8")
    return world


class ScanTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.root = Path(self.dir.name)

    def test_level_dat_stats_and_advancements_are_read(self):
        make_save(self.root, "Base", name="База", inventory={"minecraft:stone_pickaxe": 1,
                                                             "minecraft:cobblestone": 40},
                  stats={"minecraft:custom": {"minecraft:play_time": 72000, "minecraft:deaths": 2,
                                              "minecraft:walk_one_cm": 250000},
                         "minecraft:mined": {"minecraft:stone": 21},
                         "minecraft:killed_by": {"minecraft:creeper": 2}},
                  advancements=["minecraft:story/mine_stone", "minecraft:recipes/misc/torch"])
        save = scan.scan([self.root])[0]
        self.assertEqual((save.name, save.mode, save.day), ("База", "выживание", 2))
        self.assertEqual(save.inventory["minecraft:cobblestone"], 40)
        self.assertEqual((save.play_minutes, save.deaths, save.walked_km), (60, 2, 2.5))
        self.assertEqual(save.killed_by, {"minecraft:creeper": 2})
        # Служебные записи о рецептах достижениями не считаются.
        self.assertEqual(save.advancements, ["minecraft:story/mine_stone"])
        self.assertEqual(save.world_id, "sp:Base")

    def test_recent_first_and_broken_saves_are_skipped(self):
        make_save(self.root, "Old", last_played=1_000)
        make_save(self.root, "New", last_played=2_000)
        broken = self.root / "Broken"
        broken.mkdir()
        (broken / "level.dat").write_bytes(b"not a save")
        self.assertEqual([save.folder for save in scan.scan([self.root])], ["New", "Old"])

    def test_saves_are_never_modified(self):
        world = make_save(self.root, "Base", inventory={"minecraft:stick": 2})
        before = (world / "level.dat").read_bytes()
        scan.scan([self.root])
        self.assertEqual((world / "level.dat").read_bytes(), before)
        self.assertEqual(sorted(path.name for path in world.iterdir()), ["level.dat"])

    def test_nbt_rejects_garbage_without_crashing(self):
        path = self.root / "level.dat"
        with gzip.open(path, "wb") as target:
            target.write(bytes([nbt.COMPOUND, 0, 0, nbt.LIST, 0, 1, 97, nbt.LIST]))
        with self.assertRaises(nbt.NbtError):
            nbt.load(path)


class ChronicleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.kb = KnowledgeBase.shared()
        cls.progression = Progression(cls.kb, Planner(cls.kb))

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.root = Path(self.dir.name)

    def card(self, folder, now_ms=1_795_000_000_000 + chronicle.DAY_MS, **kwargs):
        make_save(self.root, folder, **kwargs)
        save = next(s for s in scan.scan([self.root]) if s.folder == folder)
        return chronicle.chronicle(save, self.kb, self.progression, now_ms=now_ms)

    def test_stage_and_next_step_come_from_the_inventory_in_the_save(self):
        card = self.card("Stone", inventory={"minecraft:stone_pickaxe": 1, "minecraft:iron_ingot": 3,
                                             "minecraft:stick": 2, "minecraft:crafting_table": 1})
        self.assertEqual(card["stage"]["rank"], 1)
        self.assertEqual(card["stage"]["next"], "Железная кирка")
        self.assertEqual(card["stage"]["steps"], 1)
        self.assertIn("до «Железная кирка» шагов — 1", card["summary"])
        self.assertEqual(card["played"], "вчера")

    def test_summary_names_abandonment_deaths_and_empty_hands(self):
        card = self.card("Far", inventory={}, now_ms=1_795_000_000_000 + 30 * chronicle.DAY_MS,
                         advancements=["minecraft:story/mine_diamond"],
                         stats={"minecraft:custom": {"minecraft:deaths": 3},
                                "minecraft:killed_by": {"minecraft:creeper": 3}})
        self.assertIn("Кирки с собой нет", card["summary"])
        self.assertIn("найдены алмазы", card["summary"])
        self.assertIn("гибелей — 3", card["summary"])
        self.assertIn("заброшен", card["summary"])

    def test_creative_world_gets_no_progress_advice(self):
        card = self.card("Build", game_type=1)
        self.assertEqual(card["summary"], "Творческий мир.")

    def test_recommendation_prefers_the_nearest_next_stage_and_gives_the_reason(self):
        near = self.card("Near", inventory={"minecraft:stone_pickaxe": 1, "minecraft:iron_ingot": 3,
                                            "minecraft:stick": 2, "minecraft:crafting_table": 1})
        far = self.card("Far", inventory={})
        creative = self.card("Build", game_type=1)
        advice = chronicle.recommend([far, creative, near])
        self.assertEqual(advice["folder"], "Near")
        self.assertIn("шагов — 1", advice["reason"])
        self.assertIsNone(chronicle.recommend([creative]))


class WorldQuestionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.resolver = Resolver(KnowledgeBase.shared())

    def cards(self):
        def card(name, inventory, steps):
            return {"name": name, "mode": "выживание", "played": "вчера", "last_played": 1,
                    "folder": name, "summary": "Ступень — каменная.", "_inventory": inventory,
                    "stage": {"next": "Железная кирка", "feasible": True, "steps": steps}}
        return [card("База", {"minecraft:diamond": 14}, 3), card("Шахта", {}, 7)]

    def test_only_world_questions_are_taken(self):
        for text in ("мои миры", "Что у меня в мирах?", "в какой мир вернуться"):
            self.assertIsNotNone(world_admin.answer(text, self.cards()), text)
        for text in ("как сделать печь", "дай алмаз", "расскажи про мир"):
            self.assertIsNone(world_admin.answer(text, self.cards()), text)

    def test_overview_starts_with_the_advice(self):
        text = world_admin.answer("мои миры", self.cards())
        self.assertTrue(text.startswith("Вернуться советую в «База»"))
        self.assertIn("Сохранений — 2", text)

    def test_item_is_found_across_saves_by_the_same_resolver(self):
        text = world_admin.answer("в каком мире у меня есть алмазы?", self.cards(),
                                  self.resolver.resolve)
        self.assertEqual(text, "«Алмаз» есть в мирах: «База» — 14.")
        missing = world_admin.answer("в каком мире у меня есть элитры", self.cards(),
                                     self.resolver.resolve)
        self.assertIn("нет в инвентаре ни в одном", missing)

    def test_unknown_item_is_not_guessed(self):
        text = world_admin.answer("в каком мире у меня есть звёздный меч", self.cards(),
                                  self.resolver.resolve)
        self.assertIn("Не понял, какой предмет искать", text)

    def test_no_saves(self):
        self.assertIn("не нашёл", world_admin.answer("мои миры", []))


if __name__ == "__main__":
    unittest.main()
