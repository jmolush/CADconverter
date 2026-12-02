"""CAD Converter SOP callbacks: file change, Import button (runs the converter out of process)."""
import os, json, time, hashlib, subprocess
import hou
from . import runtime_setup as rs
from . import formats

PRESETS = {"draft": (0.5, 30.0), "medium": (0.1, 20.0), "fine": (0.02, 10.0)}

def _settings(node):
    pre = node.evalParm("quality")
    lin, ang = PRESETS.get(pre, (node.evalParm("lin_defl"), node.evalParm("ang_defl")))
    return {"lin_defl": float(lin), "ang_defl": float(ang), "heal": bool(node.evalParm("heal")),
            "sew": bool(node.evalParm("sew")) if node.parm("sew") else True,
            "min_rel_defl": float(node.evalParm("min_rel_defl")), "workers": int(node.evalParm("workers")),
            "part_timeout": float(node.evalParm("part_timeout"))}

def _cache_dir(node, src, st):
    key = json.dumps({"src": os.path.normcase(os.path.abspath(src)), "size": os.path.getsize(src),
                      "mtime": int(os.path.getmtime(src)), "lin": st["lin_defl"], "ang": st["ang_defl"],
                      "heal": st["heal"], "rel": st["min_rel_defl"], **({} if st.get("sew", True) else {"sew": False})},
                     sort_keys=True)   # "sew" only enters the key when off, so caches made before it existed still match
    h = hashlib.sha1(key.encode()).hexdigest()[:10]
    base = os.path.splitext(os.path.basename(src))[0].replace(" ", "_")
    root = node.evalParm("cache_root")
    return os.path.join(root, "%s_%s" % (base, h)).replace("\\", "/")

def on_file_changed(node):
    src = node.evalParm("file")
    fmt = formats.sniff(src)
    info = fmt
    if fmt == "STEP":
        h = formats.step_header(src)
        info += "   %s   %s" % (h.get("schema", ""), h.get("system", ""))
    if fmt not in ("MISSING", "UNKNOWN"):
        info += "   %.1f MB" % (os.path.getsize(src) / 1e6)
    node.parm("detected").set(info)
    node.parm("format_mode").set(1 if fmt.startswith("STL") else 0)

def _kill_tree(pid):
    try:
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(pid)], capture_output=True, creationflags=rs.NO_WINDOW, timeout=20)
    except Exception:
        pass

def run_import(node, interactive=True):
    """Detect format; STL loads directly; STEP/IGES go through the converter. Returns the cache folder."""
    src = node.evalParm("file")
    fmt = formats.sniff(src)
    on_file_changed(node)
    if fmt == "MISSING":
        raise hou.Error("File not found: %s" % src)
    if fmt.startswith("STL"):
        node.parm("status").set("STL: loaded directly (no conversion needed)")
        return None
    if fmt not in ("STEP", "IGES"):
        raise hou.Error("Unrecognised file format (not STEP, IGES or STL): %s" % src)
    if not rs.ensure_ready(interactive=interactive):
        node.parm("status").set("Runtime not set up - see the CAD Converter setup message")
        return None
    st = _settings(node)
    cache = _cache_dir(node, src, st)
    man = os.path.join(cache, "manifest.json")
    if os.path.exists(man):
        _finish(node, cache, reused=True)
        return cache
    os.makedirs(cache, exist_ok=True)
    job = dict(st, source=src, cache=cache)
    jp = os.path.join(cache, "job.json"); json.dump(job, open(jp, "w"), indent=1)
    conv = os.path.join(rs.root(), "converter", "cad_convert.py")
    p = subprocess.Popen([rs.venv_python(), "-I", "-u", "-X", "faulthandler", conv, "--job", jp],
                         stdin=subprocess.DEVNULL, stdout=open(os.path.join(cache, "stdout.txt"), "w"),
                         stderr=subprocess.STDOUT, env=rs.clean_env(), creationflags=rs.NO_WINDOW)
    node.parm("status").set("Converting... (pid %d)" % p.pid)
    if not interactive:
        node.parm("pending_pid").set(p.pid)
        node.parm("pending_cache").set(cache)
        return cache
    prog = os.path.join(cache, "progress.json")
    try:
        with hou.InterruptableOperation("CAD Converter", long_operation_name="Converting %s" % os.path.basename(src),
                                        open_interrupt_dialog=True) as op:
            while p.poll() is None:
                try:
                    d = json.load(open(prog))
                    tot = max(d.get("parts_total", 0), 1)
                    frac = 0.15 if d.get("stage") in ("reading", "assembly") else 0.15 + 0.85 * d.get("parts_done", 0) / tot
                    op.updateLongProgress(min(frac, 0.99), d.get("message", ""))
                except (ValueError, OSError):
                    op.updateLongProgress(0.02, "starting")
                time.sleep(0.3)
    except hou.OperationInterrupted:
        _kill_tree(p.pid)
        node.parm("status").set("Cancelled")
        return None
    _finish(node, cache)
    return cache

