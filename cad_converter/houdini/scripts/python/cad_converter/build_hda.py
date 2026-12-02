"""Builds otls/cad_converter.hda (CAD Converter 1.0) from scratch. Run inside Houdini:
    import cad_converter.build_hda as b; b.build()
Keeps the HDA reproducible: change this script, rebuild, bump the version."""
import os
import hou
from . import runtime_setup as rs

TYPE_NAME = "territory::cad_converter::1.0"
LABEL = "CAD Converter 1.0"

def _cb(fn):
    return "import cad_converter.ui as u; u.%s(kwargs['node'])" % fn

def _hide(t, cond):
    t.setConditional(hou.parmCondType.HideWhen, cond); return t

def _ro(t):
    t.setConditional(hou.parmCondType.DisableWhen, "{ format_mode != -1 }"); return t   # read-only display field

def _parms():
    T = hou
    g = hou.ParmTemplateGroup()
    src = hou.FolderParmTemplate("f_src", "Source", folder_type=hou.folderType.Tabs)
    src.addParmTemplate(hou.StringParmTemplate("file", "CAD File", 1, string_type=hou.stringParmType.FileReference,
        file_type=hou.fileType.Any, script_callback=_cb("on_file_changed"), script_callback_language=hou.scriptLanguage.Python,
        tags={"filechooser_pattern": "*.step *.stp *.STEP *.STP *.iges *.igs *.IGES *.IGS *.stl *.STL"}))
    src.addParmTemplate(_ro(hou.StringParmTemplate("detected", "Detected", 1)))
    src.addParmTemplate(hou.MenuParmTemplate("quality", "Quality", ("draft", "medium", "fine", "custom"),
        ("Draft (0.5 mm, 30 deg)", "Medium (0.1 mm, 20 deg)", "Fine (0.02 mm, 10 deg)", "Custom"), default_value=1))
    src.addParmTemplate(_hide(hou.FloatParmTemplate("lin_defl", "Chord Error (mm)", 1, default_value=(0.1,), min=0.001, max=5), "{ quality != custom }"))
    src.addParmTemplate(_hide(hou.FloatParmTemplate("ang_defl", "Angle Limit (deg)", 1, default_value=(20.0,), min=1, max=60), "{ quality != custom }"))
    src.addParmTemplate(hou.ToggleParmTemplate("heal", "Repair Geometry (slower)", default_value=False))
    src.addParmTemplate(hou.ToggleParmTemplate("sew", "Sew Loose Surfaces (IGES)", default_value=True,
        help="Joins loose faces into shells before meshing, so surfaces share edges (no cracks). Solids are untouched."))
    src.addParmTemplate(hou.ButtonParmTemplate("import_btn", "Import", script_callback=_cb("run_import"),
        script_callback_language=hou.scriptLanguage.Python))
    src.addParmTemplate(_ro(hou.StringParmTemplate("status", "Status", 1)))
    src.addParmTemplate(hou.ButtonParmTemplate("log_btn", "Open Log", script_callback=_cb("open_log"),
        script_callback_language=hou.scriptLanguage.Python))
    g.append(src)
    out = hou.FolderParmTemplate("f_out", "Output", folder_type=hou.folderType.Tabs)
    out.addParmTemplate(hou.MenuParmTemplate("output_mode", "Output", ("packed", "unpacked", "report", "curves"),
        ("Packed parts (instanced)", "Unpacked geometry", "Report (one point per part)", "CAD edges (curves)"), default_value=0))
    out.addParmTemplate(_hide(hou.MenuParmTemplate("curve_edges", "Edges", ("sharp", "all", "open"),
        ("Sharp + open edges", "All CAD edges", "Open (boundary) edges only"), default_value=0), "{ output_mode != curves }"))
    out.addParmTemplate(hou.StringParmTemplate("path_filter", "Path Filter", 1, default_value=("",),
        help="Space-separated patterns on the assembly path, e.g. */Bracket*  (blank = everything)"))
    out.addParmTemplate(hou.FloatParmTemplate("scale", "Scale (1 = millimetres)", 1, default_value=(1.0,), min=0.0001, max=10))
    out.addParmTemplate(hou.SeparatorParmTemplate("s_piv"))
    out.addParmTemplate(hou.MenuParmTemplate("pivot_mode", "Pivot", ("cad", "bbox", "axis", "custom"),
        ("CAD origin (inherit as authored)", "Bounding-box centre", "Rotation axis (round parts, else box centre)", "Custom anchor"),
        default_value=0, help="CAD origin keeps each part's authored axis; parts authored at world 0 stay at world 0."))
    out.addParmTemplate(_hide(hou.FloatParmTemplate("anchor", "Anchor (% of box, -100..100)", 3, default_value=(0.0, -100.0, 0.0),
        min=-100, max=100, min_is_strict=True, max_is_strict=True, naming_scheme=hou.parmNamingScheme.XYZW), "{ pivot_mode != custom }"))
    out.addParmTemplate(_hide(hou.ButtonParmTemplate("apply_anchor", "Apply Anchors (re-align)", script_callback=_cb("apply_anchors"),
        script_callback_language=hou.scriptLanguage.Python), "{ pivot_mode != custom }"))
    out.addParmTemplate(hou.FloatParmTemplate("anchor_applied", "Applied Anchor", 3, default_value=(0.0, -100.0, 0.0),
        naming_scheme=hou.parmNamingScheme.XYZW, is_hidden=True))
    mp = hou.FolderParmTemplate("pivot_rules", "Pivot Rules (first match wins, else the Pivot above)",
        folder_type=hou.folderType.MultiparmBlock, default_value=0)
    mp.addParmTemplate(hou.ToggleParmTemplate("pr_on#", "Enable", default_value=True))
    mp.addParmTemplate(hou.StringParmTemplate("pr_match#", "Match", 1, default_value=("",),
        help="| separated. Category (Bearings, Fasteners*), path (*/Wheels/*, or a group path from the CAD Browser), "
             "or a token: @axis @origin @thin @open @dup @mirrored @hidden @all. Prefix ! to exclude."))
    mp.addParmTemplate(hou.MenuParmTemplate("pr_mode#", "Pivot", ("cad", "bbox", "axis", "custom"),
        ("CAD origin", "Bounding-box centre", "Rotation axis", "Custom anchor"), default_value=1))
    mp.addParmTemplate(_hide(hou.FloatParmTemplate("pr_anchor#", "Anchor %", 3, default_value=(0.0, -100.0, 0.0),
        min=-100, max=100, min_is_strict=True, max_is_strict=True, naming_scheme=hou.parmNamingScheme.XYZW), "{ pr_mode# != custom }"))
    out.addParmTemplate(mp)
    out.addParmTemplate(hou.StringParmTemplate("highlight_paths", "Highlight Paths", 1, default_value=("",),
        help="Set by the CAD Browser: parts under these paths are drawn yellow (| separated)."))
    out.addParmTemplate(hou.FloatParmTemplate("stl_weld", "STL Weld Distance (mm)", 1, default_value=(0.001,), min=0, max=1))
    out.addParmTemplate(hou.SeparatorParmTemplate("s_attr"))
    for nm, lab in (("a_face", "CAD Face Ids (cad_face)"), ("a_surf", "Surface Types (surf_type, surf_axis...)"),
                    ("a_n", "Normals (N)"), ("a_uv", "Raw CAD Surface Parameters (cad_uv)"), ("a_cd", "CAD Colours (Cd)")):
        out.addParmTemplate(hou.ToggleParmTemplate(nm, lab, default_value=(nm != "a_uv")))
    g.append(out)
    pt = hou.FolderParmTemplate("f_parts", "Parts", folder_type=hou.folderType.Tabs)
    for key, lab in (("parts", "Parts"), ("dups", "Duplicates"), ("tris", "Triangles"), ("cats", "Categories"),
                     ("pivots", "Pivots"), ("detect", "Detection")):
        t = _ro(hou.StringParmTemplate("sum_" + key, lab, 1))
        t.setDefaultExpression(("import cad_converter.ui as u\nreturn u.summary(hou.pwd(), '%s')" % key,))
        t.setDefaultExpressionLanguage((hou.scriptLanguage.Python,))
        pt.addParmTemplate(t)
    for key, lab, fn in (("browser_btn", "Open CAD Browser", "open_browser"), ("csv_btn", "Export CSV Report", "export_csv"),
                         ("reorg_btn", "Re-organise", "reorganize"), ("rules_btn", "Edit Default Rules", "edit_rules"),
                         ("srules_btn", "Create / Edit Scene Rules", "edit_scene_rules")):
        pt.addParmTemplate(hou.ButtonParmTemplate(key, lab, script_callback=_cb(fn), script_callback_language=hou.scriptLanguage.Python))
    pt.addParmTemplate(hou.SeparatorParmTemplate("s_vis"))
    pt.addParmTemplate(hou.IntParmTemplate("vis_samples", "Hidden Test Samples per Part", 1, default_value=(32,), min=4, max=256))
    pt.addParmTemplate(hou.FloatParmTemplate("vis_open", "Open Space (% of assembly size)", 1, default_value=(10.0,), min=0, max=100,
        help="A sample is visible when a ray travels this far (percent of the assembly diagonal) without meeting another part. "
             "0 = it must leave the whole assembly (outside view only: everything inside a closed room or housing counts as hidden)."))
    pt.addParmTemplate(hou.ButtonParmTemplate("vis_btn", "Analyse Hidden Parts", script_callback=_cb("analyse_hidden"),
        script_callback_language=hou.scriptLanguage.Python,
        help="Ray test against the loaded parts. Results show in the CAD Browser (Hidden filter) and as the hidden / visibility attributes."))
    g.append(pt)
    adv = hou.FolderParmTemplate("f_adv", "Advanced", folder_type=hou.folderType.Tabs)
    adv.addParmTemplate(hou.ToggleParmTemplate("keep_cad_hierarchy", "Keep CAD Hierarchy Exactly", default_value=False,
        help="Off: organised hierarchy (categories, copies, clusters). On: path is exactly the authored CAD tree."))
    adv.addParmTemplate(hou.ToggleParmTemplate("dedupe", "Detect Duplicate Parts", default_value=True))
    adv.addParmTemplate(hou.ToggleParmTemplate("merge_mirrored", "Merge Mirrored Duplicates", default_value=False,
        help="Instance left/right mirror copies from one master (mirrored transform; winding fixed on unpack)."))
    adv.addParmTemplate(hou.FloatParmTemplate("dedupe_tol", "Duplicate Tolerance (fraction of size)", 1, default_value=(0.0001,), min=0, max=0.01))
    adv.addParmTemplate(hou.FloatParmTemplate("cluster_gap", "Cluster Gap (mm)", 1, default_value=(1.0,), min=0, max=50,
        help="Flat bags of bodies are split into clusters of bodies whose boxes touch within this gap."))
    adv.addParmTemplate(hou.IntParmTemplate("flat_bag_min", "Split Parts With More Bodies Than", 1, default_value=(20,), min=2, max=1000))
    adv.addParmTemplate(hou.FloatParmTemplate("thin_mm", "Thin Sheet Below (mm)", 1, default_value=(3.0,), min=0, max=20,
        help="Closed parts whose mean thickness (2 x volume / area) is below this and below 3% of their size are flagged thin_sheet."))
    adv.addParmTemplate(hou.ToggleParmTemplate("skip_hidden", "Skip Hidden Parts", default_value=False,
        help="Leave out parts the hidden-part analysis (Parts tab) found fully enclosed."))
    adv.addParmTemplate(hou.StringParmTemplate("rules_file", "Rules File", 1, default_value=("",),
        string_type=hou.stringParmType.FileReference, file_type=hou.fileType.Any, tags={"filechooser_pattern": "*.json"},
        help="Extra classification rules (highest priority). $JOB/ and $HIP/cad_classify_rules.json are picked up automatically."))
    adv.addParmTemplate(hou.StringParmTemplate("skip_paths", "Skipped Paths", 1, default_value=("",),
        help="Set by the CAD Browser: parts under these paths are left out (| separated)."))
    adv.addParmTemplate(hou.SeparatorParmTemplate("s_adv0"))
    adv.addParmTemplate(hou.StringParmTemplate("cache_root", "Cache Folder", 1, default_value=("$HIP/cad_cache",),
        string_type=hou.stringParmType.FileReference, file_type=hou.fileType.Directory))
    adv.addParmTemplate(hou.IntParmTemplate("workers", "Worker Processes", 1, default_value=(16,), min=1, max=64))
    adv.addParmTemplate(hou.FloatParmTemplate("part_timeout", "Time Limit per Part (s)", 1, default_value=(300.0,), min=10, max=3600))
    adv.addParmTemplate(hou.FloatParmTemplate("min_rel_defl", "Min Chord Error (fraction of part size)", 1, default_value=(0.0001,), min=0, max=0.01))
    adv.addParmTemplate(hou.ButtonParmTemplate("setup_btn", "Set Up / Check Runtime",
        script_callback="import cad_converter.runtime_setup as r; r.ensure_ready(True)", script_callback_language=hou.scriptLanguage.Python))
    adv.addParmTemplate(hou.SeparatorParmTemplate("s_int"))
    adv.addParmTemplate(_ro(hou.StringParmTemplate("cache_dir", "Loaded Cache (read-only)", 1)))
    adv.addParmTemplate(hou.IntParmTemplate("reload", "Reload Counter", 1, default_value=(0,), is_hidden=True))
    adv.addParmTemplate(hou.IntParmTemplate("format_mode", "Format Mode", 1, default_value=(0,), is_hidden=True))
    adv.addParmTemplate(hou.IntParmTemplate("pending_pid", "Pending PID", 1, default_value=(0,), is_hidden=True))
    adv.addParmTemplate(hou.StringParmTemplate("pending_cache", "Pending Cache", 1, is_hidden=True))
    g.append(adv)
    return g

