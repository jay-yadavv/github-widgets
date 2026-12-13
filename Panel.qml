import QtQuick
import Quickshell
import Quickshell.Io
import qs.Commons
import qs.Ui

// Top-bar widget + KeyboardPanel popup for jay.github-desktop.
// Watches the shared state.json cache maintained by Main.qml (service).
Panel {
  id: root
  moduleName: "jay.github-desktop"
  ipcTarget: "jay.github-desktop.panel"
  manageIpc: true

  readonly property string home: Quickshell.env("HOME")
  readonly property string cacheBase: {
    var xdg = Quickshell.env("XDG_CACHE_HOME")
    return (xdg && xdg.length > 0) ? xdg : (home + "/.cache")
  }
  readonly property string stateFilePath: cacheBase + "/omarchy/jay.github-desktop/state.json"
  readonly property string scriptPath: decodeURIComponent(
    Qt.resolvedUrl("fetch_github.py").toString().replace(/^file:\/\//, "")
  )

  property var githubState: ({})
  property bool loading: false
  property string filterMode: "all"
  property int nowEpoch: Math.floor(Date.now() / 1000)

  readonly property var calendar: (githubState && githubState.calendar) ? githubState.calendar : ({})
  readonly property var notificationsObj: (githubState && githubState.notifications) ? githubState.notifications : ({})
  readonly property int unreadCount: Number(notificationsObj.unreadCount || 0)
  readonly property int totalContributions: Number(calendar.total || 0)

  readonly property string barLabelText: {
    if (button.vertical) return ""
    if (root.unreadCount > 0) return String(root.unreadCount) + "!"
    if (calendar.total !== undefined) return String(root.totalContributions)
    return ""
  }

  readonly property real openPanelIndicatorWidth: 0

  function applyStateJson(rawText) {
    var s = String(rawText || "").trim()
    if (!s) return
    try {
      var parsed = JSON.parse(s)
      if (parsed && typeof parsed === "object") root.githubState = parsed
    } catch (e) {
      console.warn("jay.github-desktop bar widget: failed to parse state JSON:", e)
    }
  }

  function triggerFetch(force) {
    if (fetchProc.running) return
    root.loading = true
    var cmd = ["python3", root.scriptPath]
    if (force) cmd.push("--force")
    fetchProc.command = cmd
    fetchProc.running = true
  }

  function openGithubUrl(url) {
    var s = String(url || "").trim()
    if (!/^https:\/\/github\.com\/[A-Za-z0-9_.\/#-]+$/.test(s)) return
    Util.execArgv(["xdg-open", s])
    root.close()
  }

  function cycleFilter() {
    if (root.filterMode === "all") root.filterMode = "prs"
    else if (root.filterMode === "prs") root.filterMode = "issues"
    else if (root.filterMode === "issues") root.filterMode = "unread"
    else root.filterMode = "all"
  }

  function open() {
    root.nowEpoch = Math.floor(Date.now() / 1000)
    cacheReader.reload()
    root.controller.show()
    var lastSync = Number((root.githubState && root.githubState.updatedAt) || 0)
    if ((root.nowEpoch - lastSync) >= 25) root.triggerFetch(false)
  }

  Component.onCompleted: cacheReader.reload()

  FileView {
    id: cacheReader
    path: root.stateFilePath
    watchChanges: true
    onFileChanged: reload()
    onLoaded: root.applyStateJson(text())
  }

  Timer {
    id: syncTimer
    interval: 30000
    repeat: true
    running: true
    onTriggered: {
      root.nowEpoch = Math.floor(Date.now() / 1000)
      cacheReader.reload()
    }
  }

  Process {
    id: fetchProc
    stdout: StdioCollector {
      onStreamFinished: root.applyStateJson(text)
    }
    onExited: function() {
      root.loading = false
      root.nowEpoch = Math.floor(Date.now() / 1000)
    }
  }

  TextMetrics {
    id: labelMetrics
    font.family: Style.font.family
    font.pixelSize: Style.bar.iconFont
    text: root.barLabelText
  }

  implicitWidth: button.implicitWidth
  implicitHeight: button.implicitHeight

  BarIconButton {
    id: button
    anchors.fill: parent
    bar: root.bar
    text: ""
    labelText: root.barLabelText
    slotSize: (!vertical && root.barLabelText !== "")
      ? Math.max(Style.bar.iconSlot, Math.ceil(Style.bar.iconCanvas + Style.space(12) + labelMetrics.advanceWidth))
      : Style.bar.iconSlot
    active: root.unreadCount > 0
    tooltipText: ""

    onPressed: function(b) {
      if (!root.bar) return
      if (b === Qt.RightButton) root.openGithubUrl("https://github.com/notifications")
      else if (b === Qt.MiddleButton) root.triggerFetch(true)
      else root.toggle()
    }
  }

  KeyboardPanel {
    id: panel
    anchorItem: button
    owner: root
    bar: root.bar
    open: root.opened
    centerOnBar: false
    focusTarget: panel.loadedContent
    contentWidth: panel.fittedContentWidth(Math.max(424, Style.space(430)))
    contentHeight: panel.fittedContentHeight(panel.loadedContentHeight)

    content: PanelKeyCatcher {
      id: keyCatcher
      anchors.fill: parent
      implicitHeight: cardContent.implicitHeight
      onCloseRequested: root.close()
      onTabRequested: function(direction) { root.switchPanel(direction) }

      GitHubCardContent {
        id: cardContent
        anchors {
          left: parent.left
          right: parent.right
          top: parent.top
        }
        githubState: root.githubState
        loading: root.loading
        filterMode: root.filterMode
        nowEpoch: root.nowEpoch
        onRefreshRequested: root.triggerFetch(true)
        onFilterCycled: root.cycleFilter()
        onOpenUrlRequested: function(url) { root.openGithubUrl(url) }
      }
    }
  }
}