def check_pending(node):
    """For non-interactive imports: call later to pick up a finished conversion."""
    cache = node.evalParm("pending_cache")
    if cache and os.path.exists(os.path.join(cache, "manifest.json")):
        node.parm("pending_cache").set(""); node.parm("pending_pid").set(0)
        _finish(node, cache)
        return True
    return False

def _finish(node, cache, reused=False):
    man = os.path.join(cache, "manifest.json")
    if not os.path.exists(man):
        err = ""
        try: err = json.load(open(os.path.join(cache, "progress.json"))).get("message", "")
        except Exception: pass
        node.parm("status").set("FAILED: %s  (log: %s/convert.log)" % (err, cache))
        return
    m = json.load(open(man)); s = m["stats"]
    node.parm("cache_dir").set(cache)
    node.parm("reload").set(node.evalParm("reload") + 1)
    node.parm("status").set("%s%d parts, %d placed, %d failed, %.1f M triangles, %.0fs" % (
        "cached: " if reused else "", s["parts"], s["instances"], s["failed"], s.get("tris", 0) / 1e6, s["seconds"]))

def open_log(node):
    c = node.evalParm("cache_dir")
    if c and os.path.exists(os.path.join(c, "convert.log")):
        os.startfile(os.path.join(c, "convert.log"))


# ----------------------------------------------------------------------------- organise / parts tab helpers
_SUM_CACHE = {}

def _org(node):
    from . import loader
    cache = node.evalParm("cache_dir")
    if not cache or not os.path.exists(os.path.join(cache, "manifest.json")):
        return None
    try:
        return loader.organised(node)
    except Exception:
        return None

def summary(node, key):
    """Text for the read-only fields on the Parts tab."""
    d = _org(node)
    if d is None:
        return "-"
    s = d["stats"]
    if key == "parts":
        faces = s["parts_converted"] - s["solids"] - s["shells"]
        return "%d placed bodies from %d converted parts (%d solids, %d shells, %d surface sets; %d closed, %d open)" % (
            s["instances"], s["parts_converted"], s["solids"], s["shells"], faces,
            s["parts_converted"] - s.get("open_parts", 0), s.get("open_parts", 0))
    if key == "dups":
        if not d["opts"]["dedupe"]:
            return "off"
        mm = s.get("mirrored_merged", 0)
        mir = ("%d mirrored merged" % mm) if d["opts"].get("merge_mirrored") else ("%d mirrored copies not merged" % s["mirrored_candidates"])
        return "%d duplicate parts found -> %d unique parts loaded (%s)" % (s["duplicates_found"], s["parts_loaded"], mir)
    if key == "tris":
        return "%.2f M triangles loaded, %.2f M placed" % (s["tris_loaded"] / 1e6, s["tris_placed"] / 1e6)
    if key == "cats":
        return "  ".join("%s %d" % (k, v) for k, v in sorted(s["categories"].items(), key=lambda kv: -kv[1]))
    if key == "detect":
        from . import loader
        vis = loader.visibility(node, d)
        hid = ("%d hidden of %d analysed" % (sum(1 for v in vis.values() if v <= 0), len(vis))) if vis else "hidden parts: not analysed"
        return "%d thin-sheet parts, %d open surfaces, %s" % (s.get("thin_parts", 0), s.get("open_parts", 0), hid)
    if key == "pivots":
        return "%d bodies with a rotation axis, %d placed at world origin (CAD origin 0,0,0)" % (s["with_rot_axis"], s["origin_at_zero"])
    return "-"

def apply_anchors(node):
    """Custom pivot: copy the slider values into the values the loader uses (so dragging doesn't re-cook)."""
    for c in "xyz":
        node.parm("anchor_applied" + c).set(node.evalParm("anchor" + c))
    node.parm("reload").set(node.evalParm("reload") + 1)

