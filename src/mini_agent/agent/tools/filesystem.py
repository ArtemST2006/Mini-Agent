"""Иерархия и текстовые операции в рабочей папке."""

from __future__ import annotations

import stat
from codecs import BOM_UTF8
from dataclasses import dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import RLock
from typing import Literal


def is_link(path: Path) -> bool:
    is_junction = getattr(path, "is_junction", None)
    return path.is_symlink() or bool(is_junction and is_junction())


def workspace_path(root: Path, path: Path) -> Path:
    root = root.resolve()
    candidate = path if path.is_absolute() else root / path
    try:
        parts = candidate.relative_to(root).parts
    except ValueError:
        raise ValueError("Путь выходит за пределы рабочей папки") from None

    resolved = root
    for part in parts:
        if part == "..":
            raise ValueError("Укажите путь внутри рабочей папки без '..'")
        resolved /= part
        if is_link(resolved):
            raise ValueError("Символические ссылки в рабочих путях не поддерживаются")
    if not resolved.resolve().is_relative_to(root):
        raise ValueError("Путь выходит за пределы рабочей папки")
    return resolved


@dataclass(frozen=True)
class WorkspaceEntry:
    name: str
    kind: Literal["file", "directory"]
    children: tuple[WorkspaceEntry, ...] = ()
    truncated: bool = False


class WorkspaceFiles:
    def __init__(self, root: Path, *, max_text_bytes: int = 128_000) -> None:
        self.root = root.resolve(strict=True)
        if not self.root.is_dir():
            raise ValueError("Рабочий путь должен быть каталогом")
        self.max_text_bytes = max_text_bytes
        self._write_lock = RLock()

    def read_text(self, path: Path) -> str:
        target = workspace_path(self.root, path)
        if not target.is_file():
            raise ValueError(f"Текстовый файл не найден: {path}")
        with target.open("rb") as stream:
            data = stream.read(self.max_text_bytes + 1)
        if len(data) > self.max_text_bytes:
            raise ValueError(f"Файл превышает лимит {self.max_text_bytes} байт")
        return data.decode("utf-8-sig")

    def write_text(self, path: Path, text: str) -> None:
        with self._write_lock:
            self._write_text(path, text)

    def _write_text(self, path: Path, text: str) -> None:
        target = workspace_path(self.root, path)
        data = text.encode("utf-8")
        if target.exists() and not target.is_file():
            raise ValueError(f"Путь не является файлом: {path}")
        mode = stat.S_IMODE(target.stat().st_mode) if target.exists() else None
        if mode is not None and not data.startswith(BOM_UTF8):
            with target.open("rb") as stream:
                if stream.read(len(BOM_UTF8)) == BOM_UTF8:
                    data = BOM_UTF8 + data
        if len(data) > self.max_text_bytes:
            raise ValueError(f"Файл превышает лимит {self.max_text_bytes} байт")
        temporary = None
        try:
            with NamedTemporaryFile(dir=target.parent, delete=False) as stream:
                temporary = Path(stream.name)
                stream.write(data)
            if mode is not None:
                temporary.chmod(mode)
            temporary.replace(target)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    def edit_text(self, path: Path, old: str, new: str) -> None:
        with self._write_lock:
            text = self.read_text(path)
            if not old or text.find(old) == -1 or text.find(old) != text.rfind(old):
                raise ValueError("Заменяемый фрагмент должен встречаться ровно один раз")
            self._write_text(path, text.replace(old, new, 1))

    def tree(self, path: Path, depth: int = 3) -> WorkspaceEntry:
        if not 0 <= depth <= 8:
            raise ValueError("Глубина дерева должна быть от 0 до 8")
        root = workspace_path(self.root, path)
        remaining = 200

        def visit(target: Path, level: int, name: str) -> WorkspaceEntry:
            nonlocal remaining
            remaining -= 1
            if target.is_file():
                return WorkspaceEntry(name, "file")
            if not target.is_dir():
                raise ValueError(f"Путь не найден: {target.relative_to(self.root)}")
            children = []
            for child in sorted(target.iterdir(), key=lambda entry: entry.name.casefold()):
                if (
                    is_link(child)
                    or not child.resolve().is_relative_to(self.root)
                    or not (child.is_file() or child.is_dir())
                ):
                    continue
                if level == 0 or remaining == 0:
                    return WorkspaceEntry(name, "directory", tuple(children), truncated=True)
                children.append(visit(child, level - 1, child.name))
            return WorkspaceEntry(name, "directory", tuple(children))

        return visit(root, depth, str(root.relative_to(self.root)))
