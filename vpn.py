#!/usr/bin/python3
"""VPN Connect manages GlobalProtect connections through OpenConnect on Linux."""
import argparse
import errno
import ipaddress
import json
import os
import pwd
import re
import resource
import shlex
import shutil
import socket
import subprocess as sp
import sys
import tempfile
import threading
import uuid
from pathlib import Path
from urllib.parse import urlsplit

TITLE = "VPN Connect"
DOMAIN_EXAMPLE = "vpn.example.org"
MARKER = "X-VPN-Connect=1"
# Existing installations keep their profile IDs, settings and ownership records.
LEGACY_PROFILE = "MJQE-VPN"
HOST = "vpn.mjqeducation.edu.kh"
LEGACY_MARKER = "X-MJQE-Gtk=1"
LEGACY_LAUNCHER = "mjqe-vpn-gui.desktop"
PLUGIN_FILES = tuple(Path(root)/"NetworkManager/VPN/nm-openconnect-service.name"
                     for root in ("/usr/lib", "/usr/lib64", "/usr/local/lib", "/etc"))
LEGACY_EXEC = "Exec=/usr/bin/nmcli connection up MJQE-VPN"
SCRIPT_HEADERS = (
    b'#!/usr/bin/python3\n"""VPN Connect manages GlobalProtect connections',
    b'#!/usr/bin/python3\n"""Graphical login for the existing MJQE-VPN',
    b'#!/usr/bin/python3\n"""Install and sign in to the MJQE-VPN',
)

# Desktop sessions can omit sbin. Never select a password recipient from
# user-controlled PATH entries such as the current working directory.
SYSTEM_PATH = "/usr/bin:/usr/sbin:/bin:/sbin:/usr/local/bin:/usr/local/sbin"


def command(name):
    return shutil.which(name, path=SYSTEM_PATH)


NM = command("nmcli")
OC = command("openconnect")
IP = command("ip")


def install_hint():
    if command("apt-get"):
        return ("sudo apt install python3 python3-gi gir1.2-gtk-3.0 iproute2 "
                "network-manager openconnect network-manager-openconnect network-manager-openconnect-gnome")
    if command("pacman"):
        return ("sudo pacman -S --needed python-gobject gtk3 iproute2 "
                "networkmanager openconnect networkmanager-openconnect")
    return ("Install Python 3, PyGObject, GTK 3, iproute2, NetworkManager, "
            "OpenConnect and the NetworkManager OpenConnect plugin.")


class Problem(Exception):
    """Only user-safe, fixed messages are shown in the window."""


class MissingProfile(Problem):
    """NetworkManager explicitly reported that the profile is absent."""


class PrivateProfile(Problem):
    """An app-created profile needs explicit consent to change its permissions."""


def run(argv, data=b"", timeout=12):
    try:
        return sp.run(argv, input=data, capture_output=True, timeout=timeout,
                      env=dict(os.environ, LC_ALL="C"), start_new_session=True)
    except sp.TimeoutExpired:
        raise Problem("The request timed out. Refresh the status before retrying.") from None
    except OSError:
        raise Problem("Could not start " + Path(argv[0]).name + ". Check your installation.") from None


def domain_name(value):
    """Accept a DNS name or a plain HTTPS origin, never URL credentials or options."""
    match = re.fullmatch(r"(?:https://)?([a-zA-Z0-9.-]{1,253})(?::443)?/?",
                         value.strip(), re.IGNORECASE | re.ASCII)
    if match:
        host = match.group(1).lower()
        labels = host.split(".")
        if (len(labels) >= 2 and not labels[-1].isdigit()
                and all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
                        for label in labels)):
            return host
    raise Problem(f"Enter a VPN domain such as {DOMAIN_EXAMPLE}, without a path or login details.")


def profile_name(host):
    return f"{TITLE} - {host}"


def legacy_profile_name(host):
    return LEGACY_PROFILE if host == HOST else f"{LEGACY_PROFILE} - {host}"


