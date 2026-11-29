import QtQuick
import Quickshell

// No-op service. This plugin ships a CLI and a browser extension rather than
// a shell surface; the service exists so Omarchy can discover, install and
// remove the plugin through the normal plugin lifecycle. It runs nothing.
Item {
  id: root

  // omarchy-shell injects this into services. Unused here; declared so the
  // loader has somewhere to put it.
  property var shell: null
}
