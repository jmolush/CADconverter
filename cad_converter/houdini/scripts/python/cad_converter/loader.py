"""Houdini-side loader: reads a converter cache (manifest.json + parts/*.npz) and the organise result.
No Open CASCADE here - cooking only ever reads files (numpy)."""
import os, json, fnmatch, hashlib, time
import numpy as np
import hou
from . import organize

def _manifest(cache):
    p = os.path.join(cache, "manifest.json")
    if not cache or not os.path.exists(p):
        raise hou.NodeError("No converted data yet - pick a file and press Import.")
    m = json.load(open(p))
    if m.get("schema", 0) != 1:
        raise hou.NodeError("Cache schema %s not supported by this version - press Import again." % m.get("schema"))
    return m

RULES_NAME = "cad_classify_rules.json"

def rule_files(hda):
    """Override rule files in priority order (lowest first): $JOB, $HIP, then the node's Rules File."""
    out = []
    for var in ("$JOB", "$HIP"):
        d = hou.expandString(var)
        if d and d != var and os.path.isdir(d):
            out.append(os.path.join(d, RULES_NAME).replace("\\", "/"))
    f = hda.evalParm("rules_file") if hda.parm("rules_file") else ""
    if f:
        out.append(f)
    return [p for p in out if os.path.isfile(p)]

def org_opts(hda):
    return {"dedupe": bool(hda.evalParm("dedupe")), "dedupe_tol": float(hda.evalParm("dedupe_tol")),
            "cluster_gap": float(hda.evalParm("cluster_gap")), "flat_bag_min": int(hda.evalParm("flat_bag_min")),
            "merge_mirrored": bool(hda.evalParm("merge_mirrored")), "thin_mm": float(hda.evalParm("thin_mm")),
            "thin_rel": 0.03, "rule_files": rule_files(hda)}

def visibility(hda, data):
    """Hidden-part analysis result for this organise result: {instance index: visible fraction}, or {}."""
    p = os.path.join(hda.evalParm("cache_dir"), "visibility_%s.json" % data.get("hash", "x"))
    if not os.path.exists(p):
        return {}
    try:
        return {int(k): float(v) for k, v in json.load(open(p))["visible"].items()}
    except Exception:
        return {}

def organised(hda):
    cache = hda.evalParm("cache_dir")
    _manifest(cache)
    data, path = organize.ensure(cache, org_opts(hda))
    return data

def _split_list(text):
    """Patterns separated by | or new lines (paths may contain spaces); plain whitespace if neither is used."""
    text = (text or "").strip()
    if not text:
        return []
    if "|" in text or "\n" in text:
        return [t.strip() for t in text.replace("\n", "|").split("|") if t.strip()]
    return text.split()

def _skips(hda):
    return _split_list(hda.evalParm("skip_paths"))

def _selected_instances(hda, data):
    keep_cad = hda.evalParm("keep_cad_hierarchy")
    filt = _split_list(hda.evalParm("path_filter"))
    skips = _skips(hda)
    vis = visibility(hda, data) if hda.evalParm("skip_hidden") else {}
    out = []
    for r in data["instances"]:
        path = r["cad_path"] if keep_cad else r["group_path"]
        if filt and not any(fnmatch.fnmatch(path, f) or fnmatch.fnmatch(r["cad_path"], f) for f in filt):
            continue
        if skips and any(path == s or path.startswith(s.rstrip("/") + "/") or fnmatch.fnmatch(path, s) for s in skips):
            continue
        if vis and vis.get(r["i"], 1.0) <= 0.0:
            continue
        out.append((r, path))
    return out

