# CAD Converter for Houdini

Bring STEP, IGES and STL assemblies into Houdini 22 as organised, named, instanced parts, then give the parts that matter texture-ready UVs.

The toolkit has two nodes:

- **CAD Converter** meshes the CAD file with Open CASCADE in a separate process. It then organises the hierarchy into categories, finds duplicate and mirrored parts, sets pivots, and flags thin, open and hidden parts.
- **CAD UV** unwraps and packs the hero parts you choose. Every other part keeps simple real-world UVs. UVs are only made when you press **Generate UVs**, by a background job, so the scene never stalls while you work.

There is also a **CAD Browser** panel to inspect, filter, isolate and tag every imported part.

## Features

**Import**

- STEP and IGES through Open CASCADE (OCP), plus STL. Quality presets go from Draft (0.5 mm) to Fine (0.02 mm), or you can set your own.
- Conversion runs out of process and is cached per file and quality. Reopening a scene costs seconds, not minutes.
- **Organised hierarchy**: parts are grouped into categories (Bearings, Fasteners/Bolts, Springs and so on) by editable regex rules, layered from the tool default, `$JOB`, `$HIP` and a per-node file.
- **Duplicates and mirrored duplicates** are loaded once and instanced as packed primitives. Mirrored copies get correct winding when unpacked.
- **Pivots**: CAD origin, bounding-box centre, rotation axis or a custom anchor. Per-part **pivot rules** match by category, path or token (`@axis`, `@thin`, `@hidden` and more).
- **Detection**: thin sheets, open surfaces and hidden parts (ray-based visibility analysis).
- **Output**: packed parts, unpacked polygons, a one-point-per-part report, or CAD edges as curves.

**UVs (CAD UV)**

- Hero-only unwrapping. Pick heroes from a tree, with **Suggest** (by size), or from the CAD Browser. Fasteners, springs and other small hardware get simple UVs and a separate texture set.
- Real-world scaled UVs with seams on hard edges and fillets merged. An optional high-quality unwrap uses Conformal or Angle-based flattening.
- Layouts:
  - one 0-1 tile per texture set (by category or assembly group)
  - one 0-1 tile per part
  - UDIMs at one texel density
- Copies share their master's UVs by default, or you can give every copy unique UVs.
- Optional even remesh of heroes for displacement work.
- The background job runs with parallel workers, low priority, a configurable number of cores left free, resume after failure, and cached results per settings.
- In-viewport inspection: a flat UV-tile layout and a checker on the parts.
- Output attributes: `uv`, `uv_hero`, `texture_set`, `udim`. Ready to export to Cinema 4D, Maya or Houdini.

## Requirements

- Windows 11, 64-bit (Windows 10 should work but is untested)
- Houdini 22.0. An Indie licence is enough; see [Licence notes](#licence-notes).
- 64-bit Python 3.11 to 3.14 from python.org. It is used only to build the converter's private environment; Houdini's Python is not touched.
- Internet access once, to download the Open CASCADE libraries (about 60 MB). An offline package is available from the Releases page.

STL import needs no Python setup.

## Install

1. Download this repository (**Code > Download ZIP**, or `git clone`) and unzip it.
2. Run Houdini 22.0 once if you have never started it on this machine, then close it.
3. Double-click `Install_CAD_Converter.bat`. It copies `cad_converter` into `Documents\houdini22.0\cad_converter` (or into `HOUDINI_USER_PREF_DIR`) and adds a package file to `Documents\houdini22.0\packages`.
4. Start Houdini, click **+** on the shelf bar, then **Shelves > CAD Converter**.
5. Click **CAD Setup** once, or just import a STEP file, to build the runtime.

Full details are in [docs/INSTALL.md](docs/INSTALL.md).

## Quick start

1. In a Geometry object, click **CAD Import** and choose a STEP, IGES or STL file. Save the scene, then press **Import**.
2. Open the **CAD Browser** to check categories, duplicates and flags.
3. With the converter selected, click **CAD UV**. Press **Suggest** (or pick heroes), then **Generate UVs**.
4. Tick **Show UV Layout** to see the packed tiles, then untick it before exporting.

The full workflow, with every parameter, timings and troubleshooting, is in [docs/GUIDE.md](docs/GUIDE.md).

## Repository layout

```
Install_CAD_Converter.bat      Windows installer (copies cad_converter/ into Houdini prefs)
cad_converter/                 the Houdini package, installed as-is
  cad_converter.json           package file (copied to houdini22.0/packages)
  classify_rules.json          default category rules
  converter/                   out-of-process converter (runs in runtime/venv)
  houdini/otls/                cad_converter.hda, cad_uv.hda
  houdini/scripts/python/cad_converter/
                               loader, organiser, UI callbacks, CAD Browser,
                               CAD UV tool + background job, HDA build script
  houdini/toolbar/             CAD Converter shelf
  houdini/python_panels/       CAD Browser panel
docs/                          install guide and workflow guide
```

## Licence notes

- The HDAs in `houdini/otls` were saved from Houdini Indie (limited commercial). If you use Houdini FX or Core, rebuild them from source in a Houdini Python shell after installing:

  ```python
  import cad_converter.build_hda as b
  b.build()      # cad_converter.hda
  b.build_uv()   # cad_uv.hda
  ```

- Third-party libraries are not included in this repository. They are downloaded into the per-machine runtime on first setup:
  - [OCP / cadquery-ocp](https://github.com/CadQuery/OCP), Python bindings for [Open CASCADE Technology](https://dev.opencascade.org/) (OCCT is LGPL 2.1 with an exception)
  - [NumPy](https://numpy.org/) (BSD)

  Check each project's licence for your use.

## Status

This is version 1.0. It has been tested on assemblies of up to about 9 M placed triangles. Much larger files have not been benchmarked yet.