def profile_id(host=HOST):
    for name in (profile_name(host), legacy_profile_name(host)):
        info = run([NM, "-e", "no", "-g", "connection.uuid,vpn.service-type,vpn.data",
                    "connection", "show", "id", name])
        if info.returncode != 10:
            break
    else:
        raise MissingProfile(f"No visible profile for {host}. Enter the domain and select Next.")
    if info.returncode:
        raise Problem("Cannot read NetworkManager profiles. Check that NetworkManager is running and accessible.")
    parts = info.stdout.decode(errors="replace").splitlines()
    if len(parts) != 3 or parts[1] != "org.freedesktop.NetworkManager.openconnect":
        raise Problem(f"Check that {name} is a unique OpenConnect profile.")
    settings = {}
    for item in parts[2].split(","):
        key, _, value = item.partition("=")
        settings[key.strip()] = value.strip()
    if settings.get("protocol") != "gp":
        raise Problem(f"Set the protocol for {name} to Palo Alto GlobalProtect (gp).")
    gateway = settings.get("gateway", "")
    if not re.fullmatch(r"(?:https://)?" + re.escape(host) + r"(?::443)?/?", gateway, re.I):
        raise Problem(f"Check the VPN gateway. Expected {host}. The profile was left unchanged.")
    try:
        return str(uuid.UUID(parts[0]))
    except ValueError:
        raise Problem("NetworkManager returned an invalid profile ID.") from None


def recorded_id(path):
    try:
        return str(uuid.UUID(path.read_text(encoding="ascii").strip()))
    except ValueError:
        raise Problem("Unexpected VPN profile record. The file was left unchanged.") from None


def profile_record(host):
    app = record_home()
    return app/"created-profile.uuid" if host == HOST else app/"profiles"/host


def app_created(host, ident):
    record = profile_record(host)
    return (not record.parent.is_symlink() and not record.is_symlink()
            and record.is_file() and recorded_id(record) == ident)


def needs_system_profile():
    """Check the running daemon and plugin. Actual activation errors cover backports."""
    try:
        version = run([NM, "-g", "VERSION", "general", "status"])
        match = re.match(rb"(\d+)\.(\d+)", version.stdout.strip())
        if version.returncode or not match or tuple(map(int, match.groups())) < (1, 58):
            return False
        for path in PLUGIN_FILES:
            if path.is_file():
                return not re.search(rb"(?im)^\s*supports-safe-private-file-access\s*=\s*true\s*$",
                                     path.read_bytes())
    except (OSError, Problem):
        pass
    return False


def private_profile_error(host, ident):
    if not app_created(host, ident):
        return Problem("OpenConnect requires a system-wide profile here. Ask your administrator "
                       "to review this profile's permissions. The app did not create it.")
    return PrivateProfile("This OpenConnect plugin requires a system-wide profile. All local users "
                          "will be able to use the profile. The app does not save your VPN password. "
                          "Choose Back to keep the profile private.")


def check_profile_access(host, ident):
    if needs_system_profile():
        permissions = run([NM, "-g", "connection.permissions", "connection", "show", "uuid", ident])
        if not permissions.returncode and permissions.stdout.strip() not in (b"", b"--"):
            raise private_profile_error(host, ident)


def allow_system_profile(host):
    """Called only by the explicit sharing button, never as a login retry."""
    host = domain_name(host)
    ident, current = state(host)
    if current != "inactive" or not app_created(host, ident):
        raise Problem("The profile is active or no longer matches our record. No changes made.")
    result = run([NM, "connection", "modify", "uuid", ident, "connection.permissions", ""], timeout=60)
    if result.returncode:
        raise Problem("NetworkManager could not make the profile system-wide. Check administrator permissions.")
    return state(host)[1]


def prepare_domain(host):
    """Register only the selected domain and keep other profiles unchanged."""
    host = domain_name(host)
    try:
        ident = profile_id(host)
    except MissingProfile:
        receipt = profile_record(host)
        if (receipt.parent.is_symlink() or receipt.is_symlink()
                or (receipt.exists() and not receipt.is_file())):
            raise Problem("Cannot safely record the new VPN profile.")
        if receipt.exists():
            recorded_id(receipt)
        receipt.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        account = pwd.getpwuid(os.geteuid()).pw_name
        ident = str(uuid.uuid4())
        data = (f"gateway={host},protocol=gp,cookie-flags=2,gwcert-flags=2,"
                "gateway-flags=2,resolve-flags=2")
        added = run([NM, "connection", "add", "type", "vpn", "vpn-type", "openconnect",
                     "con-name", profile_name(host), "ifname", "*", "connection.permissions", "user:" + account,
                     "connection.autoconnect", "no", "connection.uuid", ident, "vpn.data", data], timeout=60)
        if added.returncode:
            raise Problem("Could not create the VPN profile. Check the OpenConnect plugin and your "
                          "permission to add NetworkManager connections.") from None
        if profile_id(host) != ident:
            raise Problem("Could not verify the new VPN profile.")
        write_file(receipt, (ident + "\n").encode(), 0o600)
    current = active_state(ident)[1]
    if current == "inactive":
        check_profile_access(host, ident)
    return current


