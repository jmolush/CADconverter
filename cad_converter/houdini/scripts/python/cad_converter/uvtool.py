"""CAD UV 1.0 - texture UVs for CAD Converter output, generated on demand in a background hython process.

The node never lays anything out while cooking. Generate UVs writes the converter's unique parts and a job file,
starts `hython uv_job.py` (low priority, a few cores left free) and polls its progress. Cooks only read the result
(part atlases + placement table) for the current settings, or pass the input through when there is none yet.
"""
import os, json, time, hashlib, subprocess, math, tempfile
import numpy as np
import hou
from . import runtime_setup as rs

JOB_VERSION = 2          # 2: hero parts only
CONV_TYPE = "territory::cad_converter::1.0"
SETTINGS = ("uv_layout", "uv_set_by", "uv_res", "uv_pad", "uv_rotate", "uv_density_mode", "uv_tiles", "uv_density",
            "uv_hq", "uv_method", "uv_unique", "even_mesh", "even_match", "even_rel", "even_min", "even_max")
_POLL = {}

# ----------------------------------------------------------------------------- helpers
def converter(node):
    p = node.evalParm("converter").strip() if node.parm("converter") else ""
    c = hou.node(p) if p else None
    if c is None and node.inputs() and node.inputs()[0] is not None:
        c = node.inputs()[0]
        for _ in range(20):                       # walk up through simple pass-through nodes
            if c is None or c.type().name() == CONV_TYPE:
                break
            c = c.inputs()[0] if c.inputs() else None
    return c if (c is not None and c.type().name() == CONV_TYPE) else None

def conv_path(node):
    c = converter(node)
    return c.path() if c else ""

def settings(node):
    lay = node.parm("uv_layout").evalAsString()
    return {"layout": lay, "set_by": node.parm("uv_set_by").evalAsString(), "res": 2 ** (10 + node.evalParm("uv_res")),
            "pad": int(node.evalParm("uv_pad")), "rotate": node.evalParm("uv_rotate") == 1,
            "density_mode": node.parm("uv_density_mode").evalAsString(), "tiles": int(node.evalParm("uv_tiles")),
            "density": float(node.evalParm("uv_density")), "hq": bool(node.evalParm("uv_hq")),
            "method": int(node.evalParm("uv_method")), "unique": bool(node.evalParm("uv_unique")),
            "even": bool(node.evalParm("even_mesh")), "even_match": node.evalParm("even_match"),
            "even_rel": float(node.evalParm("even_rel")), "even_min": float(node.evalParm("even_min")),
            "even_max": float(node.evalParm("even_max")), "pack_res": 2 ** (9 + node.evalParm("pack_res")),
            "workers": int(node.evalParm("uv_workers"))}

def _state(node, heroes_only=True):
    """(converter, organise data, instances) or raises hou.NodeError. heroes_only: only the copies picked as
    UV heroes (everything else is left for simple / triplanar materials)."""
    from . import loader
    c = converter(node)
    if c is None:
        raise hou.NodeError("Connect a CAD Converter node (or set Converter).")
    if c.evalParm("format_mode") == 1:
        raise hou.NodeError("STL input: no CAD faces to unwrap - use Houdini's UV tools on STL.")
    data = loader.organised(c)
    sel = loader._selected_instances(c, data)
    if heroes_only:
        pats = hero_patterns(node)
        sel = [(r, p) for r, p in sel if _hero_match(r, p, pats)]
    return c, data, sel

# ----------------------------------------------------------------------------- hero parts
NON_HERO_CATS = ("Fasteners*", "Springs", "Seals", "Bearings", "Hardware", "Purchased", "Labels", "Cables_Hoses", "Electrical")

def hero_patterns(node):
    from . import loader
    return loader._split_list(node.evalParm("hero_paths"))

def _hero_match(r, path, pats):
    import fnmatch
    for t in pats:
        if path == t or path.startswith(t.rstrip("/") + "/") or r["cad_path"] == t or r["cad_path"].startswith(t.rstrip("/") + "/") \
                or fnmatch.fnmatch(path, t) or fnmatch.fnmatch(r.get("category", ""), t):
            return True
    return False

def hero_masters(node):
    """master_idx of every part that gets UVs (a part is a hero when any of its copies was picked)."""
    try:
        return sorted({r["master_idx"] for r, _ in _state(node)[2]})
    except Exception:
        return []

