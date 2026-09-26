"""Which context strategy makes bpy.ops.object.bake work from a script?

Creates a tiny plane + material + 64px image, then tries several ways of
invoking the bake. Reports which succeeds. Non-destructive: removes what it
creates and restores settings.
"""
import bpy
import json
import os
import sys
import traceback

sc = bpy.context.scene
res = {'context_type': type(bpy.context).__name__,
       'window': bool(bpy.context.window),
       'screen': bool(bpy.context.screen),
       'area_types': [a.type for a in bpy.context.screen.areas]
       if bpy.context.screen else None,
       'mode': bpy.context.mode}

snap = {'engine': sc.render.engine, 'bake_type': sc.cycles.bake_type,
        'direct': sc.render.bake.use_pass_direct,
        'indirect': sc.render.bake.use_pass_indirect,
        'color': sc.render.bake.use_pass_color,
        'margin': sc.render.bake.margin, 'clear': sc.render.bake.use_clear,
        'samples': sc.cycles.samples, 'device': sc.cycles.device}

made = []
try:
    # throwaway plane with a simple material
    bpy.ops.mesh.primitive_plane_add(size=1, location=(0, -50, 0))
    plane = bpy.context.active_object
    made.append(plane)
    mat = bpy.data.materials.new("PSP_CTXTEST")
    mat.use_nodes = True
    pr = next(n for n in mat.node_tree.nodes if n.type == 'BSDF_PRINCIPLED')
    pr.inputs['Base Color'].default_value = (0.8, 0.2, 0.2, 1.0)
    plane.data.materials.append(mat)

    img = bpy.data.images.new("PSP_CTX_BAKE", 64, 64)
    made.append(img)

    node = mat.node_tree.nodes.new('ShaderNodeTexImage')
    node.image = img
    node.name = "PSP_BAKE_TARGET"

    sc.render.engine = 'CYCLES'
    sc.cycles.samples = 1
    sc.cycles.bake_type = 'DIFFUSE'
    sc.render.bake.use_pass_direct = False
    sc.render.bake.use_pass_indirect = False
    sc.render.bake.use_pass_color = True
    sc.render.bake.use_clear = True

    attempts = {}

    def try_bake(label, fn):
        try:
            fn()
            # success if the image got non-uniform content? just record OK
            attempts[label] = 'OK'
        except Exception as ex:
            attempts[label] = 'FAIL: %s' % str(ex)[:120]

    ob = plane
    ob.select_set(True)
    bpy.context.view_layer.objects.active = ob

    # 1: plain call
    try_bake('plain', lambda: bpy.ops.object.bake(type='DIFFUSE'))

    # 2: temp_override
    def with_override():
        with bpy.context.temp_override(active_object=ob, selected_objects=[ob],
                                       selected_editable_objects=[ob]):
            bpy.ops.object.bake(type='DIFFUSE')
    try_bake('temp_override', with_override)

    # 3: bake() API on the image node (bpy.types.Image.bake does not exist in
    # modern Blender; the documented alternative is bake from the node via
    # ops only) - skip; instead try passing context dict
    try_bake('context_dict',
             lambda: bpy.ops.object.bake(type='DIFFUSE',
                                         override_context={'selected_objects': [ob]}))

    # 4: check what selected_editable_objects the plain context reports
    res['selected_editable'] = [o.name for o in bpy.context.selected_editable_objects]
    res['selected_objects'] = [o.name for o in bpy.context.selected_objects]
    res['active_object'] = (bpy.context.active_object.name
                            if bpy.context.active_object else None)

    res['attempts'] = attempts
except Exception:
    res['fatal'] = traceback.format_exc()[-1500:]
finally:
    for ob in made:
        try:
            bpy.data.objects.remove(ob, do_unlink=True)
        except Exception:
            pass
    for im in [i for i in bpy.data.images if i.name.startswith('PSP_CTX_BAKE')]:
        bpy.data.images.remove(im)
    m = bpy.data.materials.get('PSP_CTXTEST')
    if m:
        bpy.data.materials.remove(m)
    try:
        sc.render.engine = snap['engine']
        sc.cycles.bake_type = snap['bake_type']
        sc.render.bake.use_pass_direct = snap['direct']
        sc.render.bake.use_pass_indirect = snap['indirect']
        sc.render.bake.use_pass_color = snap['color']
        sc.render.bake.margin = snap['margin']
        sc.render.bake.use_clear = snap['clear']
        sc.cycles.samples = snap['samples']
        sc.cycles.device = snap['device']
    except Exception:
        pass

print("RESULT " + json.dumps(res, indent=1))
