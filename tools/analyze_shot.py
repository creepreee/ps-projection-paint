"""Analyze a viewport screenshot: quantify face-vs-neck colour mismatch.

Turns a screenshot into measurable numbers (per-row colour profile + the
sharpest colour discontinuity) so the seam can be located without eyeballing.
"""
import json
import sys

try:
    import numpy as np
except ImportError:
    print(json.dumps({"error": "numpy_missing"}))
    sys.exit(1)

try:
    from PIL import Image
except ImportError:
    print(json.dumps({"error": "pillow_missing"}))
    sys.exit(1)

path = sys.argv[1] if len(sys.argv) > 1 else r"C:\Users\ubaid_i2c\Documents\psp_shot.png"
img = Image.open(path).convert("RGBA")
a = np.asarray(img).astype(np.float32)
H, W, _ = a.shape

alpha = a[:, :, 3]
opaque = alpha > 16
rows_opaque = opaque.sum(axis=1)
cols_opaque = opaque.sum(axis=0)

# bounding box of the model
ys = np.where(rows_opaque > 2)[0]
xs = np.where(cols_opaque > 2)[0]
if len(ys) == 0:
    print(json.dumps({"error": "no_opaque_pixels", "size": [W, H]}))
    sys.exit(0)
y0, y1 = int(ys[0]), int(ys[-1])
x0, x1 = int(xs[0]), int(xs[-1])
print(json.dumps({
    "size": [W, H],
    "bbox": {"x0": x0, "x1": x1, "y0": y0, "y1": y1},
    "opaque_frac": round(float(opaque.mean()), 4),
}))

# per-row mean colour over opaque pixels (top -> bottom)
profile = []
for y in range(y0, y1 + 1):
    m = opaque[y]
    if m.sum() < 3:
        continue
    c = a[y][m][:, :3].mean(axis=0)
    profile.append((y, [round(float(v), 1) for v in c]))

# row-to-row colour jump = where the shading/colour changes abruptly
jumps = []
for i in range(1, len(profile)):
    y_prev, c_prev = profile[i - 1]
    y, c = profile[i]
    d = sum(abs(c[k] - c_prev[k]) for k in range(3)) / 3.0
    jumps.append((round(d, 2), y_prev, y))
jumps.sort(reverse=True)
print(json.dumps({"top_row_jumps": jumps[:12]}))

# coarse vertical bands (quadrant-ish) for a quick colour read
bands = {}
n = 6
for b in range(n):
    lo = y0 + (y1 - y0) * b // n
    hi = y0 + (y1 - y0) * (b + 1) // n
    sel = opaque[lo:hi]
    if sel.sum() < 5:
        continue
    block = a[lo:hi][sel][:, :3]
    bands[f"band{b}_y{lo}-{hi}"] = [round(float(v), 1) for v in block.mean(axis=0)]
print(json.dumps({"vertical_bands": bands}, indent=2))
