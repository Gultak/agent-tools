# agent-tools — Agent Instructions

Shared KiCad 9, DRC, rendering, and BOM tooling used as a git submodule (`tools/agent-tools`) by `Gultak/parkside-charger` and `Gultak/homelab-power-supply`. See `README.md` for full API and layout options.

## Environment & Python
- Always invoke **`/usr/bin/python3`** (system Python) for any script touching `pcbnew` — pyenv or virtualenv Pythons do not have `pcbnew`.
- Run `bash env/setup-kicad9.sh` on Ubuntu 24.04 cloud sandboxes to install KiCad 9 (`kicad-cli`, `pcbnew`, symbol/footprint libs), `rsvg-convert`, `openscad`, `xvfb`, `zip`, and system Python deps (`numpy`, `PIL`, `openpyxl`).

## Verification & Submodule Workflow
- Never break existing board outputs unintentionally. After refactoring `kicadgen/` or `pcbtools/`, rebuild the affected board(s) and verify with:
  ```bash
  /usr/bin/python3 pcbtools/boardsig.py <old.kicad_pcb> <new.kicad_pcb>
  ```
- Changes here are committed and pushed in `Gultak/agent-tools` first, then each board repo bumps its submodule (`git -C tools/agent-tools pull origin main && git add tools/agent-tools`).
- Never expose the owner's personal email address in external requests.
