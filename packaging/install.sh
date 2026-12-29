#!/bin/sh
# Shared package payload. Run from the source root with a staging directory.
set -eu
dest=${1:?Missing package staging directory}
test "$dest" != /
install -Dm644 vpn.py "$dest/usr/share/vpn-connect/vpn.py"
install -Dm644 packaging/vpn-connect.desktop "$dest/usr/share/applications/vpn-connect.desktop"
install -Dm644 README.md "$dest/usr/share/doc/vpn-connect/README.md"
install -Dm644 packaging/README.md "$dest/usr/share/doc/vpn-connect/packaging/README.md"
install -Dm644 LICENSE "$dest/usr/share/doc/vpn-connect/copyright"
install -d "$dest/usr/bin"
cat > "$dest/usr/bin/vpn-connect" <<'LAUNCHER'
#!/bin/sh
exec /usr/bin/python3 -I /usr/share/vpn-connect/vpn.py "$@"
LAUNCHER
chmod 755 "$dest/usr/bin/vpn-connect"
