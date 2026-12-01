#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""T5L/T5F vp.h 结构体 VP 偏移计算（独立实现，与 struoffset.exe 同规则）。

规则（Keil C51）:
  u8/char=1 字节, u16/int/short=2 字节, u32/long/float=4 字节
  结构体成员紧致排列、无填充；数组 = 元素尺寸 * 元素数
  VP 字地址 = base + 字节偏移 >> 1

用法:
  python vp_offsets.py map      <vp.h> [-s 结构体名] [-b 基址] [-o 输出]
  python vp_offsets.py annotate <vp.h> [-s 结构体名] [-b 基址] [-o 输出]
  python vp_offsets.py verify   <vp.h> <标注文件>  [-s 结构体名] [-b 基址]
"""

import argparse
import re
import sys

SIZES = {
    "u8": 1, "char": 1,
    "u16": 2, "int": 2, "short": 2,
    "u32": 4, "long": 4, "float": 4,
}


def read_text(path):
    raw = open(path, "rb").read()
    for enc in ("utf-8-sig", "gb18030"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def mask_comments(src):
    """把 // 与 /* */ 注释替换为等长空格（保留换行与位置，解析后仍可定位回原文）。"""
    src = re.sub(r"/\*.*?\*/", lambda m: " " * len(m.group()), src, flags=re.S)
    src = re.sub(r"//[^\n]*", lambda m: " " * len(m.group()), src)
    return src


def find_struct(src, name):
    """返回 (body_text, open_brace, close_brace, stmt_end)。body_text 不含外层花括号。"""
    m = re.search(r"typedef\s+struct\b", src)
    if not m:
        raise SystemExit("error: typedef struct not found")
    open_brace = src.find("{", m.start())
    if open_brace < 0:
        raise SystemExit("error: struct body not found")
    depth = 0
    for i in range(open_brace, len(src)):
        if src[i] == "{":
            depth += 1
        elif src[i] == "}":
            depth -= 1
            if depth == 0:
                tail = src[i + 1:i + 80]
                mm = re.match(r"\s*%s\s*;" % re.escape(name), tail)
                if not mm:
                    raise SystemExit("error: struct '%s' not found after body" % name)
                return src[open_brace + 1:i], open_brace, i, i + 1 + mm.end()
    raise SystemExit("error: unbalanced braces")


def split_members(text):
    """text 为去掉外层花括号的体；返回 [(member_text, (start, semi_pos))]。
    semi_pos 是顶层分号的下标。"""
    out = []
    depth = 0
    cur_start = 0
    for i, ch in enumerate(text):
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
        elif ch == ";" and depth == 0:
            out.append((text[cur_start:i].strip(), (cur_start, i)))
            cur_start = i + 1
    return out


def parse_member(text):
    if text.startswith("struct"):
        bs = text.index("{") + 1
        be = text.rindex("}")
        decl = text[be + 1:].strip()
        dm = re.match(r"(\w+)\s*(?:\[(\d+)\])?", decl)
        if not dm:
            raise SystemExit("error: unparsed struct member: %r" % text)
        inner = [parse_member(t) for t, _ in split_members(text[bs:be]) if t]
        size = sum(x["size"] for x in inner)
        return {"kind": "struct", "name": dm.group(1),
                "count": int(dm.group(2)) if dm.group(2) else 1,
                "inner": inner, "size": size}
    mm = re.match(r"(u8|u16|u32|char|int|short|long|float)\s+(\w+)\s*(?:\[(\d+)\])?", text)
    if not mm:
        raise SystemExit("error: unparsed member: %r" % text)
    count = int(mm.group(3)) if mm.group(3) else 1
    return {"kind": "scalar", "type": mm.group(1), "name": mm.group(2),
            "count": count, "size": SIZES[mm.group(1)] * count}


def build_layout(src, name):
    body, open_brace, brace_end, stmt_end = find_struct(src, name)
    byte_off = 0
    layout = []
    for text, (cs, ce) in split_members(body):
        if not text:
            continue
        m = parse_member(text)
        m["byte_off"] = byte_off
        m["span"] = (cs, ce)
        if m["kind"] == "struct":
            off = 0
            for im in m["inner"]:
                im["byte_off"] = byte_off + off
                off += im["size"]
        # 标量成员的 size 已含数组元素数；只有结构体数组需要再乘元素数
        byte_off += m["size"] * (m["count"] if m["kind"] == "struct" else 1)
        layout.append(m)
    return layout, byte_off, open_brace, brace_end, stmt_end


def word(base, byte_off):
    return "0x%04X" % (base + (byte_off >> 1))


