#!/usr/bin/env python3
"""fw_guard.py -- panda firmware guard.

Problem it solves: the panda firmware is a build artifact committed in the repo
(panda/board/obj/*.bin.signed). Those committed binaries are built by a foreign
CI, not by this device, so they never match the local source. Any OTA update
overwrites panda/board/obj with them, and pandad then flashes a firmware that
lacks our safety changes -- silently.

V3 decision ladder (this is the whole point of v3):

    tier 1  fp == marker                         -> restore snapshot      (~1 s)
    tier 2  snapshot/safety_fp == fp             -> restore snapshot      (~1 s)
                                                    and heal the marker
    tier 3  anything else                        -> rebuild with scons    (~2 min)

Tier 2 is what v2 was missing: it covers "the marker got lost / the commit moved
but opendbc/safety content did not change", where the snapshot on disk is still
exactly the firmware that this safety source compiles to.

Design rules:
  * never block openpilot startup -- every failure path returns 0
  * the judge is a CONTENT fingerprint of opendbc/safety (git index blob
    hashes), never a commit id: this checkout is a shallow (depth 1) clone, so
    `git log -1 -- <path>` always returns HEAD and would force a rebuild on
    every unrelated commit
  * the snapshot carries its own `snapshot/safety_fp`, so it can prove which
    safety source it was built from even if the state marker is lost
  * written in Python on purpose: shell files created through the web editor
    pick up CRLF and fail to parse (hit on 2026-12-07)

Usage:
  python3 fw_guard.py            auto (called from launch_chffrplus.sh at boot)
  python3 fw_guard.py --status   print state only, change nothing
  python3 fw_guard.py --rebuild  force a rebuild and refresh the snapshot
  python3 fw_guard.py --adopt    trust the current panda/board/obj: make it the
                                 snapshot and mark it built from the current
                                 safety (use after a verified manual scons)
"""
import hashlib
import os
import shutil
import subprocess
import sys
import time

REPO = os.environ.get("FW_GUARD_REPO") or "/data/openpilot"
STATE = "/data/ref/fw_guard"
SNAP = os.path.join(STATE, "snapshot")
LOG = os.path.join(STATE, "guard.log")
BUILD_LOG = os.path.join(STATE, "build.log")
MARK = os.path.join(STATE, "safety_fp")
SNAP_MARK = os.path.join(SNAP, "safety_fp")
FAIL = os.path.join(STATE, "BUILD_FAILED")
SAFETY_PATH = "opendbc_repo/opendbc/safety"
OBJ = os.path.join(REPO, "panda", "board", "obj")

# Marker files are metadata. They live next to the snapshot so the snapshot can
# describe itself, but they must never be copied into panda/board/obj.
MARKER_NAMES = ("safety_fp", ".safety_fp", ".safety_sha", ".fw_guard_sha")

MODES = ("auto", "--status", "--rebuild", "--adopt")


def ensure_path():
    """scons lives in the AGNOS venv; boot runs from a non-login shell."""
    extra = "/usr/local/venv/bin"
    if extra not in os.environ.get("PATH", "").split(os.pathsep):
        os.environ["PATH"] = extra + os.pathsep + os.environ.get("PATH", "")


