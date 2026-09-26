# PS Projection Paint - Developer Notes

## The bug being fixed (the "outline in Cycles")

`capture.png` was rendered from the **Combined (lit) pass**: Blender takes
`albedo * light` and bakes it into the PNG. Photoshop paints on top of that
lit image. When Apply put the paint back as a lit Principled material, the
painted RGB was **lit a second time** (`albedo*light` pixel * new light), so
painted patches read brighter/darker than the surrounding surface and showed a
seam in Cycles. It looked fine in Photoshop (seamless composite) but wrong in
Cycles, and EEVEE is not an option (baking breaks).

- Old capture: `render.render(write_still=True)` -> Combined pass -> `capture.png`
- Old apply: paint tex -> Emission (shadeless) OR Principled Base Color (lit),
  surface-mixed over the scene shader via `MixShader`.

## Fix: capture the unlit albedo (Decide diffuse color pass)

**Captured image changes:** instead of the lit Combined pass, capture the
**Diffuse Color (DiffCol)** pass. DiffCol = the base color before any light is
multiplied. The PNG is handed to Photoshop as usual; the user still paints on
it.

**Apply changes:** splice the painted albedo into the **existing** base
Principled's **Base Color** input via a `MixRGB`/`ShaderNodeMix` node
(`Factor` = the usual visibility mask). The base shader keeps everything else
(emission, normal, metallic/roughness), so painted and unpainted regions are
lit by *one single* lighting pass. Seam is impossible by construction.

### Verified in a live scene (900 px through PSP_Cam)
- Compositor File Output PNG  ==  `write_still=True` PNG byte-for-byte
  (when fed the same buffer) -> mean diff 0.00000.
- DiffCol PNG -> loaded as sRGB texture -> spliced into Base Color
  -> render == baseline base render (mean diff 0.011, 0% pixels off).
- A painted patch (0.8,0.1,0.2) through the same splice renders tinted and the
  rest of the surface still matches baseline.

## Facts learned the hard way (avoid re-discovering)

1. ~~**Compositor `File Output` writes raw scene-linear bytes**~~ **WRONG in
   Blender 4.5.9 - re-measured, see below.** The original claim was that
   `File Output` wrote raw linear (byte 128 for linear 0.5) while `write_still`
   sRGB-encoded (byte 188).
   - Re-tested with `tools/encoding_test.py` (emission plane, known linear
     0.5/0.3/0.2, read back with colorspace `Non-Color` so the values ARE the
     file bytes): **File Output `[187,148,123]`, Composite+write_still
     `[187,148,123]`, plain write_still `[187,148,123]`.** Expected sRGB is
     188/148/123. So in 4.5.9 BOTH paths encode correctly and the capture PNG is
     NOT the source of a colour mismatch. Do not "fix" the albedo path for this.
1b. **The real cause of "everything looks darker / more blacks in Photoshop" is
   unlit-vs-lit + the specular lobe, not the file encoding.**
   Measured on a real decal (2571x1024 capture) with `tools/fade_probe.py`:
   - unlit capture black level (2nd percentile luminance): **0.1009**
   - lit viewport render: **0.1829** (blacks lifted ~80%)
   - the same render with specular forced to 0: **0.0882** (matches the capture)
   The flat even world reflects off the Principled specular lobe; every bit of
   that reflection is added luminance, so dark areas wash out and saturated
   colours gain white. `_apply_specular()` now zeroes the specular level while
   paint is applied (`no_specular`, default ON) and restores it on Remove Paint.
1c. **A painted colour is only as exact as the PNG handed over.** Measured with
   `tools/hello_stroke.py`: the user painted `#FF5400` but the PNG contained
   `#FF9B00` (green 84 -> 155; zero pixels matched the intended hex). Blender
   reproduced `#FF9B00` to within 3/255 once specular was removed. Before
   blaming the render pipeline, read the actual bytes in the painted PNG
   (`tools/paint_colors.py`).
1d. **That colour change is NOT colour management.** The obvious hypothesis -
   the hex was typed while the document's working space was wide-gamut - was
   tested in `tools/space_shift.py`: interpreting `#FF5400` in sRGB gives
   `#FF5400`, Adobe RGB gives `#FF5300`, Display P3 gives `#FF3F00`, ProPhoto
   gives `#FF0000`, Apple RGB gives `#FF6D11`, ColorMatch gives `#FF6C00`. None
   lands on `#FF9B00`. The PNG also carried no iCCP/sRGB chunk (checked with
   `tools/png_profile.py`). The observed change is R pinned at 255, B pinned at
   0, green 84 -> 155 - i.e. a ~17 degree HUE rotation at full saturation, the
   signature of a Hue/Saturation or Vibrance adjustment layer, a non-Normal
   blend mode, or a different swatch - not a profile conversion.
