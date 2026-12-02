"""CAD Browser: a Python panel listing everything a CAD Converter node imported.
Tree (organised or CAD hierarchy) with counts, triangles, size, duplicates, status; search and filters;
isolate / highlight / frame / skip; CSV export. Reads the organise data (json), never the heavy geometry."""
import os
import numpy as np
import hou
from PySide6 import QtWidgets, QtCore, QtGui

TYPE = "territory::cad_converter::1.0"
_PENDING = {"node": None}
COLS = ["Name", "Category", "Kind", "Count", "Triangles", "Size (mm)", "Duplicate of", "Status", "Flags"]


class _Item(QtWidgets.QTreeWidgetItem):
    """Tree row that sorts Count / Triangles / Size as numbers and names case-insensitively."""
    def __lt__(self, other):
        c = self.treeWidget().sortColumn() if self.treeWidget() else 0
        a, b = self.text(c), other.text(c)
        if c in (3, 4, 5):
            try:
                return float(a or -1) < float(b or -1)
            except ValueError:
                pass
        return a.lower() < b.lower()

def cad_nodes():
    out = []
    for n in hou.node("/").allSubChildren():
        try:
            if n.type().name() == TYPE:
                out.append(n)
        except Exception:
            pass
    return out

def build_rows(node, use_cad):
    """-> (root dict tree, stats). Tree node: {name, path, children{}, insts[], tris, lo, hi}"""
    from . import loader
    d = loader.organised(node)
    m = loader._manifest(node.evalParm("cache_dir"))
    pm = {p["uid"]: p for p in m["parts"]}
    root = {"name": "", "path": "", "children": {}, "insts": [], "tris": 0, "n": 0,
            "lo": np.full(3, 1e30), "hi": np.full(3, -1e30)}
    skips = set(loader._split_list(node.evalParm("skip_paths")))
    vis = loader.visibility(node, d)
    for r in d["instances"]:
        path = r["cad_path"] if use_cad else r["group_path"]
        info = d["parts"][r["master"]]
        segs = [s for s in path.split("/") if s]
        cur = root
        acc = ""
        for s in segs:
            acc += "/" + s
            cur["n"] += 1; cur["tris"] += info["n_tris"]
            cur["lo"] = np.minimum(cur["lo"], r["wlo"]); cur["hi"] = np.maximum(cur["hi"], r["whi"])
            cur = cur["children"].setdefault(s, {"name": s, "path": acc, "children": {}, "insts": [], "tris": 0, "n": 0,
                                                 "lo": np.full(3, 1e30), "hi": np.full(3, -1e30)})
        cur["n"] += 1; cur["tris"] += info["n_tris"]
        cur["lo"] = np.minimum(cur["lo"], r["wlo"]); cur["hi"] = np.maximum(cur["hi"], r["whi"])
        cur["insts"].append({"r": r, "info": info, "status": pm.get(r["uid"], {}).get("status", ""),
                             "dup": "" if r["uid"] == r["master"] else pm.get(r["master"], {}).get("name", ""),
                             "skipped": any(path == s or path.startswith(s.rstrip("/") + "/") for s in skips),
                             "vis": vis.get(r["i"], -1.0), "flags": _flags(r, info, vis)})
    return root, d["stats"]


def _flags(r, info, vis):
    f = []
    if info.get("rot_axis"): f.append("axis")
    if r["origin_at_zero"]: f.append("origin0")
    if r.get("mirrored"): f.append("mirrored")
    if not info.get("closed", True): f.append("open")
    elif info.get("thin"): f.append("thin %.1fmm" % info.get("thickness", 0))
    v = vis.get(r["i"])
    if v is not None:
        f.append("hidden" if v <= 0 else "visible %d%%" % round(v * 100))
    return " ".join(f)


