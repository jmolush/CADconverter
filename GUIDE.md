# CAD Converter + CAD UV: workflow guide

This guide covers the full workflow: importing a CAD assembly with **CAD Converter**, then giving the hero parts texture-ready UVs with **CAD UV**. For installation, see [INSTALL.md](INSTALL.md).

## Overview

| Piece | What it does | Where it runs |
| --- | --- | --- |
| **CAD Converter 1.0** (SOP + CAD Import shelf tool) | Reads the CAD file, meshes every part, organises the hierarchy, finds duplicates, sets pivots, flags thin, open and hidden parts | Meshing runs in a separate background Python process; the node only reads the cached result |
| **CAD UV 1.0** (SOP + CAD UV shelf tool) | Lays out UVs for the hero parts you pick; everything else gets simple UVs for tiling or triplanar materials | A separate background Houdini (hython) job with up to 4 parallel workers, started only when you press Generate UVs |
| **CAD Browser** (panel + shelf tool) | Lists every imported part with category, size, duplicates and flags; isolate, highlight, skip, set pivot rules, pick UV heroes | Inside Houdini |
| **CAD Setup** (shelf tool) | Builds the converter's local Python runtime, once per machine | Inside Houdini |

The converter and the UV job never run inside the Houdini session, so a long conversion or layout does not freeze the interface.

## Workflow 1: import with CAD Converter

1. **Create the node.** Inside a Geometry object, click **CAD Import** on the shelf, or press Tab and choose **CAD Converter**.
2. **Pick the file and quality (Source tab).** Set **CAD File** to a STEP (.stp/.step), IGES (.igs/.iges) or STL file. Choose **Quality**: Draft (0.5 mm, 30°), Medium (0.1 mm, 20°), Fine (0.02 mm, 10°) or Custom. Turn on **Sew Loose Surfaces** for IGES files made of loose faces, and **Repair Geometry** only for files that fail.
3. **Save the scene, then press Import.** Conversion runs in a separate process, so Houdini stays usable. **Status** shows progress, and **Open Log** shows the details. The result is cached per file and quality, so reopening the scene or changing output settings does not convert again.
4. **Set the output (Output tab).** Choose **Output**: Packed parts (instanced, lightest, best for layout), Unpacked geometry, Report (one point per part) or CAD edges (curves). **Scale** 1 means millimetres. Set the default **Pivot**, and add **Pivot Rules** for parts that need a different pivot (first match wins). The attribute toggles add CAD face ids, surface types, normals, raw CAD surface parameters and CAD colours.
5. **Check the parts (Parts tab).** The summary shows parts, duplicates, triangles, categories and detection results. Parts are grouped into categories (fasteners, springs, panels and so on) by the classification rules. Mirrored duplicates are merged into shared masters, and thin sheets and open surfaces are flagged. **Analyse Hidden Parts** marks parts that cannot be seen from outside the assembly. **Edit Default Rules** and **Create / Edit Scene Rules** change the classification, and **Re-organise** applies the change without converting again.
6. **Browse.** **Open CAD Browser** lists every part with its category, copy count, triangle count and flags (Mirrored, Thin, Open, Hidden), with a filter for each flag. Selecting rows highlights the parts in the viewport. **Pivot Rule...** adds a pivot rule from the selection, and **UV Hero** marks the selection for CAD UV (see Workflow 2).
7. **Advanced tab.** This tab holds the duplicate detection, mirrored merging, thin-sheet threshold, **Skip Hidden Parts**, an extra **Rules File**, the cache folder, worker processes and the per-part time limit. **Set Up / Check Runtime** does the same as the CAD Setup shelf tool.

## Workflow 2: UVs with CAD UV

CAD UV is a separate node that never runs on its own. It only reads finished UV results, and new ones are made when you press **Generate UVs**. They are built by a background process, so Houdini stays responsive.

1. **Add the node.** Select the CAD Converter node and click **CAD UV** on the shelf. A CAD UV node is wired below it with **CAD Converter** filled in. You can also add it from the Tab menu and set **CAD Converter** by hand.
2. **Choose hero parts.** Only hero parts get the full unwrap and pack. Every other part (bolts, fasteners, springs, small brackets) keeps simple real-world UVs and goes into the **Other Parts Texture Set** (default `simple`), ready for a tiling material. There are three ways to pick heroes:
   - **Pick Hero Parts...** opens a tree of categories and parts.
   - **Suggest** picks the large, non-hardware parts above **Suggest: Min Size** (default 10% of the assembly).
   - In the **CAD Browser**, select rows and press **UV Hero**. This creates a CAD UV node if there isn't one.

   **Heroes** shows the count and triangle total. **Clear** empties the list. With no heroes set, every part is unwrapped, which is much slower.
