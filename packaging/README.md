# Publish VPN Connect

The [local builds](../README.md#install-with-a-package-manager) work without
publishing. For installation by package name, APT needs a configured repository
and yay needs an AUR entry or a configured Arch repository. Uploading a
`.deb` or an Arch package to GitHub Releases alone does not register it.

## Before the first release

- Confirm the package name `vpn-connect` is available in your target repositories
  and that the project URL in the packaging files is correct and public.
- Choose the project's license and add its text as `LICENSE` at the repository
  root. Set `SPDX_LICENSE` to its SPDX identifier for Arch builds. With no license
  file, the script marks the build for local use. Set `DEB_MAINTAINER` to a
  public maintainer contact in the form `Name <email>` for Debian builds.
- Set the version and packaging revision in `packaging/build.sh`. The initial
  values are `0.1.0` and `1`. Increment the version for upstream changes, or
  the revision for packaging-only changes. Keep published source archives
  immutable.
- Run `/usr/bin/python3 -B -m unittest discover -s tests -v`. Test the packages
  on clean target systems. The build script writes to `dist/` and never publishes.

## APT for Debian, Ubuntu and Pop!_OS

### Maintainer

This example uses [reprepro](https://manpages.debian.org/bookworm/reprepro/reprepro.1.en.html)
on a Debian or Ubuntu release machine and indexes the architecture-independent
package for amd64 and arm64. Use a dedicated repository signing key. Set
`SIGNING_FPR` to the full fingerprint of that key. Keep the private key off
the web server.

```sh
sudo apt install reprepro gnupg
bash packaging/build.sh deb
dpkg-deb --info dist/vpn-connect_0.1.0-1_all.deb
dpkg-deb --contents dist/vpn-connect_0.1.0-1_all.deb
```

Create the following configuration once in a new repository directory.
Keep the directory and database between releases.

```sh
repo="$HOME/vpn-connect-apt"
mkdir -p "$repo/conf"
cat > "$repo/conf/distributions" <<CONFIG
Origin: VPN Connect
Label: VPN Connect
Codename: stable
Architectures: amd64 arm64
Components: main
SignWith: ${SIGNING_FPR:?Set SIGNING_FPR to the signing key fingerprint}
CONFIG
gpg --export-options export-minimal --export "$SIGNING_FPR" > "$repo/vpn-connect.gpg"
```

For each release, import the new package and verify the index.

```sh
reprepro -b "$repo" includedeb stable dist/vpn-connect_0.1.0-1_all.deb
reprepro -b "$repo" list stable
```

Publish only `pool/`, `dists/` and the public `vpn-connect.gpg` under the
same HTTPS base URL. Publish the signing key fingerprint separately for
users to verify. A static host such as GitHub Pages can serve these files.

### Users, after publication

Replace `https://packages.example.org/apt` with the real URL. Compare the
displayed fingerprint with the maintainer's independently verified fingerprint
before continuing.

```sh
curl -fSo vpn-connect.gpg https://packages.example.org/apt/vpn-connect.gpg
gpg --show-keys --fingerprint vpn-connect.gpg
```

Follow [Debian's third-party repository guidance](https://wiki.debian.org/DebianRepository/UseThirdParty)
to scope the signing key to this source. On amd64 and arm64 systems, run

```sh
sudo install -Dm644 vpn-connect.gpg /etc/apt/keyrings/vpn-connect.gpg
echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/vpn-connect.gpg] https://packages.example.org/apt stable main" | sudo tee /etc/apt/sources.list.d/vpn-connect.list
sudo apt update
sudo apt install vpn-connect
```

## AUR for Arch Linux

### Maintainer

1. Build on Arch with `bash packaging/build.sh arch` using the dependencies in
   the main README. This generates the source tarball, a local package, and
   `dist/aur/PKGBUILD` and `dist/aur/.SRCINFO` with the tarball's SHA-256 checksum.
2. Publish the **exact** `dist/vpn-connect-0.1.0.tar.gz` file as a release
   asset under tag `v0.1.0` at `https://github.com/ChhonNat/connect-vpn`.
   GitHub's automatic source archive has different contents. Verify the
   download URL in the generated PKGBUILD.
3. Register an AUR account and your SSH public key. Review the
   [AUR submission guidelines](https://wiki.archlinux.org/title/AUR_submission_guidelines),
   including the license for your packaging files. If the name is already
   owned, coordinate with its maintainer before proceeding.
4. From the project root, prepare a separate AUR checkout and test the
   published source. Use a clean source cache to verify the download.

```sh
git clone ssh://aur@aur.archlinux.org/vpn-connect.git dist/aur-checkout
cp dist/aur/PKGBUILD dist/aur/.SRCINFO dist/aur-checkout/
cd dist/aur-checkout
SRCDEST="$PWD" makepkg --verifysource
makepkg --printsrcinfo > .SRCINFO
```

Review and commit the recipe, metadata, and packaging license. Push the
AUR checkout's `master` branch to publish it. Keep binary packages and
source archives out of the AUR Git repository. Repeat the build and recipe
update for future releases.

### Users, after publication

```sh
yay -S vpn-connect
```

Use `yay -Syu vpn-connect` to install it while upgrading the entire system.
Run yay as your regular user. Review the build recipe before installing.
