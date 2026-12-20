# tests/platform/macos/test_macos_apple_devices.py
# Purpose: The Apple device grants (macos_seatbelt.APPLE_DEVICES, with what
#   harness.entries.broker._apple_device_launch gives a run that drives the person's iPhone or
#   iPad: gstack's ios-device) under the real Seatbelt jail on a Mac with Xcode: inside a jail
#   built by harness.platform.macos.macos_jail exactly as the broker builds it, `xcodebuild -version`,
#   `xcrun --find devicectl`, `xcrun devicectl list devices` (which runs and finds no device on a
#   runner, not denied), `swift --version`, an xcodebuild build of a tiny SwiftUI app and of
#   gstack's DebugBridge Swift package (as gstack-ios-qa-regen writes it) for
#   generic/platform=iOS with CODE_SIGNING_ALLOWED=NO, its DerivedData in the run's own home;
#   codesign with an identity in a keychain of the user's search list (on CI only, where a
#   keychain of the test's own is made: HASKAP_CI_KEYCHAIN=1); gstack's daemon port and the
#   device's StateServer port, and no other; and devicectl refused without the grant. Steps
#   that need a real device plugged in (install, launch, the tunnel's traffic) are not run.
# Used by: unittest (the macos-native workflow's own step and its native runtime tests); skips
#   off a Mac, without sandbox-exec or without an Xcode that has the iPhoneOS SDK.

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
import tempfile
import textwrap
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from harness.entries import broker
from harness.platform.macos import macos_jail, macos_seatbelt
from harness.runtime import jail

TEMPLATES = ROOT / "catalog_upstream" / "gstack" / "ios-qa" / "templates"
SHARED = ROOT / "adapters" / "_shared" / "injail"


