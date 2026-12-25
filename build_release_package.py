"""Build a credential-free P021 deployment package."""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import tarfile
import tempfile
from datetime import datetime
from pathlib import Path


ROOT = Path(__file__).resolve().parent
DELIVERY = ROOT / "04_交付物"


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest().upper()


def copy_tree(source: Path, target: Path) -> None:
    if source.is_dir():
        shutil.copytree(
            source,
            target,
            dirs_exist_ok=True,
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo"),
        )
    else:
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)


def build(version: str, build_date: str) -> tuple[Path, Path]:
    package_name = f"p021-qc-interval-v{version}-{build_date}"
    archive = DELIVERY / f"{package_name}.tar.gz"
    checksum_file = DELIVERY / f"{package_name}.sha256"
    include = [
        "VERSION",
        "README.md",
        "RELEASE_NOTES.md",
        ".env.example",
        "requirements.txt",
        "run.py",
        "qc",
        "web/dist",
    ]
    with tempfile.TemporaryDirectory(prefix="p021-release-") as temporary:
        staging = Path(temporary) / package_name
        staging.mkdir(parents=True)
        for relative in include:
            source = ROOT / relative
            if not source.exists():
                raise FileNotFoundError(source)
            copy_tree(source, staging / relative)

        files = []
        for path in sorted(staging.rglob("*")):
            if path.is_file():
                files.append({
                    "path": path.relative_to(staging).as_posix(),
                    "size": path.stat().st_size,
                    "sha256": sha256(path),
                })
        manifest = {
            "project": "P021_Warehouse_QC_Interval_Analysis",
            "version": version,
            "build_date": build_date,
            "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "files": files,
        }
        (staging / "RELEASE_MANIFEST.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        DELIVERY.mkdir(parents=True, exist_ok=True)
        if archive.exists():
            archive.unlink()
        with tarfile.open(archive, "w:gz") as tar:
            tar.add(staging, arcname=package_name)

    checksum = sha256(archive)
    checksum_file.write_text(f"{checksum}  {archive.name}\n", encoding="ascii")
    return archive, checksum_file


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--date", default=datetime.now().strftime("%Y%m%d"))
    args = parser.parse_args()
    version = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
    archive, checksum_file = build(version, args.date)
    print(f"version={version}")
    print(f"archive={archive}")
    print(f"sha256={sha256(archive)}")
    print(f"checksum_file={checksum_file}")


if __name__ == "__main__":
    main()