def real_world_uv(P, T, tf, cuv):
    """CAD surface parameters -> millimetres, per CAD face. For every face the average length of dP/du and dP/dv
    (area-weighted over its triangles) rescales u and v, so a plane, a cylinder (radians x mm) and a B-spline patch
    (knot space) all end up in mm with roughly square texels. Faces whose parameterisation is mirrored relative to
    the outward normal get u negated, so no island is flipped (normal maps stay correct).
    P points (n,3), T tris (m,3), tf face per tri (m,), cuv per-corner (3m,2) -> (3m,2) float32."""
    P = P.astype(np.float64); q = cuv.reshape(-1, 3, 2).astype(np.float64)
    p0, p1, p2 = P[T[:, 0]], P[T[:, 1]], P[T[:, 2]]
    e1, e2 = p1 - p0, p2 - p0
    d1, d2 = q[:, 1] - q[:, 0], q[:, 2] - q[:, 0]
    det = d1[:, 0] * d2[:, 1] - d1[:, 1] * d2[:, 0]
    a3 = 0.5 * np.linalg.norm(np.cross(e1, e2), axis=1)
    scale_q = np.maximum(np.abs(d1).max(1), np.abs(d2).max(1))
    ok = (np.abs(det) > 1e-12 * np.maximum(scale_q, 1e-30) ** 2) & (a3 > 0)
    sdet = np.where(ok, det, 1.0)
    Ju = (e1 * d2[:, 1:2] - e2 * d1[:, 1:2]) / sdet[:, None]
    Jv = (e2 * d1[:, 0:1] - e1 * d2[:, 0:1]) / sdet[:, None]
    su, sv = np.linalg.norm(Ju, axis=1), np.linalg.norm(Jv, axis=1)
    ok &= np.isfinite(su) & np.isfinite(sv) & (su < 1e9) & (sv < 1e9)
    w = np.where(ok, a3, 0.0)
    nf = int(tf.max()) + 1 if len(tf) else 0
    W = np.bincount(tf, w, nf)
    SU = np.bincount(tf, w * np.where(ok, su, 0), nf); SV = np.bincount(tf, w * np.where(ok, sv, 0), nf)
    SG = np.bincount(tf, w * np.sign(det), nf)
    has = W > 0
    fu = np.where(has, SU / np.where(has, W, 1), 1.0); fv = np.where(has, SV / np.where(has, W, 1), 1.0)
    fs = np.where(SG < 0, -1.0, 1.0)
    out = q.copy()
    out[..., 0] *= (fu * fs)[tf][:, None]
    out[..., 1] *= fv[tf][:, None]
    return out.reshape(-1, 2).astype(np.float32)

