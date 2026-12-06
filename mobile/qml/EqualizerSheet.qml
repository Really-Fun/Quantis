// Полноэкранный 5-полосный эквалайзер с пресетами и усилением баса.
// Открывается с экрана «Сейчас играет» и из «Настроек»; закрывается кнопкой «Назад».
import QtQuick
import QtQuick.Controls
import QtQuick.Controls.Material
import QtQuick.Layouts

Drawer {
    id: sheet
    edge: Qt.BottomEdge
    interactive: false // чтобы вертикальные ползунки не конфликтовали со свайпом шторки
    dragMargin: 0
    modal: true
    dim: false

    readonly property var bandLabels: ["60 Гц", "230 Гц", "910 Гц", "3.6 кГц", "14 кГц"]
    readonly property var presets: [
        { id: 0, label: "Обычный" },
        { id: 1, label: "Бас" },
        { id: 2, label: "Вокал" },
        { id: 3, label: "Ночной" },
        { id: 4, label: "Электроника" },
        { id: 5, label: "Рок" }
    ]

    background: Rectangle {
        color: theme.bg
        Aurora {
            anchors.fill: parent
            visible: sheet.position > 0 && app.hasTrack
            opacity: 0.45
            active: app.playing && !app.loading && sheet.opened
        }
    }

    ColumnLayout {
        anchors.fill: parent
        anchors.leftMargin: theme.gutter
        anchors.rightMargin: theme.gutter
        spacing: 16

        // Шапка: «Назад», заголовок и тумблер включения.
        RowLayout {
            Layout.fillWidth: true
            Layout.topMargin: 8
            Layout.leftMargin: -12
            IconButton {
                iconName: "chevron-left"
                label: "Назад"
                onClicked: sheet.close()
            }
            ColumnLayout {
                Layout.fillWidth: true
                spacing: 1
                Text {
                    text: "Эквалайзер"
                    color: theme.text
                    font.family: theme.display
                    font.pixelSize: 20
                    font.weight: Font.DemiBold
                }
                Text {
                    text: app.eqLabel
                    color: app.eqEnabled ? theme.accentInk : theme.textDim
                    font.family: theme.ui
                    font.pixelSize: 12
                    font.weight: Font.Medium
                }
            }
            PillButton {
                text: "Сброс"
                variant: "text"
                compact: true
                enabled: app.eqEnabled && (app.eqPreset !== 0 || app.eqBass > 0)
                onClicked: app.resetEqualizer()
            }
            Switch {
                checked: app.eqEnabled
                Material.accent: theme.accent
                Accessible.name: "Включить эквалайзер"
                onToggled: app.setEqEnabled(checked)
            }
        }

        // Пресеты (горизонтальная лента чипов).
        ListView {
            Layout.fillWidth: true
            Layout.preferredHeight: 42
            orientation: ListView.Horizontal
            flickableDirection: Flickable.HorizontalFlick
            spacing: 8
            clip: true
            boundsBehavior: Flickable.DragOverBounds
            model: sheet.presets
            delegate: PillButton {
                required property var modelData
                text: modelData.label
                compact: true
                variant: app.eqEnabled && app.eqPreset === modelData.id ? "filled" : "outlined"
                onClicked: app.setEqPreset(modelData.id)
            }
        }

        // 5-полосный блок с вертикальными ползунками и линией 0 дБ.
        Rectangle {
            Layout.fillWidth: true
            Layout.fillHeight: true
            Layout.minimumHeight: 240
            radius: theme.radius + 4
            color: Qt.rgba(0.08, 0.10, 0.14, 0.85)
            border.color: theme.stroke

            // Линия 0 дБ по центру области ползунков.
            Rectangle {
                anchors.left: parent.left
                anchors.right: parent.right
                anchors.leftMargin: 16
                anchors.rightMargin: 16
                anchors.verticalCenter: parent.verticalCenter
                height: 1
                color: theme.stroke
                opacity: 0.8
            }

            RowLayout {
                anchors.fill: parent
                anchors.margins: 14
                spacing: 4
                opacity: app.eqEnabled ? 1.0 : 0.42
                Behavior on opacity { NumberAnimation { duration: theme.fast } }

                Repeater {
                    model: 5
                    delegate: ColumnLayout {
                        id: bandCol
                        required property int index
                        readonly property int db: app.eqBands.length > index ? app.eqBands[index] : 0
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        spacing: 6

                        Text {
                            Layout.alignment: Qt.AlignHCenter
                            text: (bandCol.db > 0 ? "+" : "") + bandCol.db + " дБ"
                            color: bandCol.db === 0 ? theme.textDim : theme.accentInk
                            font.family: theme.ui
                            font.pixelSize: 12
                            font.weight: Font.DemiBold
                            font.features: { "tnum": 1 }
                        }

                        Slider {
                            id: bandSlider
                            Layout.alignment: Qt.AlignHCenter
                            Layout.fillHeight: true
                            orientation: Qt.Vertical
                            from: -10
                            to: 10
                            stepSize: 1
                            snapMode: Slider.SnapAlways
                            value: pressed ? value : bandCol.db
                            Material.accent: theme.accent
                            Accessible.name: sheet.bandLabels[bandCol.index]
                            onMoved: app.setEqBand(bandCol.index, Math.round(value))
                        }

                        Text {
                            Layout.alignment: Qt.AlignHCenter
                            text: sheet.bandLabels[bandCol.index]
                            color: theme.textDim
                            font.family: theme.ui
                            font.pixelSize: 12
                        }
                    }
                }
            }
        }

        // Усиление баса (BassBoost).
        Rectangle {
            Layout.fillWidth: true
            Layout.preferredHeight: 96
            radius: theme.radius + 4
            color: Qt.rgba(0.08, 0.10, 0.14, 0.85)
            border.color: theme.stroke
            opacity: app.eqEnabled ? 1.0 : 0.42
            Behavior on opacity { NumberAnimation { duration: theme.fast } }

            ColumnLayout {
                anchors.fill: parent
                anchors.margins: 16
                spacing: 4

                RowLayout {
                    Layout.fillWidth: true
                    Text {
                        Layout.fillWidth: true
                        text: "Усиление баса"
                        color: theme.text
                        font.family: theme.ui
                        font.pixelSize: 15
                        font.weight: Font.DemiBold
                    }
                    Text {
                        text: app.eqBass + "%"
                        color: app.eqBass > 0 ? theme.accentInk : theme.textDim
                        font.family: theme.ui
                        font.pixelSize: 14
                        font.weight: Font.DemiBold
                        font.features: { "tnum": 1 }
                    }
                }

                Slider {
                    Layout.fillWidth: true
                    from: 0
                    to: 100
                    stepSize: 5
                    value: pressed ? value : app.eqBass
                    Material.accent: theme.accentPink
                    Accessible.name: "Усиление баса"
                    onMoved: app.setEqBass(Math.round(value))
                }
            }
        }

        // Подпись текущего трека внизу, чтобы удобно настраивать звук на слух.
        Text {
            Layout.fillWidth: true
            Layout.bottomMargin: 12
            visible: app.hasTrack
            horizontalAlignment: Text.AlignHCenter
            text: "Сейчас играет: " + app.title + (app.artist ? " — " + app.artist : "")
            color: theme.textDim
            font.family: theme.ui
            font.pixelSize: 12
            elide: Text.ElideRight
        }
    }
}
