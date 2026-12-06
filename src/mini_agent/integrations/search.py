"""Поиск по сети с результатами, содержащими ссылки на источники."""

import html
import re
from urllib.parse import quote

from mini_agent.integrations.http import get_json


class WebSearch:
    def __init__(self, brave_key: str = "") -> None:
        self.brave_key = brave_key

    def search(self, query: str, limit: int = 5) -> dict:
        query = query.strip()
        if not 1 <= len(query) <= 400:
            raise ValueError("Поисковый запрос должен содержать от 1 до 400 символов")
        if not 1 <= limit <= 8:
            raise ValueError("Запросите от 1 до 8 результатов поиска")
        russian = bool(re.search(r"[а-яё]", query, re.IGNORECASE))
        if self.brave_key:
            return self._brave(query, limit, russian)
        return self._wikipedia(query, limit, russian)

    def _brave(self, query: str, limit: int, russian: bool) -> dict:
        data = get_json(
            "https://api.search.brave.com/res/v1/web/search",
            {"q": query, "count": limit, "search_lang": "ru" if russian else "en"},
            {"X-Subscription-Token": self.brave_key},
        )
        return {
            "source": "Brave Search",
            "results": [
                {
                    "title": row["title"],
                    "url": row["url"],
                    "snippet": _plain_text(row.get("description", "")),
                }
                for row in data.get("web", {}).get("results", [])[:limit]
            ],
        }

    @staticmethod
    def _wikipedia(query: str, limit: int, russian: bool) -> dict:
        base = f"https://{'ru' if russian else 'en'}.wikipedia.org"
        data = get_json(f"{base}/w/rest.php/v1/search/page", {"q": query, "limit": limit})
        return {
            "source": "Wikipedia",
            "results": [
                {
                    "title": row["title"],
                    "url": f"{base}/wiki/{quote(row['key'], safe='')}",
                    "snippet": _plain_text(row.get("excerpt", "")),
                }
                for row in data.get("pages", [])[:limit]
            ],
        }


def _plain_text(text: str) -> str:
    return html.unescape(re.sub(r"<[^>]*>", "", text))[:450]
