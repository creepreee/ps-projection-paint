"""Explain "faded in the viewport, more blacks in Photoshop".

Photoshop is opened on the UNLIT albedo capture. The viewport shows the LIT
render. This renders the same viewport through PSP_Cam, then compares:

  - black level (low luminance percentiles) -> "faded" = blacks lifted
  - per-channel multiplier over the whole model
  - the PURE paint pixels only (alpha~1 and colour == the painted stroke), so the
    anti-aliased edges cannot pollute the colour-shift number
"""
import bpy
import glob
import json
import os

import numpy as np

import ps_projection_paint as pp

sc = bpy.context.scene
p = sc.psp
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


def to8(lin):
    def e(v):
        v = max(0.0, min(1.0, float(v)))
        return v * 12.92 if v <= 0.0031308 else 1.055 * (v ** (1 / 2.4)) - 0.055
    return [int(round(e(c) * 255)) for c in lin]


def lum(rgb):
    return 0.2126 * rgb[:, 0] + 0.7152 * rgb[:, 1] + 0.0722 * rgb[:, 2]


san = pp._sanitize(sc.psp_tag) if sc.psp_tag else None
cap_path = bpy.path.abspath(sc.psp_capture) if sc.psp_capture else ""
paint_path = os.path.join(pp._capture_dir(), "paint_%s.png" % san) if san else ""
res['capture'] = cap_path
res['paint'] = paint_path
if not (cap_path and os.path.exists(cap_path) and os.path.exists(paint_path)):
    print("RESULT " + json.dumps(res | {"error": "capture/paint missing"}))

cam = bpy.data.objects.get(pp.PSP_CAM)
snap = {
    'cam': sc.camera, 'world': sc.world, 'engine': sc.render.engine,
    'res': (sc.render.resolution_x, sc.render.resolution_y,
            sc.render.resolution_percentage),
    'ft': sc.render.film_transparent,
    'fmt': sc.render.image_settings.file_format,
    'cm': sc.render.image_settings.color_mode,
    'vt': sc.view_settings.view_transform, 'look': sc.view_settings.look,
    'exposure': sc.view_settings.exposure, 'gamma': sc.view_settings.gamma,
    'samples': sc.cycles.samples, 'denoise': sc.cycles.use_denoising,
}

shot = None
try:
    sc.world = pp._even_world()
    sc.view_settings.view_transform = 'Standard'
    sc.view_settings.look = 'None'
    sc.view_settings.exposure = 0.0
    sc.view_settings.gamma = 1.0
    sc.render.resolution_x = 640
    sc.render.resolution_y = 640
    sc.render.resolution_percentage = 100
    sc.render.film_transparent = True
    sc.render.image_settings.file_format = 'PNG'
    sc.render.image_settings.color_mode = 'RGBA'
    sc.render.engine = 'CYCLES'
    sc.cycles.samples = 24
    sc.cycles.use_denoising = True
    sc.camera = cam
    sc.render.filepath = os.path.join(pp._capture_dir(), "psp_vs_capture")
    bpy.ops.render.render(write_still=True)
    files = [f for f in glob.glob(os.path.join(pp._capture_dir(), "psp_vs_capture*"))
             if f.lower().endswith('.png')]
    shot = max(files, key=os.path.getmtime) if files else None
finally:
    try:
        sc.camera = snap['cam']
        sc.world = snap['world']
        sc.render.engine = snap['engine']
        (sc.render.resolution_x, sc.render.resolution_y,
         sc.render.resolution_percentage) = snap['res']
        sc.render.film_transparent = snap['ft']
        sc.render.image_settings.file_format = snap['fmt']
        sc.render.image_settings.color_mode = snap['cm']
        sc.view_settings.view_transform = snap['vt']
        sc.view_settings.look = snap['look']
        sc.view_settings.exposure = snap['exposure']
        sc.view_settings.gamma = snap['gamma']
        sc.cycles.samples = snap['samples']
        sc.cycles.use_denoising = snap['denoise']
    except Exception:
        pass

if not shot:
    print("RESULT " + json.dumps(res | {"error": "viewport render failed"}))

cap = load(cap_path)
ren = load(shot)
pa = load(paint_path)
res['shapes'] = {'capture': list(cap.shape[:2]), 'render': list(ren.shape[:2]),
                 'paint': list(pa.shape[:2])}

# Use the render's own resolution; downsample-independent stats only need masks
# that agree, so restrict to the render grid and resize the capture by sampling
# the same relative position.
h, w = ren.shape[0], ren.shape[1]
ch, cw = cap.shape[0], cap.shape[1]
ys = (np.linspace(0, ch - 1, h)).astype(int)
xs = (np.linspace(0, cw - 1, w)).astype(int)
capr = cap[np.ix_(ys, xs)]

sil = (ren[:, :, 3] > 0.5) & (capr[:, :, 3] > 0.5)
res['silhouette_px'] = int(sil.sum())
if res['silhouette_px'] > 100:
    rl = lum(ren[:, :, :3][sil])
    cl = lum(capr[:, :, :3][sil])
    res['lum_percentiles'] = {
        'p1': [round(float(np.percentile(cl, 1)), 4), round(float(np.percentile(rl, 1)), 4)],
        'p5': [round(float(np.percentile(cl, 5)), 4), round(float(np.percentile(rl, 5)), 4)],
        'p25': [round(float(np.percentile(cl, 25)), 4), round(float(np.percentile(rl, 25)), 4)],
        'p50': [round(float(np.percentile(cl, 50)), 4), round(float(np.percentile(rl, 50)), 4)],
        'mean': [round(float(cl.mean()), 4), round(float(rl.mean()), 4)],
    }
    res['lum_note'] = "each pair is [capture_unlit, viewport_lit]"
    cm = capr[:, :, :3][sil].mean(axis=0)
    rm = ren[:, :, :3][sil].mean(axis=0)
    res['whole_model_mean'] = {
        'capture_linear': [round(float(v), 4) for v in cm],
        'render_linear': [round(float(v), 4) for v in rm],
        'multiplier': [round(float(rm[k] / cm[k]), 4) if cm[k] > 1e-4 else None
                       for k in range(3)],
    }

# Pure paint pixels: strong alpha AND colour matching the stroke target.
target = np.array([1.0, 0.0910, 0.0], dtype=np.float32)   # ff5400 in linear
ph, pw = pa.shape[0], pa.shape[1]
pys = (np.linspace(0, ph - 1, h)).astype(int)
pxs = (np.linspace(0, pw - 1, w)).astype(int)
par = pa[np.ix_(pys, pxs)]
core = (par[:, :, 3] > 0.9) & (np.abs(par[:, :, :3] - target).max(axis=2) < 0.08)
res['pure_paint_px'] = int(core.sum())
if res['pure_paint_px'] > 20:
    pm = par[:, :, :3][core].mean(axis=0)
    rmm = ren[:, :, :3][core].mean(axis=0)
    res['pure_paint'] = {
        'painted_linear': [round(float(v), 4) for v in pm],
        'painted_srgb255': to8(pm),
        'rendered_linear': [round(float(v), 4) for v in rmm],
        'rendered_srgb255': to8(rmm),
        'multiplier': [round(float(rmm[k] / pm[k]), 4) if pm[k] > 1e-4 else None
                       for k in range(3)],
    }

print("RESULT " + json.dumps(res, indent=1))