def state(host=HOST, with_device=False):
    return active_state(profile_id(host), with_device)


def active_connections():
    active = run([NM, "-t", "-e", "no", "-f", "UUID,STATE,DEVICE,NAME",
                  "connection", "show", "--active"])
    if active.returncode:
        raise Problem("Could not read the active connections.")
    for row in active.stdout.decode(errors="replace").splitlines():
        fields = row.split(":", 3)
        if len(fields) == 4:
            yield fields


def active_state(ident, with_device=False):
    for key, value, device, _ in active_connections():
        if key == ident:
            return (ident, value.strip(), device) if with_device else (ident, value.strip())
    return (ident, "inactive", "") if with_device else (ident, "inactive")


def find_active_vpn():
    """Restore a verified VPN from NetworkManager without creating or activating one."""
    pending = None
    for ident, value, device, name in active_connections():
        if name != LEGACY_PROFILE and not name.startswith((TITLE + " - ", LEGACY_PROFILE + " - ")):
            continue
        if value not in ("activated", "activating", "deactivating"):
            continue
        try:
            host = HOST if name == LEGACY_PROFILE else domain_name(name.partition(" - ")[2])
            if name not in (profile_name(host), legacy_profile_name(host)) or profile_id(host) != ident:
                continue
        except Problem:
            # Ignore unrelated, ambiguous, or no longer visible profiles.
            continue
        if value == "activated":
            return host, value, device
        if pending is None:
            pending = host, value, device
    return pending or ("", "domain", "")


def session_data(raw):
    # Parse only OpenConnect's documented assignments. Never execute their contents.
    fields = {}
    try:
        for line in raw.decode("utf-8").splitlines():
            key, _, value = line.partition("=")
            if key in {"COOKIE", "FINGERPRINT", "CONNECT_URL", "HOST", "RESOLVE"}:
                words = shlex.split(value)
                if len(words) > 1 or key in fields:
                    raise ValueError
                fields[key] = words[0] if words else ""
        url = fields.get("CONNECT_URL") or fields.get("HOST")
        if not (url and fields.get("COOKIE") and fields.get("FINGERPRINT")):
            raise ValueError
        pairs = [("cookie", fields["COOKIE"]), ("gwcert", fields["FINGERPRINT"]), ("gateway", url)]
        if fields.get("RESOLVE"):
            pairs.append(("resolve", fields["RESOLVE"]))
        if any(any(c in val for c in "\x00\n\r") for _, val in pairs):
            raise ValueError
        payload = "".join(f"vpn.secrets.{k}:{v}\n" for k, v in pairs).encode()
        return payload, fields
    except ValueError:
        raise Problem("OpenConnect did not return a usable VPN session. Try the interactive login.") from None


def gateway_ips(fields):
    """Prefer the gateway OpenConnect actually reached, including portal redirects."""
    resolved = fields.get("RESOLVE", "").partition(":")[2]
    for addr in (resolved, fields.get("HOST", "")):
        try:
            return [str(ipaddress.ip_address(addr.strip("[]")))]
        except ValueError:
            pass
    try:
        host = urlsplit(fields.get("CONNECT_URL", "")).hostname or fields.get("HOST")
        if not host:
            return []
        results = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
        return list(dict.fromkeys(row[4][0] for row in results))
    except (ValueError, OSError):
        return []


