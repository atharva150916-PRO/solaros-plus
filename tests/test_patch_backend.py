"""Feature updater security tests. Package-manager commands are always faked."""
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "rootfs/usr/lib/originos"))
from originos.patch_backend import (
    Backend, MAX_PACKAGE, PatchError, Paths, _SameOriginRedirect, fetch,
    https_origin, parse_checksum, parse_manifest,
)
from originos import patch_backend


class FakeCommands:
    def __init__(self):
        self.commands = []
        self.current = "0.2.0"
        self.metadata = {"Package": "solaros-desktop", "Version": "0.3.0", "Architecture": "all"}
        self.simulation_code = 0
        self.refresh_code = 0
        self.download_code = 0
        self.install_code = 0
        self.simulation_output = "Inst solaros-desktop [0.2.0] (0.3.0 local [all])\n"
        self.followup_simulation_output = None
        self.simulations = 0

    def __call__(self, command, **kwargs):
        self.commands.append(command)
        tool = Path(command[0]).name
        code, stdout = 0, ""
        if tool == "openssl" or (tool == "dpkg" and "--compare-versions" in command):
            return subprocess.run(command, **kwargs)
        if tool == "dpkg-query":
            stdout = "installed\n%s\n" % self.current
        elif tool == "dpkg" and "--print-architecture" in command:
            stdout = "amd64\n"
        elif tool == "dpkg-deb":
            stdout = self.metadata[command[-1]] + "\n"
        elif tool == "apt-get":
            if "--simulate" in command:
                self.simulations += 1
                code, stdout = self.simulation_code, (self.followup_simulation_output
                    if self.simulations > 1 and self.followup_simulation_output is not None else self.simulation_output)
            elif "update" in command:
                code = self.refresh_code
            elif "--download-only" in command:
                code = self.download_code
            else:
                code = self.install_code
                if not code:
                    self.current = self.metadata["Version"]
        else:
            raise AssertionError("Unexpected command: %r" % command)
        return subprocess.CompletedProcess(command, code, stdout, "")

    @property
    def installs(self):
        return [command for command in self.commands if Path(command[0]).name == "apt-get"
                and "install" in command and "--simulate" not in command and "--download-only" not in command]


