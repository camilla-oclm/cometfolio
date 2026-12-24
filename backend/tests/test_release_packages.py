"""The package list of an installed copy follows the one the tests run on."""
import re
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
TEST_TOOLS = {"pytest"}


def _names(file: str) -> set[str]:
    lines = (BACKEND / file).read_text().splitlines()
    return {re.split(r"[>=<\[]", line)[0] for line in lines if line and not line.startswith("#")}


def _pins(file: str) -> dict[str, str]:
    return dict(re.findall(r"^([a-z0-9_.-]+)==([^\s;\\]+)", (BACKEND / file).read_text(), re.M))


def test_an_installed_copy_gets_every_package_but_the_test_tools():
    assert _names("requirements-runtime.txt") == _names("requirements.txt") - TEST_TOOLS


def test_an_installed_copy_gets_the_tested_versions():
    tested, shipped = _pins("requirements.lock"), _pins("requirements-runtime.lock")
    assert len(shipped) > 20
    assert {k: v for k, v in shipped.items() if tested.get(k) != v} == {}
    assert not TEST_TOOLS & shipped.keys()


def test_every_shipped_package_is_checked_by_its_hash():
    text = (BACKEND / "requirements-runtime.lock").read_text()
    blocks = re.split(r"\n(?=[a-z0-9_.-]+==)", text)[1:]
    assert blocks and all("--hash=sha256:" in b for b in blocks)