def _network(sub):
    def mk(t, n, inp=None):
        x = sub.createNode(t, n)
        if inp is not None:
            for i, s in enumerate(inp if isinstance(inp, (list, tuple)) else [inp]):
                if s is not None: x.setInput(i, s)
        return x
    load = mk("python", "LOAD_parts")
    load.parm("python").set("# reads the converter cache (numpy only, no CAD kernel)\nimport cad_converter.loader as L\n"
                            "node = hou.pwd()\nnode.parent().evalParm('reload')\nL.cook_parts(node)\n")
    eg = mk("attribwrangle", "EDGE_groups", load); eg.parm("class").set(0)
    eg.parm("snippet").set('// exact CAD edges as edge groups: cad_hard (sharp), cad_open (open boundary)\n'
        'int h[] = detail(0, "cad_hard_pairs");\nfor (int i = 0; i + 1 < len(h); i += 2) setedgegroup(0, "cad_hard", h[i], h[i + 1], 1);\n'
        'int o[] = detail(0, "cad_open_pairs");\nfor (int i = 0; i + 1 < len(o); i += 2) setedgegroup(0, "cad_open", o[i], o[i + 1], 1);\n')
    ec = mk("attribdelete", "EDGE_clean", eg); ec.parm("dtldel").set("cad_hard_pairs cad_open_pairs")
    ip = mk("python", "INSTANCE_points")
    ip.parm("python").set("import cad_converter.loader as L\nnode = hou.pwd()\nnode.parent().evalParm('reload')\nL.cook_instances(node)\n")
    cp = mk("copytopoints::2.0", "PLACE_parts", [ec, ip])
    cp.parm("pack").set(1); cp.parm("useidattrib").set(1); cp.parm("idattrib").set("part_idx")
    cp.parm("targetattribs").set(1); cp.parm("applyto1").set(2); cp.parm("applymethod1").set(0)
    ATTRS = ("name path cad_path group_path group_kind category body_uid is_duplicate cad_origin origin_at_zero has_rot_axis "
             "mirrored inst_i thin_sheet thickness_mm visibility hidden pivot_rule")
    cp.parm("applyattribs1").set(ATTRS)
    cp.parm("pivot").set("origin")
    pv = mk("attribwrangle", "PIVOT_set", [cp, ip]); pv.parm("class").set(1)
    pv.parm("snippet").set('// Move each packed pivot onto the chosen anchor without moving the geometry\n'
        'vector q = point(1, "pivot", @primnum);\nmatrix3 T = primintrinsic(0, "transform", @primnum);\n'
        'vector old = primintrinsic(0, "pivot", @primnum);\nsetprimintrinsic(0, "pivot", @primnum, q);\n'
        'int pt = primpoint(0, @primnum, 0);\nsetpointattrib(0, "P", pt, point(0, "P", pt) + (q - old) * T);\n')
    up0 = mk("unpack", "UNPACK_raw", pv); up0.parm("transfer_attributes").set("*")
    # mirrored instances (negative determinant) come out inside-out: N is right, winding is not -> reverse them
    rv = mk("reverse", "MIRROR_fix", up0); rv.parm("group").set("@mirrored==1")
    up = mk("null", "UNPACK", rv)
    # CAD edges as curves, placed like the parts (not packed: pivot attribute honoured, positions exact)
    cs = mk("python", "CURVES_src")
    cs.parm("python").set("import cad_converter.loader as L\nnode = hou.pwd()\nnode.parent().evalParm('reload')\nL.cook_curves(node)\n")
    cj = mk("polypath", "CURVES_join", cs)
    cc = mk("copytopoints::2.0", "CURVES_place", [cj, ip])
    cc.parm("pack").set(0); cc.parm("useidattrib").set(1); cc.parm("idattrib").set("part_idx")
    cc.parm("targetattribs").set(1); cc.parm("applyto1").set(2); cc.parm("applymethod1").set(0); cc.parm("applyattribs1").set(ATTRS)
    # hidden-part analysis (cooked only by the Analyse Hidden Parts button)
    vs = mk("python", "VIS_samples")
    vs.parm("python").set("import cad_converter.loader as L\nnode = hou.pwd()\nnode.parent().evalParm('reload')\nL.cook_vis_samples(node)\n")
    vr = mk("attribwrangle", "VIS_rays", [vs, up]); vr.parm("class").set(2)
    vr.parm("snippet").set('// visible = some ray of 26 reaches open space: no other part within reach (own part ignored)\n'
        '// reach = Open Space % of the assembly size (0 = must leave the whole assembly)\n'
        'int self = i@inst_i; float L = detail(0, "ray_len"); int vis = 0;\n'
        'float k = ch("../vis_open"); float reach = k > 0 ? k / 100.0 * detail(0, "asm_diag") : 1e30;\n'
        'for (int d = 0; d < 27 && !vis; d++) {\n'
        '    if (d == 13) continue;\n'
        '    vector dir = normalize(set(d % 3 - 1, (d / 3) % 3 - 1, d / 9 - 1)) * L;\n'
        '    vector hp[]; int hpr[]; vector huv[];\n'
        '    int n = intersect_all(1, "", v@P, dir, hp, hpr, huv, 0.001, 0.001);\n'
        '    int blocked = 0;\n'
        '    for (int h = 0; h < n; h++) if (prim(1, "inst_i", hpr[h]) != self && distance(hp[h], v@P) < reach) { blocked = 1; break; }\n'
        '    if (!blocked) vis = 1;\n'
        '}\ni@vis = vis;\n')
    rp = mk("python", "REPORT")
    rp.parm("python").set("import cad_converter.loader as L\nnode = hou.pwd()\nnode.parent().evalParm('reload')\nL.cook_report(node)\n")
    osw = mk("switch", "OUTPUT_mode", [pv, up, rp, cc]); osw.parm("input").setExpression('ch("../output_mode")')
    hl = mk("attribwrangle", "HIGHLIGHT", osw); hl.parm("class").set(1)
    hl.parm("snippet").set('// CAD Browser highlight: parts under the listed paths turn yellow, the rest grey\n'
        'string pats[] = split(chs("../highlight_paths"), "|");\n'
        'string p = prim(0, "path", @primnum);\nv@Cd = {0.42, 0.43, 0.46};\n'
        'foreach (string s; pats) if (s != "" && startswith(p, s)) { v@Cd = {1, 0.85, 0.1}; break; }\n')
    hsw = mk("switch", "HIGHLIGHT_on", [osw, hl])
    hsw.parm("input").setExpression('strlen(chs("../highlight_paths")) > 0 && ch("../output_mode") != 2')
    # STL branch: Houdini reads STL itself
    sf = mk("file", "STL_file"); sf.parm("file").set('`chs("../file")`')
    sw = mk("fuse::2.0", "STL_weld", sf); sw.parm("tol3d").setExpression('ch("../stl_weld")')
    sc = mk("connectivity", "STL_parts", sw); sc.parm("connecttype").set(1); sc.parm("attribname").set("part_idx")
    sn = mk("attribwrangle", "STL_name", sc); sn.parm("class").set(1)
    sn.parm("snippet").set('// STL has no part names: one part per connected piece\ns@name = sprintf("stl_part_%04d", i@part_idx);\ns@path = "/" + s@name;\n')
    fm = mk("switch", "FORMAT", [hsw, sn]); fm.parm("input").setExpression('ch("../format_mode")')
    xf = mk("xform", "SCALE", fm); xf.parm("scale").setExpression('ch("../scale")')
    o = mk("output", "output0", xf)
    o.setDisplayFlag(True); o.setRenderFlag(True)
    sub.layoutChildren()

