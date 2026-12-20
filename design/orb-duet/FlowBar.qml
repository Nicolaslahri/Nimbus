// Motion study. No real actions are taken.
import QtQuick
BarStates {
    detached: true
    flowing: true
    beats: conversation.concat([
        [32,"listening","Listening","Go ahead, I’m listening.",166,"#8eeaff",["Cancel"],"mic"],
        [34.5,"userspeaking","Hearing you","Open the latest cut",166,"#8eeaff",[],"send"],
        [37,"loop-scroll","Transcribing","Open the latest cut",166,"#a6cafa",[],"x"],
        [39.5,"offline","Offline","The model server is offline.",254,"#ffb88f",["Choose model","Reconnect"],"reset"],
        [43,"reconnecting","Reconnecting","Checking the model server…",166,"#b5afff",[],"x"],
        [45.5,"type","Typing","Open Coast • Final",166,"#8eeaff",[],"send"],
        [48,"applaunch","Opening project","Coast • Final",166,"#96e1ff",[],"x"],
        [50.5,"muted","Paused","Microphone paused",242,"#b9bbd0",["Resume listening"],"mic"],
        [53.5,"vault","Enable Drive?","Let Nimbus control your desktop?",254,"#ffca88",["Not now","Enable Drive"],"x"],
        [57,"countdown","Review pause","Submit the project for review?",254,"#ffca88",["Cancel","Submit now"],"pause"],
        [62,"complete","Cancelled","Nothing was submitted.",166,"#83edd0",[],"check"],
        [64.5,"ready","Nimbus","Ask Nimbus anything…",154,"#8bdfff",[],"mic"]
    ])
    endTime: 67
}
