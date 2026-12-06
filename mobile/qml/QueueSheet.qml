// Очередь: что играет и что дальше. Касание — сыграть с этого трека.
import QtQuick
import QtQuick.Controls
import QtQuick.Controls.Material
import QtQuick.Layouts

Drawer {
    id: sheet
    edge: Qt.BottomEdge
    interactive: opened
    dragMargin: 0
    modal: true
    // Тёмное затемнение под шторкой: у Material по умолчанию светлое.
    Overlay.modal: Rectangle { color: Qt.rgba(0, 0, 0, 0.55) }

    background: Rectangle {
        color: theme.surface
        radius: 24
        Rectangle { // нижние углы — прямые
            anchors.bottom: parent.bottom
            width: parent.width; height: 24
            color: parent.color
        }
    }

    onOpened: list.positionViewAtIndex(Math.max(0, app.queueIndex), ListView.Beginning)

    ColumnLayout {
        anchors.fill: parent
        spacing: 0

        Rectangle { // ручка шторки
            Layout.alignment: Qt.AlignHCenter
            Layout.topMargin: 10
            width: 36; height: 4; radius: 2
            color: theme.stroke
        }
        RowLayout {
            Layout.fillWidth: true
            Layout.leftMargin: theme.gutter
            Layout.rightMargin: 4
            Layout.topMargin: 8
            ColumnLayout {
                spacing: 2
                Text {
                    text: "Очередь"
                    color: theme.text
                    font.family: theme.display
                    font.pixelSize: 20
                    font.weight: Font.DemiBold
                }
                Text {
                    text: !app.waveActive ? app.queue.count + " в очереди"
                          : app.waveName === "Моя волна" ? "Моя волна" : "Моя волна · " + app.waveName
                    color: theme.textDim
                    font.family: theme.ui
                    font.pixelSize: 13
                }
            }
            Item { Layout.fillWidth: true }
            IconButton {
                id: more
                iconName: "more-vertical"
                label: "Действия с очередью"
                onClicked: queueMenu.popup(more, 0, height)
                Menu {
                    id: queueMenu
                    z: 2 // выше QueueSheet (z: 1) в слое Overlay
                    MenuItem {
                        text: "Сохранить как плейлист"
                        Accessible.name: text
                        implicitHeight: theme.touch
                        enabled: app.queue.count > 0
                        onTriggered: playlistDialog.openCreate("queue", -1)
                    }
                    MenuItem {
                        text: "Очистить после текущего"
                        Accessible.name: text
                        implicitHeight: theme.touch
                        enabled: app.waveActive || app.queueIndex + 1 < app.queue.count
                        onTriggered: app.editQueue("clear", -1)
                    }
                }
            }
            IconButton { iconName: "x"; label: "Закрыть очередь"; onClicked: sheet.close() }
        }
        ListView {
            id: list
            Layout.fillWidth: true
            Layout.fillHeight: true
            Layout.topMargin: 8
            clip: true
            model: app.queue
            delegate: TrackRow {
                listName: "queue"
                current: index === app.queueIndex
            }
            ScrollIndicator.vertical: ScrollIndicator {}
        }
        RowLayout {
            visible: app.queueUndoAvailable
            Layout.fillWidth: true
            Layout.leftMargin: theme.gutter
            Text { Layout.fillWidth: true; text: "Трек удалён"; color: theme.text }
            PillButton { text: "Отменить"; variant: "text"; onClicked: app.undoQueue() }
        }
    }
}