def cook_parts(node):
    """Unique (master) parts, each built once, with CAD attributes. Detail arrays cad_hard / cad_open hold point pairs."""
    hda = node.parent()
    geo = node.geometry(); geo.clear()
    cache = hda.evalParm("cache_dir")
    m = _manifest(cache)
    data = organised(hda)
    needed = {r["master_idx"] for r, _ in _selected_instances(hda, data)}
    want = {k: hda.evalParm(k) for k in ("a_face", "a_surf", "a_uv", "a_n", "a_cd")}
    stypes = m.get("surface_types", [])
    P_all, T_all, part_idx, face, ftype, farea, faxis, forig, frad, cN, cUV, rwUV, hard, opn = ([] for _ in range(14))
    off = 0
    for k, p in enumerate(m["parts"]):
        if p.get("status") != "ok" or k not in needed:
            continue
        z = np.load(os.path.join(cache, "parts", p["file"]))
        P = z["P"]
        # Open CASCADE winds front faces counter-clockwise; Houdini front faces are clockwise -> swap two corners
        # (and the per-corner N / UV with them) so Houdini, exporters and renderers see the outside as the front.
        T = z["tris"][:, [0, 2, 1]]
        cn = z["cornerN"].reshape(-1, 3, 3)[:, [0, 2, 1]].reshape(-1, 3)
        cu = z["cornerUV"].reshape(-1, 3, 2)[:, [0, 2, 1]].reshape(-1, 2)
        P_all.append(P); T_all.append(T + off)
        n = len(T)
        part_idx.append(np.full(n, k, np.int32))
        tf = z["tri_face"]; face.append(tf)
        ftype.append(z["face_type"][tf]); farea.append(z["face_area"][tf])
        faxis.append(z["face_axis"][tf]); forig.append(z["face_origin"][tf]); frad.append(z["face_radius"][tf])
        cN.append(cn); cUV.append(cu)
        # real-world UVs are worked out in Open CASCADE winding (counter-clockwise front), then given the same corner swap
        rwUV.append(real_world_uv(P, z["tris"], tf, z["cornerUV"]).reshape(-1, 3, 2)[:, [0, 2, 1]].reshape(-1, 2))
        seg, sh = z["seg"], z["seg_sharp"]
        if len(seg):
            hard.append(seg[sh == 1] + off); opn.append(seg[sh == 2] + off)
        off += len(P)
    if not P_all:
        return
    P = np.concatenate(P_all).astype(np.float32); T = np.concatenate(T_all)
    geo.createPoints(P.tolist())
    geo.createPolygons(T.tolist(), True)
    pid = np.concatenate(part_idx)
    geo.addAttrib(hou.attribType.Prim, "part_idx", 0); geo.setPrimIntAttribValues("part_idx", pid.tolist())
    # texture-set candidates per master part (first placed copy decides): category, assembly group, part
    sets = {}
    for r, path in _selected_instances(hda, data):
        if r["master_idx"] in sets:
            continue
        segs = [x for x in r["group_path"].split("/") if x]
        grp = segs[1] if len(segs) > 2 else (segs[0] if segs else "CAD")
        sets[r["master_idx"]] = (r.get("category") or "Parts", grp, organize.seg(m["parts"][r["master_idx"]]["name"]))
    for j, nm in enumerate(("tex_category", "tex_group", "tex_part")):
        names = sorted({v[j] for v in sets.values()})
        idx = {n: i for i, n in enumerate(names)}
        lut = np.zeros(int(pid.max()) + 1, np.int32)
        for k, v in sets.items():
            if k < len(lut): lut[k] = idx[v[j]]
        geo.addAttrib(hou.attribType.Prim, nm + "_i", 0)
        geo.setPrimIntAttribValuesFromString(nm + "_i", lut[pid].astype(np.int32).tobytes())
        geo.addArrayAttrib(hou.attribType.Global, nm + "_names", hou.attribData.String, 1)
        geo.setGlobalAttribValue(nm + "_names", names)
    # per master: size (box diagonal) and whether Even Tessellation applies to it
    size_lut = np.zeros(int(pid.max()) + 1, np.float32); even_lut = np.zeros(int(pid.max()) + 1, np.int32)
    pats = _split_list(hda.evalParm("even_match")) if hda.parm("even_match") else []
    for r, path in _selected_instances(hda, data):
        k = r["master_idx"]
        if k < len(size_lut):
            size_lut[k] = data["parts"][r["master"]]["diag"]
            if pats and not even_lut[k]:
                cat = r.get("category", "")
                even_lut[k] = int(any(fnmatch.fnmatch(cat, t) or fnmatch.fnmatch(path, t) or fnmatch.fnmatch(r["cad_path"], t)
                                      or path.startswith(t.rstrip("/") + "/") for t in pats))
    geo.addAttrib(hou.attribType.Prim, "part_size", 0.0)
    geo.setPrimFloatAttribValuesFromString("part_size", size_lut[pid].astype(np.float32).tobytes())
    geo.addAttrib(hou.attribType.Prim, "even_sel", 0)
    geo.setPrimIntAttribValuesFromString("even_sel", even_lut[pid].astype(np.int32).tobytes())
    names = {k: (p["name"], p["uid"]) for k, p in enumerate(m["parts"])}
    geo.addAttrib(hou.attribType.Prim, "body_name", ""); geo.addAttrib(hou.attribType.Prim, "part_uid", "")
    geo.setPrimStringAttribValues("body_name", [names[i][0] for i in pid.tolist()])
    geo.setPrimStringAttribValues("part_uid", [names[i][1] for i in pid.tolist()])
    if want["a_face"]:
        geo.addAttrib(hou.attribType.Prim, "cad_face", 0); geo.setPrimIntAttribValues("cad_face", np.concatenate(face).tolist())
    if want["a_surf"]:
        ft = np.concatenate(ftype)
        geo.addAttrib(hou.attribType.Prim, "surf_type", "")
        geo.setPrimStringAttribValues("surf_type", [stypes[i] if i < len(stypes) else "other" for i in ft.tolist()])
        geo.addAttrib(hou.attribType.Prim, "surf_area", 0.0); geo.setPrimFloatAttribValues("surf_area", np.concatenate(farea).astype(float).tolist())
        geo.addAttrib(hou.attribType.Prim, "surf_axis", (0.0, 0.0, 0.0)); geo.setPrimFloatAttribValues("surf_axis", np.concatenate(faxis).astype(float).reshape(-1).tolist())
        geo.addAttrib(hou.attribType.Prim, "surf_origin", (0.0, 0.0, 0.0)); geo.setPrimFloatAttribValues("surf_origin", np.concatenate(forig).astype(float).reshape(-1).tolist())
        geo.findPrimAttrib("surf_axis").setOption("type", "vector"); geo.findPrimAttrib("surf_origin").setOption("type", "point")
        geo.addAttrib(hou.attribType.Prim, "surf_radius", (0.0, 0.0)); geo.setPrimFloatAttribValues("surf_radius", np.concatenate(frad).astype(float).reshape(-1).tolist())
    if want["a_n"]:
        geo.addAttrib(hou.attribType.Vertex, "N", (0.0, 0.0, 0.0))
        geo.setVertexFloatAttribValuesFromString("N", np.concatenate(cN).astype(np.float32).tobytes())
        geo.findVertexAttrib("N").setOption("type", "normal")      # so placement rotates / mirrors it
    uv = np.concatenate(rwUV); uv3 = np.zeros((len(uv), 3), np.float32); uv3[:, :2] = uv
    geo.addAttrib(hou.attribType.Vertex, "uv", (0.0, 0.0, 0.0))            # real-world (mm) per CAD face; laid out later
    geo.setVertexFloatAttribValuesFromString("uv", uv3.tobytes())
    geo.findVertexAttrib("uv").setOption("type", "texturecoord")
    if want["a_uv"]:
        uv = np.concatenate(cUV); uv3 = np.zeros((len(uv), 3), np.float32); uv3[:, :2] = uv
        geo.addAttrib(hou.attribType.Vertex, "cad_uv", (0.0, 0.0, 0.0))     # raw CAD surface parameters
        geo.setVertexFloatAttribValuesFromString("cad_uv", uv3.tobytes())
    if want["a_cd"] and any(p.get("color") for p in m["parts"]):
        cd = np.array([(p.get("color") or (0.8, 0.8, 0.8)) for p in m["parts"]], np.float32)
        geo.addAttrib(hou.attribType.Prim, "Cd", (1.0, 1.0, 1.0))
        geo.setPrimFloatAttribValuesFromString("Cd", cd[pid].tobytes())
    h = np.concatenate(hard).reshape(-1) if hard else np.zeros(0, np.int32)
    o = np.concatenate(opn).reshape(-1) if opn else np.zeros(0, np.int32)
    geo.addArrayAttrib(hou.attribType.Global, "cad_hard_pairs", hou.attribData.Int, 1)
    geo.addArrayAttrib(hou.attribType.Global, "cad_open_pairs", hou.attribData.Int, 1)
    geo.setGlobalAttribValue("cad_hard_pairs", h.tolist()); geo.setGlobalAttribValue("cad_open_pairs", o.tolist())
    for k, v in (("cad_source", m["source"]["path"]), ("cad_format", m["source"]["format"]), ("cad_units", m.get("units", "mm")),
                 ("cad_stats", json.dumps(m.get("stats", {}))), ("cad_settings", json.dumps(m.get("settings", {}))),
                 ("cad_organize", json.dumps(data["stats"]))):
        geo.addAttrib(hou.attribType.Global, k, ""); geo.setGlobalAttribValue(k, v)

