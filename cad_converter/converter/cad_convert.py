"""CAD Converter 1.0 - converter (runs in the local runtime venv, never inside Houdini).

  python -I cad_convert.py --job <cache>/job.json            main process: read file, assembly, dispatch
  python -I cad_convert.py --worker <cache>/work/w###.json   worker: tessellate a list of parts

Reads STEP / IGES with Open CASCADE (XDE: names, colours, assembly, instances), writes one .npz per
unique part plus manifest.json into the cache folder. Each worker is a separate process with a time
limit per part; a part that crashes or times out is retried alone and then marked failed.
Units: Open CASCADE converts everything to millimetres on read.
"""
import os, sys, json, time, math, shutil, subprocess, traceback
import numpy as np

SCHEMA = 1
CONVERTER_VERSION = "1.0.0"

# ----------------------------------------------------------------------------- small helpers
def jload(p):
    with open(p) as f: return json.load(f)

def jsave(p, d):
    tmp = p + ".tmp"
    with open(tmp, "w") as f: json.dump(d, f, indent=1)
    os.replace(tmp, p)

def sniff(path):
    """Format by content, not extension: STEP / IGES / STL_ASCII / STL_BINARY / UNKNOWN."""
    size = os.path.getsize(path)
    with open(path, "rb") as f:
        head = f.read(4096)
    txt = head.decode("latin-1", "ignore")
    if txt.lstrip().upper().startswith("ISO-10303-21"):
        return "STEP"
    lines = txt.splitlines()
    if lines and len(lines[0]) >= 73 and lines[0][72] in "SFG" and lines[0][73:80].strip().isdigit():
        return "IGES"
    if size >= 84:
        n = int.from_bytes(head[80:84], "little")
        if 84 + 50 * n == size:
            return "STL_BINARY"
    if txt.lstrip().lower().startswith("solid"):
        return "STL_ASCII"
    return "UNKNOWN"

class Progress:
    def __init__(self, path):
        self.path, self.t0, self.d = path, time.time(), {}
    def __call__(self, **k):
        self.d.update(k); self.d["elapsed"] = round(time.time() - self.t0, 1)
        try: jsave(self.path, self.d)
        except Exception: pass

# ----------------------------------------------------------------------------- reading (main process)
def read_xde(path, fmt, log):
    from OCP.TDocStd import TDocStd_Document
    from OCP.TCollection import TCollection_ExtendedString
    from OCP.XCAFApp import XCAFApp_Application
    from OCP.IFSelect import IFSelect_RetDone
    doc = TDocStd_Document(TCollection_ExtendedString("XmlOcaf"))
    XCAFApp_Application.GetApplication_s().InitDocument(doc)
    if fmt == "STEP":
        from OCP.STEPCAFControl import STEPCAFControl_Reader as R
    else:
        from OCP.IGESCAFControl import IGESCAFControl_Reader as R
    r = R()
    for m in ("SetNameMode", "SetColorMode", "SetLayerMode"):
        try: getattr(r, m)(True)
        except Exception: pass
    t = time.time()
    if r.ReadFile(path) != IFSelect_RetDone:
        raise RuntimeError("Open CASCADE could not read the file")
    log("read %.1fs" % (time.time() - t)); t = time.time()
    if not r.Transfer(doc):
        raise RuntimeError("transfer to document failed")
    log("transfer %.1fs" % (time.time() - t))
    return doc

def label_entry(lab):
    from OCP.TDF import TDF_Tool
    from OCP.TCollection import TCollection_AsciiString
    s = TCollection_AsciiString()
    TDF_Tool.Entry_s(lab, s)
    return s.ToCString()

def label_name(lab):
    from OCP.TDataStd import TDataStd_Name
    a = TDataStd_Name()
    try:
        if lab is None or lab.IsNull() or not lab.IsAttribute(TDataStd_Name.GetID_s()):
            return ""          # NB: FindAttribute on a label WITHOUT the attribute crashes in OCP 8 - always check first
        if lab.FindAttribute(TDataStd_Name.GetID_s(), a):
            e = a.Get()
            try: return e.ToExtString()
            except Exception:
                from OCP.TCollection import TCollection_AsciiString
                return TCollection_AsciiString(e).ToCString()
    except Exception:
        pass
    return ""

def label_color(ct, lab):
    from OCP.Quantity import Quantity_Color
    from OCP.XCAFDoc import XCAFDoc_ColorType
    c = Quantity_Color()
    for kind in (XCAFDoc_ColorType.XCAFDoc_ColorSurf, XCAFDoc_ColorType.XCAFDoc_ColorGen):
        try:
            if ct.GetColor(lab, kind, c):
                return [c.Red(), c.Green(), c.Blue()]
        except Exception:
            pass
    return None

def trsf_np(trsf):
    """gp_Trsf -> 4x4 column-vector matrix."""
    m = np.eye(4)
    for r in range(3):
        for c in range(4):
            m[r, c] = trsf.Value(r + 1, c + 1)
    return m

