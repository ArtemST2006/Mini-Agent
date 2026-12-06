import json
from contextlib import contextmanager
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

MAX_RESPONSE_BYTES = 2_000_000


class HTTPRequestError(RuntimeError):
    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def validate_http_url(url: str) -> str:
    parts = urlsplit(url)
    if parts.scheme not in {"http", "https"} or not parts.hostname or parts.username is not None:
        raise ValueError("Укажите URL HTTP(S) без данных входа")
    if parts.fragment:
        raise ValueError("URL сервера не должен содержать фрагмент")
    return url


@contextmanager
def http_open(url, *, timeout, method="POST", payload=None, headers=None):
    body = None if payload is None else json.dumps(payload, allow_nan=False).encode("utf-8")
    request_headers = dict(headers or {})
    if body is not None:
        request_headers["Content-Type"] = "application/json"
    request = Request(url, data=body, headers=request_headers, method=method)
    try:
        with build_opener(NoRedirect()).open(request, timeout=timeout) as response:
            yield response
    except HTTPError as error:
        error.close()
        raise HTTPRequestError(f"Сервер вернул HTTP {error.code}", error.code) from None
    except (TimeoutError, URLError, OSError):
        raise HTTPRequestError("Нет ответа от сервера или истёк тайм-аут") from None


def read_json(response):
    body = response.read(MAX_RESPONSE_BYTES + 1)
    if len(body) > MAX_RESPONSE_BYTES:
        raise HTTPRequestError("Ответ сервера превышает лимит")
    try:
        return json.loads(body)
    except ValueError:
        raise HTTPRequestError("Сервер вернул некорректный JSON") from None
