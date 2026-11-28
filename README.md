# PS Projection Paint

**Paint on your 3D model in Photoshop. The paint lands pixel-for-pixel where you painted it.**

A Blender add-on for texture artists who already know Photoshop. No UV unwrapping marathon,
no texture-atlas math, no smearing. Capture the view, paint over the PNG, hit Apply — the
paint is projected back through the exact same camera matrix it was captured with.

- **Blender:** 4.5.0+
- **Panel:** `3D View → Sidebar (N) → PS Paint`
- **Category:** Paint
- **License:** MIT

---

## Why this exists

Blender's built-in *project paint* bakes into the **UV atlas**. That has two nasty
consequences:

1. **It smears** whenever UV density is uneven — dense areas stay sharp, sparse areas turn
   into mush.
2. **It ignores `Mapping` nodes.** On a material with a 16× UV scale, the paint lands in a
   tiny corner of the texture while the shader reads the whole thing. You paint a stripe,
   the model gets a speck.

PS Projection Paint never touches the UV atlas. **Nothing is baked during authoring.** Your
textures and UVs are untouched. The paint lives in shader nodes tagged `PSP_DECAL`, and
*Remove Paint* strips them cleanly. Verified at ~99.8 % recall with identical bounding boxes
between the painted PNG and the applied result.

---

## How it works

```
Blender viewport  ──orthographic camera render──►  capture.png  ──►  Photoshop
                                                                       │  paint + save
Blender shader    ◄──same camera matrix (projector)──  paint.png  ◄────┘
```

1. The add-on renders the model through an orthographic camera — **unlit albedo only**
   (Diffuse Color pass), so what you see is what the shader actually samples.
2. You paint over that PNG in Photoshop on a transparent layer.
3. On Apply, the painted image is fed back through a projector empty rebuilt from the *same*
   camera matrix, and spliced into the **existing** Principled BSDF's Base Color via a Mix
   node. One shader, one lighting pass → **no seam is possible by construction**.

Because the paint is a live shader node and not a bake, you can keep tweaking it after
applying, and removing it leaves your original material exactly as it was.

---

## Install

1. Download `ps_projection_paint.py`.
2. In Blender: `Edit → Preferences → Add-ons → Install…` and pick the file.
3. Enable **PS Projection Paint**.
4. Open the panel: `3D View → N → PS Paint`.
5. Click **Set Photoshop as Image Editor** (or set it yourself in
   `Preferences → File Paths → Image Editor` → point at `Photoshop.exe`).

Without step 5, *Capture* still works but opens the PNG in your default image viewer instead
of Photoshop.

---

## Quickstart

| Step | What you do | What happens |
|---|---|---|
| **1. Capture the view** | Aim the viewport exactly how you want to paint. Press **Capture View**. Pick a resolution. Use orthographic (`Numpad 5`) for an exact match. | Writes `capture.png`, hands it to Photoshop, and forces the viewport to Rendered shading with the scene's flat even world. |
| **2. Paint** | In Photoshop add a **new transparent layer**, paint on it, hide the background layer, **Ctrl+S**. | Keep the background hidden — the add-on uses the alpha channel to know what to apply. |
| **3. Apply** | Press **Apply Painted PNG**. | The paint is projected onto the model where you painted it. |
| **4. Other side** | Rotate the model, capture again, paint, apply. | Both sides stay. Every capture gets its own tag, projector, decal image and depth image. |

> **Tip — paint one side at a time.** Each capture is immutable once applied: sides are
> copied to their own `paint_<tag>.png` / `depth_<tag>.exr` in the `psp_decals` folder, so a
> later capture can never overwrite or swap an earlier side's paint — even after saving and
> reopening the `.blend`.

---

## Features

- **Pixel-exact projection** — orthographic camera render, not the UV atlas.
- **Colour fidelity** — the scene gets an even world and the viewport is forced to Rendered
  shading with *scene* world/lights (not the studio HDR), so the capture, the viewport and
  the applied result all share one lighting. Specular is zeroed while paint is applied so
  dark areas don't wash out.
- **Multi-side painting** — decals stack via nested Mix nodes, each with its own immutable
  files.
- **Flatten rescue** — flattened your PNG (no alpha)? The add-on can recover the painted
  region by diffing against the capture.