def log(msg):
    try:
        with open(LOG, "a") as f:
            f.write("%s %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg))
    except OSError:
        pass


def rotate_log():
    try:
        with open(LOG) as f:
            lines = f.readlines()
        if len(lines) > 400:
            with open(LOG, "w") as f:
                f.writelines(lines[-400:])
    except OSError:
        pass


def git(*args):
    try:
        r = subprocess.run(["git", "-C", REPO] + list(args),
                           capture_output=True, text=True, timeout=30)
        return r.stdout.strip() if r.returncode == 0 else None
    except Exception:
        return None


def read(path):
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return None


def write(path, text):
    try:
        d = os.path.dirname(path)
        if d:
            os.makedirs(d, exist_ok=True)
        with open(path, "w") as f:
            f.write(text + "\n")
        return True
    except OSError as e:
        log("WARN write %s: %s" % (path, e))
        return False


def safety_fingerprint():
    """Stable id of what opendbc/safety contains right now.

    Uses git index blob hashes, which are complete in a shallow clone. Changing
    file contents (or adding/removing files) changes the result; merely moving
    HEAD forward does not.
    """
    out = git("ls-files", "-s", SAFETY_PATH)
    if not out:
        return None
    return hashlib.sha1(out.encode()).hexdigest()[:12]


def snapshot_ok():
    return os.path.isdir(SNAP) and bool(os.listdir(SNAP))


def snapshot_fingerprint():
    return read(SNAP_MARK)


def restore():
    """Copy the snapshot back over panda/board/obj (markers excluded)."""
    os.makedirs(OBJ, exist_ok=True)
    n = 0
    for name in os.listdir(SNAP):
        if name in MARKER_NAMES:
            continue
        src = os.path.join(SNAP, name)
        dst = os.path.join(OBJ, name)
        try:
            if os.path.isdir(src):
                shutil.copytree(src, dst, dirs_exist_ok=True)
            else:
                shutil.copy2(src, dst)
            n += 1
        except OSError as e:
            log("WARN copy %s: %s" % (name, e))
    for name in MARKER_NAMES:
        stale = os.path.join(OBJ, name)
        if os.path.exists(stale):
            try:
                os.remove(stale)
            except OSError:
                pass
    return n


def snapshot_from_obj(fp):
    """Make the current panda/board/obj the snapshot and mark it with fp."""
    if os.path.isdir(SNAP):
        shutil.rmtree(SNAP)
    shutil.copytree(OBJ, SNAP)
    write(SNAP_MARK, fp)
    write(MARK, fp)


def rebuild(fp):
    scons = shutil.which("scons") or "/usr/local/venv/bin/scons"
    if not os.path.exists(scons):
        log("FAIL scons not found at %s" % scons)
        return False
    log("scons start (%s)" % scons)
    try:
        r = subprocess.run([scons, "-u", "-j4"],
                           cwd=os.path.join(REPO, "panda"),
                           capture_output=True, text=True)
    except Exception as e:
        log("FAIL scons exception: %s" % e)
        return False
    try:
        with open(BUILD_LOG, "w") as f:
            f.write(r.stdout or "")
            f.write(r.stderr or "")
    except OSError:
        pass
    if r.returncode != 0:
        log("FAIL scons rc=%d -- keeping old firmware, startup continues" % r.returncode)
        write(FAIL, time.strftime("%Y-%m-%d %H:%M:%S"))
        return False
    try:
        snapshot_from_obj(fp)
    except OSError as e:
        log("FAIL snapshot: %s" % e)
        return False
    if os.path.exists(FAIL):
        try:
            os.remove(FAIL)
        except OSError:
            pass
    log("OK rebuild done, obj/version=%s fp=%s"
        % (read(os.path.join(OBJ, "version")) or "?", fp))
    return True


def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else "auto"
    if mode not in MODES:
        print("usage: fw_guard.py [--status|--rebuild|--adopt]")
        print("modes: %s" % ", ".join(MODES))
        return 0

    os.makedirs(STATE, exist_ok=True)
    ensure_path()
    rotate_log()

    fp = safety_fingerprint()
    head8 = git("rev-parse", "--short=8", "HEAD") or "?"
    objver = read(os.path.join(OBJ, "version")) or "(missing)"
    mark = read(MARK) or "none"
    snapfp = snapshot_fingerprint() or "none"
    have_snap = snapshot_ok()

    if mode == "--status":
        print("HEAD(8)       = %s  (shallow clone: commit ids are not the judge)" % head8)
        print("safety(fp)    = %s" % (fp or "(unknown)"))
        print("safety(built) = %s" % mark)
        print("obj/version   = %s" % objver)
        if have_snap:
            print("snapshot      = present (self-reports fp=%s)" % snapfp)
        else:
            print("snapshot      = absent")
        if os.path.exists(FAIL):
            print("build_failed  = %s" % (read(FAIL) or "?"))
        dirty = git("status", "--porcelain", SAFETY_PATH)
        if dirty:
            print("warn          = opendbc/safety has uncommitted changes")
        if fp and fp == mark and have_snap:
            print("==> OK: firmware matches current opendbc/safety (tier 1)")
        elif fp and have_snap and snapfp == fp:
            print("==> OK: snapshot self-identifies as fp=%s (tier 2, marker heals on boot)" % fp)
        elif fp and fp == mark and not have_snap:
            print("==> STALE: marker matches but snapshot is missing -- rebuild needed")
        else:
            print("==> STALE: rebuild needed")
        return 0

    if mode == "--adopt":
        if not os.path.isfile(os.path.join(OBJ, "version")):
            log("FAIL adopt: no obj/version under %s" % OBJ)
            print("FAIL: %s/version not found" % OBJ)
            return 0
        if not fp:
            log("FAIL adopt: cannot fingerprint %s" % SAFETY_PATH)
            print("FAIL: cannot fingerprint %s" % SAFETY_PATH)
            return 0
        try:
            snapshot_from_obj(fp)
        except OSError as e:
            log("FAIL adopt snapshot: %s" % e)
            print("FAIL: %s" % e)
            return 0
        log("ADOPT ok, obj/version=%s fp=%s" % (objver, fp))
        print("ADOPT ok: snapshot refreshed from current obj/version=%s, fp=%s" % (objver, fp))
        return 0

    # ---- auto / --rebuild ----
    if not fp:
        log("SKIP cannot fingerprint %s (git missing or not a repo)" % SAFETY_PATH)
        return 0

    if git("status", "--porcelain", SAFETY_PATH):
        log("WARN opendbc/safety has uncommitted changes")

    if mode == "auto":
        # tier 1: marker agrees and we hold a snapshot
        if fp == mark and have_snap:
            n = restore()
            if snapfp != fp:
                write(SNAP_MARK, fp)
            log("BOOT tier1 match fp=%s -> obj restored from snapshot (%d entries)" % (fp, n))
            return 0
        # tier 2: marker lost or stale, but the snapshot can prove it was
        # built from exactly this safety content -> restore instead of rebuild
        if have_snap and snapfp == fp:
            n = restore()
            write(MARK, fp)
            log("BOOT tier2 snapshot self-reports fp=%s -> obj restored (%d entries), marker healed"
                % (fp, n))
            return 0
        log("BOOT tier3 stale (fp=%s built=%s snapshot_fp=%s) -> rebuilding"
            % (fp, mark, snapfp))
    else:
        log("MANUAL rebuild (fp=%s built=%s snapshot_fp=%s)" % (fp, mark, snapfp))

    rebuild(fp)
    return 0


if __name__ == "__main__":
    sys.exit(main())