"""Run psp.bake_gltf with full error capture.

Cleans up the previous failed attempt first (the orphaned, empty
PSP_Baked_BaseColor image), forces the settings, and reports the real exception
if the bake fails instead of dying silently.
"""
import bpy
import json
import os
import sys
import traceback

sc = bpy.context.scene
p = sc.psp

# cleanup: previous failed bake left an empty unreferenced image
for old in [i for i in bpy.data.images
            if i.name.startswith("PSP_Baked_BaseColor") and i.users == 0]:
    bpy.data.images.remove(old)

p.bake_res = '8192'
p.bake_margin = 16
p.bake_drop_uvs = False       # only one UV ('target_uv') anyway
p.export_glb = True
p.glb_path = ""

ob = bpy.data.objects.get('target_mesh')
if ob is None:
    print("RESULT " + json.dumps({"error": "no target_mesh"}))
    sys.exit(0)
for o in bpy.data.objects:
    o.select_set(False)
ob.select_set(True)
bpy.context.view_layer.objects.active = ob

out = {'engine_before': sc.render.engine,
       'cycles_samples_before': sc.cycles.samples,
       'device': sc.cycles.device}

try:
    r = bpy.ops.psp.bake_gltf()
    out['op'] = str(r)
except Exception as ex:
    out['op'] = 'EXCEPTION'
    out['exception'] = str(ex)
    out['traceback'] = traceback.format_exc()[-2000:]

try:
    info = json.loads(sc.psp_audit) if sc.psp_audit else None
    out['audit'] = {'verdict': info.get('verdict'), 'warnings': info.get('warnings'),
                    'uv_layers': info.get('uv_layers')} if info else None
except Exception:
    out['audit'] = 'unreadable'

img = bpy.data.images.get('PSP_Baked_BaseColor')
out['bake_image'] = {'size': list(img.size), 'users': img.users,
                     'packed': bool(img.packed_file),
                     'has_pixels':
                         any(v != 0.0 for v in img.pixels[0:4000])
                     if img else None} if img else None

bpath = os.path.join(pp_dir() if False else '', '')
out['bake_png'] = os.path.exists(os.path.join(
    os.path.expanduser('~'), 'Documents', 'psp_decals', 'baked_basecolor.png'))

glbs = [f for f in os.listdir(os.path.join(os.path.expanduser('~'),
                                           'Documents', 'psp_decals'))
        if f.endswith('.glb')]
out['glb_files'] = {f: os.path.getmtime(os.path.join(
    os.path.expanduser('~'), 'Documents', 'psp_decals', f)) for f in glbs}

nt = ob.material_slots[0].material.node_tree
oo = next(n for n in nt.nodes if n.type == 'OUTPUT_MATERIAL')
out['surface_now'] = (oo.inputs['Surface'].links[0].from_node.type
                      if oo.inputs['Surface'].is_linked else None)
out['decal_nodes_left'] = sum(1 for n in nt.nodes
                              if n.label.startswith('PSP_DECAL'))

print("RESULT " + json.dumps(out, indent=1))
