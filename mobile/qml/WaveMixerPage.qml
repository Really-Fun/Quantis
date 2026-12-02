// «Моя волна» таблицей: строки — настроения, столбцы — занятия, ячейка —
// сочетание. Подписи строк и столбцов закреплены. Под таблицей — характер,
// язык и жанр, снизу — что получилось и «Слушать». Логика — wave_mixer.py.
import QtQuick
import QtQuick.Controls
import QtQuick.Controls.Material
import QtQuick.Layouts

Item {
    id: page
    objectName: "waveMixerPage"

    property string mood: ""
    property string activity: ""
    property string character: ""
    property string language: ""
    property string genre: ""
    readonly property string seeds: [mood, activity, character, language, genre]
                                    .filter(function (s) { return s.length > 0 }).join(",")
    readonly property var moods: [{ seed: "", name: "Любое", color: "#4A5266" }].concat(app.waveCatalog.mood)
    readonly property var activities: [{ seed: "", name: "Любое", color: "#4A5266" }].concat(app.waveCatalog.activity)

    readonly property int cellWidth: 76
    readonly property int cellHeight: 52
    readonly property int labelWidth: 92
    readonly property int headHeight: 40

    function has(text, seed) { return seed.length > 0 && text.split(",").indexOf(seed) >= 0 }
    function pick(text) {
        function find(group) {
            var list = app.waveCatalog[group]
            for (var i = 0; i < list.length; i++)
                if (page.has(text, list[i].seed)) return list[i].seed
            return ""
        }
        mood = find("mood"); activity = find("activity"); character = find("character")
        language = find("language"); genre = find("genre")
    }
    Component.onCompleted: if (app.waveSeeds.length > 0) pick(app.waveSeeds)

    component Label: Text {
        color: theme.text
        font.family: theme.ui
        font.pixelSize: 13
        font.weight: Font.DemiBold
        verticalAlignment: Text.AlignVCenter
        elide: Text.ElideRight
    }

    // Кнопка с меню: «Жанр: Рок ▾».
    component Choice: PillButton {
        id: choice
        property string caption
        property string group
        property string value
        signal picked(string seed)
        readonly property string valueName: {
            var list = app.waveCatalog[group]
            for (var i = 0; i < list.length; i++)
                if (list[i].seed === value) return list[i].name
            return ""
        }
        text: valueName || caption
        variant: value ? "light" : "outlined"
        Accessible.name: caption + ": " + (valueName || "любой")
        onClicked: menu.popup(choice, 0, -menu.height)
        Menu {
            id: menu
            height: Math.min(implicitHeight, page.height * 0.6)
            background: Rectangle { implicitWidth: 220; radius: 14; color: theme.surfaceHigh; border.color: theme.stroke }
            Repeater {
                model: [{ seed: "", name: "Любой" }].concat(app.waveCatalog[choice.group])
                delegate: MenuItem {
                    required property var modelData
                    text: (choice.value === modelData.seed ? "✓  " : "") + modelData.name
                    onTriggered: choice.picked(modelData.seed)
                }
            }
        }
    }

    ColumnLayout {
        anchors.fill: parent
        spacing: 8

        RowLayout {
            Layout.fillWidth: true
            Layout.topMargin: 8
            Layout.leftMargin: theme.gutter - 12
            Layout.rightMargin: theme.gutter - 12
            IconButton { iconName: "chevron-left"; label: "Назад"; onClicked: page.StackView.view.pop() }
            Text {
                Layout.fillWidth: true
                text: "Моя волна"
                color: theme.text
                font.family: theme.display
                font.pixelSize: 20
                font.weight: Font.DemiBold
            }
            IconButton {
                iconName: "x"
                label: "Сбросить выбор"
                enabled: page.seeds.length > 0
                onClicked: page.pick("")
            }
        }

        ListView {
            Layout.fillWidth: true
            Layout.preferredHeight: theme.touch
            visible: count > 0
            orientation: ListView.Horizontal
            spacing: 8
            leftMargin: theme.gutter
            rightMargin: theme.gutter
            clip: true
            model: app.waveRecent
            delegate: PillButton {
                required property var modelData
                text: modelData.name
                variant: page.seeds === modelData.seeds ? "light" : "outlined"
                Accessible.name: "Недавнее: " + modelData.name
                onClicked: page.pick(modelData.seeds)
            }
        }

        // Таблица.
        Item {
            id: table
            objectName: "waveTable"
            Layout.fillWidth: true
            Layout.fillHeight: true
            Layout.minimumHeight: 120
            clip: true

            Flickable {
                id: body
                objectName: "waveTableBody"
                x: theme.gutter + page.labelWidth
                y: page.headHeight
                width: table.width - x
                height: table.height - y
                contentWidth: page.activities.length * page.cellWidth + theme.gutter
                contentHeight: page.moods.length * page.cellHeight
                boundsBehavior: Flickable.StopAtBounds
                clip: true
                ScrollIndicator.vertical: ScrollIndicator {}
                ScrollIndicator.horizontal: ScrollIndicator {}

                Repeater {
                    model: page.moods.length * page.activities.length
                    delegate: AbstractButton {
                        id: cell
                        required property int index
                        readonly property var rowItem: page.moods[Math.floor(index / page.activities.length)]
                        readonly property var columnItem: page.activities[index % page.activities.length]
                        readonly property bool chosen: page.mood === rowItem.seed && page.activity === columnItem.seed
                        readonly property string combined: [rowItem.seed, columnItem.seed]
                                                           .filter(function (s) { return s.length > 0 }).join(",")
                        readonly property bool playing: app.waveActive && combined.length > 0
                            && app.waveSeeds.split(",").filter(function (s) {
                                   return s.indexOf("mood:") === 0 || s.indexOf("activity:") === 0
                               }).join(",") === combined
                        x: (index % page.activities.length) * page.cellWidth
                        y: Math.floor(index / page.activities.length) * page.cellHeight
                        width: page.cellWidth
                        height: page.cellHeight
                        Accessible.role: Accessible.Button
                        Accessible.name: (!rowItem.seed && !columnItem.seed ? "Любое настроение и занятие"
                                          : !rowItem.seed ? columnItem.name
                                          : !columnItem.seed ? rowItem.name
                                          : rowItem.name + " и " + columnItem.name)
                                         + (playing ? ", играет" : "")
                        Accessible.checkable: true
                        Accessible.checked: chosen
                        onClicked: { page.mood = rowItem.seed; page.activity = columnItem.seed }
                        background: Item {
                            Rectangle {
                                anchors.fill: parent
                                anchors.margins: 3
                                radius: 12
                                opacity: cell.chosen ? 1 : cell.down ? 0.85 : 0.6
                                border.width: cell.chosen ? 3 : 0
                                border.color: "#FFFFFF"
                                gradient: Gradient {
                                    orientation: Gradient.Horizontal
                                    GradientStop { position: 0; color: cell.rowItem.color }
                                    GradientStop { position: 1; color: cell.columnItem.color }
                                }
                                Behavior on opacity { NumberAnimation { duration: theme.fast } }
                            }
                            Rectangle { // выбор и «играет» — не только цветом
                                anchors.centerIn: parent
                                visible: cell.chosen || cell.playing
                                width: 26; height: 26; radius: 13
                                color: theme.bg
                                Text {
                                    anchors.centerIn: parent
                                    visible: !cell.playing
                                    text: "✓"
                                    color: theme.text
                                    font.pixelSize: 15
                                    Accessible.ignored: true
                                }
                                Image {
                                    anchors.centerIn: parent
                                    visible: cell.playing
                                    source: "icons/play.svg"
                                    sourceSize: Qt.size(14, 14)
                                    Accessible.ignored: true
                                }
                            }
                        }
                    }
                }
            }

            Item { // подписи столбцов едут вместе с таблицей вбок
                x: body.x; width: body.width; height: page.headHeight
                clip: true
                Repeater {
                    model: page.activities
                    delegate: Label {
                        required property int index
                        required property var modelData
                        x: index * page.cellWidth - body.contentX
                        width: page.cellWidth
                        height: page.headHeight
                        horizontalAlignment: Text.AlignHCenter
                        text: modelData.name
                        color: page.activity === modelData.seed ? theme.text : theme.textDim
                        font.pixelSize: 12
                    }
                }
            }
            Item { // подписи строк — вместе с ней вверх и вниз
                x: theme.gutter; y: body.y; width: page.labelWidth; height: body.height
                clip: true
                Repeater {
                    model: page.moods
                    delegate: Label {
                        required property int index
                        required property var modelData
                        y: index * page.cellHeight - body.contentY
                        width: page.labelWidth - 8
                        height: page.cellHeight
                        text: modelData.name
                        color: page.mood === modelData.seed ? theme.text : theme.textDim
                    }
                }
            }
        }

        Flow {
            Layout.fillWidth: true
            Layout.leftMargin: theme.gutter
            Layout.rightMargin: theme.gutter
            spacing: 8
            Choice { caption: "Характер"; group: "character"; value: page.character; onPicked: function (s) { page.character = s } }
            Choice { caption: "Язык"; group: "language"; value: page.language; onPicked: function (s) { page.language = s } }
            Choice { caption: "Жанр"; group: "genre"; value: page.genre; onPicked: function (s) { page.genre = s } }
        }

        RowLayout {
            Layout.fillWidth: true
            Layout.leftMargin: theme.gutter
            Layout.rightMargin: theme.gutter
            Layout.bottomMargin: 8
            spacing: 12
            ColumnLayout {
                Layout.fillWidth: true
                spacing: 2
                Text {
                    Layout.fillWidth: true
                    text: app.waveTitle(page.seeds)
                    color: theme.text
                    font.family: theme.ui
                    font.pixelSize: 16
                    font.weight: Font.DemiBold
                    elide: Text.ElideRight
                }
                Text {
                    Layout.fillWidth: true
                    visible: text.length > 0
                    text: app.status
                    color: theme.textDim
                    font.family: theme.ui
                    font.pixelSize: 13
                    wrapMode: Text.WordWrap
                    maximumLineCount: 2
                    elide: Text.ElideRight
                }
            }
            PillButton {
                objectName: "waveListen"
                text: app.waveLoading ? "Запускаем…" : "Слушать"
                enabled: !app.waveLoading
                onClicked: app.startMix(page.seeds)
            }
        }
    }
}
