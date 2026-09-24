# PS Projection Paint (Photoshop -> Blender, pixel exact)

Blender addon that lets you paint on your model in **Photoshop** and have the paint
land **pixel-for-pixel** where you painted it. No UV atlas, no resampling, no smearing.

- **Version:** 2.1.0
- **Target:** Blender 4.5.0
- **Panel location:** `3D View > Sidebar (N) > PS Paint`
- **Category:** Paint

## What it is

The workflow: capture the view, paint in Photoshop, apply. The addon renders the
model through an orthographic camera, hands you the PNG, you paint over it, and
the result is sampled back through the exact same camera matrix. Painted pixels
land on the pixels you painted (verified at ~99.8% recall).

### Why this exists

Blender's built-in *project paint* bakes into the **UV atlas**, which:
- smears badly whenever UV density is uneven, and
- silently ignores `Mapping` nodes, so with a 16x UV scale the paint lands in a
  tiny corner of the texture while the shader reads the whole thing.

**PS Projection Paint never touches the UV atlas.** Nothing is baked — your
textures and UVs are never modified. The paint lives in shader nodes tagged
`PSP_DECAL`, and *Remove Paint* strips them cleanly.

## Workflow (3 steps, all in the panel)

1. **Capture the view** — aim the viewport at the part you want to paint exactly as
   you want to see it. Zoom and pan become part of the capture. Pick a resolution;
   use an orthographic view (Numpad 5) for an exact match. Capture hands the PNG to
   Photoshop and switches the viewport to Rendered even lighting so what you paint
   on is what you see and what gets applied — colour-exact.
2. **Paint in Photoshop** — add a **new transparent layer**, paint on it, hide the
   background layer, then **Save (Ctrl+S)** as PNG.
3. **Apply it to the model** — the painted PNG lands where you painted it. Paint one
   side, Apply, rotate, paint the other side — **both stay** (multi-side painting).

After applying you can live-tweak strength, shadeless, colour-exact mode, etc. from
the **Options** panel (no need to re-apply).

## Features

- **Pixel-exact projection** via an orthographic camera render, not the UV atlas.
- **Colour fidelity** — an even world is assigned to the scene and the viewport is
  forced to Rendered shading, so viewport, capture PNG and Apply share one lighting.
- **Multi-side painting** — every capture gets its own tag, projector empty, decal
  image and depth image; decals stack via nested MixShader surface mixes.
- **Per-side immutable files** — on Apply each side is copied to its own
  `paint_<tag>.png` / `depth_<tag>.exr` in the `psp_decals` folder, so a later
  capture can never overwrite or swap an already-applied side's paint — even after
  saving/reopening the blend file.
- **Flatten rescue** — if you flattened the PNG (no alpha), the addon can recover the
  painted area by comparing against the capture.
- **Occlusion control** — stop paint bleeding onto the far side of the model or onto
  surfaces hidden at capture time.
- **Diagnostics** — a built-in analyser reports texel budget, Mapping-node scale
  adjustments, and paint-vs-density warnings.
- **Clean removal** — `Remove Paint` strips every tagged decal node cleanly.

### Options

| Option | What it does |
|---|---|
| `shadeless` | Ignore lighting so painted colours render exactly as picked |
| `force_standard_view` | / |
| `interpolation` | Texture interpolation for the decal |
| `flat_capture` | / |
| `replace_existing` | Replace prior captures' paint |
| `use_occlusion` / `occlude_bias` | Depth-write occlusion to stop back-face bleed |
| `facing_tol` | Angle tolerance for visible-on-capture faces |
| `derive_alpha` / `alpha_tol` | Recover paint area when the PNG was flattened |

## Setup

- Point **Preferences > File Paths > Image Editor** at `Photoshop.exe` (`psp.open_prefs`
  opens it for you). Without this, Capture falls back to the default PNG viewer.
- Install via `Edit > Preferences > Add-ons > Install...` (single `.py` file).

## Files

```
ps-projection-paint/
├── ps_projection_paint.py   # the addon (v2.1.0, Aug 8 2026)
└── README.md
```

Other copies found on this machine (not the project folder):
- `C:\Users\ubaid_i2c\Documents\ps_projection_paint.py` — older working copy (Aug 4, 74 KB)
- `C:\Users\ubaid_i2c\AppData\Roaming\Blender Foundation\Blender\4.5\scripts\addons\ps_projection_paint.py`
  — installed copy (Aug 8, 85 KB, the newest — this is the one this project was seeded from)

## Source notes

- The header comment in `ps_projection_paint.py` documents two hard bugs that shaped
  the code: the **colour-fidelity** fix ("Blender != Photoshop") and the
  **multi-side painting** fix ("second Apply wipes the first").
- Every capture gets unique datablocks via a monotonic tick counter (`_PSP_TICK`,
  resuming above any tick already present in a saved file).