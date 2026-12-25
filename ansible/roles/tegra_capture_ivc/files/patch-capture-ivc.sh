#!/bin/bash
# Build capture-ivc.ko with the patch and install it in place of the module of the BSP.
#
# Usage: patch-capture-ivc.sh <public_sources.tbz2> <path of the installed capture-ivc.ko>
#
# The Makefile and the patch are read from the directory of this script. The unpatched module is
# kept there as capture-ivc.<kernel>.stock.ko. Nothing is installed unless the new module has the
# same interface to the kernel and to the other modules as the unpatched one.
#
# Reverting: copy capture-ivc.<kernel>.stock.ko over the installed module and reboot.
set -euo pipefail

sources=$1
module=$2
dir=$(cd "$(dirname "$0")" && pwd)
patch_file=$dir/capture-ivc-wait-chan-id.patch
# .../lib/modules/<kernel>/updates/...
kernel=${module#*/lib/modules/}
kernel=${kernel%%/*}
stock=$dir/capture-ivc.$kernel.stock.ko
stamp=$dir/patched.$kernel.sha256
oot_symvers=/usr/src/nvidia/nvidia-oot/Module.symvers

die() {
    echo "ERROR: $*" >&2
    exit 1
}

sha256() {
    sha256sum "$1" | cut -d ' ' -f 1
}

# CRCs of the symbols that a module exports, from a Module.symvers file
exported_crcs() {
    awk -F '\t' '$3 ~ /(^|\/)capture-ivc$/ { print $1, $2 }' "$1" | sort
}

imported_crcs() {
    modprobe --dump-modversions "$1" | awk '{ print $1, $2 }' | sort
}

for path in "/lib/modules/$kernel/build" /usr/src/nvidia/conftest/nvidia/conftest.h "$oot_symvers"; do
    [ -e "$path" ] || die "$path is missing. Kernel and NVIDIA module headers are required."
done

build=$(mktemp -d)
trap 'rm -rf "$build"' EXIT

# When the installed module is the result of an earlier run, the stock module is already saved.
if [ ! -e "$stamp" ] || [ "$(cut -d ' ' -f 1 "$stamp")" != "$(sha256 "$module")" ]; then
    install -m 0644 "$module" "$stock"
fi

echo "Extracting the sources"
tar -xjOf "$sources" Linux_for_Tegra/source/kernel_oot_modules_src.tbz2 |
    tar -xj -C "$build" --strip-components=5 \
        nvidia-oot/drivers/platform/tegra/rtcpu/capture-ivc.c \
        nvidia-oot/drivers/platform/tegra/rtcpu/capture-ivc-priv.h
patch -d "$build" -p5 --fuzz=0 <"$patch_file"
cp "$dir/Makefile" "$build/"

echo "Building for $kernel"
make -C "/lib/modules/$kernel/build" M="$build" modules
new=$build/capture-ivc.ko

echo "Comparing with the unpatched module"
for field in name vermagic depends; do
    [ "$(modinfo -F "$field" "$stock")" = "$(modinfo -F "$field" "$new")" ] ||
        die "modinfo $field differs from the unpatched module"
done
exported_crcs "$oot_symvers" >"$build/exported.stock"
exported_crcs "$build/Module.symvers" >"$build/exported.new"
[ -s "$build/exported.stock" ] || die "no symbols of capture-ivc in $oot_symvers"
diff "$build/exported.stock" "$build/exported.new" || die "exported symbols differ"
imported_crcs "$stock" >"$build/imported.stock"
imported_crcs "$new" >"$build/imported.new"
[ -s "$build/imported.stock" ] || die "no symbol versions in $stock"
removed=$(comm -23 "$build/imported.stock" "$build/imported.new")
[ -z "$removed" ] || die "imported symbols differ: $removed"
added=$(comm -13 "$build/imported.stock" "$build/imported.new" | cut -d ' ' -f 2 | sort | xargs)
[ "$added" = "down_timeout up" ] || die "unexpected new imported symbols: $added"

# Replace the module with a rename, so that a power loss does not leave a partial file.
install -m 0644 "$new" "$module.new"
sync "$module.new"
mv "$module.new" "$module"
echo "$(sha256 "$module") $(sha256 "$patch_file")" >"$stamp"
sync
echo "Installed $module"
