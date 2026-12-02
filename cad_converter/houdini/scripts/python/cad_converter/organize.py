"""Organise a converted cache: duplicate detection, classification, organised hierarchy, pivots, rotation axes.
Pure numpy + json (runs inside Houdini, no CAD kernel). Result cached as organize_<hash>.json in the cache folder.

Conventions: matrices are Houdini row-vector 4x4 (p_world = p_local @ M). A duplicate part D of master A has
X with p_D = p_A @ X, so an instance of D is drawn as master A with world X @ W.
"""
import os, re, json, hashlib, time
import numpy as np

ORG_VERSION = 4
DEFAULT_OPTS = {"dedupe": True, "dedupe_tol": 1e-4, "cluster_gap": 1.0, "flat_bag_min": 20,
                "merge_mirrored": False, "thin_mm": 3.0, "thin_rel": 0.03, "rule_files": []}

# ----------------------------------------------------------------------------- helpers
def _root():
    return os.environ.get("CAD_CONVERTER_ROOT") or os.path.join(os.environ["HOUDINI_USER_PREF_DIR"], "cad_converter")

def rule_layers(extra=()):
    """Rule files in priority order, lowest first: the tool default, then project / scene / node overrides."""
    out = [os.path.join(_root(), "classify_rules.json")]
    for p in extra or ():
        if p and os.path.isfile(p) and os.path.normcase(os.path.abspath(p)) not in [os.path.normcase(os.path.abspath(q)) for q in out]:
            out.append(p)
    return out

def merge_rules(layers):
    """Later files win. A category with the same name replaces the earlier one (or extends it with "extend": true);
    new categories are checked before the inherited ones. Patterns / digits are overridden when present."""
    cats, top = [], {}
    for p in layers:
        r = json.load(open(p, encoding="utf-8"))
        new = []
        for c in r.get("categories", []):
            old = next((x for x in cats if x["name"] == c["name"]), None)
            if old is not None:
                if c.get("extend"):
                    old["keywords"] = list(c.get("keywords", [])) + old["keywords"]
                else:
                    old["keywords"] = list(c.get("keywords", []))
            else:
                new.append({"name": c["name"], "keywords": list(c.get("keywords", []))})
        cats = new + cats
        for k in ("purchased_pattern", "custom_pattern", "custom_family_digits"):
            if k in r:
                top[k] = r[k]
    return cats, top

def load_rules(extra=()):
    layers = rule_layers(extra)
    cats, r = merge_rules(layers)
    cats = [(c["name"], [re.compile(k, re.I) for k in c["keywords"]]) for c in cats if c["keywords"]]
    return {"cats": cats, "purchased": re.compile(r.get("purchased_pattern", "$^")),
            "custom": re.compile(r.get("custom_pattern", "$^"), re.I), "fam_digits": int(r.get("custom_family_digits", 2)),
            "mtime": [[p, os.path.getmtime(p)] for p in layers], "layers": layers}

def classify(name, rules):
    """-> (category path, family or '')"""
    for cat, pats in rules["cats"]:
        if any(p.search(name) for p in pats):
            return cat, ""
    if rules["purchased"].search(name):
        return "Purchased", ""
    m = rules["custom"].match(name)
    if m:
        num = m.group(0)
        fam = num[:-rules["fam_digits"]] + "x" * rules["fam_digits"] if len(num) > rules["fam_digits"] + 3 else num
        return "Custom", fam
    return "Parts", ""

_SAN = re.compile(r"[^A-Za-z0-9_.\-]+")
def seg(s, maxlen=60):
    s = s.replace("Ø", "D").replace("ø", "d")
    s = _SAN.sub("_", s).strip("_.") or "item"
    return s[:maxlen]

def _opts_hash(opts, rules_mtime, manifest_mtime):
    k = json.dumps({"v": ORG_VERSION, "o": opts, "r": rules_mtime, "m": manifest_mtime}, sort_keys=True)
    return hashlib.sha1(k.encode()).hexdigest()[:10]

def _corners(lo, hi):
    return np.array([[x, y, z] for x in (lo[0], hi[0]) for y in (lo[1], hi[1]) for z in (lo[2], hi[2])])

def _kabsch(A, B):
    """row-vector rigid fit B ~ A @ R + t. Tries the proper rotation and, when the best fit is a reflection,
    the mirror too. Returns (X 4x4, residual, det) of the better fit (det -1 = mirrored copy)."""
    ca, cb = A.mean(0), B.mean(0)
    H = (A - ca).T @ (B - cb)
    U, S, Vt = np.linalg.svd(H)
    d = np.sign(np.linalg.det(U @ Vt)) or 1.0
    cands = [U @ np.diag([1.0, 1.0, d]) @ Vt]          # proper rotation
    if d < 0:
        cands.append(U @ Vt)                            # reflection (mirrored copy)
    best = None
    for R in cands:
        t = cb - ca @ R
        res = float(np.abs(A @ R + t - B).max())
        if best is None or res < best[1]:
            X = np.eye(4); X[:3, :3] = R; X[3, :3] = t
            best = (X, res, float(np.sign(np.linalg.det(R))))
    return best

