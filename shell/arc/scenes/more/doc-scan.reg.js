.pragma library
// Registration hook for the doc-scan scene. The shared registry (ArcScenes.js) adds, once:
//   .import "scenes/more/doc-scan.reg.js" as MDOC      and      MDOC.register(entry, <next index>)
.import "doc-scan.js" as Scene

function register(entry, index) { return entry(index, Scene) }
