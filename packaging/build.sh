#!/usr/bin/env bash
# Run as a regular user. This builds artifacts only, with no installation or upload.
set -euo pipefail
umask 022
cd "$(dirname "$0")/.."
version=0.1.0
revision=1
name=vpn-connect
out="$PWD/dist"
case ${1:-} in
    deb|arch) target=$1 ;;
    *) echo "Usage: $0 deb|arch" >&2; exit 2 ;;
esac
mkdir -p "$out"
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
src="$work/$name-$version"
mkdir -p "$src"/{packaging,tests}
install -m644 vpn.py README.md "$src/"
install -m644 tests/test_vpn.py "$src/tests/"
install -m644 packaging/{install.sh,vpn-connect.desktop,README.md} "$src/packaging/"
if [[ -f LICENSE ]]; then
    install -m644 LICENSE "$src/"
    license=${SPDX_LICENSE:-LicenseRef-Unspecified}
else
    echo 'No license specified by upstream. Local build only.' > "$src/LICENSE"
    license=LicenseRef-Unspecified
    echo 'No LICENSE found. Review redistribution rights before publishing.' >&2
fi
[[ $license =~ ^[A-Za-z0-9.+-]+$ ]] || { echo 'Invalid SPDX_LICENSE' >&2; exit 1; }

if [[ $target == deb ]]; then
    root="$work/root"
    (cd "$src" && sh packaging/install.sh "$root")
    mkdir -p "$root/DEBIAN"
    cat > "$root/DEBIAN/control" <<CONTROL
Package: $name
Version: $version-$revision
Section: net
Priority: optional
Architecture: all
Maintainer: ${DEB_MAINTAINER:-VPN Connect local build <root@localhost>}
Homepage: https://github.com/ChhonNat/connect-vpn
Depends: python3 (>= 3.8), python3-gi, gir1.2-gtk-3.0, iproute2, network-manager, openconnect, network-manager-openconnect
Recommends: network-manager-openconnect-gnome
Description: GTK client for GlobalProtect VPNs
 VPN Connect uses OpenConnect and NetworkManager to sign in, check
 connection status and disconnect from a Linux desktop.
CONTROL
    deb="$out/${name}_${version}-${revision}_all.deb"
    if command -v dpkg-deb >/dev/null; then
        dpkg-deb --root-owner-group --build "$root" "$work/package.deb"
    else
        # Cross-build on Arch with GNU binutils and tar.
        (cd "$work"
         printf '2.0\n' > debian-binary
         tar --owner=0 --group=0 -czf control.tar.gz -C root/DEBIAN ./control
         tar --owner=0 --group=0 -czf data.tar.gz -C root ./usr
         ar rcs package.deb debian-binary control.tar.gz data.tar.gz)
    fi
    mv "$work/package.deb" "$deb"
    echo "Built $deb"
else
    archive="$out/$name-$version.tar.gz"
    tar --sort=name --mtime=@0 --owner=0 --group=0 -C "$work" -cf - "$name-$version" | gzip -n > "$archive"
    checksum=$(sha256sum < "$archive")
    mkdir -p "$out/aur"
    sed -e "s/@VERSION@/$version/g" -e "s/@REVISION@/$revision/g" \
        -e "s/@LICENSE@/$license/g" -e "s/@SHA256@/${checksum%% *}/g" \
        packaging/PKGBUILD.in > "$work/PKGBUILD"
    (cd "$work"
     makepkg --printsrcinfo > .SRCINFO
     SRCDEST="$out" PKGDEST="$out" makepkg --force --clean --check --nosign)
    install -m644 "$work/PKGBUILD" "$work/.SRCINFO" "$out/aur/"
fi
