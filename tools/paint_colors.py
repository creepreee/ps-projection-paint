"""What colours are ACTUALLY in the painted PNG?

If the user painted #FF5400 but the file holds a washed-out peach, the change
happened in Photoshop, not Blender. Reports the dominant 8-bit colours inside
the painted mask, and how many pixels match the intended hex.
"""
import json
import os

import bpy
import numpy as np

import ps_projection_paint as pp

sc = bpy.context.scene
res = {}


def load(path):
    im = bpy.data.images.load(path, check_existing=False)
    try:
        w, h = im.size
        a = np.empty(w * h * 4, dtype=np.float32)
        im.pixels.foreach_get(a)
        return a.reshape(h, w, 4)
    finally:
        bpy.data.images.remove(im)


def to_srgb8(v):
    v = np.clip(v, 0.0, 1.0)
    return np.where(v <= 0.0031308, v * 12.92, 1.055 * np.power(v, 1 / 2.4) - 0.055)


def srgb8(lin):
    return [int(round(c * 255)) for c in to_srgb8(np.asarray(lin, dtype=np.float64))]


def srgb_to_linear(v):
    v = v / 255.0
    return v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4


san = pp._sanitize(sc.psp_tag) if sc.psp_tag else None
paint_path = os.path.join(pp._capture_dir(), "paint_%s.png" % san) if san else ""
res['paint'] = paint_path
pa = load(paint_path)
H, W = pa.shape[0], pa.shape[1]
mask = pa[:, :, 3] > 0.9
res['paint_size'] = [W, H]
res['alpha_gt_0.9_px'] = int(mask.sum())
res['alpha_gt_0.5_px'] = int((pa[:, :, 3] > 0.5).sum())

# 8-bit rounded colours inside the painted region
rgb8 = np.rint(to_srgb8(pa[:, :, :3][mask]) * 255).astype(np.int32)
res['srgb_hist'] = {}
colors, counts = np.unique(rgb8, axis=0, return_counts=True)
order = np.argsort(-counts)[:12]
for i in order:
    c = colors[i]
    res['srgb_hist']['#%02X%02X%02X' % (c[0], c[1], c[2])] = int(counts[i])

# how many match the intended #FF5400 (linear: 1.0, 0.0910, 0.0)
target = np.array([255, 84, 0], dtype=np.float64)
d = np.abs(rgb8 - target).max(axis=1)
for tol in (2, 5, 10, 20, 40, 80):
    res['match_FF5400_tol_%d' % tol] = int((d <= tol).sum())

# and the mean in 8-bit, plus the min/max spread, for the whole painted area
vals = pa[:, :, :3][mask]
res['painted_mean_srgb255'] = srgb8(vals.mean(axis=0))
res['painted_min_srgb255'] = srgb8(np.percentile(vals, 2, axis=0))
res['painted_max_srgb255'] = srgb8(np.percentile(vals, 98, axis=0))

# strongest-saturation pixels (the most orange thing in the file)
sat = vals[:, 0] - vals[:, 2]
idx = np.argsort(-sat)[:max(1, len(vals) // 100)]
res['most_orange_mean_srgb255'] = srgb8(vals[idx].mean(axis=0))
res['most_orange_extreme_srgb255'] = srgb8(vals[np.argmax(sat)])

print("RESULT " + json.dumps(res, indent=1))
