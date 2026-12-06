"""HTTP-запросы к настроенным сервисам данных."""

from urllib.parse import urlencode

from mini_agent.http import http_open, read_json

REQUEST_TIMEOUT = 15
USER_AGENT = "Mini-Agent/0.1 (https://github.com/ArtemST2006/Mini-Agent)"


def get_json(url: str, params: dict | None = None, headers: dict | None = None):
    if params:
        url = f"{url}?{urlencode(params)}"
    with http_open(
        url,
        method="GET",
        timeout=REQUEST_TIMEOUT,
        headers={"Accept": "application/json", "User-Agent": USER_AGENT, **(headers or {})},
    ) as response:
        return read_json(response)
