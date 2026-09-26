"""How far off is the applied paint right now, and in which channel?

Generalised version of the stroke probe: works with whatever colours were
painted (blend strokes included). Reports the dominant painted colours and, for
each, the painted value vs the rendered value in 0-255 sRGB.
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


def to_srgb8(v):
    v = np.clip(np.asarray(v, dtype=np.float64), 0.0, 1.0)
    return np.where(v <= 0.0031308, v * 12.92, 1.055 * np.power(v, 1 / 2.4) - 0.055)


def load(path):
    im = bpy.data.images.load(path, check_existing=False)
    try:
        w, h = im.size
        a = np.empty(w * h * 4, dtype=np.float32)
        im.pixels.foreach_get(a)
        return a.reshape(h, w, 4)
    finally:
        bpy.data.images.remove(im)


path = bpy.path.abspath(p.decal_path) if p.decal_path else ""
cam = bpy.data.objects.get(pp.PSP_CAM)
res.update({
    'decal_path': path, 'tag': sc.psp_tag,
    'strength': float(p.decal_strength), 'no_specular': bool(p.no_specular),
    'view_transform': sc.view_settings.view_transform,
    'look': sc.view_settings.look, 'exposure': sc.view_settings.exposure,
    'gamma': sc.view_settings.gamma,
    'psp_cam': cam.name if cam else None,
})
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
                r = n.get('psp_role')
                roles[r] = roles.get(r, 0) + 1
res['decal_roles'] = roles
if not (cam and path and os.path.exists(path)):
    print("RESULT " + json.dumps(res | {"error": "missing camera or paint"}))
    raise SystemExit

pa = load(path)
H, W = pa.shape[0], pa.shape[1]
alpha = pa[:, :, 3]
painted = alpha > 0.5
res['paint_size'] = [W, H]
res['painted_px'] = int(painted.sum())
res['alpha_gt_099_px'] = int((alpha > 0.99).sum())
if res['painted_px'] == 0:
    print("RESULT " + json.dumps(res | {"error": "nothing painted"}))
    raise SystemExit

b8 = np.rint(to_srgb8(pa[:, :, :3]) * 255).astype(np.int32)
sel8 = b8[painted]
res['painted_mean_srgb255'] = [int(v) for v in np.rint(sel8.mean(axis=0))]
colors, counts = np.unique(sel8, axis=0, return_counts=True)
order = np.argsort(-counts)[:6]
top = [(colors[i], int(counts[i])) for i in order]
res['top_colors'] = [{'hex': '#%02X%02X%02X' % tuple(c), 'px': n} for c, n in top]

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
try:
    sc.world = pp._even_world()
    sc.view_settings.view_transform = 'Standard'
    sc.view_settings.look = 'None'
    sc.view_settings.exposure = 0.0
    sc.view_settings.gamma = 1.0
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
    sc.render.filepath = os.path.join(pp._capture_dir(), "psp_paint_delta")
    bpy.ops.render.render(write_still=True)
    files = [x for x in glob.glob(os.path.join(pp._capture_dir(), "psp_paint_delta*"))
             if x.lower().endswith('.png')]
    shot = max(files, key=os.path.getmtime) if files else None
    if shot:
        ra = load(shot)
        if (ra.shape[0], ra.shape[1]) == (H, W):
            vis = painted & (ra[:, :, 3] > 0.5)
            res['visible_px'] = int(vis.sum())
            pm = pa[:, :, :3][vis].mean(axis=0)
            rm = ra[:, :, :3][vis].mean(axis=0)
            res['overall'] = {
                'painted_srgb255': [int(v) for v in np.rint(
                    to_srgb8(pm) * 255 - 0.5)],
                'rendered_srgb255': [int(v) for v in np.rint(
                    to_srgb8(rm) * 255 - 0.5)],
            }
            res['overall']['delta_srgb255'] = [
                res['overall']['rendered_srgb255'][k]
                - res['overall']['painted_srgb255'][k] for k in range(3)]

            # per dominant colour: mask those pixels, compare
            per = []
            for c, n in top[:3]:
                m = vis & (np.abs(b8 - c).max(axis=2) <= 4)
                if m.sum() < 50:
                    continue
                pmc = pa[:, :, :3][m].mean(axis=0)
                rmc = ra[:, :, :3][m].mean(axis=0)
                pv = [int(v) for v in np.rint(to_srgb8(pmc) * 255 - 0.5)]
                rv = [int(v) for v in np.rint(to_srgb8(rmc) * 255 - 0.5)]
                per.append({'hex': '#%02X%02X%02X' % tuple(c), 'px': int(m.sum()),
                            'painted': pv, 'rendered': rv,
                            'delta': [rv[k] - pv[k] for k in range(3)]})
            res['per_dominant_colour'] = per
        else:
            res['render_size_mismatch'] = [ra.shape[1], ra.shape[0]]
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