def _xcode() -> str:
    if sys.platform != "darwin" or not os.path.isfile(macos_seatbelt.SANDBOX_EXEC):
        return ""
    try:
        got = subprocess.run(["xcrun", "--sdk", "iphoneos", "--show-sdk-path"],
                             check=False, capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return got.stdout.strip() if got.returncode == 0 else ""


IPHONE_SDK = _xcode()


# A tiny SwiftUI iOS app: one target, its Info.plist generated, no asset catalog.
def tiny_app(at: Path) -> None:
    (at / "Tiny").mkdir(parents=True)
    (at / "Tiny" / "TinyApp.swift").write_text(textwrap.dedent("""\
        import SwiftUI

        @main
        struct TinyApp: App {
            var body: some Scene { WindowGroup { Text("Hello from Haskap") } }
        }
    """))
    (at / "Tiny.xcodeproj").mkdir()
    o = "A00000000000000000000"
    (at / "Tiny.xcodeproj" / "project.pbxproj").write_text(textwrap.dedent(f"""\
        // !$*UTF8*$!
        {{
        	archiveVersion = 1;
        	classes = {{}};
        	objectVersion = 56;
        	objects = {{
        		{o}01 = {{isa = PBXBuildFile; fileRef = {o}02; }};
        		{o}02 = {{isa = PBXFileReference; lastKnownFileType = sourcecode.swift; path = TinyApp.swift; sourceTree = "<group>"; }};
        		{o}03 = {{isa = PBXFileReference; explicitFileType = wrapper.application; includeInIndex = 0; path = Tiny.app; sourceTree = BUILT_PRODUCTS_DIR; }};
        		{o}04 = {{isa = PBXGroup; children = ({o}05, {o}06, ); sourceTree = "<group>"; }};
        		{o}05 = {{isa = PBXGroup; children = ({o}02, ); path = Tiny; sourceTree = "<group>"; }};
        		{o}06 = {{isa = PBXGroup; children = ({o}03, ); name = Products; sourceTree = "<group>"; }};
        		{o}07 = {{isa = PBXSourcesBuildPhase; buildActionMask = 2147483647; files = ({o}01, ); runOnlyForDeploymentPostprocessing = 0; }};
        		{o}08 = {{isa = PBXNativeTarget; buildConfigurationList = {o}09; buildPhases = ({o}07, ); buildRules = (); dependencies = (); name = Tiny; productName = Tiny; productReference = {o}03; productType = "com.apple.product-type.application"; }};
        		{o}10 = {{isa = PBXProject; attributes = {{LastUpgradeCheck = 1500; }}; buildConfigurationList = {o}11; compatibilityVersion = "Xcode 14.0"; developmentRegion = en; hasScannedForEncodings = 0; knownRegions = (en, Base, ); mainGroup = {o}04; productRefGroup = {o}06; projectDirPath = ""; projectRoot = ""; targets = ({o}08, ); }};
        		{o}12 = {{isa = XCBuildConfiguration; buildSettings = {{GENERATE_INFOPLIST_FILE = YES; INFOPLIST_KEY_UILaunchScreen_Generation = YES; PRODUCT_BUNDLE_IDENTIFIER = org.haskap.tiny; PRODUCT_NAME = "$(TARGET_NAME)"; SWIFT_VERSION = 5.0; TARGETED_DEVICE_FAMILY = "1,2"; IPHONEOS_DEPLOYMENT_TARGET = 16.0; SDKROOT = iphoneos; CODE_SIGN_STYLE = Automatic; }}; name = Debug; }};
        		{o}13 = {{isa = XCBuildConfiguration; buildSettings = {{SDKROOT = iphoneos; IPHONEOS_DEPLOYMENT_TARGET = 16.0; }}; name = Debug; }};
        		{o}09 = {{isa = XCConfigurationList; buildConfigurations = ({o}12, ); defaultConfigurationIsVisible = 0; defaultConfigurationName = Debug; }};
        		{o}11 = {{isa = XCConfigurationList; buildConfigurations = ({o}13, ); defaultConfigurationIsVisible = 0; defaultConfigurationName = Debug; }};
        	}};
        	rootObject = {o}10;
        }}
    """))


# gstack's DebugBridge package as gstack-ios-qa-regen installs it (its install_file list).
def debug_bridge(at: Path) -> None:
    for name, rel in (("Package.swift.template", "Package.swift"),
                      ("StateServer.swift.template", "Sources/DebugBridgeCore/StateServer.swift"),
                      ("DebugBridgeManager.swift.template",
                       "Sources/DebugBridgeCore/DebugBridgeManager.swift"),
                      ("Bridges.swift.template", "Sources/DebugBridgeUI/Bridges.swift"),
                      ("DebugOverlay.swift.template", "Sources/DebugBridgeUI/DebugOverlay.swift"),
                      ("DebugBridgeTouch.m.template", "Sources/DebugBridgeTouch/DebugBridgeTouch.m"),
                      ("DebugBridgeTouch.h.template",
                       "Sources/DebugBridgeTouch/include/DebugBridgeTouch.h")):
        (at / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(TEMPLATES / name, at / rel)


@unittest.skipUnless(IPHONE_SDK, "needs macOS with sandbox-exec and Xcode's iPhoneOS SDK")
class AppleDevicesInTheJail(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Short, outside the user's home (which every jail hides), as a run's folders are.
        cls.base = Path(tempfile.mkdtemp(prefix="hxad-", dir="/tmp")).resolve()
        cls.work, cls.home, cls.tmp = (cls.base / n for n in ("work", "home", "tmp"))
        for d in (cls.work, cls.home, cls.tmp):
            d.mkdir()
        tiny_app(cls.work / "app")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.base, ignore_errors=True)
        # Each jail's own temporary and cache folders, as the broker removes them.
        for suffix in getattr(cls, "suffixes", []):
            for d in broker.apple_run_dirs(suffix):
                shutil.rmtree(d, ignore_errors=True)

    # Returns: (exit status, output) of ``argv`` in a jail as the broker builds one for a run that
    #   drives Apple devices (``grant`` False: the same jail without the Apple device grants).
    def jailed(self, argv, cwd=None, grant=True, timeout=1200):
        mounts = [jail.rw(self.work), jail.rw(self.home), jail.rw(self.tmp)]
        env = {"HOME": str(self.home), "TMPDIR": str(self.tmp) + "/", "LANG": "C.UTF-8",
               "PATH": "/usr/bin:/bin:/usr/sbin:/sbin"}
        if grant:
            more, given = broker._apple_device_launch(self.home, SHARED)
            type(self).suffixes = [*getattr(type(self), "suffixes", []),
                                   given[macos_seatbelt.RUN_DIRS_ENV]]
            mounts += more
            for k, v in given.items():
                env[k] = f"{v}:{env['PATH']}" if k == "PATH" else v
        mounts += [("--setenv", k, v) for k, v in env.items()]
        layout = jail.JailSpec(chdir=Path(cwd or self.work), mounts=tuple(mounts),
                               mac_grants=(f"{broker.APPLE_DEVICES_GRANT}:{env[macos_seatbelt.RUN_DIRS_ENV]}",)
                               if grant else ())
        made = macos_jail.build(layout, argv)
        try:
            got = subprocess.run(made.argv, check=False, env=made.setenv, capture_output=True, text=True,
                                 timeout=timeout, cwd=self.work)
        finally:
            made.close()
        out = got.stdout + "\n" + got.stderr
        if got.returncode != 0:
            print("\n".join(out.splitlines()[-60:]), file=sys.stderr)
        self.stdout = got.stdout
        return got.returncode, out

    def test_xcodebuild_version(self):
        code, out = self.jailed(["xcodebuild", "-version"])
        self.assertEqual(code, 0, out)
        self.assertIn("Xcode", out)

    def test_devicectl_is_found(self):
        code, out = self.jailed(["xcrun", "--find", "devicectl"])
        self.assertEqual(code, 0, out)
        self.assertTrue(self.stdout.strip().endswith("/devicectl"), out)

    def test_devicectl_lists_devices_through_coredevice(self):
        listing = self.work / "devices.json"
        code, out = self.jailed(["xcrun", "devicectl", "list", "devices", "--json-output",
                                 str(listing)])
        self.assertEqual(code, 0, out)
        import json

        self.assertIsInstance(json.loads(listing.read_text())["result"]["devices"], list)

    def test_devicectl_is_refused_without_the_grant(self):
        code, out = self.jailed(["xcrun", "devicectl", "list", "devices"], grant=False,
                                timeout=300)
        self.assertNotEqual(code, 0, out)

    def test_swift_version(self):
        code, out = self.jailed(["swift", "--version"])
        self.assertEqual(code, 0, out)
        self.assertIn("Swift version", out)

    def test_a_tiny_ios_app_builds_for_the_device(self):
        code, out = self.jailed(["xcodebuild", "-project", "Tiny.xcodeproj", "-scheme", "Tiny",
                                 "-destination", "generic/platform=iOS",
                                 "CODE_SIGNING_ALLOWED=NO", "build"], cwd=self.work / "app")
        self.assertEqual(code, 0, out)
        self.assertIn("BUILD SUCCEEDED", out)
        # Its DerivedData in the run's own home, never the person's.
        built = list((self.home / "Library/Developer/Xcode/DerivedData").glob(
            "Tiny-*/Build/Products/Debug-iphoneos/Tiny.app/Tiny"))
        self.assertEqual(len(built), 1, out)

    @unittest.skipUnless(TEMPLATES.is_dir(), "gstack's source is not restored")
    def test_gstacks_debug_bridge_package_builds_for_the_device(self):
        pkg = self.work / "DebugBridge"
        debug_bridge(pkg)
        code, out = self.jailed(["xcodebuild", "-scheme", "DebugBridge-Package", "-destination",
                                 "generic/platform=iOS", "CODE_SIGNING_ALLOWED=NO", "build"],
                                cwd=pkg)
        self.assertEqual(code, 0, out)
        self.assertIn("BUILD SUCCEEDED", out)
        # Its manifest's modules in the run's own cache, never the person's shared one.
        own = self.home / broker.APPLE_MODULE_CACHE
        self.assertTrue(own.is_dir() and any(own.rglob("*")), out)

    # Its tools' temporary and cache folders are its own (T/<suffix>, C/<suffix> inside this
    # user's), and the names Xcode's tools used to write beside the person's own files there are
    # out of its reach.
    def test_its_temporary_and_cache_folders_are_its_own(self):
        from harness.platform.macos import macos_seatbelt

        code, out = self.jailed(["/bin/sh", "-c", ("getconf DARWIN_USER_TEMP_DIR; "
                                 "getconf DARWIN_USER_CACHE_DIR")], timeout=120)
        self.assertEqual(code, 0, out)
        temp, cache = self.stdout.split()[:2]
        self.assertRegex(temp, r"/T/haskap-[0-9a-f]{12}/$")
        self.assertRegex(cache, r"/C/haskap-[0-9a-f]{12}/$")
        mine = subprocess.run(["getconf", "DARWIN_USER_TEMP_DIR"], check=False, capture_output=True,
                              text=True).stdout.strip()
        for name in ("swbuild.tmp.haskapprobe", "TemporaryItems/NSIRD_haskapprobe",
                     "dsymutil-haskapprobe", "xcrun_db"):
            at = Path(mine) / name
            # (xcrun's own tool cache may be there already, made by this user's xcrun.)
            before = at.stat().st_mtime_ns if at.exists() else None
            code, out = self.jailed(["/usr/bin/touch", str(at)], timeout=120)
            self.assertNotEqual(code, 0, name)
            self.assertEqual(at.stat().st_mtime_ns if at.exists() else None, before, name)
        self.assertTrue(macos_seatbelt.RUN_DIRS.fullmatch(Path(temp).name), temp)

    # The person's shared clang module cache (their own builds read it) is out of the jail's reach.
    def test_the_shared_module_cache_is_not_writable(self):
        cache = subprocess.run(["getconf", "DARWIN_USER_CACHE_DIR"], check=False, capture_output=True,
                               text=True).stdout.strip()
        shared = Path(cache) / "clang" / "ModuleCache"
        shared.mkdir(parents=True, exist_ok=True)
        code, out = self.jailed(["/usr/bin/touch", str(shared / "haskap-probe.pcm")], timeout=120)
        self.assertNotEqual(code, 0, out)
        self.assertFalse((shared / "haskap-probe.pcm").exists())

    @unittest.skipUnless(os.environ.get("HASKAP_CI_KEYCHAIN") == "1",
                         "makes a keychain in the user's search list: CI only")
    def test_codesign_signs_with_an_identity_of_the_users_keychains(self):
        real_home = os.path.realpath(os.path.expanduser("~"))
        kc = f"{real_home}/Library/Keychains/haskap-apple-test.keychain-db"
        made = self.base / "identity"
        made.mkdir()
        listed = subprocess.run(["security", "list-keychains", "-d", "user"],
                                capture_output=True, text=True, check=True).stdout
        before = [x.strip().strip('"') for x in listed.splitlines() if x.strip()]
        steps = [
            ["/usr/bin/openssl", "req", "-x509", "-newkey", "rsa:2048", "-keyout",
             str(made / "key.pem"), "-out", str(made / "cert.pem"), "-days", "2", "-nodes",
             "-subj", "/CN=Haskap Apple Test", "-addext", "extendedKeyUsage=codeSigning",
             "-addext", "keyUsage=critical,digitalSignature"],
            ["/usr/bin/openssl", "pkcs12", "-export", "-inkey", str(made / "key.pem"), "-in",
             str(made / "cert.pem"), "-out", str(made / "id.p12"), "-passout", "pass:pw"],
            ["security", "create-keychain", "-p", "pw", kc],
            ["security", "set-keychain-settings", kc],
            ["security", "unlock-keychain", "-p", "pw", kc],
            ["security", "import", str(made / "id.p12"), "-k", kc, "-P", "pw",
             "-T", "/usr/bin/codesign"],
            ["security", "set-key-partition-list", "-S", "apple-tool:,apple:,codesign:", "-s",
             "-k", "pw", kc],
            ["security", "list-keychains", "-d", "user", "-s", kc, *before],
        ]
        try:
            for step in steps:
                subprocess.run(step, capture_output=True, check=True)
            target = self.work / "signed"
            shutil.copyfile("/bin/ls", target)
            code, out = self.jailed(["codesign", "-f", "-s", "Haskap Apple Test", str(target)])
            self.assertEqual(code, 0, out)
            check = subprocess.run(["codesign", "-dvv", str(target)], check=False, capture_output=True,
                                   text=True)
            self.assertIn("Authority=Haskap Apple Test", check.stderr)
            # Without the grant the identity is not reachable.
            code, out = self.jailed(["codesign", "-f", "-s", "Haskap Apple Test", str(target)],
                                    grant=False)
            self.assertNotEqual(code, 0, out)
        finally:
            subprocess.run(["security", "list-keychains", "-d", "user", "-s", *before],
                           check=False, capture_output=True)
            subprocess.run(["security", "delete-keychain", kc], check=False, capture_output=True)

    # gstack's daemon listens on loopback 9099 and reaches the app's StateServer on port 9999 at
    # the device tunnel's address (here a listener of the test's own on ::1 stands for it); any
    # other port stays refused.
    def test_the_daemon_port_and_the_devices_port_and_no_other(self):
        servers = []
        for port in (9999, 9998):
            srv = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
            srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            srv.bind(("::1", port))
            srv.listen(4)
            servers.append(srv)

            def accept(s=srv):
                while True:
                    try:
                        c, _ = s.accept()
                    except OSError:
                        return
                    c.sendall(b"ok")
                    c.close()

            threading.Thread(target=accept, daemon=True).start()
        probe = textwrap.dedent("""\
            import socket, sys
            def reach(family, host, port):
                s = socket.socket(family, socket.SOCK_STREAM)
                s.settimeout(5)
                try:
                    s.connect((host, port)); return s.recv(2) == b"ok"
                except OSError:
                    return False
                finally:
                    s.close()
            srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            try:
                srv.bind(("127.0.0.1", 9099)); srv.listen(1); daemon = True
            except OSError as e:
                daemon = repr(e)
            cli = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            cli.settimeout(5)
            try:
                cli.connect(("127.0.0.1", 9099)); to_daemon = True
            except OSError as e:
                to_daemon = repr(e)
            print(daemon, to_daemon, reach(socket.AF_INET6, "::1", 9999),
                  reach(socket.AF_INET6, "::1", 9998))
        """)
        try:
            code, out = self.jailed([sys.executable, "-I", "-c", probe])
        finally:
            for srv in servers:
                srv.close()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.stdout.split(), ["True", "True", "True", "False"], out)


if __name__ == "__main__":
    unittest.main()
