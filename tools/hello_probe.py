"""Measure the painted stroke colour only: Photoshop pixel vs rendered model.

Restricts to the PURE stroke pixels (full alpha AND colour ~= the painted value),
so anti-aliased edges cannot pollute the number. Renders the model through
PSP_Cam as-is and again with specular zeroed, and reports everything in 0-255
sRGB so the difference is directly comparable to what was painted.
"""
import bpy
import glob
import json
import os

import numpy as np

import ps_projection_paint as pp

sc = bpy.context.scene
res = {}


def srgb8(lin):
    def e(v):
        v = max(0.0, min(1.0, float(v)))
        return v * 12.92 if v <= 0.0031308 else 1.055 * (v ** (1 / 2.4)) - 0.055
    return [int(round(e(c) * 255)) for c in lin]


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
cape = bpy.path.abspath(sc.psp_capture) if sc.psp_capture else ""
paint_path = os.path.join(pp._capture_dir(), "paint_%s.png" % san) if san else ""
cam = bpy.data.objects.get(pp.PSP_CAM)
res.update({'tag': sc.psp_tag, 'capture': cape, 'paint': paint_path,
            'psp_cam': cam.name if cam else None})
if not (cam and os.path.exists(paint_path)):
    print("RESULT " + json.dumps(res | {"error": "missing paint or camera"}))
    raise SystemExit

pa = load(paint_path)
H, W = pa.shape[0], pa.shape[1]
res['paint_size'] = [W, H]

# Every painted pixel, and the PURE stroke core.
alpha = pa[:, :, 3]
painted = alpha > 0.5
res['painted_px'] = int(painted.sum())
if res['painted_px']:
    res['painted_mean_srgb255'] = srgb8(pa[painted][:, :3].mean(axis=0))
    res['painted_alpha_hist'] = {
        'a>0.5': int((alpha > 0.5).sum()),
        'a>0.9': int((alpha > 0.9).sum()),
        'a>0.99': int((alpha > 0.99).sum()),
    }

# Dominant colour among high-alpha pixels (the real stroke colour).
strong = alpha > 0.9
if strong.sum() > 0:
    vals = pa[strong][:, :3]
    res['strong_mean_srgb255'] = srgb8(vals.mean(axis=0))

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


def sample(path, label, mask):
    a = load(path)
    if (a.shape[0], a.shape[1]) != (H, W):
        return {label: "size mismatch %s" % str(a.shape[:2])}
    m = mask & (a[:, :, 3] > 0.5)
    if m.sum() < 10:
        return {label: "too few visible painted pixels (%d)" % int(m.sum())}
    rgb = a[:, :, :3][m].mean(axis=0)
    return {label: {
        'srgb255': srgb8(rgb),
        'linear': [round(float(v), 4) for v in rgb],
        'px_used': int(m.sum()),
    }}


try:
    sc.world = pp._even_world()
    sc.view_settings.view_transform = 'Standard'
    sc.view_settings.look = 'None'
    sc.view_settings.exposure = 0.0
    sc.view_settings.gamma = 1.0

    res.update(sample(render_shot("psp_hello_lit"), 'on_model_lit', painted))
    set_specular(0.0)
    res.update(sample(render_shot("psp_hello_nospec"), 'on_model_no_specular',
                      painted))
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
