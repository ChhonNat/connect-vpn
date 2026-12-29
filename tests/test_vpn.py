"""Offline compatibility tests. No live VPN, D-Bus or display required."""
import importlib.util
import io
import os
import shutil
import subprocess
import tempfile
import unittest
from contextlib import ExitStack, redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

SCRIPT = Path(__file__).resolve().parents[1] / "mjqe-vpn.py"
spec = importlib.util.spec_from_file_location("vpn", SCRIPT)
vpn = importlib.util.module_from_spec(spec)
spec.loader.exec_module(vpn)

UUID = "bce9a266-19e7-4a1f-aa8f-e3d7de8f1111"
PROFILE = (f"{UUID}\norg.freedesktop.NetworkManager.openconnect\n"
           f"cookie-flags = 2, gateway = {vpn.HOST}, protocol = gp\n").encode()
ACTIVE = f"{UUID}:activated:wlan0:MJQE-VPN\n".encode()


def result(output=b"", code=0):
    return subprocess.CompletedProcess([], code, output, b"")


class CompatibilityTests(unittest.TestCase):
    def test_command_locations(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = [root / p.lstrip("/") for p in vpn.SYSTEM_PATH.split(":")]
            for directory in paths:
                directory.mkdir(parents=True, exist_ok=True)
            for layout, manager in [("usr/sbin", "apt-get"), ("usr/bin", "pacman")]:
                with self.subTest(layout=layout):
                    for name in ("nmcli", "ip", "openconnect", manager):
                        directory = layout if name in ("openconnect", "ip") else "usr/bin"
                        exe = root / directory / name
                        exe.touch(mode=0o755)
                    with patch.object(vpn, "SYSTEM_PATH", os.pathsep.join(map(str, paths))), \
                            patch.dict(os.environ, PATH=str(root / "usr/bin")):
                        for name in ("openconnect", "ip"):
                            self.assertEqual(vpn.command(name), str(root / layout / name))
                        self.assertEqual(vpn.command("nmcli"), str(root / "usr/bin/nmcli"))
                        self.assertIn("apt install" if manager == "apt-get" else "pacman -S",
                                      vpn.install_hint())
                    (root / "usr/bin" / manager).unlink()

    def test_untrusted_path_is_ignored(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "openconnect").touch(mode=0o755)
            with patch.dict(os.environ, PATH=tmp), patch.object(vpn, "SYSTEM_PATH", tmp + "/missing"):
                self.assertIsNone(vpn.command("openconnect"))

    def test_setup_is_read_only(self):
        gtk = Mock()
        gtk.init_check.return_value = (True, [])
        with patch.object(vpn, "load_gtk", return_value=(gtk, None)), \
                patch.multiple(vpn, NM="/usr/bin/nmcli", OC="/usr/sbin/openconnect", IP="/sbin/ip"), \
                patch.object(Path, "is_file", return_value=True), \
                patch.object(vpn, "run") as run, redirect_stdout(io.StringIO()) as output:
            for protocol, expected in [(b"gp", 0), (b"anyconnect", 1)]:
                run.reset_mock()
                run.side_effect = [result(), result(PROFILE.replace(b"= gp", b"= " + protocol)), result(), result(b"1.46.0")]
                self.assertEqual(vpn.check_setup(), expected)
                self.assertEqual(run.call_args_list[0][0][0], [vpn.OC, "--protocol=gp", "--version"])
                for args, _ in run.call_args_list[1:]:
                    self.assertEqual(args[0][0], vpn.NM)
                    self.assertTrue("show" in args[0] or "status" in args[0])
            self.assertNotIn("cookie-flags", output.getvalue())

    def test_missing_profile_and_unavailable_service(self):
        for code, message in [(10, "No visible"), (1, "Cannot read NetworkManager")]:
            with patch.object(vpn, "run", return_value=result(code=code)):
                with self.assertRaisesRegex(vpn.Problem, message):
                    vpn.state()

    def test_login_and_disconnect(self):
        auth = b"COOKIE='test-cookie'\nFINGERPRINT='test-cert'\nHOST='192.0.2.1'\n"
        devices = b"eth0:ethernet:connected\nwlan0:wifi:connected\n"
        with patch.multiple(vpn, OC="/usr/sbin/openconnect", NM="/usr/bin/nmcli", IP="/sbin/ip"), \
                patch.object(vpn, "run") as run:
            run.side_effect = [
                result(PROFILE), result(), result(auth), result(devices),
                result(b'[{"dev":"wlan0"}]'), result(), result(PROFILE), result(ACTIVE),
                result(PROFILE), result(ACTIVE), result(), result(PROFILE), result(),
            ]
            self.assertEqual(vpn.connect("test", "test-password"), "activated")
            self.assertEqual(vpn.disconnect(), "inactive")
            calls = [args for args, _ in run.call_args_list]
            self.assertIn("--user=test", calls[2][0])
            self.assertIn("--passwd-on-stdin", calls[2][0])
            self.assertEqual(calls[2][0][-1], vpn.HOST)
            self.assertEqual(calls[2][1], b"test-password\n")
            self.assertEqual(calls[4][0], [vpn.IP, "-j", "route", "get", "192.0.2.1"])
            self.assertIn("wlan0", calls[5][0])
            self.assertIn(b"vpn.secrets.cookie:test-cookie", calls[5][1])
            self.assertIn("down", calls[10][0])
            for args in calls:
                self.assertNotIn("test-cookie", str(args[0]))
                self.assertNotIn("test-password", str(args[0]))

    def test_rejected_credentials_never_activate_tunnel(self):
        with patch.object(vpn, "run", side_effect=[result(PROFILE), result(), result(code=1)]) as run:
            with self.assertRaisesRegex(vpn.Problem, "credentials"):
                vpn.connect("test", "wrong-password")
            self.assertEqual(run.call_count, 3)
            self.assertIn("--authenticate", run.call_args[0][0])

    def test_bad_profile_or_service_failure_never_creates_or_authenticates(self):
        for info in (result(code=8), result(PROFILE + PROFILE),
                     result(PROFILE.replace(vpn.HOST.encode(), b"another.example.org")),
                     result(PROFILE.replace(b"= gp", b"= anyconnect"))):
            with self.subTest(info=info), patch.object(vpn, "run", return_value=info) as run:
                with self.assertRaises(vpn.Problem):
                    vpn.prepare_domain(vpn.HOST)
                with self.assertRaises(vpn.Problem):
                    vpn.connect("test", "some-password")
                self.assertEqual(run.call_count, 2)
                for args, _ in run.call_args_list:
                    self.assertIn("show", args[0])

    def test_registration_denied(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, XDG_DATA_HOME=tmp), \
                patch.object(vpn, "run", side_effect=[result(code=10), result(code=10), result(code=1)]):
            with self.assertRaisesRegex(vpn.Problem, "permission"):
                vpn.prepare_domain(vpn.HOST)

    def test_missing_ip_leaves_route_choice_to_networkmanager(self):
        with patch.object(vpn, "IP", None), patch.object(vpn, "run") as run:
            run.return_value = result(b"eth0:ethernet:connected\nwlan0:wifi:connected\n")
            self.assertEqual(vpn.choose_device({}), "")
            run.assert_called_once()

    def test_install_and_upgrade_in_private_data_directory(self):
        with tempfile.TemporaryDirectory(prefix="vpn test ") as tmp, \
                patch.dict(os.environ, XDG_DATA_HOME=tmp), redirect_stdout(io.StringIO()), \
                patch.object(vpn, "command", return_value="/usr/bin/gio"), \
                patch.object(vpn, "run") as run:
            glib = Mock()
            glib.get_user_special_dir.return_value = str(Path(tmp) / "Bureau")
            run.side_effect = [result(), result(code=1)]
            vpn.install(glib)
            vpn.install(glib)
            self.assertTrue(all(call[0][0][0] == "/usr/bin/gio" for call in run.call_args_list))
            run.side_effect = [result(code=10), result(code=10), result(), result(PROFILE), result(), result(b"1.46.0"),
                               result(PROFILE), result(), result(b"1.46.0")]
            with patch.object(vpn.uuid, "uuid4", return_value=UUID):
                self.assertEqual(vpn.prepare_domain(vpn.HOST), "inactive")
                self.assertEqual(vpn.prepare_domain(vpn.HOST), "inactive")
            receipt = Path(tmp) / "vpn-connect/created-profile.uuid"
            self.assertEqual(receipt.read_text().strip(), UUID)
            commands = [args[0] for args, _ in run.call_args_list]
            additions = [cmd for cmd in commands if "add" in cmd]
            self.assertEqual(len(additions), 1)
            add = additions[0]
            self.assertIn("gateway=" + vpn.HOST + ",protocol=gp", add[-1])
            self.assertIn("cookie-flags=2", add[-1])
            self.assertIn("user:" + vpn.pwd.getpwuid(os.geteuid()).pw_name, add)
            self.assertEqual(add[add.index("connection.autoconnect") + 1], "no")
            self.assertFalse(any("up" in cmd or "--authenticate" in cmd for cmd in commands))
            script = Path(tmp) / "vpn-connect/vpn-connect.py"
            launcher = Path(tmp) / "applications/vpn-connect.desktop"
            shortcut = Path(tmp) / "Bureau" / launcher.name
            self.assertIn("Name=VPN Connect", launcher.read_text().splitlines())
            self.assertNotIn("mjqe", launcher.read_text().lower())
            self.assertEqual(launcher.read_bytes(), shortcut.read_bytes())
            self.assertEqual(shortcut.stat().st_mode & 0o777, 0o700)
            self.assertEqual(commands[1][-3:], [str(shortcut), "metadata::trusted", "true"])
            self.assertEqual(script.read_bytes(), SCRIPT.read_bytes())
            self.assertIn(f'Exec=/usr/bin/python3 -I "{script}"', launcher.read_text())
            if shutil.which("desktop-file-validate"):
                subprocess.run(["desktop-file-validate", str(launcher), str(shortcut)], check=True)

    def test_unrelated_desktop_file_is_preserved(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, XDG_DATA_HOME=tmp), \
                patch.object(vpn, "run") as run:
            glib = Mock()
            glib.get_user_special_dir.return_value = tmp
            shortcut = Path(tmp) / "vpn-connect.desktop"
            shortcut.write_text("unrelated")
            with self.assertRaisesRegex(SystemExit, "unrelated"):
                vpn.install(glib)
            self.assertEqual(shortcut.read_text(), "unrelated")
            run.assert_not_called()


class RemovalTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        tmp = stack.enter_context(tempfile.TemporaryDirectory())
        self.glib = Mock()
        self.glib.get_user_special_dir.return_value = str(Path(tmp) / "Bureau")
        stack.enter_context(patch.dict(os.environ, XDG_DATA_HOME=tmp))
        stack.enter_context(patch.object(vpn, "NM", "/usr/bin/nmcli"))
        stack.enter_context(patch.object(vpn, "command", return_value=None))
        stack.enter_context(redirect_stdout(io.StringIO()))
        self.run = stack.enter_context(patch.object(vpn, "run"))
        self.script, self.menu, self.shortcut = vpn.install_paths(self.glib)
        self.receipt = self.script.parent / "created-profile.uuid"

    def install_new(self):
        self.run.side_effect = [result(code=10), result(code=10), result(), result(PROFILE), result(), result(b"1.46.0")]
        with patch.object(vpn.uuid, "uuid4", return_value=UUID):
            vpn.install(self.glib)
            vpn.prepare_domain(vpn.HOST)
        self.run.reset_mock()

    def test_rebrand_replaces_only_our_launchers_and_reuses_old_profile(self):
        old_app = self.script.parent.parent / "mjqe-vpn-gtk"
        old_app.mkdir()
        old_script = old_app / "mjqe-vpn.py"
        old_script.write_bytes(vpn.SCRIPT_HEADERS[-1] + b' GlobalProtect profile on Linux."""')
        old_record = old_app / "created-profile.uuid"
        old_record.write_text(UUID)
        old_menu = self.menu.with_name("mjqe-vpn-gui.desktop")
        old_shortcut = self.shortcut.with_name("mjqe-vpn-gui.desktop")
        for path in (old_menu, old_shortcut):
            path.parent.mkdir(parents=True)
            path.write_text("[Desktop Entry]\nName=MJQE VPN Connect\nX-MJQE-Gtk=1\n")
        vpn.install(self.glib)
        self.run.assert_not_called()
        for path in (old_menu, old_shortcut, old_script):
            self.assertFalse(path.exists())
        self.assertTrue(vpn.app_created(vpn.HOST, UUID))
        self.assertTrue(self.menu.exists())
        self.assertTrue(self.shortcut.exists())
        self.run.side_effect = [result(ACTIVE), result(code=10), result(PROFILE)]
        self.assertEqual(vpn.find_active_vpn(), (vpn.HOST, "activated", "wlan0"))
        self.assertEqual(self.run.call_args[0][0][-1], "MJQE-VPN")
        old_shortcut.write_text("Unrelated file")
        vpn.install(self.glib)
        vpn.uninstall(self.glib)
        self.assertEqual(old_shortcut.read_text(), "Unrelated file")
        self.assertEqual(old_record.read_text(), UUID)

    def test_uninstall_then_purge_by_recorded_uuid(self):
        self.install_new()
        vpn.uninstall(self.glib)
        self.run.assert_not_called()
        for file in (self.script, self.menu, self.shortcut):
            self.assertFalse(file.exists())
        self.assertTrue(self.receipt.exists())
        self.run.side_effect = [result(PROFILE), result(), result()]
        vpn.uninstall(self.glib, purge=True)
        self.assertEqual(self.run.call_args[0][0], [vpn.NM, "connection", "delete", "uuid", UUID])
        self.assertFalse(self.script.parent.exists())
        self.run.reset_mock()
        vpn.uninstall(self.glib, purge=True)
        self.run.assert_not_called()

    def test_existing_profile_legacy_launcher_and_unrelated_files_survive(self):
        self.menu.parent.mkdir(parents=True)
        original = "[Desktop Entry]\n" + vpn.LEGACY_EXEC + "\n"
        self.menu.write_text(original)
        self.run.return_value = result(PROFILE)
        vpn.install(self.glib)
        self.assertFalse(self.receipt.exists())
        self.run.reset_mock()
        self.shortcut.write_text("unrelated")
        vpn.uninstall(self.glib, purge=True)
        self.run.assert_not_called()
        self.assertEqual(self.menu.read_text(), original)
        self.assertEqual(self.shortcut.read_text(), "unrelated")
        self.assertFalse(self.script.parent.exists())

    def test_active_or_replaced_profile_stops_purge(self):
        self.install_new()
        for profile, active in [(PROFILE, ACTIVE), (PROFILE.replace(b"bce9", b"1111"), b"")]:
            self.run.side_effect = [result(profile), result(active)]
            with self.assertRaises(vpn.Problem):
                vpn.uninstall(self.glib, purge=True)
            self.assertTrue(self.script.exists())
            self.assertTrue(self.receipt.exists())
            self.assertTrue(self.menu.exists())

    def test_failed_delete_keeps_installation_for_retry(self):
        self.install_new()
        self.run.side_effect = [result(PROFILE), result(), result(code=7)]
        with self.assertRaisesRegex(vpn.Problem, "could not delete"):
            vpn.uninstall(self.glib, purge=True)
        self.assertTrue(self.receipt.exists())
        self.assertTrue(self.shortcut.exists())
        self.run.side_effect = [result(code=10), result(code=10)]
        vpn.uninstall(self.glib, purge=True)
        self.assertFalse(self.receipt.exists())
        self.assertFalse(self.shortcut.exists())

    def test_separate_domain_registration_login_and_purge(self):
        self.install_new()
        host = "vpn.example.org"
        ident = UUID.replace("bce9", "1111")
        custom = PROFILE.replace(vpn.HOST.encode(), host.encode()).replace(UUID.encode(), ident.encode())
        self.run.side_effect = [result(code=10), result(code=10), result(), result(custom), result(), result(b"1.46.0")]
        with patch.object(vpn.uuid, "uuid4", return_value=ident):
            self.assertEqual(vpn.prepare_domain(host), "inactive")
        add = self.run.call_args_list[2][0][0]
        self.assertIn("VPN Connect - " + host, add)
        self.assertIn("gateway=" + host + ",", add[-1])
        self.assertEqual(self.receipt.read_text().strip(), UUID)
        self.run.side_effect = [result(custom), result(), result(code=1)]
        with self.assertRaisesRegex(vpn.Problem, "credentials"):
            vpn.connect("user", "password", host)
        self.assertEqual(self.run.call_args[0][0][-1], host)
        self.run.reset_mock()
        self.run.side_effect = [result(PROFILE), result(), result(custom), result(), result(), result()]
        vpn.uninstall(self.glib, purge=True)
        deleted = [args[0][-1] for args, _ in self.run.call_args_list if "delete" in args[0]]
        self.assertCountEqual(deleted, [UUID, ident])
        self.assertFalse(self.script.parent.exists())


class StartupTests(unittest.TestCase):
    def test_active_default_profile_is_restored_with_no_network_changes(self):
        with patch.object(vpn, "run", side_effect=[result(ACTIVE), result(PROFILE)]) as run:
            self.assertEqual(vpn.find_active_vpn(), (vpn.HOST, "activated", "wlan0"))
            self.assertIn("--active", run.call_args_list[0][0][0])
            for args, _ in run.call_args_list:
                self.assertIn("show", args[0])

    def test_custom_domain_preferred_over_pending_connection(self):
        other = UUID.replace("bce9", "1111")
        rows = (f"{UUID}:activating:wlan0:MJQE-VPN\n"
                f"{other}:activated:eth0:VPN Connect - vpn.example.org\n").encode()
        custom = PROFILE.replace(UUID.encode(), other.encode()).replace(vpn.HOST.encode(), b"vpn.example.org")
        with patch.object(vpn, "run", side_effect=[result(rows), result(PROFILE), result(custom)]):
            self.assertEqual(vpn.find_active_vpn(), ("vpn.example.org", "activated", "eth0"))

    def test_ignore_unrelated_profiles_or_mismatched_uuid_and_gateway(self):
        with patch.object(vpn, "run", return_value=result(b"123:activated:wlan0:Home:WiFi\n")) as run:
            self.assertEqual(vpn.find_active_vpn(), ("", "domain", ""))
            run.assert_called_once()
        for profile in (PROFILE.replace(b"bce9", b"1111"), PROFILE.replace(vpn.HOST.encode(), b"other.org")):
            with patch.object(vpn, "run", side_effect=[result(ACTIVE), result(profile)]):
                self.assertEqual(vpn.find_active_vpn(), ("", "domain", ""))

    def test_reopen_shows_connection_and_disconnects_selected_domain(self):
        gtk, glib = Mock(), Mock()
        domain, user, password = Mock(), Mock(), Mock()
        gtk.Entry.side_effect = [domain, user, password]
        gtk.InputHints.NO_SPELLCHECK = 1
        gtk.InputHints.PRIVATE = 2
        buttons = {}
        gtk.Button.side_effect = lambda label: buttons.setdefault(label, Mock())
        glib.idle_add.side_effect = lambda func, *args: func(*args)
        host = "vpn.example.org"
        with patch.object(vpn.threading, "Thread", side_effect=lambda target, **kw: Mock(start=target)), \
                patch.object(vpn, "find_active_vpn", return_value=(host, "activated", "wlan0")), \
                patch.object(vpn, "prepare_domain") as prepare, patch.object(vpn, "connect") as login, \
                patch.object(vpn, "disconnect", return_value="inactive") as disconnect:
            vpn.window(gtk, glib)
            buttons["Next"].show.assert_not_called()
            buttons["Sign in and connect"].set_visible.assert_called_with(False)
            buttons["Disconnect"].set_visible.assert_called_with(True)
            domain.set_text.assert_called_with(host)
            prepare.assert_not_called()
            login.assert_not_called()
            disconnect.assert_not_called()
            buttons["Disconnect"].connect.call_args[0][1]()
            disconnect.assert_called_once_with(host)
            buttons["Sign in and connect"].set_visible.assert_called_with(True)


class DomainTests(unittest.TestCase):
    def test_domain_validation_and_normalization(self):
        self.assertEqual(vpn.domain_name(" HTTPS://VPN.Example.org:443/ "), "vpn.example.org")
        with patch.object(vpn, "run") as run:
            for value in ("", "http://vpn.example.org", "user@vpn.example.org", "vpn.example.org/path",
                          "--user=x", "bad..example.org", "1.2.3.4", "vpn.example.org,protocol=nc",
                          "vpn.example.org\nother", "a" * 64 + ".org"):
                with self.subTest(value=value), self.assertRaises(vpn.Problem):
                    vpn.prepare_domain(value)
            run.assert_not_called()

    def test_domain_screen_then_login_and_back(self):
        gtk, glib = Mock(), Mock()
        domain, user, password = Mock(), Mock(), Mock()
        gtk.Entry.side_effect = [domain, user, password]
        gtk.InputHints.NO_SPELLCHECK = 1
        gtk.InputHints.PRIVATE = 2
        boxes = [Mock() for _ in range(4)]
        gtk.Box.side_effect = boxes
        server, form = boxes[1:3]
        buttons = {}
        gtk.Button.side_effect = lambda label: buttons.setdefault(label, Mock())
        glib.idle_add.side_effect = lambda func, *args: func(*args)

        def click(label):
            buttons[label].connect.call_args[0][1]()

        with patch.object(vpn.threading, "Thread", side_effect=lambda target, **kw: Mock(start=target)), \
                patch.object(vpn, "find_active_vpn", return_value=("", "domain", "")), \
                patch.object(vpn, "prepare_domain", return_value="inactive") as prepare, \
                patch.object(vpn, "connect", return_value="inactive") as login:
            vpn.window(gtk, glib)
            gtk.Window.assert_called_once_with(title="VPN Connect")
            glib.set_application_name.assert_called_once_with("VPN Connect")
            domain.set_placeholder_text.assert_called_once_with("vpn.example.org")
            form.hide.assert_called()
            server.show.assert_called_once()
            prepare.assert_not_called()
            domain.get_text.return_value = "invalid"
            click("Next")
            prepare.assert_not_called()
            domain.get_text.return_value = "VPN.Example.org"
            click("Next")
            prepare.assert_called_once_with("vpn.example.org")
            login.assert_not_called()
            server.hide.assert_called()
            form.set_visible.assert_called_with(True)
            user.get_text.return_value = "alice"
            password.get_text.return_value = "example-password"
            click("Sign in and connect")
            login.assert_called_once_with("alice", "example-password", "vpn.example.org")
            user.set_text.reset_mock()
            password.set_text.reset_mock()
            click("Back")
            user.set_text.assert_called_once_with("")
            password.set_text.assert_called_once_with("")
            self.assertEqual(server.show.call_count, 2)
            prepare.side_effect = vpn.PrivateProfile("System-wide access required.")
            with patch.object(vpn, "allow_system_profile", return_value="inactive") as allow:
                click("Next")
                form.set_visible.assert_called_with(False)
                buttons["Allow all local users"].set_visible.assert_called_with(True)
                click("Back")
                allow.assert_not_called()
                click("Next")
                click("Allow all local users")
                allow.assert_called_once_with("vpn.example.org")
                form.set_visible.assert_called_with(True)
                login.assert_called_once()
            with patch.object(vpn, "state", return_value=(UUID, "activated", "wlan0")), \
                    patch.object(vpn, "disconnect") as disconnect:
                click("Refresh")
                buttons["Disconnect"].set_visible.assert_called_with(True)
                buttons["Close"].hide.assert_not_called()
                click("Close")
                gtk.Window.return_value.close.assert_called_once_with()
                disconnect.assert_not_called()


class ProfileAccessTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        tmp = stack.enter_context(tempfile.TemporaryDirectory())
        stack.enter_context(patch.dict(os.environ, XDG_DATA_HOME=tmp))
        self.plugin = Path(tmp) / "nm-openconnect-service.name"
        self.plugin.write_text("[VPN Connection]\nname=openconnect\n")
        stack.enter_context(patch.object(vpn, "PLUGIN_FILES", (self.plugin,)))
        self.run = stack.enter_context(patch.object(vpn, "run"))
        self.record = vpn.profile_record(vpn.HOST)
        self.record.parent.mkdir()
        self.record.write_text(UUID + "\n")

    def test_reinstalled_app_detects_private_profile_before_login(self):
        self.run.side_effect = [result(PROFILE), result(), result(b"1.58.1-3\n"), result(b"user:me\n")]
        with self.assertRaises(vpn.PrivateProfile):
            vpn.prepare_domain(vpn.HOST)
        for args, _ in self.run.call_args_list:
            self.assertTrue("show" in args[0] or "status" in args[0])

    def test_activation_failure_on_backported_restriction(self):
        auth = b"COOKIE='test-cookie'\nFINGERPRINT='test-cert'\nHOST='192.0.2.1'\n"
        failure = subprocess.CompletedProcess([], 4, b"",
            b"Error: Connection activation failed: The 'openconnect' plugin doesn't support private connections. test-cookie")
        self.run.side_effect = [result(PROFILE), result(), result(auth),
                                result(b"wlp0s20f3:wifi:connected\n"), failure]
        with self.assertRaises(vpn.PrivateProfile) as error:
            vpn.connect("test", "password")
        self.assertNotIn("test-cookie", str(error.exception))
        self.assertEqual(self.run.call_count, 5)

    def test_approved_change_only_clears_permissions_on_owned_uuid(self):
        self.run.side_effect = [result(PROFILE), result(), result(), result(PROFILE), result()]
        self.assertEqual(vpn.allow_system_profile(vpn.HOST), "inactive")
        self.assertEqual(self.run.call_args_list[2][0][0],
                         [vpn.NM, "connection", "modify", "uuid", UUID, "connection.permissions", ""])

    def test_no_change_to_active_unowned_or_replaced_profile(self):
        for record, active in [(UUID, ACTIVE), (UUID.replace("bce9", "1111"), b""), (None, b"")]:
            if record:
                self.record.write_text(record)
            else:
                self.record.unlink()
            self.run.side_effect = [result(PROFILE), result(active)]
            with self.assertRaises(vpn.Problem):
                vpn.allow_system_profile(vpn.HOST)
            self.assertFalse(any("modify" in args[0] for args, _ in self.run.call_args_list))

    def test_supported_plugin_or_shared_profile_needs_no_change(self):
        self.run.side_effect = [result(PROFILE), result(), result(b"1.58.1"), result(b"\n")]
        self.assertEqual(vpn.prepare_domain(vpn.HOST), "inactive")
        self.plugin.write_text("[VPN Connection]\nsupports-safe-private-file-access=true\n")
        self.run.side_effect = [result(PROFILE), result(), result(b"1.58.1")]
        self.assertEqual(vpn.prepare_domain(vpn.HOST), "inactive")
