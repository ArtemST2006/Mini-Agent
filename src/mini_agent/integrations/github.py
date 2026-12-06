"""Чтение сведений и открытых задач GitHub-репозитория."""

import re
from urllib.parse import quote, urlsplit

from mini_agent.integrations.http import get_json

API = "https://api.github.com"
REPOSITORY_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9_.-]+")


class GitHub:
    def __init__(self, token: str = "") -> None:
        self.headers = {"Accept": "application/vnd.github+json"}
        if token:
            self.headers["Authorization"] = f"Bearer {token}"

    def repository(self, repository: str) -> dict:
        slug = _repository_name(repository)
        data = get_json(f"{API}/repos/{quote(slug, safe='/')}", headers=self.headers)
        return {
            "name": data["full_name"],
            "description": data.get("description"),
            "url": data["html_url"],
            "default_branch": data.get("default_branch"),
            "stars": data.get("stargazers_count"),
        }

    def issues(self, repository: str, limit: int = 5) -> dict:
        if not 1 <= limit <= 10:
            raise ValueError("Запросите от 1 до 10 задач")
        slug = _repository_name(repository)
        data = get_json(
            f"{API}/search/issues",
            {"q": f"repo:{slug} is:issue is:open", "sort": "updated", "per_page": limit},
            self.headers,
        )
        return {
            "repository": slug,
            "issues": [
                {
                    "number": row["number"],
                    "title": row["title"],
                    "url": row["html_url"],
                    "updated": row.get("updated_at"),
                }
                for row in data["items"][:limit]
            ],
        }


def _repository_name(value: str) -> str:
    value = value.strip().rstrip("/")
    if "://" in value:
        url = urlsplit(value)
        if url.scheme != "https" or url.netloc != "github.com" or url.query or url.fragment:
            raise ValueError("Укажите ссылку https://github.com/owner/repository")
        value = url.path.strip("/")
    name = value.removesuffix(".git")
    if not REPOSITORY_NAME.fullmatch(name) or name.split("/")[-1] in {".", ".."}:
        raise ValueError("Укажите GitHub-репозиторий в формате owner/repository")
    return name