def choose_device(fields):
    """Select a current NetworkManager uplink without changing any saved profile."""
    try:
        result = run([NM, "-t", "-e", "no", "-f", "DEVICE,TYPE,STATE", "device", "status"])
        if result.returncode:
            return ""
        devices = set()
        for line in result.stdout.decode(errors="replace").splitlines():
            parts = line.rsplit(":", 2)
            if len(parts) == 3 and parts[1] in ("wifi", "ethernet") and parts[2] == "connected":
                devices.add(parts[0])
        if not devices:
            return ""
        if len(devices) == 1:
            return next(iter(devices))
        if not IP:
            return ""
        # For simultaneous connections use the kernel route, not the first row.
        for addr in gateway_ips(fields):
            route = run([IP, "-j", "route", "get", addr], timeout=4)
            if route.returncode:
                continue
            for row in json.loads(route.stdout):
                dev = row.get("dev")
                if dev:
                    return dev if dev in devices else ""
    except (Problem, ValueError, AttributeError, TypeError):
        pass
    # Never guess between multiple interfaces when no route can be identified.
    return ""


def connect(user, password, host=HOST):
    host = domain_name(host)
    if not user or not password or any(c in user+password for c in "\r\n\x00"):
        raise Problem("Enter your VPN username and password.")
    ident, current = state(host)
    if current != "inactive":
        raise Problem("A connection already exists or is pending. Click Refresh.")
    auth = run([OC, "--protocol=gp", "--authenticate", "--non-inter",
                "--passwd-on-stdin", "--user="+user, host], (password+"\n").encode(), 70)
    if auth.returncode:
        err = auth.stderr.lower()
        if b"certificate" in err and any(x in err for x in [b"verify", b"failed", b"invalid"]):
            raise Problem("The VPN certificate could not be verified. Check with IT.")
        if any(x in err for x in [b"resolve", b"timed out", b"failed to connect", b"unreachable"]):
            raise Problem("Cannot reach the VPN server. Check your network and DNS.")
        if any(x in err for x in [b"saml", b"browser", b"challenge", b"select a gateway", b"one-time"]):
            raise Problem("The server requires another login step. Use your desktop VPN dialog.")
        raise Problem("OpenConnect could not sign in. Check your credentials. For extra prompts use your desktop VPN dialog.")
    payload, fields = session_data(auth.stdout)
    device = choose_device(fields)
    base = ["ifname", device] if device else []
    # Pass transient session information via a private pipe, never arguments or a disk file.
    result = run([NM, "--wait", "70", "connection", "up", "uuid", ident, *base,
                  "passwd-file", "/proc/self/fd/0"], payload, 80)
    if result.returncode:
        reason = result.stderr.lower()
        if b"doesn't support private connections" in reason or b"does not support private connections" in reason:
            raise private_profile_error(host, ident)
        if b"permission denied" in reason or b"not authorized" in reason:
            raise Problem("NetworkManager denied permission to start the VPN. Check your account permissions.")
        if b"no valid secrets" in reason or b"secrets were required" in reason:
            raise Problem("NetworkManager did not accept the VPN session. Check the OpenConnect plugin and profile.")
        via = f" via {device}" if device else ""
        raise Problem(f"Login succeeded, but NetworkManager could not start the tunnel{via} "
                      f"(code {result.returncode}). Check the NetworkManager journal for the activation failure.")
    if state(host) != (ident, "activated"):
        raise Problem("NetworkManager has not confirmed activation. Click Refresh.")
    return "activated"


def disconnect(host=HOST):
    ident, current = state(host)
    if current != "inactive":
        if run([NM, "--wait", "15", "connection", "down", "uuid", ident], timeout=20).returncode:
            raise Problem("NetworkManager could not stop the VPN. Click Refresh.")
    return state(host)[1]


def write_file(path, data, mode):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
        out.write(data)
    os.chmod(out.name, mode)
    os.replace(out.name, path)


def data_home():
    base = Path(os.environ.get("XDG_DATA_HOME") or Path.home()/".local/share")
    if not base.is_absolute() or any((base/d).is_symlink() for d in ("vpn-connect", "mjqe-vpn-gtk")):
        raise Problem("Use an absolute data directory and a regular VPN Connect folder.")
    return base


def record_home():
    base = data_home()
    old = base/"mjqe-vpn-gtk"
    if (old/"created-profile.uuid").exists() or (old/"profiles").is_dir():
        return old
    return base/"vpn-connect"


def install_paths(GLib):
    base = data_home()
    app = base/"vpn-connect"
    menu = base/"applications/vpn-connect.desktop"
    directory = GLib.get_user_special_dir(GLib.UserDirectory.DIRECTORY_DESKTOP) if GLib else None
    if not directory:
        xdg = command("xdg-user-dir")
        if xdg:
            result = run([xdg, "DESKTOP"])
            if not result.returncode:
                directory = os.fsdecode(result.stdout).rstrip("\n")
    folder = Path(directory) if directory else Path.home()/"Desktop"
    if folder == Path.home() or not folder.is_absolute():
        folder = Path.home()/"Desktop"
    return app/"vpn-connect.py", menu, folder/menu.name


