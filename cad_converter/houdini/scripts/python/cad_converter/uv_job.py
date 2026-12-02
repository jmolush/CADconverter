"""CAD UV background job - runs in its own hython process, never inside the artist's Houdini session.

    hython uv_job.py <job.json>

Input (written by cad_converter.uvtool.generate):
  masters.bgeo.sc   unique (master) parts from the CAD Converter, with real-world (mm) uv per CAD face, part_idx,
                    cad_hard / cad_open edge groups, even_sel
  job.json          settings, per-master area / set names, per-copy list (unique mode)
Output (into the job folder, then renamed to the result key):
  atlas.bgeo.sc     masters with uv packed per part into its own 0-1 atlas (stage A)
  placement.json    where every part (shared) or every copy (unique) sits: tile, offset, scale, rotation, texture set
  progress.json     stage / message / fraction, for the status line in Houdini

Two-level packing (fast): stage A lays out each part's islands once (for-each, small problems); stage B packs the
part atlases as rectangles (MaxRects, pure Python) into texture sets / UDIM tiles - hundreds of rectangles instead
of tens of thousands of islands. Texel density is the same for every part: each atlas gets a pixel size
proportional to sqrt(part area / atlas fill).
"""
import sys, os, json, time, math, traceback, subprocess

JOB = sys.argv[1]
JD = os.path.dirname(JOB)
J = json.load(open(JOB))
T0 = time.time()
WORKER = int(sys.argv[sys.argv.index("--worker") + 1]) if "--worker" in sys.argv else -1
CHILDREN = []          # worker processes started by the main job (stopped if the main job fails)


def prog(stage, msg, frac):
    d = {"stage": stage, "message": msg, "fraction": round(frac, 3), "elapsed": round(time.time() - T0, 1)}
    name = "progress.json" if WORKER < 0 else "progress_w%d.json" % WORKER
    print("%7.1fs  %-10s %s" % (d["elapsed"], stage, msg), flush=True)
    # Houdini reads this file while we write it; on Windows a reader can briefly block the rename. Retry, and never
    # let a progress update stop the job.
    tmp = os.path.join(JD, name + ".tmp")
    for attempt in range(20):
        try:
            with open(tmp, "w") as fh:
                json.dump(d, fh)
            os.replace(tmp, os.path.join(JD, name))
            return
        except OSError:
            time.sleep(0.1 * (attempt + 1))


# ----------------------------------------------------------------------------- MaxRects (best short side fit)
class MaxRects:
    def __init__(self, w, h, rot):
        self.w, self.h, self.rot = w, h, rot
        self.free = [(0.0, 0.0, float(w), float(h))]

    def insert(self, w, h):
        best = None
        for fx, fy, fw, fh in self.free:
            for (rw, rh, r) in ((w, h, False), (h, w, True)) if self.rot else ((w, h, False),):
                if rw <= fw + 1e-9 and rh <= fh + 1e-9:
                    ss = min(fw - rw, fh - rh); ls = max(fw - rw, fh - rh)
                    if best is None or (ss, ls) < best[0]:
                        best = ((ss, ls), fx, fy, rw, rh, r)
        if best is None:
            return None
        _, x, y, rw, rh, r = best
        self._split(x, y, rw, rh)
        return x, y, r

    def _split(self, x, y, w, h):
        out = []
        for fx, fy, fw, fh in self.free:
            if x >= fx + fw or x + w <= fx or y >= fy + fh or y + h <= fy:
                out.append((fx, fy, fw, fh)); continue
            if x > fx: out.append((fx, fy, x - fx, fh))
            if x + w < fx + fw: out.append((x + w, fy, fx + fw - x - w, fh))
            if y > fy: out.append((fx, fy, fw, y - fy))
            if y + h < fy + fh: out.append((fx, y + h, fw, fy + fh - y - h))
        # prune rectangles contained in others
        out.sort(key=lambda r: -r[2] * r[3])
        keep = []
        for r in out:
            if not any(r[0] >= k[0] - 1e-9 and r[1] >= k[1] - 1e-9 and r[0] + r[2] <= k[0] + k[2] + 1e-9 and
                       r[1] + r[3] <= k[1] + k[3] + 1e-9 for k in keep):
                keep.append(r)
        self.free = keep


