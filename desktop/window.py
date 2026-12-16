"""Окно ассистента поверх игры: небольшое, всегда сверху, со своим разговором.

Чат Minecraft живёт в моде. Для игры без мода спрашивать через него нелогично, поэтому у
ассистента есть отдельное окно: игра выбирается в нём самом, разговор об этой игре свой и
на чат Minecraft не влияет (`api/window.py`, страница `/mini`).

Запуск (сервер должен работать):
    .venv/Scripts/python.exe -m desktop.window
    .venv/Scripts/python.exe -m desktop.window --game Terraria
    .venv/Scripts/python.exe -m desktop.window --hotkey ctrl+alt+a

Глобальная клавиша (по умолчанию F8) работает из любой программы, в том числе из игры на
переднем плане: нажал — прозвучал сигнал — сказал вопрос; запись закончится сама, когда
игрок замолчит. Слово «ассистент» при этом не нужно. Клавишу окно только слушает: игре оно
ничего не посылает и нажатие у неё не отнимает, если клавиша в игре не занята.

Окно рисует pywebview (`pip install pywebview`). Без него страница открывается в окне
браузера без рамок — работает так же, но поверх игры не держится.
"""

from __future__ import annotations

import argparse
import shutil
import threading
from typing import Callable, Optional, Tuple
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
import webbrowser

DEFAULT_URL = "http://127.0.0.1:8000"
WIDTH, HEIGHT = 400, 620
DEFAULT_HOTKEY = "F8"

# Модификаторы и клавиши Windows для RegisterHotKey.
MODIFIERS = {"alt": 0x0001, "ctrl": 0x0002, "control": 0x0002, "shift": 0x0004, "win": 0x0008}
MOD_NOREPEAT = 0x4000
WM_HOTKEY = 0x0312
NAMED_KEYS = {"space": 0x20, "tab": 0x09, "insert": 0x2D, "home": 0x24, "end": 0x23,
              "pageup": 0x21, "pagedown": 0x22, "pause": 0x13, "scrolllock": 0x91,
              "capslock": 0x14, "`": 0xC0, "\\": 0xDC}


def parse_hotkey(text: str) -> Optional[Tuple[int, int]]:
    """«F8», «ctrl+alt+a» → (модификаторы, код клавиши); None — записано непонятно."""
    parts = [part.strip().lower() for part in (text or "").split("+") if part.strip()]
    if not parts:
        return None
    modifiers = 0
    for part in parts[:-1]:
        if part not in MODIFIERS:
            return None
        modifiers |= MODIFIERS[part]
    key = parts[-1]
    if key in NAMED_KEYS:
        return modifiers, NAMED_KEYS[key]
    if len(key) > 1 and key[0] == "f" and key[1:].isdigit() and 1 <= int(key[1:]) <= 24:
        return modifiers, 0x70 + int(key[1:]) - 1
    if len(key) == 1 and (key.isdigit() or "a" <= key <= "z"):
        return modifiers, ord(key.upper())
    return None


def listen_hotkey(hotkey: str, on_press: Callable[[], None]) -> bool:
    """Слушает глобальную клавишу в своём потоке; False — клавишу зарегистрировать не вышло.

    RegisterHotKey — штатный способ Windows: окно получает сообщение о нажатии, а не
    перехватывает клавиатуру. Клавиш игры оно не видит и ввода не подделывает.
    """
    parsed = parse_hotkey(hotkey)
    if parsed is None or sys.platform != "win32":
        return False
    import ctypes
    from ctypes import wintypes
    modifiers, key = parsed
    ready = threading.Event()
    state = {"ok": False}

    def loop() -> None:
        user32 = ctypes.windll.user32
        state["ok"] = bool(user32.RegisterHotKey(None, 1, modifiers | MOD_NOREPEAT, key))
        ready.set()
        if not state["ok"]:
            return
        message = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
            if message.message == WM_HOTKEY:
                try:
                    on_press()
                except Exception:
                    pass   # окно закрывается или страница ещё не загружена

    threading.Thread(target=loop, name="assistant-hotkey", daemon=True).start()
    ready.wait(2)
    return state["ok"]


def page(base: str, game: str = "") -> str:
    url = base.rstrip("/") + "/mini"
    return url + ("?game=" + urllib.parse.quote(game) if game else "")


def server_alive(base: str) -> bool:
    try:
        with urllib.request.urlopen(base.rstrip("/") + "/api/window/games", timeout=2) as response:
            return response.status == 200
    except (urllib.error.URLError, OSError):
        return False


def open_fallback(url: str) -> None:
    """Без pywebview: окно браузера в режиме приложения, иначе обычная вкладка."""
    for browser in ("msedge", "chrome"):
        path = shutil.which(browser)
        if path:
            subprocess.Popen([path, f"--app={url}", f"--window-size={WIDTH},{HEIGHT}"])
            return
    webbrowser.open(url)


def hide_from_capture(window) -> None:
    """Убирает окно ассистента из снимков экрана (Windows 10 2004 и новее).

    Окно висит поверх игры и попадало в кадр, который разбирает модель зрения: закрывало
    часть сцены и читалось как надпись «Ассистент». Игрок его видит по-прежнему.
    """
    try:
        import ctypes
        handle = int(window.native.Handle.ToInt64())
        ctypes.windll.user32.SetWindowDisplayAffinity(handle, 0x11)   # WDA_EXCLUDEFROMCAPTURE
    except Exception:
        pass   # не Windows или старая сборка: окно просто остаётся в кадре


def main() -> int:
    parser = argparse.ArgumentParser(description="Окно ассистента поверх игры.")
    parser.add_argument("--url", default=DEFAULT_URL, help="адрес сервера ассистента")
    parser.add_argument("--game", default="", help="игра, с которой начать разговор")
    parser.add_argument("--no-top", action="store_true", help="не держать окно поверх остальных")
    parser.add_argument("--hotkey", default=DEFAULT_HOTKEY,
                        help="глобальная клавиша «говорю»: F8, ctrl+alt+a; пусто — без клавиши")
    parser.add_argument("--recordable", action="store_true",
                        help="оставить окно видимым для записи экрана (для съёмки ролика); "
                             "окно тогда попадает и в кадр, который разбирает ассистент")
    args = parser.parse_args()

    if not server_alive(args.url):
        print(f"Сервер ассистента не отвечает по адресу {args.url}. "
              f"Запусти его: scripts/start_server.bat", file=sys.stderr)
        return 1
    url = page(args.url, args.game)
    try:
        import webview
    except ImportError:
        open_fallback(url)
        return 0
    window = webview.create_window("Игровой ассистент", url, width=WIDTH, height=HEIGHT,
                                   on_top=not args.no_top, min_size=(320, 360))
    if not args.recordable:
        window.events.shown += lambda: hide_from_capture(window)
    if args.hotkey:
        # Нажатие передаётся странице: запись и распознавание — её дело.
        heard = listen_hotkey(args.hotkey, lambda: window.evaluate_js("hotkeyTalk()"))
        note = (f"клавиша {args.hotkey.upper()}: нажми и говори" if heard
                else f"клавишу {args.hotkey.upper()} занять не удалось")
        window.events.loaded += lambda: window.evaluate_js(f"hotkeyNote({note!r})")
    # Не приватный режим: разрешение на микрофон, выданное один раз, запоминается.
    webview.start(private_mode=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
