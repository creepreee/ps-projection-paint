"""Compare the ACTUAL stroke colour (the dominant painted colour) with what the
model renders, masked to those stroke pixels only.

Separates the two problems:
  - Photoshop wrote a different colour than intended  (file-side)
  - the lit render shifts it further                  (Blender-side)
"""
import bpy
import glob
import json
import os

import numpy as np

import ps_projection_paint as pp

sc = bpy.context.scene
res = {}


def to_srgb8(v):
    v = np.clip(v, 0.0, 1.0)
    return np.where(v <= 0.0031308, v * 12.92,
                    1.055 * np.power(v, 1 / 2.4) - 0.055)


def load(path):
    im = bpy.data.images.load(path, check_existing=False)
    try:
        w, h = im.size
        a = np.empty(w * h * 4, dtype=np.float32)
        im.pixels.foreach_get(a)
        return a.reshape(h, w, 4)
    finally:
        bpy.data.images.remove(im)


san = pp._sanitize(sc.psp_tag) if sc.psp_tag else None
paint_path = os.path.join(pp._capture_dir(), "paint_%s.png" % san) if san else ""
cam = bpy.data.objects.get(pp.PSP_CAM)
res.update({'paint': paint_path, 'psp_cam': cam.name if cam else None})
if not (cam and os.path.exists(paint_path)):
    print("RESULT " + json.dumps(res | {"error": "missing paint or camera"}))
    raise SystemExit

pa = load(paint_path)
H, W = pa.shape[0], pa.shape[1]
rgb8 = np.rint(to_srgb8(pa[:, :, :3]) * 255).astype(np.int32)
alpha = pa[:, :, 3]

# dominant coloured stroke pixel (ignoring the near-neutral skin pixels)
strong = alpha > 0.9
colored = strong & (rgb8[:, :, 0] - rgb8[:, :, 2] > 60)
cols, cnts = np.unique(rgb8[colored], axis=0, return_counts=True)
if len(cols) == 0:
    print("RESULT " + json.dumps(res | {"error": "no coloured stroke pixels"}))
    raise SystemExit
stroke = cols[int(np.argmax(cnts))]
res['dominant_stroke'] = '#%02X%02X%02X' % tuple(stroke)
res['stroke_px'] = int(cnts.max())
res['intended'] = '#FF5400'

mask = colored & (np.abs(rgb8 - stroke).max(axis=2) <= 10)
res['stroke_mask_px'] = int(mask.sum())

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
spec_saved = []


def set_specular(value):
    if value is not None:
        for mat in bpy.data.materials:
            if not mat.use_nodes:
                continue
            for n in mat.node_tree.nodes:
                if n.type != 'BSDF_PRINCIPLED':
                    continue
                for nm in ('Specular IOR Level', 'Specular'):
                    if nm in n.inputs:
                        spec_saved.append((n, nm, n.inputs[nm].default_value))
                        n.inputs[nm].default_value = value
                        break
    else:
        for n, nm, v in spec_saved:
            try:
                n.inputs[nm].default_value = v
            except Exception:
                pass
        spec_saved.clear()


def render_shot(stem):
    sc.render.resolution_x = W
    sc.render.resolution_y = H
    sc.render.resolution_percentage = 100
    sc.render.film_transparent = True
    sc.render.image_settings.file_format = 'PNG'
    sc.render.image_settings.color_mode = 'RGBA'
    sc.render.engine = 'CYCLES'
    sc.cycles.samples = 24
    sc.cycles.use_denoising = True
    sc.camera = cam
    sc.render.filepath = os.path.join(pp._capture_dir(), stem)
    bpy.ops.render.render(write_still=True)
    f = [x for x in glob.glob(os.path.join(pp._capture_dir(), stem + "*"))
         if x.lower().endswith('.png')]
    return max(f, key=os.path.getmtime) if f else None


def report(path, label):
    a = load(path)
    if (a.shape[0], a.shape[1]) != (H, W):
        return {label: "size mismatch"}
    m = mask & (a[:, :, 3] > 0.5)
    if m.sum() < 10:
        return {label: "too few stroke pixels visible (%d)" % int(m.sum())}
    rgb = a[:, :, :3][m].mean(axis=0)
    s = np.rint(to_srgb8(rgb) * 255).astype(int)
    return {label: {
        'rendered_srgb255': [int(v) for v in s],
        'painted_srgb255': [int(v) for v in stroke],
        'delta_srgb255': [int(s[k]) - int(stroke[k]) for k in range(3)],
        'px_used': int(m.sum()),
    }}


try:
    sc.world = pp._even_world()
    sc.view_settings.view_transform = 'Standard'
    sc.view_settings.look = 'None'
    sc.view_settings.exposure = 0.0
    sc.view_settings.gamma = 1.0
    res.update(report(render_shot("psp_stroke_lit"), 'on_model_lit'))
    set_specular(0.0)
    res.update(report(render_shot("psp_stroke_nospec"), 'on_model_no_specular'))
    set_specular(None)
finally:
    set_specular(None)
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

print("RESULT " + json.dumps(res, indent=1))