def remove_old_launchers(menu, shortcut):
    for path in (menu.with_name(LEGACY_LAUNCHER), shortcut.with_name(LEGACY_LAUNCHER)):
        if not path.is_symlink() and path.is_file() and LEGACY_MARKER.encode() in path.read_bytes().splitlines():
            path.unlink()
    old_script = data_home()/"mjqe-vpn-gtk/mjqe-vpn.py"
    if not old_script.is_symlink() and old_script.is_file() and old_script.read_bytes().startswith(SCRIPT_HEADERS):
        old_script.unlink()


def install(GLib):
    script, desktop, shortcut = install_paths(GLib)
    app = script.parent
    if any(c in str(script) for c in ['"', '%', '\n', '\r', '$', '`', '\\']):
        raise SystemExit("Use a standard XDG data directory without special characters.")
    app.mkdir(mode=0o700, parents=True, exist_ok=True)
    desktop.parent.mkdir(parents=True, exist_ok=True)
    if desktop.is_symlink() or script.is_symlink() or shortcut.is_symlink():
        raise SystemExit("An existing path is a symbolic link. No files replaced.")
    if shortcut.exists() and MARKER.encode() not in shortcut.read_bytes().splitlines():
        raise SystemExit(f"Found an unrelated file at {shortcut}. Left it unchanged.")
    if desktop.exists():
        old = desktop.read_text()
        if MARKER not in old.splitlines():
            if LEGACY_EXEC not in old.splitlines():
                raise SystemExit("Found a different desktop shortcut. Left it unchanged.")
            backup = app/"previous.desktop.bak"
            if not backup.exists():
                write_file(backup, old.encode(), 0o600)
    if script.exists() and not script.read_bytes().startswith(SCRIPT_HEADERS):
        raise SystemExit("Another file exists at the installation destination. Left it unchanged.")
    entry = f"""[Desktop Entry]
Type=Application
Name={TITLE}
Comment=Connect to a GlobalProtect VPN using OpenConnect
Icon=network-vpn
Exec=/usr/bin/python3 -I "{script}"
Terminal=false
Categories=Network;
{MARKER}
"""
    shortcut.parent.mkdir(parents=True, exist_ok=True)
    write_file(script, Path(__file__).read_bytes(), 0o700)
    write_file(desktop, entry.encode(), 0o644)
    write_file(shortcut, entry.encode(), 0o700)
    remove_old_launchers(desktop, shortcut)
    print(f"Installed {TITLE} in the app menu and at {shortcut}.")
    gio = command("gio")
    try:
        if gio and run([gio, "set", "-n", str(shortcut), "metadata::trusted", "true"]).returncode == 0:
            return
    except Problem:
        pass
    print("If prompted, right-click the desktop shortcut and choose Allow Launching.")


def purge_profiles(app):
    records = {}
    original = app/"created-profile.uuid"
    if original.exists():
        records[HOST] = original
    folder = app/"profiles"
    if folder.is_symlink():
        raise Problem("Unexpected symbolic link in the VPN profile records.")
    if folder.is_dir():
        for path in folder.iterdir():
            if path.is_symlink() or not path.is_file() or domain_name(path.name) != path.name or path.name == HOST:
                raise Problem("Unexpected file in the VPN profile records.")
            records[path.name] = path
    if not records:
        print("No recorded VPN profiles. Existing profiles were kept.")
        return
    if not NM:
        raise Problem("Install nmcli to purge VPN profiles, or use --uninstall to keep them.")

    # Check every domain before deleting anything.
    pending = []
    for host, receipt in records.items():
        recorded = recorded_id(receipt)
        try:
            ident, current = state(host)
        except MissingProfile:
            ident = None
        else:
            if recorded != ident:
                raise Problem(f"The profile ID for {host} has changed. Use --uninstall to keep it.")
            if current != "inactive":
                raise Problem(f"Disconnect {host} before running --purge.")
        pending.append((receipt, host, ident))
    for receipt, host, ident in pending:
        if ident:
            if run([NM, "connection", "delete", "uuid", ident], timeout=60).returncode:
                raise Problem(f"NetworkManager could not delete the profile for {host}. Check your permissions.")
            print(f"Removed the profile for {host}.")
        receipt.unlink()
    if folder.is_dir():
        folder.rmdir()


