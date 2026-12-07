"""Узкий контракт для плагинов (без God Object)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QWidget

if TYPE_CHECKING:
    from quantis.controllers.playback_controller import PlaybackController
    from quantis.core.async_bridge import AsyncBridge
    from quantis.models import Track
    from quantis.plugins.event_bus import EventBus
    from quantis.services.music_service import MusicService
    from quantis.services.quantis_account import QuantisAccount


@dataclass
class PluginHost:
    event_bus: EventBus
    playback: PlaybackController
    music: MusicService
    async_bridge: AsyncBridge | None = None
    # Аккаунт сайта Quantis: адрес сервера, токен, сигнал changed.
    account: QuantisAccount | None = None

    def open_accounts(self) -> None:
        """Открыть раздел «Аккаунты» (например, чтобы войти в Quantis)."""
        self.event_bus.accounts_requested.emit()

    def notify(self, title: str, message: str = "", kind: str = "info") -> None:
        """Всплывающее уведомление в окне. kind: "info", "success" или "error".

        Потокобезопасно: можно звать из фонового потока плагина.
        """
        if kind not in ("info", "success", "error"):
            kind = "info"
        self.event_bus.notification_requested.emit(title, message, kind)

    def _run_on_main(
        self,
        fn: Callable[[], None],
        *,
        require_bridge: bool = False,
        caller: str = "",
    ) -> None:
        from PySide6.QtCore import QThread
        from PySide6.QtWidgets import QApplication

        app = QApplication.instance()
        if app is not None and QThread.currentThread() != app.thread():
            if self.async_bridge is None:
                if require_bridge:
                    raise RuntimeError(
                        f"{caller} из фонового потока требует async_bridge"
                    )
                fn()
                return
            self.async_bridge.invoke_main(fn)
            return
        fn()

    def register_nav_item(
        self,
        item_id: str,
        tooltip: str,
        page_id: int,
        *,
        icon: QIcon | None = None,
        on_click: Callable[[], None] | None = None,
    ) -> None:
        from quantis.ui.ui_extensions import NavExtension, UiExtensionHost

        def do_register() -> None:
            UiExtensionHost.instance().register_nav_item(
                NavExtension(
                    item_id=item_id,
                    tooltip=tooltip,
                    icon=icon,
                    page_id=page_id,
                    from_plugin=True,
                    on_click=on_click,
                )
            )

        self._run_on_main(do_register)

    def unregister_nav_item(self, item_id: str) -> None:
        from quantis.ui.ui_extensions import UiExtensionHost

        self._run_on_main(
            lambda: UiExtensionHost.instance().unregister_nav_item(item_id)
        )

    def register_player_action(
        self,
        action_id: str,
        tooltip: str,
        callback: Callable[[], None],
        *,
        icon: QIcon | None = None,
    ) -> None:
        from quantis.ui.ui_extensions import PlayerActionExtension, UiExtensionHost

        def do_register() -> None:
            UiExtensionHost.instance().register_player_action(
                PlayerActionExtension(
                    action_id=action_id,
                    tooltip=tooltip,
                    icon=icon,
                    callback=callback,
                    from_plugin=True,
                )
            )

        self._run_on_main(do_register)

    def unregister_player_action(self, action_id: str) -> None:
        from quantis.ui.ui_extensions import UiExtensionHost

        self._run_on_main(
            lambda: UiExtensionHost.instance().unregister_player_action(action_id)
        )

    def register_track_action(
        self,
        action_id: str,
        label: Callable[[Track], str | None],
        callback: Callable[[Track], None],
    ) -> None:
        """Пункт в контекстном меню любого трека. Колбэки вызываются в UI-потоке."""
        from quantis.ui.ui_extensions import TrackActionExtension, UiExtensionHost

        def do_register() -> None:
            UiExtensionHost.instance().register_track_action(
                TrackActionExtension(
                    action_id=action_id,
                    label=label,
                    callback=callback,
                    from_plugin=True,
                )
            )

        self._run_on_main(do_register)

    def unregister_track_action(self, action_id: str) -> None:
        from quantis.ui.ui_extensions import UiExtensionHost

        self._run_on_main(
            lambda: UiExtensionHost.instance().unregister_track_action(action_id)
        )

    def register_page(
        self,
        page_id: str,
        title: str,
        widget: QWidget,
        *,
        subtitle: str = "",
        icon: QIcon | None = None,
    ) -> None:
        """Регистрирует страницу плагина. Создавать widget нужно в UI-потоке."""
        from PySide6.QtCore import Qt

        from quantis.ui.ui_extensions import PageExtension, UiExtensionHost

        def do_register() -> None:
            widget.setWindowFlags(Qt.WindowType.Widget)
            UiExtensionHost.instance().register_page(
                PageExtension(
                    page_id=page_id,
                    title=title,
                    widget=widget,
                    subtitle=subtitle,
                    icon=icon,
                    from_plugin=True,
                )
            )

        self._run_on_main(do_register, require_bridge=True, caller="register_page")

    def unregister_page(self, page_id: str) -> None:
        from quantis.ui.ui_extensions import UiExtensionHost

        def do_unregister() -> None:
            UiExtensionHost.instance().unregister_nav_item(page_id)
            UiExtensionHost.instance().unregister_page(page_id)

        self._run_on_main(do_unregister)

    def register_background_layer(
        self,
        layer_id: str,
        widget: QWidget,
        *,
        z_order: int = 0,
    ) -> None:
        """Слой между обоями и интерфейсом. Создавать widget нужно в UI-потоке."""
        from PySide6.QtCore import Qt

        from quantis.ui.ui_extensions import BackgroundLayerExtension, UiExtensionHost

        def do_register() -> None:
            widget.setWindowFlags(Qt.WindowType.Widget)
            widget.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            UiExtensionHost.instance().register_background_layer(
                BackgroundLayerExtension(
                    layer_id=layer_id,
                    widget=widget,
                    z_order=z_order,
                    from_plugin=True,
                )
            )

        self._run_on_main(
            do_register,
            require_bridge=True,
            caller="register_background_layer",
        )

    def unregister_background_layer(self, layer_id: str) -> None:
        from quantis.ui.ui_extensions import UiExtensionHost

        self._run_on_main(
            lambda: UiExtensionHost.instance().unregister_background_layer(layer_id)
        )