def reorganize(node):
    from . import loader, organize
    cache = node.evalParm("cache_dir")
    if cache:
        organize.ensure(cache, loader.org_opts(node), force=True)
    node.parm("reload").set(node.evalParm("reload") + 1)

def edit_rules(node):
    """Open the tool's default classification rules."""
    os.startfile(os.path.join(rs.root(), "classify_rules.json"))

def edit_scene_rules(node):
    """Open (creating from the example if needed) the scene override $HIP/cad_classify_rules.json."""
    from . import loader
    p = os.path.join(hou.expandString("$HIP"), loader.RULES_NAME)
    if not os.path.exists(p):
        import shutil
        shutil.copy2(os.path.join(rs.root(), "cad_classify_rules_example.json"), p)
    os.startfile(p)
    try:
        hou.ui.setStatusMessage("Scene rules: %s - save it, then press Re-organise" % p)
    except Exception:
        pass

def analyse_hidden(node, interactive=True):
    """Ray test: each placed part gets sample points on its faces; rays in 26 directions that leave the assembly
    without touching another part make the sample visible. visibility = visible samples / samples (0 = hidden).
    Uses the parts currently loaded (path filter / skips apply). Result is cached next to the organise data."""
    from . import loader
    d = loader.organised(node)
    skip = node.evalParm("skip_hidden")
    if skip:
        node.parm("skip_hidden").set(0)
    t0 = time.time()
    try:
        g = node.node("VIS_rays").geometry()
        ii = g.pointIntAttribValues("inst_i"); vv = g.pointIntAttribValues("vis")
    finally:
        if skip:
            node.parm("skip_hidden").set(1)
    tot, seen = {}, {}
    for i, v in zip(ii, vv):
        tot[i] = tot.get(i, 0) + 1; seen[i] = seen.get(i, 0) + v
    res = {str(i): round(seen[i] / float(tot[i]), 4) for i in tot}
    p = os.path.join(node.evalParm("cache_dir"), "visibility_%s.json" % d.get("hash", "x"))
    json.dump({"visible": res, "samples": len(ii), "open_space": node.evalParm("vis_open"), "seconds": round(time.time() - t0, 1),
               "made": time.strftime("%Y-%m-%d %H:%M:%S")}, open(p, "w"))
    node.parm("reload").set(node.evalParm("reload") + 1)
    hidden = sum(1 for v in res.values() if v <= 0)
    msg = "Hidden-part analysis: %d of %d parts hidden (%d samples, %.0f s)" % (hidden, len(res), len(ii), time.time() - t0)
    try:
        hou.ui.setStatusMessage(msg)
    except Exception:
        pass
    return msg

def export_csv(node, path=None):
    """Write the report (one row per placed body) to a CSV next to the cache, or to path."""
    import csv
    from . import loader
    d = loader.organised(node)
    m = loader._manifest(node.evalParm("cache_dir"))
    pm = {p["uid"]: p for p in m["parts"]}
    keep_cad = node.evalParm("keep_cad_hierarchy")
    if path is None:
        hip = hou.expandString("$HIP")
        base = os.path.splitext(os.path.basename(node.evalParm("file")))[0].replace(" ", "_")
        path = os.path.join(hip, "%s_cad_report.csv" % base)
    cols = ["path", "cad_path", "group_path", "category", "group_kind", "body_kind", "status", "duplicate_of",
            "n_tris", "size_mm", "has_rot_axis", "origin_at_zero"]
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f); w.writerow(cols)
        for r, p in loader._selected_instances(node, d):
            info = d["parts"][r["master"]]
            import numpy as np
            w.writerow([p, r["cad_path"], r["group_path"], r.get("category", ""), r.get("group_kind", ""), info["kind"],
                        pm.get(r["uid"], {}).get("status", ""),
                        "" if r["uid"] == r["master"] else pm.get(r["master"], {}).get("name", ""),
                        info["n_tris"], round(float(np.linalg.norm(np.array(r["whi"]) - np.array(r["wlo"]))), 3),
                        int(bool(info.get("rot_axis"))), int(r["origin_at_zero"])])
    try:
        hou.ui.setStatusMessage("CAD report written: " + path)
    except Exception:
        pass
    return path

def open_browser(node=None):
    from . import browser
    browser.open_panel(node)
