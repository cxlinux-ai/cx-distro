# SPDX-License-Identifier: BUSL-1.1
"""Exercise recovery boundaries with a fake package database and command runner."""
import contextlib
import io
import os
from pathlib import Path
import runpy
import subprocess
import tempfile
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / "apt/scripts/recover-install.py"
main = runpy.run_path(str(SCRIPT))["main"]
BASE = "base\tamd64\t1\tinstalled\n"
UNMET = "The following packages have unmet dependencies:\n demo : Depends: extra (= 2) but 3 is to be installed\n"
PLAN = "Inst extra (2 local [all])\nInst demo (1.2 local [amd64])\nConf extra (2 local [all])\n"
EXTRA = "extra\tall\t2\tinstalled\n"
DEMO = "demo\tamd64\t1.2\tinstalled\n"


@unittest.skipUnless(os.name == "posix", "Debian installer")
class RecoveryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name) / "state"
        self.mirror = Path(tmp.name) / "backup.list"
        self.mirror.write_text("deb https://mirror.example.invalid/debian stable main\n")
        self.mirror.chmod(0o600)
        self.uid = 0
        self.audit = ""
        self.db = BASE
        self.plan = PLAN
        self.errors = {}
        self.metadata = "Package: demo\nVersion: 1.2\nDepends: liba,\n extra (= 2)\n"
        self.policy = "extra:\n  Candidate: 3\n  Version table:\n     3 500\n     2 500\n"
        self.partial = None
        self.change_during_fetch = False
        self.commands = []

    def command(self, cmd, **kwargs):
        cmd = list(map(str, cmd))
        self.assertFalse(kwargs.get("shell"))
        self.assertEqual(kwargs["env"]["LC_ALL"], "C")
        text = ""
        if cmd[0] == "dpkg-query":
            phase, text = "status", self.db
        elif cmd[0] == "dpkg" and "--audit" in cmd:
            phase, text = "audit", self.audit
        elif cmd[0] == "apt-cache":
            if "show" in cmd:
                self.assertIn("--no-all-versions", cmd)
                self.assertIn(cmd[-1], ("demo", "demo=1.2"))
                phase, text = "metadata", self.metadata
            else:
                self.assertEqual(cmd[-2:], ["policy", "extra"])
                phase, text = "policy", self.policy
        elif cmd[0] == "apt-get":
            self.assertNotIn("--allow-unauthenticated", cmd)
            for arg in cmd:
                if arg.startswith(("Dir::Cache::archives=", "Dir::State::lists=")):
                    directory = Path(arg.split("=", 1)[1])
                    self.assertEqual(directory.stat().st_mode & 0o777, 0o711)
            if "update" in cmd:
                phase = "update"
                for arg in cmd:
                    if arg.startswith("Dir::Etc::sourcelist="):
                        source = Path(arg.split("=", 1)[1])
                        self.assertEqual(source.read_bytes(), self.mirror.read_bytes())
                        self.assertEqual(source.stat().st_mode & 0o777, 0o600)
                self.assertIn("--error-on=any", cmd)
                self.assertTrue(any("Dir::State::lists=" in item for item in cmd))
            else:
                self.assertIn("--no-install-recommends", cmd)
                self.assertIn("APT::Install-Suggests=false", cmd)
                policy = Path(cmd[cmd.index("-c") + 1]).read_text()
                self.assertIn("#clear APT::Install-Recommends-Sections;", policy)
                self.assertEqual("#clear APT::Install::Post-Invoke-Success;" in policy, "--simulate" in cmd)
                self.assertIn("--no-remove", cmd)
                self.assertIn("--no-upgrade", cmd)
                if "--simulate" in cmd:
                    phase, text = "plan", self.plan
                elif "--download-only" in cmd:
                    phase = "fetch"
                    if self.change_during_fetch:
                        self.db += "elsewhere\tall\t4\tinstalled\n"
                else:
                    self.assertIn("--no-download", cmd)
                    self.assertIn("demo=1.2", cmd)
                    phase = "apply"
                    self.db += self.partial if self.partial is not None else EXTRA + DEMO
        elif cmd[0] == "dpkg" and "--purge" in cmd:
            phase = "preview-undo" if "--no-act" in cmd else "undo"
            self.assertNotIn("base", cmd)
            self.assertFalse(any(x.startswith("--force") for x in cmd))
        else:
            self.fail(f"unexpected command: {cmd}")

        self.commands.append((phase, cmd))
        error = self.errors[phase].pop(0) if self.errors.get(phase) else ""
        if phase == "undo" and not error:
            self.db = BASE
        return subprocess.CompletedProcess(cmd, 100 if error else 0, text + error, "")

    def invoke(self, *argv):
        self.commands.clear()
        stream = io.StringIO()
        with (patch.dict(main.__globals__, is_root=lambda: self.uid == 0),
              patch("subprocess.run", side_effect=self.command),
              contextlib.redirect_stdout(stream), contextlib.redirect_stderr(stream)):
            rc = main(list(argv), state_dir=self.state)
        self.log = stream.getvalue()
        self.phases = [name for name, _ in self.commands]
        return rc

    def test_default_only_previews(self):
        self.uid = 1000
        self.assertEqual(self.invoke("demo"), 0)
        self.assertIn("demo", self.log)
        self.assertNotIn("fetch", self.phases)
        self.assertNotIn("apply", self.phases)
        self.assertFalse(self.state.exists())

    def test_apply_requires_root(self):
        self.uid = 1000
        self.assertNotEqual(self.invoke("demo", "--apply"), 0)
        self.assertEqual(self.commands, [])

    def test_install_is_pinned_and_verified(self):
        self.assertEqual(self.invoke("demo=1.2", "--apply"), 0, self.log)
        self.assertEqual(self.db, BASE + EXTRA + DEMO)
        self.assertLess(self.phases.index("fetch"), self.phases.index("apply"))
        self.assertEqual(self.phases.count("apply"), 1)
        self.assertNotIn("undo", self.phases)
        self.assertEqual(self.invoke("demo", "--apply"), 0)
        self.assertNotIn("apply", self.phases)
        self.assertNotEqual(self.invoke("demo=2.0", "--apply"), 0)
        self.assertNotIn("apply", self.phases)

    def test_dependency_refresh_is_remembered(self):
        self.errors["plan"] = ["E: Unmet dependencies"]
        self.assertEqual(self.invoke("demo", "--apply"), 0, self.log)
        self.assertEqual(self.phases.count("update"), 1)
        self.db = BASE
        self.assertEqual(self.invoke("demo", "--apply"), 0)
        self.assertLess(self.phases.index("update"), self.phases.index("plan"))

    def test_exact_dependency_repair_keeps_a_single_mutating_plan(self):
        self.errors["plan"] = [UNMET]
        self.assertEqual(self.invoke("demo", "--apply"), 0, self.log)
        self.assertEqual(self.phases.count("metadata"), 1)
        self.assertEqual(self.phases.count("policy"), 1)
        self.assertEqual(self.phases.count("apply"), 1)
        self.assertNotIn("update", self.phases)
        self.assertIn("Unmet dependency: extra", self.log)
        requests = [cmd[cmd.index("install")+1:] for _, cmd in self.commands if "install" in cmd]
        self.assertEqual(requests, [["demo"]] + [["demo=1.2", "extra=2"]] * 4)

    def test_dependency_repair_can_be_previewed_without_state(self):
        self.uid = 1000
        self.errors["plan"] = [UNMET]
        self.assertEqual(self.invoke("demo=1.2"), 0, self.log)
        self.assertFalse(self.state.exists())
        self.assertNotIn("apply", self.phases)
        self.assertNotIn("fetch", self.phases)
        self.assertEqual(self.phases.count("plan"), 2)

    def test_dependency_must_be_unique_required_exact_and_permitted(self):
        valid = self.metadata
        for record in (valid.replace("extra (= 2)", "extra (>= 2)"),
                       valid.replace("extra (= 2)", "extra (= 2) | other"),
                       valid.replace("Depends:", "Suggests:"),
                       valid.replace("Package: demo", "Package: unrelated"),
                       valid.replace("Version: 1.2", "Version: 2"),
                       valid.replace("Version: 1.2", "Version: unknown"),
                       valid + "\n" + valid):
            with self.subTest(record=record):
                self.metadata = record
                self.errors["plan"] = [UNMET]
                self.assertNotEqual(self.invoke("demo=1.2"), 0)
                self.assertEqual(self.phases.count("plan"), 1)
                self.assertNotIn("policy", self.phases)
        self.metadata = valid
        for priority in ("0", "-1"):
            self.policy = f"extra:\n  Version table:\n     2 {priority}\n"
            self.errors["plan"] = [UNMET]
            self.assertNotEqual(self.invoke("demo=1.2"), 0)
            self.assertIn("policy", self.phases)
            self.assertEqual(self.phases.count("plan"), 1)

    def test_no_dependency_repair_from_existing_multiple_or_unrelated_names(self):
        for reason in (UNMET.replace("extra", "base"), UNMET.replace("extra", "demo"),
                       UNMET + "  Depends: something-else\n", UNMET.replace("extra", "extra:arm64")):
            self.errors["plan"] = [reason]
            self.assertNotEqual(self.invoke("demo"), 0)
            self.assertNotIn("metadata", self.phases)
        self.errors["plan"] = [UNMET.replace("extra", "unknown")]
        self.assertNotEqual(self.invoke("demo"), 0)
        self.assertNotIn("policy", self.phases)
        self.assertEqual(self.phases.count("plan"), 1)

    def test_dependency_repair_is_bounded_and_rechecks_both_versions(self):
        self.errors["plan"] = [UNMET, UNMET]
        self.assertNotEqual(self.invoke("demo"), 0)
        self.assertEqual(self.phases.count("plan"), 2)
        self.errors["plan"] = [UNMET]
        self.plan = PLAN.replace("extra (2", "extra (3")
        self.assertNotEqual(self.invoke("demo", "--apply"), 0)
        self.assertNotIn("fetch", self.phases)
        self.assertNotIn("apply", self.phases)

    def test_repaired_plan_rollback_verifies_both_packages(self):
        self.errors["plan"] = [UNMET]
        self.errors["apply"] = ["post-installation script failed"]
        self.assertNotEqual(self.invoke("demo", "--apply"), 0)
        self.assertEqual(self.phases.count("apply"), 1)
        cmd = next(cmd for phase, cmd in self.commands if phase == "undo")
        self.assertEqual(cmd[-2:], ["demo", "extra"])
        self.assertEqual(self.db, BASE)
        self.assertEqual((self.state / "demo.refresh").read_text().strip(), "package maintainer script failed")

    def test_failure_category_changes_cache_policy_without_persisting_urls(self):
        self.errors["fetch"] = ["Hash Sum mismatch for https://example.test/file"] * 2
        self.assertNotEqual(self.invoke("demo", "--apply"), 0)
        marker = self.state / "demo.refresh"
        self.assertEqual(marker.read_bytes(), b"checksum\n")
        self.assertEqual(self.invoke("demo", "--apply"), 0)
        self.assertLess(self.phases.index("update"), self.phases.index("plan"))
        self.assertIn("Acquire::https::No-Cache=true", next(c for phase, c in self.commands if phase == "update"))
        self.db = BASE
        self.errors["plan"] = ["Unmet dependencies"]
        self.assertNotEqual(self.invoke("demo", "--apply"), 0)
        self.assertEqual(self.phases.count("plan"), 1)
        self.assertEqual(marker.read_bytes(), b"dependencies\n")
        self.assertEqual(self.invoke("demo", "--apply"), 0)
        self.assertLess(self.phases.index("update"), self.phases.index("plan"))
        self.assertNotIn("Acquire::https::No-Cache=true", next(c for phase, c in self.commands if phase == "update"))

    def test_history_does_not_relax_trust_or_skip_the_primary_on_unknown_content(self):
        self.errors["fetch"] = ["Signature invalid for https://example.test/file"]
        self.assertNotEqual(self.invoke("demo", "--apply"), 0)
        marker = self.state / "demo.refresh"
        self.assertEqual(marker.read_bytes(), b"trust\n")
        for content in (b"trust", b"unsupported", b"\xff", b""):
            marker.write_bytes(content)
            self.errors["fetch"] = ["NO_PUBKEY"]
            self.assertNotEqual(self.invoke("demo", "--apply", "--fallback", str(self.mirror)), 0)
            self.assertNotIn("update", self.phases)
            self.assertEqual(self.phases.count("fetch"), 1)
            self.assertNotIn("apply", self.phases)

    def test_checksum_retries_use_clean_archives_then_supplied_mirror(self):
        self.errors["fetch"] = ["Hash Sum mismatch"] * 2
        self.assertEqual(self.invoke("demo", "--apply", "--fallback", str(self.mirror)), 0, self.log)
        attempts = [cmd for phase, cmd in self.commands if phase == "fetch"]
        caches = [next(v for v in cmd if v.startswith("Dir::Cache::archives=")) for cmd in attempts]
        self.assertEqual(len(set(caches)), 3)
        self.assertFalse(any(Path(c.split("=", 1)[1]).exists() for c in caches))
        self.assertTrue(any(arg.endswith("/alternative.list") for arg in attempts[-1]))
        self.assertEqual(self.phases.count("apply"), 1)

    def test_uri_or_package_name_is_not_a_trust_diagnostic(self):
        self.errors["fetch"] = [
            "Get:1 https://mirror.test stable/main all ca-certificates\n"
            "E: Failed to fetch https://certificates.test/ca-certificates_1.deb  404 Not Found",
        ]
        self.assertEqual(self.invoke("demo", "--apply"), 0, self.log)
        self.assertIn("Failed at cached: download", self.log)
        self.assertEqual(self.phases.count("fetch"), 2)
        self.assertNotIn("mirror.test", self.log)

    def test_real_trust_diagnostics_outrank_retryable_fetch_errors(self):
        for reason in ("Certificate verification failed", "bad signature", "NO_PUBKEY", "Invalid certificates"):
            with self.subTest(reason=reason):
                self.errors["fetch"] = [f"E: Failed to fetch https://test.invalid/pkg  {reason}"]
                self.assertNotEqual(self.invoke("demo", "--apply"), 0)
                self.assertIn("Install stopped: trust", self.log)
                self.assertNotIn("update", self.phases)

    def test_marker_and_directories_with_different_umasks(self):
        previous = os.umask(0o002)
        try:
            self.errors["plan"] = ["Unmet dependencies"] * 2
            self.assertNotEqual(self.invoke("demo", "--apply"), 0)
            self.assertEqual((self.state / "demo.refresh").stat().st_mode & 0o777, 0o600)
            os.umask(0o077)
            self.assertEqual(self.invoke("demo", "--apply"), 0, self.log)
            self.assertLess(self.phases.index("update"), self.phases.index("plan"))
        finally:
            os.umask(previous)

    def test_exhausted_network_retries_never_install(self):
        self.errors["fetch"] = ["Failed to fetch https://user:secret@example.test/private"] * 4
        self.assertNotEqual(self.invoke("demo", "--apply"), 0)
        self.assertEqual(self.phases.count("fetch"), 2)
        self.assertNotIn("apply", self.phases)
        self.assertNotIn("secret", self.log)
        for path in self.state.iterdir():
            self.assertNotIn(b"secret", path.read_bytes())

    def test_trust_lock_disk_and_unknown_failures_stop(self):
        for message in ("NO_PUBKEY 123", "certificate verification failed", "could not get lock",
                        "No space left on device", "unexpected failure"):
            with self.subTest(message=message):
                self.errors["fetch"] = [message]
                self.assertNotEqual(self.invoke("demo", "--apply", "--fallback", str(self.mirror)), 0)
                self.assertEqual(self.phases.count("fetch"), 1)
                self.assertNotIn("apply", self.phases)

    def test_dangerous_or_ambiguous_plans_are_blocked(self):
        for line in ("Remv base", "Inst base [1] (2 local [amd64])", "Inst base (2 local [amd64])",
                     "Inst demo:i386 (1.2 local [i386])", "Conf base (1 local [amd64])", "Inst broken"):
            with self.subTest(line=line):
                self.plan = PLAN + line + "\n"
                self.assertNotEqual(self.invoke("demo", "--apply"), 0)
                self.assertNotIn("apply", self.phases)

    def test_unresolved_target_or_wrong_version(self):
        for self.plan in ("", PLAN.replace("1.2", "1.4")):
            self.assertNotEqual(self.invoke("demo=1.2", "--apply"), 0)
            self.assertNotIn("apply", self.phases)

    def test_dirty_dpkg_database_rejected(self):
        self.audit = "broken packages"
        self.assertNotEqual(self.invoke("demo", "--apply"), 0)
        self.assertNotIn("apply", self.phases)

    def test_package_state_drift_before_apply(self):
        self.change_during_fetch = True
        self.assertNotEqual(self.invoke("demo", "--apply"), 0)
        self.assertNotIn("apply", self.phases)
        self.assertNotIn("undo", self.phases)

    def test_partial_install_rolls_back_new_packages_only(self):
        self.partial = EXTRA
        self.errors["apply"] = ["postinst failed"]
        self.assertNotEqual(self.invoke("demo", "--apply"), 0)
        self.assertEqual(self.phases.count("apply"), 1)
        self.assertLess(self.phases.index("preview-undo"), self.phases.index("undo"))
        self.assertEqual(self.db, BASE)
        cmd = next(c for kind, c in self.commands if kind == "undo")
        self.assertIn("extra", cmd)
        self.assertNotIn("demo", cmd)

    def test_bad_postcondition_triggers_rollback(self):
        self.partial = EXTRA + DEMO.replace("installed", "half-configured")
        self.assertNotEqual(self.invoke("demo", "--apply"), 0)
        self.assertIn("undo", self.phases)
        self.assertEqual(self.db, BASE)

    def test_unexpected_changes_require_manual_recovery(self):
        for change in ("outside\tall\t5\tinstalled\n", DEMO.replace("1.2", "1.4")):
            self.db = BASE
            self.partial = EXTRA + change
            self.assertNotEqual(self.invoke("demo", "--apply"), 0)
            self.assertNotIn("undo", self.phases)
            self.assertIn("manual", self.log.lower())

    def test_rollback_refusal_is_reported(self):
        self.partial = EXTRA
        self.errors["preview-undo"] = ["cannot remove dependency"]
        self.assertNotEqual(self.invoke("demo", "--apply"), 0)
        self.assertNotIn("undo", self.phases)
        self.assertIn("manual", self.log.lower())

    def test_insecure_state_and_fallback_are_refused(self):
        self.mirror.chmod(0o666)
        self.assertNotEqual(self.invoke("demo", "--apply", "--fallback", str(self.mirror)), 0)
        self.assertNotIn("apply", self.phases)
        self.state.mkdir(exist_ok=True)
        self.state.chmod(0o777)
        self.assertNotEqual(self.invoke("demo", "--apply"), 0)
        self.assertNotIn("apply", self.phases)

    def test_privilege_check(self):
        for uid, euid, allowed in [(0, 0, True), (0, 1000, False), (1000, 0, False)]:
            with patch.object(os, "getuid", return_value=uid), patch.object(os, "geteuid", return_value=euid):
                self.assertEqual(main.__globals__["is_root"](), allowed)

    def test_fallback_rejects_unsafe_or_invalid_sources(self):
        linked = self.mirror.with_name("linked.list")
        linked.symlink_to(self.mirror)
        for bad in (linked, self.mirror.with_suffix(".txt")):
            self.assertNotEqual(self.invoke("demo", "--apply", "--fallback", str(bad)), 0)
            self.assertNotIn("plan", self.phases)

        for suffix, data in ((".list", b""), (".list", b"z" * (1024 * 1024 + 1)),
                             (".sources", b"Types: deb\nTrusted: yes\n"),
                             (".list", b"deb [trusted=yes] https://example.test testing main\n"),
                             (".list", b"deb [allow-weak=1] https://example.test testing main\n")):
            path = self.mirror.with_suffix(suffix)
            path.write_bytes(data)
            path.chmod(0o600)
            self.assertNotEqual(self.invoke("demo", "--apply", "--fallback", str(path)), 0)
            self.assertNotIn("plan", self.phases)

    def test_expired_marker_tries_cached_lists_and_can_be_renewed(self):
        self.state.mkdir(mode=0o700)
        marker = self.state / "demo.refresh"
        marker.touch(mode=0o600)
        os.utime(marker, (1, 1))
        self.errors["plan"] = ["E: Unmet dependencies"]
        self.assertEqual(self.invoke("demo", "--apply"), 0, self.log)
        self.assertLess(self.phases.index("plan"), self.phases.index("update"))
        self.assertGreater(marker.stat().st_mtime, 1)

    def test_failed_maintainer_script_without_partial_install(self):
        self.partial = ""
        self.errors["apply"] = ["post-installation script subprocess returned error exit status 42"]
        self.assertNotEqual(self.invoke("demo", "--apply"), 0)
        self.assertIn("maintainer script failed", self.log)
        self.assertIn("Rollback verified", self.log)
        self.assertNotIn("undo", self.phases)
        self.assertEqual(self.phases.count("apply"), 1)

    def test_existing_package_changed_after_apply_requires_manual_review(self):
        self.partial = EXTRA + BASE.replace("1", "3")
        self.assertNotEqual(self.invoke("demo", "--apply"), 0)
        self.assertIn("pre-existing package changed", self.log)
        self.assertNotIn("undo", self.phases)

    def test_failed_undo_never_claims_success(self):
        self.partial = EXTRA
        self.errors["undo"] = ["purge failed"]
        self.assertNotEqual(self.invoke("demo", "--apply"), 0)
        self.assertIn("manual recovery", self.log)
        self.assertNotIn("Rollback verified", self.log)

    def test_invalid_requests_rejected_before_any_command(self):
        for name in ("-o", "demo-", "demo+", "foo;id", "/tmp/file", "demo=../", "demo:arm64"):
            with self.assertRaises(SystemExit):
                self.invoke(name, "--apply")
            self.assertEqual(self.commands, [])


if __name__ == "__main__":
    unittest.main()
