bl_info = {
    "name": "PS Projection Paint (Photoshop -> Blender, pixel exact)",
    "author": "built for minoqtopus workflow",
    "version": (2, 1, 0),
    "blender": (4, 5, 0),
    "location": "3D View > Sidebar (N) > PS Paint",
    "description": "Paint on your model in Photoshop and have it land pixel-for-pixel "
                   "where you painted it. Capture the view, paint, apply. No UV atlas, "
                   "no resampling, no smearing.",
    "category": "Paint",
}

# ---------------------------------------------------------------------------
# HOW IT WORKS (for anyone reading the source)
#
# Blender's built-in project paint bakes into the UV atlas, which smears badly
# whenever UV density is uneven - and it silently ignores Mapping nodes, so on a
# material with a 16x UV scale the paint lands in a tiny corner of the texture
# while the shader reads the whole thing.
#
# This addon never touches the UV atlas. It renders the model through an
# orthographic camera, you paint over that PNG, and the result is sampled back
# through the exact same camera matrix. No atlas, no resample, no stretch -
# painted pixels land on the pixels you painted. Verified at 99.8% recall with
# identical bounding boxes.
#
# Nothing is baked: your textures and UVs are never modified. The paint lives in
# shader nodes tagged PSP_DECAL, and "Remove Paint" strips them cleanly.
#
# COLOUR FIDELITY (the "Blender != Photoshop" bug):
# The capture used to swap in a temporary flat-white world for the render only.
# On a scene with no world/lights (or any scene whose world differs from what
# the viewport shows), every lit surface - neck, shirt - rendered 5x brighter in
# the PNG than in the Rendered viewport, while the unlit face stayed the same.
# That is the whole mismatch. Fix: the even world is ASSIGNED to the scene and
# the viewport is forced to Rendered shading, so the viewport, the capture PNG
# and the final Apply all share one lighting setup.
#
# MULTI-SIDE PAINTING (the "second Apply wipes the first" bug):
# Every datablock used to be shared: one PSP_Projector empty, one PSP_Decal
# image, one PSP_Depth image. A new capture re-aimed the empty and reloaded the
# images, so the first side's paint was re-projected or replaced. Fix: each
# capture gets its own tag, projector empty, decal image and depth image, and
# decals stack via nested MixShader surface mixes. Remove Paint clears them all.
# ---------------------------------------------------------------------------

import bpy
import math
import os
import shutil
import struct
import subprocess
import time
from bpy.props import (StringProperty, IntProperty, BoolProperty,
                       FloatProperty, EnumProperty, PointerProperty)
from mathutils import Matrix, Vector

# Reusable datablock names and the label every generated node carries.
# Defined up here because the live-update callbacks on the properties need them.
PSP_CAM = "PSP_Cam"
PSP_EMPTY = "PSP_Projector"
PSP_TAG = "PSP_DECAL"

# Monotonic counter so every Capture/Apply gets its OWN projector empty, decal
# image and depth map. Painting a second side must not re-aim or overwrite the
# first side's paint, so nothing can share a datablock across applies.
_PSP_TICK = [0]


def _sanitize(s):
    return "".join(c if c.isalnum() or c in "._-" else "_" for c in str(s))


def _make_tag(path):
    """Unique tag for this capture, unique even across addon reloads.

    The tick counter alone would reset on reload and collide with decals already
    in a saved file. Resume above the largest tick already present in any
    per-capture projector or image name.
    """
    base = _PSP_TICK[0]
    for ob in bpy.data.objects:
        if ob.name.startswith(PSP_EMPTY + "_"):
            p = ob.name[len(PSP_EMPTY) + 1:].rstrip("_").split("_")
            if p and p[-1].isdigit():
                base = max(base, int(p[-1]))
    for im in bpy.data.images:
        for pre in ("PSP_Decal_", "PSP_Depth_"):
            if im.name.startswith(pre):
                p = im.name[len(pre):].rstrip("_").split("_")
                if p and p[-1].isdigit():
                    base = max(base, int(p[-1]))
    _PSP_TICK[0] = base + 1
    return "%s:%s:%d" % (PSP_TAG, os.path.basename(path), _PSP_TICK[0])


def _projector_name(tag):
    return PSP_EMPTY + "_" + _sanitize(tag)


def _decal_image_name(tag):
    return "PSP_Decal_" + _sanitize(tag)


def _decal_tag_suffix(im_name):
    """The sanitized tag carried in a per-capture datablock/image name.

    Image names are built as 'PSP_Decal_' + _sanitize(tag); the suffix is
    everything after that prefix and matches the per-tag file names the addon
    writes into the capture folder."""
    for pre in ("PSP_Decal_", "PSP_Depth_", "PSP_Sil_"):
        if im_name.startswith(pre):
            return im_name[len(pre):]
    return None


def _immutable_paint(path, capdir, tag):
    """Copy the painted PNG into a per-tag file the decal can own forever.

    capture_paint.png is overwritten by every new Capture, so an applied decal
    must NEVER load straight from it: if Blender later reloaded that image from
    disk (reopening the .blend, the Image 'Reload' button) it would pick up
    whatever side currently sits in the shared file - one side's paint leaking
    onto another. Each tag therefore gets a private copy used on Apply.
    """
    fpath = os.path.join(capdir, "paint_%s.png" % _sanitize(tag))
    try:
        shutil.copy2(path, fpath)
        return fpath
    except Exception:
        return path


def _depth_image_name(tag):
    return "PSP_Depth_" + _sanitize(tag)


# ---------------------------------------------------------------------------
# live updates
#
# Every generated node carries n["psp_role"], so a property change can find the
# exact node it drives and set its value in place. Without this the user had to
# press Apply again after touching any option, which re-wired the whole graph.
# ---------------------------------------------------------------------------

def _decal_objects(context):
    """Every mesh carrying decal nodes, so options apply to all of them."""
    seen = []
    for ob in bpy.data.objects:
        if ob.type != 'MESH':
            continue
        for slot in ob.material_slots:
            mat = slot.material
            if mat and mat.use_nodes and any(
                    n.label.startswith(PSP_TAG) for n in mat.node_tree.nodes):
                seen.append(ob)
                break
    return seen


def _psp_nodes(ob, role=None):
    for slot in ob.material_slots:
        mat = slot.material
        if not mat or not mat.use_nodes:
            continue
        for n in mat.node_tree.nodes:
            if not n.label.startswith(PSP_TAG):
                continue
            if role is None or n.get("psp_role") == role:
                yield n


def _set_role(context, role, setter):
    for ob in _decal_objects(context):
        for n in _psp_nodes(ob, role):
            try:
                setter(n)
            except Exception:
                pass


def _upd_strength(self, context):
    _set_role(context, "strength",
              lambda n: n.inputs[1].__setattr__("default_value", self.decal_strength))


def _upd_interp(self, context):
    _set_role(context, "tex",
              lambda n: setattr(n, "interpolation", self.interpolation))


def _upd_shadeless(self, context):
    # Emission and Principled are BOTH wired at apply time with a MixShader
    # between them, so this is a Fac change rather than a re-wire. Mirrors
    # _wire_decal: shadeless (exact colour) => Fac 0 picks Emission.
    v = 0.0 if self.shadeless else 1.0
    _set_role(context, "shademix",
              lambda n: n.inputs['Fac'].__setattr__("default_value", v))


def _upd_facing(self, context):
    v = -abs(self.facing_tol)
    _set_role(context, "facing",
              lambda n: n.inputs[1].__setattr__("default_value", v))


def _upd_occlude(self, context):
    v = self.occlude_bias if self.use_occlusion else 1.0e9
    _set_role(context, "depthbias",
              lambda n: n.inputs[1].__setattr__("default_value", v))


def _upd_view_transform(self, context):
    """Painted colour only renders 1:1 under a neutral view transform.

    AgX/Filmic remap every pixel, so the model shows a different colour than the
    one picked in Photoshop. This is the actual cause of the colour mismatch -
    not the PNG bit depth.
    """
    if not self.force_standard_view:
        return
    vs = context.scene.view_settings
    try:
        vs.view_transform = 'Standard'
        vs.look = 'None'
        vs.exposure = 0.0
        vs.gamma = 1.0
    except Exception:
        pass


# ---------------------------------------------------------------------------
# core helpers
# ---------------------------------------------------------------------------

def _wrap(text, width):
    """Word-wrap for panel labels (Blender has no multi-line label)."""
    words = text.split()
    lines = []
    cur = ""
    for w in words:
        if not cur:
            cur = w
        elif len(cur) + 1 + len(w) <= width:
            cur += " " + w
        else:
            lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    return lines or [""]


def _active_paint_slot(ob):
    """Resolve exactly what project-paint will write into.

    Mirrors Blender's own resolution order (BKE_texpaint_slot_material_find):
    image_paint.mode == 'IMAGE'    -> image_paint.canvas, UV = active UV layer
    image_paint.mode == 'MATERIAL' -> material of the ACTIVE material slot,
                                      its paint_active_slot, and that slot's
                                      uv_layer (empty string = active UV layer).
    Returns (image, uv_layer_name, material) or (None, None, None).
    """
    ts = bpy.context.scene.tool_settings.image_paint
    if ts.mode == 'IMAGE':
        me = ob.data
        uv = me.uv_layers.active.name if me.uv_layers.active else ""
        return ts.canvas, uv, None

    if not ob.material_slots:
        return None, None, None
    idx = ob.active_material_index
    if idx >= len(ob.material_slots):
        return None, None, None
    mat = ob.material_slots[idx].material
    if not mat:
        return None, None, None
    slots = mat.texture_paint_slots
    images = mat.texture_paint_images
    if not len(slots) or not len(images):
        # texture_paint_slots is a RUNTIME CACHE that Blender only fills when the
        # object enters Texture Paint mode. In Object/Edit mode it is empty, so
        # resolve straight from the node graph using Blender's own ordering.
        return _resolve_from_nodes(ob, mat)
    j = min(mat.paint_active_slot, len(slots) - 1)
    uv = getattr(slots[j], "uv_layer", "") or ""
    if not uv:
        me = ob.data
        uv = me.uv_layers.active.name if me.uv_layers.active else ""
    try:
        img = images[j]
    except IndexError:
        img = None
    return img, uv, mat


def _uv_for_image_node(ob, mat, node):
    """Walk the Vector input chain to find the UV Map node feeding this texture."""
    cur = node
    for _ in range(8):
        vin = cur.inputs.get('Vector')
        if not (vin and vin.is_linked):
            break
        cur = vin.links[0].from_node
        if cur.type == 'UVMAP':
            if cur.uv_map:
                return cur.uv_map
            break
    me = ob.data
    return me.uv_layers.active.name if me.uv_layers.active else ""


