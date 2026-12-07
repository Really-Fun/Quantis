// Каркас: вкладки, мини-плеер, нижняя панель и полноэкранный плеер.
// Контроллер приложения — объект «app» (backend.py).
import QtQuick
import QtQuick.Controls
import QtQuick.Controls.Material
import QtQuick.Layouts

ApplicationWindow {
    id: window
    width: 412
    height: 892
    visible: true
    title: "Quantis"
    color: theme.bg

    Material.theme: Material.Dark
    Material.accent: theme.accent
    Material.primary: theme.accent
    Material.background: theme.bg
    Material.foreground: theme.text
    font.family: theme.ui
    font.pixelSize: 16

    Theme { id: theme }

    property int tab: 0

    // Открыть страницу альбома/исполнителя/плейлиста/чарта в стеке вкладки.
    function openPage(stack, kind, ref, title) {
        if (!stack)
            return
        stack.push(collectionPage, { collection: app.openCollection(kind, ref, title || ""), kind: kind })
    }
    // Стек текущей вкладки (у «Медиатеки» он свой, внутри LibraryPage).
    function currentStack() {
        return tab === 0 ? homeStack : tab === 1 ? searchStack : libraryPage
    }
    Component {
        id: collectionPage
        CollectionPage {}
    }
    Component {
        id: homeAccountPage
        AccountPage { onBack: homeStack.pop() }
    }
    Component {
        id: homeSettingsPage
        SettingsPage {
            onBack: homeStack.pop()
            onOpenAccount: homeStack.push(homeAccountPage)
        }
    }

    // Окно python-for-android уже начинается под строкой состояния и
    // кончается над панелью навигации, а SafeArea.margins всё равно сообщает
    // их высоту: с ними отступ получался двойным (чёрные полосы сверху и
    // снизу на телефоне). Поэтому своих отступов не добавляем.
    readonly property real safeTop: 0
    readonly property real safeBottom: 0
    // А шторки (Drawer) живут в слое Overlay, мимо отступов окна, и на
    // Android 15+ (окно от края до края) ложились под строку состояния и
    // панель навигации: шапка плеера налезала на часы. Им — отступы SafeArea.
    readonly property real sheetTop: SafeArea.margins.top
    readonly property real sheetBottom: SafeArea.margins.bottom

    Item {
        anchors.fill: parent
        anchors.topMargin: window.safeTop
        anchors.bottomMargin: window.safeBottom

        StackLayout {
            anchors.top: parent.top
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.bottom: mini.visible ? mini.top : nav.top
            anchors.bottomMargin: mini.visible ? 8 : 0
            currentIndex: window.tab
            StackView {
                id: homeStack
                initialItem: homePage
                HomePage {
                    id: homePage
                    onSearchRequested: function (query) {
                        window.tab = 1
                        searchStack.pop(null)
                        if (query.length > 0)
                            searchPage.runQuery(query)
                    }
                    onPlayerRequested: player.open()
                    onSettingsRequested: if (homeStack.depth === 1) homeStack.push(homeSettingsPage)
                }
            }
            StackView {
                id: searchStack
                initialItem: searchPage
                SearchPage { id: searchPage }
            }
            LibraryPage { id: libraryPage; objectName: "libraryPage" }
        }

        MiniPlayer {
            id: mini
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.bottom: nav.top
            anchors.leftMargin: 8
            anchors.rightMargin: 8
            anchors.bottomMargin: 8
            visible: app.hasTrack
            onOpen: player.open()
        }

        BottomNav {
            id: nav
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.bottom: parent.bottom
            current: window.tab
            // Касание открытой вкладки — к её началу.
            onSelected: function (index) {
                if (index === window.tab && window.currentStack().depth > 1)
                    window.currentStack().pop(null)
                window.tab = index
            }
        }
    }

    QueueSheet {
        id: queueSheet
        objectName: "queueSheet"
        z: 1 // открывается поверх плеера
        width: window.width
        height: window.height * 0.72
        topPadding: window.sheetTop
        bottomPadding: window.sheetBottom
        onClosed: if (window.tab === 0) { homePage.cancelFlick(); homePage.returnToBounds() }
    }

    PlaylistDialog {
        id: playlistDialog
        objectName: "playlistDialog"
        z: 2
    }

    Loader {
        id: lyricsSheet
        active: false
        readonly property bool opened: item !== null && item.opened
        function open() { active = true; if (item) item.open() }
        function close() { if (item) item.close() }
        sourceComponent: Component {
            LyricsSheet {
                objectName: "lyricsSheet"
                z: 1
                width: window.width
                height: window.height * 0.86
                bottomPadding: window.sheetBottom
                onClosed: if (window.tab === 0) { homePage.cancelFlick(); homePage.returnToBounds() }
            }
        }
    }

    Loader {
        id: equalizerSheet
        active: false
        readonly property bool opened: item !== null && item.opened
        function open() { active = true; if (item) item.open() }
        function close() { if (item) item.close() }
        sourceComponent: Component {
            EqualizerSheet {
                objectName: "equalizerSheet"
                z: 1
                width: window.width
                height: window.height
                topPadding: window.sheetTop
                bottomPadding: window.sheetBottom
                onClosed: if (window.tab === 0) { homePage.cancelFlick(); homePage.returnToBounds() }
            }
        }
    }

    PlayerSheet {
        id: player
        objectName: "playerSheet"
        width: window.width
        height: window.height
        topPadding: window.sheetTop
        bottomPadding: window.sheetBottom
        onClosed: if (window.tab === 0) { homePage.cancelFlick(); homePage.returnToBounds() }
    }

    // Приветствие при первом запуске — поверх всего, пока не пройдено.
    Loader {
        id: onboarding
        anchors.fill: parent
        z: 10
        active: !app.onboarded
        sourceComponent: Onboarding {}
    }

    // «Назад» на Android: сначала свернуть плеер, потом на главную.
    Connections {
        target: app
        function onSharedCollectionRequested(kind, ref, title) {
            player.close()
            queueSheet.close()
            lyricsSheet.close()
            window.tab = 0
            window.openPage(homeStack, kind, ref, title)
        }
        function onSharedSearchRequested(query) {
            player.close()
            queueSheet.close()
            lyricsSheet.close()
            window.tab = 1
            searchStack.pop(null)
            searchPage.runQuery(query)
        }
    }

    onClosing: function (close) {
        if (onboarding.item) {
            close.accepted = !onboarding.item.back() // на первом экране — выйти
        } else if (equalizerSheet.opened) {
            close.accepted = false
            equalizerSheet.close()
        } else if (lyricsSheet.opened) {
            close.accepted = false
            lyricsSheet.close()
        } else if (queueSheet.opened) {
            close.accepted = false
            queueSheet.close()
        } else if (player.opened) {
            close.accepted = false
            player.close()
        } else if (window.currentStack().depth > 1) {
            close.accepted = false
            window.currentStack().pop()
        } else if (window.tab !== 0) {
            close.accepted = false
            window.tab = 0
        }
    }
}
