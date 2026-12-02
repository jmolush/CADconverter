"""Format detection by file content (no Open CASCADE needed). Same logic as the converter."""
import os

def sniff(path):
    """'STEP' | 'IGES' | 'STL_BINARY' | 'STL_ASCII' | 'UNKNOWN'"""
    if not path or not os.path.isfile(path):
        return "MISSING"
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

def step_header(path, nbytes=200000):
    """FILE_NAME / FILE_SCHEMA strings from a STEP header (originating system, schema) - cheap preview."""
    out = {}
    try:
        with open(path, "rb") as f:
            t = f.read(nbytes).decode("latin-1", "ignore")
        end = t.find("ENDSEC;")
        hdr = t[:end if end > 0 else len(t)]
        import re
        m = re.search(r"FILE_SCHEMA\s*\(\s*\(\s*'([^']*)'", hdr)
        if m: out["schema"] = m.group(1)
        m = re.search(r"FILE_NAME\s*\((.*?)\)\s*;", hdr, re.S)
        if m:
            parts = re.findall(r"'([^']*)'", m.group(1))
            if len(parts) >= 2: out["created"] = parts[1]
            if len(parts) >= 4: out["system"] = parts[-2] or parts[-1]
    except Exception:
        pass
    return out