def walk_assembly(doc):
    """nodes (tree) + instances (unique part uid + world matrix) + prototype shapes."""
    from OCP.XCAFDoc import XCAFDoc_DocumentTool, XCAFDoc_ShapeTool as ST
    from OCP.TDF import TDF_Label
    from OCP.collections import Sequence_TDF_Label as Seq
    st = XCAFDoc_DocumentTool.ShapeTool_s(doc.Main())
    ct = XCAFDoc_DocumentTool.ColorTool_s(doc.Main())
    nodes, instances, protos = [], [], {}

    def seq_list(s):
        return [s.Value(i) for i in range(1, s.Length() + 1)]

    def visit(lab, parent, world, path, name, color):
        nid = len(nodes)
        is_asm = ST.IsAssembly_s(lab)
        nodes.append({"id": nid, "name": name, "path": path, "parent": parent,
                      "assembly": bool(is_asm), "color": color})
        if is_asm:
            comps = Seq()
            ST.GetComponents_s(lab, comps, False)
            used = {}
            for c in seq_list(comps):
                ref = TDF_Label()
                ST.GetReferredShape_s(c, ref)
                loc = ST.GetLocation_s(c)
                m = world @ trsf_np(loc.Transformation())
                # product (referred shape) name first; instance names are often STEP ids like NAUO12
                rn, cn = label_name(ref), label_name(c)
                nm = next((x for x in (rn, cn) if x and not x.startswith("=>")), "part")
                used[nm] = used.get(nm, 0) + 1
                seg = nm if used[nm] == 1 else "%s_%d" % (nm, used[nm])
                col = label_color(ct, c) or label_color(ct, ref) or color
                visit(ref, nid, m, path + "/" + seg.replace("/", "_"), nm, col)
        else:
            uid = label_entry(lab)
            if uid not in protos:
                protos[uid] = {"uid": uid, "name": name, "shape": ST.GetShape_s(lab), "color": color, "label": lab}
            instances.append({"node": nid, "uid": uid, "path": path, "name": name, "color": color,
                              "world": m_to_houdini(world)})

    free = Seq()
    st.GetFreeShapes(free)
    tops = seq_list(free)
    for lab in tops:
        nm = label_name(lab) or "root"
        visit(lab, -1, np.eye(4), "/" + nm.replace("/", "_"), nm, label_color(ct, lab))
    return nodes, instances, protos

def split_bodies(protos, instances):
    """CAD 'parts' are often compounds holding many bodies (solids, open shells, loose face sets, curves).
    Each body becomes its own unique part; identical bodies (same TShape, different placement) are meshed
    once and instanced. Returns (bodies, body_instances, stats)."""
    from OCP.TopoDS import TopoDS_Iterator
    from OCP.TopLoc import TopLoc_Location
    from OCP.TopAbs import TopAbs_SOLID, TopAbs_SHELL, TopAbs_FACE, TopAbs_COMPOUND, TopAbs_COMPSOLID
    from OCP.TopExp import TopExp_Explorer
    def nfaces(sh):
        e = TopExp_Explorer(sh, TopAbs_FACE); n = 0
        while e.More(): n += 1; e.Next()
        return n
    stats = {"solid": 0, "shell": 0, "faces": 0, "curves_skipped": 0}
    per_proto = {}
    for uid, pr in protos.items():
        out = []
        def collect(sh, depth):
            t = sh.ShapeType()
            if t in (TopAbs_SOLID, TopAbs_SHELL):
                out.append(("solid" if t == TopAbs_SOLID else "shell", sh)); return
            if t == TopAbs_FACE:
                out.append(("faces", sh)); return
            if t in (TopAbs_COMPOUND, TopAbs_COMPSOLID):
                kids = []
                it = TopoDS_Iterator(sh)
                while it.More(): kids.append(it.Value()); it.Next()
                if kids and all(k.ShapeType() == TopAbs_FACE for k in kids):
                    out.append(("faces", sh)); return          # a loose surface set = one body
                for k in kids: collect(k, depth + 1)
                return
            stats["curves_skipped"] += 1                      # edges / wires / vertices: not meshed in v1
        collect(pr["shape"], 0)
        per_proto[uid] = out
    bodies, reps = {}, []          # reps: list of (bid, free_shape) for partner search
    body_of = {}
    counter = {"solid": 0, "shell": 0, "faces": 0}
    for uid, out in per_proto.items():
        lst = []
        for kind, sh in out:
            nf = nfaces(sh)
            if nf == 0:
                continue
            bid = None
            for rb, rshape, rnf in reps:
                if rnf == nf and sh.IsPartner(rshape):
                    bid = rb; break
            if bid is None:
                counter[kind] += 1
                stats[kind] += 1
                bid = "%s#%d" % (uid, len(bodies))
                base = protos[uid]["name"]
                if base.startswith("=>") or not base: base = "body"
                bodies[bid] = {"uid": bid, "name": "%s_%s_%04d" % (base, kind, counter[kind]), "kind": kind,
                               "shape": sh.Located(TopLoc_Location()), "color": protos[uid]["color"], "n_faces": nf}
                reps.append((bid, sh, nf))
            lst.append((bid, trsf_np(sh.Location().Transformation())))
        body_of[uid] = lst
    out_inst = []
    for ins in instances:
        W = np.array(ins["world"]).reshape(4, 4).T          # back to column-vector
        for bid, L in body_of.get(ins["uid"], []):
            b = bodies[bid]
            out_inst.append({"node": ins["node"], "uid": bid, "path": ins["path"] + "/" + b["name"], "name": b["name"],
                             "color": ins["color"] or b["color"], "world": m_to_houdini(W @ L)})
    stats["bodies_unique"] = len(bodies); stats["body_instances"] = len(out_inst)
    return bodies, out_inst, stats