MODES = ("cad", "bbox", "axis", "custom")

def pivot_rules(hda):
    """Pivot Rules multiparm -> [(patterns, mode, anchor%)]; first match wins, else the global Pivot."""
    out = []
    for k in range(1, (hda.evalParm("pivot_rules") if hda.parm("pivot_rules") else 0) + 1):
        if not hda.evalParm("pr_on%d" % k):
            continue
        pats = _split_list(hda.evalParm("pr_match%d" % k))
        if pats:
            an = np.array([hda.evalParm("pr_anchor%d%s" % (k, c)) for c in "xyz"], float)
            out.append((pats, int(hda.evalParm("pr_mode%d" % k)), an))
    return out

def _token(t, r, info, vis):
    return {"@axis": bool(info.get("rot_axis")), "@origin": r["origin_at_zero"], "@thin": info.get("thin", False),
            "@open": not info.get("closed", True), "@dup": r["uid"] != r["master"], "@mirrored": r.get("mirrored", False),
            "@hidden": vis.get(r["i"], 1.0) <= 0.0, "@all": True}.get(t.lower(), False)

def rule_for(rules, r, path, info, vis):
    """Patterns match the category (Fasteners*), the organised or CAD path (*/Wheels/*), or a token:
    @axis @origin @thin @open @dup @mirrored @hidden @all. A leading ! negates one pattern (all must hold then)."""
    cat = r.get("category", "")
    def hit(t):
        if t.startswith("@"):
            return _token(t, r, info, vis)
        return fnmatch.fnmatch(cat, t) or fnmatch.fnmatch(path, t) or fnmatch.fnmatch(r["cad_path"], t) \
            or path.startswith(t.rstrip("/") + "/")
    for pats, mode, an in rules:
        pos = [t for t in pats if not t.startswith("!")]
        neg = [t[1:] for t in pats if t.startswith("!")]
        if (not pos or any(hit(t) for t in pos)) and not any(hit(t) for t in neg):
            return mode, an
    return None

