"""Build the reviewed local demo, independently of any model run or user workspace."""
import argparse
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import shlex
import subprocess
from tempfile import TemporaryDirectory
from uuid import uuid4
from zipfile import ZipFile, ZipInfo

from delivery_bundle import SOURCES, write_bundle
from delivery_stack import ROOT, gateway
from verify_fulfillment import verify_application as verify_orders
from verify_rail import verify_application as verify_rail
from verify_rental import verify_application as verify_rentals
from verify_ticket import verify_application as verify_tickets

EXAMPLES = {
    "fulfillment": ("/api/dashboard", verify_orders),
    "rail": ("/api/desk", verify_rail),
    "rental": ("/api/desk", verify_rentals),
    "ticket": ("/api/desk", verify_tickets),
}


def source_zip(example: Path) -> bytes:
    """Allow only the four checked-in files, with stable metadata across platforms."""
    from app.services.artifacts import MAX_FILE_BYTES

    output = BytesIO()
    with ZipFile(output, "w") as archive:
        for name in sorted(SOURCES):
            file = example / name
            if not file.is_file() or file.resolve() != file.absolute() or file.stat().st_size > MAX_FILE_BYTES:
                raise ValueError(f"Invalid example source: {name}")
            info = ZipInfo(name)
            info.create_system, info.external_attr = 3, 0o100644 << 16
            archive.writestr(info, file.read_bytes())
    return output.getvalue()


def verify(package, expected, proof, scenario):
    health, verify_application = EXAMPLES[scenario]
    # Read the generated package once. Do not run a previously unpacked copy.
    data = package.read_bytes()
    if sha256(data).hexdigest() != expected:
        raise ValueError("Example ZIP changed after packaging")
    with TemporaryDirectory(dir=package.parent) as work:
        with ZipFile(BytesIO(data)) as archive:
            archive.extractall(work)
        folder = Path(work) / f"{scenario}-compose"
        index = (folder / "src/frontend/index.html").read_bytes()
        command = [*shlex.split(os.getenv("COMPOSE", "docker compose")),
                   "-p", f"madp-{scenario}-verify-" + uuid4().hex[:12], "-f", "compose.yaml"]
        env = {**os.environ, scenario.upper() + "_PORT": "0"}
        with gateway(command, folder, env, index, health, build=True) as (client, recreate, compose):
            compose("run", "--rm", "--no-deps", "-T", "-e", "DB_PATH=/tmp/test.db", "api",
                    "python", "-m", "pytest", "-q", "-p", "no:cacheprovider",
                    "-o", "asyncio_default_fixture_loop_scope=function")
            checks, races = verify_application(client, recreate, proof)
            subprocess.run(["node", f"frontend/scripts/check-{scenario}-ux.mjs", str(proof), str(client.base_url)],
                           cwd=ROOT, check=True, timeout=120)
    result = {"example_sha256": expected, "browser": proof.name, "checks": checks, "concurrency": races}
    (proof / "verified.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Verified {len(checks)} checks and example UX in {proof.name}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scenario", choices=EXAMPLES)
    parser.add_argument("--test", action="store_true", help="Build and test in a new disposable Compose project")
    args = parser.parse_args()
    scenario = args.scenario
    root = ROOT / "dist" / f"{scenario}-example"
    root.mkdir(parents=True, exist_ok=True)
    source = source_zip(ROOT / "examples" / scenario)
    digest = write_bundle(root, source, scenario, example=True)
    package = root / f"{scenario}-compose.zip"
    print(f"Example: {package} (SHA-256 {digest})")
    if args.test:
        browser = os.getenv("MADP_E2E_BROWSER", "chromium")
        if browser not in ("chromium", "webkit"):
            parser.error("MADP_E2E_BROWSER must be chromium or webkit")
        proof = root / "checks" / digest[:12] / browser
        proof.mkdir(parents=True, exist_ok=True)
        verify(package, digest, proof, scenario)


if __name__ == "__main__":
    main()
