# CAD Converter 1.0 (local install)

STEP / IGES / STL import for Houdini 22. Everything lives in this folder; nothing is installed system-wide.

## Install on a machine
Double-click `Install_CAD_Converter.bat` next to this folder in the release zip (see INSTALL.md). It copies this folder to
`Documents\houdini22.0\cad_converter` and `cad_converter.json` to `Documents\houdini22.0\packages\`.
The **CAD Converter** shelf (CAD Import, CAD UV, CAD Browser, CAD Setup) and the **CAD Converter 1.0** and **CAD UV 1.0** SOPs then appear in Houdini.

## First use on a machine
The first STEP/IGES import (or the **CAD Setup** shelf tool) checks for a supported system Python
(3.11 - 3.14, python.org build preferred) and offers to create the local runtime in `runtime\venv`
(downloads the Open CASCADE libraries, about 60 MB, or installs them from `wheels\` when the offline zip was used). If no supported Python is installed it tells you
how to get one. STL files need no runtime.

## Use
Shelf **CAD Import** -> pick a file -> it converts with a progress bar (Cancel stops it) -> packed parts.
Or Tab -> **CAD Converter 1.0** -> pick a file -> **Import**.
Units: millimetres (scale on the Output tab).

## What you get (1.0, organised import)
- **Organised hierarchy** (default): each assembly is grouped as Category / Custom family / Assemblies /
  `<product>_xN/<product>_NN`. Flat "bag of bodies" assemblies are split into major bodies, touching clusters
  and singles. Tick **Advanced > Keep CAD Hierarchy Exactly** to get the raw CAD tree instead.
  The `path` attribute holds the organised path, `cad_path` always holds the original CAD path.
- **Categories** come from name rules in `classify_rules.json` (bearings, fasteners, springs, hardware,
  straps, cables, electrical, wheels, purchased / custom part numbers). Edit it from
  **Parts > Edit Classification Rules**, then press **Re-organise**. Expect this naming list to grow.
- **Duplicates** (on by default, Advanced toggle): identical bodies are loaded once and instanced.
  `is_duplicate` and the report's `duplicate_of` say which master each copy uses.
- **Pivots** (Output tab, applies to all parts):
  CAD = the part's own CAD origin (a placed axis is kept, parts modelled at world 0 stay at 0);
  Bounding Box Centre; Rotation Axis (cylinders/cones/tori; falls back to box centre);
  Custom = X/Y/Z -100%..100% of the part's box, then press **Apply Anchor**.
  Geometry never moves; only packed pivots / instance points do.
- **Output**: Packed parts, Unpacked polygons, or **Report** (one point per body with name, path, category,
  status, error, triangles, size, duplicate_of, rotation-axis and origin flags - open it in the Geometry
  Spreadsheet).
- **Parts tab**: counts of parts, duplicates, triangles, categories and pivots; **Open CAD Browser**,
  **Export CSV Report** (`$HIP/<file>_cad_report.csv`).
- **CAD Browser** (shelf tool or Parts tab): a tree of everything imported with category, kind, count,
  triangles, size, duplicate-of and status; search and filters (failed, duplicates, rotation axis,
  at world origin, skipped); Isolate / Show All, Highlight, Frame, Skip / Unskip, Export CSV.

## Detection and extras (1.0.1)
- **Pivot Rules** (Output tab, multiparm, first match wins, else the global Pivot). Match by category (`Bearings`,
  `Fasteners*`), by path (`*/Wheels/*` or a group path; the CAD Browser's **Pivot Rule...** button fills it in), or by
  token: `@axis` `@origin` `@thin` `@open` `@dup` `@mirrored` `@hidden` `@all`; prefix `!` to exclude
  (e.g. `@axis | !@origin` = round parts not modelled at world 0). Each rule has its own pivot mode and custom anchor.
- **Classification rules in layers**: tool default `classify_rules.json`, then `$JOB/cad_classify_rules.json`,
  `$HIP/cad_classify_rules.json`, then Advanced > Rules File. A same-name category replaces the default
  (`"extend": true` adds keywords); new categories are checked first. **Parts > Create / Edit Scene Rules** starts one
  from `cad_classify_rules_example.json`.
- **Mirrored duplicates** (Advanced > Merge Mirrored Duplicates, off by default): left/right copies share one master
  through a mirrored transform; unpacked output fixes their winding. `mirrored` attribute marks them.
- **Thin sheets**: closed parts with mean thickness (2 x volume / area) under Advanced > Thin Sheet Below (3 mm) and
  under 3 % of their size get `thin_sheet` / `thickness_mm`. Open surfaces are reported separately.
- **Hidden parts**: Parts > **Analyse Hidden Parts** casts 26 rays from samples on every placed part. A sample is
  visible if a ray travels Open Space (% of the assembly size, default 10 %) without meeting another part
  (0 = must leave the whole assembly). Gives `visibility` (0-1) and `hidden`; Advanced > Skip Hidden Parts leaves them out;
  the CAD Browser has a Hidden filter. Uses the parts currently loaded.
- **CAD edges as curves**: Output > CAD edges (curves): sharp + open, all, or open-only B-rep edges as polylines,
  placed like the parts, with the same attributes plus `edge_kind`.
- **IGES**: loose trimmed surfaces are sewn into shells before meshing (Source > Sew Loose Surfaces, on).
- Normals (and `surf_axis` / `surf_origin`) now rotate with each placed copy.

## CAD UV 1.0 (texture UVs, separate node)
A second SOP that never runs by itself: select the converter, click **CAD UV** on the shelf, pick hero parts
(**Pick Hero Parts...**, **Suggest**, or the CAD Browser's **UV Hero** button), choose a layout (0-1 per texture set,
0-1 per part, or UDIMs at one texel density) and press **Generate UVs**. A background hython job (`uv_job.py`, parallel
workers, low priority) unwraps and packs the heroes; non-hero parts keep real-world UVs in a simple texture set.
Results are cached per settings; **Show UV Layout** and **UV Checker on Parts** inspect them in the viewport.
Output attributes: `uv`, `uv_hero`, `texture_set`, `udim`. See `docs/GUIDE.md` in the repository for the full workflow.

## Folder
- `houdini/otls/cad_converter.hda` - the converter SOP (rebuilt by `cad_converter.build_hda.build()`)
- `houdini/otls/cad_uv.hda` - the CAD UV SOP (rebuilt by `cad_converter.build_hda.build_uv()`)
- `houdini/scripts/python/cad_converter/` - runtime setup, format detection, loader, organiser, callbacks, CAD Browser;
  `uvtool.py` (CAD UV node logic) and `uv_job.py` (the background UV job)
- `houdini/toolbar/cad_converter.shelf` - shelf tools (CAD Import, CAD UV, CAD Browser, CAD Setup)
- `houdini/python_panels/cad_browser.pypanel` - the CAD Browser panel
- `classify_rules.json` - default category / naming rules; `cad_classify_rules_example.json` - template for project overrides
- `wheels/` - (offline zip only) bundled Open CASCADE + numpy packages for Python 3.11 - 3.14
- `converter/cad_convert.py` - the converter (runs in `runtime/venv`, never inside Houdini)
- `runtime/` - per-machine Python environment + setup log
