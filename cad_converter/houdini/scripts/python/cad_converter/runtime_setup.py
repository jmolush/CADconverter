"""CAD Converter: local runtime (first run on a machine).

The converter runs OUTSIDE Houdini in its own Python environment:
    <CAD_CONVERTER_ROOT>/runtime/venv
built from a supported system Python (3.11-3.14). Nothing outside the tool folder is changed.
Every child process gets a clean environment, because Houdini's PYTHONHOME/PYTHONPATH/PATH would
otherwise make the system Python load Houdini's own libraries (seen: _socket DLL load failure).
"""
import os, re, sys, json, time, subprocess

SUPPORTED = ((3, 11), (3, 12), (3, 13), (3, 14))
NO_WINDOW = 0x08000000


def root():
    r = os.environ.get("CAD_CONVERTER_ROOT") or os.path.join(os.environ["HOUDINI_USER_PREF_DIR"], "cad_converter")
    return os.path.normpath(r)

def runtime_dir():   return os.path.join(root(), "runtime")
def venv_dir():      return os.path.join(runtime_dir(), "venv")
def venv_python():   return os.path.join(venv_dir(), "Scripts", "python.exe")
def state_path():    return os.path.join(runtime_dir(), "state.json")
def log_path():      return os.path.join(runtime_dir(), "setup.log")
def requirements():  return os.path.join(root(), "converter", "requirements.txt")


def clean_env():
    """os.environ without Houdini's Python / Houdini variables and without Houdini's folders on PATH."""
    hfs = os.path.normcase(os.path.abspath(os.environ.get("HFS", "") or "C:/__none__"))
    env = {}
    for k, v in os.environ.items():
        ku = k.upper()
        if ku.startswith("PYTHON") or ku.startswith("HOUDINI") or ku in (
                "HFS", "HB", "HH", "HHP", "HT", "HSB", "HD", "HIP", "HIPFILE", "HIPNAME", "JOB", "SESI_LMHOST"):
            continue
        env[k] = v
    keep = []
    for p in env.get("PATH", "").split(os.pathsep):
        if not p:
            continue
        n = os.path.normcase(os.path.abspath(p))
        if n.startswith(hfs) or "side effects software" in n:
            continue
        keep.append(p)
    env["PATH"] = os.pathsep.join(keep)
    return env


def _run(args, timeout=30):
    return subprocess.run(args, capture_output=True, text=True, timeout=timeout, env=clean_env(),
                          stdin=subprocess.DEVNULL, creationflags=NO_WINDOW)


def _probe(exe):
    try:
        r = _run([exe, "-I", "-c", "import sys;print(sys.version_info[0], sys.version_info[1], sys.version_info[2]);print(sys.executable)"], 20)
        a, b, c = r.stdout.split()[:3]
        return (int(a), int(b), int(c)), r.stdout.splitlines()[1].strip()
    except Exception:
        return None, None


def find_pythons():
    """All system Pythons found (py launcher + usual install folders), excluding Houdini's own."""
    paths = []
    try:
        out = _run(["py", "-0p"], 20).stdout
        for line in out.splitlines():
            m = re.search(r"([A-Za-z]:\\.*python\.exe)\s*$", line.strip())
            if m:
                paths.append(m.group(1))
    except Exception:
        pass
    la = os.environ.get("LOCALAPPDATA", "")
    import glob
    for pat in (os.path.join(la, "Python", "pythoncore-3.*", "python.exe"),
                os.path.join(la, "Programs", "Python", "Python3*", "python.exe"),
                r"C:\Program Files\Python3*\python.exe"):
        paths += glob.glob(pat)
    seen, found = set(), []
    hfs = os.path.normcase(os.path.abspath(os.environ.get("HFS", "") or "C:/__none__"))
    for p in paths:
        n = os.path.normcase(os.path.abspath(p))
        if n in seen or n.startswith(hfs):
            continue
        seen.add(n)
        ver, real = _probe(p)
        if ver:
            found.append({"exe": p, "version": "%d.%d.%d" % ver, "supported": ver[:2] in SUPPORTED,
                          "store": "windowsapps" in n})
    return found


def pick_python(found=None):
    """Best supported Python: python.org installs before Microsoft Store, newest first."""
    found = find_pythons() if found is None else found
    ok = [f for f in found if f["supported"]]
    ok.sort(key=lambda f: (not f["store"], tuple(int(x) for x in f["version"].split("."))), reverse=True)
    return ok[0] if ok else None


def read_state():
    try:
        return json.load(open(state_path()))
    except Exception:
        return {}


def status():
    """'ready' | 'installing' | 'failed' | 'not_setup', plus details."""
    st = read_state()
    s = st.get("status")
    if s == "ready" and os.path.exists(venv_python()):
        return "ready", st
    if s == "installing":
        pid = st.get("pid")
        if pid and not _pid_alive(pid):
            return "failed", dict(st, error="setup process ended unexpectedly; see setup.log")
        return "installing", st
    if s == "failed":
        return "failed", st
    return "not_setup", st


def _pid_alive(pid):
    try:
        r = _run(["tasklist", "/FI", "PID eq %d" % int(pid), "/NH"], 10)
        return str(pid) in r.stdout
    except Exception:
        return True


