"""Does the compositor File Output node sRGB-encode a PNG, or write raw linear?

Renders one known LINEAR colour (0.5, 0.3, 0.2) two ways and reads the raw PNG
bytes back with colorspace 'Non-Color', so the numbers ARE the file bytes / 255.

  correct 8-bit sRGB of linear 0.5 -> 188
  raw linear                      -> 128

NON-DESTRUCTIVE: only nodes created here are removed; an existing Composite link
that gets replaced is restored.
"""
import bpy
import glob
import json
import os

BASE = (0.5, 0.3, 0.2)
DIR = (os.path.join(os.path.dirname(bpy.data.filepath), "psp_decals")
       if bpy.data.filepath else os.path.expanduser("~"))
os.makedirs(DIR, exist_ok=True)

sc = bpy.context.scene
snap = {
    'cam': sc.camera, 'engine': sc.render.engine, 'use_nodes': sc.use_nodes,
    'res': (sc.render.resolution_x, sc.render.resolution_y,
            sc.render.resolution_percentage),
    'ft': sc.render.film_transparent, 'fp': sc.render.filepath,
    'fmt': sc.render.image_settings.file_format,
    'cm': sc.render.image_settings.color_mode,
    'vt': sc.view_settings.view_transform, 'look': sc.view_settings.look,
    'exposure': sc.view_settings.exposure, 'gamma': sc.view_settings.gamma,
}
made_objs = []
made_nodes = []
comp_restore = None


def raw_bytes(path):
    """Read the PNG exactly as stored: Non-Color means no sRGB decode."""
    im = bpy.data.images.load(path, check_existing=False)
    try:
        im.colorspace_settings.name = 'Non-Color'
        w, h = im.size
        px = list(im.pixels[:])
        i = ((h // 2) * w + (w // 2)) * 4
        centre = [round(px[i + k] * 255) for k in range(3)]
        samples = [px[j] * 255 for j in range(0, len(px), 4)][:4]
        return {'size': [w, h], 'centre_byte': centre,
                'first_row_bytes': [round(v) for v in samples]}
    finally:
        bpy.data.images.remove(im)


def newest(stem):
    f = [x for x in glob.glob(os.path.join(DIR, stem + "*"))
         if x.lower().endswith('.png')]
    return max(f, key=os.path.getmtime) if f else None


try:
    bpy.ops.mesh.primitive_plane_add(size=2, location=(0, 0, 0))
    plane = bpy.context.active_object
    made_objs.append(plane)
    mat = bpy.data.materials.new("PSP_ENCTEST")
    mat.use_nodes = True
    mnt = mat.node_tree
    for n in list(mnt.nodes):
        if n.type != 'OUTPUT_MATERIAL':
            mnt.nodes.remove(n)
    mout = next(n for n in mnt.nodes if n.type == 'OUTPUT_MATERIAL')
    em = mnt.nodes.new('ShaderNodeEmission')
    em.inputs['Color'].default_value = (*BASE, 1.0)
    mnt.links.new(em.outputs['Emission'], mout.inputs['Surface'])
    plane.data.materials.append(mat)

    cd = bpy.data.cameras.new("PSP_ENCCAM")
    cam = bpy.data.objects.new("PSP_ENCCAM", cd)
    sc.collection.objects.link(cam)
    made_objs.append(cam)
    cam.location = (0, 0, 4)
    cam.rotation_euler = (0, 0, 0)
    sc.camera = cam

    sc.render.resolution_x = 32
    sc.render.resolution_y = 32
    sc.render.resolution_percentage = 100
    sc.render.film_transparent = False
    sc.render.engine = 'CYCLES'
    sc.cycles.samples = 1
    sc.cycles.use_denoising = False
    sc.view_settings.view_transform = 'Standard'
    sc.view_settings.look = 'None'
    sc.view_settings.exposure = 0.0
    sc.view_settings.gamma = 1.0
    sc.use_nodes = True
    cnt = sc.node_tree

    rl = next((n for n in cnt.nodes if n.type == 'R_LAYERS'), None)
    if rl is None:
        rl = cnt.nodes.new('CompositorNodeRLayers')
        made_nodes.append(rl)

    result = {'base_linear': list(BASE), 'expected_srgb_byte_for_0.5': 188,
              'raw_linear_byte_for_0.5': 128,
              'existing_compositor_nodes': [n.type for n in cnt.nodes]}

    # A) File Output node
    sc.render.image_settings.file_format = 'PNG'
    sc.render.image_settings.color_mode = 'RGB'
    fo = cnt.nodes.new('CompositorNodeOutputFile')
    made_nodes.append(fo)
    fo.base_path = DIR
    fo.format.file_format = 'PNG'
    fo.format.color_mode = 'RGB'
    fo.file_slots.clear()
    fo.file_slots.new("psp_enc_fileout")
    cnt.links.new(rl.outputs['Image'], fo.inputs[0])
    bpy.ops.render.render(write_still=False)
    cnt.nodes.remove(fo)
    made_nodes.remove(fo)
    fa = newest("psp_enc_fileout")
    result['fileoutput'] = raw_bytes(fa) if fa else 'no file'

    # B) Composite node + write_still
    comp = next((n for n in cnt.nodes if n.type == 'COMPOSITE'), None)
    if comp is not None:
        links = comp.inputs['Image'].links
        comp_restore = (comp.name, links[0].from_socket if links else None)
    else:
        comp = cnt.nodes.new('CompositorNodeComposite')
        made_nodes.append(comp)
    cnt.links.new(rl.outputs['Image'], comp.inputs['Image'])
    sc.render.filepath = os.path.join(DIR, "psp_enc_writestill")
    bpy.ops.render.render(write_still=True)
    fb = newest("psp_enc_writestill")
    result['composite_writestill'] = raw_bytes(fb) if fb else 'no file'

    # C) sanity: what does a plain write_still WITHOUT compositor give?
    saved_nodes = sc.use_nodes
    sc.use_nodes = False
    sc.render.filepath = os.path.join(DIR, "psp_enc_plain")
    bpy.ops.render.render(write_still=True)
    sc.use_nodes = saved_nodes
    fc = newest("psp_enc_plain")
    result['plain_write_still'] = raw_bytes(fc) if fc else 'no file'

    print("RESULT " + json.dumps(result, indent=1))
finally:
    if comp_restore is not None:
        try:
            node = sc.node_tree.nodes.get(comp_restore[0])
            if node is not None:
                for l in list(node.inputs['Image'].links):
                    sc.node_tree.links.remove(l)
                if comp_restore[1] is not None:
                    sc.node_tree.links.new(comp_restore[1], node.inputs['Image'])
        except Exception:
            pass
    for n in made_nodes:
        try:
            sc.node_tree.nodes.remove(n)
        except Exception:
            pass
    for ob in made_objs:
        try:
            bpy.data.objects.remove(ob, do_unlink=True)
        except Exception:
            pass
    try:
        sc.camera = snap['cam']
        sc.render.engine = snap['engine']
        (sc.render.resolution_x, sc.render.resolution_y,
         sc.render.resolution_percentage) = snap['res']
        sc.render.film_transparent = snap['ft']
        sc.render.filepath = snap['fp']
        sc.render.image_settings.file_format = snap['fmt']
        sc.render.image_settings.color_mode = snap['cm']
        sc.view_settings.view_transform = snap['vt']
        sc.view_settings.look = snap['look']
        sc.view_settings.exposure = snap['exposure']
        sc.view_settings.gamma = snap['gamma']
        sc.use_nodes = snap['use_nodes']
    except Exception:
        pass
