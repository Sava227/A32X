#!/bin/sh
# Converts an installed FlyByWire A32NX (MSFS) package into <X-Plane 12>/Aircraft/A32X-XP12.
#   sh build.sh <flybywire-aircraft-a320-neo> [<X-Plane 12 folder>]
# Run with X-Plane closed. Needs about 1.5 GB of free disk space.
set -eu
here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
pkg=${1:?usage: sh build.sh <flybywire-aircraft-a320-neo> [<X-Plane 12 folder>]}
xp=${2:-"$HOME/Library/Application Support/Steam/steamapps/common/X-Plane 12"}
air="$xp/Aircraft/A32X-XP12"
export PYTHONDONTWRITEBYTECODE=1
mkdir -p "$air"

echo "== models, textures, cockpit"
python3 "$here/tools/convert/convert.py" "$pkg" "$air"

echo "== flight model"
if [ -f "$xp/Aircraft/A380X-XP12 Latest/A380X-XP12.acf" ]; then
    python3 "$here/tools/acf/build_acf.py" --xplane "$xp"
else
    # the generator starts from the A380X port's ACF; without it, use the committed result
    cp -R "$here/output/A32X-XP12/a320neo"* "$here/output/A32X-XP12/airfoils" \
          "$here/output/A32X-XP12/ATTRIBUTION-flight-model.md" "$air/"
fi

echo "== displays"
python3 "$here/native/displays/build.py" --package "$pkg" --aircraft "$air" \
    ${XPLM_SDK:+--sdk "$XPLM_SDK"}

echo "== systems"
python3 "$here/native/systems/import_fbw.py" "$pkg" "$air"
sh "$here/native/systems/build.sh" "$air"

cp "$here/ATTRIBUTION.md" "$here/LICENSE" "$air/"
python3 "$here/tools/convert/validate_obj.py" "$air"
echo "done: $air"
