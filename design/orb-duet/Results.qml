// Render the real shared result faces with illustrative data, no services.
import QtQuick
import "../../shell/arc" as Arc
Rectangle {
    id: sheet
    width: 1160
    height: 920
    color: "#060b14"
    property bool capture: false
    property real seconds: 0
    function frame(t) {
        seconds = t
        for (let i = 0; i < demo.count; ++i) {
            const d = demo.itemAt(i)
            d.phase = t * (d.media ? 2.1 : 1)
            if (d.kind === "timer") d.now = d.dataIn.ends - 1095 + t
            if (d.kind === "job") d.payload = Object.assign({},samples[i],{percent: 43+Math.floor(t*4)})
        }
    }
    property var samples: [
        {type:"media", title:"Afterglow", artist:"Nova", playing:true, pos:78, len:214},
        {type:"calc", expr:"123456 × 9876", result:"1,219,251,456"},
        {type:"convert", from:"1,000,000 USD", to:"84,200,000.00 INR"},
        {type:"convert", from:"20 mi", to:"32.19 km"},
        {type:"timer", label:"Deep work", ends:Date.now()/1000+1095,total:1500},
        {type:"weather",temp:23,cond:"Partly cloudy"},
        {type:"info",icon:"schedule",title:"9:41 AM",text:"Sun, 20 Dec"},
        {type:"info",icon:"calendar_today",title:"Sunday",text:"20 Dec 2026"},
        {type:"system",rows:[{label:"CPU",pct:34}]},
        {type:"job",state:"running",stage:"Rendering",percent:43},
        {type:"notes",icon:"calendar_month",items:["Review","Export"]},
        {type:"notes",title:"8 unread",icon:"mail",items:[]}
    ]
    Text {
        x: 62; y: 40; text: "N I M B U S    /    O R B"
        font.pixelSize: 15; font.weight: Font.DemiBold; color: "#83e4fa"
    }
    Text {
        x: 60; y: 76; text: "Everyday results"
        font.pixelSize: 34; font.weight: Font.Medium; color: "#edf4ff"
    }
    Text {
        anchors.right: parent.right; anchors.rightMargin: 62; y: 96
        text:"SAMPLE DATA"; font.letterSpacing: 2; font.pixelSize: 12; color:"#95abc8"
    }
    Rectangle {x:62; y:145; height:1; width:parent.width-124; color:"#26364b"}
    Grid {
        x:60; y:168; columns:4; columnSpacing:48; rowSpacing:18
        Repeater {
            id: demo
            model: sheet.samples
            delegate: Arc.ResultDial {
                required property var modelData
                interactive: true
                reduced: sheet.capture
                payload: modelData
                width: 224; height: width
            }
        }
    }
}
