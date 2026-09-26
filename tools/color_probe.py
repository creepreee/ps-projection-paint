"""Separate two things the earlier probe conflated:

  A) the COLOUR PIPELINE  - render -> PNG -> reload. Measured with an unlit
     Emission shader, which must come back EXACTLY as the colour it was given.
     If A is wrong, nothing downstream can match Photoshop.
  B) the LIGHTING MULTIPLIER - rendered = base * light. Measured with a
     Principled under the addon's own even world. Must be 1.0 for paint to
     render at its Photoshop value.

Blender appends the frame number to render.filepath, so the earlier probe could
have read a stale file. This finds the newest matching output instead.
"""
import bpy
import glob
import json
import os
import struct

import ps_projection_paint as pp

sc = bpy.context.scene
BASE = (0.5, 0.3, 0.2)
DIR = pp._capture_dir()

state = {
    'vt': sc.view_settings.view_transform, 'look': sc.view_settings.look,
    'exposure': sc.view_settings.exposure, 'gamma': sc.view_settings.gamma,
    'engine': sc.render.engine, 'world': sc.world, 'camera': sc.camera,
    'res': (sc.render.resolution_x, sc.render.resolution_y,
            sc.render.resolution_percentage),
    'ft': sc.render.film_transparent,
    'fmt': sc.render.image_settings.file_format,
    'cm': sc.render.image_settings.color_mode,
}
made = []


def cleanup_objs():
    for ob in list(made):
        try:
            bpy.data.objects.remove(ob, do_unlink=True)
        except Exception:
            pass
    made.clear()


def build(shader, roughness=1.0):
    bpy.ops.mesh.primitive_plane_add(size=2, location=(0, 0, 0))
    plane = bpy.context.active_object
    made.append(plane)
    mat = bpy.data.materials.new("PSP_COLORPROBE")
    mat.use_nodes = True
    nt = mat.node_tree
    for n in list(nt.nodes):
        if n.type != 'OUTPUT_MATERIAL':
            nt.nodes.remove(n)
    out = next(n for n in nt.nodes if n.type == 'OUTPUT_MATERIAL')
    if shader == 'emission':
        node = nt.nodes.new('ShaderNodeEmission')
        node.inputs['Color'].default_value = (*BASE, 1.0)
        nt.links.new(node.outputs['Emission'], out.inputs['Surface'])
    else:
        pr = nt.nodes.new('ShaderNodeBsdfPrincipled')
        pr.inputs['Base Color'].default_value = (*BASE, 1.0)
        pr.inputs['Roughness'].default_value = roughness
        pr.inputs['Metallic'].default_value = 0.0
        for nm in ('Specular IOR Level', 'Specular'):
            if nm in pr.inputs:
                pr.inputs[nm].default_value = 0.0
        nt.links.new(pr.outputs['BSDF'], out.inputs['Surface'])
    plane.data.materials.append(mat)
    cd = bpy.data.cameras.new("PSP_PROBECAM")
    cam = bpy.data.objects.new("PSP_PROBECAM", cd)
    sc.collection.objects.link(cam)
    made.append(cam)
    cam.location = (0, 0, 4)
    sc.camera = cam


def newest(prefix):
    files = glob.glob(os.path.join(DIR, prefix + "*"))
    files = [f for f in files if f.lower().endswith(".png")]
    if not files:
        return None
    return max(files, key=os.path.getmtime)


