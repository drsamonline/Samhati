---
name: design-system
description: Rebuild a user interface from a reference without guessing at its design — capture the original, extract its palette, type and shape into DESIGN.md, build against those tokens, then score the rebuild against the original with fidelity. Use when asked to clone, match, migrate or modernise a UI, or when a project needs a design system file agents can read.
license: PolyForm-Noncommercial-1.0.0
allowed-tools: clone_site fidelity read_file write_file edit_file run_shell verify
---

# Inspect, extract, build, compare

The loop is craft-anything's, made deterministic: look at the target, take its measurements,
build your own, then check your own against the original and fix what drifted.

## The loop

**1. Capture.**

```
clone_site url="https://example.com" out="reference/"
```

Writes a self-contained `index.html` (CSS and JS inlined), `DESIGN.md`, and `capture.json`.

**2. Read DESIGN.md before writing a single line of CSS.** It holds the palette, the type
scale, the radii, the shadows, the spacing steps and the CSS variables the original already
defines. A new component that invents `#3b82f6` when the palette says `#0f62fe` is a bug.

**3. Build.** Prefer the tokens that exist. Do not add a colour, a size or a radius without
a reason you can state in one sentence.

**4. Compare.**

```
fidelity url="https://example.com" against="site/"
```

Nine signals, each scored separately: title, headings, visible text, palette, type, images,
links, controls, structure. The total is a weighted score; the **weakest three** are what you
fix next.

**5. Report the score, not an opinion.** "Fidelity 91%, weakest: palette (60%) and type
(50%)" is a finding. "Looks the same now" is not.

## What the score does not measure

There is no renderer here. Pixels, layout, spacing rhythm, responsive breakpoints, hover
states, animation and interaction are **not** measured. A 100% score means the text, the
palette and the structure match — not that the page looks identical.

When visual accuracy matters, say so and escalate: a screenshot diff needs a real browser
(Playwright, Puppeteer) and that is a different tool.

## The line you do not cross

Cloning a page to study it, migrate your own site, or learn a pattern is normal engineering.
Republishing someone else's design, copy or assets as your own is a copyright and
terms-of-service problem, and it is the user's decision to make — not something to do
silently because the tool made it easy. If the request is "copy this competitor's site and
ship it", say plainly what the risk is, then help with the part that is legitimate:
understanding the pattern and building your own.
