from __future__ import annotations

import os
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path


REPO = Path(__file__).resolve().parent
INSTALLER = REPO / "scripts" / "install_daily_research.sh"
RELEASE_SHA = "dc246b7fe0d55b8c248dd937d0573ada68f93507"
SEC_USER_AGENT = 'SEC_USER_AGENT="Hermes Digital Consulting sec-test@hermes-digital.dev"\n'
PAPER_ENV = "LYNCH_PAPER_DSN=postgresql://paper_test:paper_test@localhost/paper_test\n"


class InstallDailyResearchTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="lynch-daily-install-")
        self.root = Path(self.temp.name)
        self.home = self.root / "home"
        self.home.mkdir()
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.state = self.root / "systemd-state"
        self.log = self.root / "systemctl.log"
        self.fake_systemctl = self.bin / "systemctl"
        self.fake_systemctl.write_text(
            "#!/bin/sh\n"
            "printf '%s\\n' \"$*\" >> \"$SYSTEMCTL_LOG\"\n"
            "action=\"$2\"\n"
            "if [ \"$action\" = is-enabled ] || [ \"$action\" = is-active ]; then\n"
            "  if [ \"$3\" = --quiet ]; then unit=\"$4\"; else unit=\"$3\"; fi\n"
            "  if [ \"$unit\" = lynchgrowth-research.service ]; then exit 0; fi\n"
            "  if [ \"$action\" = is-enabled ]; then key=\"$unit.enabled\"; else key=\"$unit.active\"; fi\n"
            "  grep -qx \"$key\" \"$SYSTEMCTL_STATE\" 2>/dev/null && exit 0\n"
            "  exit 1\n"
            "fi\n"
            "if [ \"$action\" = enable ] && [ \"${FAIL_ENABLE:-0}\" = 1 ]; then exit 1; fi\n"
            "if [ \"$action\" = enable ]; then printf '%s\\n' \"$4.enabled\" >> \"$SYSTEMCTL_STATE\"; if [ \"$3\" = --now ]; then printf '%s\\n' \"$4.active\" >> \"$SYSTEMCTL_STATE\"; fi; fi\n"
            "if [ \"$action\" = start ]; then printf '%s\\n' \"$3.active\" >> \"$SYSTEMCTL_STATE\"; fi\n"
            "if [ \"$action\" = stop ] || [ \"$action\" = disable ]; then\n"
            "  unit=\"$3\"; tmp=\"$SYSTEMCTL_STATE.tmp\"; : > \"$tmp\"\n"
            "  while IFS= read -r line; do case \"$line\" in \"$unit.active\"|\"$unit.enabled\") ;; *) printf '%s\\n' \"$line\" >> \"$tmp\";; esac; done < \"$SYSTEMCTL_STATE\" 2>/dev/null || true\n"
            "  mv \"$tmp\" \"$SYSTEMCTL_STATE\"\n"
            "fi\n"
            "if [ \"$action\" = show ]; then printf 'NextElapseUSecRealtime=2026-12-14 03:15:00 CET\\n'; fi\n"
            "exit 0\n"
        )
        self.fake_systemctl.chmod(0o755)
        self.sec_source = self.root / "approved-sec.env"
        self.paper_source = self.root / "existing-paper.env"
        self.universe_source = self.root / "confirmed-universe.json"
        self.sec_source.write_text(SEC_USER_AGENT)
        self.paper_source.write_text(PAPER_ENV)
        self.universe_source.write_text(
            '[{"ticker":"AAPL","symbol":"AAPL","mic":"XNAS",'
            '"currency":"USD","instrument_id":"e33f9e36-8645-fe53-7556-79e6ab700a5c",'
            '"valid_from":"2026-11-27","identity_confirmed":true}]\n'
        )
        self.sec_source.chmod(0o600)
        self.paper_source.chmod(0o600)
        self.universe_source.chmod(0o600)
        self.deploy_root = self.home / "trading-factory-closure/lynchgrowth"
        release = self.deploy_root / "releases" / RELEASE_SHA
        release.mkdir(parents=True)
        (release / "deploy/systemd/lynchgrowth-research.service.d").mkdir(parents=True)
        for name in (
            "lynchgrowth-daily-research@.service",
            "lynchgrowth-daily-research@.timer",
        ):
            (release / "deploy/systemd" / name).write_bytes((REPO / "deploy/systemd" / name).read_bytes())
        dropin = "lynchgrowth-research.service.d/20-paper-ledger.conf"
        (release / "deploy/systemd" / dropin).write_bytes(
            (REPO / "deploy/systemd" / dropin).read_bytes()
        )

    def tearDown(self) -> None:
        self.temp.cleanup()

    def run_installer(self, *, extra_env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
        env = os.environ.copy()
        env.update(
            HOME=str(self.home),
            PATH=f"{self.bin}:{env['PATH']}",
            SYSTEMCTL_BIN=str(self.fake_systemctl),
            SYSTEMCTL_LOG=str(self.log),
            SYSTEMCTL_STATE=str(self.state),
            LYNCHGROWTH_DEPLOY_ROOT=str(self.deploy_root),
        )
        if extra_env:
            env.update(extra_env)
        return subprocess.run(
            ["bash", str(INSTALLER), RELEASE_SHA, str(self.sec_source),
             str(self.paper_source), str(self.universe_source)],
            text=True,
            capture_output=True,
            env=env,
            check=False,
        )

    def test_installs_configs_mode_600_and_only_enables_read_only_daily_timer(self) -> None:
        # A previous identical config is preserved and its backup is hashed.
        old_paper = self.home / ".config/lynchgrowth/paper.env"
        old_paper.parent.mkdir(parents=True)
        old_paper.write_text(PAPER_ENV)
        old_paper.chmod(0o600)
        result = self.run_installer()
        cfg = self.home / ".config/lynchgrowth"
        unit_dir = self.home / ".config/systemd/user"
        timer = f"lynchgrowth-daily-research@{RELEASE_SHA}.timer"
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((cfg / "sec.env").read_text(), SEC_USER_AGENT)
        self.assertEqual((cfg / "paper.env").read_text(), PAPER_ENV)
        self.assertEqual((cfg / "universe.json").read_text(), self.universe_source.read_text())
        self.assertEqual(stat.S_IMODE((cfg / "sec.env").stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE((cfg / "paper.env").stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE((cfg / "universe.json").stat().st_mode), 0o600)
        service = (unit_dir / "lynchgrowth-daily-research@.service").read_text()
        self.assertIn("LYNCH_PAPER_AUTOMATION_ENABLED=false", service)
        self.assertIn("LYNCH_PAPER_DRY_RUN=true", service)
        self.assertTrue((unit_dir / f"{timer.split('@')[0]}@.timer").is_file())
        self.assertTrue((unit_dir / "lynchgrowth-research.service.d/20-paper-ledger.conf").is_file())
        calls = self.log.read_text()
        self.assertIn(f"--user enable --now {timer}", calls)
        self.assertIn("--user restart lynchgrowth-research.service", calls)
        self.assertNotIn("lynchgrowth-web", calls)
        self.assertNotIn(SEC_USER_AGENT.split('"')[1], result.stdout + result.stderr)
        backups = list((self.deploy_root / "backups").glob("daily-research.*"))
        self.assertEqual(len(backups), 1)
        self.assertTrue((backups[0] / "SHA256SUMS").is_file())

    def test_existing_different_sec_config_is_preserved_and_no_service_restarted(self) -> None:
        target = self.home / ".config/lynchgrowth/sec.env"
        target.parent.mkdir(parents=True)
        target.write_text("SEC_USER_AGENT=existing-other-contact@hermes-digital.dev\n")
        result = self.run_installer()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(target.read_text(), "SEC_USER_AGENT=existing-other-contact@hermes-digital.dev\n")
        calls = self.log.read_text()
        self.assertNotIn("--user restart lynchgrowth-research.service", calls)
        self.assertNotIn("--user enable --now", calls)

    def test_failed_timer_activation_rolls_back_new_files(self) -> None:
        result = self.run_installer(extra_env={"FAIL_ENABLE": "1"})
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((self.home / ".config/lynchgrowth/sec.env").exists())
        self.assertFalse((self.home / ".config/lynchgrowth/paper.env").exists())
        self.assertFalse((self.home / ".config/lynchgrowth/universe.json").exists())
        self.assertFalse((self.home / ".config/systemd/user/lynchgrowth-daily-research@.service").exists())
        self.assertFalse((self.home / ".config/systemd/user/lynchgrowth-daily-research@.timer").exists())

    def test_does_not_accept_execution_enabled_in_source_environment(self) -> None:
        self.paper_source.write_text(PAPER_ENV + "LYNCH_PAPER_AUTOMATION_ENABLED=true\n")
        result = self.run_installer()
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((self.home / ".config/lynchgrowth/sec.env").exists())
        self.assertFalse(self.log.exists())


if __name__ == "__main__":
    unittest.main()
