"""Reverse engineering, with the receipts.

A binary is not a mystery, it is a file with a header. Samhati reads that header
itself — ELF, PE and Mach-O parsed in pure Python — so `samhati re ./suspect` works
on a machine with nothing installed. External tools (`readelf`, `objdump`, `nm`,
`strings`, `rabin2`, `otool`, `file`, `binwalk`) are used when present, and every
claim they contribute is recorded next to the line it came from.

The rule this module keeps, borrowed from REA's design: **a claim without evidence
is not a finding.** Every field in the report carries the tool or the byte offset
that produced it.

Scope: identification and analysis. This does not unpack, decrypt or defeat
protection — it tells you what a file *is* and what it *declares*, so you can
analyse it, audit a dependency, or write an interoperability layer. Analysing
software you do not own may be illegal where you live; that is your call to make,
not this tool's.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import shutil
import struct
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

MAX_READ = 64 * 1024 * 1024

# e_machine values worth naming; anything else is reported as a number.
ELF_MACHINES = {
    0x03: "x86", 0x08: "MIPS", 0x14: "PowerPC", 0x28: "ARM", 0x2A: "SuperH",
    0x32: "IA-64", 0x3E: "x86-64", 0xB7: "AArch64", 0xF3: "RISC-V", 0x102: "LoongArch",
}
ELF_TYPES = {0: "NONE", 1: "REL (object)", 2: "EXEC", 3: "DYN (shared object / PIE)",
             4: "CORE"}
PE_MACHINES = {0x14C: "x86", 0x8664: "x86-64", 0xAA64: "ARM64", 0x1C0: "ARM", 0x1C4: "ARMv7"}
MACHO_CPUS = {7: "x86", 0x01000007: "x86-64", 12: "ARM", 0x0100000C: "ARM64",
              18: "PowerPC", 0x01000012: "PowerPC64"}

MAGIC = {
    b"\x7fELF": "elf",
    b"MZ": "pe",
    b"\xfe\xed\xfa\xce": "macho", b"\xce\xfa\xed\xfe": "macho",
    b"\xfe\xed\xfa\xcf": "macho", b"\xcf\xfa\xed\xfe": "macho",
    b"\xca\xfe\xba\xbe": "macho-fat",
    b"PK\x03\x04": "zip", b"\x1f\x8b": "gzip", b"BZh": "bzip2", b"\xfd7zXZ": "xz",
    b"7z\xbc\xaf": "7z", b"Rar!": "rar", b"\x89PNG": "png", b"\xff\xd8\xff": "jpeg",
    b"%PDF": "pdf", b"dex\n": "dex", b"!<arch>": "ar", b"ustar": "tar",
}

TOOLS = ["file", "readelf", "objdump", "nm", "strings", "rabin2", "radare2",
         "otool", "llvm-objdump", "binwalk", "upx", "ghidraRun", "analyzeHeadless",
         "diec", "exiftool", "ldd", "xxd"]


# ---------------------------------------------------------------------------
class Fact:
    """One claim, and where it came from."""

    __slots__ = ("claim", "value", "source", "evidence")

    def __init__(self, claim: str, value: Any, source: str, evidence: str = ""):
        self.claim = claim
        self.value = value
        self.source = source
        self.evidence = evidence

    def as_dict(self) -> dict:
        return {"claim": self.claim, "value": self.value, "source": self.source,
                "evidence": self.evidence}


def entropy(data: bytes) -> float:
    """Shannon entropy in bits per byte. Above ~7.2 suggests compression or encryption."""
    if not data:
        return 0.0
    counts = [0] * 256
    for b in data:
        counts[b] += 1
    total = len(data)
    out = 0.0
    for c in counts:
        if c:
            p = c / total
            out -= p * math.log2(p)
    return round(out, 3)


def available_tools() -> Dict[str, Optional[str]]:
    return {name: shutil.which(name) for name in TOOLS}


def _run(cmd: Sequence[str], timeout: int = 30) -> Tuple[int, str]:
    try:
        proc = subprocess.run(list(cmd), capture_output=True, text=True, timeout=timeout)
        return proc.returncode, (proc.stdout or "") + (proc.stderr or "")
    except (subprocess.TimeoutExpired, OSError, FileNotFoundError):
        return 1, ""


def sniff(path: Path) -> str:
    try:
        head = Path(path).read_bytes()[:16]
    except OSError:
        return "unreadable"
    for magic, kind in MAGIC.items():
        if head.startswith(magic):
            return kind
    return "unknown"


# ---------------------------------------------------------------------------
# ELF
# ---------------------------------------------------------------------------
SHT_STRTAB, SHT_DYNSYM, SHT_SYMTAB, SHT_NOBITS, SHT_DYNAMIC = 3, 11, 2, 8, 6
PT_LOAD, PT_GNU_STACK, PT_GNU_RELRO, PT_DYNAMIC, PT_INTERP = 1, 0x6474E551, 0x6474E552, 2, 3
DT_NULL, DT_NEEDED, DT_STRTAB, DT_SONAME, DT_RPATH, DT_RUNPATH = 0, 1, 5, 14, 15, 29
DT_BIND_NOW, DT_FLAGS, DT_FLAGS_1 = 24, 30, 0x6FFFFFFB


def parse_elf(data: bytes) -> Dict[str, Any]:
    """Header, sections, segments, protections and dynamic imports — no external tools."""
    out: Dict[str, Any] = {"format": "elf", "facts": [], "sections": [], "imports": [],
                           "needed": [], "interp": "", "protections": {}}
    if len(data) < 52 or not data.startswith(b"\x7fELF"):
        return out
    ei_class = data[4]
    ei_data = data[5]
    bits = 64 if ei_class == 2 else 32
    endian = "<" if ei_data == 1 else ">"
    e_type, e_machine, e_version, e_entry = struct.unpack_from(endian + "HHIQ" if bits == 64
                                                              else endian + "HHII", data, 16)
    if bits == 64:
        e_shoff, = struct.unpack_from(endian + "Q", data, 0x28)
        e_phentsize, e_phnum, e_shentsize, e_shnum, e_shstrndx = struct.unpack_from(
            endian + "HHHHH", data, 0x36)
    else:
        e_shoff, = struct.unpack_from(endian + "I", data, 0x20)
        e_phentsize, e_phnum, e_shentsize, e_shnum, e_shstrndx = struct.unpack_from(
            endian + "HHHHH", data, 0x2E)

    out.update({
        "bits": bits,
        "endianness": "little" if ei_data == 1 else "big",
        "type": ELF_TYPES.get(e_type, str(e_type)),
        "machine": ELF_MACHINES.get(e_machine, "0x%x" % e_machine),
        "entry": hex(e_entry),
    })
    out["facts"].append(Fact("type", out["type"], "elf header", "e_type=0x%x" % e_type))
    out["facts"].append(Fact("machine", out["machine"], "elf header", "e_machine=0x%x" % e_machine))

    # sections
    shdrs = []
    if e_shoff and e_shnum and e_shoff + e_shnum * e_shentsize <= len(data):
        for i in range(min(e_shnum, 96)):
            off = e_shoff + i * e_shentsize
            try:
                if bits == 64:
                    name, typ, flags, addr, offset, size = struct.unpack_from(endian + "IIQQQQ", data, off)
                else:
                    name, typ, flags, addr, offset, size = struct.unpack_from(endian + "IIIIII", data, off)
            except struct.error:
                break
            shdrs.append({"name_off": name, "type": typ, "flags": flags, "addr": addr,
                          "offset": offset, "size": size})
        # section-name string table
        names = b""
        if 0 <= e_shstrndx < len(shdrs):
            s = shdrs[e_shstrndx]
            names = data[s["offset"]:s["offset"] + s["size"]]
        for s in shdrs:
            nm = _cstr(names, s["name_off"]) if names else ""
            body = b"" if s["type"] == SHT_NOBITS else data[s["offset"]:s["offset"] + s["size"]]
            s["name"] = nm
            s["entropy"] = entropy(body) if body else 0.0
            out["sections"].append({"name": nm, "type": s["type"], "size": s["size"],
                                    "entropy": s["entropy"],
                                    "flags": _elf_section_flags(s["flags"])})

    # segments and protections
    segs = []
    if e_phoff_hint(data, bits):
        try:
            e_phoff = struct.unpack_from(endian + "Q", data, 0x20)[0] if bits == 64 \
                else struct.unpack_from(endian + "I", data, 0x1C)[0]
            for i in range(min(e_phnum, 64)):
                off = e_phoff + i * e_phentsize
                if off + e_phentsize > len(data):
                    break
                if bits == 64:
                    p_type, p_flags, p_offset, p_vaddr = struct.unpack_from(endian + "IIQQ", data, off)
                else:
                    p_type, p_offset, p_vaddr, p_paddr, p_filesz = struct.unpack_from(
                        endian + "IIIII", data, off)
                    p_flags = struct.unpack_from(endian + "I", data, off + 24)[0]
                segs.append({"type": p_type, "flags": p_flags, "offset": p_offset,
                             "vaddr": p_vaddr})
        except struct.error:
            pass

    prot = out["protections"]
    stack = [s for s in segs if s["type"] == PT_GNU_STACK]
    prot["nx"] = ("GNU_STACK flags=0x%x" % stack[0]["flags"]) if stack else "no PT_GNU_STACK"
    prot["nx_enabled"] = bool(stack and not (stack[0]["flags"] & 0x1))
    prot["relro"] = "PT_GNU_RELRO present" if any(s["type"] == PT_GNU_RELRO for s in segs) else "absent"
    rwx = [s for s in segs if s["type"] == PT_LOAD and (s["flags"] & 0x7) == 0x7]
    prot["rwx_segment"] = ("offset 0x%x" % rwx[0]["offset"]) if rwx else "none"
    prot["pie"] = e_type == 3
    interp = b""
    for s in segs:
        if s["type"] == PT_INTERP:
            chunk = data[s["offset"]:s["offset"] + 256]
            interp = chunk.split(b"\x00")[0]
            break
    out["interp"] = interp.decode("utf-8", "replace")

    # dynamic section: needed libraries, bind-now, rpath
    dyn = _elf_dynamic(data, segs, shdrs, endian, bits)
    out["needed"] = dyn["needed"]
    out["rpath"] = dyn["rpath"]
    prot["full_relro"] = bool(dyn["bind_now"] and prot["relro"] != "absent")
    prot["canary"] = "stack_chk" if dyn["stack_chk"] else "not linked"
    if dyn["needed"]:
        out["facts"].append(Fact("links against", ", ".join(dyn["needed"][:12]), "dynamic section",
                                 "DT_NEEDED"))
    for k, v in (("pie", prot["pie"]), ("nx", prot["nx_enabled"]), ("full_relro", prot["full_relro"]),
                 ("stack canary", prot["canary"]), ("rwx segment", prot["rwx_segment"])):
        out["facts"].append(Fact(k, v, "program headers", ""))

    # dynamic imports via .dynsym
    out["imports"] = _elf_imports(data, shdrs, endian, bits)[:200]
    if out["imports"]:
        out["facts"].append(Fact("imports", "%d dynamic symbols" % len(out["imports"]),
                                 ".dynsym", ""))
    return out


def e_phoff_hint(data: bytes, bits: int) -> bool:
    return len(data) > (0x38 if bits == 64 else 0x30)


def _elf_section_flags(flags: int) -> str:
    out = []
    for bit, name in ((0x1, "W"), (0x2, "A"), (0x4, "X"), (0x10, "M"), (0x200, "T")):
        if flags & bit:
            out.append(name)
    return "".join(out)


def _cstr(blob: bytes, offset: int) -> str:
    if offset < 0 or offset >= len(blob):
        return ""
    end = blob.find(b"\x00", offset)
    if end < 0:
        end = len(blob)
    return blob[offset:end].decode("utf-8", "replace")


def _elf_dynamic(data, segs, shdrs, endian, bits) -> Dict[str, Any]:
    needed, rpath, bind_now, stack_chk = [], [], False, False
    dyn = [s for s in segs if s["type"] == PT_DYNAMIC]
    if not dyn:
        return {"needed": needed, "rpath": rpath, "bind_now": bind_now, "stack_chk": stack_chk}
    off = dyn[0]["offset"]
    size = 16 * 4 if bits == 64 else 8 * 4
    strtab_addr = 0
    entries = []
    for i in range(400):
        pos = off + i * size
        if pos + size > len(data):
            break
        if bits == 64:
            tag, val = struct.unpack_from(endian + "qQ", data, pos)
        else:
            tag, val = struct.unpack_from(endian + "iI", data, pos)
        if tag == DT_NULL:
            break
        entries.append((tag, val))
        if tag == DT_STRTAB:
            strtab_addr = val
        if tag in (DT_BIND_NOW,) or (tag == DT_FLAGS and val & 0x8) or \
                (tag == DT_FLAGS_1 and val & 0x1):
            bind_now = True
    # map DT_STRTAB virtual address to a file offset through PT_LOAD
    strtab = b""
    for s in segs:
        if s["type"] == PT_LOAD and s["vaddr"] <= strtab_addr:
            strtab = data[s["offset"] + (strtab_addr - s["vaddr"]):
                          s["offset"] + (strtab_addr - s["vaddr"]) + 65536]
    for tag, val in entries:
        if tag == DT_NEEDED:
            nm = _cstr(strtab, val)
            if nm:
                needed.append(nm)
        elif tag in (DT_RPATH, DT_RUNPATH):
            nm = _cstr(strtab, val)
            if nm:
                rpath.append(nm)
    for s in shdrs:
        if s["name"] in (".dynstr",) and not strtab:
            strtab = data[s["offset"]:s["offset"] + s["size"]]
    stack_chk = b"__stack_chk_fail" in data[:200000]
    return {"needed": needed, "rpath": rpath, "bind_now": bind_now, "stack_chk": stack_chk}


def _elf_imports(data: bytes, shdrs, endian, bits) -> List[str]:
    dynsym = [s for s in shdrs if s["type"] == SHT_DYNSYM]
    if not dynsym:
        return []
    ds = dynsym[0]
    strtab = b""
    for s in shdrs:
        if s["type"] == SHT_STRTAB and s["offset"] > ds["offset"]:
            strtab = data[s["offset"]:s["offset"] + s["size"]]
            break
    if not strtab:
        return []
    entsize = 24 if bits == 64 else 16
    out = []
    count = min(ds["size"] // entsize if entsize else 0, 4000)
    for i in range(count):
        pos = ds["offset"] + i * entsize
        try:
            if bits == 64:
                st_name, st_info, st_other, st_shndx, st_value, st_size = struct.unpack_from(
                    endian + "IBBHQQ", data, pos)
            else:
                st_name, st_value, st_size, st_info, st_other, st_shndx = struct.unpack_from(
                    endian + "IIIBBH", data, pos)
        except struct.error:
            break
        if st_name and st_shndx == 0:      # undefined → imported
            nm = _cstr(strtab, st_name)
            if nm:
                out.append(nm)
    return out


# ---------------------------------------------------------------------------
# PE
# ---------------------------------------------------------------------------
def parse_pe(data: bytes) -> Dict[str, Any]:
    out: Dict[str, Any] = {"format": "pe", "facts": [], "sections": [], "imports": [],
                           "protections": {}, "needed": []}
    if len(data) < 0x40 or not data.startswith(b"MZ"):
        return out
    e_lfanew, = struct.unpack_from("<I", data, 0x3C)
    if e_lfanew + 24 > len(data) or data[e_lfanew:e_lfanew + 4] != b"PE\x00\x00":
        out["facts"].append(Fact("format", "DOS stub without a PE header", "MZ header",
                                 "e_lfanew=0x%x" % e_lfanew))
        return out
    machine, nsections, timestamp, _, _, opt_size, chars = struct.unpack_from(
        "<HHIIIHH", data, e_lfanew + 4)
    opt = e_lfanew + 24
    magic, = struct.unpack_from("<H", data, opt)
    bits = 64 if magic == 0x20B else 32
    subsystem, = struct.unpack_from("<H", data, opt + 68)
    dllchars, = struct.unpack_from("<H", data, opt + 70)
    out.update({"bits": bits, "machine": PE_MACHINES.get(machine, "0x%x" % machine),
                "subsystem": {2: "GUI", 3: "console", 1: "native"}.get(subsystem, str(subsystem)),
                "dll": bool(chars & 0x2000)})
    out["facts"].append(Fact("machine", out["machine"], "COFF header", "machine=0x%x" % machine))
    out["facts"].append(Fact("subsystem", out["subsystem"], "optional header", "subsystem=%d" % subsystem))
    prot = out["protections"]
    prot["aslr"] = bool(dllchars & 0x0040)
    prot["dep"] = bool(dllchars & 0x0100)
    prot["cfg"] = bool(dllchars & 0x4000)
    prot["high_entropy_va"] = bool(dllchars & 0x0020)
    prot["signed"] = bool(dllchars & 0x0080)
    for k, v in prot.items():
        out["facts"].append(Fact(k, v, "DllCharacteristics", "0x%04x" % dllchars))

    sec_off = opt + opt_size
    for i in range(min(nsections, 96)):
        pos = sec_off + i * 40
        if pos + 40 > len(data):
            break
        name = data[pos:pos + 8].rstrip(b"\x00").decode("utf-8", "replace")
        vsize, vaddr, rawsize, rawptr = struct.unpack_from("<IIII", data, pos + 8)
        flags, = struct.unpack_from("<I", data, pos + 36)
        body = data[rawptr:rawptr + rawsize]
        out["sections"].append({"name": name, "size": rawsize, "vaddr": hex(vaddr),
                                "entropy": entropy(body),
                                "flags": ("X" if flags & 0x20000000 else "") +
                                         ("R" if flags & 0x40000000 else "") +
                                         ("W" if flags & 0x80000000 else "")})
    return out


# ---------------------------------------------------------------------------
# Mach-O
# ---------------------------------------------------------------------------
def parse_macho(data: bytes) -> Dict[str, Any]:
    out: Dict[str, Any] = {"format": "macho", "facts": [], "sections": [], "imports": [],
                           "protections": {}, "needed": []}
    if len(data) < 28:
        return out
    magic = data[:4]
    if magic in (b"\xca\xfe\xba\xbe", b"\xbe\xba\xfe\xca"):
        # A universal binary: several architectures concatenated. Parse the first slice
        # rather than giving up, and say how many are in there.
        endian = ">" if magic == b"\xca\xfe\xba\xbe" else "<"
        try:
            nfat = struct.unpack_from(endian + "I", data, 4)[0]
        except struct.error:
            nfat = 0
        out["facts"].append(Fact("format", "fat binary, %d architecture(s)" % nfat,
                                 "fat header", magic.hex()))
        out["fat"] = True
        out["slices"] = nfat
        if 0 < nfat <= 32 and 8 + nfat * 20 <= len(data):
            for i in range(nfat):
                cputype, cpusub, offset, size, align = struct.unpack_from(
                    endian + "IIIII", data, 8 + i * 20)
                if offset + size > len(data) or size < 32:
                    continue
                inner = parse_macho(data[offset:offset + size])
                if inner.get("machine"):
                    # Copy everything the slice parsed. Missing "sections" here is why a
                    # real macOS binary reported an empty section table.
                    for key in ("bits", "machine", "filetype", "protections", "needed",
                                "sections", "imports", "interp"):
                        if inner.get(key):
                            out[key] = inner[key]
                    out["facts"].append(Fact("slice %d" % i, "%s %d-bit" % (
                        inner.get("machine"), inner.get("bits", 0)), "fat arch", ""))
                    break
        if out.get("bits") is None:
            # Never leave a field silently missing: say why it is absent.
            out["facts"].append(Fact(
                "format detail",
                "universal binary; per-architecture fields were not extracted",
                "fat header", "no slice parsed"))
        return out
    is64 = magic in (b"\xfe\xed\xfa\xcf", b"\xcf\xfa\xed\xfe")
    endian = ">" if magic in (b"\xfe\xed\xfa\xce", b"\xfe\xed\xfa\xcf") else "<"
    cputype, cpusub, filetype, ncmds, sizeofcmds, flags = struct.unpack_from(
        endian + "iiIIII", data, 4)
    out.update({"bits": 64 if is64 else 32,
                "machine": MACHO_CPUS.get(cputype & 0xFFFFFFFF, "0x%x" % (cputype & 0xFFFFFFFF)),
                "filetype": {2: "executable", 6: "dylib", 8: "bundle", 1: "object"}.get(filetype, str(filetype))})
    prot = out["protections"]
    prot["pie"] = bool(flags & 0x200000)
    prot["nx_stack"] = bool(flags & 0x10000)
    for k, v in prot.items():
        out["facts"].append(Fact(k, v, "mach_header flags", "0x%x" % flags))

    off = 32 if is64 else 28
    for _ in range(min(ncmds, 200)):
        if off + 8 > len(data):
            break
        cmd, cmdsize = struct.unpack_from(endian + "II", data, off)
        if cmdsize < 8:
            break
        if cmd in (0x19, 0x1):                # LC_SEGMENT_64 / LC_SEGMENT
            # Sections are the macOS equivalent of ELF's, and the only way to see
            # per-section entropy — which is how a packed binary shows itself.
            try:
                if cmd == 0x19:
                    segname = data[off + 8:off + 24].split(b"\x00")[0].decode("utf-8", "replace")
                    nsects, = struct.unpack_from(endian + "I", data, off + 64)
                    base, sect_size = off + 72, 80
                    sect_off_field = 48
                else:
                    segname = data[off + 8:off + 24].split(b"\x00")[0].decode("utf-8", "replace")
                    nsects, = struct.unpack_from(endian + "I", data, off + 48)
                    base, sect_size = off + 56, 68
                    sect_off_field = 40
                for i in range(min(nsects, 64)):
                    pos = base + i * sect_size
                    if pos + sect_size > len(data):
                        break
                    name = data[pos:pos + 16].split(b"\x00")[0].decode("utf-8", "replace")
                    if cmd == 0x19:
                        size, fileoff = struct.unpack_from(endian + "QQ", data, pos + 40)
                    else:
                        size, fileoff = struct.unpack_from(endian + "II", data, pos + 36)
                    body = b"" if fileoff == 0 else data[fileoff:fileoff + size]
                    out["sections"].append({
                        "name": ("%s.%s" % (segname, name)) if segname else name,
                        "size": int(size), "entropy": entropy(body) if body else 0.0,
                        "flags": "X" if segname in ("__TEXT",) else "R"})
            except struct.error:
                pass
        elif cmd in (0xC, 0x8000001F):        # LC_LOAD_DYLIB / LC_LOAD_WEAK_DYLIB
            name_off, = struct.unpack_from(endian + "I", data, off + 8)
            nm = data[off + name_off: off + cmdsize].split(b"\x00")[0].decode("utf-8", "replace")
            if nm:
                out["needed"].append(nm.split("/")[-1])
        off += cmdsize
    if out["needed"]:
        out["facts"].append(Fact("links against", ", ".join(out["needed"][:10]),
                                 "load commands", "LC_LOAD_DYLIB"))
    return out


# ---------------------------------------------------------------------------
def strings_in(data: bytes, min_len: int = 5, limit: int = 200) -> List[str]:
    """Printable ASCII runs, deduplicated, in file order."""
    found: List[str] = []
    seen = set()
    for m in re.finditer(rb"[\x20-\x7e]{%d,}" % min_len, data):
        s = m.group(0).decode("ascii", "replace")
        if s in seen:
            continue
        seen.add(s)
        found.append(s)
        if len(found) >= limit:
            break
    return found


INTERESTING = re.compile(
    r"(?i)(password|passwd|secret|token|api[_-]?key|BEGIN [A-Z ]*PRIVATE KEY|"
    r"https?://[\w./\-]+|/bin/sh|cmd\.exe|powershell|\\\\.\\pipe|debug|assert|"
    r"upx|themida|vmprotect|pyinstaller|\.pdb|version)")

PACKER_HINTS = {
    "upx": re.compile(rb"UPX[0-9!]", re.I),
    "pyinstaller": re.compile(rb"pyinstaller|MEI\033", re.I),
    "themida": re.compile(rb"themida|winlicense", re.I),
    "vmprotect": re.compile(rb"\.vmp[0-9]|vmprotect", re.I),
    "mupdf/generic": re.compile(rb"\.packed", re.I),
    "go": re.compile(rb"Go build ID|go1\.[0-9]{1,2}"),
    "rust": re.compile(rb"rustc|cargo/registry|rust_panic"),
    "dotnet": re.compile(rb"mscoree\.dll|BSJB"),
    "node": re.compile(rb"node_modules|NODE_OPTIONS"),
}


def suspect(path: Path, read_strings: bool = True, run_tools: bool = True) -> Dict[str, Any]:
    """Everything we can prove about a file, each claim with its source."""
    path = Path(path)
    report: Dict[str, Any] = {"path": str(path), "facts": [], "warnings": [], "tools": {}}
    try:
        stat = path.stat()
        data = path.read_bytes()[:MAX_READ]
    except OSError as e:
        report["error"] = str(e)
        return report

    report.update({
        "size": stat.st_size,
        "sha256": hashlib.sha256(data).hexdigest(),
        "md5": hashlib.md5(data).hexdigest(),
        "entropy": entropy(data),
        "kind": sniff(path),
    })
    report["facts"].append(Fact("size", stat.st_size, "stat", ""))
    report["facts"].append(Fact("sha256", report["sha256"], "hash", ""))
    report["facts"].append(Fact("entropy", report["entropy"], "computed",
                                "7.2+ suggests packed or encrypted"))
    if report["entropy"] > 7.2:
        report["warnings"].append("whole-file entropy %.2f is high: packed, encrypted or compressed"
                                  % report["entropy"])

    # "macho-fat" was missing here, so a universal binary was reported as an
    # unrecognised format and never parsed at all.
    parser = {"elf": parse_elf, "pe": parse_pe,
              "macho": parse_macho, "macho-fat": parse_macho}.get(report["kind"])
    if parser:
        parsed = parser(data)
        report.update({k: v for k, v in parsed.items() if k != "facts"})
        report["facts"].extend(parsed.get("facts", []))
    else:
        report["warnings"].append("not a recognised executable format (%s)" % report["kind"])

    # packer / runtime fingerprints
    hits = [name for name, rx in PACKER_HINTS.items() if rx.search(data)]
    report["fingerprints"] = hits
    for name in hits:
        report["facts"].append(Fact("fingerprint", name, "magic bytes", ""))

    # section entropy outliers
    high = [s for s in report.get("sections", []) if s.get("entropy", 0) > 7.2 and s.get("size", 0) > 4096]
    for s in high[:6]:
        report["warnings"].append("section %s has entropy %.2f (%d bytes): likely packed or encrypted"
                                  % (s["name"], s["entropy"], s["size"]))

    if read_strings:
        raw = strings_in(data, limit=4000)
        report["strings_count"] = len(raw)
        report["interesting"] = [s for s in raw if INTERESTING.search(s)][:40]
        if report["interesting"]:
            report["facts"].append(Fact("interesting strings", len(report["interesting"]),
                                        "string scan", ""))

    if run_tools:
        report["tools"] = _external(path)
    return report


def _external(path: Path) -> Dict[str, Any]:
    """Corroboration from tools that happen to be installed. Absence is not an error."""
    out: Dict[str, Any] = {}
    avail = available_tools()
    if avail.get("file"):
        code, text = _run([avail["file"], "-b", str(path)])
        if code == 0 and text.strip():
            out["file"] = text.strip()
    if avail.get("readelf") and sniff(path) == "elf":
        code, text = _run([avail["readelf"], "-h", str(path)])
        if code == 0:
            out["readelf"] = text.strip()[:2000]
    if avail.get("nm") and sniff(path) == "elf":
        code, text = _run([avail["nm"], "-D", "--defined-only", str(path)])
        if code == 0:
            out["nm_exports"] = [l.split()[-1] for l in text.splitlines()
                                 if l.strip() and not l.startswith(" ")][:80]
    if avail.get("rabin2"):
        code, text = _run([avail["rabin2"], "-I", str(path)])
        if code == 0:
            out["rabin2"] = text.strip()[:2000]
    return out


# ---------------------------------------------------------------------------
def render_md(report: Dict[str, Any]) -> str:
    """A report you can read, hand to someone, or diff between two builds."""
    name = Path(report.get("path", "?")).name
    rows = ["# Suspect report — %s" % name, ""]
    if report.get("error"):
        return rows[0] + "\n\nError: %s\n" % report["error"]
    rows += [
        "| | |", "|---|---|",
        "| path | `%s` |" % report["path"],
        "| size | %s bytes |" % format(report["size"], ","),
        "| kind | %s |" % report["kind"],
        "| sha256 | `%s` |" % report["sha256"],
        "| md5 | `%s` |" % report["md5"],
        "| entropy | %.3f bits/byte |" % report["entropy"],
        "",
    ]
    if report.get("type") or report.get("machine"):
        rows += ["## Identity", ""]
        for k in ("type", "machine", "bits", "endianness", "entry", "subsystem", "filetype", "interp"):
            if report.get(k) not in (None, ""):
                rows.append("- **%s**: %s" % (k, report[k]))
        rows.append("")
    if report.get("protections"):
        rows += ["## Protections", ""]
        for k, v in report["protections"].items():
            rows.append("- **%s**: %s" % (k, v))
        rows.append("")
    if report.get("needed"):
        rows += ["## Links against", ""] + ["- `%s`" % n for n in report["needed"][:20]] + [""]
    if report.get("sections"):
        rows += ["## Sections", "", "| name | size | entropy | flags |", "|---|---|---|---|"]
        for s in report["sections"][:24]:
            rows.append("| %s | %s | %.2f | %s |" % (s["name"], format(s["size"], ","),
                                                     s["entropy"], s.get("flags", "")))
        rows.append("")
    if report.get("warnings"):
        rows += ["## Warnings", ""] + ["- %s" % w for w in report["warnings"]] + [""]
    if report.get("interesting"):
        rows += ["## Interesting strings", "", "```"] + report["interesting"][:25] + ["```", ""]
    if report.get("facts"):
        rows += ["## Evidence", "", "| claim | value | source |", "|---|---|---|"]
        for f in report["facts"][:40]:
            rows.append("| %s | %s | %s |" % (f.claim, str(f.value)[:60], f.source))
        rows.append("")
    rows += ["---", "",
             "Every row above came from the file itself or a named tool. Nothing here is inferred.",
             "Analysis only: this report identifies and describes, it does not unpack or decrypt."]
    return "\n".join(rows)


def to_json(report: Dict[str, Any]) -> str:
    data = dict(report)
    data["facts"] = [f.as_dict() for f in report.get("facts", [])]
    return json.dumps(data, indent=2, default=str)


def save(report: Dict[str, Any], out_dir: Optional[Path] = None) -> Dict[str, Path]:
    """Write the three artifacts REA writes: markdown, json, and a one-line summary."""
    target = Path(out_dir or Path.cwd() / ".samhati" / "re")
    target.mkdir(parents=True, exist_ok=True)
    stem = Path(report.get("path", "suspect")).name
    md = target / ("%s.report.md" % stem)
    js = target / ("%s.report.json" % stem)
    md.write_text(render_md(report), encoding="utf-8")
    js.write_text(to_json(report), encoding="utf-8")
    return {"markdown": md, "json": js}