def m_to_houdini(m):
    """column-vector 4x4 -> Houdini row-vector 4x4 (x' = x @ M), flattened."""
    return [float(x) for x in m.T.reshape(-1)]

# ----------------------------------------------------------------------------- tessellation (worker)
SURF = ["plane", "cylinder", "cone", "sphere", "torus", "bezier", "bspline",
        "revolution", "extrusion", "offset", "other"]

def delaunay_flips(pts, tris, iters=30):
    """Local Delaunay edge flips (3D angles) inside one CAD face: an interior edge whose two opposite angles add up
    to more than 180 degrees is swapped for the other diagonal. Boundary edges never move; winding is kept.
    Each pass flips an independent set (best candidate per triangle)."""
    tris = tris.copy()
    for _ in range(iters):
        nt = len(tris)
        if nt < 2:
            break
        E = np.concatenate([tris[:, [0, 1]], tris[:, [1, 2]], tris[:, [2, 0]]])
        tid = np.tile(np.arange(nt), 3); kid = np.repeat(np.arange(3), nt)
        key, inv, cnt = np.unique(np.sort(E, 1), axis=0, return_inverse=True, return_counts=True)
        inv = inv.reshape(-1)
        order = np.argsort(inv, kind="stable")
        si = inv[order]
        firsts = np.r_[0, np.nonzero(np.diff(si))[0] + 1]
        pair = cnt[si[firsts]] == 2
        h1 = order[firsts[pair]]; h2 = order[firsts[pair] + 1]
        t1, k1, t2, k2 = tid[h1], kid[h1], tid[h2], kid[h2]
        a = tris[t1, k1]; b = tris[t1, (k1 + 1) % 3]; c = tris[t1, (k1 + 2) % 3]; d = tris[t2, (k2 + 2) % 3]
        ok = (tris[t2, k2] == b) & (tris[t2, (k2 + 1) % 3] == a) & (c != d)
        def ang(o, x, y):
            u = pts[x] - pts[o]; v = pts[y] - pts[o]
            return np.arccos(np.clip((u * v).sum(1) / np.maximum(np.linalg.norm(u, axis=1) * np.linalg.norm(v, axis=1), 1e-30), -1, 1))
        exc = ang(c, a, b) + ang(d, b, a) - np.pi
        # the flip must keep both new triangles facing the same way as the old pair (convex quad only)
        nold = np.cross(pts[b] - pts[a], pts[c] - pts[a]) + np.cross(pts[a] - pts[b], pts[d] - pts[b])
        n1 = np.cross(pts[d] - pts[a], pts[c] - pts[a]); n2 = np.cross(pts[b] - pts[d], pts[c] - pts[d])
        conv = (np.sum(n1 * nold, 1) > 0) & (np.sum(n2 * nold, 1) > 0)
        cand = ok & conv & (exc > 1e-6)
        if not cand.any():
            break
        idx = np.nonzero(cand)[0]
        ex = exc[idx]
        best = np.full(nt, -1.0); np.maximum.at(best, t1[idx], ex); np.maximum.at(best, t2[idx], ex)
        sel = idx[(ex >= best[t1[idx]]) & (ex >= best[t2[idx]])]
        # tie-break: a triangle may still be claimed twice; keep the first claim
        seen = np.zeros(nt, bool); keep = []
        for j in sel[np.argsort(-exc[sel])]:
            if not seen[t1[j]] and not seen[t2[j]]:
                seen[t1[j]] = seen[t2[j]] = True; keep.append(j)
        keep = np.array(keep, np.int64)
        if not len(keep):
            break
        A, B, C, D = a[keep], b[keep], c[keep], d[keep]
        tris[t1[keep]] = np.c_[A, D, C]
        tris[t2[keep]] = np.c_[D, B, C]
    return tris