def uninstall(GLib, purge=False):
    script, menu, shortcut = install_paths(GLib)
    app = script.parent
    backup = app/"previous.desktop.bak"
    records = record_home()
    receipt = records/"created-profile.uuid"
    for path in (script, menu, shortcut, backup, receipt):
        if path.is_symlink() or (path.exists() and not path.is_file()):
            raise Problem(f"Unexpected file type at {path}. No changes made.")
    if purge:
        purge_profiles(records)
    remove_old_launchers(menu, shortcut)
    for path in (shortcut, menu):
        if path.exists() and MARKER.encode() in path.read_bytes().splitlines():
            path.unlink()
            print(f"Removed {path}")
    if backup.exists() and not menu.exists() and LEGACY_EXEC.encode() in backup.read_bytes().splitlines():
        menu.parent.mkdir(parents=True, exist_ok=True)
        write_file(menu, backup.read_bytes(), 0o644)
        backup.unlink()
        print("Restored the previous menu entry.")
    if script.exists() and script.read_bytes().startswith(SCRIPT_HEADERS):
        script.unlink()
        print(f"Removed {script}")
    old_app = data_home()/"mjqe-vpn-gtk"
    old_backup = old_app/"previous.desktop.bak"
    old_menu = menu.with_name(LEGACY_LAUNCHER)
    if (old_backup.is_file() and not old_backup.is_symlink() and not old_menu.exists()
            and not old_menu.is_symlink() and LEGACY_EXEC.encode() in old_backup.read_bytes().splitlines()):
        old_menu.parent.mkdir(parents=True, exist_ok=True)
        write_file(old_menu, old_backup.read_bytes(), 0o644)
        old_backup.unlink()
    for folder in (app, old_app):
        try:
            folder.rmdir()
        except OSError as exc:
            if exc.errno not in (errno.ENOENT, errno.ENOTEMPTY):
                raise
    if not purge:
        print("VPN profiles were left unchanged.")