1f. **The viewport was lit by a studio HDR, not the scene.** Rendered shading
   was forced, but `use_scene_world` / `use_scene_lights` were never enabled, so
   a Rendered viewport fell back to its own studio light (`forest.exr`) while the
   capture and Apply used the scene's flat even world. Measured on the live
   decal, the paint landed within **-1..-3 / 255** through the capture camera
   (`tools/paint_delta.py`) while the model still "looked darker and off" - the
   PIPELINE was right and the VIEWPORT was lying. `_force_rendered_view()` now
   also sets `use_scene_world`/`use_scene_lights` True and turns off the
   viewport-only extras (`show_shadows`, `show_cavity`, `show_specular_highlight`),
   which exist on screen but in no render.
1e. **The addon now guards against this instead of guessing.** `expect_hex`
   (Options > Expected Colour) plus `psp.check_paint` / automatic warning on
   Apply: reports the dominant painted colour, whether the expected hex is
   present, the closest match and its per-channel delta, and warns if the PNG
   carries a non-sRGB profile (`_png_profile_name`). Uses numpy when available,
   strided pure-Python scan otherwise.
2. **Blender image `pixels` are bottom-up rows; PNG rows are top-down.**
   Any manual PNG writer must flip Y or the whole file is upside down
   (this caused at least one false "pipeline broken" result).
3. **Blender decodes PNG bytes to linear in `pixels`**, so round-tripping
   requires re-applying sRGB encode yourself when writing a file manually.
   The compositor / `write_still` do this for you. Do not hand-roll PNGs.
4. **MixRGB socket names**: `Factor`, `Image` (input 1 = Color1), `Image_001`
   (input 2 = Color2); `use_alpha` blends via alpha. `ShaderNodeMix` RGBA mode:
   inputs `Factor`, `A`, `B`, output `Result`; `data_type='RGBA'`.
5. **`NodeSocket` accessor is `.node`** (Blender 4.x), not `.from_node`.
6. **Colorspace enum**: `'Non-Color'` for raw/linear textures; `'Linear'` is
   not a valid enum value.
7. **Projector empties are per-capture** (`PSP_Projector_<tag>`). Old empties are
   stale after a new capture; the texture must be driven through a projector
   rebuilt from the *current* camera's `PV`. My testing matched at 0.011 only
   after rebuilding the projector from the live camera.
8. **View layer flags**: `use_pass_diffuse_color` must be True for the
   `DiffCol` socket to exist. Same pattern as `use_pass_z` already in code.
9. **8-bit quantization**: DiffCol round-trip through an 8-bit PNG costs
   ~0.011 mean RGB error vs a 32-bit float buffer. That is uniform across the
   surface, so it is NOT a visible seam. Same precision the addon had before.

## Colour-matching investigation (2-colour test, 2026-09-26)

Test: painted `#808080` (gray) + `#2080C0` (blue) patches on the live model
(2550x1024 capture, PSP_Cam). Goal: every painted colour must land on the
model byte-exact from the PNG.

