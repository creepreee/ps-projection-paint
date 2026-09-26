"""Why does the viewport look "faded" while Photoshop (the unlit capture) has
proper blacks?

Renders the model through PSP_Cam twice at the capture's own resolution:

  A) as-is            - lit, with the materials' default specular
  B) specular zeroed  - lit, but purely diffuse

and compares both against capture.png (the UNLIT albedo Photoshop opens).
A uniform white world makes a pure-diffuse surface render at exactly its albedo,
so if B matches the capture and A is lifted, specular is the "fade".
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


def lum(rgb):
    return 0.2126 * rgb[:, 0] + 0.7152 * rgb[:, 1] + 0.0722 * rgb[:, 2]


cap_path = bpy.path.abspath(sc.psp_capture) if sc.psp_capture else ""
cam = bpy.data.objects.get(pp.PSP_CAM)
res['capture'] = cap_path
res['psp_cam'] = cam.name if cam else None
if not (cap_path and os.path.exists(cap_path) and cam):
    print("RESULT " + json.dumps(res | {"error": "missing capture or camera"}))
    raise SystemExit

cap = load(cap_path)
CH, CW = cap.shape[0], cap.shape[1]
res['capture_size'] = [CW, CH]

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
    """Zero (or restore) the specular level on every Principled in the scene."""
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
    sc.render.resolution_x = CW
    sc.render.resolution_y = CH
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


def stats(path, label):
    if not path:
        return {label: "render failed"}
    a = load(path)
    if (a.shape[0], a.shape[1]) != (CH, CW):
        return {label: "size mismatch %s" % str(a.shape[:2])}
    sil = (a[:, :, 3] > 0.5) & (cap[:, :, 3] > 0.5)
    if sil.sum() < 100:
        return {label: "not enough pixels"}
    l = lum(a[:, :, :3][sil])
    return {label: {
        'p2_black': round(float(np.percentile(l, 2)), 4),
        'p10': round(float(np.percentile(l, 10)), 4),
        'p50': round(float(np.percentile(l, 50)), 4),
        'mean': round(float(l.mean()), 4),
        'rgb_mean': [round(float(v), 4) for v in a[:, :, :3][sil].mean(axis=0)],
        'pixels': int(sil.sum()),
    }}


try:
    sc.world = pp._even_world()
    sc.view_settings.view_transform = 'Standard'
    sc.view_settings.look = 'None'
    sc.view_settings.exposure = 0.0
    sc.view_settings.gamma = 1.0

    l = lum(cap[:, :, :3][cap[:, :, 3] > 0.5])
    res['capture_unlit'] = {
        'p2_black': round(float(np.percentile(l, 2)), 4),
        'p10': round(float(np.percentile(l, 10)), 4),
        'p50': round(float(np.percentile(l, 50)), 4),
        'mean': round(float(l.mean()), 4),
        'rgb_mean': [round(float(v), 4)
                     for v in cap[:, :, :3][cap[:, :, 3] > 0.5].mean(axis=0)],
    }

    set_specular(None)   # no-op guard; ensures list starts empty
    res.update(stats(render_shot("psp_fade_lit"), 'viewport_lit_as_is'))
    set_specular(0.0)
    res.update(stats(render_shot("psp_fade_nospec"), 'viewport_lit_no_specular'))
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

res['note'] = ("capture_unlit is what Photoshop shows. If viewport_lit_as_is has a "
               "HIGHER p2_black than capture_unlit but viewport_lit_no_specular "
               "matches it, specular is the fade.")
print("RESULT " + json.dumps(res, indent=1))
