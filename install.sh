#!/bin/sh
# Installs Lunoriy SSD for the current user, no root needed. --remove takes it away again; the measured results stay.
set -eu
cd "$(dirname "$0")"
id=io.github.lunoriy.SSD
data="${XDG_DATA_HOME:-$HOME/.local/share}"; app="$data/lunoriy-ssd/app"; bin="$HOME/.local/bin/lunoriy-ssd"; desktop="$data/applications/$id.desktop"; icon="$data/icons/hicolor/scalable/apps/$id.svg"
glass="$data/icons/GlasIcons/scalable/apps/$id.svg"
if [ "${1:-}" = "--remove" ]; then rm -rf "${app:?}"; rm -f "$bin" "$desktop" "$icon" "$glass"; echo "Removed."; exit 0; fi
python3 -c 'import cairo, gi; gi.require_version("Adw","1"); from gi.repository import Adw' && command -v cc busctl >/dev/null && busctl --system list --activatable 2>/dev/null | grep -q org.freedesktop.UDisks2 ||
  { echo "Missing packages: sudo pacman -S python-gobject python-cairo libadwaita udisks2 gcc"; exit 1; }
mkdir -p "$app" "$(dirname "$bin")" "$(dirname "$desktop")" "$(dirname "$icon")"
cc -O2 -Wall -pthread -o lunoriyssd/bench lunoriyssd/bench.c
rm -rf "${app:?}/lunoriyssd"; cp -r lunoriyssd "$app/"; rm -rf "$app/lunoriyssd/__pycache__"; python3 -m compileall -q "$app/lunoriyssd"
cp lunoriyssd/icon.svg "$icon"; [ -d "$(dirname "$glass")" ] && cp lunoriyssd/icon.svg "$glass"
printf '#!/bin/sh\nPYTHONPATH="%s" exec python3 -P -m lunoriyssd "$@"\n' "$app" > "$bin"; chmod +x "$bin"
cat > "$desktop" <<END
[Desktop Entry]
Type=Application
Name=Lunoriy SSD
GenericName=Drive health
Comment=Health, speed and care for your Samsung SSDs
Exec=$bin
Icon=$id
Categories=System;
Keywords=SSD;NVMe;Samsung;Magician;Benchmark;TRIM;SMART;
StartupNotify=true
END
update-desktop-database "$data/applications" 2>/dev/null || true
for t in hicolor GlasIcons; do gtk-update-icon-cache -qtf "$data/icons/$t" 2>/dev/null || true; done
echo "Done. Start it from the app menu or with: lunoriy-ssd"