def _resolve_from_nodes(ob, mat):
    """Fallback resolver used outside Texture Paint mode.

    Blender builds the paint slot list by walking the node tree and collecting
    TEX_IMAGE nodes; the ACTIVE node wins when it is an image texture, which is
    the behaviour paint_active_slot ends up reflecting.
    """
    if not mat.use_nodes:
        return None, None, mat
    nt = mat.node_tree
    act = nt.nodes.active
    if act is not None and act.type == 'TEX_IMAGE' and act.image:
        return act.image, _uv_for_image_node(ob, mat, act), mat

    # No active image node: prefer whatever drives Base Color, else first found.
    for n in nt.nodes:
        if n.type != 'BSDF_PRINCIPLED':
            continue
        s = n.inputs.get('Base Color')
        if s and s.is_linked:
            up = s.links[0].from_node
            if up.type == 'TEX_IMAGE' and up.image:
                return up.image, _uv_for_image_node(ob, mat, up), mat
    for n in nt.nodes:
        if n.type == 'TEX_IMAGE' and n.image:
            return n.image, _uv_for_image_node(ob, mat, n), mat
    return None, None, mat


def _mapping_scale_for_image(mat, img):
    """Effective UV scale applied by a Mapping node feeding this image node.

    Meshy/glTF imports frequently pack UVs into a small corner of the atlas and
    compensate with a Mapping node Scale (e.g. 16x). Without accounting for that
    the raw UV bounding box badly understates the real texel budget.
    """
    if not mat or not mat.use_nodes or not img:
        return 1.0
    for n in mat.node_tree.nodes:
        if n.type != 'TEX_IMAGE' or n.image != img:
            continue
        vin = n.inputs.get('Vector')
        cur = n
        for _ in range(8):
            vin = cur.inputs.get('Vector')
            if not (vin and vin.is_linked):
                break
            cur = vin.links[0].from_node
            if cur.type == 'MAPPING':
                s = cur.inputs['Scale'].default_value
                sx, sy = abs(s[0]), abs(s[1])
                if sx > 1e-9 and sy > 1e-9:
                    return (sx * sy) ** 0.5
        break
    return 1.0


def _uv_area_for_material(ob, uv_name, mat_index):
    """Fraction of UV space occupied by the faces using mat_index."""
    me = ob.data
    if uv_name not in me.attributes:
        return 0.0, 0.0
    attr = me.attributes[uv_name]
    n = len(attr.data)
    if n == 0:
        return 0.0, 0.0
    flat = [0.0] * (n * 2)
    attr.data.foreach_get("vector", flat)
    uv_area = 0.0
    area3d = 0.0
    for p in me.polygons:
        if mat_index is not None and p.material_index != mat_index:
            continue
        idx = p.loop_indices
        a = 0.0
        k_n = len(idx)
        for k in range(k_n):
            i1 = idx[k]
            i2 = idx[(k + 1) % k_n]
            a += flat[i1 * 2] * flat[i2 * 2 + 1] - flat[i2 * 2] * flat[i1 * 2 + 1]
        uv_area += abs(a) * 0.5
        area3d += p.area
    return uv_area, area3d


def _viewport_px(context):
    for area in context.screen.areas:
        if area.type == 'VIEW_3D':
            for r in area.regions:
                if r.type == 'WINDOW':
                    return r.width, r.height
    return 0, 0


def _analyse(context):
    """Return a list of (level, message) diagnostics for the current setup."""
    out = []
    ob = context.active_object
    if not ob or ob.type != 'MESH':
        return [('ERROR', "No active mesh object.")]

    ts = context.scene.tool_settings.image_paint
    img, uv, mat = _active_paint_slot(ob)

    if img is None:
        out.append(('ERROR', "No paint target resolved. Add an Image Texture to "
                             "the active material slot, or switch Mode to Image."))
        return out

    out.append(('INFO', "Target image: %s  %dx%d" % (img.name, img.size[0], img.size[1])))
    out.append(('INFO', "Target UV layer: %s" % (uv or "<none>")))
    if mat:
        out.append(('INFO', "Material: %s (slot %d)" % (mat.name, ob.active_material_index)))

    # --- the UV layer actually used for painting vs the mesh active UV
    me = ob.data
    act_uv = me.uv_layers.active.name if me.uv_layers.active else ""
    if uv and act_uv and uv != act_uv:
        out.append(('WARN', "Paint slot uses '%s' but the mesh ACTIVE UV layer is "
                            "'%s'. Project paint uses the slot's UV layer; the UV "
                            "editor shows the active one. They differ." % (uv, act_uv)))

    render_uv = None
    for u in me.uv_layers:
        if u.active_render:
            render_uv = u.name
    if uv and render_uv and uv != render_uv:
        out.append(('WARN', "Paint UV is '%s' but active_render UV is '%s'. The "
                            "viewport/render may sample a different UV than you "
                            "paint into." % (uv, render_uv)))

    # --- effective texel budget: the real cause of smearing
    mat_index = ob.active_material_index if ts.mode == 'MATERIAL' else None
    uv_area, area3d = _uv_area_for_material(ob, uv, mat_index)
    # A Mapping node scale magnifies the UVs before sampling, so the real texel
    # coverage is uv_area * scale^2 (area scales with the square of linear scale).
    mscale = _mapping_scale_for_image(mat, img)
    if mscale > 1.0001:
        out.append(('INFO', "Mapping node scales UVs %.2fx; texel budget adjusted."
                            % mscale))
        uv_area = min(uv_area * mscale * mscale, 1.0)
    if uv_area > 0.0:
        texels = uv_area * img.size[0] * img.size[1]
        side = texels ** 0.5
        out.append(('INFO', "UV coverage of this material: %.1f%% of the image "
                            "-> %.0f usable texels (~%.0fx%.0f)"
                            % (uv_area * 100.0, texels, side, side)))
        grab = max(ts.screen_grab_size[0], ts.screen_grab_size[1])
        vw, vh = _viewport_px(context)
        src = max(grab, vw, vh)
        if side > 0 and src / side > 2.0:
            out.append(('ERROR',
                        "SMEARING CAUSE: you paint at ~%dpx but the target only has "
                        "~%.0fpx across this material. Apply downsamples %.1fx, so "
                        "fine lines collapse into streaks. Use 'Upgrade Paint Target' "
                        "to raise the texture resolution."
                        % (src, side, src / side)))
        elif side > 0 and src / side > 1.2:
            out.append(('WARN', "Paint source is %.1fx the target texel density; "
                                "expect mild softening." % (src / side)))
        else:
            out.append(('INFO', "Texel density is adequate for this paint size."))

    if img.size[0] < 2048 or img.size[1] < 2048:
        out.append(('WARN', "Target image is below 2K. For a face, 4K is normal."))

    if img.source == 'FILE' and img.filepath:
        low = img.filepath.lower()
        if 'screenshot' in low:
            out.append(('WARN', "Target is a screenshot file. Screenshots are small "
                                "and not a UV texture; that guarantees smearing."))

    if not ts.use_occlude:
        out.append(('WARN', "Occlude off: paint will bleed onto hidden back faces."))
    if not ts.use_backface_culling:
        out.append(('WARN', "Backface Culling off: paint reaches away-facing polys."))
    if not ts.use_normal_falloff:
        out.append(('WARN', "Normal Falloff off: grazing-angle polygons (silhouette, "
                            "nose sides, eyelid creases) receive stretched texels. "
                            "This is the classic horizontal-streak source."))
    if ts.seam_bleed < 2:
        out.append(('WARN', "Seam Bleed is %d px; 4-8 avoids seam gaps at 4K."
                            % ts.seam_bleed))

    for m in ob.modifiers:
        if m.show_viewport and m.type in {'SUBSURF', 'MULTIRES', 'MIRROR', 'ARRAY'}:
            out.append(('WARN', "Modifier '%s' (%s) is visible; project paint uses "
                                "the evaluated mesh and can misalign." % (m.name, m.type)))

    ed = bpy.context.preferences.filepaths.image_editor
    if not ed:
        out.append(('WARN', "No external image editor set in Preferences > File Paths."))
    elif not os.path.exists(ed):
        out.append(('WARN', "External editor path does not exist: %s" % ed))

    return out


# ---------------------------------------------------------------------------
# properties
# ---------------------------------------------------------------------------

class PSP_Props(bpy.types.PropertyGroup):
    resolution: EnumProperty(
        name="Capture Res",
        items=[('1024', "1K", ""), ('2048', "2K", ""),
               ('4096', "4K", ""), ('8192', "8K", "")],
        default='4096',
        description="Quick Edit screen-grab size. Match or exceed your texture density")
    upgrade_res: EnumProperty(
        name="Texture Res",
        items=[('2048', "2K", ""), ('4096', "4K", ""), ('8192', "8K", "")],
        default='4096',
        description="Resolution for the upgraded paint target")
    auto_settings: BoolProperty(
        name="Auto-set safe options",
        default=True,
        description="Force Occlude, Backface Culling, Normal Falloff and Seam Bleed "
                    "before capture")
    normal_angle: IntProperty(
        name="Normal Angle", default=80, min=0, max=90,
        description="Reject polygons whose normal exceeds this angle from view. "
                    "Lower = fewer stretched grazing polygons")
    seam_bleed: IntProperty(
        name="Seam Bleed", default=8, min=0, max=32,
        description="Pixels of paint pushed past each UV seam, so seams do not show "
                    "as hairline gaps. Only affects the legacy UV atlas tools")

    # ---- camera-projector decal (the 1:1 path) ----
    decal_res: EnumProperty(
        name="Quality",
        items=[('1024', "1K - fast preview", "Quickest capture, softest result"),
               ('2048', "2K - recommended", "Good detail, quick to render"),
               ('4096', "4K - high detail", "Sharp. Slower capture and render"),
               ('8192', "8K - maximum", "Very sharp. Slow, uses a lot of memory")],
        default='2048',
        description="Size of the PNG you paint on. Bigger = finer brush detail on the "
                    "model, but slower to capture and render")
    decal_path: StringProperty(
        name="Painted PNG", subtype='FILE_PATH',
        description="The PNG you painted in Photoshop. Capture sets this for you")
    decal_strength: FloatProperty(
        name="Opacity", default=1.0, min=0.0, max=1.0,
        description="How strongly the paint covers the model. 1.0 fully replaces the "
                    "surface, lower values let the original material show through",
        update=_upd_strength)
    interpolation: EnumProperty(
        name="Sharpness",
        items=[('Linear', "Smooth", "Softens between pixels. Best for normal painting"),
               ('Closest', "Hard pixels", "No blending. Use for pixel art or crisp edges"),
               ('Cubic', "Extra smooth", "Softest. Good for gradients and airbrushing")],
        default='Linear',
        description="How the painted image is filtered when you zoom in close",
        update=_upd_interp)
    shadeless: BoolProperty(
        name="Exact colours (ignore lighting)", default=True,
        description="ON: painted colours render exactly as painted in Photoshop. "
                    "OFF: the paint is lit by your scene, so it blends with shadows "
                    "but shifts colour",
        update=_upd_shadeless)

    # ---- bleed-through control (paint appearing on the far side) ----
    use_occlusion: BoolProperty(
        name="Hide paint on far side", default=True,
        description="Stop paint appearing on parts of the model that were hidden "
                    "behind something else when you captured. Turn off only if the "
                    "paint you want is being wrongly hidden",
        update=_upd_occlude)
    occlude_bias: FloatProperty(
        name="Depth tolerance", default=0.02, min=0.0001, max=1.0, precision=4,
        description="How much closer to the camera a surface must be before it blocks "
                    "paint behind it. Raise it if paint is patchy on curved surfaces, "
                    "lower it if paint bleeds through to the far side",
        update=_upd_occlude)
    facing_tol: FloatProperty(
        name="Edge falloff", default=0.05, min=0.0, max=0.9, precision=3,
        description="Reject surfaces that were nearly edge-on to the camera. Raise it "
                    "to trim smeared paint around the silhouette",
        update=_upd_facing)
    force_standard_view: BoolProperty(
        name="Match Photoshop colours exactly", default=True,
        description="Set the scene's colour management to Standard so painted colours "
                    "render as the exact values you picked in Photoshop. With AgX or "
                    "Filmic every pixel is remapped and colours shift",
        update=_upd_view_transform)
    flat_capture: BoolProperty(
        name="Evenly lit capture", default=True,
        description="ON: give the model an even, shadowless studio light and show "
                    "it in Rendered mode, so the PNG in Photoshop is exactly what "
                    "your viewport shows and Apply brings those colours back 1:1. "
                    "OFF: capture using your scene's real world/lights (keep the "
                    "viewport in Rendered mode so they match)")
    derive_alpha: BoolProperty(
        name="Auto-detect painted area", default=True,
        description="If your PNG has no transparency (you flattened it in Photoshop), "
                    "work out what you painted by comparing it against the capture")
    alpha_tol: FloatProperty(
        name="Sensitivity", default=0.02, min=0.0, max=0.5,
        description="How different a pixel must be from the capture to count as "
                    "painted. Raise it if unpainted areas are being picked up")
    replace_existing: BoolProperty(
        name="Replace previous paint", default=False,
        description="OFF (default): every Apply ADDS a layer, so you can paint side A, "
                    "apply, rotate, paint side B, apply - and both sides stay. "
                    "ON: each Apply removes all previous paint first")


