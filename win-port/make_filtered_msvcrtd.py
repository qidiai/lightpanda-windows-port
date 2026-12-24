#!/usr/bin/env python3
"""Rebuild MSVC's msvcrtd.lib without the TLS/CFG startup members that
clash with zig's mingw CRT (same surgery as win-port/filtered-libs/msvcrt.lib).

Usage: python make_filtered_msvcrtd.py <src.msvcrtd.lib> <out.lib> <extract_dir>
"""
import os
import subprocess
import sys

LIB_EXE = r"C:\Program Files (x86)\Microsoft Visual Studio\2022\BuildTools\VC\Tools\MSVC\14.44.35207\bin\Hostx64\x64\lib.exe"

# Members whose symbol definitions duplicate zig's crt2.o / libmingw32 CFG
# support. Names are matched on the basename of the archive member.
DROP = {
    # guard_support.obj defines __guard_check_icall_fptr /
    # __guard_dispatch_icall_fptr, which libmingw32.lib also defines.
    # Keep every other member: _load_config_used needs the XFG guard
    # symbols, and the debug CRT needs _free_dbg / __imp_* slots.
    "guard_support.obj",
}


def parse_archive(data):
    assert data[:8] == b"!<arch>\n", "not a COFF archive"
    pos = 8
    members = []
    longnames = b""
    while pos + 60 <= len(data):
        hdr = data[pos:pos + 60]
        if hdr[58:60] != b"`\n":
            raise ValueError("bad member header at %d" % pos)
        raw_name = hdr[0:16].decode("ascii", "replace").strip()
        size = int(hdr[48:58].decode("ascii").strip())
        body = data[pos + 60:pos + 60 + size]
        pos += 60 + size + (size & 1)
        if raw_name == "//":
            longnames = body
            members.append((raw_name, None, body))
            continue
        if raw_name.startswith("/") and raw_name[1:].isdigit():
            off = int(raw_name[1:])
            end = longnames.find(b"\0", off)
            if end < 0:
                end = longnames.find(b"/\n", off)
            name = longnames[off:end if end >= 0 else len(longnames)].decode("utf-8", "replace").rstrip("/")
        elif raw_name in ("/", "/<ECSYMBOLS>/"):
            name = raw_name
        else:
            name = raw_name.rstrip("/")
        members.append((name, raw_name, body))
    return members


def main(argv):
    if len(argv) < 4:
        print(__doc__)
        return 2
    src, out, exdir = argv[1], argv[2], argv[3]
    os.makedirs(exdir, exist_ok=True)
    data = open(src, "rb").read()
    members = parse_archive(data)
    print("total members:", len(members))

    kept, dropped = [], []
    for name, raw_name, body in members:
        if name in ("/", "//", "/<ECSYMBOLS>/"):
            continue
        base = name.replace("\\", "/").rsplit("/", 1)[-1]
        if base in DROP:
            dropped.append(base)
            continue
        idx = len(kept)
        p = os.path.join(exdir, "m%05d.obj" % idx)
        with open(p, "wb") as f:
            f.write(body)
        kept.append(p)
    print("kept:", len(kept), "dropped:", sorted(dropped))

    rsp = os.path.join(exdir, "objs.rsp")
    with open(rsp, "w", encoding="ascii") as f:
        for p in kept:
            f.write('"%s"\n' % p.replace("\\", "/"))
    r = subprocess.run([LIB_EXE, "/NOLOGO", "/OUT:" + out, "@" + rsp],
                       capture_output=True, text=True)
    print(r.stdout[-2000:])
    print(r.stderr[-2000:])
    print("lib.exe exit:", r.returncode)
    if r.returncode == 0:
        print("written:", out, os.path.getsize(out))
    return r.returncode


if __name__ == "__main__":
    sys.exit(main(sys.argv))