def pack_bins(items, res, pad, rot, max_bins):
    """items: [(key, w_px, h_px)]. First-fit decreasing over square bins of res px. -> {key: (bin, x, y, rot)} or None"""
    order = sorted(items, key=lambda it: -max(it[1], it[2]) * min(it[1], it[2]))
    bins, out = [], {}
    for key, w, h in order:
        W, H = w + pad, h + pad
        if max(W, H) > res + 1e-6 and not (rot and min(W, H) <= res and max(W, H) <= res):
            return None
        placed = None
        for bi, b in enumerate(bins):
            p = b.insert(W, H)
            if p:
                placed = (bi,) + p; break
        if placed is None:
            if len(bins) >= max_bins:
                return None
            b = MaxRects(res, res, rot); bins.append(b)
            p = b.insert(W, H)
            if p is None:
                return None
            placed = (len(bins) - 1,) + p
        out[key] = placed
    return out


def fit_scale(items, res, pad, rot, max_bins, lo=1e-6, hi=None, iters=22):
    """Largest uniform scale s such that items (sizes in px at s=1) pack into max_bins bins."""
    if hi is None:
        hi = 1.0
        while pack_bins([(k, w * hi, h * hi) for k, w, h in items], res, pad, rot, max_bins) is not None and hi < 1e6:
            lo, hi = hi, hi * 2
    best = None
    for _ in range(iters):
        mid = math.sqrt(lo * hi) if lo > 0 else hi / 2
        r = pack_bins([(k, w * mid, h * mid) for k, w, h in items], res, pad, rot, max_bins)
        if r is not None:
            lo, best = mid, (mid, r)
        else:
            hi = mid
        if hi / max(lo, 1e-12) < 1.002:
            break
    if best is None:
        r = pack_bins([(k, w * lo, h * lo) for k, w, h in items], res, pad, rot, max_bins)
        best = (lo, r)
    return best


# ----------------------------------------------------------------------------- stage A (shared by main and workers)
def stage_a(hou, np, src_path, parts, px_l, pad_l, rot, tag):
    """Lay out the islands of the given parts, each into its own 0-1 atlas. -> (prim numbers in src, uv (n,3,2))"""
    obj = hou.node("/obj").createNode("geo", "stage_a_%s" % tag)
    f = obj.createNode("file", "src"); f.parm("file").set(src_path)
    keep = obj.createNode("attribwrangle", "keep"); keep.setInput(0, f); keep.parm("class").set(1)
    n = max(int(J["n_part_idx"]), max(parts) + 1)
    flags = ["0"] * n
    for k in parts: flags[k] = "1"
    keep.parm("snippet").set("int on[] = array(%s);\nint k = clamp(i@part_idx, 0, len(on) - 1);\ni@__keep = on[k];\n"
                             "int lut[] = array(%s);\nfloat pl[] = array(%s);\ni@atlas_px = lut[k];\nf@atlas_pad = pl[k];\n"
                             "i@__pn = i@__pn0;\n"
                             % (", ".join(flags), ", ".join(str(x) for x in px_l), ", ".join("%.3f" % x for x in pad_l)))
    bl = obj.createNode("blast", "subset"); bl.setInput(0, keep); bl.parm("group").set("@__keep==0")
    fb = obj.createNode("block_begin", "fe_begin"); fb.setInput(0, bl); fb.parm("method").set(1)
    ly = obj.createNode("uvlayout", "atlas"); ly.setInput(0, fb)
    ly.parm("resolution").set(5)
    ly.parm("customresolution").setExpression('prim("../fe_begin", 0, "atlas_px", 0)')
    ly.parm("padding").setExpression('round(prim("../fe_begin", 0, "atlas_pad", 0))')
    ly.parm("packincavities").set(0)
    ly.parm("axisalignislands").set(1); ly.parm("rotstep").set(2 if rot else 0)
    fe = obj.createNode("block_end", "fe_end"); fe.setInput(0, ly)
    fe.parm("itermethod").set(1); fe.parm("method").set(1); fe.parm("class").set(0); fe.parm("useattrib").set(1)
    fe.parm("attrib").set("part_idx"); fb.parm("blockpath").set(fe.path()); fe.parm("blockpath").set(fb.path())
    fe.parm("templatepath").set(fb.path())
    g = fe.geometry()
    if g is None:
        raise RuntimeError("stage A failed: %s" % (fe.errors(),))
    pn = np.array(g.primIntAttribValues("__pn"), np.int64)
    uv = np.frombuffer(g.vertexFloatAttribValuesAsString("uv"), np.float32).reshape(-1, 3, 3)[:, :, :2].copy()
    obj.destroy()
    return pn, uv


