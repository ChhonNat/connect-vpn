# VPN Connect

A GTK 3 desktop app for GlobalProtect VPNs on Linux. The app checks
NetworkManager for an active VPN each time it opens.

## Install with a package manager

The package name is `vpn-connect`. These commands build from this checkout
and install the local package. Installing by name requires publication first.
See the [package publishing guide](packaging/README.md) for APT and AUR setup.

On Pop!_OS, Ubuntu, or Debian, run

```sh
bash packaging/build.sh deb
sudo apt install ./dist/vpn-connect_0.1.0-1_all.deb
```

On Arch Linux, install the build tools and dependencies, then build as your
regular user and install the result.

```sh
sudo pacman -S --needed base-devel python python-gobject gtk3 iproute2 networkmanager openconnect networkmanager-openconnect
bash packaging/build.sh arch
sudo pacman -U ./dist/vpn-connect-0.1.0-1-any.pkg.tar.zst
```

Both packages add **VPN Connect** to the applications menu and provide the
`vpn-connect` command. If you previously used `vpn.py --install`, run
`/usr/bin/python3 -I vpn.py --uninstall` once to remove the user copy that
can override the system menu entry. Your saved VPN profiles stay in place.

To remove the system package, use `sudo apt remove vpn-connect` or
`sudo pacman -R vpn-connect`. NetworkManager profiles are separate.

## Install dependencies for a manual installation

On Pop!_OS, Ubuntu, or Debian, run

```sh
sudo apt update
sudo apt install python3 python3-gi gir1.2-gtk-3.0 iproute2 network-manager openconnect network-manager-openconnect network-manager-openconnect-gnome
```

On Arch Linux, run

```sh
sudo pacman -S --needed python-gobject gtk3 iproute2 networkmanager openconnect networkmanager-openconnect
```

Other distributions need equivalent packages, including OpenConnect with
GlobalProtect support and the NetworkManager OpenConnect plugin. NetworkManager
must be running and managing your internet connection. If another service manages
your network, consult your administrator before switching.

## Install manually and sign in

From a desktop terminal in the project directory, run this as your normal
desktop user without `sudo`.

```sh
/usr/bin/python3 -I vpn.py --install
```

The installer adds **VPN Connect** to your applications menu and desktop,
then opens the app. It replaces the previous app shortcuts and keeps existing
VPN profiles. To open it without installing shortcuts, run
`/usr/bin/python3 -I vpn.py`. Repeat `--install` to update the installed copy.

1. **VPN domain** — Enter the domain your organization gave you, such as
   `vpn.example.org`, and click **Next**. A plain HTTPS address such
   as `https://vpn.example.org/` also works. Leave out login details
   and paths. The app checks the domain format and creates or reuses a
   NetworkManager profile. Your desktop may ask for permission to create it.
2. **Sign in** — Verify the displayed domain, enter your **Username** and
   **Password**, and click **Sign in and connect**. OpenConnect authenticates
   with that server. The password goes through standard input and the app does
   not save it. Select **Back** to clear both fields and change servers.

Click **Close** to exit the window and keep the VPN connected. When you
reopen the app, it shows the active domain and connection status without
asking you to sign in again. Click **Disconnect** to stop the VPN or **Back**
to enter a different domain. If no matching VPN is active, the app opens
on the domain screen.

New profiles use the name `VPN Connect - <domain>`. The app also recognizes
profiles created by earlier versions. New profiles start private to your Linux
account with automatic connection disabled. The app stops if a name is
ambiguous or its gateway or protocol differs.

### If OpenConnect requires a system-wide profile

Some versions of NetworkManager reject private OpenConnect profiles even
after successful authentication. This can cause activation error 4.
When the app detects this restriction, it offers **Allow all local users**
for an inactive profile it created. This lets other accounts on the computer
use the profile. The app does not store your VPN password. Your desktop may
request administrator approval.

Choose **Back** to leave the profile private. If you need a private profile
or the profile was set up by someone else, ask your administrator about
OpenConnect support. Reinstalling alone keeps the old profile permissions.

If the desktop asks for confirmation, right-click the shortcut and choose
**Allow Launching**. On desktops that hide icons, use the applications menu.
If your VPN requires a browser, MFA, or another login step, use your IT team's
interactive sign-in method.

## Remove a manual installation or purge VPN profiles

Disconnect the VPN and close the app. From the project directory, run **one**
of these commands as the same desktop user who installed it, without `sudo`.

To remove the installed copy, desktop shortcut and menu entry while keeping
the VPN profile, run

```sh
/usr/bin/python3 -I vpn.py --uninstall
```

To also remove all VPN profiles created by the app, disconnect them and run

```sh
/usr/bin/python3 -I vpn.py --purge
```

New installations record profile UUIDs in `$XDG_DATA_HOME/vpn-connect`
(by default under `~/.local/share`). Upgrades reuse earlier records. Uninstall
keeps these records so you can purge later. Purge checks each profile's
UUID, gateway, protocol and connection state before starting deletion.
Both commands preserve the project files and shared system packages.

**Older installations and existing profiles** may have no UUID record.
In that case, purge leaves the profile in NetworkManager. If you also want
to delete it, check its name and UUID with `nmcli -f NAME,UUID,TYPE connection show`.
Only after identifying the profile you want to remove, replace `PROFILE_UUID`
below with its UUID. This deletes its saved VPN settings.

```sh
nmcli connection delete uuid PROFILE_UUID
```

## Troubleshooting

```sh
/usr/bin/python3 -I vpn.py --check
```

This checks GTK, the desktop display, local commands, the OpenConnect plugin
in standard locations, and the original default profile if present. It does not contact
the VPN server, request credentials, or change connections. A missing `ip`
command is a warning. NetworkManager can still choose the uplink.

## Offline tests

Run `/usr/bin/python3 -B -m unittest discover -s tests -v` from the project
directory. These tests simulate command locations and VPN responses without
calling a VPN server or changing your desktop configuration.
