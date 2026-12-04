#!/usr/bin/env python3
"""Fix for pa_commit_runtime.py defect L1-X3: snapshot mirroring.

The original copies current runtime files into the snapshot but never
removes snapshot files that were deleted from runtime, so removed
modules resurrect on the next enforce restore, and the hash check only
covers manifest files. Fix: mirror the snapshot (delete stale files),
then verify snapshot listing equals manifest listing exactly.
"""
import hashlib
import json
import os
import shutil


def sha(path):
    return hashlib.sha256(open(path, "rb").read()).hexdigest()


def commit(runtime, snap):
    os.makedirs(snap, exist_ok=True)
    files = sorted(f for f in os.listdir(runtime)
                   if f.endswith(".py") or f == "pa_sentinel_params.json")
    keep = set(files)
    removed = []
    for fn in os.listdir(snap):
        if fn not in keep and os.path.isfile(os.path.join(snap, fn)):
            os.remove(os.path.join(snap, fn))
            removed.append(fn)
    for fn in files:
        shutil.copy2(os.path.join(runtime, fn), os.path.join(snap, fn))
    manifest = {fn: sha(os.path.join(runtime, fn)) for fn in files}
    json.dump(manifest, open(os.path.join(runtime, "MANIFEST.json"), "w"),
              indent=1, ensure_ascii=False)
    snap_files = sorted(f for f in os.listdir(snap)
                        if os.path.isfile(os.path.join(snap, f)))
    bad = [fn for fn, h in manifest.items() if sha(os.path.join(snap, fn)) != h]
    extra = [fn for fn in snap_files if fn not in keep]
    return {"files": files, "removed": removed, "bad": bad, "extra": extra}


def _selftest():
    import tempfile
    d = tempfile.mkdtemp()
    rt, sn = os.path.join(d, "runtime"), os.path.join(d, "snap")
    os.makedirs(rt); os.makedirs(sn)
    open(os.path.join(rt, "a.py"), "w").write("x=1\n")
    open(os.path.join(sn, "ghost.py"), "w").write("x=2\n")
    r = commit(rt, sn)
    assert r["removed"] == ["ghost.py"] and not r["bad"] and not r["extra"], r
    assert not os.path.exists(os.path.join(sn, "ghost.py"))
    print("fix_commit_runtime selftest OK")


if __name__ == "__main__":
    _selftest()
