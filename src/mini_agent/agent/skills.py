import re
from dataclasses import dataclass
from pathlib import Path
from typing import TextIO

import yaml

from mini_agent.agent.tools.filesystem import is_link

SKILL_NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*\Z")
MAX_FRONTMATTER = 16_384
MAX_BODY = 128_000


@dataclass(frozen=True)
class SkillInfo:
    name: str
    description: str
    path: Path


class SkillCatalog:
    def discover(self, directory: Path) -> list[SkillInfo]:
        if not directory.is_dir() or is_link(directory):
            return []
        skills = []
        for folder in sorted(directory.iterdir()):
            path = folder / "SKILL.md"
            if is_link(folder) or is_link(path) or not path.is_file():
                continue
            try:
                with path.open(encoding="utf-8-sig") as stream:
                    metadata = self._metadata(stream)
                name = metadata.get("name")
                description = metadata.get("description")
                if (
                    isinstance(name, str)
                    and name == folder.name
                    and len(name) <= 64
                    and SKILL_NAME.fullmatch(name)
                    and isinstance(description, str)
                    and 0 < len(description.strip()) <= 1024
                ):
                    skills.append(SkillInfo(name, description.strip(), path.absolute()))
            except (OSError, ValueError, yaml.YAMLError):
                continue
        return skills

    def load(self, skill: SkillInfo) -> str:
        if is_link(skill.path) or is_link(skill.path.parent) or not skill.path.is_file():
            raise ValueError(f"SKILL.md недоступен: {skill.name}")
        with skill.path.open(encoding="utf-8-sig") as stream:
            self._metadata(stream)
            body = stream.read(MAX_BODY + 1)
        if len(body) > MAX_BODY:
            raise ValueError(f"Инструкция скилла {skill.name} превышает лимит")
        return body.strip()

    @staticmethod
    def _metadata(stream: TextIO) -> dict:
        if stream.readline(10).strip() != "---":
            raise ValueError("В SKILL.md отсутствует YAML-блок")
        lines = []
        remaining = MAX_FRONTMATTER
        while remaining > 0:
            line = stream.readline(remaining + 1)
            if not line:
                break
            if line.rstrip() == "---":
                metadata = yaml.load("".join(lines), Loader=yaml.BaseLoader)
                if not isinstance(metadata, dict):
                    raise ValueError("Метаданные SKILL.md должны быть YAML-словарём")
                return metadata
            lines.append(line)
            remaining -= len(line)
        raise ValueError("В SKILL.md отсутствует конец YAML-блока")