def worker():
    import hou
    import numpy as np
    w = J["workers"][WORKER]
    prog("atlas", "worker %d: %d parts" % (WORKER, len(w["parts"])), 0.1)
    pn, uv = stage_a(hou, np, J["stage_a_input"], w["parts"], J["px_l"], J["pad_l"], bool(J["settings"]["rotate"]), "w%d" % WORKER)
    out = os.path.join(JD, "worker_%d.npz" % WORKER)
    np.savez(out[:-4] + "_tmp.npz", pn=pn, uv=uv); os.replace(out[:-4] + "_tmp.npz", out)
    prog("done", "worker %d done (%d triangles)" % (WORKER, len(pn)), 1.0)


def plan_workers(np, pid, nisl, n_workers, parts):
    """Longest-processing-time split: heaviest parts first, each to the least loaded worker."""
    tris = np.bincount(pid, minlength=len(nisl))
    cost = {k: float(nisl[k]) ** 1.3 + tris[k] / 20000.0 for k in parts}
    loads = [[0.0, []] for _ in range(n_workers)]
    for k in sorted(parts, key=lambda k: -cost[k]):
        b = min(loads, key=lambda x: x[0]); b[0] += cost[k]; b[1].append(int(k))
    return [{"parts": b[1], "cost": round(b[0], 1)} for b in loads if b[1]]


