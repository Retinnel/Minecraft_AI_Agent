"""Чтение NBT — формата, в котором Minecraft хранит `level.dat`.

Нужен только разбор: администратор миров сохранения читает и никогда не пишет. Формат
простой (тег — байт вида, имя, значение; контейнеры вложены), поэтому сторонняя библиотека
не подключается.
"""

from __future__ import annotations

import gzip
import struct
from pathlib import Path
from typing import Any, BinaryIO, Dict

END, BYTE, SHORT, INT, LONG, FLOAT, DOUBLE, BYTE_ARRAY, STRING, LIST, COMPOUND, INT_ARRAY, LONG_ARRAY = range(13)

# Предел вложенности: файл чужой, и бесконечно вложенный список не должен ронять сервер.
MAX_DEPTH = 64

_NUMBERS = {BYTE: ">b", SHORT: ">h", INT: ">i", LONG: ">q", FLOAT: ">f", DOUBLE: ">d"}


class NbtError(ValueError):
    """Файл не является NBT или повреждён."""


def _read(stream: BinaryIO, size: int) -> bytes:
    data = stream.read(size)
    if len(data) != size:
        raise NbtError("файл оборван")
    return data


def _string(stream: BinaryIO) -> str:
    (length,) = struct.unpack(">H", _read(stream, 2))
    return _read(stream, length).decode("utf-8", errors="replace")


def _payload(stream: BinaryIO, kind: int, depth: int) -> Any:
    if depth > MAX_DEPTH:
        raise NbtError("слишком глубокая вложенность")
    if kind in _NUMBERS:
        fmt = _NUMBERS[kind]
        return struct.unpack(fmt, _read(stream, struct.calcsize(fmt)))[0]
    if kind == STRING:
        return _string(stream)
    if kind in (BYTE_ARRAY, INT_ARRAY, LONG_ARRAY):
        (length,) = struct.unpack(">i", _read(stream, 4))
        item = {BYTE_ARRAY: "b", INT_ARRAY: "i", LONG_ARRAY: "q"}[kind]
        if length < 0:
            raise NbtError("отрицательная длина массива")
        return list(struct.unpack(f">{length}{item}", _read(stream, length * struct.calcsize(item))))
    if kind == LIST:
        inner = _read(stream, 1)[0]
        (length,) = struct.unpack(">i", _read(stream, 4))
        return [_payload(stream, inner, depth + 1) for _ in range(max(0, length))]
    if kind == COMPOUND:
        result: Dict[str, Any] = {}
        while True:
            tag = _read(stream, 1)[0]
            if tag == END:
                return result
            name = _string(stream)
            result[name] = _payload(stream, tag, depth + 1)
    raise NbtError(f"неизвестный вид тега {kind}")


def load(path: Path) -> Dict[str, Any]:
    """Корневой составной тег файла (сжатого gzip, как `level.dat`)."""
    try:
        with gzip.open(path, "rb") as stream:
            if _read(stream, 1)[0] != COMPOUND:
                raise NbtError("корень не составной тег")
            _string(stream)
            return _payload(stream, COMPOUND, 0)
    except (OSError, EOFError, struct.error) as error:
        raise NbtError(str(error)) from error