def _snapshot():
    """Values of every existing CAD Converter node, so a rebuild never resets artists' settings."""
    snap = {}
    t = hou.nodeType(hou.sopNodeTypeCategory(), TYPE_NAME)
    if t is None:
        return snap
    for inst in t.instances():
        if not inst.parms():           # interface missing (failed earlier build): nothing worth keeping
            continue
        vals = {}
        for p in inst.parms():                      # multiparm counts first, so their instances exist on restore
            if p.isMultiParmParent():
                vals[p.name()] = ("v", p.eval())
        for p in inst.parms():
            if p.parmTemplate().type() in (hou.parmTemplateType.Folder, hou.parmTemplateType.FolderSet, hou.parmTemplateType.Button):
                continue
            try:
                vals[p.name()] = ("x", p.expression(), p.expressionLanguage())
            except hou.OperationFailed:
                vals[p.name()] = ("v", p.unexpandedString() if p.parmTemplate().type() == hou.parmTemplateType.String else p.eval())
        snap[inst.path()] = vals
    return snap

def _restore(snap):
    for path, vals in snap.items():
        n = hou.node(path)
        if n is None:
            continue
        for name, v in vals.items():
            p = n.parm(name)
            if p is None or p.isLocked():
                continue
            try:
                if v[0] == "x":
                    if name.startswith("sum_"):
                        continue
                    p.setExpression(v[1], v[2])
                else:
                    p.set(v[1])
            except Exception:
                pass

