"""Распознавание речи для голоса в игре: проверки записи и обращение к движку (заглушка)."""

import io
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

from api import speech

MOD = Path(__file__).resolve().parent.parent / "mod" / "minecraft-mod" / "src" / "client" / "java"


def _wav(seconds: float, width: int = 2, rate: int = 16000) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as target:
        target.setnchannels(1)
        target.setsampwidth(width)
        target.setframerate(rate)
        target.writeframes(b"\x00" * int(seconds * rate) * width)
    return out.getvalue()


class TranscribeTests(unittest.TestCase):
    def setUp(self):
        patcher = patch.object(speech.keys, "get", return_value="test-key")
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_text_comes_from_the_engine(self):
        seen = {}

        def post(audio, key):
            seen["key"], seen["size"] = key, len(audio)
            return {"text": " дай меч ", "duration_ms": 1000}

        audio = _wav(1.0)
        result = speech.transcribe(audio, post=post)
        self.assertEqual(result["text"], "дай меч")
        self.assertEqual(result["seconds"], 1.0)
        self.assertEqual(seen, {"key": "test-key", "size": len(audio)})

    def test_bad_recordings_never_reach_the_engine(self):
        def post(audio, key):
            raise AssertionError("движок вызван")

        for audio, status in ((b"", 400), (b"not a wav", 400), (_wav(0.1), 400),
                              (_wav(1.0, width=1), 400), (_wav(31.0), 413)):
            with self.assertRaises(speech.SpeechError) as caught:
                speech.transcribe(audio, post=post)
            self.assertEqual(caught.exception.status, status)

    def test_engine_failure_is_a_gateway_error(self):
        def post(audio, key):
            raise TimeoutError()

        with self.assertRaises(speech.SpeechError) as caught:
            speech.transcribe(_wav(1.0), post=post)
        self.assertEqual(caught.exception.status, 502)

    def test_without_key_the_endpoint_says_so(self):
        with patch.object(speech.keys, "get", return_value=None):
            with self.assertRaises(speech.SpeechError) as caught:
                speech.transcribe(_wav(1.0), post=lambda audio, key: {"text": "x"})
        self.assertEqual(caught.exception.status, 503)

    def test_multipart_carries_the_file_field(self):
        body, boundary = speech._multipart(b"RIFFdata")
        self.assertIn(b'name="file"', body)
        self.assertTrue(body.endswith(f"--{boundary}--\r\n".encode()))


class ModVoiceContractTests(unittest.TestCase):
    """Голос в моде — ввод реплики: текст уходит в чат ассистента, а не в команды игры."""

    def test_voice_goes_through_the_chat_path(self):
        source = (MOD / "com/example/assistant/VoiceInput.java").read_text(encoding="utf-8")
        self.assertIn("runtime.sendChatMessage(text)", source)
        for forbidden in ("sendCommand", "sendChat(", "connection.send"):
            self.assertNotIn(forbidden, source)


if __name__ == "__main__":
    unittest.main()


class RepairTests(unittest.TestCase):
    """Правка распознанного по словарю онтологии: только к словам, которые система знает."""

    @classmethod
    def setUpClass(cls):
        from kb.graph import KnowledgeBase
        from resolver.resolve import Resolver
        cls.vocabulary = Resolver(KnowledgeBase.shared()).index.vocabulary

    def repair(self, text):
        from resolver.speech import repair
        return repair(text, self.vocabulary)

    def test_glued_words_are_split_into_known_ones(self):
        self.assertEqual(self.repair("Пустьделаеткаменнуюкирку."), "пусть делает каменную кирку.")
        self.assertEqual(self.repair("дайалмазныймеч"), "дай алмазный меч")

    def test_foreign_punctuation_is_removed(self):
        self.assertEqual(self.repair("начинай。"), "начинай")

    def test_unknown_long_words_are_left_alone(self):
        for text in ("Достопримечательность какая-то", "железнодорожный вокзал",
                     "действительно", "какпобедитьдракона"):
            self.assertEqual(self.repair(text), text)

    def test_real_words_are_not_replaced_by_similar_ones(self):
        self.assertEqual(self.repair("Как сделал печь?"), "Как сделал печь?")

    def test_transcribe_keeps_what_was_heard(self):
        with patch.object(speech.keys, "get", return_value="k"):
            result = speech.transcribe(_wav(1.0), post=lambda audio, key: {"text": "сделайверстак"},
                                       vocabulary=self.vocabulary)
        self.assertEqual((result["text"], result["heard"]), ("сделай верстак", "сделайверстак"))


class WakeWordTests(unittest.TestCase):
    """Постоянное прослушивание: вопросом считается только фраза, начатая с обращения."""

    def test_question_after_the_wake_word(self):
        from resolver.speech import addressed
        self.assertEqual(addressed("Ассистент, что это за предмет?"), "что это за предмет?")
        self.assertEqual(addressed("асистент что у меня в руке"), "что у меня в руке")
        self.assertEqual(addressed("ассистэнт. Куда ставить бур"), "Куда ставить бур")
        self.assertEqual(addressed("ассистент"), "")

    def test_other_talk_is_not_a_question(self):
        from resolver.speech import addressed
        for text in ("граната! назад", "давай зайдём слева там ассистент какой-то", "", None):
            self.assertIsNone(addressed(text))

    def test_companion_keeps_its_own_address(self):
        # «Помощник» — обращение к боту в игре, его нельзя съедать как обращение к ассистенту.
        from resolver.speech import addressed
        self.assertIsNone(addressed("помощник, принеси печь"))
        self.assertEqual(addressed("ассистент, пусть помощник принесёт печь"),
                         "пусть помощник принесёт печь")

    def test_endpoint_returns_no_text_for_unaddressed_speech(self):
        import asyncio
        from unittest.mock import AsyncMock, MagicMock

        def run(heard):
            request = MagicMock()
            request.body = AsyncMock(return_value=_wav(1.0))
            with patch.object(speech, "transcribe", return_value={"text": heard, "heard": heard,
                                                                  "seconds": 1.0, "engine": "s"}), \
                    patch.object(speech, "_vocabulary", return_value=None):
                return asyncio.run(speech.transcribe_audio(request, game="Factorio", wake=""))

        self.assertEqual(run("ну и куда он пошёл"), {"command": None, "seconds": 1.0})
        self.assertEqual(run("ассистент, что это")["command"], "что это")