def png_center_byte(path):
    """Raw byte of a few pixels, straight from the PNG (ground truth)."""
    import zlib
    with open(path, "rb") as f:
        data = f.read()
    pos = 8
    w = h = bitdepth = ctype = None
    idat = b""
    while pos < len(data):
        ln = struct.unpack(">I", data[pos:pos + 4])[0]
        typ = data[pos + 4:pos + 8]
        chunk = data[pos + 8:pos + 8 + ln]
        if typ == b'IHDR':
            w, h, bitdepth, ctype = struct.unpack(">IIBB", chunk[:10])
        elif typ == b'IDAT':
            idat += chunk
        elif typ == b'IEND':
            break
        pos += 12 + ln
    raw = zlib.decompress(idat)
    nch = {0: 1, 2: 3, 4: 2, 6: 4}.get(ctype, 3)
    stride = w * nch
    rows = []
    prev = bytearray(stride)
    p = 0
    for _ in range(h):
        ft = raw[p]
        p += 1
        line = bytearray(raw[p:p + stride])
        p += stride
        for x in range(stride):
            a = line[x - nch] if x >= nch else 0
            b = prev[x]
            c = prev[x - nch] if x >= nch else 0
            if ft == 1:
                line[x] = (line[x] + a) & 0xFF
            elif ft == 2:
                line[x] = (line[x] + b) & 0xFF
            elif ft == 3:
                line[x] = (line[x] + ((a + b) >> 1)) & 0xFF
            elif ft == 4:
                pa, pb, pc = abs(b - c), abs(a - c), abs(a + b - 2 * c)
                pr = a if (pa <= pb and pa <= pc) else (b if pb <= pc else c)
                line[x] = (line[x] + pr) & 0xFF
        rows.append(bytes(line))
        prev = line
    cy, cx = h // 2, w // 2
    off = cx * nch
    return {k: w for k in ('w',)} | {
        'w': w, 'h': h, 'channels': nch, 'bitdepth': bitdepth,
        'center_byte': [rows[cy][off + k] for k in range(min(3, nch))],
    }


def render_once(tag, shader, engine, roughness=1.0):
    cleanup_objs()
    build(shader, roughness)
    stem = "psp_ct_%s_%s" % (tag, engine)
    sc.render.filepath = os.path.join(DIR, stem)
    sc.render.engine = engine
    if engine == 'CYCLES':
        sc.cycles.samples = 32
        sc.cycles.use_denoising = True
    bpy.ops.render.render(write_still=True)
    path = newest(stem)
    out = {'file': os.path.basename(path) if path else None}
    if not path:
        return out
    img = bpy.data.images.load(path, check_existing=False)
    try:
        px = list(img.pixels[:])
        w, h = img.size
        i = ((h // 2) * w + (w // 2)) * 4
        out['loaded_linear'] = [round(px[i + k], 4) for k in range(3)]
    finally:
        bpy.data.images.remove(img)
    try:
        out['png_bytes'] = png_center_byte(path)
    except Exception as e:
        out['png_bytes'] = 'ERR %s' % e
    return out


results = {}
try:
    sc.view_settings.view_transform = 'Standard'
    sc.view_settings.look = 'None'
    sc.view_settings.exposure = 0.0
    sc.view_settings.gamma = 1.0
    sc.render.resolution_x = 32
    sc.render.resolution_y = 32
    sc.render.resolution_percentage = 100
    sc.render.film_transparent = False
    sc.render.image_settings.file_format = 'PNG'
    sc.render.image_settings.color_mode = 'RGB'
    sc.world = pp._even_world()

    for eng in ('BLENDER_EEVEE_NEXT', 'CYCLES'):
        try:
            results['A_emission_%s' % eng] = render_once('em', 'emission', eng)
        except Exception as ex:
            results['A_emission_%s' % eng] = 'ERR: %s' % ex
        try:
            results['B_principled_%s' % eng] = render_once('pr', 'principled', eng)
        except Exception as ex:
            results['B_principled_%s' % eng] = 'ERR: %s' % ex
finally:
    cleanup_objs()
    try:
        sc.world = state['world']
        sc.camera = state['camera']
        sc.render.engine = state['engine']
        (sc.render.resolution_x, sc.render.resolution_y,
         sc.render.resolution_percentage) = state['res']
        sc.render.film_transparent = state['ft']
        sc.render.image_settings.file_format = state['fmt']
        sc.render.image_settings.color_mode = state['cm']
        sc.view_settings.view_transform = state['vt']
        sc.view_settings.look = state['look']
        sc.view_settings.exposure = state['exposure']
        sc.view_settings.gamma = state['gamma']
    except Exception:
        pass

results['base_color_linear'] = list(BASE)
results['note'] = ("A_emission must equal base exactly (colour pipeline). "
                   "B_principled must equal base (lighting multiplier 1.0).")
print(json.dumps(results, indent=1))