3. **Set the layout.**
   - **Layout**: one 0-1 tile per texture set (default), one 0-1 tile per part, or UDIMs at one texel density.
   - **Texture Set By**: category or first-level assembly group.
   - **Texture Resolution** (default 4K) and **Padding** (default 16 px).
   - **Rotation**: axis-aligned keeps CAD directions straight; rotating 90° packs tighter.
   - For UDIMs, **Texel Density** either fits into a number of tiles (default 10) or uses a fixed px/mm.
4. **Optional quality settings.**
   - **High-Quality Unwrap** (off by default) re-cuts seams and flattens with Conformal (recommended) or Angle-based. Default UVs are already real-world scaled, with seams on hard edges and fillets merged.
   - **Unique UVs per Copy** gives every placed copy its own space. By default, copies share their master's UVs.
   - **Even Tessellation (Remesh)** rebuilds hero meshes (those matching **Apply To**) with even edges for displacement. Edge length is a percentage of part size, clamped by **Min Edge** and **Max Edge**. It is the slowest option.
5. **Save the scene, then press Generate UVs.** The job runs in the background. **Status** shows the stage and percentage, **Cancel** stops it, and **Open Log** shows the details.
   - Results are cached per converter result and settings, so switching back to earlier settings is instant.
   - **Regenerate** forces a fresh run.
   - If a run fails or is cancelled, pressing **Generate UVs** again resumes from the finished stages.
   - **Background Workers** (default 4), **Leave Cores Free** (default 4), **Low Priority Job** and **Packing Precision** (512, 1024 or 2048) control how hard the job uses the machine.
6. **Inspect.**
   - **Show UV Layout** lays every hero texture set out flat in the viewport as UV tiles, sized by **Tile Size in Viewport** and arranged by **Sets per Row**.
   - **UV Checker on Parts** puts a checker on the 3D parts.
   - For a textured view, append a Labs **Visualize UVs** node.

   Untick both options before exporting.
7. **Use the output.** **Output** is Packed parts or Unpacked geometry. Each primitive carries:
   - `uv` (vertex)
   - `uv_hero` (1 for heroes)
   - `texture_set` (the material or texture set name)
   - `udim` (in UDIM layout)

   Assign materials by `texture_set`, then export as Alembic, USD or FBX for Cinema 4D, Maya or Houdini rendering.

## Timings and caches

These times were measured on a benchmark assembly: 372 unique parts, 541 placed copies, 7.0 M triangles loaded and 9.2 M placed, on a 64-core workstation with an Indie licence.

| Step | Time |
| --- | --- |
| STEP conversion, Medium quality (first time only) | 81 to 108 s |
| Reopen or change output settings (cached) | a few seconds |
| Analyse Hidden Parts | 11 s (125 of 541 hidden) |
| CAD edges (curves) | 1.4 s |
| UVs, whole assembly, 4 workers | 72 s (385 s single process) |
| UVs, 33 hero parts (2.4 M triangles) | 60 s |
| UVs, heroes with High-Quality Unwrap | 80 s |
| UVs, heroes with Even Tessellation | about 7 minutes |
| Resume after a failed run | about 13 s |
| Generate preparation (before the job starts) | 4 to 6 s |
| Show UV Layout, first cook | 10 to 14 s |

### Caches

- Conversions are cached under the **Cache Folder** (Advanced tab; `$HIP/cad_cache` by default), one folder per file and quality. The benchmark used 575 MB.
- UV results are cached under `<conversion cache>/uv/<key>`, one folder per settings combination, at 90 to 380 MB each. Old result folders can be cleared when disk space matters, and they are rebuilt on the next **Generate UVs**.
- Temporary job inputs go in the system temp folder and are removed when a job succeeds.

## Troubleshooting and known limits

- **Show UV Layout shows nothing new.** This view needs a finished UV result for the current settings. Check **Status**. If it isn't DONE, press **Generate UVs** and wait for it to finish. Changing any layout setting needs a new result.
- **Status says FAILED.** Press **Open Log** to see why, then press **Generate UVs** to resume. Finished stages are kept.
- **Workers refused by the licence.** The job falls back to fewer processes, or to one. It is slower but still finishes.
- **Houdini feels slow during a job.** Raise **Leave Cores Free**, keep **Low Priority Job** on, or lower **Background Workers**.
- **STL files.** These carry triangles only, with no CAD faces, surface types or assembly names. Categories, hard-edge seams and hero picking have much less to work with than for STEP or IGES.
- **Shelf, CAD Browser or Tab entries missing after an install.** Restart Houdini. If they are still missing, check that `packages\cad_converter.json` exists in the preferences folder.
- **The first STEP import fails straight away.** Run **CAD Setup** and read its log. The usual causes are Python not on PATH or no internet access (use the offline zip).
- **Very large files.** Assemblies much bigger than the benchmark have not been tested yet. Use Draft quality first, turn on **Skip Hidden Parts**, and keep hero lists short.
- **Exporting.** Untick **Show UV Layout** and **UV Checker on Parts** before writing caches or exports. Otherwise the flat layout or checker colours are exported too.