JOB = r"""
import sys, os, json, time, subprocess, venv, traceback
root, req = sys.argv[1], sys.argv[2]
rt = os.path.join(root, "runtime"); vdir = os.path.join(rt, "venv"); sp = os.path.join(rt, "state.json")
def log(m): print(time.strftime("%H:%M:%S"), m, flush=True)
def state(**k):
    s = {}
    try: s = json.load(open(sp))
    except Exception: pass
    s.update(k); json.dump(s, open(sp, "w"), indent=1)
try:
    log("system python " + sys.version.split()[0] + "  " + sys.executable)
    if not os.path.exists(os.path.join(vdir, "Scripts", "python.exe")):
        log("creating venv " + vdir); venv.create(vdir, with_pip=True)
    py = os.path.join(vdir, "Scripts", "python.exe")
    wh = os.path.join(root, "wheels")
    offline = os.path.isdir(wh) and any(f.endswith(".whl") for f in os.listdir(wh))
    if offline:
        log("installing from the bundled wheels (offline): " + wh)
        if subprocess.call([py, "-m", "pip", "install", "--disable-pip-version-check", "--no-index", "--find-links", wh, "-r", req]) != 0:
            log("no bundled wheels for this Python version - installing online instead")
            offline = False
    if not offline:
        log("upgrading pip"); subprocess.check_call([py, "-m", "pip", "install", "--disable-pip-version-check", "--upgrade", "pip"])
        log("installing " + req); subprocess.check_call([py, "-m", "pip", "install", "--disable-pip-version-check", "-r", req])
    out = subprocess.check_output([py, "-c", "import importlib.metadata as m, numpy, OCP; from OCP.STEPCAFControl import STEPCAFControl_Reader; from OCP.IGESCAFControl import IGESCAFControl_Reader; print(m.version('cadquery-ocp-novtk'), numpy.__version__)"], text=True)
    ocp, npv = out.split()
    log("verified: cadquery-ocp-novtk %s, numpy %s, STEP + IGES readers import" % (ocp, npv))
    state(status="ready", finished=time.strftime("%Y-%m-%d %H:%M:%S"), venv_python=py, ocp=ocp, numpy=npv, base_python=sys.executable, base_version=sys.version.split()[0])
except Exception as e:
    log("FAILED: " + repr(e)); traceback.print_exc()
    state(status="failed", error=repr(e), finished=time.strftime("%Y-%m-%d %H:%M:%S"))
"""


def start_setup(python_exe=None):
    """Start the setup in the background (non-blocking). Returns the process id."""
    if python_exe is None:
        pick = pick_python()
        if not pick:
            raise RuntimeError("No supported Python (3.11-3.14) found on this machine.")
        python_exe = pick["exe"]
    os.makedirs(runtime_dir(), exist_ok=True)
    job = os.path.join(runtime_dir(), "_setup_job.py")
    open(job, "w").write(JOB)
    logf = open(log_path(), "w")
    p = subprocess.Popen([python_exe, "-I", job, root(), requirements()], stdin=subprocess.DEVNULL,
                         stdout=logf, stderr=subprocess.STDOUT, env=clean_env(), close_fds=True,
                         creationflags=NO_WINDOW)
    json.dump({"status": "installing", "pid": p.pid, "base_python": python_exe,
               "started": time.strftime("%Y-%m-%d %H:%M:%S")}, open(state_path(), "w"), indent=1)
    return p.pid


def tail_log(n=15):
    try:
        return "".join(open(log_path(), errors="ignore").readlines()[-n:])
    except Exception:
        return ""


INSTALL_HELP = ("CAD Converter needs a Python 3.11 - 3.14 installed on this machine (python.org build "
                "recommended).\n\nInstall it from https://www.python.org/downloads/windows/ "
                "(or run  py install 3.14  in a terminal), then use the CAD Converter shelf tool again.")


def ensure_ready(interactive=True):
    """Artist entry point. Returns True when the runtime is ready. With interactive=True it asks
    before installing and shows progress; with interactive=False it only starts the setup."""
    s, st = status()
    if s == "ready":
        return True
    if s == "installing":
        if interactive:
            _wait_ui()
            return status()[0] == "ready"
        return False
    pick = pick_python()
    if not pick:
        if interactive:
            import hou
            if hou.ui.displayMessage(INSTALL_HELP, buttons=("Open python.org", "Close"), title="CAD Converter setup") == 0:
                import webbrowser; webbrowser.open("https://www.python.org/downloads/windows/")
        return False
    if interactive:
        import hou
        msg = ("First-time setup for CAD Converter on this machine.\n\nIt will create a local Python environment in\n%s\n"
               "using Python %s (%s)\nand download the Open CASCADE libraries (about 60 MB).\n\nContinue?"
               % (venv_dir(), pick["version"], pick["exe"]))
        if s == "failed":
            msg = "The previous setup failed:\n%s\n\n" % st.get("error", "") + msg
        if hou.ui.displayMessage(msg, buttons=("Set up", "Cancel"), title="CAD Converter setup") != 0:
            return False
    start_setup(pick["exe"])
    if interactive:
        _wait_ui()
        return status()[0] == "ready"
    return False


def _wait_ui():
    import hou
    with hou.InterruptableOperation("CAD Converter setup", long_operation_name="Installing CAD Converter runtime",
                                    open_interrupt_dialog=True) as op:
        t0 = time.time()
        while status()[0] == "installing":
            last = tail_log(1).strip()
            op.updateLongProgress(min(0.95, (time.time() - t0) / 180.0), last[-90:])
            time.sleep(0.5)
    s, st = status()
    if s != "ready":
        hou.ui.displayMessage("CAD Converter setup failed:\n%s\n\nLog: %s" % (st.get("error", ""), log_path()),
                              title="CAD Converter setup")
