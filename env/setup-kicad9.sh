#!/bin/bash
# Cloud container setup for the KiCad board repos (Ubuntu 24.04, run as root):
# KiCad 9.0.9 (kicad-cli + pcbnew + symbol/footprint libs) from the official KiCad PPA,
# KiCad's global library tables, rsvg-convert for the renders, and the repos' submodules.
# Needs network access to ppa.launchpadcontent.net and keyserver.ubuntu.com.
set -e
export DEBIAN_FRONTEND=noninteractive
KEY=/usr/share/keyrings/kicad-ppa.gpg
curl -fsSL "https://keyserver.ubuntu.com/pks/lookup?op=get&search=0xFDA854F61C4D0D9572BB95E5245D5502FAD7A805" | gpg --dearmor --yes -o "$KEY"
echo "deb [signed-by=$KEY] https://ppa.launchpadcontent.net/kicad/kicad-9.0-releases/ubuntu noble main" > /etc/apt/sources.list.d/kicad-9.list
apt-get update -qq
V=$(apt-cache madison kicad | awk '{print $3}' | grep '^9\.0\.9' | head -1 || true)
if [ -n "$V" ]; then
  apt-get install -y -qq --no-install-recommends "kicad=$V" kicad-symbols kicad-footprints librsvg2-bin
else
  echo "WARNING: KiCad 9.0.9 no longer in the PPA, installing newest 9.0.x" >&2
  apt-get install -y -qq --no-install-recommends kicad kicad-symbols kicad-footprints librsvg2-bin
fi
# without the global tables, kicad-cli DRC reports every footprint as "library not configured"
mkdir -p ~/.config/kicad/9.0
for t in fp-lib-table sym-lib-table; do
  [ -f ~/.config/kicad/9.0/$t ] || cp /usr/share/kicad/template/$t ~/.config/kicad/9.0/
done
# board repos pull the shared tools in as a submodule (tools/agent-tools)
for d in */; do
  [ -f "${d}.gitmodules" ] && git -C "$d" submodule update --init --recursive || true
done
kicad-cli version