def _rot_axis(z, diag):
    """Shared axis of cylinder / cone / torus faces (area-weighted). -> (dir, point_on_axis) or None"""
    ft = z["face_type"]; area = z["face_area"].astype(float)
    rot = np.isin(ft, (1, 2, 4))
    if area.sum() <= 0 or area[rot].sum() < 0.25 * area.sum():
        return None
    ax = z["face_axis"][rot].astype(float); org = z["face_origin"][rot].astype(float); w = area[rot]
    # dominant direction (sign-free)
    best, best_w = None, 0.0
    for i in np.argsort(-w)[:20]:
        a = ax[i] / (np.linalg.norm(ax[i]) or 1)
        agree = np.abs(ax @ a) > 0.999
        if w[agree].sum() > best_w:
            best, best_w = (a, agree), w[agree].sum()
    if best is None or best_w < 0.6 * w.sum():
        return None
    a, agree = best
    o = org[agree]; ww = w[agree]
    p0 = (o * ww[:, None]).sum(0) / ww.sum()
    # origins must lie on one line
    d = o - p0; perp = d - np.outer(d @ a, a)
    if np.sqrt((np.linalg.norm(perp, axis=1) ** 2 * ww).sum() / ww.sum()) > 0.01 * max(diag, 1e-6):
        return None
    return a, p0

# ----------------------------------------------------------------------------- main
def ensure(cache, opts=None, force=False, log=None):
    opts = dict(DEFAULT_OPTS, **(opts or {}))
    man_p = os.path.join(cache, "manifest.json")
    rules = load_rules(opts.get("rule_files"))
    h = _opts_hash(opts, rules["mtime"], os.path.getmtime(man_p))
    out = os.path.join(cache, "organize_%s.json" % h)
    if os.path.exists(out) and not force:
        return json.load(open(out)), out
    data = build(cache, opts, rules, log)
    data["hash"] = h; data["rule_layers"] = rules["layers"]
    tmp = out + ".tmp"; json.dump(data, open(tmp, "w")); os.replace(tmp, out)
    return data, out

