import QtQuick

Canvas {
    id: bg
    property bool cover: false
    property int variation: 0
    onVariationChanged: requestPaint()
    onPaint: {
        const g = getContext("2d"), w = width, h = height;
        g.reset();
        let seed = 7787 + variation;
        function rand() {
            seed = (seed * 16807) % 2147483647;
            return seed / 2147483647;
        }
        function halo(x, y, r, c) {
            let b = g.createRadialGradient(x, y, 0, x, y, r);
            b.addColorStop(0, c);
            b.addColorStop(1, "transparent");
            g.fillStyle = b;
            g.fillRect(0, 0, w, h);
        }
        if (cover) {
            g.beginPath();
            g.roundedRect(0, 0, w, h, 9, 9);
            g.clip();
        }
        g.fillStyle = cover ? "#171743" : "#030610";
        g.fillRect(0, 0, w, h);
        if (cover) {
            halo(w * .65, h * .6, w * .8, variation === 1 ? "#62ebff" : "#fa7dca");
            halo(w * .33, h * .42, w * .6, "#7247fe");
        } else {
            halo(w * .07, h * .58, w * .54, "#0d3b55");
            halo(w * .87, h * .57, w * .55, "#262053");
            halo(w * .44, h * .02, w * .53, "#0b1d33");
        }
        for (let i = 0; i < (cover ? 65 : 3200); i++) {
            let a = rand(), x = rand() * w, y = rand() * h;
            g.globalAlpha = a * a * .65;
            g.fillStyle = "#c2e4ff";
            g.fillRect(x, y, a * 1.5, a * 1.5);
            if (a > .984 && !cover)
                halo(x, y, 5, "#709ada");
        }
        g.globalAlpha = 1;
        if (cover) {
            let light = g.createLinearGradient(0, 0, 0, h * .7);
            light.addColorStop(0, "#fffdf7");
            light.addColorStop(.9, variation === 1 ? "#64adff" : "#ff91ba");
            g.fillStyle = light;
            g.beginPath();
            g.arc(w * .56, h * .45, w * .274, 0, 6.284);
            g.fill();
            for (let k = 0; k < 4; k++) {
                g.beginPath();
                g.moveTo(0, h);
                for (let x = 0; x <= w; x++)
                    g.lineTo(x, h * (.5 + k * .085 + .09 * Math.cos(x * .11 + k * 3) + .05 * Math.sin(x * .23 + k) + rand() * .035));
                g.lineTo(w, h);
                g.fillStyle = ["#8248af", "#5b34a1", "#262560", "#080f27"][k];
                g.fill();
            }
            return;
        }
        // Beaded light trails, grouped like the arcs in the orb.
        for (let side = 0; side < 2; side++) {
            g.save();
            if (side) {
                g.translate(w, h);
                g.scale(-1, -1);
            }
            for (let n = 0; n < 118; n++) {
                let f = n / 118;
                for (let x = -3; x < w * .6; x += 3 + f * 1.6) {
                    let u = x / w, y = h * (.29 + .4 * f + .22 * Math.sin(u * 8 - f * 2.6) + u * .58 + .08 * Math.cos(12 * u + f * 4));
                    let intensity = (.06 + .48 * Math.pow(Math.abs(Math.sin(6 * f + u * 8)), 8)) * (.45 + rand() * .65);
                    g.fillStyle = side ? "#a599ff" : "#57d8fe";
                    g.globalAlpha = intensity;
                    g.fillRect(x, y, 1.35, 1.35);
                }
            }
            g.restore();
        }
        g.globalAlpha = 1;
        let fade = g.createLinearGradient(0, 0, 0, h);
        fade.addColorStop(0, "rgba(0,4,15,.16)");
        fade.addColorStop(.5, "rgba(0,4,15,.05)");
        fade.addColorStop(1, "rgba(1,4,14,.83)");
        g.fillStyle = fade;
        g.fillRect(0, 0, w, h);
    }
}
