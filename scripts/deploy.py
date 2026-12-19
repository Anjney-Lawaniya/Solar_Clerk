# Solar_Clerk/scripts/deploy.py
# py -3.12 scripts/deploy.py --dry-run
# py -3.12 scripts/deploy.py --stage demo --region ap-southeast-2 --profile solar-clerk
# py -3.12 scripts/deploy.py --zip dist/solar-clerk-demo-<digest>.zip --region ... --profile ...
"""Build the one small POSIX ZIP and update the two existing Lambdas.

Spec: ROADMAP.md section 4 ("Repeatable code deploy") and correction A. No SAM, no
Docker, no container, no native build: one archive of standard-library modules, an
explicit allowlist, a 100 KB build gate, then ``UpdateFunctionCode`` on the import
function and then the API function, waiting for ``function_updated_v2`` each time.

``--dry-run`` builds and verifies the archive with zero AWS credentials, so the
Windows laptop can check packaging before the console work. ``--zip`` is rollback:
it re-uploads a previously saved archive to both functions, in the same order.

The gate is a build decision, not a size to argue with. If the archive reaches
100 KB, the per-file breakdown shows whether the pinned ``data/`` fixtures are what
push it over; that is the signal to keep code in the ZIP and serve the presets from
S3 instead.
"""

from __future__ import annotations

import argparse
import hashlib
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DIST = ROOT / "dist"
CODE_FILES = ("backend/api.py", "backend/ai_gate.py", "backend/attribution.py",
              "backend/contract.py", "backend/import_worker.py", "backend/planner.py",
              "backend/solar_pv.py", "backend/store.py", "backend/weather.py")
DATA_FILES = ("data/dust-weather.json", "data/fog-weather.json", "data/manifest.json",
              "data/presets.json")
FUNCTIONS = ("solar-clerk-import", "solar-clerk-api")   # import first, then api
WAITER = "function_updated_v2"
BUILD_GATE_BYTES = 100 * 1024
FORBIDDEN = ("__pycache__", ".pyc", ".env", ".local_data", "dist/", "credentials",
             ".aws", "node_modules", ".pem", ".key")


def build(zip_path: Path) -> Path:
    """Write the allowlisted archive and verify what landed inside it."""
    names = CODE_FILES + DATA_FILES
    missing = [name for name in names if not (ROOT / name).is_file()]
    if missing:
        raise SystemExit("missing allowlisted file(s): " + ", ".join(missing))
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for name in names:
            archive.write(ROOT / name, arcname=name)   # POSIX separators, relative
    verify(zip_path)
    digest = hashlib.sha256(zip_path.read_bytes()).hexdigest()[:12]
    saved = zip_path.with_name(zip_path.name.replace("-build", f"-{digest}"))
    zip_path.replace(saved)
    return saved


def verify(zip_path: Path) -> dict:
    """Check archive paths and that every module still compiles, without AWS."""
    with zipfile.ZipFile(zip_path) as archive:
        if archive.testzip() is not None:
            raise SystemExit("archive is corrupt: " + zip_path.name)
        entries = archive.namelist()
        for entry in entries:
            if entry not in CODE_FILES + DATA_FILES:
                raise SystemExit("unexpected archive entry: " + entry)
            if any(bad in entry for bad in FORBIDDEN) or entry.startswith("/"):
                raise SystemExit("forbidden archive entry: " + entry)
            if entry.endswith(".py"):
                try:
                    compile(archive.read(entry).decode("utf-8"), entry, "exec")
                except (SyntaxError, UnicodeDecodeError) as error:
                    raise SystemExit(f"{entry} does not compile: {error}") from None
        for required in ("backend/api.py", "backend/import_worker.py"):
            if required not in entries:
                raise SystemExit("archive is missing " + required)
        sizes = {info.filename: (info.file_size, info.compress_size)
                 for info in archive.infolist()}
    return sizes


def report(zip_path: Path, sizes: dict) -> int:
    """Print the size breakdown; fail the build gate when the archive is too big."""
    total = zip_path.stat().st_size
    digest = hashlib.sha256(zip_path.read_bytes()).hexdigest()
    print(f"archive {zip_path.name}: {total} bytes ({total / 1024:.1f} KB), "
          f"sha256 {digest[:16]}")
    if total >= BUILD_GATE_BYTES:
        code = sum(sizes[name][1] for name in CODE_FILES if name in sizes)
        data = sum(sizes[name][1] for name in DATA_FILES if name in sizes)
        print(f"BUILD GATE FAILED: {total} bytes >= {BUILD_GATE_BYTES} bytes")
        for name in sorted(sizes, key=lambda item: sizes[item][1], reverse=True):
            raw, packed = sizes[name]
            print(f"  {name:<32} {raw:>8} raw {packed:>7} zipped "
                  f"{100.0 * packed / max(total, 1):5.1f}% of archive")
        print(f"  code {code} bytes, pinned data {data} bytes")
        print("  Next step: keep the code in the ZIP and move data/ to S3 "
              "(DATA_BUCKET), or drop the fixture this build does not need.")
        return 2
    print(f"build gate ok: {BUILD_GATE_BYTES - total} bytes of headroom")
    return 0


def upload(zip_path: Path, region: str, profile: str | None) -> None:
    """Update the import function, then the API function, waiting on each."""
    try:
        import boto3   # only the deploy path needs the SDK
    except ImportError:
        raise SystemExit("boto3 is required for a real deploy (--dry-run is offline)")
    session = boto3.session.Session(profile_name=profile, region_name=region)
    client = session.client("lambda")
    payload = zip_path.read_bytes()
    for name in FUNCTIONS:
        print(f"updating {name} in {region} with {len(payload)} bytes")
        client.update_function_code(FunctionName=name, ZipFile=payload)
        client.get_waiter(WAITER).wait(FunctionName=name)
        print(f"PASS {name} updated and active")
    print("both functions updated; now run scripts/smoke.ps1 against the API URL")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Build and deploy the Solar Clerk ZIP.")
    parser.add_argument("--stage", default="demo")
    parser.add_argument("--region", default="ap-southeast-2")
    parser.add_argument("--profile", default=None)
    parser.add_argument("--zip", dest="rollback", default=None,
                        help="rollback: re-upload this saved archive to both functions")
    parser.add_argument("--dry-run", action="store_true",
                        help="build and verify locally with no AWS credentials")
    args = parser.parse_args(argv)

    if args.rollback:
        target = Path(args.rollback)
        if not target.is_file():
            raise SystemExit("no such archive: " + str(target))
        status = report(target, verify(target))
        if status:
            return status
        if args.dry_run:
            print("dry run: rollback verified locally, nothing uploaded")
            return 0
        upload(target, args.region, args.profile)
        return 0

    target = build(DIST / f"solar-clerk-{args.stage}-build.zip")
    status = report(target, verify(target))
    if status:
        return status
    if args.dry_run:
        print("dry run: archive built and verified locally, nothing uploaded")
        return 0
    upload(target, args.region, args.profile)
    return 0


if __name__ == "__main__":
    sys.exit(main())
