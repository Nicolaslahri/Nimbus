// Draws a batch of round dots (a bead is two of them: a soft light and a bright core) in the order they were put, source-over,
// the way the 2D canvas drew them one by one. The dots come in a 3 row data texture (DotField.qml fills it):
//   row 0: x hi, x lo, radius      row 1: y hi, y lo, alpha      row 2: kind, 0, 0     (all bytes; x, y in 1/32 px)
// radius byte b: r = (b / 255)^2 * 64 px.   kind: 0 white, 1 tint, 2 tint2, 3 grey, 4 soft light (alpha falls off linearly to the rim)
// Build:  qsb --qt6 -o dots.frag.qsb dots.frag
#version 440

layout(location = 0) in vec2 qt_TexCoord0;
layout(location = 0) out vec4 fragColor;

layout(std140, binding = 0) uniform buf {
    mat4 qt_Matrix;
    float qt_Opacity;
    vec2 size;          // the item, in logical px
    float count;        // dots in use
    float capacity;     // texture width
    vec4 c1;
    vec4 c2;
};
layout(binding = 1) uniform sampler2D dsrc;

void main() {
    vec2 p = qt_TexCoord0 * size;
    float px = max(fwidth(p.x), 1e-4);          // one device pixel, in logical px: the width of the soft edge
    vec4 acc = vec4(0.0);
    // textureLod, not texture: implicit-gradient sampling in a loop with a data-dependent exit makes D3D's HLSL compiler
    // try to unroll all 4096 iterations, fail (X3511) and drop the pipeline, so on Windows the dots never drew.
    for (int i = 0; i < 4096; i++) {
        if (float(i) >= count) break;
        float u = (float(i) + 0.5) / capacity;
        vec3 a = floor(textureLod(dsrc, vec2(u, 1.0 / 6.0), 0.0).rgb * 255.0 + 0.5);
        vec3 b = floor(textureLod(dsrc, vec2(u, 3.0 / 6.0), 0.0).rgb * 255.0 + 0.5);
        vec2 c = vec2(a.r * 256.0 + a.g, b.r * 256.0 + b.g) / 32.0;
        float r = a.b / 255.0; r = r * r * 64.0;
        vec2 d = p - c;
        float rr = r + px;
        if (dot(d, d) > rr * rr) continue;
        float dist = length(d);
        float al = b.b / 255.0;
        float kind = floor(textureLod(dsrc, vec2(u, 5.0 / 6.0), 0.0).r * 255.0 + 0.5);
        vec3 col = kind < 0.5 ? vec3(1.0) : kind < 1.5 ? c1.rgb : kind < 2.5 ? c2.rgb : kind < 3.5 ? vec3(0.6666667, 0.7058824, 0.7843137) : c1.rgb;
        float cov = kind > 3.5 ? clamp(1.0 - dist / max(r, 0.001), 0.0, 1.0) : clamp((r - dist) / px + 0.5, 0.0, 1.0);
        float s = al * cov;
        if (kind > 3.5) col *= cov;             // the canvas gradient fades its colour to black as it fades its alpha
        acc = vec4(col * s, s) + acc * (1.0 - s);
    }
    fragColor = acc * qt_Opacity;
}