def build(cache, opts, rules, log=None):
    t0 = time.time()
    m = json.load(open(os.path.join(cache, "manifest.json")))
    nodes = m["nodes"]; parts = m["parts"]
    # ---- per unique part
    P, info = {}, {}
    for k, p in enumerate(parts):
        if p.get("status") != "ok":
            continue
        z = np.load(os.path.join(cache, "parts", p["file"]))
        pts = z["P"].astype(np.float64)
        lo, hi = pts.min(0), pts.max(0)
        diag = float(np.linalg.norm(hi - lo))
        area = float(z["face_area"].sum())
        ra = _rot_axis(z, diag)
        T = z["tris"]
        a, b, c = pts[T[:, 0]], pts[T[:, 1]], pts[T[:, 2]]
        vol = float(abs(np.einsum("ij,ij->i", a, np.cross(b, c)).sum()) / 6.0)
        tri_area = float(np.linalg.norm(np.cross(b - a, c - a), axis=1).sum() / 2.0)
        n_open = int((z["seg_sharp"] == 2).sum()) if "seg_sharp" in z.files else 0
        closed = n_open == 0
        thick = 2.0 * vol / tri_area if (closed and tri_area > 0) else 0.0
        thin = (not closed) or (thick < opts["thin_mm"] and thick < opts["thin_rel"] * max(diag, 1e-9))
        info[p["uid"]] = {"idx": k, "lo": lo.tolist(), "hi": hi.tolist(), "diag": diag, "area": area,
                          "volume": vol if closed else 0.0, "thickness": round(thick, 4), "open_edges": n_open,
                          "closed": closed, "thin": bool(thin),
                          "n_pts": int(len(pts)), "n_tris": int(len(z["tris"])), "faces": int(len(z["face_type"])),
                          "rot_axis": ra[0].tolist() if ra else None, "rot_point": ra[1].tolist() if ra else None,
                          "kind": "solid" if "_solid_" in p["name"] else ("shell" if "_shell_" in p["name"] else "faces")}
        P[p["uid"]] = pts
    # ---- duplicates (identical tessellation of identical CAD geometry -> same point count & order)
    dup = {}
    mirrored_candidates = 0
    if opts["dedupe"]:
        buckets = {}
        for uid, d in info.items():
            key = (d["n_pts"], d["n_tris"], d["faces"])
            buckets.setdefault(key, []).append(uid)
        for key, uids in buckets.items():
            masters = []
            for uid in uids:
                d = info[uid]
                hit = None
                for mu in masters:
                    md = info[mu]
                    if abs(md["area"] - d["area"]) > 1e-3 * max(md["area"], 1e-9):
                        continue
                    X, res, det = _kabsch(P[mu], P[uid])
                    if res <= opts["dedupe_tol"] * max(md["diag"], 1e-6) + 1e-6:
                        if det > 0:
                            hit = (mu, X, False); break
                        mirrored_candidates += 1
                        if opts["merge_mirrored"]:
                            hit = (mu, X, True); break
                if hit:
                    dup[uid] = {"master": hit[0], "X": hit[1].reshape(-1).tolist(), "mirrored": hit[2]}
                else:
                    masters.append(uid)
    # ---- instances: effective master + world, world bbox, CAD origin
    inst_out = []
    leaf_of = {}
    for i, ins in enumerate(m["instances"]):
        uid = ins["uid"]
        if uid not in info:
            continue
        W = np.array(ins["world"]).reshape(4, 4)
        mu, Weff = uid, W
        if uid in dup:
            mu = dup[uid]["master"]
            Weff = np.array(dup[uid]["X"]).reshape(4, 4) @ W
        mi = info[mu]
        c = _corners(np.array(mi["lo"]), np.array(mi["hi"])) @ Weff[:3, :3] + Weff[3, :3]
        rec = {"i": i, "uid": uid, "master": mu, "master_idx": mi["idx"], "world": Weff.reshape(-1).tolist(),
               "node": ins["node"], "body": ins["name"], "cad_path": ins["path"],
               "mirrored": bool(np.linalg.det(Weff[:3, :3]) < 0),
               "wlo": c.min(0).tolist(), "whi": c.max(0).tolist(),
               "origin_at_zero": bool(np.allclose(Weff[3, :3], 0, atol=1e-6))}
        inst_out.append(rec)
        leaf_of.setdefault(ins["node"], []).append(rec)
    # ---- classification + organised paths
    children = {}
    for n in nodes:
        children.setdefault(n["parent"], []).append(n["id"])
    def chain(nid):
        out = []
        while nid != -1:
            out.append(nodes[nid]); nid = nodes[nid]["parent"]
        return out[::-1]
    tops = children.get(-1, [])
    top_name = seg(nodes[tops[0]]["name"]) if len(tops) == 1 else "CAD"
    # pass 1: product path per CAD leaf (without copy numbering)
    cat_summary = {}
    leaf_info = []
    for nid, recs in leaf_of.items():
        ch = chain(nid)                        # [top, level1, ..., leaf]
        prod = ch[-1]["name"]
        cat, fam = classify(prod, rules)
        # level-1 group under the top assembly (e.g. "IV-RPAS-240000_IB2.0 Only"), unless the leaf IS level 1
        base = "/" + top_name
        if len(tops) > 1:
            base = "/CAD"
            ch = [{"name": "CAD"}] + ch
        if len(ch) >= 3:
            base += "/" + seg(ch[1]["name"])
        sub = ch[2:-1]                          # authored sub-assemblies between level 1 and the leaf
        if sub:
            path = base + "/Assemblies/" + "/".join(seg(s["name"]) for s in sub) + "/" + seg(prod)
        elif cat == "Custom":
            path = base + "/Custom/" + seg(fam) + "/" + seg(prod)
        elif cat != "Parts":
            path = base + "/" + cat + "/" + seg(prod)
        else:
            path = base + "/" + seg(prod)
        leaf_info.append((nid, recs, prod, cat, path))
        cat_summary[cat] = cat_summary.get(cat, 0) + 1
    # pass 2: copies of the same product under the same parent group -> <product>_x<count>/<product>_<nn>
    count = {}
    for li in leaf_info:
        count[li[4]] = count.get(li[4], 0) + 1
    seen = {}
    for nid, recs, prod, cat, path in leaf_info:
        if count[path] > 1:
            seen[path] = seen.get(path, 0) + 1
            path = path + "_x%d/%s_%02d" % (count[path], seg(prod), seen[path])
        # bodies: flat bag -> spatial clusters; several bodies -> body leaf; one body -> the product itself
        if len(recs) >= opts["flat_bag_min"]:
            for cname, grp in _split_bag(recs, opts["cluster_gap"]):
                for r in grp:
                    r["group_path"] = "%s/%s/%s" % (path, cname, seg(r["body"]))
                    r["group_kind"] = "cluster"; r["category"] = cat
        else:
            for r in recs:
                r["group_path"] = path if len(recs) == 1 else "%s/%s" % (path, seg(r["body"]))
                r["group_kind"] = "part" if len(recs) == 1 else "body"; r["category"] = cat
    # ---- group table (every ancestor path of every instance): bbox, counts, pivot
    groups = {}
    for r in inst_out:
        segs = r["group_path"].strip("/").split("/")
        for d in range(1, len(segs)):
            g = "/" + "/".join(segs[:d])
            e = groups.setdefault(g, {"lo": [1e30] * 3, "hi": [-1e30] * 3, "n": 0, "tris": 0})
            e["lo"] = np.minimum(e["lo"], r["wlo"]).tolist(); e["hi"] = np.maximum(e["hi"], r["whi"]).tolist()
            e["n"] += 1; e["tris"] += info[r["master"]]["n_tris"]
    for g in groups.values():
        g["pivot"] = ((np.array(g["lo"]) + np.array(g["hi"])) / 2).tolist()
    uniq_loaded = len({r["master"] for r in inst_out})
    stats = {"parts_converted": len(info), "parts_loaded": uniq_loaded, "duplicates_found": len(dup),
             "mirrored_candidates": mirrored_candidates, "instances": len(inst_out),
             "tris_loaded": int(sum(info[u]["n_tris"] for u in {r["master"] for r in inst_out})),
             "tris_placed": int(sum(info[r["master"]]["n_tris"] for r in inst_out)),
             "with_rot_axis": sum(1 for d in info.values() if d["rot_axis"]),
             "origin_at_zero": sum(1 for r in inst_out if r["origin_at_zero"]),
             "solids": sum(1 for d in info.values() if d["kind"] == "solid"),
             "shells": sum(1 for d in info.values() if d["kind"] == "shell"),
             "mirrored_merged": sum(1 for d in dup.values() if d.get("mirrored")),
             "thin_parts": sum(1 for d in info.values() if d["thin"] and d["closed"]),
             "open_parts": sum(1 for d in info.values() if not d["closed"]),
             "categories": cat_summary, "seconds": round(time.time() - t0, 2)}
    return {"version": ORG_VERSION, "opts": opts, "stats": stats, "parts": info, "dup": dup,
            "instances": inst_out, "groups": groups}