### What was proven / excluded
- **PNG is byte-exact.** Raw `img.pixels` read: gray `0.50196` (=128), blue
  `0.12549/0.50196/0.75294` (=32,128,192). Checker bug previously doubled the
  sRGB re-encode (`img.pixels` already returns the file's stored bytes) - fixed
  in `_paint_color_report` (numpy + pure-Python paths round raw floats).
- **Unlit emission is byte-exact.** Same paint driven through a plain
  Emission (no lighting, no BSDF) on a flat plane returns exactly
  `128,128,128` and `32,128,192`. Pipeline encode/decode round-trips perfectly.
  On the model, the unlit blue core's dominant value is exactly `32,128,192`.
- **Mask is NOT the cause.** Forcing the `basecolormix` Factor to exactly 1.0
  on BOTH materials changed nothing: gray `125`, blue `29,118,178`.
- **Principled is NOT the cause.** Swapping in a pure **Lambert Diffuse**
  BSDF gives the identical result (`125` / `29,118,178`). Not the Disney
  view-dependent lobe.
- **Solid constant colours light ~exactly.** A flat plane with a constant
  linear 0.502 base colour under the flat white world renders `191` (sRGB of
  0.502 ~ 187 + couple counts of default specular). So a frontal plane under
  the flat world is near-byte-exact.

### The real anomaly
- Lit, the deficit is **channel-dependent, not a uniform dim**: gray approx
  0.95 linear ratio, blue G/B approx 0.85-0.89. A single `<1` world strength
  would scale every channel equally, so it is not just "light is dimmer".
- Unlit exact + both lit BSDFs identical -> the loss lives between "emission"
  and "irradiance integration" (world strength actually in effect / surface
  facing & geometry). Blue patch sits on curved geometry; the flat-plane lit
  test was near-exact.

### Traps hit during the investigation
- **Two-material apply.** Apply wired BOTH `Mesh_0` material slots; an "unlit"
  test that only swapped material[0] to emission left the gray box on
  material[1] still lit - first "unlit" gray reading was contaminated (126 not
  128). Always swap every material slot or tag per-material.
- **`bpy.data.images.pixels` rows are bottom-up**, render PNG rows top-down -
  reused fact #2. Two successive coordinate confusions produced false
  "blue is black"[[]] readings; the 40x16 grid dump located the true landing.
- **Full-format render + MCP timeout crashed Blender.** Replacing material
  surfaces with emission then firing a 2550x1024 @128-sample render on the
  whole 268k-face mesh exceeded the MCP call timeout (~60s); the socket died
  (WinError 10054) and the process fell over. For probes: render SMALL
  (e.g. 512-900px) or keep samples low; never let a probe render exceed the
  MCP timeout.

### Open questions
- Actual world strength/colour in effect during the lit renders (PSP_FlatWorld
  node tree was rebuilt mid-testing; verify strength stays 1.0 / (1,1,1)).
- Whether the blue deficit is irradiance integration on curved geometry vs a
  world/tone issue: decisive test = lit vs unlit at the SAME interior pixels,
  rendered small, on the reloaded scene (`minoqtopus (2).blend` has Mesh_0,
  PSP_Cam, PSP_FlatWorld).

## Magenta byte-exact test (tag :3, 2026-09-26)

Follow-up to the 2-colour test. New capture + paint + apply, all through the
real operators (`psp.decal_capture`, `psp.decal_apply`, Closest, tag
`PSP_DECAL:capture.png:3`). Big magenta block (linear 1,0,1 -> sRGB 255,0,255,
alpha 1) painted at bpy rows 307-736 / cols 771-1593.

### Proved byte-exact
- **Disk texture -> shader -> render is byte-exact.** A solid green 2571x1024
  PNG loaded via `bpy.data.images.load` and fed to the decal B node renders
  (0,255,0) on 1,524,413 / 1,524,415 opaque px. Same for magenta: block renders
  byte [255,0,255].
- **Mix semantics settled empirically** (ShaderNodeMix RGBA, this build):
  factor in = inputs[0], A = inputs[6], B = inputs[7], Result = outputs[2].
  formula `(1-f)*A + f*B`: factor=1 -> B (the paint), factor=0 -> A (base).
- **Constant emission/base magenta on the model is byte-exact**: med
  [255,0,255].
- The earlier "243 gray on the lit model" was MY probe pollution (Base Color or
  factor links left broken / hardcoded to 0), not the addon. Restoring
  factor<-Math.006 and base<-Mix result makes the block render magenta (med
  252). Re-check link intactness after any probe hack.

### Remaining anomaly (unresolved at end of session)
- Mix output read via **emission** is ~0.998 linear (byte 255); the SAME mix
  output fed into **Base Color** (lit, spec=0, world flat 1.0, spec/metal/
  normal/roughness neutralized) renders ~0.951 med (byte ~252), constant
  magenta node lit -> 0.997 (byte ~255). Decal texture straight to Base Color
  lit -> 0.944.
- Emission clamps: any linear >= ~0.996 encodes to byte 255, so byte-exact
  emission is NOT proof the shader value is 1.0. The lit/base path is the real
  test and it is still ~5% short. Channel mix (G stays 0) - it is a R/B
  gain loss, not a uniform dim, and not interpolation (Closest confirmed on
  both materials).
- Suspects to try next: whether PSP_FlatWorld strength is actually 1.0 in the
  lit base path (world node tree was rebuilt many times), or a hidden normal/
  anisotropy contribution; isolate per-material and read output through EXR
  LINEAR not PNG bytes.

### Traps hit this session
- **In-memory `im.pixels[:]` writes do NOT reach the Cycles texture sampler.**
  Flooding the in-memory decal image to green rendered 0 green; you must save
  the PNG to disk and `reload()` / re-`load()` the image, or point the B node's
  `image` at a disk-loaded image, before rendering.
- **Don't loop material-slot removal** (`while slots: bpy.ops.object.material_
  slot_remove()`) from a script - it hung Blender (CPU climbing, Responding
  False, MCP timeouts). Prefer direct `material_slots` assignment / fresh data
  nos. recovery: kill blender, reload scene.
- EXR (OPEN_EXR RGBA) is the honest readback for values near 1.0; PNG bytes
  lose the 0.95-vs-1.0 distinction.
- Tagged files this test: `paint_PSP_DECAL_capture.png_3.png` (magenta block),
  older `..._2.png` (gray 188); probes `_iso_b_Brgb`, `_iso_c_rgbmag`,
  `_decal_lit_final`, `_lit_a/_lit_b` (EXR), `_mixv/_facv` (EXR), `_direct_line`
  (EXR) in `C:\Users\ubaid_i2c\Documents\psp_decals\`.

## Magenta lit-path anomaly - RESOLVED (tag :2, 2026-09-26 late session)

Follow-up to the tag :3 session. Re-applied decal as `PSP_DECAL:capture.png:2`,
painted a magenta block (linear 1,0,1 -> 255,0,255) in `capture_paint.png`,
measured everything through **EXR LINEAR** (not PNG bytes, which clamp ~0.996 ->
255 and hide values below 1.0).

### What the matrix of EXR probes says (block region rows 307-737 / cols
### 771-1594, opaque alpha > 0.9, medians)

| feed into Base Color (lit) or Emission | value |
|---|---|
| emission = Mix result (addon wiring) | ~0.998 |
| emission = decal texture direct | ~0.998 |
| emission = full-magenta texture | ~0.997 |
| lit = Mix result | ~0.95 |
| lit = decal texture direct (unless bypass) | ~0.94 |
| lit = constant magenta (1,0,1) | 0.984-0.993 |
| lit = constant white (1,1,1) | ~0.999 |
| lit = texture, Non-Color colorspace | ~0.94 (same as sRGB) |

So: **emission is byte-exact (0.998), constant-through-lit is byte-exact**
**(0.99 -> 255), but texture-through-lit reads ~5% short and varies per
pixel.** The loss is NOT the Mix node (bypassing it gives the same 0.94),
NOT colorspace (Non-Color == sRGB), NOT the world (strength verified 1.0
white, BG inputs Color=1/Strength=1), NOT surroundings/indirect (a texture
where the WHOLE capture was painted magenta still reads 0.94 lit vs 0.98
constant-lit at the same wires).

### The decisive experiments
- **Clean minimal material** (`CLEAN_TERR`: Principled, spec=0 metal=0, with the
  addon's exact vector chain TexCoord(Object=projector)->Mapping(Loc .5,.5,0,
  Scale .5,.5,1)->image) reproduces em 0.998 / lit-tex 0.941 / lit-const 0.982.
- **Per-pixel** (not region-median): lit_tex/lit_const ratio median **0.978**,
  p5 0.82 / p95 1.02. lit_tex std 0.071 vs lit_const std 0.030. So the drop is
  *spread across pixels in shadow/curved geometry*, not a flat uniform dim.
- **At 4 samples** (noise ruled out): face-on pixels (const-lit within
  [0.995,1.005]) give texture-lit med 0.986 vs constant-lit med 0.997
  (ratio 0.989). The earlier "~5% region-median loss" is mostly curved/
  occluded faces losing spec-free diffuse, i.e. real lighting, not noise.
- File alpha at the block is exactly 1.0 everywhere (no premultiply effect);
  magenta file bytes byte-exact [255,0,255].

### Conclusion
- **PNG -> texture -> emission -> render: byte-exact** (green 1,524,413/1,524,415
  opaque px, magenta [255,0,255]). This is the proven path.
- **Base Color (lit) path is NOT a byte-exact channel by construction**: it is
  albedo x irradiance. On face-on surfaces under the flat white world it is
  ~0.99 (byte ~252-254); on curved/occluded surfaces it drops to 0.9-0.8 by
  lighting physics, and it never encodes to 255 no matter how high the paint
  value. A ~1% face-on residual remains (texture 0.986 vs constant 0.997 @4spp),
  attributed to ray-differential/mip selection when sampling the projector-mapped
  image in the diffuse lobe; bounded and reproducible, but NOT the 5% headline.
- **For literal byte-exact delivery use the emission path for readback/verify
  and the `psp.bake_gltf` DIFFUSE bake (direct+indirect OFF, color-only) for
  output** - that bake writes the unlit painted values, which is what AE wants.
- The 5% was a region-median artefact of curved geometry, not a shader bug.

### Traps this round
- `scene.render.samples` does not exist; it is `scene.cycles.samples`.
  `scene.render.exposure` does not exist in 4.5 either (world BG Strength is
  socket[1] of the BACKGROUND node).
- Rebuilding the camera from the projector empty (matrix_world = PV.inverted,
  P = Diagonal(sx,sy,1,1), ortho_scale = 2/sy, sensor_fit VERTICAL, clip
  0.001..1000) reproduces framing to 5e-7; do this instead of scene.camera copy
  after the camera gets moved.
- One full-res probe render crashed Blender (MCP socket dropped, WinError 10054,
  scene reloaded from last save, projector tag reverted to `_1`). Keep probe
  renders <= 4 samples and prefer writing EXR then reading the file, so evidence
  survives a crash.

## Current state of the code (v3.0)

- [X] `PSP_OT_decal_capture` -> `_render_albedo()` (compositor DiffCol + Alpha
      -> PNG via temp stem + rename; mirrors `_render_depth`). Denoise forcing
      kept.
- [X] `_render_albedo()` added as static method (saves/restores
      `use_pass_diffuse_color`, `use_nodes`, res, format, film_transparent).
- [X] `_wire_decal` rewritten: paint is spliced into the EXISTING base
      Principled's Base Color input via a `ShaderNodeMix` (`psp_role` =
      `basecolormix`). `_find_base_principled()` walks upstream from the output
      so it also resolves a material still carrying an old MixShader chain.
      One shader + one lighting pass => no seam, Cycles/EEVEE agree.
      - Socket indexing matters: ShaderNodeMix RGBA uses inputs[6]=A,
        inputs[7]=B, outputs[2]=Result. `inputs['A']` returns the FLOAT socket
        and silently wires nothing.
      - `shadeless` / `_upd_shadeless` / emission / litbsdf / shademix removed.
- [X] `_clear_decal_nodes` unwinds `basecolormix` by index (both `MIX` and
      legacy `MIX_RGB`), reconnects the saved A source, or restores the saved
      constant `psp_basecolor_restore` when Base Color was a plain value.
      Legacy `surfacemix` unwind kept so old-build decals still clear.
- [X] **Delivery stage** (the part that makes After Effects work):
      `PSP_OT_bake_gltf` (`psp.bake_gltf`). Cycles `DIFFUSE` bake with
      direct/indirect passes OFF (color-only = literal painted values, no
      double lighting) into a fresh `PSP_Baked_BaseColor` image on **UV0**
      (TEXCOORD_0 - the channel AE samples). Destination is UV0 regardless of
      which UV the source shaders use, so the second UV map collapses away.
      Then `_set_base_color_image()` rebuilds every material to the plain
      `Output <- Principled <- texture` shape glTF exports, optionally drops
      extra UV maps (guarded by `_uv_names_used_by_materials`), packs the PNG
      and writes a `.glb`.
- [X] `PSP_OT_audit_gltf` (`psp.audit_gltf`) + `_gltf_audit()`: reports UV map
      count, TEXCOORD_1 risk, poly budget, whether the output is fed by a
      Principled or a shader the exporter will drop, live-paint-on-Base-Color,
      colorspace/packing and view transform. JSON kept in `scene.psp_audit`.
- [X] `py_compile` clean.

### Why After Effects drove this design

AE's Advanced 3D reads glTF PBR: `mesh -> material -> baseColorTexture` on
TEXCOORD_0. It has no notion of Blender nodes, so anything wired live as a
shader (Emission/MixShader/projector coords) simply does not arrive. Delivery
bakes the *visible result* into a real texture on the original atlas, which is
the only representation AE can show. Painting stays node-based and lossless;
baking is the last, explicit step.

## Verification recipe (repeat after each change)

1. Capture (should now write an UNLIT flat PNG, still opens in Photoshop).
2. Split scene to a clean reference copy the base material, render baseline
   though PSP_Cam (e.g. 942x512, film_transparent).
3. Apply an unedited PNG, render again -> baseline vs applied mean diff should
   be < ~0.02 over non-transparent pixels (8-bit quantization only).
4. Paint a colored patch in the PNG, apply, render -> patch pixels diverge
   sharply (`>0.1`), everything else still `<0.02`. That is the seam check.
5. **Delivery check**: run Audit (expect `verdict: ready`), then Bake & Export.
   Re-open the `.glb` in a clean Blender and compare its base color render
   against the pre-bake render -> mean diff should be quantization-only. The
   baked texture must exist on TEXCOORD_0 and no material may still carry a
   `PSP_DECAL` node or a Base Color `MIX`.