def cmd_map(src, name, base):
    layout, total, *_ = build_layout(src, name)
    lines = ["# %s 结构体成员 VP 偏移（base=0x%X）" % (name, base)]
    for m in layout:
        if m["kind"] == "struct":
            lines.append("%s %s[%d]" % (word(base, m["byte_off"]), m["name"], m["count"]))
            for im in m["inner"]:
                cnt = "[%d]" % im["count"] if im["count"] > 1 else ""
                lines.append("%s %s.%s%s" % (word(base, im["byte_off"]), m["name"],
                                             im["name"], cnt))
        else:
            cnt = "[%d]" % m["count"] if m["count"] > 1 else ""
            lines.append("%s %s%s" % (word(base, m["byte_off"]), m["name"], cnt))
    lines.append("# 总大小: %d 字节（0x%X 字）" % (total, total // 2))
    return "\n".join(lines) + "\n"


def cmd_annotate(src, name, base):
    masked = mask_comments(src)
    layout, total, open_brace, brace_end, stmt_end = build_layout(masked, name)
    body_start = open_brace + 1  # 结构体体起点（外层 '{' 之后）
    edits = []  # (pos, text, kind) kind: insert|replace
    for m in layout:
        s0, s1 = m["span"]
        s0 += body_start
        s1 += body_start
        if m["kind"] == "scalar":
            edits.append((s1 + 1, " // %s" % word(base, m["byte_off"]), "insert"))
        else:
            ibs = masked.find("{", s0) + 1
            ibe = masked.rfind("}", s0, s1)
            inner_text = masked[ibs:ibe]
            for im, (_, (istart, isemi)) in zip(m["inner"], split_members(inner_text)):
                edits.append((ibs + isemi + 1, " // %s" % word(base, im["byte_off"]), "insert"))
            size_words = (m["size"] * m["count"]) // 2
            edits.append((s1, " // size=0x%X; // %s" % (size_words,
                                                         word(base, m["byte_off"])), "replace"))
    edits.append((stmt_end - 1, " // size=0x%X;" % (total // 2), "replace"))
    out = src
    for pos, text, kind in sorted(edits, key=lambda x: -x[0]):
        if kind == "insert":
            out = out[:pos] + text + out[pos:]
        else:
            out = out[:pos] + text + out[pos + 1:]
    return out


def cmd_verify(src, name, base, annotated):
    layout, total, *_ = build_layout(mask_comments(src), name)
    expected = {}
    for m in layout:
        expected[m["name"]] = base + (m["byte_off"] >> 1)
        if m["kind"] == "struct":
            for im in m["inner"]:
                expected[im["name"]] = base + (im["byte_off"] >> 1)
    got = {}
    for line in annotated.splitlines():
        mm = re.match(r"\s*(?:u8|u16|u32|char|int|short|long|float)\s+(\w+)"
                      r"\s*(?:\[[^\]]*\])?\s*;\s*//\s*0x([0-9A-Fa-f]{4})", line)
        if mm:
            got[mm.group(1)] = int(mm.group(2), 16)
            continue
        mm = re.match(r"\s*\}\s*(\w+)\s*(?:\[[^\]]*\])?\s*//\s*size=0x[0-9A-Fa-f]+\s*;"
                      r"\s*//\s*0x([0-9A-Fa-f]{4})", line)
        if mm:
            got[mm.group(1)] = int(mm.group(2), 16)
    errs = 0
    for nm, addr in sorted(expected.items()):
        if nm not in got:
            print("MISSING %s (expected 0x%04X)" % (nm, addr))
            errs += 1
        elif got[nm] != addr:
            print("MISMATCH %s: file=0x%04X calc=0x%04X" % (nm, got[nm], addr))
            errs += 1
    m = re.search(r"\}\s*%s\s*//\s*size=0x([0-9A-Fa-f]+)" % re.escape(name), annotated)
    if m:
        size_words = int(m.group(1), 16)
        if size_words != total // 2:
            print("SIZE MISMATCH: file=0x%X calc=0x%X" % (size_words, total // 2))
            errs += 1
    print("members=%d, mismatches=%d, total=0x%X words (%d bytes)"
          % (len(expected), errs, total // 2, total))
    return 1 if errs else 0


def main():
    ap = argparse.ArgumentParser(description="T5L/T5F vp.h 结构体 VP 偏移计算")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for c in ("map", "annotate"):
        p = sub.add_parser(c)
        p.add_argument("vp_h")
        p.add_argument("-s", "--struct", default="userRPara")
        p.add_argument("-b", "--base", default="0x1000")
        p.add_argument("-o", "--out")
    p = sub.add_parser("verify")
    p.add_argument("vp_h")
    p.add_argument("annotated")
    p.add_argument("-s", "--struct", default="userRPara")
    p.add_argument("-b", "--base", default="0x1000")
    args = ap.parse_args()

    base = int(args.base, 0)
    src = read_text(args.vp_h)
    if args.cmd == "verify":
        annotated = read_text(args.annotated)
        sys.exit(cmd_verify(src, args.struct, base, annotated))
    text = cmd_map(mask_comments(src), args.struct, base) if args.cmd == "map" \
        else cmd_annotate(src, args.struct, base)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(text)
        print("written: %s" % args.out)
    else:
        sys.stdout.write(text)


if __name__ == "__main__":
    main()