def build(hda_path=None):
    snap = _snapshot()
    try:
        return _build(hda_path)
    finally:
        _restore(snap)

def _build(hda_path=None):
    hda_path = hda_path or os.path.join(rs.root(), "houdini", "otls", "cad_converter.hda").replace("\\", "/")
    ptg = _parms()                     # build the interface first: a failure here must not touch the installed HDA
    tmp = hou.node("/obj").createNode("geo", "_cad_converter_build")
    try:
        sub = tmp.createNode("subnet", "cad_converter")
        _network(sub)
        hda = sub.createDigitalAsset(name=TYPE_NAME, hda_file_name=hda_path, description=LABEL,
                                     min_num_inputs=0, max_num_inputs=0, version="1.0")
        d = hda.type().definition()
        d.setParmTemplateGroup(ptg)
        d.setIcon("SOP_file")
        try:
            d.setExtraFileOption("CAD Converter version", "1.0.1")
        except Exception:
            pass
        d.updateFromNode(hda)
        d.save(hda_path, hda)
        return hda_path
    finally:
        tmp.destroy()


# ============================================================================= CAD UV 1.0 (separate node)
UV_TYPE = "territory::cad_uv::1.0"
UV_LABEL = "CAD UV 1.0"
PLACED_ATTRS = ("name path cad_path group_path group_kind category body_uid is_duplicate cad_origin origin_at_zero "
                "has_rot_axis mirrored inst_i thin_sheet thickness_mm visibility hidden pivot_rule")

