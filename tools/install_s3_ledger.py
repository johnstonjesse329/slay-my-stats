"""
tools/install_s3_ledger.py - Put tools/s3_ledger.py into infra/.venv, so every tool run by that
Python records what it downloads from the data buckets. Run it again after s3_ledger.py changes.

    python tools/install_s3_ledger.py
"""
import sys
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parent))
import cache_home  # noqa: E402

SOURCE = Path(__file__).resolve().with_name("s3_ledger.py")
SITE_PACKAGES = Path("infra") / ".venv" / "Lib" / "site-packages"  # under the main checkout
PTH = "s3_ledger.pth"


def install(site_packages: Path, folder: Path) -> None:
    """The copy, the folder its ledger goes in, then the .pth that loads it."""
    (site_packages / SOURCE.name).write_bytes(SOURCE.read_bytes())
    (site_packages / "s3_ledger_root.txt").write_text(str(folder), encoding="utf-8")
    (site_packages / PTH).write_text("import s3_ledger\n", encoding="utf-8")


def problem(site_packages: Path, since: float) -> str:
    """Why the daily check fails on downloads, or "". No key or path is named."""
    def text(path):
        return path.read_bytes().replace(b"\r\n", b"\n")

    try:
        if not (site_packages / PTH).is_file() or not (site_packages / "s3_ledger_root.txt").is_file():
            raise FileNotFoundError
        same = text(site_packages / SOURCE.name) == text(SOURCE)
    except FileNotFoundError:
        return "the download ledger is not installed (python tools/install_s3_ledger.py)"
    if not same:
        return "the installed download ledger differs from the repo's (python tools/install_s3_ledger.py)"
    import s3_ledger
    folder = (site_packages / "s3_ledger_root.txt").read_text(encoding="utf-8").strip()
    found = s3_ledger.repeats(since, Path(folder) / s3_ledger.FILE)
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
