"""Measure Photoshop -> Blender colour fidelity on the LIVE applied decal.

Reads the painted PNG (ground truth = what the user painted in Photoshop),
renders the model through the same PSP_Cam the decal projects from, and compares
the painted pixels with the rendered pixels at the same screen positions.

Reports the per-channel multiplier (rendered / painted) and the view transform,
so "slightly dark" can be attributed to lighting vs colour management instead of
guessed at.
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


def srgb_encode(v):
    v = max(0.0, min(1.0, float(v)))
    return v * 12.92 if v <= 0.0031308 else 1.055 * (v ** (1 / 2.4)) - 0.055


def to8(lin):
    return [int(round(srgb_encode(c) * 255)) for c in lin]


def load_pixels(path):
    im = bpy.data.images.load(path, check_existing=False)
    try:
        w, h = im.size
        a = np.empty(w * h * 4, dtype=np.float32)
        im.pixels.foreach_get(a)
        return a.reshape(h, w, 4)
    finally:
        bpy.data.images.remove(im)


san = pp._sanitize(sc.psp_tag) if sc.psp_tag else None
res['tag'] = sc.psp_tag
res['sanitized'] = san
res['view_transform'] = sc.view_settings.view_transform
res['look'] = sc.view_settings.look
res['exposure'] = sc.view_settings.exposure
res['gamma'] = sc.view_settings.gamma
res['engine'] = sc.render.engine
res['flat_capture'] = bool(p.flat_capture)
res['force_standard_view'] = bool(p.force_standard_view)
res['strength'] = float(p.decal_strength)
res['world'] = sc.world.name if sc.world else None

roles = {}
for ob in bpy.data.objects:
    if ob.type != 'MESH':
        continue
    for slot in ob.material_slots:
        mat = slot.material
        if not mat or not mat.use_nodes:
            continue
        for n in mat.node_tree.nodes:
            if n.label.startswith(pp.PSP_TAG):
                r = n.get("psp_role")
                roles[r] = roles.get(r, 0) + 1
res['decal_roles'] = roles

if not san:
    print("RESULT " + json.dumps(res | {"error": "no capture tag"}))
    raise SystemExit

paint_path = os.path.join(pp._capture_dir(), "paint_%s.png" % san)
res['paint_path'] = paint_path
if not os.path.exists(paint_path):
    print("RESULT " + json.dumps(res | {"error": "paint file missing"}))
    raise SystemExit

pa = load_pixels(paint_path)
H, W = pa.shape[0], pa.shape[1]
mask = pa[:, :, 3] > 0.5
res['painted_px'] = int(mask.sum())
if res['painted_px'] == 0:
    print("RESULT " + json.dumps(res | {"error": "no painted (alpha>0) pixels"}))
    raise SystemExit

painted_lin = pa[mask][:, :3].mean(axis=0)
res['painted_linear'] = [round(float(v), 5) for v in painted_lin]
res['painted_srgb255'] = to8(painted_lin)

# --- render the model through the capture camera ---------------------------
cam = bpy.data.objects.get(pp.PSP_CAM)
res['psp_cam'] = cam.name if cam else None
if cam is None:
    print("RESULT " + json.dumps(res | {"error": "PSP_Cam missing"}))
    raise SystemExit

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
    files = [f for f in glob.glob(os.path.join(pp._capture_dir(), stem + "*"))
             if f.lower().endswith(".png")]
    return max(files, key=os.path.getmtime) if files else None


def compare(path, label):
    ra = load_pixels(path)
    h, w = ra.shape[0], ra.shape[1]
    if (h, w) != (H, W):
        return {label: "size mismatch %s vs %s" % ((w, h), (W, H))}
    m = mask & (ra[:, :, 3] > 0.5)
    if m.sum() < 10:
        return {label: "not enough visible painted pixels"}
    r = ra[m][:, :3].mean(axis=0)
    ratio = [float(r[k] / painted_lin[k]) if painted_lin[k] > 1e-5 else None
             for k in range(3)]
    return {
        label: {
            'rendered_linear': [round(float(v), 5) for v in r],
            'rendered_srgb255': to8(r),
            'visibility': round(float(m.sum()) / max(1, int(mask.sum())), 4),
            'multiplier': [None if x is None else round(x, 4) for x in ratio],
        }
    }


try:
    res['even_world'] = pp._even_world().name
    sc.world = pp._even_world()
    # 1) exactly what the user is looking at right now
    path = render_shot("psp_apply_probe_current")
    if path:
        res.update(compare(path, 'as_current_view_transform'))
    # 2) the same render forced to Standard, to isolate colour management
    sc.view_settings.view_transform = 'Standard'
    sc.view_settings.look = 'None'
    sc.view_settings.exposure = 0.0
    sc.view_settings.gamma = 1.0
    path = render_shot("psp_apply_probe_standard")
    if path:
        res.update(compare(path, 'with_standard_view_transform'))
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

print("RESULT " + json.dumps(res, indent=1))
