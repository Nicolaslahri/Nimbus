import QtQml
// test stand-in: Instantiator with Quickshell's `instances`
Instantiator {
    id: v
    property var instances: []
    onObjectAdded: (i, o) => { const a = v.instances.filter(x => x !== o); a.splice(i, 0, o); v.instances = a }
    onObjectRemoved: (i, o) => { v.instances = v.instances.filter(x => x !== o) }
}