# ----------------------------------------------------------------------------- main
def main():
    import hou
    import numpy as np
    S = J["settings"]
    res = int(S["res"]); pad = int(S["pad"]); rot = bool(S["rotate"])
    mode = S["layout"]                      # sets | part | udim
    prog("load", "loading %d unique parts" % len(J["masters"]), 0.02)
    obj = hou.node("/obj").createNode("geo", "uvjob")
    f = obj.createNode("file", "masters"); f.parm("file").set(J["masters_path"])
    g = f.geometry()
    n_all = len(g.prims())
    pid_all = np.array(g.primIntAttribValues("part_idx"), np.int64)
    parts = sorted(int(k) for k in J["masters"])
    on = ["0"] * max(int(J["n_part_idx"]), int(pid_all.max()) + 1)
    for k in parts: on[k] = "1"
    hk = obj.createNode("attribwrangle", "heroes"); hk.setInput(0, f); hk.parm("class").set(1)
    hk.parm("snippet").set("int on[] = array(%s);\ni@__pn0 = @primnum;\ni@__hero = on[clamp(i@part_idx, 0, len(on) - 1)];\n" % ", ".join(on))
    hb = obj.createNode("blast", "hero_parts"); hb.setInput(0, hk); hb.parm("group").set("@__hero==0")
    last = hb
    prog("load", "%d triangles, %d of them in the %d hero parts" % (n_all, len(hb.geometry().prims()), len(parts)), 0.05)
    pre = True
    # resume: a previous run of this job got as far as the laid-out parts (e.g. it failed while saving) - reuse them
    prev = J.get("resume") or {}
    resume = bool(prev.get("stage_a_input")) and os.path.exists(prev["stage_a_input"]) and prev.get("workers") and all(
        os.path.exists(os.path.join(JD, "worker_%d.npz" % i)) for i in range(len(prev["workers"])))
    if resume:
        prog("resume", "reusing the remeshed / flattened parts and the part layouts from the previous run", 0.1)
        rf = obj.createNode("file", "resume"); rf.parm("file").set(prev["stage_a_input"]); last = rf
    if not resume and S.get("even") and any(m.get("even") for m in J["masters"].values()):
        prog("remesh", "even tessellation on the selected parts (slow)", 0.08)
        ms = obj.createNode("attribwrangle", "meshsize"); ms.setInput(0, last); ms.parm("class").set(2)
        ms.parm("snippet").set('f@meshsize = clamp(prim(0, "part_size", pointprims(0, @ptnum)[0]) * %f, %f, %f);'
                               % (S["even_rel"] / 100.0, S["even_min"], S["even_max"]))
        rm = obj.createNode("remesh::2.0", "remesh"); rm.setInput(0, ms)
        rm.parm("group").set("@even_sel==1"); rm.parm("hard_edges").set("cad_hard cad_open"); rm.parm("uvseams").set(1)
        rm.parm("uvattrib").set("uv"); rm.parm("sizing").set(1); rm.parm("usemeshsizeattrib").set(1)
        rm.parm("meshsizeattrib").set("meshsize"); rm.parm("useouthardedgesgroup").set(1); rm.parm("outhardedgesgroup").set("cad_hard")
        rm.geometry(); last = rm; pre = True
    if not resume and S.get("hq"):
        prog("seams", "high-quality seams (sharp CAD edges enforced, smooth faces joined)", 0.15)
        au = obj.createNode("uvautoseam", "seams"); au.setInput(0, last)
        au.parm("enforcecuts").set(1); au.parm("preseams").set("cad_hard cad_open")
        au.parm("outputgroups").set(1); au.parm("seamsgroupname").set("uv_seams")
        au.geometry()
        prog("flatten", "flattening islands (%s)" % ("ABF" if S.get("method") == 1 else "conformal"), 0.35)
        fl = obj.createNode("uvflatten", "flatten"); fl.setInput(0, au)
        fl.parm("method").set(int(S.get("method", 0))); fl.parm("seamgroup").set("uv_seams")
        fl.parm("keepexistingseams").set(0); fl.parm("layout").set(0)
        fl.geometry(); last = fl; pre = True
    gl = last.geometry()
    # workers start from the hero parts only (remeshed / flattened when those are on)
    if resume:
        src_path = prev["stage_a_input"]
    else:
        src_path = os.path.join(os.path.dirname(J["masters_path"]), os.path.basename(JD) + "_stage_a_input.bgeo.sc")
        gl.saveToFile(src_path)

    # ---- stage A plan: packing raster per part (estimated final size, capped at the packing precision) and padding
    # (requested px at final size, reduced where a small part cannot hold that much padding around all its islands)
    est = J["atlas_px"]; cap = int(S.get("pack_res", 1024))
    npi = int(J["n_part_idx"])
    pid = np.array(gl.primIntAttribValues("part_idx"), np.int64)
    if gl.findPrimAttrib("cad_face") is not None:
        gf = np.array(gl.primIntAttribValues("cad_face"), np.int64)
        nisl = np.bincount(np.unique(pid * 1000000 + gf) // 1000000, minlength=npi)
    else:
        nisl = np.ones(npi)
    if S.get("hq"):
        nisl = np.maximum(1, nisl // 3)
    px_l, pad_l, reduced = [], [], 0
    for k in range(npi):
        e = float(est.get(str(k), res)); r = int(min(max(e, 128), cap))
        want = pad * r / max(e, 1.0); room = r / (3.0 * math.sqrt(max(nisl[k], 1)))
        pp = max(1.0, min(want, room, 64.0))
        if str(k) in est and pp < want - 0.5: reduced += 1
        px_l.append(r); pad_l.append(pp)
    nw = max(1, int(S.get("workers", 1)))
    plan = prev["workers"] if resume else plan_workers(np, pid, nisl, nw, parts)
    J.update(workers=plan, px_l=px_l, pad_l=pad_l, stage_a_input=src_path)
    json.dump(J, open(JOB, "w"))
    t_a0 = time.time()
    results, failed = {}, []
    if resume:
        for i in range(len(plan)):
            results[i] = np.load(os.path.join(JD, "worker_%d.npz" % i))
    elif len(plan) > 1:
        prog("atlas", "laying out part islands with %d background workers" % len(plan), 0.4)
        env = dict(os.environ)
        env["HOUDINI_MAXTHREADS"] = str(max(1, int(J.get("threads", os.cpu_count() or 4)) // len(plan)))
        hy = os.path.join(os.environ.get("HFS", ""), "bin", "hython.exe")
        if not os.path.exists(hy): hy = sys.executable
        procs = []
        for i in range(len(plan)):
            lp = open(os.path.join(JD, "worker_%d.log" % i), "w")
            procs.append(subprocess.Popen([hy, os.path.abspath(__file__), JOB, "--worker", str(i)], stdin=subprocess.DEVNULL,
                                          stdout=lp, stderr=subprocess.STDOUT, env=env,
                                          creationflags=0x08000000 | 0x00004000))
            CHILDREN.append(procs[-1])
        while any(p.poll() is None for p in procs):
            done = sum(1 for p in procs if p.poll() is not None)
            prog("atlas", "%d of %d workers finished" % (done, len(procs)), 0.4 + 0.35 * done / len(procs))
            time.sleep(2)
        for i, p in enumerate(procs):
            out = os.path.join(JD, "worker_%d.npz" % i)
            if p.returncode == 0 and os.path.exists(out):
                results[i] = np.load(out)
            else:
                failed.append(i)
        if failed:
            prog("atlas", "%d worker(s) could not run (licence?) - doing their parts here" % len(failed), 0.75)
    else:
        failed = list(range(len(plan)))
    for i in failed:
        prog("atlas", "laying out part islands (%d parts)" % len(plan[i]["parts"]), 0.5)
        pn_i, uv_i = stage_a(hou, np, src_path, plan[i]["parts"], px_l, pad_l, rot, "m%d" % i)
        results[i] = {"pn": pn_i, "uv": uv_i}
    t_a = time.time() - t_a0
    # merge back into the original primitive order
    pid_h = pid                                       # hero subset, for the per-part statistics
    uv_h = np.zeros((len(pid_h), 3, 2), np.float64)
    pn0 = np.array(gl.primIntAttribValues("__pn0"), np.int64)
    inv = np.full(n_all, -1, np.int64); inv[pn0] = np.arange(len(pn0))
    for r in results.values():
        uv_h[inv[np.asarray(r["pn"])]] = np.asarray(r["uv"])
    uv = uv_h; pid = pid_h
    area = 0.5 * np.abs((uv[:, 1, 0] - uv[:, 0, 0]) * (uv[:, 2, 1] - uv[:, 0, 1]) - (uv[:, 1, 1] - uv[:, 0, 1]) * (uv[:, 2, 0] - uv[:, 0, 0]))
    nmax = int(pid.max()) + 1
    fill = np.maximum(np.bincount(pid, area, nmax), 1e-3)
    lo_u = np.full(nmax, 1e9); lo_v = np.full(nmax, 1e9); hi_u = np.full(nmax, -1e9); hi_v = np.full(nmax, -1e9)
    np.minimum.at(lo_u, pid, uv[:, :, 0].min(1)); np.minimum.at(lo_v, pid, uv[:, :, 1].min(1))
    np.maximum.at(hi_u, pid, uv[:, :, 0].max(1)); np.maximum.at(hi_v, pid, uv[:, :, 1].max(1))
    prog("atlas", "saving part atlases", 0.8)
    if S.get("even") and any(m.get("even") for m in J["masters"].values()):
        # remeshed heroes: their geometry is the result (non-heroes come from the converter in Houdini)
        uv3 = np.zeros((len(pid) * 3, 3), np.float32); uv3[:, :2] = uv.reshape(-1, 2)
        gl = gl.freeze()                    # a node's geometry is read-only: write the UVs into a copy
        gl.setVertexFloatAttribValuesFromString("uv", uv3.tobytes())
        gl.saveToFile(os.path.join(JD, "atlas_tmp.bgeo.sc")); os.replace(os.path.join(JD, "atlas_tmp.bgeo.sc"), os.path.join(JD, "atlas.bgeo.sc"))
    else:   # same topology: UVs for all masters in their original order (non-heroes zero, ignored in Houdini)
        full = np.zeros((n_all, 3, 2), np.float32); full[pn0] = uv
        np.savez(os.path.join(JD, "atlas_tmp.npz"), uv=full.reshape(-1, 2), nprim=n_all, heroes=np.array(parts, np.int64))
        os.replace(os.path.join(JD, "atlas_tmp.npz"), os.path.join(JD, "atlas_uv.npz"))

    # ---- stage B: rectangles -> texture sets / UDIM tiles, one texel density
    prog("pack", "packing part blocks (%s)" % mode, 0.85)
    M = J["masters"]
    def block(k):
        """atlas used box (atlas units) and px size at density 1 px/mm: atlas side = sqrt(area / fill)."""
        k = int(k)
        w = max(hi_u[k] - lo_u[k], 1e-6); h = max(hi_v[k] - lo_v[k], 1e-6)
        side = math.sqrt(max(M[str(k)]["area"], 1e-9) / max(fill[k], 1e-9))     # mm per atlas unit
        return w, h, side
    items_src = J["copies"] if S.get("unique") else [{"key": k, "master": int(k), "set": M[k]["set"]} for k in M]
    place, report = {}, {"mode": mode, "unique": bool(S.get("unique")), "res": res, "pad": pad,
                         "padding_reduced_parts": reduced, "stage_a_seconds": round(t_a, 1),
                         "workers": len(plan), "workers_failed": len(failed) if len(plan) > 1 else 0}
    if mode == "part":
        for it in items_src:
            k = it["master"]
            place[str(it["key"])] = {"tile": 1001, "u0": 0.0, "v0": 0.0, "bu": 0.0, "bv": 0.0, "bw": 1.0, "s": 1.0, "rot": 0,
                                     "set": it.get("name") or M[str(k)]["part"]}
        report.update(sets=len(place), density=None)
    else:
        groups = {}
        for it in items_src:
            groups.setdefault(it["set"] if mode == "sets" else "udim", []).append(it)
        dens = {}
        for gi, (gname, its) in enumerate(sorted(groups.items())):
            items = []
            for it in its:
                w, h, side = block(it["master"])
                items.append((str(it["key"]), w * side, h * side))        # px at 1 px/mm
            if mode == "udim" and S["density_mode"] == "fixed":
                d = float(S["density"])
                r = pack_bins([(k, w * d, h * d) for k, w, h in items], res, pad, rot, 10000)
                if r is None:
                    big = max(max(w, h) * d for _, w, h in items)
                    raise RuntimeError("a part is %.0f px at %.2f px/mm - larger than one %d px tile. Lower the px/mm." % (big, d, res))
                s, packed = d, r
            else:
                nb = int(S["tiles"]) if mode == "udim" else 1
                s, packed = fit_scale(items, res, pad, rot, nb)
            dens[gname] = s
            size = {k: (w, h) for k, w, h in items}
            for it in its:
                key = str(it["key"]); k = it["master"]
                b, x, y, rr = packed[key]
                w, h, side = block(k)
                # atlas units -> final tile units: (uv - box min) * side * s / res, rotated 90 if packed rotated
                place[key] = {"tile": 1001 + (b % 10) + 10 * (b // 10), "u0": (x + pad / 2.0) / res, "v0": (y + pad / 2.0) / res,
                              "bu": lo_u[k], "bv": lo_v[k], "bw": w, "s": side * s / res, "rot": int(rr),
                              "set": gname if mode == "sets" else "udim"}
            prog("pack", "%s: %d blocks at %.3f px/mm" % (gname, len(its), s), 0.85 + 0.1 * (gi + 1) / len(groups))
        report.update(sets=len(groups), density=dens,
                      tiles=len({p["tile"] for p in place.values()}))
    report["seconds"] = round(time.time() - T0, 1)
    report["heroes"] = len(parts)
    json.dump({"place": place, "report": report, "heroes": parts}, open(os.path.join(JD, "placement.json"), "w"))
    prog("done", "done in %.0f s" % (time.time() - T0), 1.0)
    for tmp in {J["masters_path"], src_path}:
        try:
            os.remove(tmp)                  # the job's own temporary inputs (in the system temp folder)
        except Exception:
            pass


try:
    worker() if WORKER >= 0 else main()
except Exception as e:
    traceback.print_exc()
    for p in CHILDREN:                      # never leave workers running after the main job failed
        try:
            if p.poll() is None:
                subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True, creationflags=0x08000000, timeout=20)
        except Exception:
            pass
    try:
        prog("failed", repr(e), 1.0)
    except Exception:
        pass
    sys.exit(1)
