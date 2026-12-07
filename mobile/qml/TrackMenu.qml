// Меню «⋮» у трека: сыграть следующим, в конец очереди, в любимое, скачать.
import QtQuick
import QtQuick.Controls
import QtQuick.Controls.Material

Menu {
    id: menu
    objectName: "trackMenu"
    z: 2 // выше QueueSheet (z: 1) в слое Overlay
    property string listName
    property int trackIndex: -1
    // app.liked.count — зависимость: пересчитать после лайка где угодно.
    readonly property bool liked: app.liked.count >= 0 && trackIndex >= 0
                                  && app.isLikedFrom(listName, trackIndex)

    // 0 — не скачан, 1 — качается, 2 — скачан; пересчёт при открытии меню.
    property int downloadState: 0
    property bool canRadio: false
    property bool canFallback: false
    onAboutToShow: {
        downloadState = app.downloadStateFrom(listName, trackIndex)
        canRadio = app.canRadioFrom(listName, trackIndex)
        canFallback = app.canYoutubeFallbackFrom(listName, trackIndex)
    }

    Material.background: theme.surfaceHigh
    background: Rectangle {
        implicitWidth: 248
        radius: 14
        color: theme.surfaceHigh
        border.color: theme.stroke
    }

    component QueueAction: MenuItem {
        property string queueAction
        visible: menu.listName === "queue"
        height: visible ? theme.touch : 0
        Accessible.name: text
        onTriggered: app.editQueue(queueAction, menu.trackIndex)
    }
    QueueAction { text: "Переместить выше"; queueAction: "up"; enabled: menu.trackIndex > 0 }
    QueueAction { text: "Переместить ниже"; queueAction: "down"; enabled: menu.trackIndex + 1 < app.queue.count }
    QueueAction { text: "Убрать из очереди"; queueAction: "remove" }

    MenuItem {
        text: "Играть следующим"
        icon.source: "icons/play-next.svg"
        onTriggered: app.playNextFrom(menu.listName, menu.trackIndex)
    }
    MenuItem {
        text: "Найти на YouTube"
        icon.source: "icons/search.svg"
        visible: menu.canFallback
        height: visible ? implicitHeight : 0
        onTriggered: app.findOnYoutubeFrom(menu.listName, menu.trackIndex)
    }
    MenuItem {
        text: "Радио по треку"
        icon.source: "icons/radio.svg"
        visible: menu.canRadio
        height: visible ? implicitHeight : 0
        onTriggered: app.startRadioFrom(menu.listName, menu.trackIndex)
    }
    MenuItem {
        text: "Не рекомендовать"
        icon.source: "icons/x.svg"
        visible: menu.listName === "youtubeRecs"
        height: visible ? implicitHeight : 0
        onTriggered: app.hideRec(menu.trackIndex)
    }
    MenuItem {
        text: "В конец очереди"
        icon.source: "icons/list-plus.svg"
        visible: menu.listName !== "queue"
        height: visible ? implicitHeight : 0
        onTriggered: app.enqueueFrom(menu.listName, menu.trackIndex)
    }
    MenuItem {
        text: menu.liked ? "Убрать из любимого" : "В любимое"
        icon.source: menu.liked ? "icons/heart-filled.svg" : "icons/heart.svg"
        icon.color: menu.liked ? theme.accentPink : theme.text
        onTriggered: app.toggleLikeFrom(menu.listName, menu.trackIndex)
    }
    Menu {
        id: toPlaylist
        z: 3
        title: "В плейлист"
        icon.source: "icons/list-music.svg"
        background: Rectangle { implicitWidth: 248; radius: 14; color: theme.surfaceHigh; border.color: theme.stroke }
        Instantiator {
            model: app.localPlaylists
            delegate: MenuItem {
                required property var modelData
                text: modelData.name
                onTriggered: app.addToPlaylistFrom(menu.listName, menu.trackIndex, modelData.id)
            }
            onObjectAdded: function (index, object) { toPlaylist.insertItem(index, object) }
            onObjectRemoved: function (index, object) { toPlaylist.removeItem(object) }
        }
        MenuItem {
            text: "Новый плейлист…"
            icon.source: "icons/list-plus.svg"
            onTriggered: playlistDialog.openCreate(menu.listName, menu.trackIndex)
        }
    }
    MenuItem {
        text: "Убрать из плейлиста"
        icon.source: "icons/x.svg"
        visible: menu.listName === "playlist"
        height: visible ? implicitHeight : 0
        onTriggered: app.removeFromPlaylist(menu.trackIndex)
    }
    MenuItem {
        text: "Поделиться"
        icon.source: "icons/share.svg"
        onTriggered: app.shareFrom(menu.listName, menu.trackIndex)
    }
    MenuItem {
        text: menu.downloadState === 2 ? "Удалить с телефона"
            : menu.downloadState === 1 ? "Скачивается…" : "Скачать"
        enabled: menu.downloadState !== 1
        icon.source: menu.downloadState === 2 ? "icons/trash.svg" : "icons/download.svg"
        onTriggered: menu.downloadState === 2
            ? app.removeDownloadFrom(menu.listName, menu.trackIndex)
            : app.downloadFrom(menu.listName, menu.trackIndex)
    }
}
