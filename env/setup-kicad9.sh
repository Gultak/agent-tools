#!/bin/bash
# Cloud container setup for the KiCad board repos (Ubuntu 24.04, works as root or non-root with sudo):
# KiCad 9.0.9 (kicad-cli + pcbnew + symbol/footprint libs) from the official KiCad PPA,
# KiCad's global library tables, rsvg-convert + Python deps (numpy, Pillow, openpyxl) + zip + OpenSCAD,
# and git submodules (tools/agent-tools).
# Needs network access to ppa.launchpadcontent.net and keyserver.ubuntu.com.
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive

SUDO=""
if [ "$(id -u)" -ne 0 ]; then
  SUDO="sudo"
fi

# Only hit the KiCad PPA + apt when KiCad 9 or required packages are missing.
NEED_APT=0
if ! command -v kicad-cli >/dev/null 2>&1 || ! kicad-cli version 2>/dev/null | grep -q '^9\.'; then
  NEED_APT=1
fi
for bin in rsvg-convert zip openscad xvfb-run; do
  command -v "$bin" >/dev/null 2>&1 || NEED_APT=1
done
if ! /usr/bin/python3 -c "import pcbnew, numpy, PIL, openpyxl" >/dev/null 2>&1; then
  NEED_APT=1
fi

if [ "$NEED_APT" -eq 1 ]; then
  KEY=/usr/share/keyrings/kicad-ppa.gpg
  if [ ! -f /etc/apt/sources.list.d/kicad9.list ] || [ ! -f "$KEY" ]; then
    curl -fsSL "https://keyserver.ubuntu.com/pks/lookup?op=get&search=0xFDA854F61C4D0D9572BB95E5245D5502FAD7A805" \
      | gpg --dearmor --yes | $SUDO tee "$KEY" >/dev/null
    echo "deb [signed-by=$KEY] https://ppa.launchpadcontent.net/kicad/kicad-9.0-releases/ubuntu noble main" \
      | $SUDO tee /etc/apt/sources.list.d/kicad9.list >/dev/null
  fi
  $SUDO apt-get update -qq
  EXTRA_PKGS=(librsvg2-bin python3-numpy python3-pil python3-openpyxl zip openscad xvfb)
  V=$(apt-cache madison kicad | awk '{print $3}' | grep '^9\.0\.9' | head -1 || true)
  if [ -n "$V" ]; then
    $SUDO apt-get install -y -qq --no-install-recommends "kicad=$V" kicad-symbols kicad-footprints "${EXTRA_PKGS[@]}"
  else
    echo "WARNING: KiCad 9.0.9 no longer in the PPA, installing newest 9.0.x" >&2
    $SUDO apt-get install -y -qq --no-install-recommends kicad kicad-symbols kicad-footprints "${EXTRA_PKGS[@]}"
  fi
fi

# Without the global tables, kicad-cli DRC reports every footprint as "library not configured".
mkdir -p "$HOME/.config/kicad/9.0"
for t in fp-lib-table sym-lib-table; do
  [ -f "$HOME/.config/kicad/9.0/$t" ] || cp "/usr/share/kicad/template/$t" "$HOME/.config/kicad/9.0/"
done

# Board repos pull the shared tools in as a submodule (tools/agent-tools).
if [ -f .gitmodules ]; then
  git submodule update --init --recursive || true
fi
for d in */; do
  [ -f "${d}.gitmodules" ] && git -C "$d" submodule update --init --recursive || true
done

kicad-cli version