def _pivot_local(hda, info, mode=None, anchor=None):
    """Pivot in the part's local frame for the chosen mode. None = keep the CAD origin."""
    if mode is None:
        mode = hda.evalParm("pivot_mode")        # 0 CAD origin (inherit), 1 bbox centre, 2 rotation axis, 3 custom
    if mode == 0:
        return None
    lo, hi = np.array(info["lo"]), np.array(info["hi"])
    c = (lo + hi) / 2
    if mode == 1:
        return c
    if mode == 2:
        if info.get("rot_axis"):
            a = np.array(info["rot_axis"]); p0 = np.array(info["rot_point"])
            return p0 + a * float((c - p0) @ a)     # point on the axis level with the box centre
        return c
    if anchor is None:
        anchor = np.array([hda.evalParm("anchor_appliedx"), hda.evalParm("anchor_appliedy"), hda.evalParm("anchor_appliedz")])
    return c + np.asarray(anchor, float) / 100.0 * (hi - lo) / 2

def cook_instances(node):
    """One point per placed body: P = pivot in world, 3@transform, v@pivot (local), and all organise attributes."""
    hda = node.parent()
    geo = node.geometry(); geo.clear()
    data = organised(hda)
    sel = _selected_instances(hda, data)
    if not sel:
        return
    parts = data["parts"]
    vis = visibility(hda, data)
    rules = pivot_rules(hda)
    W = np.array([r["world"] for r, _ in sel], np.float64).reshape(-1, 4, 4)
    piv, rule_hit = [], []
    for r, path in sel:
        info = parts[r["master"]]
        rm = rule_for(rules, r, path, info, vis) if rules else None
        pl = _pivot_local(hda, info, *rm) if rm else _pivot_local(hda, info)
        piv.append(np.zeros(3) if pl is None else pl)
        rule_hit.append(MODES[rm[0]] if rm else "")
    piv = np.array(piv)
    Pw = np.einsum("ni,nij->nj", piv, W[:, :3, :3]) + W[:, 3, :3]
    geo.createPoints(Pw.tolist())
    def add(name, default, vals, kind):
        geo.addAttrib(hou.attribType.Point, name, default)
        if kind == "s": geo.setPointStringAttribValues(name, vals)
        elif kind == "i": geo.setPointIntAttribValues(name, [int(v) for v in vals])
        else: geo.setPointFloatAttribValues(name, [float(x) for v in vals for x in (v if hasattr(v, "__len__") else [v])])
    add("transform", tuple([1.0, 0, 0, 0, 1.0, 0, 0, 0, 1.0]), W[:, :3, :3].reshape(-1, 9).tolist(), "f")
    add("pivot", (0.0, 0.0, 0.0), piv.tolist(), "f")
    add("part_idx", 0, [r["master_idx"] for r, _ in sel], "i")
    add("path", "", [p for _, p in sel], "s")
    add("name", "", [p.rstrip("/").split("/")[-1] for _, p in sel], "s")
    add("cad_path", "", [r["cad_path"] for r, _ in sel], "s")
    add("group_path", "", [r["group_path"] for r, _ in sel], "s")
    add("group_kind", "", [r.get("group_kind", "") for r, _ in sel], "s")
    add("category", "", [r.get("category", "") for r, _ in sel], "s")
    add("body_uid", "", [r["uid"] for r, _ in sel], "s")
    add("is_duplicate", 0, [r["uid"] != r["master"] for r, _ in sel], "i")
    add("cad_origin", (0.0, 0.0, 0.0), W[:, 3, :3].tolist(), "f")
    add("origin_at_zero", 0, [r["origin_at_zero"] for r, _ in sel], "i")
    add("has_rot_axis", 0, [bool(parts[r["master"]].get("rot_axis")) for r, _ in sel], "i")
    add("mirrored", 0, (np.linalg.det(W[:, :3, :3]) < 0).tolist(), "i")
    add("inst_i", 0, [r["i"] for r, _ in sel], "i")
    add("thin_sheet", 0, [parts[r["master"]].get("thin", False) for r, _ in sel], "i")
    add("thickness_mm", 0.0, [parts[r["master"]].get("thickness", 0.0) for r, _ in sel], "f")
    add("visibility", -1.0, [vis.get(r["i"], -1.0) for r, _ in sel], "f")
    add("hidden", 0, [vis.get(r["i"], 1.0) <= 0.0 for r, _ in sel], "i")
    add("pivot_rule", "", rule_hit, "s")