def _ucb(fn):
    return "import cad_converter.uvtool as u; u.%s(kwargs['node'])" % fn

def _uv_parms():
    g = hou.ParmTemplateGroup()
    t = hou.FolderParmTemplate("f_uv", "UVs", folder_type=hou.folderType.Tabs)
    t.addParmTemplate(hou.StringParmTemplate("converter", "CAD Converter", 1, default_value=("",),
        string_type=hou.stringParmType.NodeReference,
        help="The CAD Converter whose parts get UVs. Blank = the node wired into the input."))
    t.addParmTemplate(hou.MenuParmTemplate("output", "Output", ("packed", "unpacked"), ("Packed parts", "Unpacked geometry"), default_value=0))
    t.addParmTemplate(hou.SeparatorParmTemplate("s_hero"))
    t.addParmTemplate(hou.StringParmTemplate("hero_paths", "Hero Parts", 1, default_value=("",),
        help="Only these get UVs (| separated organised paths, CAD paths, or categories; a group includes everything under it). "
             "Fill it with Pick Hero Parts, Suggest, or the CAD Browser's UV Hero button. Everything else keeps simple "
             "real-world UVs and texture_set = Other Parts Texture Set (for triplanar / simple materials)."))
    for key, lab, fn in (("pick_btn", "Pick Hero Parts...", "pick_heroes"), ("suggest_btn", "Suggest", "suggest_heroes"),
                         ("clearh_btn", "Clear", "clear_heroes")):
        t.addParmTemplate(hou.ButtonParmTemplate(key, lab, script_callback=_ucb(fn), script_callback_language=hou.scriptLanguage.Python))
    t.addParmTemplate(hou.FloatParmTemplate("hero_min_size", "Suggest: Min Size (% of assembly)", 1, default_value=(10.0,), min=0, max=100,
        help="Suggest picks parts at least this big that are not hardware (fasteners, springs, bearings, seals, purchased...)."))
    t.addParmTemplate(hou.StringParmTemplate("other_set", "Other Parts Texture Set", 1, default_value=("simple",)))
    hi = _ro(hou.StringParmTemplate("hero_info", "Heroes", 1))
    hi.setDefaultExpression(("import cad_converter.uvtool as u\nreturn u.hero_summary(hou.pwd())",))
    hi.setDefaultExpressionLanguage((hou.scriptLanguage.Python,))
    t.addParmTemplate(hi)
    t.addParmTemplate(hou.SeparatorParmTemplate("s0"))
    t.addParmTemplate(hou.MenuParmTemplate("uv_layout", "Layout", ("sets", "part", "udim"),
        ("0-1 per texture set (category / group)", "0-1 per part", "UDIMs, one texel density"), default_value=0))
    t.addParmTemplate(_hide(hou.MenuParmTemplate("uv_set_by", "Texture Set By", ("category", "group"),
        ("Category (Bearings, Fasteners/Bolts...)", "Assembly group (first level under the top assembly)"), default_value=0),
        "{ uv_layout != sets }"))
    t.addParmTemplate(hou.MenuParmTemplate("uv_res", "Texture Resolution", ("1024", "2048", "4096", "8192"), ("1K", "2K", "4K", "8K"), default_value=2))
    t.addParmTemplate(hou.IntParmTemplate("uv_pad", "Padding (px)", 1, default_value=(16,), min=0, max=64))
    t.addParmTemplate(hou.MenuParmTemplate("uv_rotate", "Rotation", ("align", "free"),
        ("Axis-aligned (keeps CAD directions straight)", "Rotate 90 degrees to pack tighter"), default_value=0))
    t.addParmTemplate(_hide(hou.MenuParmTemplate("uv_density_mode", "Texel Density", ("auto", "fixed"),
        ("Fit into a number of tiles", "Fixed px per mm"), default_value=0), "{ uv_layout != udim }"))
    t.addParmTemplate(_hide(hou.IntParmTemplate("uv_tiles", "UDIM Tiles", 1, default_value=(10,), min=1, max=400),
        "{ uv_layout != udim } { uv_density_mode != auto }"))
    t.addParmTemplate(_hide(hou.FloatParmTemplate("uv_density", "Texel Density (px/mm)", 1, default_value=(4.0,), min=0.01, max=200),
        "{ uv_layout != udim } { uv_density_mode != fixed }"))
    t.addParmTemplate(hou.SeparatorParmTemplate("s1"))
    t.addParmTemplate(hou.ToggleParmTemplate("uv_hq", "High-Quality Unwrap", default_value=False,
        help="Seams on sharp CAD edges and open boundaries; smooth faces (fillets, blends, B-spline patches) joined into "
             "larger islands and flattened. Off: one island per CAD face, already in real-world scale."))
    t.addParmTemplate(_hide(hou.MenuParmTemplate("uv_method", "Flattening", ("scp", "abf"),
        ("Conformal (SCP) - no folds, recommended", "Angle-based (ABF)"), default_value=0), "{ uv_hq == 0 }"))
    t.addParmTemplate(hou.ToggleParmTemplate("uv_unique", "Unique UVs per Copy", default_value=False,
        help="Off: copies share their part's UVs (one texture, instancing kept). On: every placed copy gets its own UV space."))
    t.addParmTemplate(hou.ToggleParmTemplate("even_mesh", "Even Tessellation (Remesh)", default_value=False,
        help="Rebuild matching parts as even triangles for displacement (CAD edges kept). Slow - use Apply To for hero parts."))
    t.addParmTemplate(_hide(hou.StringParmTemplate("even_match", "Apply To", 1, default_value=("*",)), "{ even_mesh == 0 }"))
    t.addParmTemplate(_hide(hou.FloatParmTemplate("even_rel", "Edge Length (% of part size)", 1, default_value=(1.5,), min=0.1, max=10), "{ even_mesh == 0 }"))
    t.addParmTemplate(_hide(hou.FloatParmTemplate("even_min", "Min Edge (mm)", 1, default_value=(0.25,), min=0.01, max=10), "{ even_mesh == 0 }"))
    t.addParmTemplate(_hide(hou.FloatParmTemplate("even_max", "Max Edge (mm)", 1, default_value=(25.0,), min=0.1, max=500), "{ even_mesh == 0 }"))
    t.addParmTemplate(hou.SeparatorParmTemplate("s2"))
    t.addParmTemplate(hou.ButtonParmTemplate("gen_btn", "Generate UVs", script_callback=_ucb("generate"),
        script_callback_language=hou.scriptLanguage.Python,
        help="Runs in a separate background Houdini process; this session stays usable. Nothing is laid out until you press this."))
    t.addParmTemplate(hou.ButtonParmTemplate("regen_btn", "Regenerate", script_callback=_ucb("regenerate"),
        script_callback_language=hou.scriptLanguage.Python, help="Generate again even if UVs for these settings exist."))
    t.addParmTemplate(hou.ButtonParmTemplate("cancel_btn", "Cancel", script_callback=_ucb("cancel"), script_callback_language=hou.scriptLanguage.Python))
    t.addParmTemplate(hou.ButtonParmTemplate("log_btn", "Open Log", script_callback=_ucb("open_log"), script_callback_language=hou.scriptLanguage.Python))
    t.addParmTemplate(_ro(hou.StringParmTemplate("status", "Status", 1)))
    t.addParmTemplate(hou.SeparatorParmTemplate("s_view"))
    t.addParmTemplate(hou.ToggleParmTemplate("show_uv", "Show UV Layout", default_value=False,
        help="Viewport inspection: the parts are drawn flat in UV space, one square per texture set (side by side) or per "
             "UDIM tile, coloured per part, with tile frames. Turn off before exporting."))
    t.addParmTemplate(_hide(hou.FloatParmTemplate("uv_view_size", "Tile Size in Viewport", 1, default_value=(1000.0,), min=1, max=100000),
        "{ show_uv == 0 }"))
    t.addParmTemplate(_hide(hou.IntParmTemplate("uv_view_cols", "Sets per Row", 1, default_value=(10,), min=1, max=100),
        "{ show_uv == 0 }"))
    t.addParmTemplate(hou.ToggleParmTemplate("show_checker", "UV Checker on Parts", default_value=False,
        help="Viewport-only UV grid on the parts, to check stretching, direction and texel density."))
    t.addParmTemplate(hou.SeparatorParmTemplate("s3"))
    t.addParmTemplate(hou.IntParmTemplate("free_cores", "Leave Cores Free", 1, default_value=(4,), min=0, max=64,
        help="The background job uses all other cores (HOUDINI_MAXTHREADS)."))
    t.addParmTemplate(hou.ToggleParmTemplate("low_priority", "Low Priority Job", default_value=True))
    t.addParmTemplate(hou.IntParmTemplate("uv_workers", "Background Workers", 1, default_value=(4,), min=1, max=16,
        help="Parts are laid out by this many background Houdini processes at once (heaviest parts first). "
             "Each needs a licence; if one is refused its parts are done by the main job instead."))
    t.addParmTemplate(hou.MenuParmTemplate("pack_res", "Packing Precision", ("512", "1024", "2048"), ("512 (fastest)", "1024", "2048 (tightest)"),
        default_value=1, help="Raster the packer works on per part. Higher packs a little tighter and takes longer."))
    t.addParmTemplate(hou.IntParmTemplate("job_pid", "Job PID", 1, default_value=(0,), is_hidden=True))
    t.addParmTemplate(hou.StringParmTemplate("job_dir", "Job Folder", 1, is_hidden=True))
    t.addParmTemplate(hou.IntParmTemplate("reload", "Reload", 1, default_value=(0,), is_hidden=True))
    t.addParmTemplate(hou.IntParmTemplate("format_mode", "fm", 1, default_value=(0,), is_hidden=True))
    g.append(t)
    return g