- **Occlusion control** — a depth gate stops paint bleeding onto the far side of the model
  or onto surfaces that were hidden at capture time.
- **Colour checker** — `Check Paint Colours` reports the dominant painted hex, whether your
  *Expected Colour* is present, the closest match, and warns if the PNG carries a non-sRGB
  profile (a Hue/Saturation adjustment layer will silently shift your hex — this catches it).
- **Diagnostics** — `Diagnose Paint Target` reports texel budget, Mapping-node scale issues
  and paint-vs-density warnings before you waste a session.
- **Clean removal** — `Remove Paint` unwinds every tagged node and restores your original
  Base Color source.
- **glTF / After Effects delivery** — see below.

---

## Options

| Option | Default | What it does |
|---|---|---|
| `interpolation` | Closest | Texture filtering for the decal. `Closest` keeps edges hard. |
| `no_specular` | On | Zero the specular level while paint is applied (prevents washed-out darks). |
| `use_occlusion` / `occlude_bias` | On | Depth-write occlusion — stops back-face bleed. |
| `facing_tol` | — | Angle tolerance for "this face was visible at capture time". |
| `derive_alpha` / `alpha_tol` | Off | Recover the painted area when the PNG has no alpha. |
| `expect_hex` | — | The colour you intended to paint; used by the checker. |
| `replace_existing` | Off | Replace a previous capture's paint instead of stacking. |
| `flat_capture` | Off | Capture with a flat/even look instead of the albedo pass. |

Most options can be changed **live** after applying — no need to re-apply.

---

## Step 4 — Delivering to After Effects

After Effects' Advanced 3D reads glTF PBR: `mesh → material → baseColorTexture` on
`TEXCOORD_0`. It has no concept of Blender shader nodes, so a live projector node simply
does not arrive in AE.

The **Deliver** panel solves that:

1. **Audit for After Effects** — reports UV-map count, `TEXCOORD_1` risk, poly budget, whether
   any material is fed by something the exporter will drop, and the view transform.
   Verdict should read `ready`.
2. **Bake & Export for After Effects** — runs a Cycles `DIFFUSE` bake with direct *and*
   indirect passes **off** (colour-only = the literal painted values, no double lighting)
   into a fresh `PSP_Baked_BaseColor` image on **UV0**, rebuilds every material to the plain
   `Output ← Principled ← texture` shape glTF expects, and writes a packed `.glb`.

Authoring stays node-based and lossless; baking is the last, explicit step.

---

## Troubleshooting

| Symptom | Cause / fix |
|---|---|
| Paint looks darker in Photoshop than in Blender | Expected — the capture is unlit albedo, the viewport is lit. Use `shadeless`-style comparison or trust the applied result. |
| Painted hex isn't the hex you typed | Something in Photoshop shifted it (Hue/Sat layer, Vibrance, non-Normal blend mode, wrong swatch). Run **Check Paint Colours** with *Expected Colour* set. |
| The viewport looks right but the render is off | The viewport may be using a studio HDR. The add-on forces `use_scene_world` / `use_scene_lights`; if you changed it manually, re-run Capture. |
| Second Apply wiped the first side | Not possible on v2.1+ — each side writes its own immutable files. Check `psp_decals/` for `paint_<tag>.png`. |
| Paint bleeds onto the back of the model | Enable `use_occlusion`, raise `facing_tol` downward, or capture from a more head-on angle. |
| `Capture` opens an image viewer, not Photoshop | Set `Preferences → File Paths → Image Editor` to `Photoshop.exe`, or press **Set Photoshop as Image Editor**. |

---

## Repo layout

```
ps_projection_paint.py   the add-on (single file, ~85 KB)
DEVNOTES.md              engineering log: every bug, measurement and dead end
tools/                   probe scripts used to prove the pipeline (colour, encoding, depth)
```

`DEVNOTES.md` is worth a read if you want to modify the add-on — it documents the exact
socket indices, colour-space gotchas and the measured error budgets, so you don't have to
rediscover them.

---

## Compatibility

- Blender **4.5.0+** (developed and tested on 4.5.9).
- Cycles and EEVEE Next both render the result identically (single lighting pass).
- Photoshop is not strictly required — any editor that saves PNG with alpha works. The
  *Capture → open editor* hand-off uses Blender's Image Editor preference.

## License

MIT — see [LICENSE](LICENSE).