def hero_summary(node):
    try:
        c, data, allsel = _state(node, heroes_only=False)
    except Exception as e:
        return str(e)
    pats = hero_patterns(node)
    if not pats:
        return "No hero parts picked - nothing will be UV'd. Use Pick Hero Parts or Suggest."
    hs = [(r, p) for r, p in allsel if _hero_match(r, p, pats)]
    tris = sum(data["parts"][r["master"]]["n_tris"] for r in {r["master"]: r for r, _ in hs}.values())
    return "%d hero part(s) (%d copies, %.2f M triangles to unwrap) of %d placed - the other %d get simple materials" % (
        len({r["master_idx"] for r, _ in hs}), len(hs), tris / 1e6, len(allsel), len(allsel) - len(hs))

def _tree(node):
    """organised group paths and part paths of the converter, for the picker."""
    c, data, allsel = _state(node, heroes_only=False)
    keep = c.evalParm("keep_cad_hierarchy")
    paths = set()
    for r, p in allsel:
        segs = [x for x in p.split("/") if x]
        for i in range(1, len(segs) + 1):
            paths.add("/".join(segs[:i]))
    return sorted(paths)

def pick_heroes(node):
    """Tree dialog over the converter's organised list; ticked groups / parts become the hero list."""
    try:
        choices = _tree(node)
    except Exception as e:
        hou.ui.displayMessage(str(e), title="CAD UV"); return
    cur = [p.strip("/") for p in hero_patterns(node)]
    picked = hou.ui.selectFromTree(choices, picked=[p for p in cur if p in choices], exclusive=False,
                                   message="Tick the hero parts / groups that get UVs. Everything else is left for simple materials.",
                                   title="CAD UV - Hero Parts", clear_on_cancel=False)
    if picked is None:
        return
    # keep only the top-most ticked entries (a ticked group already includes its children)
    top = [p for p in sorted(picked) if not any(p.startswith(q + "/") for q in picked if q != p)]
    set_heroes(node, ["/" + p for p in top])

def set_heroes(node, paths):
    node.parm("hero_paths").set("|".join(paths))

def add_heroes(node, paths):
    cur = hero_patterns(node)
    set_heroes(node, cur + [p for p in paths if p not in cur])

def clear_heroes(node):
    set_heroes(node, [])

def suggest_heroes(node):
    """Big, non-hardware parts: category not in the hardware list and box diagonal >= the size threshold
    (percent of the assembly). Writes the suggestion into the list for review."""
    import fnmatch
    c, data, allsel = _state(node, heroes_only=False)
    lo = np.min([r["wlo"] for r, _ in allsel], axis=0); hi = np.max([r["whi"] for r, _ in allsel], axis=0)
    diag = float(np.linalg.norm(hi - lo)); thr = node.evalParm("hero_min_size") / 100.0 * diag
    out = []
    for r, p in allsel:
        cat = r.get("category", "")
        if any(fnmatch.fnmatch(cat, t) for t in NON_HERO_CATS):
            continue
        if float(np.linalg.norm(np.array(r["whi"]) - np.array(r["wlo"]))) >= thr:
            out.append(p)
    set_heroes(node, sorted(set(out)))

def key(node):
    c, data, sel = _state(node)
    if not sel:
        return "noheroes"
    st = {a: b for a, b in settings(node).items() if a != "workers"}
    k = {"v": JOB_VERSION, "cache": c.evalParm("cache_dir"), "org": data.get("hash"),
         "m": sorted({r["master_idx"] for r, _ in sel}), "s": st,
         "conv": {p: c.parm(p).eval() for p in ("a_n", "a_face", "a_surf", "a_cd", "a_uv")}}
    if st["unique"] or st["layout"] != "part":
        k["i"] = [(r["i"], r.get("category"), r["group_path"]) for r, _ in sel]
    return hashlib.sha1(json.dumps(k, sort_keys=True, default=str).encode()).hexdigest()[:12]

def result_dir(node):
    c = converter(node)
    return os.path.join(c.evalParm("cache_dir"), "uv", key(node)).replace("\\", "/")

def has_result(node):
    try:
        if not hero_patterns(node):
            return False
        d = result_dir(node)
        return os.path.exists(os.path.join(d, "placement.json")) and (
            os.path.exists(os.path.join(d, "atlas.bgeo.sc")) or os.path.exists(os.path.join(d, "atlas_uv.npz")))
    except Exception:
        return False