class CadBrowser(QtWidgets.QWidget):
    def __init__(self, node=None):
        super().__init__()
        self.node = node or _PENDING.get("node")
        self._items = {}
        lay = QtWidgets.QVBoxLayout(self)
        top = QtWidgets.QHBoxLayout()
        self.cb_node = QtWidgets.QComboBox(); self.cb_node.setMinimumWidth(260)
        self.cb_view = QtWidgets.QComboBox(); self.cb_view.addItems(["Organised hierarchy", "CAD hierarchy"])
        self.cb_filter = QtWidgets.QComboBox()
        self.cb_filter.addItems(["All", "Failed", "Duplicates", "Mirrored", "Rotation axis", "At world origin",
                                 "Thin sheets", "Open surfaces", "Hidden (analysed)", "Skipped"])
        self.search = QtWidgets.QLineEdit(); self.search.setPlaceholderText("search names / paths...")
        btn_ref = QtWidgets.QPushButton("Refresh")
        for w in (QtWidgets.QLabel("Node"), self.cb_node, self.cb_view, self.cb_filter, self.search, btn_ref):
            top.addWidget(w)
        lay.addLayout(top)
        self.summary = QtWidgets.QLabel("-"); self.summary.setWordWrap(True)
        lay.addWidget(self.summary)
        self.tree = QtWidgets.QTreeWidget(); self.tree.setColumnCount(len(COLS)); self.tree.setHeaderLabels(COLS)
        self.tree.setSelectionMode(QtWidgets.QAbstractItemView.ExtendedSelection)
        self.tree.setSortingEnabled(True); self.tree.header().setSectionResizeMode(0, QtWidgets.QHeaderView.Interactive)
        self.tree.sortByColumn(0, QtCore.Qt.AscendingOrder)
        for col, wpx in enumerate((340, 130, 70, 60, 90, 80, 200, 60, 160)):
            self.tree.setColumnWidth(col, wpx)
        self.tree.setColumnWidth(0, 420)
        lay.addWidget(self.tree, 1)
        bot = QtWidgets.QHBoxLayout()
        self.btns = {}
        for key, label in (("isolate", "Isolate"), ("clear_iso", "Show All"), ("highlight", "Highlight"),
                           ("clear_hl", "Clear Highlight"), ("frame", "Frame"), ("skip", "Skip"), ("unskip", "Unskip All"),
                           ("rule", "Pivot Rule..."), ("hero", "UV Hero"), ("csv", "Export CSV")):
            b = QtWidgets.QPushButton(label); bot.addWidget(b); self.btns[key] = b
        lay.addLayout(bot)
        btn_ref.clicked.connect(self.refresh_nodes)
        self.cb_node.currentIndexChanged.connect(self.rebuild)
        self.cb_view.currentIndexChanged.connect(self.rebuild)
        self.cb_filter.currentIndexChanged.connect(self.rebuild)
        self.search.returnPressed.connect(self.rebuild)
        self.tree.itemDoubleClicked.connect(lambda *a: self.do_frame())
        self.btns["isolate"].clicked.connect(self.do_isolate)
        self.btns["clear_iso"].clicked.connect(lambda: self._set("path_filter", ""))
        self.btns["highlight"].clicked.connect(self.do_highlight)
        self.btns["clear_hl"].clicked.connect(lambda: self._set("highlight_paths", ""))
        self.btns["frame"].clicked.connect(self.do_frame)
        self.btns["skip"].clicked.connect(self.do_skip)
        self.btns["unskip"].clicked.connect(lambda: (self._set("skip_paths", ""), self.rebuild()))
        self.btns["csv"].clicked.connect(self.do_csv)
        self.btns["rule"].clicked.connect(self.do_rule)
        self.btns["hero"].clicked.connect(self.do_hero)
        self.btns["hero"].setToolTip("Add the selected groups / parts to the Hero Parts of every CAD UV node using this converter")
        self.btns["rule"].setToolTip("Add a Pivot Rule for the selected groups (set the mode on the node's Output tab)")
        self.refresh_nodes()

    # -- data
    def refresh_nodes(self):
        cur = self.node.path() if self.node else (self.cb_node.currentText() or "")
        self.cb_node.blockSignals(True); self.cb_node.clear()
        for n in cad_nodes():
            self.cb_node.addItem(n.path())
        i = self.cb_node.findText(cur)
        if i >= 0: self.cb_node.setCurrentIndex(i)
        self.cb_node.blockSignals(False)
        self.rebuild()

    def current(self):
        p = self.cb_node.currentText()
        return hou.node(p) if p else None

    def rebuild(self):
        self.tree.clear(); self._items = {}
        node = self.current()
        if node is None:
            self.summary.setText("No CAD Converter nodes in this scene."); return
        try:
            root, st = build_rows(node, self.cb_view.currentIndex() == 1)
        except Exception as e:
            self.summary.setText("Nothing loaded yet: %s" % e); return
        self.summary.setText(
            "%s   |   %d placed bodies, %d converted parts, %d duplicates -> %d loaded, %.2f M tris placed   |   %s" % (
                os.path.basename(node.evalParm("file")), st["instances"], st["parts_converted"], st["duplicates_found"],
                st["parts_loaded"], st["tris_placed"] / 1e6,
                "  ".join("%s %d" % kv for kv in sorted(st["categories"].items(), key=lambda kv: -kv[1]))))
        flt = self.cb_filter.currentText(); q = self.search.text().strip().lower()
        def inst_ok(x):
            r, info = x["r"], x["info"]
            if flt == "Failed" and x["status"] == "ok": return False
            if flt == "Duplicates" and not x["dup"]: return False
            if flt == "Rotation axis" and not info.get("rot_axis"): return False
            if flt == "At world origin" and not r["origin_at_zero"]: return False
            if flt == "Skipped" and not x["skipped"]: return False
            if flt == "Mirrored" and not r.get("mirrored"): return False
            if flt == "Thin sheets" and not (info.get("thin") and info.get("closed", True)): return False
            if flt == "Open surfaces" and info.get("closed", True): return False
            if flt == "Hidden (analysed)" and not (0 <= x["vis"] <= 0.0): return False
            if q and q not in r["group_path"].lower() and q not in r["cad_path"].lower(): return False
            return True
        def keep(t):
            return any(inst_ok(x) for x in t["insts"]) or any(keep(c) for c in t["children"].values())
        self.tree.setSortingEnabled(False)
        def add(parent, t):
            if not keep(t):
                return
            leaf = not t["children"] and len(t["insts"]) == 1
            x = t["insts"][0] if leaf else None
            size = float(np.linalg.norm(t["hi"] - t["lo"])) if t["n"] else 0.0
            cols = [t["name"],
                    x["r"].get("category", "") if x else "",
                    x["info"]["kind"] if x else "group",
                    "" if leaf else str(t["n"]),
                    "%d" % t["tris"], "%.1f" % size,
                    x["dup"] if x else "",
                    ("skipped" if x["skipped"] else x["status"]) if x else "",
                    x["flags"] if x else ""]
            it = _Item(parent, cols)
            it.setData(0, QtCore.Qt.UserRole, t["path"])
            it.setData(1, QtCore.Qt.UserRole, [float(v) for v in t["lo"]] + [float(v) for v in t["hi"]])
            for c in (3, 4, 5):
                it.setTextAlignment(c, QtCore.Qt.AlignRight)
            if x and x["skipped"]:
                for c in range(len(COLS)): it.setForeground(c, QtGui.QBrush(QtGui.QColor(120, 120, 120)))
            if x and x["status"] not in ("ok", ""):
                it.setForeground(7, QtGui.QBrush(QtGui.QColor(230, 80, 60)))
            for c in sorted(t["children"].values(), key=lambda c: c["name"]):
                add(it, c)
        for c in sorted(root["children"].values(), key=lambda c: c["name"]):
            add(self.tree, c)
        self.tree.setSortingEnabled(True)
        self.tree.expandToDepth(1 if not q and flt == "All" else 6)

    # -- actions
    def _selected_paths(self):
        return [it.data(0, QtCore.Qt.UserRole) for it in self.tree.selectedItems()]

    def _set(self, parm, value):
        n = self.current()
        if n is not None:
            n.parm(parm).set(value)

    def do_isolate(self):
        ps = self._selected_paths()
        if ps:
            self._set("path_filter", "|".join(p + "*" for p in ps))

    def do_highlight(self):
        ps = self._selected_paths()
        self._set("highlight_paths", "|".join(ps))

    def do_skip(self):
        n = self.current(); ps = self._selected_paths()
        if n is None or not ps: return
        from . import loader
        cur = loader._split_list(n.evalParm("skip_paths"))
        n.parm("skip_paths").set("|".join(sorted(set(cur + ps))))
        self.rebuild()

    def do_frame(self):
        items = self.tree.selectedItems()
        if not items: return
        bb = np.array([it.data(1, QtCore.Qt.UserRole) for it in items], float)
        lo, hi = bb[:, :3].min(0), bb[:, 3:].max(0)
        n = self.current()
        s = n.evalParm("scale") if n else 1.0
        sv = hou.ui.paneTabOfType(hou.paneTabType.SceneViewer)
        if sv:
            sv.curViewport().frameBoundingBox(hou.BoundingBox(*(list(lo * s) + list(hi * s))))

    def do_rule(self):
        """New Pivot Rule matching the selected groups (Bounding-box centre to start with)."""
        n = self.current(); ps = self._selected_paths()
        if n is None or not ps: return
        k = n.evalParm("pivot_rules") + 1
        n.parm("pivot_rules").set(k)
        n.parm("pr_match%d" % k).set("|".join(ps))
        n.parm("pr_mode%d" % k).set(1)
        n.setCurrent(True, clear_all_selected=True)
        try:
            hou.ui.setStatusMessage("Pivot rule %d added for %d group(s) - choose its pivot on the Output tab" % (k, len(ps)))
        except Exception:
            pass

    def do_hero(self):
        """Selected groups / parts -> Hero Parts of the CAD UV node(s) that read this converter (one is made if none)."""
        n = self.current(); ps = self._selected_paths()
        if n is None or not ps: return
        from . import uvtool
        uvs = [u for u in n.parent().children() if u.type().name() == "territory::cad_uv::1.0" and uvtool.converter(u) == n]
        if not uvs:
            u = n.parent().createNode("territory::cad_uv::1.0", "cad_uv1"); u.setInput(0, n); u.parm("converter").set(n.path())
            u.setPosition(n.position() + hou.Vector2(0, -1.5)); uvs = [u]
        for u in uvs:
            uvtool.add_heroes(u, ps)
        try:
            hou.ui.setStatusMessage("%d group(s) added as UV heroes on %s" % (len(ps), ", ".join(u.path() for u in uvs)))
        except Exception:
            pass

    def do_csv(self):
        n = self.current()
        if n is None: return
        from . import ui
        p = ui.export_csv(n)
        QtWidgets.QMessageBox.information(self, "CAD Browser", "Report written:\n%s" % p)


def open_panel(node=None):
    """Open the CAD Browser in a floating window (optionally on a given node)."""
    _PENDING["node"] = node
    desk = hou.ui.curDesktop()
    pane = desk.createFloatingPaneTab(hou.paneTabType.PythonPanel, size=(1200, 750))
    iface = hou.pypanel.interfaceByName("cad_browser")
    if iface is None:  # panel file added after this session started
        f = os.path.join(os.environ.get("CAD_CONVERTER_ROOT", ""), "houdini", "python_panels", "cad_browser.pypanel")
        if os.path.isfile(f):
            hou.pypanel.installFile(f)
            iface = hou.pypanel.interfaceByName("cad_browser")
    if iface is not None:
        pane.setActiveInterface(iface)
    try:
        pane.showToolbar(False)
    except Exception:
        pass
    return pane