def window(Gtk, GLib):
    GLib.set_application_name(TITLE)
    win = Gtk.Window(title=TITLE)
    win.set_icon_name("network-vpn")
    win.set_default_size(400, -1)
    win.set_position(Gtk.WindowPosition.CENTER)
    win.set_border_width(24)
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
    win.add(box)

    def add(item):
        box.pack_start(item, False, False, 0)
        return item

    header = add(Gtk.Label(xalign=0))
    header.set_markup(f'<span size="x-large" weight="bold">{TITLE}</span>')
    subtitle = add(Gtk.Label(xalign=0))
    subtitle.set_line_wrap(True)
    subtitle.set_max_width_chars(44)
    subtitle.set_selectable(True)
    add(Gtk.Separator())
    server = add(Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=7))
    form = add(Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=7))

    def field(parent, name):
        label = Gtk.Label(label=name, xalign=0)
        parent.pack_start(label, False, False, 0)
        item = Gtk.Entry()
        item.set_activates_default(True)
        label.set_mnemonic_widget(item)
        parent.pack_start(item, False, False, 0)
        return item

    domain = field(server, "VPN domain")
    domain.set_placeholder_text(DOMAIN_EXAMPLE)
    domain.set_input_purpose(Gtk.InputPurpose.URL)
    user = field(form, "Username")
    pwd = field(form, "Password")
    pwd.set_visibility(False)
    pwd.set_input_purpose(Gtk.InputPurpose.PASSWORD)
    hints = Gtk.InputHints.NO_SPELLCHECK
    if hasattr(Gtk.InputHints, "PRIVATE"):
        hints |= Gtk.InputHints.PRIVATE
    pwd.set_input_hints(hints)
    status = add(Gtk.Label(xalign=0))
    status.set_line_wrap(True)
    status.set_max_width_chars(44)
    status.set_selectable(True)
    actions = add(Gtk.Box(spacing=8))
    def button(name):
        item = Gtk.Button(label=name)
        actions.pack_start(item, True, True, 0)
        return item
    close_button = button("Close")
    close_button.set_tooltip_text("Close the window and keep any active VPN connected.")
    next_step = button("Next")
    back = button("Back")
    share = button("Allow all local users")
    refresh = button("Refresh")
    stop = button("Disconnect")
    start = button("Sign in and connect")
    for action in (next_step, start):
        action.get_style_context().add_class("suggested-action")
        action.set_can_default(True)
    busy = False
    current = "opening"
    host = ""

    def show_domain(*args, error=""):
        nonlocal current, host
        if busy:
            return
        current = "domain"
        host = ""
        user.set_text("")
        pwd.set_text("")
        for widget in (form, back, share, refresh, stop, start):
            widget.hide()
        subtitle.set_text("Choose your VPN server")
        server.show()
        next_step.show()
        next_step.grab_default()
        status.set_text(error or "Enter the GlobalProtect domain provided by your organization.")
        domain.grab_focus()

    def finish(value, error, device="", restored_host=""):
        nonlocal current, busy, host
        busy = False
        for widget in (server, form, actions):
            widget.set_sensitive(True)
        if current == "opening" and restored_host:
            host = restored_host
            domain.set_text(host)
        elif current == "opening" or (current == "domain" and error and value != "private"):
            show_domain(error=error)
            return False
        current = value
        idle = value == "inactive"
        server.hide()
        next_step.hide()
        subtitle.set_text(host)
        back.show()
        share.set_visible(value == "private")
        refresh.set_visible(value != "private")
        form.set_visible(idle)
        start.set_visible(idle)
        stop.set_visible(value in ("activated", "activating"))
        stop.set_label("Cancel pending login" if value == "activating" else "Disconnect")
        message = {"inactive": "Check the domain above before signing in.",
                   "activated": "Connected.",
                   "activating": "A login is pending. If it is stuck, cancel it before signing in here.",
                   "deactivating": "Disconnecting. Click Refresh in a moment."}
        if value == "activated" and device and device != "--":
            message["activated"] = f"Connected via {device}."
        status.set_text(error or message.get(value, "Click Refresh to check the VPN."))
        if idle:
            start.grab_default()
            (pwd if user.get_text() else user).grab_focus()
        elif value == "private":
            user.set_text("")
            pwd.set_text("")
            win.set_default(None)
            back.grab_focus()
        else:
            pwd.set_text("")
            refresh.grab_focus()
        return False

    def task(text, operation):
        nonlocal busy
        if busy:
            return
        busy = True
        opening = current == "opening"
        choosing = current == "domain"
        for widget in (server, form, actions):
            widget.set_sensitive(False)
        status.set_text(text)

        def worker():
            try:
                result = operation()
                if opening:
                    selected, value, device = result
                    GLib.idle_add(finish, value, "", device, selected)
                    return
                device = ""
                if result == "activated":
                    try:
                        _, result, device = state(host, with_device=True)
                    except Problem:
                        pass
                GLib.idle_add(finish, result, "", device)
            except PrivateProfile as exc:
                GLib.idle_add(finish, "private", str(exc))
            except Problem as exc:
                value = "unknown"
                if not opening and not choosing and current != "private":
                    try:
                        value = state(host)[1]
                    except Problem:
                        pass
                GLib.idle_add(finish, "private" if current == "private" else value, str(exc))
            except OSError:
                GLib.idle_add(finish, "unknown", "Could not save the VPN profile record. Check file permissions.")
            except Exception:
                GLib.idle_add(finish, "unknown", "Unexpected error. Please try again.")
        threading.Thread(target=worker, daemon=True).start()

    def choose(*args):
        nonlocal host
        if busy or current != "domain":
            return
        try:
            host = domain_name(domain.get_text())
        except Problem as exc:
            status.set_text(str(exc))
            domain.grab_focus()
            return
        domain.set_text(host)
        task("Checking the VPN profile…", lambda: prepare_domain(host))

    def login(*args):
        if busy or current != "inactive":
            return
        name, password = user.get_text().strip(), pwd.get_text()
        if not name or not password:
            status.set_text("Enter your VPN username and password.")
            (pwd if name else user).grab_focus()
            return
        pwd.set_text("")
        task("Signing in and starting the tunnel…", lambda: connect(name, password, host))

    def check(*args):
        task("Checking NetworkManager…", lambda: state(host)[1])

    def share_profile(*args):
        if not busy and current == "private":
            task("Updating profile permissions…", lambda: allow_system_profile(host))

    def close(*args):
        if busy:
            status.set_text("Please wait for the current request to finish.")
        return busy

    win.connect("delete-event", close)
    win.connect("destroy", Gtk.main_quit)
    close_button.connect("clicked", lambda *_: win.close())
    next_step.connect("clicked", choose)
    back.connect("clicked", show_domain)
    share.connect("clicked", share_profile)
    refresh.connect("clicked", check)
    start.connect("clicked", login)
    stop.connect("clicked", lambda *_: task("Stopping VPN…", lambda: disconnect(host)))
    box.show_all()
    for widget in (server, form, next_step, back, share, refresh, stop, start):
        widget.hide()
    win.show()
    task("Looking for an active VPN connection…", find_active_vpn)
    Gtk.main()