class PatchTests(unittest.TestCase):
    def setUp(self):
        # The managed test container remaps '/' to nobody. Model the ownership
        # of a normal installed root filesystem while retaining real checks on
        # every injected config, state and ancestor inside this workspace.
        original_lstat = Path.lstat
        def lstat(path):
            result = original_lstat(path)
            if path == Path("/"):
                fields = list(result)
                fields[4] = 0
                return os.stat_result(fields)
            return result
        self.root_mapping = patch.object(Path, "lstat", lstat)
        self.root_mapping.start()
        # Trusted ancestors are required; /tmp is intentionally not used for
        # injected state/config paths because it is writable by other users.
        self.temp = tempfile.TemporaryDirectory(prefix="patch-tests-", dir=ROOT / "tests")
        self.directory = Path(self.temp.name)
        self.paths = Paths(self.directory / "channel.json", self.directory / "state")
        self.runner = FakeCommands()
        self.package = b"test Debian package bytes, metadata inspected by a fake"
        self.manifest = {"schema": 1, "package": "solaros-desktop", "version": "0.3.0",
                         "architecture": "all", "url": "https://updates.example.invalid/0.3.0.deb",
                         "sha256": hashlib.sha256(self.package).hexdigest(), "size": len(self.package)}
        self.raw = json.dumps(self.manifest, sort_keys=True).encode()
        self.network = {}
        self.events = []
        self.backend = Backend(self.paths, owner_uid=os.getuid(), runner=self.runner,
                               fetcher=self.fetcher, emit=lambda **event: self.events.append(event))

    def tearDown(self):
        self.temp.cleanup()
        self.root_mapping.stop()

    def configure(self):
        private = self.directory / "release-private.pem"
        public = self.directory / "release-public.pem"
        subprocess.run(["/usr/bin/openssl", "genpkey", "-algorithm", "ED25519", "-out", str(private)], check=True, capture_output=True)
        subprocess.run(["/usr/bin/openssl", "pkey", "-in", str(private), "-pubout", "-out", str(public)], check=True, capture_output=True)
        (self.directory / "manifest.json").write_bytes(self.raw)
        subprocess.run(["/usr/bin/openssl", "pkeyutl", "-sign", "-inkey", str(private), "-rawin", "-in", str(self.directory / "manifest.json"), "-out", str(self.directory / "manifest.json.sig")], check=True, capture_output=True)
        self.paths.config.write_text(json.dumps({"schema": 1, "manifest_url": "https://updates.example.invalid/manifest.json", "public_key": str(public)}))
        self.paths.config.chmod(0o600)
        self.network = {"https://updates.example.invalid/manifest.json": self.raw,
                        "https://updates.example.invalid/manifest.json.sig": (self.directory / "manifest.json.sig").read_bytes(),
                        self.manifest["url"]: self.package}

    def fetcher(self, url, limit, *, output=None, expected_size=None, progress=None):
        data = self.network[url]
        if len(data) > limit:
            raise PatchError("oversized fixture")
        if output is not None:
            output.write(data)
            if progress:
                progress(len(data))
            return b""
        return data

    def assert_no_install(self):
        self.assertEqual(self.runner.installs, [])

    def test_unconfigured_does_not_contact_network_or_run_commands(self):
        self.assertEqual(self.backend.check()["state"], "unconfigured")
        self.assertEqual(self.runner.commands, [])

    def test_valid_signed_download_then_install_rechecks_all_integrity(self):
        self.configure()
        self.assertEqual(self.backend.check()["state"], "available")
        self.assertEqual(self.backend.download()["state"], "downloaded")
        self.assert_no_install()
        self.assertEqual((self.paths.state / "release.deb").read_bytes(), self.package)
        self.assertEqual((self.paths.state / "release.deb").stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.backend.install()["state"], "completed")
        self.assertEqual(len(self.runner.installs), 1)
        self.assertNotIn("--no-download", self.runner.installs[0])
        self.assertIn("--no-remove", self.runner.installs[0])
        self.assertFalse((self.paths.state / "release.deb").exists())
        self.assertTrue(any(event["state"] == "verifying" for event in self.events))

    def test_tampered_manifest_signature_blocks_install(self):
        self.configure()
        self.network["https://updates.example.invalid/manifest.json"] = self.raw.replace(b"0.3.0", b"9.9.9")
        with self.assertRaisesRegex(PatchError, "signature is invalid"):
            self.backend.download()
        self.assert_no_install()
        self.assertFalse((self.paths.state / "release.deb").exists())

    def test_wrong_ed25519_key_rejected(self):
        self.configure()
        self.network["https://updates.example.invalid/manifest.json.sig"] = b"x" * 64
        with self.assertRaisesRegex(PatchError, "signature is invalid"):
            self.backend.check()
        self.assert_no_install()

    def test_wrong_key_type_rejected(self):
        self.configure()
        key = self.directory / "other-key.pem"
        subprocess.run(["/usr/bin/openssl", "genpkey", "-algorithm", "EC", "-pkeyopt", "ec_paramgen_curve:P-256", "-out", str(key)], check=True, capture_output=True)
        subprocess.run(["/usr/bin/openssl", "pkey", "-in", str(key), "-pubout", "-out", str(self.directory / "release-public.pem")], check=True, capture_output=True)
        with self.assertRaisesRegex(PatchError, "not an Ed25519"):
            self.backend.check()
        self.assert_no_install()

    def test_hash_mismatch_does_not_overwrite_previously_verified_download(self):
        self.configure()
        self.backend.download()
        self.network[self.manifest["url"]] = b"x" * len(self.package)
        with self.assertRaisesRegex(PatchError, "SHA256"):
            self.backend.download()
        self.assertEqual((self.paths.state / "release.deb").read_bytes(), self.package)
        self.assert_no_install()

    def test_saved_package_rehashed_before_install(self):
        self.configure()
        self.backend.download()
        (self.paths.state / "release.deb").write_bytes(b"x" * len(self.package))
        with self.assertRaisesRegex(PatchError, "SHA256"):
            self.backend.install()
        self.assert_no_install()

    def test_saved_receipt_signature_rechecked_before_install(self):
        self.configure()
        self.backend.download()
        saved = self.paths.state / "receipt.json"
        receipt = json.loads(saved.read_text())
        receipt["signature"] = "eA=="
        saved.write_text(json.dumps(receipt))
        with self.assertRaisesRegex(PatchError, "Ed25519 signature"):
            self.backend.install()
        self.assert_no_install()

    def test_wrong_package_metadata_never_installed(self):
        self.configure()
        self.runner.metadata["Package"] = "unrelated-root-script"
        with self.assertRaisesRegex(PatchError, "Only a compatible"):
            self.backend.download()
        self.assert_no_install()

    def test_manifest_metadata_must_match_real_deb(self):
        self.configure()
        self.runner.metadata["Version"] = "0.4.0"
        with self.assertRaisesRegex(PatchError, "does not match the signed"):
            self.backend.download()
        self.assert_no_install()

    def test_manual_matching_sha_is_explicit_local_install(self):
        package = self.directory / "provided.deb"
        package.write_bytes(self.package)
        result = self.backend.install_local(package, hashlib.sha256(self.package).hexdigest(), caller_uid=os.getuid())
        self.assertEqual(result["state"], "completed")
        self.assertEqual(len(self.runner.installs), 1)
        self.assertNotEqual(self.runner.installs[0][-1], str(package))
        self.assertEqual(package.read_bytes(), self.package)

    def test_manual_wrong_checksum_never_runs_package_manager(self):
        package = self.directory / "provided.deb"
        package.write_bytes(self.package)
        with self.assertRaisesRegex(PatchError, "companion SHA256"):
            self.backend.install_local(package, "0" * 64, caller_uid=os.getuid())
        self.assert_no_install()
        self.assertEqual(self.runner.commands, [])

    def test_manual_downgrade_and_reinstall_are_refused(self):
        package = self.directory / "provided.deb"
        package.write_bytes(self.package)
        for version in ("0.1.0", "0.2.0"):
            self.runner.metadata["Version"] = version
            with self.assertRaisesRegex(PatchError, "Downgrades and reinstalls"):
                self.backend.install_local(package, hashlib.sha256(self.package).hexdigest(), caller_uid=os.getuid())
        self.assert_no_install()

    def test_symlink_config_public_key_state_and_package_refused(self):
        self.configure()
        original = self.paths.config.read_bytes()
        alternate = self.directory / "alternate.json"
        alternate.write_bytes(original)
        self.paths.config.unlink()
        self.paths.config.symlink_to(alternate)
        with self.assertRaises((OSError, PatchError)):
            self.backend.config()
        self.paths.config.unlink()
        self.paths.config.write_bytes(original)
        public = self.directory / "release-public.pem"
        original_key = public.read_bytes()
        public.unlink()
        target = self.directory / "key-target.pem"
        target.write_bytes(original_key)
        public.symlink_to(target)
        with self.assertRaises((OSError, PatchError)):
            self.backend.config()
        self.paths.state.symlink_to(self.directory)
        with self.assertRaises(PatchError):
            with self.backend.locked():
                self.fail("symlinked state accepted")
        self.paths.state.unlink()
        package = self.directory / "provided.deb"
        package.symlink_to(target)
        with self.assertRaises((OSError, PatchError)):
            self.backend.install_local(package, hashlib.sha256(original_key).hexdigest(), caller_uid=os.getuid())
        self.assert_no_install()

    def test_writable_config_and_unsafe_lock_refused(self):
        self.configure()
        self.paths.config.chmod(0o666)
        with self.assertRaisesRegex(PatchError, "unsafe permissions"):
            self.backend.config()
        self.paths.config.chmod(0o600)
        self.paths.state.mkdir(mode=0o700)
        target = self.directory / "lock-target"
        target.write_bytes(b"")
        (self.paths.state / "lock").symlink_to(target)
        with self.assertRaises((OSError, PatchError)):
            with self.backend.locked():
                self.fail("unsafe lock accepted")

    def test_dependency_failure_never_starts_install(self):
        package = self.directory / "provided.deb"
        package.write_bytes(self.package)
        self.runner.simulation_code = 100
        with self.assertRaisesRegex(PatchError, "dependencies safely"):
            self.backend.install_local(package, hashlib.sha256(self.package).hexdigest(), caller_uid=os.getuid())
        self.assert_no_install()

    def test_removal_plan_refused_even_with_zero_exit(self):
        self.configure()
        self.backend.download()
        self.runner.simulation_output = "Remv solaros-desktop [0.2.0]\n"
        with self.assertRaisesRegex(PatchError, "remove installed packages"):
            self.backend.install()
        self.assert_no_install()

    def test_signed_dependency_download_precedes_offline_install_with_trust_guards(self):
        self.configure()
        self.backend.download()
        self.runner.simulation_output += "Inst systemd-timesyncd (252.39 Debian:stable [amd64])\n"
        self.assertEqual(self.backend.install()["state"], "completed")
        apt = [command for command in self.runner.commands if Path(command[0]).name == "apt-get"]
        self.assertEqual(len(apt), 5)
        self.assertEqual(apt[0][-1], "update")
        self.assertIn("APT::Update::Error-Mode=any", apt[0])
        self.assertIn("--simulate", apt[1])
        self.assertNotIn("--no-download", apt[1])
        self.assertIn("--download-only", apt[2])
        self.assertIn("--simulate", apt[3])
        self.assertIn("--no-download", apt[3])
        self.assertNotIn("--no-download", apt[4])
        self.assertTrue(Path(apt[4][-1]).is_absolute())
        self.assertIn("--yes", apt[4])
        for command in apt:
            for option in ("Acquire::AllowInsecureRepositories=false",
                           "Acquire::AllowDowngradeToInsecureRepositories=false",
                           "APT::Get::AllowUnauthenticated=false", "APT::Get::allow-Downgrades=false",
                           "APT::Get::allow-Remove-Essential=false", "Dpkg::Options::=--force-confold"):
                self.assertIn(option, command)
            self.assertFalse(any("Check-Valid-Until" in value or "Check-Date" in value
                                 or "Verify-Peer" in value or "Verify-Host" in value for value in command))
        self.assertTrue(all("--no-remove" in command for command in apt[1:]))
        self.assertTrue(any("Downloading required dependencies" in event.get("message", "") for event in self.events))

    def test_dependency_plan_annotations_are_accepted_through_install(self):
        self.configure()
        self.backend.download()
        self.runner.simulation_output = (
            "Inst solaros-desktop [0.2.0] (0.3.0 local-deb [all]) [systemd-timesyncd:amd64 ]\n"
            "Inst systemd-timesyncd (257.13-1~deb13u1 Debian:13/stable [amd64]) []\n"
            "Conf solaros-desktop (0.3.0 local-deb [all])\n")
        self.assertEqual(self.backend.install()["state"], "completed")
        self.assertEqual(self.runner.simulations, 2)
        self.assertEqual(len(self.runner.installs), 1)

    def test_changed_plan_architecture_is_refused_after_download(self):
        self.configure()
        self.backend.download()
        self.runner.simulation_output += "Inst dependency (1.0 Debian:13/stable [amd64]) []\n"
        self.runner.followup_simulation_output = self.runner.simulation_output.replace(
            "Debian:13/stable [amd64]", "Debian:13/stable [arm64]")
        with self.assertRaisesRegex(PatchError, "plan changed"):
            self.backend.install()
        self.assert_no_install()
        self.assertEqual(self.runner.simulations, 2)

    def test_refresh_failure_stops_before_plan_download_or_install_and_preserves_release(self):
        self.configure()
        self.backend.download()
        self.runner.refresh_code = 100
        with self.assertRaisesRegex(PatchError, "system date and time"):
            self.backend.install()
        self.assert_no_install()
        apt = [command for command in self.runner.commands if Path(command[0]).name == "apt-get"]
        self.assertEqual(len(apt), 1)
        self.assertTrue((self.paths.state / "release.deb").exists())
        self.assertTrue((self.paths.state / "receipt.json").exists())

    def test_dependency_download_failure_stops_before_install_and_preserves_release(self):
        self.configure()
        self.backend.download()
        self.runner.download_code = 100
        with self.assertRaisesRegex(PatchError, "download and verify"):
            self.backend.install()
        self.assert_no_install()
        self.assertEqual(self.runner.simulations, 1)
        self.assertTrue((self.paths.state / "release.deb").exists())
        self.assertTrue((self.paths.state / "receipt.json").exists())

    def test_dependency_downgrade_is_refused_before_downloading(self):
        self.configure()
        self.backend.download()
        self.runner.simulation_output += "Inst libsystemd0:amd64 [252.40] (252.39 Debian:stable [amd64])\n"
        with self.assertRaisesRegex(PatchError, "downgrade an installed package"):
            self.backend.install()
        self.assert_no_install()
        self.assertFalse(any("--download-only" in command for command in self.runner.commands))

    def test_changed_dependency_plan_is_refused_after_download(self):
        self.configure()
        self.backend.download()
        self.runner.followup_simulation_output = self.runner.simulation_output + "Inst unexpected (1.0 Debian:stable [amd64])\n"
        with self.assertRaisesRegex(PatchError, "plan changed"):
            self.backend.install()
        self.assert_no_install()
        self.assertEqual(self.runner.simulations, 2)

    def test_unreadable_missing_or_wrong_target_install_plan_is_refused(self):
        self.configure()
        self.backend.download()
        for output in ("Inst solaros-desktop broken\n", "Inst dependency (1.0 Debian:stable [amd64])\n",
                       "Inst solaros-desktop [0.2.0] (0.4.0 local [all])\n",
                       self.runner.simulation_output * 2):
            self.runner.simulation_output = output
            with self.subTest(output=output), self.assertRaises(PatchError):
                self.backend.install()
        self.assert_no_install()
        self.assertFalse(any("--download-only" in command for command in self.runner.commands))

    def test_dependency_download_progress_is_sanitized_and_failure_code_retained(self):
        class FakeApt:
            def __init__(self):
                self.stdout = io.StringIO(
                    "dlstatus:1:37.9:https://user:secret@example.invalid/private\n"
                    "dlstatus:1:101:invalid\ndlstatus:1:nan:invalid\n"
                    "a package-manager diagnostic containing secret\n")
            def __enter__(self):
                return self
            def __exit__(self, *args):
                pass
            def wait(self):
                return 100

        self.backend._custom_runner = False
        with patch("originos.patch_backend.subprocess.Popen", return_value=FakeApt()) as popen:
            code = self.backend._apt(["/usr/bin/apt-get", "--download-only", "install", "/private/release.deb"],
                                     state="preparing", message="Downloading required dependencies…")
        self.assertEqual(code, 100)
        self.assertEqual([event["progress"] for event in self.events], [0, 37])
        self.assertNotIn("secret", json.dumps(self.events))
        self.assertIn("APT::Status-Fd=1", popen.call_args.args[0])
        self.assertEqual(popen.call_args.kwargs["env"], patch_backend.ENV)
        self.assertEqual(popen.call_args.kwargs["cwd"], "/")
        self.assertEqual(popen.call_args.kwargs["stdin"], subprocess.DEVNULL)

    def test_apt_failure_does_not_report_success_or_delete_recovery_artifact(self):
        self.configure()
        self.backend.download()
        self.runner.install_code = 100
        with self.assertRaisesRegex(PatchError, "partially installed"):
            self.backend.install()
        self.assertTrue((self.paths.state / "release.deb").exists())
        self.assertTrue((self.paths.state / "receipt.json").exists())

    def test_install_refuses_release_from_changed_channel_origin(self):
        self.configure()
        self.backend.download()
        config = json.loads(self.paths.config.read_text())
        config["manifest_url"] = "https://other.example.invalid/manifest.json"
        self.paths.config.write_text(json.dumps(config))
        with self.assertRaisesRegex(PatchError, "configured origin"):
            self.backend.install()
        self.assert_no_install()

    def test_disconnected_progress_pipe_does_not_interrupt_install_or_final_verification(self):
        self.configure()
        self.backend.download()
        backend = self.backend
        runner = self.runner
        original_popen = subprocess.Popen

        class DisconnectingOutput:
            def __init__(self):
                self.disconnected = False
                self.writes_after_disconnect = 0
            def write(self, value):
                if self.disconnected:
                    self.writes_after_disconnect += 1
                    raise BrokenPipeError()
                return len(value)
            def flush(self):
                if self.disconnected:
                    raise BrokenPipeError()

        output = DisconnectingOutput()

        class FakeApt:
            def __init__(self):
                self.stdout = io.StringIO("pmstatus:solaros-desktop:50:Applying\npmstatus:solaros-desktop:90:Finishing\n")
                self.waited = False
                self.context_error = None
            def __enter__(self):
                # Model the GUI disappearing after APT has begun installation.
                output.disconnected = True
                return self
            def __exit__(self, kind, value, traceback):
                self.context_error = kind
            def wait(self):
                self.waited = True
                runner.current = "0.3.0"
                return 0

        class SuccessfulPreparation:
            def __init__(self):
                self.stdout = io.StringIO("")
            def __enter__(self):
                return self
            def __exit__(self, *args):
                pass
            def wait(self):
                return 0

        process = FakeApt()
        def popen(command, **kwargs):
            if command[0] == "/usr/bin/apt-get":
                if "update" in command or "--download-only" in command:
                    return SuccessfulPreparation()
                return process
            return original_popen(command, **kwargs)
        def backend_factory(*, emit):
            backend.emit = emit
            backend._custom_runner = False
            return backend

        with patch("originos.patch_backend.Backend", side_effect=backend_factory), patch("originos.patch_backend.subprocess.Popen", side_effect=popen), patch("originos.patch_backend.os.geteuid", return_value=0), patch("originos.patch_backend.sys.stdout", output):
            result = patch_backend.main(["install"])

        self.assertEqual(result, 0)
        self.assertTrue(process.waited)
        self.assertIsNone(process.context_error)
        self.assertEqual(output.writes_after_disconnect, 1)
        # This query follows wait(), proving the expected installed version is
        # still checked after losing the progress client.
        self.assertEqual(Path(runner.commands[-1][0]).name, "dpkg-query")
        self.assertEqual(runner.current, "0.3.0")
        self.assertFalse((self.paths.state / "receipt.json").exists())
        self.assertFalse((self.paths.state / "release.deb").exists())