def _uv_network(sub):
    def mk(t, n, inp=None):
        x = sub.createNode(t, n)
        if inp is not None:
            for i, s in enumerate(inp if isinstance(inp, (list, tuple)) else [inp]):
                if s is not None: x.setInput(i, s)
        return x
    inp = sub.indirectInputs()[0]
    pin = mk("null", "IN"); pin.setInput(0, inp)
    sm = mk("object_merge", "SRC_masters")
    sm.parm("objpath1").setExpression("import cad_converter.uvtool as U\nreturn U.conv_path(hou.pwd().parent()) + '/EDGE_clean'",
                                      hou.exprLanguage.Python)
    sp = mk("object_merge", "SRC_points")
    sp.parm("objpath1").setExpression("import cad_converter.uvtool as U\nreturn U.conv_path(hou.pwd().parent()) + '/INSTANCE_points'",
                                      hou.exprLanguage.Python)
    at = mk("python", "ATLAS", sm)
    at.parm("python").set("# part atlases from the generated result (nothing is laid out here)\nimport cad_converter.uvtool as U\nU.cook_atlas(hou.pwd())\n")
    pt = mk("python", "POINTS", sp)
    pt.parm("python").set("import cad_converter.uvtool as U\nU.cook_points(hou.pwd())\n")
    cp = mk("copytopoints::2.0", "PLACE", [at, pt])
    cp.parm("pack").set(1); cp.parm("useidattrib").set(1); cp.parm("idattrib").set("part_idx"); cp.parm("pivot").set("origin")
    cp.parm("targetattribs").set(1); cp.parm("applyto1").set(2); cp.parm("applymethod1").set(0)
    cp.parm("applyattribs1").set(PLACED_ATTRS + " uvx_u0 uvx_v0 uvx_bu uvx_bv uvx_bw uvx_s uvx_rot uvx_on udim texture_set")
    pv = mk("attribwrangle", "PIVOT_set", [cp, pt]); pv.parm("class").set(1)
    pv.parm("snippet").set('vector q = point(1, "pivot", @primnum);\nmatrix3 T = primintrinsic(0, "transform", @primnum);\n'
        'vector old = primintrinsic(0, "pivot", @primnum);\nsetprimintrinsic(0, "pivot", @primnum, q);\n'
        'int pt = primpoint(0, @primnum, 0);\nsetpointattrib(0, "P", pt, point(0, "P", pt) + (q - old) * T);\n')
    up = mk("unpack", "UNPACK", pv); up.parm("transfer_attributes").set("*")
    rv = mk("reverse", "MIRROR_fix", up); rv.parm("group").set("@mirrored==1")
    ux = mk("attribwrangle", "UV_per_copy", rv); ux.parm("class").set(3)
    ux.parm("snippet").set('// unique UVs: part atlas -> this copy\'s place (tile, offset, scale, 90 degree turn)\n'
        'if (chi("../uv_unique") && i@uvx_on) {\n    float lx = v@uv.x - f@uvx_bu, ly = v@uv.y - f@uvx_bv;\n'
        '    if (i@uvx_rot) { float t = lx; lx = ly; ly = f@uvx_bw - t; }\n    int tile = i@udim - 1001;\n'
        '    v@uv = set(f@uvx_u0 + tile % 10 + lx * f@uvx_s, f@uvx_v0 + tile / 10 + ly * f@uvx_s, 0);\n}\n')
    cl = mk("attribdelete", "CLEAN", ux); cl.parm("primdel").set("uvx_*")
    pk = mk("pack", "PACK_copies", cl); pk.parm("packbyname").set(1); pk.parm("nameattribute").set("path"); pk.parm("pivot").set(0)
    pk.parm("transfer_attributes").set(PLACED_ATTRS + " texture_set udim")
    pp = mk("attribwrangle", "PACK_pivot", [pk, pt]); pp.parm("class").set(1)
    pp.parm("snippet").set('int ipt = findattribval(1, "point", "inst_i", i@inst_i);\nif (ipt >= 0) {\n    vector q = point(1, "P", ipt);\n'
        '    setprimintrinsic(0, "pivot", @primnum, q);\n    setpointattrib(0, "P", primpoint(0, @primnum, 0), q);\n}\n')
    pvc = mk("attribdelete", "PACKED_clean", pv); pvc.parm("primdel").set("uvx_*")
    sw = mk("switch", "OUT_select", [pin, pvc, cl, pp])
    sw.parm("input").setExpression("import cad_converter.uvtool as U\nreturn U.output_index(hou.pwd().parent())", hou.exprLanguage.Python)
    # ---- viewport inspection: UV layout drawn flat (one square per texture set or UDIM tile) and a UV checker
    vs = mk("switch", "VIEW_src", [at, cl]); vs.parm("input").setExpression('ch("../uv_unique")')
    vh = mk("blast", "VIEW_heroes", vs); vh.parm("group").set("@uv_hero==0")     # only the parts that were unwrapped
    vsp = mk("splitpoints", "VIEW_split", vh); vsp.parm("useattrib").set(1); vsp.parm("attribname").set("uv"); vsp.parm("promote").set(1)
    vsets = mk("attribwrangle", "VIEW_sets", vsp); vsets.parm("class").set(0)
    vsets.parm("snippet").set('// texture sets / tiles present, in a stable order\n'
        's[]@__sets = uniquevals(0, "prim", "texture_set");\ni[]@__tiles = uniquevals(0, "prim", "udim");\n')
    vflat = mk("attribwrangle", "VIEW_flat", vsets); vflat.parm("class").set(2)
    vflat.parm("snippet").set('// point -> its UV position; texture sets side by side (UDIMs keep their tile position)\n'
        'int pr = pointprims(0, @ptnum)[0];\nstring sets[] = detail(0, "__sets");\nint cols = chi("../uv_view_cols");\n'
        'vector off = 0;\nif (chi("../uv_layout") != 2) {\n    int k = find(sets, prim(0, "texture_set", pr));\n'
        '    off = set((k % cols) * 1.2, -(k / cols) * 1.2, 0);\n}\n'
        'vector t = point(0, "uv", @ptnum);\n@P = (set(t.x, t.y, 0) + off) * ch("../uv_view_size");\nv@N = {0, 0, 1};   // lit evenly from the front\n')
    vnn = mk("attribdelete", "VIEW_noN", vflat); vnn.parm("vtxdel").set("N")   # flat-lit layout
    vcol = mk("attribwrangle", "VIEW_colour", vnn); vcol.parm("class").set(1)
    vcol.parm("snippet").set('// one colour per part (copies of a part share it)\nfloat h = random(i@part_idx * 7.31 + 0.5);\n'
        'v@Cd = hsvtorgb(set(h, 0.45, 0.95));\n')
    vfr = mk("attribwrangle", "VIEW_frames", vcol); vfr.parm("class").set(0)
    vfr.parm("snippet").set('// a frame around every texture-set square / UDIM tile, with its name\n'
        'float S = ch("../uv_view_size"); int cols = chi("../uv_view_cols");\nstring sets[] = detail(0, "__sets"); int tiles[] = detail(0, "__tiles");\n'
        'vector offs[]; string names[];\nif (chi("../uv_layout") != 2) {\n'
        '    for (int k = 0; k < len(sets); k++) { push(offs, set((k % cols) * 1.2, -(k / cols) * 1.2, 0)); push(names, sets[k]); }\n'
        '} else {\n    foreach (int t; tiles) { int u = (t - 1001) % 10, v = (t - 1001) / 10; push(offs, set(u, v, 0)); push(names, itoa(t)); }\n}\n'
        'for (int k = 0; k < len(offs); k++) {\n    int pp[];\n'
        '    vector corners[] = array({0,0,0}, {1,0,0}, {1,1,0}, {0,1,0}, {0,0,0});\n'
        '    foreach (vector c; corners) push(pp, addpoint(0, (offs[k] + c) * S));\n'
        '    int pl = addprim(0, "polyline", pp);\n    setprimattrib(0, "Cd", pl, {1, 1, 1});\n    setprimattrib(0, "texture_set", pl, names[k]);\n'
        '    setprimgroup(0, "uv_frames", pl, 1);\n}\n')
    sc = mk("xform", "SCALE", sw)      # the converter's Scale (its own output is already scaled when passed through)
    sc.parm("scale").setExpression("import cad_converter.uvtool as U\nn = hou.pwd().parent()\nc = U.converter(n)\n"
                                   "return c.evalParm('scale') if (c is not None and U.output_index(n) > 0) else 1.0",
                                   hou.exprLanguage.Python)
    qs = mk("uvquickshade", "VIEW_checker", sc)
    chk = mk("switch", "CHECKER_on", [sc, qs]); chk.parm("input").setExpression('ch("../show_checker") && ch("../show_uv") == 0')
    vsw = mk("switch", "VIEW_on", [chk, vfr])
    vsw.parm("input").setExpression("import cad_converter.uvtool as U\nn = hou.pwd().parent()\n"
                                    "return int(bool(n.evalParm('show_uv')) and U.output_index(n) > 0)", hou.exprLanguage.Python)
    o = mk("output", "output0", vsw)
    o.setDisplayFlag(True); o.setRenderFlag(True)
    sub.layoutChildren()