def cook_report(node):
    """One point per placed body at its world box centre, with everything known about it."""
    hda = node.parent()
    geo = node.geometry(); geo.clear()
    try:
        m = _manifest(hda.evalParm("cache_dir")); data = organised(hda)
    except hou.NodeError:
        return
    parts_m = {p["uid"]: p for p in m["parts"]}
    sel = _selected_instances(hda, data)
    if not sel:
        return
    vis = visibility(hda, data)
    c = [((np.array(r["wlo"]) + np.array(r["whi"])) / 2).tolist() for r, _ in sel]
    geo.createPoints(c)
    rows = {
        "name": ("s", lambda r, p: p.rstrip("/").split("/")[-1]),
        "path": ("s", lambda r, p: p),
        "cad_path": ("s", lambda r, p: r["cad_path"]),
        "group_path": ("s", lambda r, p: r["group_path"]),
        "category": ("s", lambda r, p: r.get("category", "")),
        "group_kind": ("s", lambda r, p: r.get("group_kind", "")),
        "body_kind": ("s", lambda r, p: data["parts"][r["master"]]["kind"]),
        "status": ("s", lambda r, p: parts_m.get(r["uid"], {}).get("status", "")),
        "error": ("s", lambda r, p: parts_m.get(r["uid"], {}).get("error", "")),
        "duplicate_of": ("s", lambda r, p: "" if r["uid"] == r["master"] else parts_m.get(r["master"], {}).get("name", r["master"])),
        "n_tris": ("i", lambda r, p: data["parts"][r["master"]]["n_tris"]),
        "size_mm": ("f", lambda r, p: float(np.linalg.norm(np.array(r["whi"]) - np.array(r["wlo"])))),
        "has_rot_axis": ("i", lambda r, p: bool(data["parts"][r["master"]].get("rot_axis"))),
        "origin_at_zero": ("i", lambda r, p: r["origin_at_zero"]),
        "mirrored": ("i", lambda r, p: r.get("mirrored", False)),
        "closed": ("i", lambda r, p: data["parts"][r["master"]].get("closed", True)),
        "thickness_mm": ("f", lambda r, p: data["parts"][r["master"]].get("thickness", 0.0)),
        "thin_sheet": ("i", lambda r, p: data["parts"][r["master"]].get("thin", False)),
        "visibility": ("f", lambda r, p: vis.get(r["i"], -1.0)),
        "hidden": ("i", lambda r, p: vis.get(r["i"], 1.0) <= 0.0),
        "convert_seconds": ("f", lambda r, p: parts_m.get(r["uid"], {}).get("seconds", 0.0)),
    }
    for nm, (kind, fn) in rows.items():
        vals = [fn(r, p) for r, p in sel]
        default = {"s": "", "i": 0, "f": 0.0}[kind]
        geo.addAttrib(hou.attribType.Point, nm, default)
        if kind == "s": geo.setPointStringAttribValues(nm, [str(v) for v in vals])
        elif kind == "i": geo.setPointIntAttribValues(nm, [int(v) for v in vals])
        else: geo.setPointFloatAttribValues(nm, [float(v) for v in vals])
    geo.addAttrib(hou.attribType.Global, "cad_organize", ""); geo.setGlobalAttribValue("cad_organize", json.dumps(data["stats"]))


