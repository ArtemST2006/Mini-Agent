import json
from contextlib import contextmanager, suppress
from http.client import HTTPException
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

MAX_RESPONSE_BYTES = 2_000_000
MAX_ERROR_BYTES = 8_192


class HTTPRequestError(RuntimeError):
    def __init__(
        self, message: str, status: int | None = None, *, response_body: bytes = b""
    ) -> None:
        super().__init__(message)
        self.status = status
        self.response_body = response_body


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
def http_open(url, *, timeout, method="POST", payload=None, headers=None, form=None):
    if payload is not None and form is not None:
        raise ValueError("У запроса может быть только один формат тела")
    request_headers = dict(headers or {})
    body = None
    if payload is not None:
        body = json.dumps(payload, allow_nan=False).encode("utf-8")
        request_headers["Content-Type"] = "application/json"
    if form is not None:
        body = urlencode(form).encode("ascii")
        request_headers["Content-Type"] = "application/x-www-form-urlencoded"
    request = Request(url, data=body, headers=request_headers, method=method)
    try:
        with build_opener(NoRedirect()).open(request, timeout=timeout) as response:
            yield response
    except HTTPError as error:
        details = b""
        with suppress(OSError, HTTPException, AttributeError):
            details = error.read(MAX_ERROR_BYTES)
        error.close()
        raise HTTPRequestError(
            f"Сервер вернул HTTP {error.code}", error.code, response_body=details
        ) from None
    except (TimeoutError, URLError, OSError):
        raise HTTPRequestError("Нет ответа от сервера или истёк тайм-аут") from None


def read_body(response) -> bytes:
    body = response.read(MAX_RESPONSE_BYTES + 1)
    if len(body) > MAX_RESPONSE_BYTES:
        raise HTTPRequestError("Ответ сервера превышает лимит")
    return body


def read_json(response):
    try:
        return json.loads(read_body(response))
    except ValueError:
        raise HTTPRequestError("Сервер вернул некорректный JSON") from None
