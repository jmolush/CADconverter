# CAD Converter 1.0 — Installing on a new machine

Imports STEP, IGES and STL into Houdini 22. Everything runs locally on the machine; nothing is shared over the network
and nothing is installed system-wide apart from Python.

Time needed: about 10 minutes, most of it the Python install.

---

## What you need

| Need | Why |
|---|---|
| Windows 11 (64-bit) | the platform this build is tested on (Windows 10 should work but is untested) |
| Houdini 22.0 | the SOP and shelf are built for it |
| Python 3.11, 3.12, 3.13 or 3.14 (64-bit) | runs the CAD converter outside Houdini |
| Internet access to **pypi.org** for the first setup (not needed with the offline zip) | downloads the Open CASCADE CAD libraries once (~60 MB download) |
| ~300 MB free disk in your Documents folder | the converter's Python environment (~250 MB) |
| This repository (**Code > Download ZIP**, or `git clone`), or a zip from the Releases page | the tool itself |

STL files work without Python; STEP and IGES need it.

---

## Step 1 — Run Houdini 22 once, then close it

This creates your Houdini preferences folder:

    C:\Users\<you>\Documents\houdini22.0

If that folder already exists, skip this step.

## Step 2 — Install Python (skip if you already have 3.11 – 3.14)

1. Check what is installed: open **Command Prompt** and run

        py -0p

   If it lists a 3.11, 3.12, 3.13 or 3.14 version, you are done with this step.
   ("py is not recognized" or only older versions listed means you need to install one.)
2. Go to **https://www.python.org/downloads/windows/** and install the latest **Python 3.14** (or 3.13),
   **64-bit**, with the default options (a per-user install is fine; no admin rights needed).
   - If you use the Python Install Manager, the command is:  `py install 3.14`
   - The Microsoft Store version also works, but the python.org version is preferred.
3. Run `py -0p` again to confirm it shows up.

Do **not** point anything at Houdini's own Python - the tool deliberately uses a separate one.

## Step 3 — Install the tool (double-click)

Download this repository (**Code > Download ZIP**, then unzip it, or `git clone` it). For machines without internet,
download `cad_converter_1.0_offline.zip` from the Releases page instead. Either way you get:

    <download folder>\
        Install_CAD_Converter.bat   ← double-click this
        cad_converter\              the tool (with cad_converter.json, the package file)

