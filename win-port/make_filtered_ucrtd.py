#!/usr/bin/env python3
"""Rebuild ucrtd.lib without the strtold/wcstold dllimport entries.

Same "COFF archive symbol surgery" as docs/PORT-NOTES.md: parse the archive,
drop members by symbol name, and rebuild BOTH linker members with offsets
computed from the final (post-surgery) layout.

Usage: python make_filtered_ucrtd.py <src/ucrtd.lib> <out.lib>
"""
import struct
import sys

DROP_IMPORTS = {b"strtold", b"wcstold"}


def pad_for(body):
    return b"\n" if len(body) & 1 else b""


def import_name(body):
    if len(body) >= 20 and body[0:4] == b"\x00\x00\xff\xff":
        z = body.find(b"\0", 20)
        if z > 0:
            return body[20:z]
    return None


def parse(data):
    assert data[:8] == b"!<arch>\n", "not a COFF archive"
    pos, out = 8, []
    while pos + 60 <= len(data):
        hdr = data[pos:pos + 60]
        if hdr[58:60] != b"`\n":
            raise ValueError("bad header at %d" % pos)
        raw = hdr[0:16].decode("ascii", "replace").strip()
        size = int(hdr[48:58].decode("ascii").strip())
        body = data[pos + 60:pos + 60 + size]
        out.append({"off": pos, "raw": raw, "hdr": hdr, "body": body})
        pos += 60 + size + (size & 1)
    return out


def parse_first(body):
    n = struct.unpack_from(">I", body, 0)[0]
    offs = list(struct.unpack_from(">%dI" % n, body, 4))
    rest, names, p = body[4 + 4 * n:], [], 0
    for _ in range(n):
        z = rest.find(b"\0", p)
        names.append(rest[p:z if z >= 0 else len(rest)])
        p = (z + 1) if z >= 0 else len(rest)
    return offs, names


def build_first(offs, names):
    return (struct.pack(">I", len(offs)) +
            struct.pack(">%dI" % len(offs), *offs) +
            b"".join(x + b"\0" for x in names))


def parse_second(body):
    m = struct.unpack_from("<I", body, 0)[0]
    moffs = list(struct.unpack_from("<%dI" % m, body, 4))
    p = 4 + 4 * m
    n = struct.unpack_from("<I", body, p)[0]
    p += 4
    idx = list(struct.unpack_from("<%dH" % n, body, p))
    p += 2 * n
    rest, names, q = body[p:], [], 0
    for _ in range(n):
        z = rest.find(b"\0", q)
        names.append(rest[q:z if z >= 0 else len(rest)])
        q = (z + 1) if z >= 0 else len(rest)
    return moffs, idx, names


def build_second(moffs, idx, names):
    return (struct.pack("<I", len(moffs)) +
            struct.pack("<%dI" % len(moffs), *moffs) +
            struct.pack("<I", len(names)) +
            struct.pack("<%dH" % len(idx), *idx) +
            b"".join(x + b"\0" for x in names))


def main(argv):
    if len(argv) < 3:
        print(__doc__)
        return 2
    src, dst = argv[1], argv[2]
    entries = parse(open(src, "rb").read())
    print("members:", len(entries))
    off_to_idx = {e["off"]: i for i, e in enumerate(entries)}
    linker = [i for i, e in enumerate(entries) if e["raw"] == "/"]
    first, second = (linker[0] if linker else None), (linker[1] if len(linker) > 1 else None)

    drop = {i for i, e in enumerate(entries) if import_name(e["body"]) in DROP_IMPORTS}
    print("drop:", [(i, entries[i]["off"], import_name(entries[i]["body"])) for i in sorted(drop)])

    # ---- Step 1: decide final symbol tables (as lists of ORIGINAL offsets).
    first_syms = []
    if first is not None:
        offs, names = parse_first(entries[first]["body"])
        first_syms = [(o, n) for o, n in zip(offs, names) if off_to_idx.get(o) not in drop]
        print("first linker: %d -> %d symbols" % (len(offs), len(first_syms)))
    second_moffs, second_idx, second_names = [], [], []
    if second is not None:
        moffs, idx, names = parse_second(entries[second]["body"])
        remap = {}
        for k, o in enumerate(moffs, start=1):
            i = off_to_idx.get(o)
            if i is None or i in drop:
                continue
            second_moffs.append(i)
            remap[k] = len(second_moffs)
        for ix, nm in zip(idx, names):
            if ix in remap:
                second_idx.append(remap[ix])
                second_names.append(nm)
        print("second linker: %d -> %d members, %d -> %d symbols" %
              (len(moffs), len(second_moffs), len(names), len(second_names)))

    # ---- Step 2: placeholder bodies fix their final lengths.
    if first is not None:
        entries[first]["body"] = build_first([0] * len(first_syms), [n for _, n in first_syms])
    if second is not None:
        entries[second]["body"] = build_second([0] * len(second_moffs), second_idx, second_names)

    # ---- Step 3: final offsets, computed once from the final layout.
    newoff, pos = {}, 8
    for i, e in enumerate(entries):
        if i in drop:
            continue
        newoff[i] = pos
        pos += 60 + len(e["body"]) + len(pad_for(e["body"]))
    print("final file length:", pos)

    # ---- Step 4: fill in real offsets (lengths unchanged).
    if first is not None:
        entries[first]["body"] = build_first(
            [newoff[off_to_idx[o]] for o, _ in first_syms], [n for _, n in first_syms])
    if second is not None:
        entries[second]["body"] = build_second(
            [newoff[i] for i in second_moffs], second_idx, second_names)

    # ---- Step 5: emit.
    out = bytearray(b"!<arch>\n")
    for i, e in enumerate(entries):
        if i in drop:
            continue
        assert len(out) == newoff[i], (len(out), newoff[i], i)
        hdr = bytearray(e["hdr"])
        hdr[48:58] = ("%-10d" % len(e["body"])).encode("ascii")
        out += hdr + e["body"] + pad_for(e["body"])
    assert len(out) == pos
    open(dst, "wb").write(out)
    print("written:", dst, len(out))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