def smooth_face(pts, nrm, uv, tris, evalf, iters=4, relax=0.8):
    """Even out interior points: Laplacian smoothing in real-world-scaled UV space, points put back on the CAD surface
    with evalf, normals re-averaged from the triangles. Boundary points (on CAD edges) never move. A step that would
    fold a triangle in UV is undone for that triangle's points."""
    E = np.concatenate([tris[:, [0, 1]], tris[:, [1, 2]], tris[:, [2, 0]]])
    key, cnt = np.unique(np.sort(E, 1), axis=0, return_counts=True)
    isb = np.zeros(len(pts), bool); isb[key[cnt == 1].reshape(-1)] = True
    inner = ~isb
    used = np.zeros(len(pts), bool); used[tris.reshape(-1)] = True
    inner &= used
    if not inner.any():
        return pts, nrm, uv
    a, b, c = tris[:, 0], tris[:, 1], tris[:, 2]
    e1, e2 = pts[b] - pts[a], pts[c] - pts[a]; d1, d2 = uv[b] - uv[a], uv[c] - uv[a]
    det = d1[:, 0] * d2[:, 1] - d1[:, 1] * d2[:, 0]
    okd = np.abs(det) > 1e-18
    sd = np.where(okd, det, 1.0)
    su = np.linalg.norm((e1 * d2[:, 1:2] - e2 * d1[:, 1:2]) / sd[:, None], axis=1)
    sv = np.linalg.norm((e2 * d1[:, 0:1] - e1 * d2[:, 0:1]) / sd[:, None], axis=1)
    w = 0.5 * np.linalg.norm(np.cross(e1, e2), axis=1) * okd
    if w.sum() <= 0:
        return pts, nrm, uv
    S = np.array([np.sum(w * np.nan_to_num(su)) / w.sum(), np.sum(w * np.nan_to_num(sv)) / w.sum()])
    S = np.where(S > 0, S, 1.0)
    q = uv * S
    def orient(qq):
        x1, x2 = qq[b] - qq[a], qq[c] - qq[a]
        return x1[:, 0] * x2[:, 1] - x1[:, 1] * x2[:, 0]
    s0 = np.sign(np.sum(np.sign(orient(q)))) or 1.0
    ek = key
    for _ in range(iters):
        acc = np.zeros_like(q); deg = np.zeros(len(q))
        np.add.at(acc, ek[:, 0], q[ek[:, 1]]); np.add.at(acc, ek[:, 1], q[ek[:, 0]])
        np.add.at(deg, ek[:, 0], 1); np.add.at(deg, ek[:, 1], 1)
        qn = q.copy()
        m = inner & (deg > 0)
        qn[m] = q[m] + relax * (acc[m] / deg[m][:, None] - q[m])
        bad = np.sign(orient(qn)) != s0
        if bad.any():
            qn[tris[bad].reshape(-1)] = q[tris[bad].reshape(-1)]
        q = qn
    uv2 = q / S
    pts = pts.copy()
    try:
        pts[inner] = evalf(uv2[inner])
    except Exception:
        return pts, nrm, uv
    # normals of moved points: area-weighted triangle normals, oriented like the old ones
    fn = np.cross(pts[b] - pts[a], pts[c] - pts[a])
    acc = np.zeros_like(pts)
    for col in (a, b, c):
        np.add.at(acc, col, fn)
    nn = acc / np.maximum(np.linalg.norm(acc, axis=1, keepdims=True), 1e-30)
    flip = np.sum(nn * nrm, axis=1) < 0
    nn[flip] *= -1
    nrm = nrm.copy(); nrm[inner] = nn[inner]
    return pts, nrm, uv2


def refine_face(pts, nrm, uv, tris, Lmax, evalf=None, max_tris=2000000, rounds=14):
    """Even tessellation for displacement: longest-edge bisection until no edge is longer than Lmax.
    A triangle with any edge to split also splits its longest edge (closure), then splits into 2-4 children with the
    same winding, so the mesh stays conforming and triangle quality never gets worse. New points on interior edges
    are put back on the CAD surface (evalf(uv) -> xyz); points on face-boundary edges are chord midpoints, which
    both neighbouring faces compute identically (the shared edge welds). N and UV are interpolated."""
    for _ in range(rounds):
        nt = len(tris)
        if nt == 0 or nt > max_tris:
            break
        E = np.concatenate([tris[:, [0, 1]], tris[:, [1, 2]], tris[:, [2, 0]]])
        key, inv, cnt = np.unique(np.sort(E, 1), axis=0, return_inverse=True, return_counts=True)
        inv = inv.reshape(-1)
        L = np.linalg.norm(pts[key[:, 0]] - pts[key[:, 1]], axis=1)
        mark = L > Lmax
        if not mark.any():
            break
        eid = inv.reshape(3, nt).T                         # eid[t, k]: edge k = (k, k+1) of triangle t
        longest = np.argmax(L[eid], 1)
        lid = eid[np.arange(nt), longest]
        while True:                                        # closure
            need = lid[mark[eid].any(1)]
            add = need[~mark[need]]
            if not len(add):
                break
            mark[add] = True
        me = np.nonzero(mark)[0]
        newidx = np.full(len(key), -1, np.int64); newidx[me] = len(pts) + np.arange(len(me))
        a, b = key[me, 0], key[me, 1]
        pm = (pts[a] + pts[b]) * 0.5; uvm = (uv[a] + uv[b]) * 0.5
        nm = nrm[a] + nrm[b]; ln = np.linalg.norm(nm, axis=1, keepdims=True); nm = np.where(ln > 1e-12, nm / np.maximum(ln, 1e-12), nrm[a])
        inner = cnt[me] > 1
        if evalf is not None and inner.any():
            try:
                pm[inner] = evalf(uvm[inner])
            except Exception:
                pass
        pts = np.vstack([pts, pm]); uv = np.vstack([uv, uvm]); nrm = np.vstack([nrm, nm])
        r = longest
        ar = np.arange(nt)
        v0, v1, v2 = tris[ar, r], tris[ar, (r + 1) % 3], tris[ar, (r + 2) % 3]
        m01 = newidx[eid[ar, r]]; m12 = newidx[eid[ar, (r + 1) % 3]]; m20 = newidx[eid[ar, (r + 2) % 3]]
        keep = m01 < 0
        out = [tris[keep]]
        s = ~keep
        v0, v1, v2, m, n, k = v0[s], v1[s], v2[s], m01[s], m12[s], m20[s]
        hn, hk = n >= 0, k >= 0
        # right child (m, v1, v2), split again at v1-v2 if marked
        out.append(np.c_[m, v1, v2][~hn]); out.append(np.c_[m, v1, n][hn]); out.append(np.c_[m, n, v2][hn])
        # left child (v0, m, v2), split again at v2-v0 if marked
        out.append(np.c_[v0, m, v2][~hk]); out.append(np.c_[v0, m, k][hk]); out.append(np.c_[m, v2, k][hk])
        tris = np.concatenate(out).astype(np.int64)
    tris = delaunay_flips(pts, tris)
    if evalf is not None:
        for _ in range(2):
            pts, nrm, uv = smooth_face(pts, nrm, uv, tris, evalf)
            tris = delaunay_flips(pts, tris)
    return pts, nrm, uv, tris