**Double-click `Install_CAD_Converter.bat`.** It copies the `cad_converter` folder into your Houdini 22.0 preferences
folder (`Documents\houdini22.0\cad_converter`) and the package file into `Documents\houdini22.0\packages\`.
Nothing else on the machine is touched. Running it again updates an existing install (your Python runtime is kept;
an edited default rules file is kept as `classify_rules.previous.json`).

Manual alternative: copy the `cad_converter` folder into `Documents\houdini22.0\` and
`cad_converter\cad_converter.json` into `Documents\houdini22.0\packages\` (create `packages` if needed).

You should end up with:

    Documents\houdini22.0\
        packages\cad_converter.json
        cad_converter\README.md
        cad_converter\converter\...
        cad_converter\houdini\...

## Step 4 — Start Houdini and check it loaded

1. Start Houdini 22.
2. Shelf: click the **+** at the right end of the shelf tabs → **Shelves** → tick **CAD Converter**.
   The shelf has four tools: **CAD Import**, **CAD Browser**, **CAD UV** and **CAD Setup**.
3. Tab menu: inside a Geometry node, press Tab and type `CAD` — **CAD Converter 1.0** should appear.

If neither appears, see Troubleshooting below.

## Step 5 — First-time setup (once per machine)

Click **CAD Setup** on the shelf (or just do your first STEP/IGES import - it asks automatically).

- It finds your Python and asks to create the local environment in
  `Documents\houdini22.0\cad_converter\runtime\venv`. Click **Set up**.
- It downloads and installs the CAD libraries. A progress bar shows the steps; it usually takes
  **15 – 60 seconds** depending on your connection.
- When it finishes you get **"CAD Converter runtime is ready"**.

If it says no supported Python was found, go back to Step 2.

## Step 6 — Import a file

**Save your hip file first** - converted data is cached next to it in `$HIP\cad_cache`.

1. Shelf → **CAD Import** → pick a `.step` / `.stp` / `.iges` / `.igs` / `.stl` file.
2. A progress bar shows the conversion (part counts). **Cancel** stops it.
3. You get a new Geometry object `CAD_<filename>` with packed, named parts.

Or: Tab → **CAD Converter 1.0** inside any Geometry node → pick the file → **Import**.

Useful settings on the node:

| Tab | Setting | Notes |
|---|---|---|
| Source | Quality | Draft / Medium (default) / Fine / Custom. Changing it and pressing Import converts again; going back to a previous setting reuses its cache instantly. |
| Source | Repair Geometry | slower; for broken CAD |
| Source | Status / Open Log | result summary; the log for anything that failed |
| Output | Output | Packed parts (default), Unpacked geometry, or Report (one point per part with status / errors) |
| Output | Path Filter | e.g. `*/Bracket*` to load only matching parts |
| Output | Scale | 1 = millimetres (CAD units). 0.1 = centimetres, 0.001 = metres |
| Advanced | Worker Processes | parts converted in parallel (default 16) |
| Advanced | Time Limit per Part | a part that takes longer is skipped and listed in the report |

What comes in: part names and assembly paths (`name`, `path`), CAD face ids (`cad_face`), surface types (`surf_type`),
normals and surface UVs, and edge groups `cad_hard` (sharp CAD edges) and `cad_open` (open boundaries).

---

## Troubleshooting

| Problem | Fix |
|---|---|
| CAD Browser opens empty | Restart Houdini once after installing (panels load at startup); the Parts tab button also loads it on demand. |
| Shelf / Tab menu entry missing | Check the two files are in the right places (Step 3). The JSON must be directly in `houdini22.0\packages\`, not in a subfolder. To see what Houdini loads, start it from a Command Prompt after `set HOUDINI_PACKAGE_VERBOSE=1`. |
| "No supported Python found" | Install Python 3.11–3.14 (Step 2), then click **CAD Setup** again. |
| Setup failed | Read `cad_converter\runtime\setup.log`. A network error means pypi.org is blocked - ask IT to allow it, or install on a machine that has access (see "Offline machines"). |
| Setup got stuck or you want a clean redo | Close Houdini, delete `cad_converter\runtime\venv` and `cad_converter\runtime\state.json`, start Houdini, click **CAD Setup**. |
| Import says FAILED | Click **Open Log**. Individual parts that fail are skipped and listed under Output → Report; the rest still import. |
| Houdini became slow during import | The conversion runs in separate processes; lower **Worker Processes** on very large files (700 MB +). |
| File not recognised | The format is detected from the file contents. Only STEP, IGES and STL are supported. |

## Offline machines

Download `cad_converter_1.0_offline.zip` from the Releases page. It carries the Open CASCADE and numpy packages for Python 3.11 – 3.14
(`cad_converter\wheels`, about 230 MB), so the first-time setup installs without internet. Python itself still has to
be installed (Step 2, from an installer copied to the machine). If the bundled packages don't match the Python version,
setup falls back to downloading.

## Updating

Close Houdini and double-click `Install_CAD_Converter.bat` from the new version. The runtime is kept and does not need
rebuilding unless the release notes say so. Project classification rules (`cad_classify_rules.json` in `$JOB` / `$HIP`)
are never touched by an update.

## Uninstalling

Delete `Documents\houdini22.0\packages\cad_converter.json` and the `Documents\houdini22.0\cad_converter` folder.
Cached conversions live next to your hip files in `cad_cache` folders and can be deleted any time.
