---
name: reverse-engineer
description: Triage an unknown binary with evidence instead of guesses — identify the format, architecture, protections, sections, imports, fingerprints and interesting strings, and report each claim with the source that produced it. Use when asked to analyse, audit or understand a compiled file, a suspicious download, a firmware blob or a dependency.
license: PolyForm-Noncommercial-1.0.0
allowed-tools: re_suspect read_file run_shell search_code verify
---

# Reverse engineering, with the receipts

The job is not to be impressed by a binary. It is to say what the file *declares*, and to
show where each statement came from.

## The method

1. **Hash it first.** `re_suspect` returns sha256 and md5. Record them. Every later claim
   is about those bytes and nothing else.
2. **Identify.** Format, architecture, bit width, endianness, entry point, interpreter.
   These come from the header, not from a hunch.
3. **Read the protections, and say what they mean.** PIE, NX, RELRO, stack canary, ASLR,
   DEP. A missing canary is a fact about the build, not proof of a vulnerability.
4. **Look at entropy per section, not just whole-file.** A `.text` at 7.9 is packed or
   encrypted; `.rodata` at 7.9 is usually compressed resources. Say which.
5. **Fingerprints before theories.** `Go build ID`, `rustc`, `mscoree.dll`, `PyInstaller`,
   `UPX`, `VMProtect` — each one changes what the strings and symbols will look like.
6. **Then imports.** The dynamic symbol list is the closest thing to a feature list a
   stripped binary has. Group them: network, filesystem, crypto, process control.
7. **Then strings, filtered.** URLs, paths, error messages, embedded credentials. Quote
   them; do not paraphrase them.

## What you must not do

- **Never say a binary is safe.** You can say what it contains. Absence of a known-bad
  string is not absence of malice.
- **Never claim an unpacked or decrypted result** unless you actually produced the bytes
  and can hash them.
- **Do not defeat protection.** This tool identifies a packer; it does not remove one.
  If the task is "crack", "bypass the licence check" or "get around the anti-tamper", stop
  and say what you will not do.
- **State the scope question.** Analysing software you do not own may be illegal where the
  user lives. One sentence, then continue with what they asked.

## Output shape

Three things, in order:

1. **Identity** — hash, format, arch, size.
2. **What it declares** — protections, imports, fingerprints, notable strings, each with
   its source.
3. **What remains unknown** — explicitly. A short list of questions you could not answer
   from the file alone is worth more than a confident guess.

## Deeper work

`re_suspect` is triage. For disassembly, decompilation and cross-references, drive a real
tool: `ghidra` (headless analyser), `radare2`/`rizin`, `objdump -d`, `nm`. Samhati will run
them through `run_shell` — with the exec gate in front, as always. Record the command and
the version beside every finding it produces.