def mesh_part(brep_path, out_path, P):
    from OCP.BRep import BRep_Builder, BRep_Tool
    from OCP.BRepTools import BRepTools
    from OCP.TopoDS import TopoDS_Shape, TopoDS
    from OCP.TopLoc import TopLoc_Location
    from OCP.TopAbs import TopAbs_FACE, TopAbs_EDGE, TopAbs_REVERSED
    from OCP.TopExp import TopExp
    from OCP.BRepMesh import BRepMesh_IncrementalMesh
    from OCP.BRepBndLib import BRepBndLib
    from OCP.Bnd import Bnd_Box
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.GeomAbs import GeomAbs_SurfaceType as GT, GeomAbs_Shape as GS
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps
    from OCP.collections import IndexedMap_TopoDS_Shape_TopTools_ShapeMapHasher as IMap
    from OCP.collections import IndexedDataMap_TopoDS_Shape_List_TopoDS_Shape_TopTools_ShapeMapHasher as IDMap

    shape = TopoDS_Shape()
    BRepTools.Read_s(shape, brep_path, BRep_Builder())
    info = {"healed": False}
    if P.get("heal"):
        try:
            from OCP.ShapeFix import ShapeFix_Shape
            sf = ShapeFix_Shape(shape); sf.Perform(); shape = sf.Shape(); info["healed"] = True
        except Exception as e:
            info["heal_error"] = repr(e)
    if P.get("sew", True):
        # loose faces (typical of IGES) -> sew them into shells so the mesh is connected and edges are shared
        try:
            from OCP.TopAbs import TopAbs_SHELL
            from OCP.TopExp import TopExp_Explorer
            from OCP.BRepBuilderAPI import BRepBuilderAPI_Sewing
            ex = TopExp_Explorer(shape, TopAbs_FACE); nfs = 0
            while ex.More() and nfs < 2: nfs += 1; ex.Next()
            if nfs > 1 and not TopExp_Explorer(shape, TopAbs_SHELL).More():
                bx = Bnd_Box(); BRepBndLib.Add_s(shape, bx)
                c0, c1 = bx.CornerMin(), bx.CornerMax()
                dg = math.sqrt((c1.X() - c0.X()) ** 2 + (c1.Y() - c0.Y()) ** 2 + (c1.Z() - c0.Z()) ** 2)
                sw = BRepBuilderAPI_Sewing(max(0.01, 1e-5 * dg), True, True, True, False)
                sw.Add(shape); sw.Perform()
                shape = sw.SewedShape(); info["sewn"] = True
        except Exception as e:
            info["sew_error"] = repr(e)
    try:
        from OCP.BRepLib import BRepLib
        BRepLib.EncodeRegularity_s(shape, math.radians(1.0))
    except Exception:
        pass
    box = Bnd_Box(); BRepBndLib.Add_s(shape, box)
    if box.IsVoid():
        raise RuntimeError("empty shape")
    a, b = box.CornerMin(), box.CornerMax()
    x0, y0, z0, x1, y1, z1 = a.X(), a.Y(), a.Z(), b.X(), b.Y(), b.Z()
    diag = math.sqrt((x1 - x0) ** 2 + (y1 - y0) ** 2 + (z1 - z0) ** 2)
    lin = max(P["lin_defl"], diag * P.get("min_rel_defl", 1e-4))
    ang = math.radians(P["ang_defl"])
    BRepMesh_IncrementalMesh(shape, lin, False, ang, True)
    info.update(diag=diag, lin_defl_used=lin)
    Lmax = max(float(P.get("even_abs", 0) or 0), float(P.get("even_rel", 0) or 0) * diag) if P.get("even") else 0.0
    if Lmax > 0:
        info["even_max_edge"] = Lmax

    fmap = IMap(); TopExp.MapShapes_s(shape, TopAbs_FACE, fmap)
    nf = fmap.Extent()
    Pl, Nl, UVl, Tl, TFl = [], [], [], [], []
    face_tri, face_off = {}, {}
    ftype = np.zeros(nf, np.int8); farea = np.zeros(nf, np.float32)
    faxis = np.zeros((nf, 3), np.float32); forig = np.zeros((nf, 3), np.float32); frad = np.zeros((nf, 2), np.float32)
    off, missing = 0, 0
    for fi in range(1, nf + 1):
        face = TopoDS.Face(fmap.FindKey(fi))
        k = fi - 1
        try:
            ad = BRepAdaptor_Surface(face)
            t = ad.GetType()
            names = {GT.GeomAbs_Plane: 0, GT.GeomAbs_Cylinder: 1, GT.GeomAbs_Cone: 2, GT.GeomAbs_Sphere: 3,
                     GT.GeomAbs_Torus: 4, GT.GeomAbs_BezierSurface: 5, GT.GeomAbs_BSplineSurface: 6,
                     GT.GeomAbs_SurfaceOfRevolution: 7, GT.GeomAbs_SurfaceOfExtrusion: 8, GT.GeomAbs_OffsetSurface: 9}
            ftype[k] = names.get(t, 10)
            g = None
            if t == GT.GeomAbs_Plane: g = ad.Plane()
            elif t == GT.GeomAbs_Cylinder: g = ad.Cylinder(); frad[k, 0] = g.Radius()
            elif t == GT.GeomAbs_Cone: g = ad.Cone(); frad[k] = (g.RefRadius(), g.SemiAngle())
            elif t == GT.GeomAbs_Sphere: g = ad.Sphere(); frad[k, 0] = g.Radius()
            elif t == GT.GeomAbs_Torus: g = ad.Torus(); frad[k] = (g.MajorRadius(), g.MinorRadius())
            if g is not None:
                a = g.Axis() if hasattr(g, "Axis") else g.Position().Axis()
                d, o = a.Direction(), a.Location()
                faxis[k] = (d.X(), d.Y(), d.Z()); forig[k] = (o.X(), o.Y(), o.Z())
            gp = GProp_GProps(); BRepGProp.SurfaceProperties_s(face, gp); farea[k] = gp.Mass()
        except Exception:
            ftype[k] = 10
        loc = TopLoc_Location()
        tri = BRep_Tool.Triangulation_s(face, loc)
        if tri is None:
            missing += 1
            continue
        tr = loc.Transformation()
        nn, nt = tri.NbNodes(), tri.NbTriangles()
        pts = np.empty((nn, 3)); 
        for i in range(1, nn + 1):
            p = tri.Node(i).Transformed(tr); pts[i - 1] = (p.X(), p.Y(), p.Z())
        if not tri.HasNormals():
            try:
                from OCP.BRepLib import BRepLib_ToolTriangulatedShape
                BRepLib_ToolTriangulatedShape.ComputeNormals_s(face, tri)
            except Exception:
                pass
        rev = face.Orientation() == TopAbs_REVERSED
        nrm = np.zeros((nn, 3))
        if tri.HasNormals():
            for i in range(1, nn + 1):
                d = tri.Normal(i).Transformed(tr); nrm[i - 1] = (d.X(), d.Y(), d.Z())
            if rev: nrm = -nrm
        uv = np.zeros((nn, 2))
        if tri.HasUVNodes():
            for i in range(1, nn + 1):
                q = tri.UVNode(i); uv[i - 1] = (q.X(), q.Y())
        tris = np.empty((nt, 3), np.int64)
        for i in range(1, nt + 1):
            a, b, c = tri.Triangle(i).Get()
            tris[i - 1] = (a - 1, c - 1, b - 1) if rev else (a - 1, b - 1, c - 1)
        if Lmax > 0 and tri.HasUVNodes():
            evalf = None
            try:
                sad = BRepAdaptor_Surface(face)
                p0 = sad.Value(float(uv[0, 0]), float(uv[0, 1]))
                use_tr = abs(p0.X() - pts[0, 0]) + abs(p0.Y() - pts[0, 1]) + abs(p0.Z() - pts[0, 2]) > \
                    abs(p0.Transformed(tr).X() - pts[0, 0]) + abs(p0.Transformed(tr).Y() - pts[0, 1]) + abs(p0.Transformed(tr).Z() - pts[0, 2])
                def evalf(q, sad=sad, use_tr=use_tr):
                    out = np.empty((len(q), 3))
                    for j, (u_, v_) in enumerate(q):
                        pp = sad.Value(float(u_), float(v_))
                        if use_tr: pp = pp.Transformed(tr)
                        out[j] = (pp.X(), pp.Y(), pp.Z())
                    return out
            except Exception:
                evalf = None
            pts, nrm, uv, tris = refine_face(pts, nrm, uv, tris, Lmax, evalf)
            nn, nt = len(pts), len(tris)
        Pl.append(pts); Nl.append(nrm); UVl.append(uv); Tl.append(tris + off); TFl.append(np.full(nt, k, np.int32))
        face_tri[fi] = (tri, loc); face_off[fi] = off
        off += nn
    if not Pl:
        raise RuntimeError("no triangulation produced")
    P0 = np.concatenate(Pl); N0 = np.concatenate(Nl); UV0 = np.concatenate(UVl)
    T0 = np.concatenate(Tl); TF = np.concatenate(TFl)
    # weld face-local nodes into shared points (CAD edges are discretised identically on both faces)
    tol = max(diag * 1e-7, 1e-6)
    key = np.round(P0 / tol).astype(np.int64)
    _, first, inv = np.unique(key, axis=0, return_index=True, return_inverse=True)
    inv = inv.reshape(-1)
    Pw = P0[first]
    Tw = inv[T0]
    # per-corner (vertex) normals / uvs keep crisp CAD seams
    cornerN = N0[T0.reshape(-1)].astype(np.float32)
    cornerUV = UV0[T0.reshape(-1)].astype(np.float32)
    # drop triangles collapsed by the weld
    good = (Tw[:, 0] != Tw[:, 1]) & (Tw[:, 1] != Tw[:, 2]) & (Tw[:, 0] != Tw[:, 2])
    if not good.all():
        keepc = np.repeat(good, 3)
        Tw, TF, cornerN, cornerUV = Tw[good], TF[good], cornerN[keepc], cornerUV[keepc]
    # CAD edges -> welded point segments
    emap = IDMap(); TopExp.MapShapesAndAncestors_s(shape, TopAbs_EDGE, TopAbs_FACE, emap)
    seg, seg_e, seg_s = [], [], []
    for ei in range(1, emap.Extent() + 1):
        e = TopoDS.Edge(emap.FindKey(ei))
        if BRep_Tool.Degenerated_s(e):
            continue
        lst = emap.FindFromIndex(ei)
        n = lst.Extent()
        if n == 0:
            continue
        f0 = TopoDS.Face(lst.First())
        fi0 = fmap.FindIndex(f0)
        if fi0 not in face_tri:
            continue
        tri0, loc0 = face_tri[fi0]
        poly = BRep_Tool.PolygonOnTriangulation_s(e, tri0, loc0)
        if poly is None:
            continue
        arr = poly.Nodes()
        idx = [arr.Value(j) for j in range(arr.Lower(), arr.Upper() + 1)]
        w = inv[face_off[fi0] + np.array(idx) - 1]
        if n == 1:
            sharp = 2                                  # open boundary
        else:
            f1 = TopoDS.Face(lst.Last())
            if f1.IsSame(f0):
                sharp = 0                              # seam inside one face
            else:
                try: sharp = 1 if BRep_Tool.Continuity_s(e, f0, f1) == GS.GeomAbs_C0 else 0
                except Exception: sharp = 1
        for j in range(len(w) - 1):
            if w[j] != w[j + 1]:
                seg.append((w[j], w[j + 1])); seg_e.append(ei); seg_s.append(sharp)
    np.savez(out_path,
             P=Pw.astype(np.float32), tris=Tw.astype(np.int32), tri_face=TF.astype(np.int32),
             cornerN=cornerN, cornerUV=cornerUV,
             face_type=ftype, face_area=farea, face_axis=faxis, face_origin=forig, face_radius=frad,
             seg=np.array(seg, np.int32).reshape(-1, 2), seg_edge=np.array(seg_e, np.int32), seg_sharp=np.array(seg_s, np.int8))
    info.update(n_points=int(len(Pw)), n_tris=int(len(Tw)), n_faces=int(nf), faces_missing=int(missing))
    return info