class ParsingTests(unittest.TestCase):
    def setUp(self):
        self.manifest = {"schema": 1, "package": "solaros-desktop", "version": "0.3.0", "architecture": "all",
                         "url": "https://updates.example.invalid/release.deb", "sha256": "a" * 64, "size": 123}

    def test_manifest_rejects_malformed_unbounded_or_unexpected_fields(self):
        for key, value in (("schema", True), ("package", "other"), ("version", "--evil"),
                           ("architecture", "../amd64"), ("sha256", "z" * 64), ("size", True),
                           ("size", MAX_PACKAGE + 1), ("size", 0), ("url", "http://insecure/release.deb")):
            with self.subTest(key=key, value=value):
                data = dict(self.manifest, **{key: value})
                with self.assertRaises(PatchError):
                    parse_manifest(json.dumps(data).encode())
        with self.assertRaises(PatchError):
            parse_manifest(b'{"schema":1,"schema":1}')
        with self.assertRaises(PatchError):
            parse_manifest(json.dumps(dict(self.manifest, script="https://evil.invalid/install.sh")).encode())

    def test_url_rejects_unsafe_schemes_credentials_fragments_and_whitespace(self):
        for url in ("http://example.invalid/a", "file:///etc/passwd", "https://user:pass@example.invalid/a",
                    "https://example.invalid/a#fragment", "https://example.invalid/a\nHeader:x", "https://example.invalid:bad/a"):
            with self.subTest(url=url), self.assertRaises(PatchError):
                https_origin(url)

    def test_checksum_filename_binding_and_exact_single_line(self):
        digest = "a" * 64
        self.assertEqual(parse_checksum((digest + "  release.deb\n").encode(), "release.deb"), digest)
        self.assertEqual(parse_checksum((digest + " *release.deb\n").encode(), "release.deb"), digest)
        self.assertEqual(parse_checksum(digest.encode(), "release.deb"), digest)
        for raw in ((digest + "  another.deb\n").encode(), (digest + "\n" + digest).encode(), b"not a checksum"):
            with self.assertRaises(PatchError):
                parse_checksum(raw, "release.deb")

    def test_cross_origin_and_tls_downgrade_redirects_refused(self):
        handler = _SameOriginRedirect(("updates.example.invalid", 443))
        for newurl in ("http://updates.example.invalid/a", "https://evil.example.invalid/a"):
            with self.assertRaises(PatchError):
                handler.redirect_request(None, None, 302, "", {}, newurl)

    def test_http_body_limit_and_truncation_checked_without_real_network(self):
        class Response:
            headers = {}
            def __init__(self): self.data = b"oversized body"
            def __enter__(self): return self
            def __exit__(self, *args): pass
            def geturl(self): return "https://updates.example.invalid/a"
            def read(self, count):
                result, self.data = self.data[:count], self.data[count:]
                return result
        class Opener:
            def open(self, *args, **kwargs): return Response()
        with patch("originos.patch_backend.build_opener", return_value=Opener()):
            with self.assertRaisesRegex(PatchError, "exceeds"):
                fetch("https://updates.example.invalid/a", 5)
            with self.assertRaisesRegex(PatchError, "incomplete"):
                fetch("https://updates.example.invalid/a", 100, expected_size=99)


if __name__ == "__main__":
    unittest.main()