def _clusters(recs, gap):
    """union-find over bodies whose world boxes touch (expanded by gap)."""
    lo = np.array([r["wlo"] for r in recs]) - gap / 2.0
    hi = np.array([r["whi"] for r in recs]) + gap / 2.0
    n = len(recs); parent = list(range(n))
    def find(a):
        while parent[a] != a:
            parent[a] = parent[parent[a]]; a = parent[a]
        return a
    for i in range(n):
        ov = np.all((lo[i] <= hi) & (hi[i] >= lo), axis=1)
        for j in np.nonzero(ov)[0]:
            if j > i:
                a, b = find(i), find(j)
                if a != b: parent[b] = a
    return [find(i) for i in range(n)]


def _split_bag(recs, gap):
    """A flat bag of bodies -> named sub-groups.
    1. 'major' bodies (box diagonal > 25 % of the bag) get their own group - big panels touch everything.
    2. the rest are clustered by touching boxes (gap-expanded).
    3. any cluster still holding > 40 % of the bodies is split into spatial octants of its box."""
    lo = np.array([r["wlo"] for r in recs]); hi = np.array([r["whi"] for r in recs])
    bag = float(np.linalg.norm(hi.max(0) - lo.min(0)))
    dg = np.linalg.norm(hi - lo, axis=1)
    major = [r for r, d in zip(recs, dg) if d > 0.25 * bag]
    rest = [r for r, d in zip(recs, dg) if d <= 0.25 * bag]
    out = []
    if major:
        out.append(("major_bodies", major))
    if rest:
        labs = _clusters(rest, gap)
        groups = {}
        for r, l in zip(rest, labs):
            groups.setdefault(l, []).append(r)
        final = []
        for g in groups.values():
            if len(g) > 0.4 * len(recs) and len(g) > 8:
                c = np.array([(np.array(r["wlo"]) + np.array(r["whi"])) / 2 for r in g])
                mid = (c.min(0) + c.max(0)) / 2
                oct_ = {}
                for r, cc in zip(g, c):
                    key = tuple((cc > mid).astype(int))
                    oct_.setdefault(key, []).append(r)
                final += list(oct_.values())
            else:
                final.append(g)
        final.sort(key=lambda g: -len(g))
        for i, g in enumerate(final):
            lo_g = np.min([r["wlo"] for r in g], axis=0); hi_g = np.max([r["whi"] for r in g], axis=0)
            if len(g) == 1:
                name = "single_%03d" % (i + 1)
            else:
                name = "cluster_%03d_%dbodies" % (i + 1, len(g))
            out.append((name, g))
    return out