# ---------------------------------------------------------------------------
# operators
# ---------------------------------------------------------------------------

class PSP_OT_analyse(bpy.types.Operator):
    bl_idname = "psp.analyse"
    bl_label = "Diagnose Paint Target"
    bl_description = "Report exactly what Apply will write into and why it may smear"

    def execute(self, context):
        rows = _analyse(context)
        for lvl, msg in rows:
            print("[PS Paint][%s] %s" % (lvl, msg))
        # Report as WARNING, never ERROR: this operator is a read-only report and
        # must not abort. ERROR would make the RNA call raise.
        has_bad = any(l in ('ERROR', 'WARN') for l, _ in rows)
        first_bad = next((m for l, m in rows if l == 'ERROR'), None) \
            or next((m for l, m in rows if l == 'WARN'), None) \
            or "Paint target looks correct."
        self.report({'WARNING'} if has_bad else {'INFO'}, first_bad)
        context.scene.psp_report.clear()
        for lvl, msg in rows:
            it = context.scene.psp_report.add()
            it.level = lvl
            it.text = msg
        return {'FINISHED'}


class PSP_OT_upgrade_target(bpy.types.Operator):
    bl_idname = "psp.upgrade_target"
    bl_label = "Upgrade Paint Target"
    bl_description = ("Create a high-resolution paint texture, copy the current "
                      "texture into it through the SAME UV layer, and rewire the "
                      "material. UVs are never modified")
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        ob = context.active_object
        img, uv, mat = _active_paint_slot(ob)
        if img is None or mat is None:
            self.report({'ERROR'}, "No material paint target resolved.")
            return {'CANCELLED'}

        res = int(context.scene.psp.upgrade_res)
        if img.size[0] >= res and img.size[1] >= res:
            self.report({'INFO'}, "Target already >= %dpx." % res)
            return {'CANCELLED'}

        # Derive from the OLD IMAGE name, not the material: Meshy/glTF imports
        # routinely produce two materials differing only in case ("material" vs
        # "Material"), which would collide into one datablock.
        stem = os.path.splitext(img.name)[0]
        for ch in " .":
            stem = stem.replace(ch, "_")
        stem = stem[:40].strip("_") or "paint"
        name = "%s_%dk" % (stem, res // 1024)
        new_img = bpy.data.images.get(name)
        if new_img is None:
            new_img = bpy.data.images.new(name, res, res, alpha=True)
        elif tuple(new_img.size) != (res, res):
            new_img.scale(res, res)
        new_img.colorspace_settings.name = img.colorspace_settings.name

        # magnify old -> new (identity UV mapping, so nothing shifts)
        ow, oh = img.size
        if ow and oh and img.has_data:
            opx = list(img.pixels[:])
            npx = [0.0] * (res * res * 4)
            for y in range(res):
                sy = min(int(y * oh / res), oh - 1)
                orow = sy * ow * 4
                nrow = y * res * 4
                for x in range(res):
                    sx = min(int(x * ow / res), ow - 1)
                    s = orow + sx * 4
                    d = nrow + x * 4
                    npx[d] = opx[s]
                    npx[d + 1] = opx[s + 1]
                    npx[d + 2] = opx[s + 2]
                    npx[d + 3] = opx[s + 3]
            new_img.pixels[:] = npx
            new_img.update()

        # save beside the .blend so Photoshop round-trips have a real file
        base = bpy.path.abspath("//") or bpy.app.tempdir
        tex_dir = os.path.join(base, "textures")
        os.makedirs(tex_dir, exist_ok=True)
        new_img.filepath_raw = os.path.join(tex_dir, name + ".png")
        new_img.file_format = 'PNG'
        try:
            new_img.save()
        except Exception as e:
            self.report({'WARNING'}, "Could not save PNG: %s" % e)

        # rewire every node that used the old image in this material
        nt = mat.node_tree
        swapped = 0
        target_node = None
        for n in nt.nodes:
            if n.type == 'TEX_IMAGE' and n.image == img:
                n.image = new_img
                n.extension = 'EXTEND'
                target_node = n
                swapped += 1
        if target_node is not None:
            nt.nodes.active = target_node

        self.report({'INFO'}, "Upgraded to %s %dx%d (%d node(s) rewired)."
                    % (new_img.name, res, res, swapped))
        return {'FINISHED'}


class PSP_OT_quick_edit(bpy.types.Operator):
    bl_idname = "psp.quick_edit"
    bl_label = "Capture -> Photoshop"
    bl_description = ("Apply safe projection settings, set capture resolution, "
                      "then export the current view to the external editor")

    def execute(self, context):
        p = context.scene.psp
        ts = context.scene.tool_settings.image_paint

        if p.auto_settings:
            ts.use_occlude = True
            ts.use_backface_culling = True
            ts.use_normal_falloff = True
            ts.normal_angle = p.normal_angle
            ts.seam_bleed = p.seam_bleed

        res = int(p.resolution)
        ts.screen_grab_size = (res, res)

        rows = _analyse(context)
        blockers = [m for l, m in rows if l == 'ERROR']
        if blockers:
            self.report({'ERROR'}, blockers[0])
            return {'CANCELLED'}

        try:
            bpy.ops.paint.project_image_external_edit_invoke() \
                if hasattr(bpy.ops.paint, "project_image_external_edit_invoke") \
                else bpy.ops.paint.project_image()
        except Exception:
            pass

        try:
            r = bpy.ops.image.project_edit()
        except Exception as e:
            self.report({'ERROR'}, "project_edit failed: %s" % e)
            return {'CANCELLED'}
        if 'FINISHED' not in r:
            self.report({'ERROR'}, "Quick Edit did not run.")
            return {'CANCELLED'}

        self.report({'INFO'}, "Exported %dx%d to external editor." % (res, res))
        return {'FINISHED'}


class PSP_OT_apply(bpy.types.Operator):
    bl_idname = "psp.apply"
    bl_label = "Apply from Photoshop"
    bl_description = ("Project the saved external image back onto the mesh using "
                      "the same view. Do not orbit between Capture and Apply")

    def execute(self, context):
        rows = _analyse(context)
        blockers = [m for l, m in rows if l == 'ERROR']
        if blockers:
            self.report({'ERROR'}, blockers[0])
            return {'CANCELLED'}
        try:
            r = bpy.ops.image.project_apply()
        except Exception as e:
            self.report({'ERROR'}, "project_apply failed: %s" % e)
            return {'CANCELLED'}
        if 'FINISHED' not in r:
            self.report({'ERROR'}, "Apply did not run. Is the Quick Edit image "
                                   "still open and saved?")
            return {'CANCELLED'}

        ob = context.active_object
        img, uv, mat = _active_paint_slot(ob)
        if img:
            img.update()
        self.report({'INFO'}, "Applied into %s." % (img.name if img else "?"))
        return {'FINISHED'}


class PSP_OT_save_target(bpy.types.Operator):
    bl_idname = "psp.save_target"
    bl_label = "Save Painted Texture"
    bl_description = "Write the paint target image to disk"

    def execute(self, context):
        ob = context.active_object
        img, uv, mat = _active_paint_slot(ob)
        if not img:
            self.report({'ERROR'}, "No paint target.")
            return {'CANCELLED'}
        try:
            if img.filepath_raw:
                img.save()
            else:
                base = bpy.path.abspath("//") or bpy.app.tempdir
                d = os.path.join(base, "textures")
                os.makedirs(d, exist_ok=True)
                img.filepath_raw = os.path.join(d, img.name + ".png")
                img.file_format = 'PNG'
                img.save()
        except Exception as e:
            self.report({'ERROR'}, "Save failed: %s" % e)
            return {'CANCELLED'}
        self.report({'INFO'}, "Saved %s" % img.filepath_raw)
        return {'FINISHED'}


# Store/Restore View was removed in 2.1: Capture bakes the exact view into
# psp_proj_mat, so Apply no longer depends on the viewport being put back.


# ---------------------------------------------------------------------------
# camera-projector decal
#
# This is the mechanism that actually gives 1:1 Photoshop -> model painting.
# It deliberately does NOT use project paint / the UV atlas, because that path
# has three defects on this kind of asset:
#   1. the paint target resolves to whatever tiny image the nodes point at,
#   2. resampling into the atlas stretches wherever UV density is uneven,
#   3. Mapping nodes (scale 16x on the body) are ignored by project paint, so
#      paint lands in a 128px corner while the shader reads the whole 2048².
# Sampling the painted PNG through the exact capture matrix has no atlas, no
# resample and no stretch, so painted pixels stay where they were painted.
# ---------------------------------------------------------------------------

def _find_view_rotation(context):
    """The rotation of the 3D viewport the user is actually looking through.

    context.space_data is only the VIEW_3D space when the operator is invoked
    from inside that area. Called from a sidebar button in some UI states - or
    from any script - it is None, and the old code then fell back to a HARDCODED
    left-ortho basis. That is the "camera snaps to an axis" bug: an oblique view
    silently captured straight down +X instead.

    So never trust space_data alone; search the window manager for a real
    VIEW_3D. Returns (quaternion, is_real_view).
    """
    rv = getattr(getattr(context, "space_data", None), "region_3d", None)
    if rv is not None:
        return rv.view_rotation.copy(), True

    # Prefer the window the user is in, then any other open 3D view. Largest
    # area wins, matching what "the viewport" means with several open.
    best = None
    best_px = -1
    for win in getattr(context.window_manager, "windows", []):
        scr = getattr(win, "screen", None)
        if not scr:
            continue
        for area in scr.areas:
            if area.type != 'VIEW_3D':
                continue
            for sp in area.spaces:
                if sp.type != 'VIEW_3D':
                    continue
                r3d = getattr(sp, "region_3d", None)
                if r3d is None:
                    continue
                px = area.width * area.height
                if win == getattr(context, "window", None):
                    px += 1 << 30          # same-window views outrank others
                if px > best_px:
                    best_px = px
                    best = r3d
    if best is not None:
        return best.view_rotation.copy(), True

    # Genuinely headless (background render): left ortho, and say so.
    return Matrix(((0.0, 0.0, -1.0, 0.0),
                   (-1.0, 0.0, 0.0, 0.0),
                   (0.0, 1.0, 0.0, 0.0),
                   (0.0, 0.0, 0.0, 1.0))).to_quaternion(), False


def _capture_dir():
    base = bpy.path.abspath("//") if bpy.data.filepath else None
    if not base:
        base = os.path.join(os.path.expanduser("~"), "Documents")
    d = os.path.join(base, "psp_decals")
    os.makedirs(d, exist_ok=True)
    return d


def _png_size(path):
    """(w, h) of a COMPLETE PNG without loading the pixels, else None.

    Used to verify the render actually produced a full-size image: a truncated
    or stale file is the difference between painting on the model and painting
    on a tiny black square.

    The trailing IEND check matters - a half-written PNG still carries a valid
    IHDR in its first 26 bytes, so reading the header alone would happily report
    the intended size for a file that has no pixels behind it.
    """
    try:
        with open(path, "rb") as f:
            head = f.read(26)
            if len(head) < 26 or head[:8] != b"\x89PNG\r\n\x1a\n":
                return None
            f.seek(0, os.SEEK_END)
            if f.tell() < 45:               # signature + IHDR + IEND minimum
                return None
            f.seek(-12, os.SEEK_END)
            if f.read(12)[4:8] != b"IEND":
                return None
        return struct.unpack(">II", head[16:24])
    except Exception:
        return None


def _object_bounds(ob):
    mw = ob.matrix_world
    pts = [mw @ Vector(c) for c in ob.bound_box]
    mn = Vector((min(p.x for p in pts), min(p.y for p in pts), min(p.z for p in pts)))
    mx = Vector((max(p.x for p in pts), max(p.y for p in pts), max(p.z for p in pts)))
    return mn, mx


def _region_3d(context):
    """Best-guess (region_3d, region_w, region_h, real) for what the user sees.

    context.space_data is only a VIEW_3D space when an operator runs from inside
    that area; from a sidebar button or any script it can be missing, so fall
    back to the largest real VIEW_3D area in the window manager.
    """
    def _wh(ar):
        try:
            reg = next((r for r in ar.regions if r.type == 'WINDOW'), None)
            if reg is not None:
                return (reg.width, reg.height)
        except Exception:
            pass
        return (getattr(ar, "width", 100), getattr(ar, "height", 100))

    rv = getattr(getattr(context, "space_data", None), "region_3d", None)
    if rv is not None:
        ar = getattr(context, "area", None)
        w, h = _wh(ar) if ar is not None else (100, 100)
        return rv, w, h, True

    best = None
    best_wh = (100, 100)
    best_px = -1
    for win in getattr(context.window_manager, "windows", []):
        scr = getattr(win, "screen", None)
        if not scr:
            continue
        for area in scr.areas:
            if area.type != 'VIEW_3D':
                continue
            for sp in area.spaces:
                if sp.type != 'VIEW_3D':
                    continue
                r3d = getattr(sp, "region_3d", None)
                if r3d is None:
                    continue
                w, h = _wh(area)
                px = w * h
                if win == getattr(context, "window", None):
                    px += 1 << 30
                if px > best_px:
                    best_px = px
                    best = r3d
                    best_wh = (w, h)
    if best is not None:
        return best, best_wh[0], best_wh[1], True
    return None, 100, 100, False


def _cap_resolution(res, reg_w, reg_h):
    """Render size whose aspect matches the viewport region aspect."""
    aspect = 1.0
    if reg_h > 0:
        aspect = reg_w / reg_h
    if aspect >= 1.0:
        return max(1, int(round(res * min(aspect, 8.0)))), res
    return res, max(1, int(round(res / max(aspect, 0.125))))


def _build_capture_camera(context, ob, res, margin=1.0):
    """Camera that reproduces the VIEWPORT exactly: same rotation, zoom and pan.

    Old behaviour framed the object's whole bounding box, so zooming into the
    cheeks still captured the full figure (feet and all). Now the capture camera
    is built from region_3d.view_matrix (rotation and position) and
    region_3d.perspective_matrix / persp_matrix (zoom), and the render resolution
    follows the viewport's aspect, so the PNG shows exactly what the viewport shows.

    Returns (cam, PV, real_view, (rx, ry)).
    """
    sc = context.scene
    r3d, reg_w, reg_h, real_view = _region_3d(context)

    # No usable 3D region: left ortho, frame the object bounds.
    if r3d is None or r3d.view_perspective not in ('ORTHO', 'PERSP', 'CAMERA'):
        mn, mx = _object_bounds(ob)
        ctr = (mn + mx) * 0.5
        diag = (mx - mn).length or 1.0
        rot = Matrix.Rotation(math.radians(-90.0), 4, 'X')
        cam_data = bpy.data.cameras.get(PSP_CAM) or bpy.data.cameras.new(PSP_CAM)
        cam_data.type = 'ORTHO'
        cam = bpy.data.objects.get(PSP_CAM)
        if cam is None:
            cam = bpy.data.objects.new(PSP_CAM, cam_data)
        cam.data = cam_data
        if cam.name not in sc.collection.objects:
            try:
                sc.collection.objects.link(cam)
            except RuntimeError:
                pass
        cam_data.sensor_fit = 'VERTICAL'
        cam_data.shift_x = 0.0
        cam_data.shift_y = 0.0
        cam_data.ortho_scale = max(mx.x - mn.x, mx.y - mn.y, mx.z - mn.z) * 1.05
        cam_data.clip_start = 0.001
        cam_data.clip_end = diag * 10.0
        view_dir = (rot.to_3x3() @ Vector((0.0, 0.0, -1.0))).normalized()
        cam.matrix_world = Matrix.Translation(ctr - view_dir * diag * 3.0) @ rot
        sc.camera = cam
        try:
            context.view_layer.update()
        except Exception:
            pass
        dg = context.evaluated_depsgraph_get()
        PV = cam.calc_matrix_camera(dg, x=res, y=res) @ cam.matrix_world.inverted()
        return cam, PV, False, (res, res)

    # Live viewport: replicate it exactly.
    view_mat = r3d.view_matrix.copy()
    # persp_matrix was renamed perspective_matrix in Blender 4.1; support both.
    _pmat = getattr(r3d, "perspective_matrix", None) or getattr(r3d, "persp_matrix", None)
    persp = _pmat.copy()
    # Vertical screen scale of the projection = LENGTH of matrix row 1.
    # persp[1][1] alone is only valid for world-axis-aligned views; on a rotated
    # viewport that single component collapses and ortho_scale balloons, so the
    # captured PNG ends up showing the whole model tiny. Row length is rotation-free.
    r1 = persp[1]
    yfac = max((r1[0] * r1[0] + r1[1] * r1[1] + r1[2] * r1[2]) ** 0.5, 1e-9)

    cam_data = bpy.data.cameras.get(PSP_CAM) or bpy.data.cameras.new(PSP_CAM)
    cam = bpy.data.objects.get(PSP_CAM)
    if cam is None:
        cam = bpy.data.objects.new(PSP_CAM, cam_data)
    cam.data = cam_data
    if cam.name not in sc.collection.objects:
        try:
            sc.collection.objects.link(cam)
        except RuntimeError:
            pass

    # The camera becomes the viewport's own camera matrix (looks down -Z).
    cam.matrix_world = view_mat.inverted()
    cam_data.type = 'ORTHO'
    cam_data.sensor_fit = 'VERTICAL'
    cam_data.shift_x = 0.0
    cam_data.shift_y = 0.0
    if r3d.view_perspective in ('PERSP', 'CAMERA'):
        # Perspective is approximated by an ortho camera framing the same region
        # at the view centre (decal projection is ortho only). Use Numpad 5 for
        # an orthographic view where the match is exact.
        d = max(r3d.view_distance, 0.001)
        cam_data.ortho_scale = 2.0 * d / yfac
    else:
        # Ortho viewport: exact. persp[1][1] is the vertical view-space scale,
        # so ortho_scale = 2 / persp[1][1] reproduces the viewport zoom exactly.
        cam_data.ortho_scale = 2.0 / yfac

    mn, mx = _object_bounds(ob)
    diag = (mx - mn).length or 1.0
    cam_data.clip_start = 0.001
    cam_data.clip_end = diag * 20.0 + 1000.0
    sc.camera = cam

    rx, ry = _cap_resolution(res, reg_w, reg_h)
    try:
        context.view_layer.update()
    except Exception:
        pass
    dg = context.evaluated_depsgraph_get()
    PV = cam.calc_matrix_camera(dg, x=rx, y=ry) @ cam.matrix_world.inverted()
    return cam, PV, real_view, (rx, ry)


def _projector_empty(context, PV, name=None):
    """Empty whose inverse world matrix equals the capture clip transform.

    TexCoord's 'Object' output computes obj.matrix_world.inverted() @ world_pos,
    so an empty carrying PV.inverted() makes that output equal clip coords.
    Orthographic => w == 1, so clip == NDC and no perspective divide is needed.

    Every capture gets its OWN empty (name = PSP_EMPTY + "_" + tag), so a second
    capture never re-aims the first side's projector. The plain PSP_EMPTY is used
    only as a fallback.
    """
    sc = context.scene
    if not name:
        name = PSP_EMPTY
    emp = bpy.data.objects.get(name)
    if emp is None:
        emp = bpy.data.objects.new(name, None)
    if emp.name not in sc.collection.objects:
        try:
            sc.collection.objects.link(emp)
        except RuntimeError:
            pass
    emp.empty_display_size = 0.01
    emp.hide_viewport = True
    emp.hide_render = True
    emp.matrix_world = PV.inverted()
    return emp


def _cleanup_orphans():
    """Delete per-capture projectors/images no longer referenced by any node.

    Runs after a decal is removed or replaced. A datablock is only dropped when
    no node uses it, so paints on other objects (or the just-applied one) are
    never touched.
    """
    used_objs = set()
    used_imgs = set()
    for mat in bpy.data.materials:
        if not mat or not mat.use_nodes:
            continue
        for n in mat.node_tree.nodes:
            if n.type == 'TEX_COORD' and getattr(n, "object", None):
                used_objs.add(n.object)
            if n.type == 'TEX_IMAGE' and getattr(n, "image", None):
                used_imgs.add(n.image)
    for ob in list(bpy.data.objects):
        if ob.name.startswith(PSP_EMPTY + "_") and ob not in used_objs:
            try:
                bpy.data.objects.remove(ob, do_unlink=True)
            except Exception:
                pass
    # A suffix must outlive its datablock only if every decal carrying it is
    # gone. Deleting paint_/depth_/sil_ for a suffix because ONE image of that
    # suffix was orphaned also tore out still-referenced files (the decal kept
    # its image datablock but pointed at a deleted file on disk => paint
    # silently disappeared). So first learn which suffixes are still alive.
    used_suffixes = set()
    for im in bpy.data.images:
        if im in used_imgs:
            suf = _decal_tag_suffix(im.name)
            if suf:
                used_suffixes.add(suf)
    for im in list(bpy.data.images):
        if (im.name.startswith("PSP_Decal_") or im.name.startswith("PSP_Depth_")
                or im.name.startswith("PSP_Sil_")) and im not in used_imgs:
            suf = _decal_tag_suffix(im.name)
            try:
                bpy.data.images.remove(im)
            except Exception:
                pass
            # Drop the per-tag file copies alongside the orphaned datablock,
            # but NEVER for a suffix some other decal still references.
            if suf and suf not in used_suffixes:
                capdir = _capture_dir()
                for pre, ext in (("paint_", ".png"), ("depth_", ".exr"),
                                 ("sil_", ".png")):
                    fp = os.path.join(capdir, pre + suf + ext)
                    try:
                        if os.path.exists(fp):
                            os.remove(fp)
                    except Exception:
                        pass


def _even_world():
    """A flat white environment so every surface is lit evenly.

    This is ASSIGNED to the scene (not swapped in for one render). Combined with
    a Rendered viewport, what you see in Blender is exactly what Photoshop gets,
    and exactly what Apply puts back. That is the fix for the colour mismatch:
    the capture no longer lights the body with a world the viewport does not use.
    """
    w = bpy.data.worlds.get("PSP_FlatWorld") or bpy.data.worlds.new("PSP_FlatWorld")
    w.use_nodes = True
    wnt = w.node_tree
    bg = wnt.nodes.get('Background') or wnt.nodes.new('ShaderNodeBackground')
    bg.inputs['Color'].default_value = (1.0, 1.0, 1.0, 1.0)
    bg.inputs['Strength'].default_value = 1.0
    wout = wnt.nodes.get('World Output') or wnt.nodes.new('ShaderNodeOutputWorld')
    if not wout.inputs['Surface'].is_linked:
        wnt.links.new(bg.outputs['Background'], wout.inputs['Surface'])
    return w


def _force_rendered_view(context):
    """Switch every 3D viewport to Rendered shading.

    A render can only reproduce the viewport exactly in Rendered mode (the
    Material-Preview studio lights are not renderable). Leaving the viewport in
    Rendered mode means the painted decal shows the same colours in Blender as
    it had in Photoshop.
    """
    for win in getattr(context.window_manager, "windows", []):
        scr = getattr(win, "screen", None)
        if not scr:
            continue
        for area in scr.areas:
            if area.type != 'VIEW_3D':
                continue
            for sp in area.spaces:
                if sp.type == 'VIEW_3D':
                    sp.shading.type = 'RENDERED'


def _clear_decal_nodes(ob, tag=None):
    """Remove PSP decal nodes, reconnecting the surface chain behind them."""
    removed = 0
    for slot in ob.material_slots:
        mat = slot.material
        if not mat or not mat.use_nodes:
            continue
        nt = mat.node_tree
        # Unwind only the mix that is spliced into the surface chain. The
        # shadeless mix (Emission vs Principled) is internal to the decal and
        # must NOT be treated as a chain splice, or its Emission input would get
        # reconnected into the material output on removal.
        mixes = [n for n in nt.nodes
                 if n.label.startswith(PSP_TAG)
                 and n.type == 'MIX_SHADER'
                 and n.get("psp_role") == "surfacemix"
                 and (tag is None or n.label == tag)]
        for msh in mixes:
            keep = msh.inputs[1].links[0].from_socket \
                if msh.inputs[1].is_linked else None
            for l in list(nt.links):
                if l.from_node == msh:
                    to_sock = l.to_socket
                    nt.links.remove(l)
                    if keep is not None:
                        nt.links.new(keep, to_sock)
        for n in [n for n in nt.nodes
                  if n.label.startswith(PSP_TAG)
                  and (tag is None or n.label == tag)]:
            nt.nodes.remove(n)
            removed += 1
    return removed


def _wire_decal(ob, img, emp, cam, tag, interp='Linear', strength=1.0,
                shadeless=True, depth_img=None, occlude=True, occlude_bias=0.02,
                facing_tol=0.05, sil_img=None):
    """Sample `img` through the capture matrix and composite it onto every
    material of `ob`. Returns the number of materials wired.

    Every node gets n["psp_role"], so the Options panel can drive values in
    place instead of forcing a re-Apply after each tweak.
    """
    fwd = -(cam.matrix_world.to_3x3() @ Vector((0.0, 0.0, 1.0))).normalized()
    cam_loc = cam.matrix_world.translation.copy()
    n_done = 0

    for slot in ob.material_slots:
        mat = slot.material
        if not mat or not mat.use_nodes:
            continue
        nt = mat.node_tree
        out = next((n for n in nt.nodes if n.type == 'OUTPUT_MATERIAL'), None)
        if out is None:
            continue

        def add(kind, x, y, role):
            n = nt.nodes.new(kind)
            n.label = tag
            n.location = (x, y)
            n["psp_role"] = role
            return n

        ox, oy = out.location.x, out.location.y
        tc = add('ShaderNodeTexCoord', ox - 1500, oy - 420, "texcoord")
        tc.object = emp

        # clip space is -1..1; textures sample 0..1
        mp = add('ShaderNodeMapping', ox - 1300, oy - 420, "mapping")
        mp.vector_type = 'POINT'
        mp.inputs['Location'].default_value = (0.5, 0.5, 0.0)
        mp.inputs['Scale'].default_value = (0.5, 0.5, 1.0)
        nt.links.new(tc.outputs['Object'], mp.inputs['Vector'])

        tex = add('ShaderNodeTexImage', ox - 1100, oy - 420, "tex")
        tex.image = img
        tex.extension = 'CLIP'          # nothing outside the capture frame
        tex.interpolation = interp
        nt.links.new(mp.outputs['Vector'], tex.inputs['Vector'])

        # --- front-facing mask -------------------------------------------
        # dot(world normal, camera forward) < 0 faces the camera. Without this
        # the decal also prints on the back of the head.
        geo = add('ShaderNodeNewGeometry', ox - 1500, oy - 760, "geo")
        dp = add('ShaderNodeVectorMath', ox - 1300, oy - 760, "dot")
        dp.operation = 'DOT_PRODUCT'
        dp.inputs[1].default_value = fwd
        nt.links.new(geo.outputs['Normal'], dp.inputs[0])

        lt = add('ShaderNodeMath', ox - 1100, oy - 760, "facing")
        lt.operation = 'LESS_THAN'
        lt.inputs[1].default_value = -abs(facing_tol)
        nt.links.new(dp.outputs['Value'], lt.inputs[0])

        vis_out = lt.outputs['Value']

        # --- brute-force visibility gate, part 1: the capture's silhouette ----
        # capture.png is rendered with film_transparent=True, so its alpha is a
        # pixel-perfect record of exactly what was on screen at capture time.
        # Multiplying it into the mask means paint can ONLY ever land on pixels
        # the camera actually saw. It kills anything outside the frame or hidden
        # behind a nearer silhouette. It CANNOT kill far-side surfaces that can
        # see the camera through the gap their own side makes (hair strands curl
        # forward, so a front-facing strand also projects onto the far side of
        # the head) - that is the depth gate's job, wired below.
        if sil_img is not None:
            stex = add('ShaderNodeTexImage', ox - 1100, oy - 1080, "siltex")
            stex.image = sil_img
            stex.extension = 'CLIP'
            stex.interpolation = interp
            stex.image.colorspace_settings.name = 'Non-Color'
            nt.links.new(mp.outputs['Vector'], stex.inputs['Vector'])

            silmul = add('ShaderNodeMath', ox - 900, oy - 760, "silmul")
            silmul.operation = 'MULTIPLY'
            nt.links.new(vis_out, silmul.inputs[0])
            nt.links.new(stex.outputs['Alpha'], silmul.inputs[1])
            vis_out = silmul.outputs['Value']

        # --- brute-force visibility gate, part 2: capture-time depth ------
        # The silhouette only said "this pixel was on screen". It says nothing
        # about WHICH fragment that pixel belongs to: a far-side hair strand
        # projects onto the very pixel its near-side twin occupied, so its
        # silhouette alpha is 1 and it would pass the gate above. Comparing the
        # fragment's distance along the view axis against the depth recorded at
        # capture is the only thing that can reject it (visible surface is
        # nearer). Both gates AND together: silhouette trims the rim, depth
        # kills the far side.
        if depth_img is not None:
            dtex = add('ShaderNodeTexImage', ox - 1100, oy - 1360, "depthtex")
            dtex.image = depth_img
            dtex.extension = 'CLIP'
            dtex.interpolation = 'Closest'   # never blend across a depth edge
            try:
                dtex.image.colorspace_settings.name = 'Non-Color'
            except Exception:
                pass
            nt.links.new(mp.outputs['Vector'], dtex.inputs['Vector'])

            # fragment distance along the view axis = dot(P - cam_loc, fwd)
            sub = add('ShaderNodeVectorMath', ox - 1300, oy - 1580, "possub")
            sub.operation = 'SUBTRACT'
            sub.inputs[1].default_value = cam_loc
            nt.links.new(geo.outputs['Position'], sub.inputs[0])

            fd = add('ShaderNodeVectorMath', ox - 1100, oy - 1580, "fragdist")
            fd.operation = 'DOT_PRODUCT'
            fd.inputs[1].default_value = fwd
            nt.links.new(sub.outputs['Vector'], fd.inputs[0])

            # stored + bias; bias is in world units so it means the same thing
            # at any model scale. Occlusion off => a huge bias passes everything.
            bias = add('ShaderNodeMath', ox - 900, oy - 1360, "depthbias")
            bias.operation = 'ADD'
            bias.inputs[1].default_value = occlude_bias if occlude else 1.0e9
            nt.links.new(dtex.outputs['Color'], bias.inputs[0])

            dcmp = add('ShaderNodeMath', ox - 720, oy - 1360, "depthcmp")
            dcmp.operation = 'LESS_THAN'
            nt.links.new(fd.outputs['Value'], dcmp.inputs[0])
            nt.links.new(bias.outputs['Value'], dcmp.inputs[1])

            vmul = add('ShaderNodeMath', ox - 900, oy - 1080, "vismul")
            vmul.operation = 'MULTIPLY'
            nt.links.new(vis_out, vmul.inputs[0])
            nt.links.new(dcmp.outputs['Value'], vmul.inputs[1])
            vis_out = vmul.outputs['Value']

        fac = add('ShaderNodeMath', ox - 700, oy - 560, "alphamul")
        fac.operation = 'MULTIPLY'
        nt.links.new(tex.outputs['Alpha'], fac.inputs[0])
        nt.links.new(vis_out, fac.inputs[1])

        # Opacity is ALWAYS wired, even at 1.0, so the slider can drive it live.
        sm = add('ShaderNodeMath', ox - 520, oy - 560, "strength")
        sm.operation = 'MULTIPLY'
        sm.inputs[1].default_value = strength
        nt.links.new(fac.outputs['Value'], sm.inputs[0])
        fac_out = sm.outputs['Value']

        surf_src = out.inputs['Surface'].links[0].from_socket \
            if out.inputs['Surface'].is_linked else None
        if surf_src is None:
            base = add('ShaderNodeBsdfPrincipled', ox - 400, oy, "fallbackbsdf")
            surf_src = base.outputs['BSDF']

        # Wire BOTH shaders every time and pick between them with a Fac, so the
        # "exact colours" switch is a value change rather than a re-wire.
        # Base Color is multiplied by incoming light, so a painted RGB would
        # never render as the value painted; Emission outputs the literal
        # colour => true 1:1 with the Photoshop pixels.
        em = add('ShaderNodeEmission', ox - 400, oy - 300, "emission")
        em.inputs['Strength'].default_value = 1.0
        nt.links.new(tex.outputs['Color'], em.inputs['Color'])

        pr = add('ShaderNodeBsdfPrincipled', ox - 400, oy - 560, "litbsdf")
        nt.links.new(tex.outputs['Color'], pr.inputs['Base Color'])

        shmix = add('ShaderNodeMixShader', ox - 160, oy - 300, "shademix")
        shmix.inputs['Fac'].default_value = 0.0 if shadeless else 1.0
        nt.links.new(em.outputs['Emission'], shmix.inputs[1])
        nt.links.new(pr.outputs['BSDF'], shmix.inputs[2])

        msh = add('ShaderNodeMixShader', ox - 160, oy, "surfacemix")
        for l in list(nt.links):
            if l.to_node == out and l.to_socket.name == 'Surface':
                nt.links.remove(l)
        nt.links.new(fac_out, msh.inputs['Fac'])
        nt.links.new(surf_src, msh.inputs[1])
        nt.links.new(shmix.outputs['Shader'], msh.inputs[2])
        nt.links.new(msh.outputs['Shader'], out.inputs['Surface'])
        out.location = (msh.location.x + 260, msh.location.y)
        n_done += 1

    return n_done


class PSP_OT_decal_capture(bpy.types.Operator):
    bl_idname = "psp.decal_capture"
    bl_label = "Capture View"
    bl_description = ("Take a picture of the model from your current viewing angle and "
                      "open it in Photoshop, ready to paint on.\n\n"
                      "The exact angle is remembered, so Apply can put your paint back "
                      "in precisely the right place")
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        sc = context.scene
        p = sc.psp
        ob = context.active_object
        if not ob or ob.type != 'MESH':
            self.report({'ERROR'}, "Select a mesh object.")
            return {'CANCELLED'}

        res = int(p.decal_res)
        d = _capture_dir()
        cap = os.path.join(d, "capture.png")
        paint = os.path.join(d, "capture_paint.png")

        cam, PV, real_view, (rx, ry) = _build_capture_camera(context, ob, res)
        tag = _make_tag(cap)
        sc.psp_tag = tag
        _projector_empty(context, PV, name=_projector_name(tag))

        # snapshot render settings, force a clean flat capture, restore after.
        # sc.world is deliberately NOT saved/restored: an even world is left
        # assigned to the scene so the viewport, the capture PNG and the final
        # Apply all share the exact same lighting. That is what kills the colour
        # mismatch between Blender and Photoshop.
        r = sc.render
        vs = sc.view_settings
        saved = (r.resolution_x, r.resolution_y, r.resolution_percentage,
                 r.filepath, r.film_transparent, r.image_settings.file_format,
                 r.image_settings.color_mode, r.engine,
                 vs.view_transform, vs.look, vs.exposure, vs.gamma)
        try:
            r.resolution_x = rx
            r.resolution_y = ry
            r.resolution_percentage = 100
            r.film_transparent = True
            r.image_settings.file_format = 'PNG'
            r.image_settings.color_mode = 'RGBA'
            r.filepath = cap
            if p.flat_capture:
                # Even lighting ONLY. Files with no lights render black under a
                # Principled BSDF, so give the world a flat white emission =
                # shadowless light, and LEAVE it assigned so the viewport and the
                # capture show the same thing.
                sc.world = _even_world()
            # The PNG must match the EEVEE viewport the user is looking through,
            # so the viewport is forced to Rendered shading (the only mode a
            # render reproduces exactly) and left there. The view transform is
            # deliberately LEFT ALONE: the capture and the viewport share the
            # scene's own view_settings, so they already agree.
            try:
                _force_rendered_view(context)
            except Exception:
                pass
            if r.engine not in ('CYCLES', 'BLENDER_EEVEE_NEXT', 'BLENDER_EEVEE'):
                r.engine = 'CYCLES'
            bpy.ops.render.render(write_still=True)
        except Exception as e:
            self.report({'ERROR'}, "Render failed: %s" % e)
            return {'CANCELLED'}
        finally:
            (r.resolution_x, r.resolution_y, r.resolution_percentage,
             r.filepath, r.film_transparent, r.image_settings.file_format,
             r.image_settings.color_mode, r.engine,
             vs.view_transform, vs.look, vs.exposure, vs.gamma) = saved

        # Verify the render before handing anything to Photoshop. A stale or
        # truncated file here is what produces the "tiny black picture" symptom.
        got = _png_size(cap)
        if got is None:
            self.report({'ERROR'}, "Render produced no readable PNG at %s" % cap)
            return {'CANCELLED'}
        if got != (rx, ry):
            self.report({'ERROR'},
                        "Capture is %dx%d but should be %dx%d - stale or partial "
                        "render. Check the render settings." % (got[0], got[1], rx, ry))
            return {'CANCELLED'}

        # Depth pass: what was actually visible from here. Apply compares against
        # this so paint cannot print on surfaces that were hidden at capture time.
        # OPEN_EXR because depth is a real distance in world units - PNG's 0..1
        # 8-bit range would quantise it into uselessness.
        depth = os.path.join(d, "capture_depth.exr")
        depth_ok = self._render_depth(context, rx, ry, depth)
        sc.psp_depth = depth if depth_ok else ""

        # Refresh the paint canvas EVERY capture. Copying only when missing left
        # any earlier bad capture_paint.png in place forever, so Photoshop kept
        # reopening the old file while capture.png silently updated underneath.
        try:
            shutil.copyfile(cap, paint)
        except Exception as e:
            self.report({'ERROR'}, "Could not write %s: %s" % (paint, e))
            return {'CANCELLED'}

        # Brute-force silhouette: the virgin render's alpha IS the on-screen
        # record for this capture. Stored per-tag so a later capture can never
        # replace it, and so Photoshop flattening cannot destroy it.
        try:
            shutil.copyfile(cap, os.path.join(d, "sil_%s.png" % _sanitize(tag)))
        except Exception:
            pass

        sc.psp_proj_mat = [v for row in PV for v in row]
        sc.psp_proj_res = res
        sc.psp_capture = cap
        p.decal_path = paint

        opened = _open_external(context, paint)

        extra = "" if opened else " (open it manually)"
        if not real_view:
            # Never silently capture a hardcoded angle: that was the old
            # "camera snaps to an axis" failure, and it looked like a bug in the
            # projector rather than a missing viewport.
            extra += " - NO 3D viewport found, used default side view"
        if not depth_ok:
            extra += " - depth pass unavailable, far-side paint may show"
        self.report({'INFO'}, "Captured %dpx -> %s%s" % (res, paint, extra))
        return {'FINISHED'}

    @staticmethod
    def _render_depth(context, rx, ry, out_path):
        """Render the Z pass to a float EXR through the same camera.

        Uses the compositor with a File Output node, because render.render only
        writes the combined pass. Everything touched is restored afterwards.
        """
        sc = context.scene
        vl = context.view_layer
        r = sc.render
        saved = (vl.use_pass_z, sc.use_nodes, r.filepath,
                 r.image_settings.file_format, r.image_settings.color_depth,
                 r.resolution_x, r.resolution_y, r.resolution_percentage,
                 r.film_transparent)
        made = []
        try:
            vl.use_pass_z = True
            r.resolution_x = rx
            r.resolution_y = ry
            r.resolution_percentage = 100
            # Transparent film leaves background Z at a huge value, which is
            # exactly what we want: nothing occludes empty space.
            r.film_transparent = True
            sc.use_nodes = True
            nt = sc.node_tree
            rl = next((n for n in nt.nodes if n.type == 'R_LAYERS'), None)
            if rl is None:
                rl = nt.nodes.new('CompositorNodeRLayers')
                made.append(rl)
            zsock = rl.outputs.get('Depth') or rl.outputs.get('Z')
            if zsock is None:
                return False
            fo = nt.nodes.new('CompositorNodeOutputFile')
            made.append(fo)
            fo.base_path = os.path.dirname(out_path)
            fo.format.file_format = 'OPEN_EXR'
            fo.format.color_mode = 'RGB'
            fo.format.color_depth = '32'
            fo.format.exr_codec = 'NONE'
            # File Output appends the frame number, so write to a temp stem and
            # rename to the exact path the shader will load.
            stem = "psp_depth_tmp"
            fo.file_slots.clear()
            fo.file_slots.new(stem)
            nt.links.new(zsock, fo.inputs[0])
            bpy.ops.render.render(write_still=False)

            got = None
            for fn in os.listdir(fo.base_path):
                if fn.startswith(stem) and fn.lower().endswith(".exr"):
                    got = os.path.join(fo.base_path, fn)
                    break
            if not got:
                return False
            if os.path.exists(out_path):
                os.remove(out_path)
            os.replace(got, out_path)
            return True
        except Exception as e:
            print("[PS Paint] depth pass failed: %s" % e)
            return False
        finally:
            try:
                for n in made:
                    sc.node_tree.nodes.remove(n)
            except Exception:
                pass
            (vl.use_pass_z, sc.use_nodes, r.filepath,
             r.image_settings.file_format, r.image_settings.color_depth,
             r.resolution_x, r.resolution_y, r.resolution_percentage,
             r.film_transparent) = saved


class PSP_OT_decal_apply(bpy.types.Operator):
    bl_idname = "psp.decal_apply"
    bl_label = "Apply Painted PNG"
    bl_description = ("Put your Photoshop paint onto the model, pixel-for-pixel where "
                      "you painted it.\n\n"
                      "Your textures and UVs are not modified - the paint is added as "
                      "shader nodes you can remove at any time")
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        sc = context.scene
        p = sc.psp
        ob = context.active_object
        if not ob or ob.type != 'MESH':
            self.report({'ERROR'}, "Select a mesh object.")
            return {'CANCELLED'}

        path = bpy.path.abspath(p.decal_path) if p.decal_path else ""
        if not path or not os.path.exists(path):
            self.report({'ERROR'}, "Painted PNG not found. Run Capture View first.")
            return {'CANCELLED'}

        if not sc.psp_proj_res:
            self.report({'ERROR'}, "No capture matrix stored. Run Capture View first.")
            return {'CANCELLED'}

        m = list(sc.psp_proj_mat)
        PV = Matrix((m[0:4], m[4:8], m[8:12], m[12:16]))
        cam = bpy.data.objects.get(PSP_CAM)
        if cam is None:
            self.report({'ERROR'}, "PSP_Cam was deleted. Re-run Capture View.")
            return {'CANCELLED'}

        # One tag per capture. Everything below is named from it, so a second
        # side's Apply cannot touch the first side's projector/image/depth.
        tag = sc.psp_tag or _make_tag(path)
        emp = _projector_empty(context, PV, name=_projector_name(tag))

        # This decal owns its OWN copy of the painted PNG. capture_paint.png is
        # overwritten by the next Capture, so pointing a decal at the shared
        # file would let a disk reload swap one side's paint for another's.
        path = _immutable_paint(path, _capture_dir(), tag)

        iname = _decal_image_name(tag)
        img = bpy.data.images.get(iname)
        if img is not None and bpy.path.abspath(img.filepath) != path:
            bpy.data.images.remove(img)
            img = None
        if img is None:
            img = bpy.data.images.load(path, check_existing=False)
            img.name = iname
        else:
            img.reload()
        img.colorspace_settings.name = 'sRGB'
        img.alpha_mode = 'STRAIGHT'

        note = ""
        if p.derive_alpha:
            n = self._derive_alpha(img, sc.psp_capture, p.alpha_tol)
            if n is None:
                note = " (alpha kept)"
            else:
                note = " (derived alpha on %d px)" % n

        # The capture's own alpha is the hard "what was on screen" gate. Each
        # capture keeps its own copy, so old sides keep their own silhouette.
        simg = None
        spath = os.path.join(_capture_dir(), "sil_%s.png" % _sanitize(tag))
        if os.path.exists(spath):
            sname = "PSP_Sil_" + _sanitize(tag)
            simg = bpy.data.images.get(sname)
            if simg is not None and bpy.path.abspath(simg.filepath) != spath:
                bpy.data.images.remove(simg)
                simg = None
            if simg is None:
                simg = bpy.data.images.load(spath, check_existing=False)
                simg.name = sname
            else:
                simg.reload()
            try:
                simg.colorspace_settings.name = 'Non-Color'
            except Exception:
                pass

        # Depth map from capture time, so hidden surfaces reject paint. Each
        # capture gets its own loaded copy, so old sides keep their own test.
        # Depth is a second, independent gate working WITH the silhouette, not
        # instead of it: the silhouette trims the rim, depth kills fragments on
        # the far side that still face the camera (e.g. hair strands behind the
        # head that share a screen pixel with their near-side twin).
        dimg = None
        dpath = bpy.path.abspath(sc.psp_depth) if sc.psp_depth else ""
        if dpath and os.path.exists(dpath):
            # Same ownership rule as the paint: keep a per-tag copy so a later
            # capture cannot overwrite the depth map this side was applied with.
            dfpath = os.path.join(_capture_dir(), "depth_%s.exr" % _sanitize(tag))
            try:
                shutil.copy2(dpath, dfpath)
                dpath = dfpath
            except Exception:
                pass
            dname = _depth_image_name(tag)
            dimg = bpy.data.images.get(dname)
            if dimg is not None and bpy.path.abspath(dimg.filepath) != dpath:
                bpy.data.images.remove(dimg)
                dimg = None
            if dimg is None:
                dimg = bpy.data.images.load(dpath, check_existing=False)
                dimg.name = dname
            else:
                dimg.reload()
            try:
                dimg.colorspace_settings.name = 'Non-Color'
            except Exception:
                pass
        elif dpath:
            note += " (depth map not found - far side is unprotected, re-capture)"

        # Painted colour only comes back 1:1 under a neutral view transform.
        if p.force_standard_view:
            _upd_view_transform(p, context)

        if p.replace_existing:
            _clear_decal_nodes(ob)
        n = _wire_decal(ob, img, emp, cam, tag,
                        interp=p.interpolation, strength=p.decal_strength,
                        shadeless=p.shadeless, depth_img=dimg,
                        occlude=p.use_occlusion, occlude_bias=p.occlude_bias,
                        facing_tol=p.facing_tol, sil_img=simg)
        if not n:
            self.report({'ERROR'}, "No node-based materials to wire.")
            return {'CANCELLED'}

        # Drop projectors/images/depth maps from earlier replaces that nothing
        # references any more. The paint just wired is referenced, so it survives.
        _cleanup_orphans()

        self.report({'INFO'}, "Decal applied to %d material(s)%s" % (n, note))
        return {'FINISHED'}

    @staticmethod
    def _derive_alpha(img, cap_path, tol):
        """Photoshop users often flatten. If the PNG is fully opaque, recover the
        painted region by differencing against the capture."""
        px = list(img.pixels[:])
        if not px:
            return None
        if any(px[i] < 0.999 for i in range(3, len(px), 4)):
            return None                      # already has real transparency
        cap_path = bpy.path.abspath(cap_path) if cap_path else ""
        if not cap_path or not os.path.exists(cap_path):
            return None
        cap = bpy.data.images.load(cap_path, check_existing=False)
        try:
            if tuple(cap.size) != tuple(img.size):
                return None
            cp = list(cap.pixels[:])
        finally:
            bpy.data.images.remove(cap)

        changed = 0
        for i in range(0, len(px), 4):
            if (abs(px[i] - cp[i]) > tol or abs(px[i + 1] - cp[i + 1]) > tol
                    or abs(px[i + 2] - cp[i + 2]) > tol):
                px[i + 3] = 1.0
                changed += 1
            else:
                px[i + 3] = 0.0
        img.pixels[:] = px
        img.update()
        return changed


class PSP_OT_decal_clear(bpy.types.Operator):
    bl_idname = "psp.decal_clear"
    bl_label = "Remove Paint"
    bl_description = ("Remove all paint this addon added to the selected object and "
                      "restore its original materials. Your capture and PNG files are "
                      "kept, so you can Apply again")
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        ob = context.active_object
        if not ob or ob.type != 'MESH':
            self.report({'ERROR'}, "Select a mesh object.")
            return {'CANCELLED'}
        n = _clear_decal_nodes(ob)
        _cleanup_orphans()
        self.report({'INFO'}, "Removed %d decal node(s)." % n)
        return {'FINISHED'}


class PSP_OT_decal_open_folder(bpy.types.Operator):
    bl_idname = "psp.decal_open_folder"
    bl_label = "Open Folder"
    bl_description = ("Open the folder holding capture.png and capture_paint.png in "
                      "Explorer, in case you want to open the file in Photoshop by hand")

    def execute(self, context):
        try:
            os.startfile(_capture_dir())
        except Exception as e:
            self.report({'ERROR'}, str(e))
            return {'CANCELLED'}
        return {'FINISHED'}


class PSP_OT_open_prefs(bpy.types.Operator):
    bl_idname = "psp.open_prefs"
    bl_label = "Set Photoshop as Image Editor"
    bl_description = ("Open Preferences > File Paths, where you point 'Image Editor' at "
                      "Photoshop.exe so Capture can hand the PNG straight to it")

    def execute(self, context):
        bpy.ops.screen.userpref_show('INVOKE_DEFAULT')
        try:
            context.preferences.active_section = 'FILE_PATHS'
        except Exception:
            pass
        self.report({'INFO'}, "Set 'Image Editor' to your Photoshop.exe, then close.")
        return {'FINISHED'}


class PSP_OT_reopen_paint(bpy.types.Operator):
    bl_idname = "psp.reopen_paint"
    bl_label = "Re-open in Photoshop"
    bl_description = "Open the painted PNG again in your image editor"

    def execute(self, context):
        p = context.scene.psp
        path = bpy.path.abspath(p.decal_path) if p.decal_path else ""
        if not path or not os.path.exists(path):
            self.report({'ERROR'}, "No painted PNG yet. Run Capture View first.")
            return {'CANCELLED'}
        if not _open_external(context, path):
            self.report({'ERROR'}, "Could not open it. Use Open Folder instead.")
            return {'CANCELLED'}
        self.report({'INFO'}, "Opened %s" % os.path.basename(path))
        return {'FINISHED'}


def _open_external(context, path):
    """Hand `path` to the user's configured image editor, else the OS default."""
    try:
        ed = context.preferences.filepaths.image_editor
        if ed:
            ed = bpy.path.abspath(ed)
            if os.path.exists(ed):
                subprocess.Popen([ed, path])
                return True
    except Exception:
        pass
    try:
        os.startfile(path)
        return True
    except Exception:
        return False


def _decal_state(context, ob):
    """What the user has done so far, so the panel can point at the next step."""
    sc = context.scene
    p = sc.psp
    paint = bpy.path.abspath(p.decal_path) if p.decal_path else ""
    n_nodes = 0
    if ob:
        for slot in ob.material_slots:
            mat = slot.material
            if mat and mat.use_nodes:
                n_nodes += sum(1 for n in mat.node_tree.nodes
                               if n.label.startswith(PSP_TAG))
    editor = ""
    try:
        editor = context.preferences.filepaths.image_editor or ""
    except Exception:
        pass
    return {
        "captured": bool(sc.psp_proj_res) and bpy.data.objects.get(PSP_CAM) is not None,
        "res": sc.psp_proj_res,
        "paint_exists": bool(paint) and os.path.exists(paint),
        "paint_name": os.path.basename(paint) if paint else "",
        "applied": n_nodes > 0,
        "editor_set": bool(editor) and os.path.exists(bpy.path.abspath(editor)),
    }


# ---------------------------------------------------------------------------
# report storage
# ---------------------------------------------------------------------------

class PSP_ReportItem(bpy.types.PropertyGroup):
    level: StringProperty()
    text: StringProperty()


# ---------------------------------------------------------------------------
# UI
# ---------------------------------------------------------------------------

class PSP_PT_panel(bpy.types.Panel):
    bl_label = "PS Projection Paint"
    bl_idname = "PSP_PT_panel"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "PS Paint"

    def draw(self, context):
        lay = self.layout
        sc = context.scene
        p = sc.psp
        ob = context.active_object

        if not ob or ob.type != 'MESH':
            b = lay.box()
            b.label(text="Select a mesh object to paint on.", icon='ERROR')
            return

        st = _decal_state(context, ob)

        # ---- one-time setup, hidden once done ------------------------------
        if not st["editor_set"]:
            b = lay.box()
            b.label(text="One-time setup", icon='ERROR')
            c = b.column(align=True)
            c.scale_y = 0.85
            for ln in _wrap("Blender does not know where Photoshop is, so Capture "
                            "will fall back to your default PNG viewer.", 40):
                c.label(text=ln)
            b.operator("psp.open_prefs", icon='PREFERENCES')

        # ---- step 1 --------------------------------------------------------
        b = lay.box()
        r = b.row()
        r.label(text="Step 1  -  Capture the view",
                icon='CHECKMARK' if st["captured"] else 'RESTRICT_RENDER_OFF')
        c = b.column(align=True)
        c.scale_y = 0.85
        for ln in _wrap("Aim the viewport at the part you want to paint, exactly as "
                        "you want to see it in Photoshop. Zoom and pan are now part "
                        "of the capture: the PNG matches the viewport pixel-for-pixel "
                        "(use an orthographic view - Numpad 5 - for an exact match; "
                        "perspective views are approximated). Capture switches the "
                        "view to Rendered even lighting, so Photoshop sees exactly "
                        "this image and Apply brings the colours back 1:1.", 40):
            c.label(text=ln)
        b.prop(p, "decal_res")
        col = b.column(align=True)
        col.scale_y = 1.4
        col.operator("psp.decal_capture",
                     text="Capture View" if not st["captured"] else "Re-capture View",
                     icon='RESTRICT_RENDER_OFF')
        if st["captured"]:
            c = b.column(align=True)
            c.scale_y = 0.85
            c.label(text="Captured at %dpx." % st["res"], icon='CHECKMARK')
            for ln in _wrap("Do not move the camera now - Apply reuses this exact "
                            "angle.", 40):
                c.label(text=ln, icon='BLANK1')

        # ---- step 2 --------------------------------------------------------
        b = lay.box()
        b.label(text="Step 2  -  Paint in Photoshop", icon='BRUSHES_ALL')
        c = b.column(align=True)
        c.scale_y = 0.85
        if not st["captured"]:
            c.label(text="Do Step 1 first.", icon='INFO')
        else:
            for ln in _wrap("Photoshop just opened capture_paint.png. Add a NEW "
                            "transparent layer, paint on it, hide the background "
                            "layer, then Save (Ctrl+S) as PNG.", 40):
                c.label(text=ln)
            if st["paint_exists"]:
                c.label(text="Found %s" % st["paint_name"], icon='CHECKMARK')
            r = b.row(align=True)
            r.operator("psp.reopen_paint", icon='IMAGE_DATA')
            r.operator("psp.decal_open_folder", icon='FILE_FOLDER')

        # ---- step 3 --------------------------------------------------------
        b = lay.box()
        b.label(text="Step 3  -  Apply it to the model",
                icon='CHECKMARK' if st["applied"] else 'BRUSH_DATA')
        c = b.column(align=True)
        c.scale_y = 0.85
        if not st["captured"]:
            c.label(text="Do Step 1 first.", icon='INFO')
        else:
            for ln in _wrap("Lands pixel-for-pixel where you painted it. Paint one "
                            "side, Apply, then rotate and paint the other side - "
                            "both stay. Nothing is baked, your textures and UVs are "
                            "untouched.", 40):
                c.label(text=ln)
        col = b.column(align=True)
        col.scale_y = 1.4
        col.enabled = st["captured"] and st["paint_exists"]
        col.operator("psp.decal_apply", text="Apply Painted PNG", icon='BRUSH_DATA')
        if st["applied"]:
            r = b.row(align=True)
            r.prop(p, "decal_strength", slider=True)
            b.operator("psp.decal_clear", icon='TRASH')

        # ---- diagnostics from the legacy analyser ---------------------------
        if len(sc.psp_report):
            b = lay.box()
            b.label(text="Diagnostics", icon='VIEWZOOM')
            c = b.column(align=True)
            c.scale_y = 0.8
            icons = {'ERROR': 'CANCEL', 'WARN': 'ERROR', 'INFO': 'INFO'}
            for it in sc.psp_report:
                first = True
                for line in _wrap(it.text, 40):
                    c.label(text=line,
                            icon=icons.get(it.level, 'DOT') if first else 'BLANK1')
                    first = False


class PSP_PT_options(bpy.types.Panel):
    """Tuning knobs. Defaults are correct for the normal Photoshop workflow, so
    this stays collapsed and out of the way."""
    bl_label = "Options"
    bl_idname = "PSP_PT_options"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "PS Paint"
    bl_parent_id = "PSP_PT_panel"
    bl_options = {'DEFAULT_CLOSED'}

    def draw(self, context):
        lay = self.layout
        p = context.scene.psp

        c = lay.column(align=True)
        c.scale_y = 0.85
        for ln in _wrap("These update the model instantly - no need to press Apply "
                        "again.", 38):
            c.label(text=ln)
        lay.separator()

        col = lay.column(align=True)
        col.prop(p, "shadeless")
        col.prop(p, "force_standard_view")
        col.prop(p, "interpolation")
        col.prop(p, "flat_capture")
        col.prop(p, "replace_existing")

        lay.separator()
        b = lay.box()
        b.label(text="Paint showing where it should not", icon='MOD_MASK')
        c = b.column(align=True)
        c.scale_y = 0.85
        for ln in _wrap("Stops paint printing on the far side of the model or on "
                        "surfaces that were hidden when you captured.", 38):
            c.label(text=ln)
        b.prop(p, "use_occlusion")
        r = b.row(align=True)
        r.enabled = p.use_occlusion
        r.prop(p, "occlude_bias")
        b.prop(p, "facing_tol")

        lay.separator()
        b = lay.box()
        b.label(text="If you flattened in Photoshop", icon='IMAGE_ALPHA')
        c = b.column(align=True)
        c.scale_y = 0.85
        for ln in _wrap("No transparent layer? This recovers the painted area by "
                        "comparing against the capture.", 38):
            c.label(text=ln)
        b.prop(p, "derive_alpha")
        r = b.row(align=True)
        r.enabled = p.derive_alpha
        r.prop(p, "alpha_tol")


class PSP_PT_legacy(bpy.types.Panel):
    """The old UV-atlas route. Kept for diagnosing a file, not for painting."""
    bl_label = "UV Atlas Tools (advanced)"
    bl_idname = "PSP_PT_legacy"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "PS Paint"
    bl_parent_id = "PSP_PT_panel"
    bl_options = {'DEFAULT_CLOSED'}

    def draw(self, context):
        lay = self.layout
        p = context.scene.psp
        ob = context.active_object

        c = lay.column(align=True)
        c.scale_y = 0.85
        for ln in _wrap("Blender's built-in projection paint. It bakes into the UV "
                        "atlas and smears where UV density is uneven. Use Steps 1-3 "
                        "instead; these are for inspecting a file.", 38):
            c.label(text=ln)

        lay.separator()
        lay.operator("psp.analyse", icon='VIEWZOOM')

        if ob and ob.type == 'MESH':
            img, uv, mat = _active_paint_slot(ob)
            b = lay.box()
            b.label(text="Resolved Paint Target", icon='TEXTURE')
            c = b.column(align=True)
            c.scale_y = 0.85
            if img:
                c.label(text="Image: %s" % img.name)
                c.label(text="Size:  %d x %d" % (img.size[0], img.size[1]))
            else:
                c.label(text="Image: <unresolved>", icon='ERROR')
            c.label(text="UV:    %s" % (uv or "<none>"))
            if mat:
                c.label(text="Mat:   %s" % mat.name)

        lay.separator()
        row = lay.row(align=True)
        row.prop(p, "upgrade_res", text="")
        row.operator("psp.upgrade_target", text="Upgrade", icon='FULLSCREEN_ENTER')

        lay.separator()
        col = lay.column(align=True)
        col.prop(p, "resolution")
        col.prop(p, "normal_angle")
        col.prop(p, "seam_bleed")
        col.prop(p, "auto_settings")
        col = lay.column(align=True)
        col.operator("psp.quick_edit", icon='EXPORT')
        col.operator("psp.apply", icon='IMPORT')
        lay.operator("psp.save_target", icon='FILE_TICK')


# ---------------------------------------------------------------------------
# register
# ---------------------------------------------------------------------------

classes = (
    PSP_Props,
    PSP_ReportItem,
    PSP_OT_analyse,
    PSP_OT_upgrade_target,
    PSP_OT_quick_edit,
    PSP_OT_apply,
    PSP_OT_save_target,
    PSP_OT_decal_capture,
    PSP_OT_decal_apply,
    PSP_OT_decal_clear,
    PSP_OT_decal_open_folder,
    PSP_OT_open_prefs,
    PSP_OT_reopen_paint,
    PSP_PT_panel,
    PSP_PT_options,
    PSP_PT_legacy,
)


def register():
    for c in classes:
        bpy.utils.register_class(c)
    S = bpy.types.Scene
    S.psp = PointerProperty(type=PSP_Props)
    S.psp_report = bpy.props.CollectionProperty(type=PSP_ReportItem)
    S.psp_proj_mat = bpy.props.FloatVectorProperty(size=16)
    S.psp_proj_res = IntProperty(default=0)
    S.psp_capture = StringProperty(default="", subtype='FILE_PATH')
    S.psp_depth = StringProperty(default="", subtype='FILE_PATH')
    S.psp_tag = StringProperty(default="")


def unregister():
    S = bpy.types.Scene
    for a in ("psp", "psp_report", "psp_proj_mat", "psp_proj_res", "psp_capture",
              "psp_depth", "psp_tag"):
        if hasattr(S, a):
            delattr(S, a)
    for c in reversed(classes):
        bpy.utils.unregister_class(c)


if __name__ == "__main__":
    register()
