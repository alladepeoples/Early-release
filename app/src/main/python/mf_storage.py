#!/usr/bin/env python3
"""mf_storage.py - detect removable SD cards without listing /storage."""
import os, re

_UUID = re.compile(r'^/storage/([0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}|[0-9A-Za-z-]{8,})$')
_SKIP = {"emulated", "self"}

def _usable(p):
    try:
        os.listdir(p)
        return True
    except OSError:
        return False

def detect_sd_roots():
    """Return list of readable removable-storage roots, newest mount first."""
    found = []
    def add(p):
        p = p.rstrip("/")
        m = _UUID.match(p)
        if m and m.group(1) not in _SKIP and p not in found and _usable(p):
            found.append(p)
    # 1) /proc/mounts and mountinfo
    for f in ("/proc/self/mounts", "/proc/mounts", "/proc/self/mountinfo"):
        try:
            with open(f) as fh:
                for line in fh:
                    for tok in line.split():
                        if tok.startswith("/storage/"):
                            add(tok)
        except OSError:
            pass
    # 2) env vars
    for k in ("SECONDARY_STORAGE", "EXTERNAL_SDCARD_STORAGE"):
        for p in os.environ.get(k, "").split(":"):
            if p:
                add(p)
    # 3) termux-setup-storage symlinks (strip /Android/data/... tail)
    sd = os.path.expanduser("~/storage")
    try:
        for n in os.listdir(sd):
            if n.startswith("external"):
                t = os.path.realpath(os.path.join(sd, n))
                add(t.split("/Android/")[0])
    except OSError:
        pass
    # 4) any /storage/<uuid> already known to exist (direct stat works even if listing is denied)
    last = os.path.expanduser("~/.mf_last_sd")
    try:
        add(open(last).read().strip())
    except OSError:
        pass
    if found:
        try:
            open(last, "w").write(found[0])
        except OSError:
            pass
    return found

def storage_roots():
    """All roots for the folder picker: [(label, path)]."""
    roots = []
    if os.path.isdir("/storage/emulated/0"):
        roots.append(("Internal", "/storage/emulated/0"))
    for i, p in enumerate(detect_sd_roots()):
        roots.append(("SD Card" if i == 0 else "SD Card %d" % (i + 1), p))
    roots.append(("Home", os.path.expanduser("~")))
    return roots

if __name__ == "__main__":
    for label, p in storage_roots():
        print("%-10s %s" % (label, p))