def cook_curves(node):
    """CAD B-rep edges of every needed master part as polylines (same point numbering per part as LOAD_parts),
    placed later by Copy to Points with part_idx. Edge set: 0 sharp + open, 1 all CAD edges, 2 open only."""
    hda = node.parent()
    geo = node.geometry(); geo.clear()
    cache = hda.evalParm("cache_dir")
    m = _manifest(cache)
    data = organised(hda)
    needed = {r["master_idx"] for r, _ in _selected_instances(hda, data)}
    which = hda.evalParm("curve_edges")
    P_all, S_all, pid, kind = [], [], [], []
    off = 0
    for k, p in enumerate(m["parts"]):
        if p.get("status") != "ok" or k not in needed:
            continue
        z = np.load(os.path.join(cache, "parts", p["file"]))
        seg, sh = z["seg"], z["seg_sharp"]
        keep = {0: sh >= 1, 1: np.ones(len(sh), bool), 2: sh == 2}[which] if len(seg) else np.zeros(0, bool)
        seg, sh = seg[keep], sh[keep]
        if not len(seg):
            continue
        used, inv = np.unique(seg.reshape(-1), return_inverse=True)     # only the points the edges use
        P_all.append(z["P"][used]); S_all.append(inv.reshape(-1, 2) + off)
        pid.append(np.full(len(seg), k, np.int32)); kind.append(sh)
        off += len(used)
    if not P_all:
        return
    geo.createPoints(np.concatenate(P_all).astype(np.float32).tolist())
    geo.createPolygons(np.concatenate(S_all).tolist(), False)
    geo.addAttrib(hou.attribType.Prim, "part_idx", 0)
    geo.setPrimIntAttribValues("part_idx", np.concatenate(pid).tolist())
    geo.addAttrib(hou.attribType.Prim, "edge_kind", "")
    names = {0: "smooth", 1: "sharp", 2: "open"}
    geo.setPrimStringAttribValues("edge_kind", [names.get(int(v), "smooth") for v in np.concatenate(kind)])


def cook_vis_samples(node):
    """Sample points for the hidden-part test: per placed part, triangle centres picked by area (deterministic),
    in world space, with inst_i. Detail ray_len = 2 x the assembly diagonal."""
    hda = node.parent()
    geo = node.geometry(); geo.clear()
    cache = hda.evalParm("cache_dir")
    m = _manifest(cache); data = organised(hda)
    sel = _selected_instances(hda, data)
    if not sel:
        return
    K = max(4, int(hda.evalParm("vis_samples")))
    local = {}
    for r, _ in sel:
        k = r["master_idx"]
        if k in local:
            continue
        z = np.load(os.path.join(cache, "parts", m["parts"][k]["file"]))
        P, T = z["P"].astype(np.float64), z["tris"]
        a, b, c = P[T[:, 0]], P[T[:, 1]], P[T[:, 2]]
        ar = np.linalg.norm(np.cross(b - a, c - a), axis=1)
        cdf = np.cumsum(ar); cdf /= cdf[-1] if cdf[-1] > 0 else 1
        pick = np.searchsorted(cdf, (np.arange(K) + 0.5) / K)
        pick = np.unique(np.minimum(pick, len(T) - 1))
        local[k] = (a[pick] + b[pick] + c[pick]) / 3.0
    pts, ids, dg = [], [], []
    for r, _ in sel:
        W = np.array(r["world"]).reshape(4, 4)
        q = local[r["master_idx"]] @ W[:3, :3] + W[3, :3]
        pts.append(q); ids.append(np.full(len(q), r["i"], np.int32))
        dg.append(np.full(len(q), data["parts"][r["master"]]["diag"], np.float32))
    pts = np.concatenate(pts)
    geo.createPoints(pts.astype(np.float32).tolist())
    geo.addAttrib(hou.attribType.Point, "inst_i", 0)
    geo.setPointIntAttribValues("inst_i", np.concatenate(ids).tolist())
    geo.addAttrib(hou.attribType.Point, "pdiag", 0.0)
    geo.setPointFloatAttribValues("pdiag", np.concatenate(dg).astype(float).tolist())
    lo = np.min([r["wlo"] for r, _ in sel], axis=0); hi = np.max([r["whi"] for r, _ in sel], axis=0)
    geo.addAttrib(hou.attribType.Global, "ray_len", 0.0)
    geo.setGlobalAttribValue("ray_len", float(2.0 * np.linalg.norm(hi - lo) + 1.0))
    geo.addAttrib(hou.attribType.Global, "asm_diag", 0.0)
    geo.setGlobalAttribValue("asm_diag", float(np.linalg.norm(hi - lo)))