def output_index(node):
    """OUT switch: 0 = input passed through (no UVs generated for these settings), 1 packed, 2 unpacked, 3 packed per copy."""
    node.evalParm("reload")
    if not has_result(node):
        return 0
    if node.evalParm("output") == 1:
        return 2
    return 3 if node.evalParm("uv_unique") else 1

# ----------------------------------------------------------------------------- cooking (reads results only)
def _place(node):
    return json.load(open(os.path.join(result_dir(node), "placement.json")))

def _prim_attr(geo, name, default):
    if geo.findPrimAttrib(name) is None:
        geo.addAttrib(hou.attribType.Prim, name, default)

def cook_atlas(node):
    """Masters with their part atlases; with shared UVs the placement is applied here (one transform per part)."""
    hda = node.parent()
    geo = node.geometry()                         # starts as the converter's parts (wired in)
    hda.evalParm("reload")
    if not has_result(hda):
        geo.clear(); return
    d = result_dir(hda)
    if os.path.exists(os.path.join(d, "atlas.bgeo.sc")):          # remeshed heroes: their geometry comes from the job
        hl = set(_place(hda).get("heroes", []))
        pid0 = np.array(geo.primIntAttribValues("part_idx"), np.int64)
        hm = np.zeros(int(pid0.max()) + 1, np.int32)
        for k in hl:
            if k < len(hm): hm[k] = 1
        _prim_attr(geo, "uv_hero", 0)
        geo.setPrimIntAttribValuesFromString("uv_hero", hm[pid0].tobytes())
        rest = hou.Geometry()
        bv = hou.sopNodeTypeCategory().nodeVerb("blast"); bv.setParms({"group": "@uv_hero==1", "grouptype": 4})
        bv.execute(rest, [geo])
        heroes_geo = hou.Geometry(); heroes_geo.loadFromFile(os.path.join(d, "atlas.bgeo.sc"))
        geo.clear(); geo.merge(rest); geo.merge(heroes_geo)
    else:                                                          # same parts: only the UVs come from the job
        z = np.load(os.path.join(d, "atlas_uv.npz"))
        if int(z["nprim"]) != len(geo.prims()):
            raise hou.NodeError("The parts changed since these UVs were generated - press Generate UVs again.")
        uv_old = np.frombuffer(geo.vertexFloatAttribValuesAsString("uv"), np.float32).reshape(-1, 3, 3).copy()
        pid0 = np.array(geo.primIntAttribValues("part_idx"), np.int64)
        hm = np.zeros(int(pid0.max()) + 1, bool); hm[[k for k in z["heroes"] if k < len(hm)]] = True
        h = hm[pid0]
        uv_old[h, :, :2] = np.asarray(z["uv"]).reshape(-1, 3, 2)[h]
        geo.setVertexFloatAttribValuesFromString("uv", uv_old.tobytes())
    P = _place(hda)["place"]
    pid = np.array(geo.primIntAttribValues("part_idx"), np.int64)
    n = int(pid.max()) + 1 if len(pid) else 0
    heroes = np.zeros(n, bool)
    for k in _place(hda).get("heroes", []):
        if k < n: heroes[k] = True
    _prim_attr(geo, "uv_hero", 0)
    geo.setPrimIntAttribValuesFromString("uv_hero", heroes[pid].astype(np.int32).tobytes())
    _prim_attr(geo, "texture_set", "")
    _prim_attr(geo, "udim", 0)
    if hda.evalParm("uv_unique"):
        geo.setPrimStringAttribValues("texture_set", ["" if heroes[k] else hda.evalParm("other_set") for k in pid.tolist()])
        return                                    # per-copy placement happens after unpacking
    tab = np.zeros((n, 8)); names = [hda.evalParm("other_set")] * n
    for k, p in P.items():
        k = int(k)
        if k < n:
            tab[k] = (p["u0"], p["v0"], p["bu"], p["bv"], p["bw"], p["s"], p["rot"], p["tile"]); names[k] = p["set"]
    uv = np.frombuffer(geo.vertexFloatAttribValuesAsString("uv"), np.float32).reshape(-1, 3, 3).astype(np.float64)
    keep = uv.copy()
    t = tab[pid]                                  # per prim
    Lx = uv[:, :, 0] - t[:, 2:3]; Ly = uv[:, :, 1] - t[:, 3:4]
    rot = t[:, 6:7] > 0.5
    Lx, Ly = np.where(rot, Ly, Lx), np.where(rot, t[:, 4:5] - Lx, Ly)
    tile = t[:, 7:8].astype(np.int64) - 1001
    uv[:, :, 0] = t[:, 0:1] + (tile % 10) + Lx * t[:, 5:6]
    uv[:, :, 1] = t[:, 1:2] + (tile // 10) + Ly * t[:, 5:6]
    uv[:, :, 2] = 0
    hp = heroes[pid]
    uv[~hp] = keep[~hp]                           # non-heroes keep the converter's real-world (mm) UVs
    geo.setVertexFloatAttribValuesFromString("uv", uv.astype(np.float32).tobytes())
    udim = np.where(hp, tab[pid, 7], 1001).astype(np.int32)
    geo.setPrimIntAttribValuesFromString("udim", udim.tobytes())
    geo.setPrimStringAttribValues("texture_set", [names[k] if k < n else "" for k in pid.tolist()])

def cook_points(node):
    """Instance points (wired in from the converter) + per-copy placement attributes for unique UVs."""
    hda = node.parent()
    geo = node.geometry()
    hda.evalParm("reload")
    if not has_result(hda) or not hda.evalParm("uv_unique"):
        return
    P = _place(hda)["place"]
    ii = geo.pointIntAttribValues("inst_i")
    cols = (("uvx_u0", "u0"), ("uvx_v0", "v0"), ("uvx_bu", "bu"), ("uvx_bv", "bv"), ("uvx_bw", "bw"), ("uvx_s", "s"))
    for a, k in cols:
        geo.addAttrib(hou.attribType.Point, a, 0.0)
        geo.setPointFloatAttribValues(a, [float(P.get(str(i), {}).get(k, 0.0)) for i in ii])
    geo.addAttrib(hou.attribType.Point, "uvx_rot", 0); geo.setPointIntAttribValues("uvx_rot", [int(P.get(str(i), {}).get("rot", 0)) for i in ii])
    geo.addAttrib(hou.attribType.Point, "udim", 0); geo.setPointIntAttribValues("udim", [int(P.get(str(i), {}).get("tile", 1001)) for i in ii])
    geo.addAttrib(hou.attribType.Point, "texture_set", "")
    other = hda.evalParm("other_set")
    geo.setPointStringAttribValues("texture_set", [str(P[str(i)]["set"]) if str(i) in P else other for i in ii])
    geo.addAttrib(hou.attribType.Point, "uvx_on", 0); geo.setPointIntAttribValues("uvx_on", [int(str(i) in P) for i in ii])

# ----------------------------------------------------------------------------- Generate (background job)
def _estimate_px(st, masters, copies):
    """estimated final atlas size (px) per master, so stage A pads in about the right number of pixels."""
    res = st["res"]; fill = 0.5
    out = {}
    if st["layout"] == "part":
        return {k: res for k in masters}
    items = copies if st["unique"] else [{"master": int(k), "set": m["set"]} for k, m in masters.items()]
    tot = {}
    for it in items:
        g = it["set"] if st["layout"] == "sets" else "udim"
        tot[g] = tot.get(g, 0.0) + masters[str(it["master"])]["area"]
    for it in items:
        g = it["set"] if st["layout"] == "sets" else "udim"
        if st["layout"] == "udim" and st["density_mode"] == "fixed":
            D = st["density"]
        else:
            n = st["tiles"] if st["layout"] == "udim" else 1
            D = res * math.sqrt(n * fill / max(tot[g], 1e-9))
        a = masters[str(it["master"])]["area"]
        px = D * math.sqrt(a / 0.6)
        k = str(it["master"])
        out[k] = int(min(max(px, 64), res) if k not in out else max(out[k], min(max(px, 64), res)))
    return out

def regenerate(node):
    """Generate again even though UVs for these settings exist (the old result is kept aside as <key>_previous_<n>)."""
    return generate(node, force=True)

def generate(node, force=False):
    """Write the job and start the background process. Returns immediately."""
    import fnmatch
    from . import organize, loader
    if node.evalParm("job_pid") and _alive(node.evalParm("job_pid")):
        hou.ui.setStatusMessage("CAD UV: a job is already running for this node.", severity=hou.severityType.Warning)
        return
    c, data, sel = _state(node)
    if not sel:
        node.parm("status").set("Pick hero parts first (Pick Hero Parts or Suggest) - nothing to unwrap.")
        return
    st = settings(node)
    d = result_dir(node)
    if force and os.path.exists(d):
        n = 1
        while os.path.exists("%s_previous_%d" % (d, n)): n += 1
        os.replace(d, "%s_previous_%d" % (d, n))
    if os.path.exists(os.path.join(d, "placement.json")):
        node.parm("reload").set(node.evalParm("reload") + 1)
        node.parm("status").set("UVs for these settings already exist - loaded.")
        return
    os.makedirs(d, exist_ok=True)
    m = loader._manifest(c.evalParm("cache_dir"))
    pats = loader._split_list(st["even_match"]) if st["even"] else []
    masters, copies = {}, []
    for r, path in sel:
        k = str(r["master_idx"])
        cat = r.get("category") or "Parts"
        segs = [x for x in r["group_path"].split("/") if x]
        grp = segs[1] if len(segs) > 2 else (segs[0] if segs else "CAD")
        sname = cat if st["set_by"] == "category" else grp
        if k not in masters:
            masters[k] = {"area": float(data["parts"][r["master"]]["area"]), "set": sname,
                          "part": organize.seg(m["parts"][r["master_idx"]]["name"]), "even": False}
        if pats and any(fnmatch.fnmatch(cat, t) or fnmatch.fnmatch(path, t) or path.startswith(t.rstrip("/") + "/") for t in pats):
            masters[k]["even"] = True
        copies.append({"key": r["i"], "master": r["master_idx"], "set": sname, "name": path.rstrip("/").split("/")[-1]})
    node.parm("status").set("Preparing the parts for the UV job...")
    t0 = time.time()
    src = node.node("SRC_masters").geometry().freeze()
    pid = np.array(src.primIntAttribValues("part_idx"), np.int64)
    lut = np.zeros(int(pid.max()) + 1, np.int32)
    for k, v in masters.items():
        if v["even"] and int(k) < len(lut): lut[int(k)] = 1
    if src.findPrimAttrib("even_sel") is None:
        src.addAttrib(hou.attribType.Prim, "even_sel", 0)
    src.setPrimIntAttribValuesFromString("even_sel", lut[pid].astype(np.int32).tobytes())
    mp = os.path.join(tempfile.gettempdir(), "cad_uv_%s_masters.bgeo.sc" % os.path.basename(d)).replace("\\", "/")
    src.saveToFile(mp)                            # temporary input; the job removes it when it finishes
    job = {"settings": st, "masters": masters, "copies": copies, "n_part_idx": int(pid.max()) + 1, "masters_path": mp,
           "heroes": sorted(int(k) for k in masters),
           "atlas_px": _estimate_px(st, masters, copies), "converter": c.path(), "made": time.strftime("%Y-%m-%d %H:%M:%S")}
    jp = os.path.join(d, "job.json")
    try:                                          # an unfinished earlier run of the same job: let the job resume it
        old = json.load(open(jp))
        if old.get("stage_a_input") and old.get("workers"):
            job["resume"] = {"stage_a_input": old["stage_a_input"], "workers": old["workers"]}
    except Exception:
        pass
    json.dump(job, open(jp, "w"))
    for f in ("progress.json",):
        p = os.path.join(d, f)
        if os.path.exists(p): os.replace(p, p + ".old")
    env = rs.clean_env()
    threads = max(1, (os.cpu_count() or 4) - int(node.evalParm("free_cores")))
    env["HOUDINI_MAXTHREADS"] = str(threads)
    job["threads"] = threads; json.dump(job, open(jp, "w"))
    for k in ("HOUDINI_USER_PREF_DIR", "CAD_CONVERTER_ROOT"):
        if os.environ.get(k): env[k] = os.environ[k]
    hy = hou.expandString("$HFS/bin/hython.exe")
    script = os.path.join(os.path.dirname(__file__), "uv_job.py")
    flags = rs.NO_WINDOW | (0x00004000 if node.evalParm("low_priority") else 0)   # BELOW_NORMAL_PRIORITY_CLASS
    p = subprocess.Popen([hy, script, jp], stdin=subprocess.DEVNULL, stdout=open(os.path.join(d, "log.txt"), "w"),
                         stderr=subprocess.STDOUT, env=env, creationflags=flags, cwd=d)
    node.parm("job_pid").set(p.pid); node.parm("job_dir").set(d)
    node.parm("status").set("Generating UVs in the background (pid %d, prepared in %.0f s) - keep working." % (p.pid, time.time() - t0))
    start_polling(node)
    return d

def _alive(pid):
    try:
        r = subprocess.run(["tasklist", "/FI", "PID eq %d" % int(pid), "/NH"], capture_output=True, text=True,
                           creationflags=rs.NO_WINDOW, timeout=10)
        return str(pid) in r.stdout
    except Exception:
        return False

def poll(node):
    """Update the status line from the job's progress; True when finished (done / failed / gone)."""
    d = node.evalParm("job_dir"); pid = node.evalParm("job_pid")
    if not d:
        return True
    try:
        with open(os.path.join(d, "progress.json")) as fh:     # closed straight away (the job renames over it)
            pr = json.load(fh)
    except Exception:
        pr = {"stage": "starting", "message": "starting hython", "fraction": 0.0, "elapsed": 0}
    if pr["stage"] == "done":
        rep = json.load(open(os.path.join(d, "placement.json")))["report"]
        node.parm("status").set(summary_text(node, rep))
        node.parm("job_pid").set(0); node.parm("reload").set(node.evalParm("reload") + 1)
        return True
    if pr["stage"] == "failed" or (pid and not _alive(pid)):
        node.parm("status").set("FAILED: %s  (Open Log)" % pr.get("message", "the job stopped"))
        node.parm("job_pid").set(0)
        return True
    node.parm("status").set("Generating (%d%%, %.0f s): %s" % (100 * pr.get("fraction", 0), pr.get("elapsed", 0), pr.get("message", "")))
    return False

def start_polling(node):
    path = node.path()
    state = {"t": 0.0}
    def cb():
        if time.time() - state["t"] < 1.0:
            return
        state["t"] = time.time()
        n = hou.node(path)
        try:
            done = n is None or poll(n)
        except Exception:
            done = True
        if done:
            try: hou.ui.removeEventLoopCallback(cb)
            except Exception: pass
            _POLL.pop(path, None)
    old = _POLL.pop(path, None)
    if old:
        try: hou.ui.removeEventLoopCallback(old)
        except Exception: pass
    _POLL[path] = cb
    hou.ui.addEventLoopCallback(cb)

def cancel(node):
    pid = node.evalParm("job_pid")
    if pid:
        try:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(pid)], capture_output=True, creationflags=rs.NO_WINDOW, timeout=20)
        except Exception:
            pass
    node.parm("job_pid").set(0); node.parm("job_dir").set("")
    node.parm("status").set("Cancelled." + ("  Showing the earlier result: " + summary_text(node) if has_result(node) else ""))