def load_gtk():
    try:
        import gi
        gi.require_version("Gtk", "3.0")
        from gi.repository import Gtk, GLib
    except (ImportError, ValueError):
        raise Problem("GTK 3 or PyGObject is missing. Use /usr/bin/python3.") from None
    return Gtk, GLib


def check_setup():
    """Check local prerequisites without requesting secrets or activating a VPN."""
    errors = []
    package_errors = []
    try:
        Gtk, _ = load_gtk()
        if not Gtk.init_check(None)[0]:
            errors.append("No graphical display. Run inside your desktop session.")
        else:
            print("GTK 3 and desktop display available.")
    except Problem as exc:
        package_errors.append(str(exc))

    if OC:
        try:
            if run([OC, "--protocol=gp", "--version"]).returncode:
                package_errors.append("OpenConnect could not start with GlobalProtect support.")
            else:
                print(f"OpenConnect with GlobalProtect: {OC}")
        except Problem as exc:
            errors.append(str(exc))
    else:
        package_errors.append("Missing openconnect.")
    if IP:
        print(f"Route lookup: {IP}")
    else:
        print("Warning: ip unavailable. NetworkManager will choose between multiple uplinks.")

    if not any(path.is_file() for path in PLUGIN_FILES):
        package_errors.append("NetworkManager OpenConnect plugin not found in standard locations.")
    else:
        print("NetworkManager OpenConnect plugin found.")
    if NM:
        print(f"NetworkManager CLI: {NM}")
        try:
            ident, current = state()
            check_profile_access(HOST, ident)
            print(f"GlobalProtect profile for {HOST}: {current}")
        except PrivateProfile:
            errors.append("OpenConnect requires a system-wide profile. Open the app and select Next to review permissions.")
        except MissingProfile:
            print("No default profile yet. Choose a domain in the app to create one.")
        except Problem as exc:
            errors.append(str(exc))
    else:
        package_errors.append("Missing nmcli.")

    for error in package_errors + errors:
        print(f"FAIL: {error}")
    if package_errors or not IP:
        print("For missing packages:", install_hint())
    return int(bool(package_errors or errors))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    options = parser.add_mutually_exclusive_group()
    options.add_argument("--check", action="store_true", help="check local setup without signing in")
    options.add_argument("--install", action="store_true",
                         help="install desktop and menu shortcuts and open VPN domain setup")
    options.add_argument("--uninstall", action="store_true", help="remove the app and shortcuts, keeping the VPN")
    options.add_argument("--purge", action="store_true", help="also remove inactive VPN profiles created by the app")
    args = parser.parse_args()
    if os.geteuid() == 0:
        sys.exit("Run this as your desktop user, without sudo.")
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    if args.check:
        return check_setup()
    if args.uninstall or args.purge:
        try:
            from gi.repository import GLib
        except ImportError:
            GLib = None
        try:
            uninstall(GLib, purge=args.purge)
        except (Problem, OSError) as exc:
            sys.exit(f"Removal failed. {exc}")
        return
    if not (OC and NM):
        sys.exit("OpenConnect and nmcli are required.\n" + install_hint())
    try:
        Gtk, GLib = load_gtk()
    except Problem as exc:
        sys.exit(str(exc) + "\n" + install_hint())
    if not Gtk.init_check(None)[0]:
        sys.exit("Start the app inside your desktop session.")
    if args.install:
        try:
            install(GLib)
        except (Problem, OSError) as exc:
            sys.exit(f"Installation failed. {exc}")
    window(Gtk, GLib)


if __name__ == "__main__":
    sys.exit(main())
