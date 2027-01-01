"""
tools/install_s3_ledger.py - Put tools/s3_ledger.py into infra/.venv, so every tool run by that
Python records what it downloads from the data buckets. Run it again after s3_ledger.py changes.

    python tools/install_s3_ledger.py
"""
import importlib.util
import os
import sys
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parent))
import cache_home  # noqa: E402

SOURCE = Path(__file__).resolve().with_name("s3_ledger.py")
SITE_PACKAGES = Path("infra") / ".venv" / "Lib" / "site-packages"  # under the main checkout
PTH = "s3_ledger.pth"


def install(site_packages: Path, folder: Path) -> None:
    """The copy, the folder its ledger goes in, then the .pth that loads it."""
    part = site_packages / f"{SOURCE.name}.{os.getpid()}.part"
    part.write_bytes(SOURCE.read_bytes())
    os.replace(part, site_packages / SOURCE.name)  # a Python starting now never loads half a file
    (site_packages / "s3_ledger_root.txt").write_text(str(folder), encoding="utf-8")
    (site_packages / PTH).write_text("import s3_ledger\n", encoding="utf-8")


def _state(site_packages: Path) -> str:
    """"missing", "differs" or "" for an installed copy that is the repo's."""
    def text(path):
        return path.read_bytes().replace(b"\r\n", b"\n")

    if not all((site_packages / name).is_file() for name in (SOURCE.name, PTH, "s3_ledger_root.txt")):
        return "missing"
    return "" if text(site_packages / SOURCE.name) == text(SOURCE) else "differs"


def ensure(site_packages: Path, folder: Path) -> str:
    """Install the copy when it is missing or differs. Returns what was done, or "" for nothing."""
    state = _state(site_packages)
    if not state:
        return ""
    install(site_packages, folder)
    if _state(site_packages):
        raise OSError("the installed copy still differs")
    # the Python running this loaded no copy, or the old one, when it started
    return ("installed the download ledger (it was missing); downloads before this, and this run's own, "
            "were not recorded" if state == "missing"
            else "updated the installed download ledger (it differed from the repo's); downloads before this "
            "were not recorded by the new copy")


def problem(site_packages: Path, since: float) -> str:
    """Why the daily check fails on downloads, or "". No key or path is named."""
    # the repo's code: this Python may still hold an older installed copy
    spec = importlib.util.spec_from_file_location("s3_ledger_repo_check", SOURCE)
    ledger = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ledger)
    folder = (site_packages / "s3_ledger_root.txt").read_text(encoding="utf-8").strip()
    found = ledger.repeats(since, Path(folder) / ledger.FILE)
    if not found:
        return ""
    scripts = sorted({s for f in found for s in f["scripts"]})
    return f"{len(found)} unchanged S3 objects were downloaded more than once, by {', '.join(scripts)}"


def main() -> None:
    site_packages = cache_home.main_checkout() / SITE_PACKAGES
    if not site_packages.is_dir():
        sys.exit(f"No {site_packages}.")
    install(site_packages, cache_home.folder())
    print(f"Installed the download ledger into {site_packages}.")


if __name__ == "__main__":
    main()