def open_log(node):
    d = node.evalParm("job_dir")
    p = os.path.join(d, "log.txt") if d else ""
    if p and os.path.exists(p):
        os.startfile(p)

def summary_text(node, rep=None):
    txt = _summary(node, rep)
    try:
        n = len(_place(node).get("heroes", []))
        return "%d hero part(s): %s" % (n, txt) if n else txt
    except Exception:
        return txt

def _summary(node, rep=None):
    if rep is None:
        try:
            rep = _place(node)["report"]
        except Exception:
            return "No UVs for these settings yet - choose options, then press Generate UVs."
    res = rep.get("res")
    if rep["mode"] == "part":
        txt = "%d parts, each its own 0-1 texture set (%d px)" % (rep.get("sets", 0), res)
    elif rep["mode"] == "udim":
        d = list((rep.get("density") or {}).values())
        txt = "UDIMs: %d tile(s), %.2f px/mm (%d px tiles)" % (rep.get("tiles", 0), d[0] if d else 0, res)
    else:
        d = rep.get("density") or {}
        txt = "%d texture set(s), each 0-1 at %d px; %.2f - %.2f px/mm" % (rep.get("sets", 0), res, min(d.values() or [0]), max(d.values() or [0]))
    return txt + ("  |  unique per copy" if rep.get("unique") else "") + "  |  generated in %.0f s" % rep.get("seconds", 0)

def on_created(node):
    c = converter(node)
    if c is not None and not node.evalParm("converter"):
        node.parm("converter").set(c.path())