def worker_main(wjob):
    W = jload(wjob)
    hb = wjob.replace(".json", ".hb.json")
    res = wjob.replace(".json", ".res.jsonl")
    for part in W["parts"]:
        jsave(hb, {"uid": part["uid"], "start": time.time()})
        t = time.time()
        try:
            info = mesh_part(part["brep"], part["out"], W["params"])
            rec = {"uid": part["uid"], "status": "ok", "seconds": round(time.time() - t, 2), **info}
        except Exception as e:
            rec = {"uid": part["uid"], "status": "failed", "error": repr(e), "seconds": round(time.time() - t, 2)}
        with open(res, "a") as f:
            f.write(json.dumps(rec) + "\n")
    jsave(hb, {"uid": None, "start": time.time(), "done": True})

# ----------------------------------------------------------------------------- dispatcher (main)
def dispatch(cache, parts, params, workers, timeout, prog, log):
    """Run workers as separate processes; retry failed chunks part by part."""
    wdir = os.path.join(cache, "work"); os.makedirs(wdir, exist_ok=True)
    py = sys.executable
    queue = []
    chunk = max(1, min(25, len(parts) // max(workers * 4, 1) or 1))
    for i in range(0, len(parts), chunk):
        queue.append(parts[i:i + chunk])
    results, running, wid = {}, [], 0
    total = len(parts)
    def launch(plist):
        nonlocal wid
        wid += 1
        wj = os.path.join(wdir, "w%04d.json" % wid)
        jsave(wj, {"parts": plist, "params": params})
        lf = open(wj.replace(".json", ".log"), "w")
        p = subprocess.Popen([py, "-I", os.path.abspath(__file__), "--worker", wj], stdout=lf, stderr=subprocess.STDOUT,
                             stdin=subprocess.DEVNULL, creationflags=0x08000000)
        running.append({"p": p, "job": wj, "parts": plist, "log": lf})
    def collect(r):
        done = set()
        rp = r["job"].replace(".json", ".res.jsonl")
        if os.path.exists(rp):
            for line in open(rp):
                try:
                    d = json.loads(line); results[d["uid"]] = d; done.add(d["uid"])
                except Exception:
                    pass
        return done
    while queue or running:
        while queue and len(running) < workers:
            launch(queue.pop(0))
        time.sleep(0.2)
        for r in list(running):
            rc = r["p"].poll()
            timed_out = False
            if rc is None:
                try:
                    hb = jload(r["job"].replace(".json", ".hb.json"))
                    if hb.get("uid") and time.time() - hb["start"] > timeout:
                        timed_out = True; r["p"].kill(); r["p"].wait()
                except Exception:
                    pass
                if not timed_out:
                    continue
            running.remove(r); r["log"].close()
            done = collect(r)
            left = [p for p in r["parts"] if p["uid"] not in done]
            if left:
                if len(r["parts"]) == 1 or len(left) == 1 and timed_out:
                    for p in left:
                        results[p["uid"]] = {"uid": p["uid"], "status": "failed",
                                             "error": "timed out after %ds" % timeout if timed_out else "worker crashed (exit %s)" % rc}
                    if len(r["parts"]) > 1:
                        pass
                else:
                    for p in left:
                        queue.append([p])           # retry each remaining part on its own
        ok = sum(1 for v in results.values() if v["status"] == "ok")
        bad = sum(1 for v in results.values() if v["status"] != "ok")
        prog(stage="meshing", parts_done=ok + bad, parts_total=total, parts_failed=bad,
             message="tessellating parts: %d / %d" % (ok + bad, total))
    return results

def main_job(job_path):
    J = jload(job_path)
    cache = J["cache"]; os.makedirs(cache, exist_ok=True)
    prog = Progress(os.path.join(cache, "progress.json"))
    logf = open(os.path.join(cache, "convert.log"), "w")
    def log(m):
        logf.write(time.strftime("%H:%M:%S ") + m + "\n"); logf.flush()
    t0 = time.time()
    try:
        src = J["source"]
        fmt = sniff(src)
        log("source %s (%s, %.1f MB)" % (src, fmt, os.path.getsize(src) / 1e6))
        if fmt not in ("STEP", "IGES"):
            raise RuntimeError("converter handles STEP and IGES only (detected %s)" % fmt)
        prog(stage="reading", message="reading %s file" % fmt, parts_done=0, parts_total=0, parts_failed=0)
        doc = read_xde(src, fmt, log)
        prog(stage="assembly", message="reading assembly")
        nodes, instances, protos = walk_assembly(doc)
        log("assembly: %d nodes, %d instances, %d unique CAD parts" % (len(nodes), len(instances), len(protos)))
        protos, instances, bstats = split_bodies(protos, instances)
        log("bodies: %s" % json.dumps(bstats))
        from OCP.BRepTools import BRepTools
        bdir = os.path.join(cache, "brep"); pdir = os.path.join(cache, "parts")
        os.makedirs(bdir, exist_ok=True); os.makedirs(pdir, exist_ok=True)
        parts = []
        for i, (uid, pr) in enumerate(protos.items()):
            fn = "p%05d" % i
            bp = os.path.join(bdir, fn + ".brep")
            BRepTools.Write_s(pr["shape"], bp)
            pr["file"] = fn
            parts.append({"uid": uid, "brep": bp, "out": os.path.join(pdir, fn + ".npz")})
        prog(stage="meshing", parts_total=len(parts), message="tessellating parts")
        params = {k: J[k] for k in ("lin_defl", "ang_defl", "heal", "sew", "min_rel_defl", "even", "even_abs", "even_rel") if k in J}
        res = dispatch(cache, parts, params, int(J.get("workers", 4)), float(J.get("part_timeout", 300)), prog, log)
        plist = []
        for uid, pr in protos.items():
            r = res.get(uid, {"status": "failed", "error": "no result"})
            plist.append({"uid": uid, "file": pr["file"] + ".npz", "name": pr["name"], "color": pr["color"], **{k: v for k, v in r.items() if k != "uid"}})
            if r["status"] != "ok":
                log("FAILED part %s (%s): %s" % (uid, pr["name"], r.get("error")))
        man = {"schema": SCHEMA, "converter": CONVERTER_VERSION, "created": time.strftime("%Y-%m-%d %H:%M:%S"),
               "source": {"path": src, "format": fmt, "size": os.path.getsize(src), "mtime": os.path.getmtime(src)},
               "units": "mm", "settings": {k: J.get(k) for k in ("lin_defl", "ang_defl", "heal", "sew", "min_rel_defl", "even", "even_abs", "even_rel", "workers", "part_timeout")},
               "nodes": nodes, "instances": instances, "parts": plist, "body_stats": bstats,
               "surface_types": SURF,
               "stats": {"nodes": len(nodes), "instances": len(instances), "parts": len(plist),
                         "failed": sum(1 for p in plist if p["status"] != "ok"),
                         "tris": sum(p.get("n_tris", 0) for p in plist), "seconds": round(time.time() - t0, 1)}}
        jsave(os.path.join(cache, "manifest.json"), man)
        if not J.get("keep_brep"):
            shutil.rmtree(bdir, ignore_errors=True)
        log("done in %.1fs" % (time.time() - t0))
        prog(stage="done", message="done", **{"parts_failed": man["stats"]["failed"]})
        return 0
    except Exception as e:
        log("ERROR " + repr(e)); log(traceback.format_exc())
        prog(stage="error", message=repr(e))
        return 1

if __name__ == "__main__":
    if len(sys.argv) >= 3 and sys.argv[1] == "--job":
        sys.exit(main_job(sys.argv[2]))
    if len(sys.argv) >= 3 and sys.argv[1] == "--worker":
        worker_main(sys.argv[2]); sys.exit(0)
    if len(sys.argv) >= 3 and sys.argv[1] == "--sniff":
        print(sniff(sys.argv[2])); sys.exit(0)
    print(__doc__); sys.exit(2)
