import unittest
from pathlib import Path


class WebServiceUnitTests(unittest.TestCase):
    def test_release_scoped_service_uses_research_port_and_hardening(self):
        unit = (Path(__file__).parent / "deploy/systemd/lynchgrowth-web@.service").read_text()
        self.assertIn("WorkingDirectory=%h/trading-factory-closure/lynchgrowth/releases/%i", unit)
        self.assertIn("ExecStart=%h/trading-factory-closure/lynchgrowth/releases/%i/.venv/bin/python -B -m server --port 3014", unit)
        self.assertIn("EnvironmentFile=-%h/.config/lynchgrowth/sec.env", unit)
        self.assertIn("ProtectSystem=strict", unit)
        self.assertIn("ProtectHome=read-only", unit)
        self.assertIn("NoNewPrivileges=true", unit)
        self.assertIn("ReadWritePaths=%h/.cache/lynchgrowth %h/.local/state/lynchgrowth", unit)
        self.assertNotIn("LYNCH_PAPER_ENABLED=1", unit)


if __name__ == "__main__":
    unittest.main()
