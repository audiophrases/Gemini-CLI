import os
import shutil
import subprocess
from pathlib import Path

import pytest


def test_real_chrome_composer(tmp_path):
    chrome = shutil.which("chrome") or shutil.which("chromium") or shutil.which("google-chrome")
    if not chrome:
        installed = Path(os.environ.get("ProgramFiles", "")) / "Google/Chrome/Application/chrome.exe"
        if not installed.is_file():
            pytest.skip("local Chrome is unavailable")
        chrome = str(installed)
    fixture = Path(__file__).with_name("neon-composer.html").resolve()
    run = subprocess.run(
        [chrome, "--headless", "--disable-background-networking", "--no-first-run",
         f"--user-data-dir={tmp_path / 'profile'}", "--virtual-time-budget=30000", "--dump-dom", fixture.as_uri()],
        capture_output=True, timeout=45, encoding="utf-8", errors="replace", check=True,
    )
    assert '<output id="result">passed</output>' in run.stdout, run.stdout
