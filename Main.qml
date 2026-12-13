import QtQuick
import Quickshell
import Quickshell.Io
import qs.Commons

// Background service for jay.github-desktop: polls GitHub via fetch_github.py
// and maintains the shared state.json cache for the bar widget.
Item {
  id: root

  property var shell: null
  property var manifest: null
  property string omarchyPath: ""

  readonly property string home: Quickshell.env("HOME")
  readonly property string scriptPath: {
    if (manifest && manifest.__sourceDir) return manifest.__sourceDir + "/fetch_github.py"
    return decodeURIComponent(Qt.resolvedUrl("fetch_github.py").toString().replace(/^file:\/\//, ""))
  }

  function triggerFetch(force) {
    if (fetchProc.running) return
    var cmd = ["python3", root.scriptPath]
    if (force) cmd.push("--force")
    fetchProc.command = cmd
    fetchProc.running = true
  }

  Component.onCompleted: startupDelay.start()

  Timer {
    id: startupDelay
    interval: 1200
    repeat: false
    onTriggered: root.triggerFetch(false)
  }

  // Conditional HTTP polling every 60 seconds; 304 responses do not use rate limit.
  Timer {
    id: pollTimer
    interval: 60000
    repeat: true
    running: true
    onTriggered: root.triggerFetch(false)
  }

  Process {
    id: fetchProc
  }

  ShellIpc {
    target: "jay.github-desktop"
    function refresh(): void { root.triggerFetch(true) }
  }
}
