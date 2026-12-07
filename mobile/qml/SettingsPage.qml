// Настройки: сгруппированные карточки — Аккаунты сверху, Звук, Офлайн и кэш,
// Интерфейс, сворачиваемый Прокси YouTube и О приложении.
import QtQuick
import QtQuick.Controls
import QtQuick.Controls.Material
import QtQuick.Layouts

Item {
    id: page
    signal back()
    signal openAccount()

    property bool proxyExpanded: false

    // Подзаголовок раздела.
    component SectionLabel: Text {
        Layout.topMargin: 12
        Layout.leftMargin: 4
        color: theme.textDim
        font.family: theme.ui
        font.pixelSize: 12
        font.weight: Font.DemiBold
        font.capitalization: Font.AllUppercase
        font.letterSpacing: 1.0
    }

    // Тонкий разделитель между строками внутри одной карточки.
    component Divider: Rectangle {
        Layout.fillWidth: true
        Layout.leftMargin: 16
        Layout.rightMargin: 16
        Layout.preferredHeight: 1
        color: theme.stroke
        opacity: 0.65
    }

    // Группа настроек в единой скруглённой карточке.
    component SettingsGroup: Rectangle {
        default property alias content: inner.data
        Layout.fillWidth: true
        implicitHeight: inner.implicitHeight
        radius: theme.radius + 2
        color: theme.surface
        border.color: theme.stroke
        ColumnLayout {
            id: inner
            anchors.left: parent.left
            anchors.right: parent.right
            spacing: 0
        }
    }

    // Строка-переход внутри карточки: значок, название, подпись, стрелка.
    component LinkRow: ItemDelegate {
        id: row
        property string iconName
        property string caption
        property string hint
        property color hintColor: theme.textDim
        property bool showChevron: true
        property real chevronRotation: 0
        Layout.fillWidth: true
        implicitHeight: 64
        padding: 0
        leftPadding: 14
        rightPadding: 14
        Accessible.name: caption + (hint ? ", " + hint : "")
        background: Rectangle {
            radius: theme.radius + 2
            color: row.down ? theme.surfaceHigh : "transparent"
            Behavior on color { ColorAnimation { duration: theme.fast } }
        }
        contentItem: RowLayout {
            spacing: 12
            Rectangle {
                Layout.preferredWidth: 38
                Layout.preferredHeight: 38
                radius: 19
                color: theme.surfaceHigh
                Image {
                    anchors.centerIn: parent
                    source: "icons/" + row.iconName + ".svg"
                    sourceSize: Qt.size(20, 20)
                    Accessible.ignored: true
                }
            }
            ColumnLayout {
                Layout.fillWidth: true
                spacing: 2
                Text {
                    Layout.fillWidth: true
                    text: row.caption
                    color: theme.text
                    font.family: theme.ui
                    font.pixelSize: 15
                    font.weight: Font.DemiBold
                    elide: Text.ElideRight
                }
                Text {
                    Layout.fillWidth: true
                    visible: text.length > 0
                    text: row.hint
                    color: row.hintColor
                    font.family: theme.ui
                    font.pixelSize: 13
                    elide: Text.ElideRight
                }
            }
            Image {
                visible: row.showChevron
                source: "icons/chevron-right.svg"
                sourceSize: Qt.size(20, 20)
                opacity: 0.55
                rotation: row.chevronRotation
                Behavior on rotation { NumberAnimation { duration: theme.fast } }
                Accessible.ignored: true
            }
        }
    }

    // Строка с тумблером (Switch) внутри карточки.
    component ToggleRow: ItemDelegate {
        id: trow
        property string caption
        property string hint: ""
        property bool value: false
        signal toggledValue(bool checked)
        Layout.fillWidth: true
        implicitHeight: hint.length > 0 ? 64 : 54
        padding: 0
        leftPadding: 16
        rightPadding: 10
        Accessible.name: caption + (hint ? ", " + hint : "")
        Accessible.checked: value
        onClicked: trow.toggledValue(!trow.value)
        background: Rectangle {
            radius: theme.radius + 2
            color: trow.down ? theme.surfaceHigh : "transparent"
            Behavior on color { ColorAnimation { duration: theme.fast } }
        }
        contentItem: RowLayout {
            spacing: 10
            ColumnLayout {
                Layout.fillWidth: true
                spacing: 2
                Text {
                    Layout.fillWidth: true
                    text: trow.caption
                    color: trow.enabled ? theme.text : theme.textDim
                    font.family: theme.ui
                    font.pixelSize: 15
                    font.weight: Font.DemiBold
                    elide: Text.ElideRight
                }
                Text {
                    Layout.fillWidth: true
                    visible: text.length > 0
                    text: trow.hint
                    color: theme.textDim
                    font.family: theme.ui
                    font.pixelSize: 12
                    wrapMode: Text.WordWrap
                }
            }
            Switch {
                checked: trow.value
                enabled: trow.enabled
                Material.accent: theme.accent
                onToggled: trow.toggledValue(checked)
            }
        }
    }

    // Шапка экрана.
    RowLayout {
        id: header
        anchors.top: parent.top
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.topMargin: 8
        anchors.leftMargin: theme.gutter - 12
        anchors.rightMargin: theme.gutter
        IconButton { iconName: "chevron-left"; label: "Назад"; onClicked: page.back() }
        Text {
            Layout.fillWidth: true
            text: "Настройки"
            color: theme.text
            font.family: theme.display
            font.pixelSize: 20
            font.weight: Font.DemiBold
        }
    }

    Flickable {
        id: scroller
        anchors.top: header.bottom
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.bottom: parent.bottom
        contentWidth: width
        contentHeight: column.implicitHeight + 32
        flickableDirection: Flickable.VerticalFlick
        boundsBehavior: Flickable.DragOverBounds
        clip: true
        ScrollIndicator.vertical: ScrollIndicator {}

        ColumnLayout {
            id: column
            x: theme.gutter
            width: scroller.width - 2 * theme.gutter
            spacing: 8

            // --- Аккаунты (сразу сверху для быстрого доступа) ---------------
            SectionLabel { text: "Аккаунты"; Layout.topMargin: 6 }
            SettingsGroup {
                LinkRow {
                    iconName: "user"
                    caption: "Яндекс Музыка"
                    hint: app.loggedIn ? (app.account || "Вход выполнен") : "Войти по OAuth-токену"
                    hintColor: app.loggedIn ? theme.accentInk : theme.yandex
                    onClicked: page.openAccount()
                }
            }

            // --- Звук и поиск -----------------------------------------------
            SectionLabel { text: "Звук и поиск" }
            SettingsGroup {
                LinkRow {
                    iconName: "sliders"
                    caption: "Эквалайзер"
                    hint: app.eqEnabled
                          ? (app.eqLabel + (app.eqBass > 0 ? " · бас +" + app.eqBass + "%" : ""))
                          : "Выключен"
                    hintColor: app.eqEnabled ? theme.accentInk : theme.textDim
                    onClicked: equalizerSheet.open()
                }
                Divider {}
                ToggleRow {
                    caption: "Автофоллбэк на YouTube"
                    hint: "Подбирать замену, если трек недоступен"
                    value: app.autoFallbackYoutube
                    onToggledValue: function (v) { app.setAutoFallbackYoutube(v) }
                }
                Divider {}
                ColumnLayout {
                    Layout.fillWidth: true
                    Layout.margins: 14
                    spacing: 10
                    Text {
                        text: "Поиск по умолчанию"
                        color: theme.text
                        font.family: theme.ui
                        font.pixelSize: 15
                        font.weight: Font.DemiBold
                    }
                    Flow {
                        Layout.fillWidth: true
                        spacing: 8
                        Repeater {
                            model: [
                                { id: "yandex", label: "Яндекс", needLogin: true },
                                { id: "youtube", label: "YouTube", needLogin: false },
                                { id: "soundcloud", label: "SoundCloud", needLogin: false }
                            ]
                            delegate: PillButton {
                                required property var modelData
                                text: modelData.label
                                compact: true
                                enabled: !modelData.needLogin || app.loggedIn
                                variant: app.source === modelData.id ? "filled" : "outlined"
                                onClicked: app.setSource(modelData.id)
                            }
                        }
                    }
                }
            }

            // --- Офлайн и кэш -----------------------------------------------
            SectionLabel { text: "Офлайн и кэш" }
            SettingsGroup {
                ColumnLayout {
                    Layout.fillWidth: true
                    Layout.margins: 14
                    spacing: 10
                    RowLayout {
                        Layout.fillWidth: true
                        ColumnLayout {
                            Layout.fillWidth: true
                            spacing: 2
                            Text {
                                text: "Умный офлайн-кэш"
                                color: theme.text
                                font.family: theme.ui
                                font.pixelSize: 15
                                font.weight: Font.DemiBold
                            }
                            Text {
                                text: "Занято: " + (app.smartCacheBytes / (1024 * 1024)).toFixed(1) + " МБ · скачанное вручную не удаляется"
                                color: theme.textDim
                                font.family: theme.ui
                                font.pixelSize: 12
                            }
                        }
                        PillButton {
                            text: "Очистить"
                            variant: "text"
                            compact: true
                            enabled: app.smartCacheBytes > 0
                            onClicked: app.clearSmartCache()
                        }
                    }
                    Flow {
                        Layout.fillWidth: true
                        spacing: 8
                        Repeater {
                            model: [
                                { mb: 0, label: "Выкл" },
                                { mb: 250, label: "250 МБ" },
                                { mb: 500, label: "500 МБ" },
                                { mb: 1024, label: "1 ГБ" },
                                { mb: 2048, label: "2 ГБ" }
                            ]
                            delegate: PillButton {
                                required property var modelData
                                text: modelData.label
                                compact: true
                                variant: app.smartCacheMb === modelData.mb ? "filled" : "outlined"
                                onClicked: app.setSmartCacheMb(modelData.mb)
                            }
                        }
                    }
                }
                Divider {}
                ToggleRow {
                    caption: "Автокэш «Любимого» по Wi-Fi"
                    hint: app.smartCacheMb > 0
                          ? "Тихо сохранять лайкнутые треки при Wi-Fi"
                          : "Сначала выберите лимит кэша выше"
                    enabled: app.smartCacheMb > 0
                    value: app.autoCacheLikedWifi && app.smartCacheMb > 0
                    onToggledValue: function (v) { app.setAutoCacheLikedWifi(v) }
                }
            }

            // --- Интерфейс --------------------------------------------------
            SectionLabel { text: "Интерфейс" }
            SettingsGroup {
                ToggleRow {
                    caption: "Живой интерфейс"
                    hint: "Аврора и вращение пластинки (выкл — экономит батарею)"
                    value: app.motion
                    onToggledValue: function (v) { app.setMotion(v) }
                }
            }

            // --- Сеть (сворачиваемый блок прокси YouTube) -------------------
            SectionLabel { text: "Сеть" }
            SettingsGroup {
                LinkRow {
                    iconName: "radio"
                    caption: "Прокси YouTube"
                    hint: app.youtubeProxy ? "Настроен" : "Выключен"
                    hintColor: app.youtubeProxy ? theme.accentInk : theme.textDim
                    chevronRotation: page.proxyExpanded ? 90 : 0
                    onClicked: page.proxyExpanded = !page.proxyExpanded
                }
                ColumnLayout {
                    visible: page.proxyExpanded
                    Layout.fillWidth: true
                    Layout.leftMargin: 14
                    Layout.rightMargin: 14
                    Layout.bottomMargin: 14
                    spacing: 8
                    InputField {
                        id: proxyAddress
                        Layout.fillWidth: true
                        Layout.minimumHeight: theme.touch
                        Accessible.name: "Адрес прокси YouTube"
                        placeholderText: "socks5h://хост:порт или http://..."
                        Component.onCompleted: text = app.youtubeProxy
                        echoMode: TextInput.PasswordEchoOnEdit
                        inputMethodHints: Qt.ImhNoPredictiveText | Qt.ImhNoAutoUppercase
                    }
                    Text {
                        Layout.fillWidth: true
                        text: "HTTP, SOCKS5 или SOCKS5H. Пустое поле выключает прокси."
                        color: theme.textDim
                        font.family: theme.ui
                        font.pixelSize: 12
                        wrapMode: Text.WordWrap
                    }
                    RowLayout {
                        Layout.fillWidth: true
                        spacing: 8
                        PillButton {
                            Layout.fillWidth: true
                            variant: "filled"
                            compact: true
                            text: "Сохранить"
                            onClicked: app.saveYoutubeProxy(proxyAddress.text)
                        }
                        PillButton {
                            Layout.fillWidth: true
                            variant: "outlined"
                            compact: true
                            text: "Проверить"
                            onClicked: app.checkYoutubeProxy(proxyAddress.text)
                        }
                    }
                    Text {
                        Layout.fillWidth: true
                        visible: text.length > 0
                        text: app.youtubeProxyStatus
                        Accessible.name: text
                        color: theme.accentInk
                        font.family: theme.ui
                        font.pixelSize: 13
                        wrapMode: Text.WordWrap
                    }
                }
            }

            // --- О приложении -----------------------------------------------
            SectionLabel { text: "О приложении" }
            SettingsGroup {
                LinkRow {
                    iconName: "music"
                    caption: "Показать приветствие"
                    hint: "Пройти первые шаги заново"
                    onClicked: app.showOnboarding()
                }
            }
            Text {
                Layout.fillWidth: true
                Layout.topMargin: 8
                text: "Quantis Mobile · бета"
                color: theme.textDim
                horizontalAlignment: Text.AlignHCenter
                font.family: theme.ui
                font.pixelSize: 12
            }
        }
    }
}
