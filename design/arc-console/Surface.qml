import QtQuick

Rectangle {
    radius: 23
    border.width: 1
    border.color: "#42516d"
    gradient: Gradient {
        GradientStop {
            position: 0
            color: "#fa111a2d"
        }
        GradientStop {
            position: 1
            color: "#fd080e1c"
        }
    }
    Rectangle {
        height: 1
        width: parent.width - parent.radius * 2
        x: parent.radius
        gradient: Gradient {
            orientation: Gradient.Horizontal
            GradientStop {
                position: 0
                color: "transparent"
            }
            GradientStop {
                position: .33
                color: "#779fbbd2"
            }
            GradientStop {
                position: 1
                color: "transparent"
            }
        }
    }
}
