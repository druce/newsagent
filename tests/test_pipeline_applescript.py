"""pipeline.applescript (launched by launchd at 07:00 and 18:00) picks its command by the hour."""
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "pipeline.applescript"
pytestmark = pytest.mark.skipif(shutil.which("osascript") is None, reason="needs macOS osascript")

CD = "cd /Users/drucev/projects/newsagent && "
MORNING = CD + "claudeyolo --chrome '/newsagent:pipeline edition'"
EVENING = CD + "claudeyolo '/newsagent:pipeline'"


def _command(*args):
    """--print returns the command and never opens Terminal."""
    res = subprocess.run(["osascript", str(SCRIPT), "--print", *map(str, args)],
                         capture_output=True, text=True, timeout=30)
    assert res.returncode == 0, res.stderr
    return res.stdout.strip()


@pytest.mark.parametrize("hour", [7, 9, 17])
def test_morning_run_goes_on_to_the_edition_with_chrome(hour):
    assert _command(hour) == MORNING


@pytest.mark.parametrize("hour", [18, 23, 0, 6])
def test_evening_run_stops_after_select(hour):
    assert _command(hour) == EVENING


def test_print_without_an_hour_uses_the_clock():
    assert _command() in (MORNING, EVENING)
