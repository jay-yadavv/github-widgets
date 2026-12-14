import QtQuick
import QtQuick.Layouts
import qs.Commons
import qs.Commons as Commons

// GitHub contributions heatmap + PR/issue notification card for the Omarchy bar popup.
// Includes Impact Score with category breakdown.
ColumnLayout {
  id: cardRoot

  Commons.Translations { id: strings; directory: Qt.resolvedUrl("i18n") }

  property var githubState: ({})
  property bool loading: false
  property string filterMode: "all" // "all" | "prs" | "issues" | "unread"
  property int nowEpoch: Math.floor(Date.now() / 1000)
  property string metricMode: "contributions" // "contributions" | "impact"
  property string expandedCategory: "" // expanded category key for detailed view

  signal refreshRequested()
  signal filterCycled()
  signal openUrlRequested(string url)
  signal metricToggled()

  function asList(val) {
    return (val && typeof val === "object" && typeof val.length === "number") ? val : []
  }

  readonly property var calendar: (githubState && githubState.calendar) ? githubState.calendar : ({})
  readonly property var impactObj: (githubState && githubState.impact) ? githubState.impact : ({})
  readonly property var categoriesObj: (githubState && githubState.categories) ? githubState.categories : ({})
  readonly property var notificationsObj: (githubState && githubState.notifications) ? githubState.notifications : ({})
  readonly property var activityFeed: asList(githubState && githubState.activityFeed)
  readonly property var weeksData: asList(calendar.weeks)
  readonly property int unreadCount: Number(notificationsObj.unreadCount || 0)
  readonly property var allNotifications: asList(notificationsObj.items)
  readonly property var filteredNotifications: {
    var src = cardRoot.allNotifications
    var out = []
    for (var i = 0; i < src.length; i++) {
      var item = src[i]
      if (!item) continue
      if (cardRoot.filterMode === "unread" && !item.unread) continue
      if (cardRoot.filterMode === "prs" && item.type !== "PullRequest") continue
      if (cardRoot.filterMode === "issues" && item.type !== "Issue") continue
      out.push(item)
      if (out.length >= 8) break
    }
    return out
  }

  readonly property var categorySpecs: [
    { key: "code", label: "cat.code", color: Color.accent },
    { key: "reviews", label: "cat.reviews", color: "#94b8ff" },
    { key: "docs", label: "cat.docs", color: "#f3c977" },
    { key: "triage", label: "cat.triage", color: "#d49cff" },
    { key: "maintenance", label: "cat.maintenance", color: "#7dd3c8" }
  ]

  function catStat(catKey) {
    var obj = cardRoot.categoriesObj[catKey]
    return obj ? obj : ({ count: 0, score: 0, share: 0 })
  }

  function categoryEvents(catKey) {
    var out = []
    var src = cardRoot.activityFeed
    for (var i = 0; i < src.length; i++) {
      var item = src[i]
      if (!item) continue
      if (item.category === catKey) {
        out.push(item)
      }
    }
    return out
  }

  function toggleCategory(catKey) {
    if (cardRoot.expandedCategory === catKey) {
      cardRoot.expandedCategory = ""
    } else {
      cardRoot.expandedCategory = catKey
    }
  }

  spacing: 8

  component PlainText: Text {
    textFormat: Text.PlainText
    renderType: Text.NativeRendering
    font.family: Style.font.family
  }

  function relativeIsoTime(isoStr, nowSec) {
    var s = String(isoStr || "").trim()
    if (!s) return ""
    var ms = Date.parse(s)
    if (!isFinite(ms)) return ""
    var diff = Math.max(0, nowSec - Math.floor(ms / 1000))
    if (diff < 60) return "now"
    if (diff < 3600) return Math.floor(diff / 60) + "m"
    if (diff < 86400) return Math.floor(diff / 3600) + "h"
    return Math.floor(diff / 86400) + "d"
  }

  function relativeEpochTime(epochSec, nowSec) {
    var t = Number(epochSec || 0)
    if (!isFinite(t) || t <= 0) return ""
    var diff = Math.max(0, nowSec - Math.floor(t))
    if (diff < 60) return "just now"
    if (diff < 3600) return Math.floor(diff / 60) + "m ago"
    if (diff < 86400) return Math.floor(diff / 3600) + "h ago"
    return Math.floor(diff / 86400) + "d ago"
  }

  function badgeColorFor(tone) {
    if (tone === "merged") return "#c69ef5"
    if (tone === "open") return Color.accent
    if (tone === "alert" || tone === "closed") return Color.urgent
    return Color.muted
  }

  function shortTagFor(statusTag) {
    if (statusTag === "PR Merged") return "MERGED"
    if (statusTag === "PR Open") return "OPEN"
    if (statusTag === "PR Draft") return "DRAFT"
    if (statusTag === "PR Closed") return "CLOSED"
    if (statusTag === "Issue Closed") return "CLOSED"
    if (statusTag === "Issue") return "ISSUE"
    if (statusTag === "CI") return "CI"
    if (statusTag === "Release") return "REL"
    return String(statusTag || "UPD").toUpperCase().slice(0, 6)
  }

  function filterLabel() {
    if (cardRoot.filterMode === "prs") return "PRs"
    if (cardRoot.filterMode === "issues") return "Issues"
    if (cardRoot.filterMode === "unread") return "Unread"
    return "All"
  }

  function metricLabel() {
    return cardRoot.metricMode === "impact" ? strings.t("metric.impact") : strings.t("metric.contributions")
  }

  function toggleMetric() {
    cardRoot.metricMode = cardRoot.metricMode === "impact" ? "contributions" : "impact"
    cardRoot.metricToggled()
  }

  function categoryShortTag(category, kind) {
    if (kind === "pr_merged") return "MERGED"
    if (category === "reviews") return "REVIEW"
    if (category === "docs") return "DOCS"
    if (category === "triage") return "TRIAGE"
    if (category === "maintenance") return "MAINT"
    return "CODE"
  }

  // Header: handle + unread badge + last sync + refresh button
  RowLayout {
    Layout.fillWidth: true
    spacing: 6

    PlainText {
      text: ""
      font.pixelSize: Style.font.title
      color: Color.accent
    }

    PlainText {
      text: (cardRoot.calendar.login && cardRoot.calendar.login.length > 0)
        ? ("@" + cardRoot.calendar.login)
        : strings.t("widget.title")
      font.pixelSize: Style.font.bodySmall
      font.bold: true
      color: Color.foreground
    }

    Rectangle {
      visible: cardRoot.unreadCount > 0
      radius: 7
      color: Util.alpha(Color.accent, 0.22)
      border.width: 1
      border.color: Util.alpha(Color.accent, 0.5)
      implicitWidth: unreadLbl.implicitWidth + 10
      implicitHeight: 15

      PlainText {
        id: unreadLbl
        anchors.centerIn: parent
        text: cardRoot.unreadCount + " unread"
        font.pixelSize: Style.font.caption - 1
        font.bold: true
        color: Color.accent
      }
    }

    Item { Layout.fillWidth: true }

    PlainText {
      visible: !!cardRoot.githubState.updatedAt
      text: cardRoot.relativeEpochTime(cardRoot.githubState.updatedAt, cardRoot.nowEpoch)
      font.pixelSize: Style.font.caption - 1
      color: Util.alpha(Color.foreground, 0.5)
    }

    Rectangle {
      implicitWidth: 20
      implicitHeight: 20
      radius: 5
      color: refreshMouse.containsMouse
        ? Util.alpha(Color.foreground, 0.14)
        : Util.alpha(Color.foreground, 0.05)

      PlainText {
        anchors.centerIn: parent
        text: cardRoot.loading ? "…" : "↻"
        font.pixelSize: Style.font.bodySmall
        color: cardRoot.loading ? Color.accent : Util.alpha(Color.foreground, 0.8)
      }

      MouseArea {
        id: refreshMouse
        anchors.fill: parent
        hoverEnabled: true
        cursorShape: Qt.PointingHandCursor
        onClicked: cardRoot.refreshRequested()
      }
    }
  }

  // Contributions / Impact section: Canvas heatmap + Hero metric + sub-stats
  RowLayout {
    Layout.fillWidth: true
    spacing: 14

    Canvas {
      id: heatmap
      readonly property int cols: Math.max(1, cardRoot.weeksData.length)
      readonly property int cellSize: 9
      readonly property int gap: 2
      implicitWidth: cols * (cellSize + gap) - gap
      implicitHeight: 7 * (cellSize + gap) - gap
      Layout.preferredWidth: implicitWidth
      Layout.preferredHeight: implicitHeight
      Layout.alignment: Qt.AlignVCenter

      property var weeks: cardRoot.weeksData
      property color baseFill: Util.alpha(Color.foreground, 0.08)
      property color c1: Util.alpha(Color.accent, 0.28)
      property color c2: Util.alpha(Color.accent, 0.52)
      property color c3: Util.alpha(Color.accent, 0.76)
      property color c4: Color.accent

      onWeeksChanged: requestPaint()
      onBaseFillChanged: requestPaint()
      onC4Changed: requestPaint()

      onPaint: {
        var ctx = getContext("2d")
        ctx.clearRect(0, 0, width, height)
        var wList = weeks || []
        var palette = [baseFill, c1, c2, c3, c4]
        var step = cellSize + gap
        for (var w = 0; w < wList.length; w++) {
          var week = wList[w]
          if (!week) continue
          for (var d = 0; d < 7 && d < week.length; d++) {
            var day = week[d]
            if (!day || day[0] < 0) continue
            var lvl = Math.max(0, Math.min(4, Number(day[1] || 0)))
            ctx.fillStyle = palette[lvl]
            ctx.beginPath()
            ctx.roundedRect(w * step, d * step, cellSize, cellSize, 2, 2)
            ctx.fill()
          }
        }
      }
    }

    ColumnLayout {
      Layout.fillWidth: true
      Layout.minimumWidth: 104
      Layout.alignment: Qt.AlignVCenter
      spacing: 2

      // Hero metric (toggleable Contributions <-> Impact)
      Item {
        Layout.fillWidth: true
        implicitHeight: heroCol.implicitHeight
        ColumnLayout {
          id: heroCol
          anchors.left: parent.left
          anchors.right: parent.right
          spacing: 0
          PlainText {
            readonly property var heroVal: cardRoot.metricMode === "impact" ? cardRoot.impactObj.total : cardRoot.calendar.total
            text: String(heroVal !== undefined ? heroVal : "--")
            font.pixelSize: Style.font.display
            font.bold: true
            color: cardRoot.metricMode === "impact" ? Color.accent : Color.foreground
          }
          PlainText {
            text: cardRoot.metricMode === "impact" ? (strings.t("metric.impact") + " \u21c4") : (strings.t("metric.contributions") + " \u21c4")
            font.pixelSize: 9
            font.bold: true
            color: Util.alpha(Color.foreground, 0.58)
          }
        }
        MouseArea {
          anchors.fill: parent
          cursorShape: Qt.PointingHandCursor
          onClicked: cardRoot.toggleMetric()
        }
      }

      Item { implicitHeight: 2 }

      RowLayout {
        Layout.fillWidth: true
        PlainText { text: cardRoot.metricMode === "impact" ? strings.t("stats.raw") : strings.t("stats.today"); font.pixelSize: Style.font.caption - 1; color: Util.alpha(Color.foreground, 0.6) }
        Item { Layout.fillWidth: true }
        PlainText {
          text: String(cardRoot.metricMode === "impact" ? (cardRoot.calendar.total || 0) : (cardRoot.calendar.today || 0))
          font.pixelSize: Style.font.caption - 1; font.bold: true; color: cardRoot.metricMode === "impact" ? Color.foreground : Color.accent
        }
      }

      RowLayout {
        Layout.fillWidth: true
        PlainText { text: strings.t("stats.today"); font.pixelSize: Style.font.caption - 1; color: Util.alpha(Color.foreground, 0.6) }
        Item { Layout.fillWidth: true }
        PlainText {
          text: String(cardRoot.metricMode === "impact" ? (cardRoot.impactObj.today || 0) : (cardRoot.calendar.today || 0))
          font.pixelSize: Style.font.caption - 1; font.bold: true; color: Color.accent
        }
      }

      RowLayout {
        Layout.fillWidth: true
        PlainText { text: strings.t("stats.sevenDays"); font.pixelSize: Style.font.caption - 1; color: Util.alpha(Color.foreground, 0.6) }
        Item { Layout.fillWidth: true }
        PlainText {
          text: String(cardRoot.metricMode === "impact" ? (cardRoot.impactObj.last7Days || 0) : (cardRoot.calendar.last7Days || 0))
          font.pixelSize: Style.font.caption - 1; font.bold: true; color: Color.foreground
        }
      }

      RowLayout {
        Layout.fillWidth: true
        PlainText { text: cardRoot.metricMode === "impact" ? strings.t("stats.signal") : strings.t("stats.streak"); font.pixelSize: Style.font.caption - 1; color: Util.alpha(Color.foreground, 0.6) }
        Item { Layout.fillWidth: true }
        PlainText {
          text: cardRoot.metricMode === "impact" ? (String(cardRoot.impactObj.signalRatio || 0) + "%") : (String(cardRoot.calendar.currentStreak || 0) + "d")
          font.pixelSize: Style.font.caption - 1; font.bold: true; color: Color.foreground
        }
      }
    }
  }

  // Impact Categories breakdown
  ColumnLayout {
    visible: cardRoot.metricMode === "impact" && Object.keys(cardRoot.categoriesObj).length > 0
    Layout.fillWidth: true
    spacing: 4

    RowLayout {
      Layout.fillWidth: true
      spacing: 6
      PlainText {
        text: strings.t("section.categories")
        font.pixelSize: 9
        font.bold: true
        color: Util.alpha(Color.foreground, 0.6)
      }
    }

    RowLayout {
      Layout.fillWidth: true
      spacing: 4
      Repeater {
        model: cardRoot.categorySpecs
        delegate: Rectangle {
          required property var modelData
          readonly property var stat: cardRoot.catStat(modelData.key)
          readonly property bool isExpanded: cardRoot.expandedCategory === modelData.key
          radius: 4
          color: isExpanded ? Util.alpha(modelData.color, 0.22) : Util.alpha(modelData.color, 0.14)
          border.width: 1
          border.color: isExpanded ? modelData.color : Util.alpha(modelData.color, 0.4)
          implicitWidth: catLbl.implicitWidth + 10
          implicitHeight: 16
          PlainText {
            id: catLbl
            anchors.centerIn: parent
            text: strings.t(modelData.label) + " " + String(stat.score || 0)
            font.pixelSize: 8
            font.bold: true
            color: modelData.color
          }
          MouseArea {
            anchors.fill: parent
            hoverEnabled: true
            cursorShape: Qt.PointingHandCursor
            onClicked: cardRoot.toggleCategory(modelData.key)
          }
        }
      }
    }

    // Expanded category detail view
    ColumnLayout {
      visible: cardRoot.expandedCategory !== "" && cardRoot.metricMode === "impact"
      Layout.fillWidth: true
      spacing: 4

      Repeater {
        model: cardRoot.categoryEvents(cardRoot.expandedCategory)
        delegate: Rectangle {
          required property var modelData
          Layout.fillWidth: true
          Layout.minimumWidth: 0
          clip: true
          implicitHeight: rowCol.implicitHeight + 8
          radius: 4
          color: Util.alpha(Color.foreground, 0.04)
          border.width: 1
          border.color: Util.alpha(Color.foreground, 0.08)

          ColumnLayout {
            id: rowCol
            anchors.fill: parent
            anchors.margins: 4
            spacing: 2

            RowLayout {
              Layout.fillWidth: true
              spacing: 6

              Rectangle {
                radius: 2
                color: Util.alpha(catColor, 0.2)
                implicitWidth: tagText.implicitWidth + 6
                implicitHeight: 12
                PlainText {
                  id: tagText
                  anchors.centerIn: parent
                  text: cardRoot.categoryShortTag(modelData.category, modelData.kind)
                  font.pixelSize: 7
                  font.bold: true
                  color: catColor
                }
              }

              PlainText {
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                text: modelData.title || ""
                font.pixelSize: Style.font.caption
                color: Color.foreground
                elide: Text.ElideRight
                maximumLineCount: 1
              }
            }

            RowLayout {
              Layout.fillWidth: true
              spacing: 4

              PlainText {
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                text: {
                  var parts = []
                  if (modelData.repo) parts.push(modelData.repo)
                  if (modelData.count && modelData.count > 1) parts.push("×" + modelData.count)
                  return parts.join(" · ")
                }
                font.pixelSize: 8
                color: Util.alpha(Color.foreground, 0.55)
                elide: Text.ElideRight
                maximumLineCount: 1
              }

              PlainText {
                text: cardRoot.relativeIsoTime(modelData.timestamp || modelData.date, cardRoot.nowEpoch)
                font.pixelSize: 8
                color: Util.alpha(Color.foreground, 0.48)
              }
            }
          }

          readonly property color catColor: (function() {
            for (var i = 0; i < cardRoot.categorySpecs.length; i++) {
              if (cardRoot.categorySpecs[i].key === modelData.category) return cardRoot.categorySpecs[i].color
            }
            return Color.accent
          })()

          MouseArea {
            anchors.fill: parent
            hoverEnabled: true
            cursorShape: Qt.PointingHandCursor
            onClicked: cardRoot.openUrlRequested(modelData.url)
          }
        }
      }
    }
  }

  // Divider
  Rectangle {
    Layout.fillWidth: true
    implicitHeight: 1
    color: Util.alpha(Color.foreground, 0.12)
  }

  // Notifications header + filter pill
  RowLayout {
    Layout.fillWidth: true
    spacing: 6

    PlainText {
      text: strings.t("section.notifications")
      font.pixelSize: 9
      font.bold: true
      color: Util.alpha(Color.foreground, 0.6)
    }

    Item { Layout.fillWidth: true }

    Rectangle {
      radius: 4
      color: filterMouse.containsMouse
        ? Util.alpha(Color.foreground, 0.14)
        : Util.alpha(Color.foreground, 0.06)
      implicitWidth: filterLbl.implicitWidth + 10
      implicitHeight: 16

      PlainText {
        id: filterLbl
        anchors.centerIn: parent
        text: cardRoot.filterLabel()
        font.pixelSize: 9
        color: Color.foreground
      }

      MouseArea {
        id: filterMouse
        anchors.fill: parent
        hoverEnabled: true
        cursorShape: Qt.PointingHandCursor
        onClicked: cardRoot.filterCycled()
      }
    }
  }

  // Notifications list
  ColumnLayout {
    Layout.fillWidth: true
    spacing: 4

    PlainText {
      visible: cardRoot.filteredNotifications.length === 0
      Layout.fillWidth: true
      text: cardRoot.loading
        ? strings.t("empty.syncing")
        : (cardRoot.filterMode === "unread" ? strings.t("empty.unread") : strings.t("empty.all"))
      font.pixelSize: Style.font.caption
      color: Util.alpha(Color.foreground, 0.55)
    }

    Repeater {
      model: cardRoot.filteredNotifications

      delegate: Rectangle {
        id: notifRow
        required property var modelData
        readonly property color badgeColor: cardRoot.badgeColorFor(modelData.tone)

        Layout.fillWidth: true
        Layout.minimumWidth: 0
        clip: true
        implicitHeight: rowCol.implicitHeight + 10
        radius: 5
        color: rowMouse.containsMouse
          ? Util.alpha(Color.foreground, 0.10)
          : (modelData.unread ? Util.alpha(Color.accent, 0.08) : Util.alpha(Color.foreground, 0.03))
        border.width: modelData.unread ? 1 : 0
        border.color: modelData.unread ? Util.alpha(Color.accent, 0.28) : "transparent"

        ColumnLayout {
          id: rowCol
          anchors {
            left: parent.left
            right: parent.right
            top: parent.top
            margins: 4
            leftMargin: 6
            rightMargin: 6
          }
          spacing: 2

          RowLayout {
            Layout.fillWidth: true
            spacing: 6

            Rectangle {
              radius: 3
              color: Util.alpha(notifRow.badgeColor, 0.18)
              border.width: 1
              border.color: Util.alpha(notifRow.badgeColor, 0.55)
              implicitWidth: tagText.implicitWidth + 8
              implicitHeight: 14

              PlainText {
                id: tagText
                anchors.centerIn: parent
                text: cardRoot.shortTagFor(notifRow.modelData.statusTag)
                font.pixelSize: 8
                font.bold: true
                color: notifRow.badgeColor
              }
            }

            PlainText {
              Layout.fillWidth: true
              Layout.minimumWidth: 0
              text: notifRow.modelData.title || ""
              font.pixelSize: Style.font.caption
              font.bold: !!notifRow.modelData.unread
              color: notifRow.modelData.unread ? Color.foreground : Util.alpha(Color.foreground, 0.88)
              elide: Text.ElideRight
              maximumLineCount: 1
            }
          }

          RowLayout {
            Layout.fillWidth: true
            spacing: 4

            PlainText {
              Layout.fillWidth: true
              Layout.minimumWidth: 0
              text: {
                var parts = []
                if (notifRow.modelData.repo) parts.push(notifRow.modelData.repo)
                if (notifRow.modelData.reason) parts.push(notifRow.modelData.reason)
                var rc = Number(notifRow.modelData.repeatCount || 1)
                if (rc > 1) parts.push("×" + rc)
                return parts.join(" · ")
              }
              font.pixelSize: 9
              color: Util.alpha(Color.foreground, 0.55)
              elide: Text.ElideRight
              maximumLineCount: 1
            }

            PlainText {
              text: cardRoot.relativeIsoTime(notifRow.modelData.updatedAt, cardRoot.nowEpoch)
              font.pixelSize: 9
              color: Util.alpha(Color.foreground, 0.48)
            }
          }
        }

        MouseArea {
          id: rowMouse
          anchors.fill: parent
          hoverEnabled: true
          cursorShape: Qt.PointingHandCursor
          onClicked: cardRoot.openUrlRequested(notifRow.modelData.url)
        }
      }
    }
  }

  PlainText {
    visible: !!cardRoot.githubState.error && String(cardRoot.githubState.error).length > 0
    Layout.fillWidth: true
    text: String(cardRoot.githubState.error || "")
    font.pixelSize: 9
    color: Color.urgent
    elide: Text.ElideRight
    maximumLineCount: 1
  }
}