def build_uv(hda_path=None):
    """Builds otls/cad_uv.hda (CAD UV 1.0)."""
    hda_path = hda_path or os.path.join(rs.root(), "houdini", "otls", "cad_uv.hda").replace("\\", "/")
    ptg = _uv_parms()
    snap = {}
    t = hou.nodeType(hou.sopNodeTypeCategory(), UV_TYPE)
    if t is not None:
        for inst in t.instances():
            snap[inst.path()] = {p.name(): (p.unexpandedString() if p.parmTemplate().type() == hou.parmTemplateType.String else p.eval())
                                 for p in inst.parms() if p.parmTemplate().type() not in (hou.parmTemplateType.Button,)}
    tmp = hou.node("/obj").createNode("geo", "_cad_uv_build")
    try:
        sub = tmp.createNode("subnet", "cad_uv")
        _uv_network(sub)
        hda = sub.createDigitalAsset(name=UV_TYPE, hda_file_name=hda_path, description=UV_LABEL,
                                     min_num_inputs=1, max_num_inputs=1, version="1.0",
                                     ignore_external_references=True)   # object merges point at the chosen converter by expression
        d = hda.type().definition()
        d.setParmTemplateGroup(ptg)
        d.setIcon("SOP_uvlayout")
        try:
            d.addSection("OnCreated", "import cad_converter.uvtool as u\nu.on_created(kwargs['node'])\n")
            d.setExtraFileOption("OnCreated/IsPython", True)
        except Exception:
            pass
        d.updateFromNode(hda)
        d.save(hda_path, hda)
    finally:
        tmp.destroy()
    for path, vals in snap.items():
        n = hou.node(path)
        if n is None: continue
        for k, v in vals.items():
            p = n.parm(k)
            if p is not None and not p.isLocked():
                try: p.set(v)
                except Exception: pass
    return hda_path
