// Прослушивания хранятся на устройстве. Столбики показывают минуты по дням.
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

Item {
    id: page
    objectName: "statsPage"
    signal back()
    property int period: 7
    readonly property var report: app.statsReport
    readonly property bool populated: (report.ms || 0) > 0
    Component.onCompleted: app.requestStats(period)
    onPeriodChanged: app.requestStats(period)

    Timer {
        interval: 10000
        repeat: true
        running: page.visible && Qt.application.state === Qt.ApplicationActive
        onTriggered: app.requestStats(page.period)
    }

    component Heading: Text {
        Layout.fillWidth: true
        color: theme.text
        font.family: theme.display
        font.weight: Font.DemiBold
        font.pixelSize: 18
        wrapMode: Text.WordWrap
    }
    component Caption: Text {
        Layout.fillWidth: true
        color: theme.textDim
        font.family: theme.ui
        wrapMode: Text.WordWrap
    }

    ColumnLayout {
        anchors.fill: parent
        anchors.leftMargin: theme.gutter
        anchors.rightMargin: theme.gutter
        RowLayout {
            IconButton { iconName: "chevron-left"; label: "Назад"; onClicked: page.back() }
            Heading { text: "Твоя статистика" }
        }
        RowLayout {
            Layout.fillWidth: true
            spacing: 4
            Repeater {
                model: [7, 30, 0]
                PillButton {
                    required property int modelData
                    Layout.fillWidth: true
                    Layout.preferredWidth: 1
                    text: modelData === 0 ? "Всё время" : modelData + " дней"
                    variant: period === modelData ? "light" : "outlined"
                    Accessible.checkable: true
                    Accessible.checked: period === modelData
                    onClicked: page.period = modelData
                }
            }
        }
        Flickable {
            Layout.fillWidth: true
            Layout.fillHeight: true
            clip: true
            contentWidth: width
            contentHeight: body.implicitHeight + 16
            ColumnLayout {
                id: body
                width: parent.width
                spacing: 12
                Caption {
                    visible: !page.populated
                    text: page.report.count === undefined ? "Загрузка…" : "За этот период прослушиваний пока нет"
                }
                Heading {
                    visible: page.populated
                    text: Math.floor((page.report.ms || 0) / 60000) + " мин"
                }
                Caption {
                    visible: page.populated
                    text: "Прослушиваний: " + (page.report.count || 0)
                }
                Heading { visible: page.populated; text: "Минуты по дням" }
                ListView {
                    id: chart
                    visible: page.populated
                    Layout.fillWidth: true
                    Layout.preferredHeight: 116
                    orientation: ListView.Horizontal
                    clip: true
                    model: page.report.days || []
                    onCountChanged: positionViewAtEnd()
                    delegate: Column {
                        required property var modelData
                        width: 52
                        Accessible.role: Accessible.StaticText
                        Accessible.name: modelData.day + ", минут: " + (modelData.ms / 60000).toFixed(1)
                        Text {
                            anchors.horizontalCenter: parent.horizontalCenter
                            text: (modelData.ms / 60000).toLocaleString(Qt.locale("ru_RU"), "f", 1)
                            color: theme.text
                        }
                        Item {
                            width: parent.width
                            height: 70
                            Rectangle {
                                anchors.bottom: parent.bottom
                                anchors.horizontalCenter: parent.horizontalCenter
                                width: 24
                                height: modelData.ms ? Math.max(2, 70 * modelData.ms / page.report.peak) : 1
                                color: modelData.ms ? theme.accentInk : theme.stroke
                                radius: 3
                            }
                        }
                        Text {
                            anchors.horizontalCenter: parent.horizontalCenter
                            text: modelData.day.slice(8) + "." + modelData.day.slice(5, 7)
                            color: theme.textDim
                        }
                    }
                }
                Heading { visible: (page.report.tracks || []).length > 0; text: "Топ треков" }
                Repeater {
                    model: page.report.tracks || []
                    ItemDelegate {
                        required property var modelData
                        required property int index
                        Layout.fillWidth: true
                        implicitHeight: Math.max(theme.touch, contentItem.implicitHeight + 12)
                        Accessible.name: "Включить " + modelData.title + ", " + modelData.artist
                        onClicked: app.playStatsTrack(index)
                        contentItem: Column {
                            Text {
                                width: parent.width; elide: Text.ElideRight
                                text: modelData.title; color: theme.accentInk
                            }
                            Text {
                                width: parent.width; elide: Text.ElideRight
                                text: modelData.artist + " · " + modelData.count; color: theme.textDim
                            }
                        }
                    }
                }
                Heading { visible: (page.report.artists || []).length > 0; text: "Топ исполнителей" }
                Repeater {
                    model: page.report.artists || []
                    Caption {
                        required property var modelData
                        text: modelData.artist + " · " + modelData.count
                    }
                }
                PillButton {
                    text: "Очистить статистику"
                    variant: "outlined"
                    onClicked: confirm.open()
                }
            }
        }
    }

    Dialog {
        id: confirm
        parent: Overlay.overlay
        anchors.centerIn: parent
        width: Math.min(360, parent.width - 2 * theme.gutter)
        modal: true
        title: "Очистить статистику?"
        contentItem: ColumnLayout {
            Caption { text: "Прослушивания за всё время удалятся с устройства." }
            RowLayout {
                PillButton { text: "Отмена"; variant: "text"; onClicked: confirm.close() }
                PillButton { text: "Очистить"; onClicked: { app.clearStats(); confirm.close() } }
            }
        }
    }
}
