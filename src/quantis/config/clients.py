"""Инициализация клиентов внешних сервисов (ленивая)."""

from __future__ import annotations

import logging
import threading
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from yandex_music import ClientAsync
    from ytmusicapi import YTMusic

logger = logging.getLogger(__name__)


class Clients:
    """Singleton-фабрика клиентов.

    Yandex и YouTube поднимаются отдельно при первом обращении —
    не блокируют старт приложения.
    """

    _instance: Clients | None = None
    _instance_lock = threading.Lock()
    _initialized: bool = False

    def __new__(cls) -> Clients:
        if cls._instance is None:
            with cls._instance_lock:
                if cls._instance is None:
                    cls._instance = super().__new__(cls)
        return cls._instance

    def __init__(self) -> None:
        if self._initialized:
            return
        self._lock = threading.RLock()
        self._yandex: ClientAsync | None = None
        self._yandex_ready = False
        self._youtube: YTMusic | None = None
        self._youtube_ready = False
        self._initialized = True
        from quantis.services.net_proxy import on_proxy_changed

        on_proxy_changed(self._apply_youtube_proxy)

    def _apply_youtube_proxy(self) -> None:
        """Прокси YouTube сменили: тот же клиент (его держат поиск и волна)
        дальше ходит по-новому."""
        from quantis.services.net_proxy import requests_proxies

        with self._lock:
            if self._youtube is not None:
                self._youtube.proxies = requests_proxies()

    def get_yandex_client(self) -> ClientAsync | None:
        with self._lock:
            if not self._yandex_ready:
                client = self._init_yandex()
                self._yandex = client
                # При временной сетевой ошибке не закрепляем None навсегда.
                self._yandex_ready = client is not None
            return self._yandex

    def get_youtube_client(self) -> YTMusic:
        with self._lock:
            if not self._youtube_ready:
                self._youtube = self._init_youtube()
                self._youtube_ready = True
            assert self._youtube is not None
            return self._youtube

    def reload_yandex_client(self) -> None:
        """Перечитать токен из keyring (после сохранения в настройках)."""
        with self._lock:
            client = self._init_yandex()
            self._yandex = client
            self._yandex_ready = client is not None

    def reload_youtube_client(self) -> None:
        """Перечитать cookie (после сохранения в настройках)."""
        with self._lock:
            self._youtube = self._init_youtube()
            self._youtube_ready = True

    @staticmethod
    def _init_yandex() -> Any:
        from yandex_music import ClientAsync
        from yandex_music.exceptions import NetworkError as NetworkErrorYandex
        from yandex_music.exceptions import TimedOutError

        from quantis.config.credentials import yandex_token

        try:
            return ClientAsync(yandex_token() or None)
        except (TimedOutError, NetworkErrorYandex):
            return None

    @staticmethod
    def _init_youtube() -> Any:
        from ytmusicapi import YTMusic
        from ytmusicapi.exceptions import YTMusicError

        from quantis.config.credentials import yotube_cookie
        from quantis.services.net_proxy import requests_proxies

        proxies = requests_proxies()
        cookie = yotube_cookie()
        if cookie:
            try:
                return YTMusic(auth=cookie, language="ru", location="", proxies=proxies)
            except (YTMusicError, ValueError, TypeError, OSError) as e:
                logger.warning("Ошибка инициализации YTMusic с auth: %s", e)
            except Exception as e:
                logger.warning("Ошибка инициализации YTMusic с auth: %s", e)
        try:
            return YTMusic(language="ru", location="", proxies=proxies)
        except YTMusicError as e:
            logger.warning("Ошибка инициализации YTMusic: %s", e)
            if proxies:
                return YTMusic(language="ru", location="")
            raise
