"""Проверка адреса и транспорт только для YouTube."""

import ssl
import urllib.error
import urllib.request
from urllib.parse import unquote, urlsplit

from youtube_limit import AttemptLog


def normalize_proxy(text: str | None) -> str:
    raw = (text or "").strip()
    if not raw:
        return ""
    if "://" not in raw:
        raw = "http://" + raw
    try:
        parts = urlsplit(raw)
        if (
            parts.scheme in ("http", "socks5", "socks5h")
            and parts.hostname
            and parts.port
            and parts.path in ("", "/")
            and not parts.query
            and not parts.fragment
            and not any(c.isspace() or ord(c) < 32 for c in raw)
        ):
            return f"{parts.scheme}://{parts.netloc}"
    except ValueError:
        pass
    raise ValueError(
        "Укажите адрес и порт прокси со схемой http://, socks5:// или socks5h://."
    )


def route(url: str, proxy: str) -> str:
    host = urlsplit(url).hostname or ""
    if any(
        host == h or host.endswith("." + h) for h in ("googlevideo.com", "youtube.com")
    ):
        return proxy
    return ""


def options(proxy: str) -> dict:
    return {"proxy": proxy, "logger": AttemptLog()}


def open_request(request, proxy, context, timeout):
    """Range и TLS сохраняются на всём пути. Перенаправления через прокси запрещены."""
    proxy = route(request.full_url, proxy)
    if not proxy:
        return urllib.request.urlopen(request, timeout=timeout, context=context)

    import urllib3

    try:
        parts = urlsplit(proxy)
        if parts.scheme.startswith("socks"):
            from urllib3.contrib.socks import SOCKSProxyManager

            manager = SOCKSProxyManager(proxy, ssl_context=context)
        else:
            headers = {}
            if parts.username is not None:
                auth = unquote(parts.username) + ":" + unquote(parts.password or "")
                headers = urllib3.make_headers(proxy_basic_auth=auth)
            manager = urllib3.ProxyManager(
                proxy, proxy_headers=headers, ssl_context=context
            )
        response = manager.request(
            request.get_method(),
            request.full_url,
            headers=dict(request.header_items()),
            preload_content=False,
            decode_content=False,
            retries=False,
            redirect=False,
            timeout=timeout,
        )
    except Exception:
        raise OSError("Не удалось подключиться к YouTube через прокси") from None
    if not 200 <= response.status < 300:
        response.close()
        raise urllib.error.HTTPError(
            request.full_url, response.status, "Ошибка YouTube", response.headers, None
        )
    return response


def check_proxy(text: str) -> str:
    proxy = normalize_proxy(text)
    request = urllib.request.Request("https://www.youtube.com/generate_204")
    try:
        with open_request(request, proxy, ssl.create_default_context(), 8) as response:
            if response.status == 204:
                return (
                    "YouTube доступен через прокси"
                    if proxy
                    else "YouTube доступен напрямую"
                )
    except OSError:
        pass
    return "Не удалось подключиться к YouTube"


class ProxySettings:
    """Сохранённый адрес и состояние проверки. Устаревший ответ не меняет подпись."""

    key = "youtube/proxy"

    def __init__(self, value, apply_proxy, persist, changed):
        self._apply_proxy = apply_proxy
        self._persist = persist
        self._changed = changed
        self._request = 0
        self.value = ""
        self._set(value, persist=False)

    def _set(self, text, *, persist):
        self._request += 1
        try:
            self.value = self._apply_proxy(text)
        except ValueError as exc:
            self.status = str(exc)
        else:
            if persist:
                self._persist(self.key, self.value)
            self.status = "Прокси включён" if self.value else "Прокси выключен"
        self._changed()

    def save(self, text):
        self._set(text, persist=True)

    def check(self, text, run):
        self._request += 1
        request = self._request

        def done(status):
            if request == self._request:
                self.status = status
                self._changed()

        try:
            value = normalize_proxy(text)
        except ValueError as exc:
            done(str(exc))
            return
        done("Проверяем соединение…")
        run(
            check_proxy,
            (value,),
            done,
            lambda _: done("Не удалось подключиться к YouTube"),
        )
