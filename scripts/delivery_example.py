"""Build reviewed examples or verify a previously exported delivery in a disposable Compose project."""
import argparse
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import shlex
import subprocess
from tempfile import TemporaryDirectory, mkdtemp
from uuid import uuid4
from zipfile import ZipFile, ZipInfo

from delivery_bundle import SOURCES, write_bundle
from delivery_stack import ROOT, check_browser_origin, gateway, read_delivery
from live_compose import SCENARIOS
from verify_fulfillment import verify_application as verify_orders
from verify_dispatch import verify_application as verify_dispatch
from verify_rail import verify_application as verify_rail
from verify_rental import verify_application as verify_rentals
from verify_ticket import verify_application as verify_tickets

EXAMPLES = {
    "dispatch": ("/api/desk", verify_dispatch),
    "fulfillment": ("/api/dashboard", verify_orders),
    "rail": ("/api/desk", verify_rail),
    "rental": ("/api/desk", verify_rentals),
    "ticket": ("/api/desk", verify_tickets),
}

# Run inside the disposable API container. A zero exit code alone also
# permits a suite that skipped some or even all of the delivered tests.
PACKAGE_TESTS = """
import sys
import pytest

class Results:
    passed = skipped = 0

    def pytest_runtest_logreport(self, report):
        self.passed += int(report.when == "call" and report.passed)
        self.skipped += int(report.skipped)

results = Results()
code = pytest.main(sys.argv[2:], plugins=[results])
if code:
    raise SystemExit(code)
if results.passed != int(sys.argv[1]) or results.skipped:
    raise SystemExit(f"Packaged tests differ from delivery: {results.passed} passed, "
                     f"{results.skipped} skipped, expected {sys.argv[1]} passed")
"""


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


def verify(package, expected, proof, scenario, *, evidence=None):
    from app.services.artifacts import MAX_TOTAL_BYTES

    health, verify_application = EXAMPLES[scenario]
    # Only the exact bytes produced by the trusted packager may supply
    # Compose configuration and Dockerfiles. Never build from a prior export.
    if package.is_symlink() or not package.is_file():
        raise ValueError("Expected a regular Compose ZIP")
    with package.open("rb") as stream:
        data = stream.read(2 * MAX_TOTAL_BYTES + 1)
    if sha256(data).hexdigest() != expected:
        raise ValueError("Compose ZIP changed after packaging")
    with TemporaryDirectory(dir=package.parent) as work:
        with ZipFile(BytesIO(data)) as archive:
            archive.extractall(work)
        folder = Path(work) / f"{scenario}-compose"
        index = (folder / "src/frontend/index.html").read_bytes()
        command = [*shlex.split(os.getenv("COMPOSE", "docker compose")),
                   "-p", f"madp-{scenario}-verify-" + uuid4().hex[:12], "-f", "compose.yaml"]
        env = {**os.environ, scenario.upper() + "_PORT": "0"}
        with gateway(command, folder, env, index, health, build=True) as (client, recreate, compose):
            runner = ["-m", "pytest"]
            if evidence is not None:
                runner = ["-c", PACKAGE_TESTS, str(evidence["delivery"]["tests"]["passed"])]
            compose("run", "--rm", "--no-deps", "-T", "-e", "DB_PATH=/tmp/test.db", "api",
                    "python", *runner, "-q", "-p", "no:cacheprovider",
                    "-o", "asyncio_default_fixture_loop_scope=function")
            checks, races = verify_application(client, recreate, proof)
            if evidence is None:
                # Only the reviewed examples promise these additional UI features.
                subprocess.run(["node", f"frontend/scripts/check-{scenario}-ux.mjs", str(proof), str(client.base_url)],
                               cwd=ROOT, check=True, timeout=120)
    result = {"browser": proof.name, "checks": checks, "concurrency": races}
    if evidence is None:
        result["example_sha256"] = expected
    else:
        result.update(delivery_sha256=evidence["delivery_sha256"], portable_sha256=expected,
                      tests_passed=evidence["delivery"]["tests"]["passed"])
    (proof / "verified.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    label = "and example UX" if evidence is None else "on the portable delivery"
    print(f"Verified {len(checks)} checks {label} in {proof.name}")


def verify_delivery_package(root, scenario, browser):
    evidence, data = read_delivery(root, scenario)
    check_browser_origin(evidence, SCENARIOS[scenario])
    if evidence.get("browser_verified") is not True or not evidence.get("portable_sha256"):
        raise SystemExit(f"Run verify-{scenario} before testing a portable delivery")
    # A digest supplied alongside the ZIP is not sufficient. Reconstruct the
    # expected package from the four contract files and repository runtime.
    with TemporaryDirectory(dir=root) as temp:
        expected = write_bundle(Path(temp), data, scenario)
    if expected != evidence["portable_sha256"]:
        raise SystemExit(f"Package differs from the current runtime or delivery. Repeat verify-{scenario} in a new directory")
    proof = Path(mkdtemp(prefix="package-check-", dir=root)) / browser
    proof.mkdir()
    print(f"Package evidence: {proof}", flush=True)
    verify(root / f"{scenario}-compose.zip", expected, proof, scenario, evidence=evidence)
    return proof


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scenario", choices=EXAMPLES)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--test", action="store_true", help="Build and test the checked-in example")
    mode.add_argument("--delivery", type=Path, help="Test a previously verified model delivery, without modifying it")
    args = parser.parse_args()
    scenario = args.scenario
    browser = os.getenv("MADP_E2E_BROWSER", "chromium")
    if (args.test or args.delivery) and browser not in ("chromium", "webkit"):
        parser.error("MADP_E2E_BROWSER must be chromium or webkit")
    if args.delivery:
        verify_delivery_package(args.delivery.resolve(strict=True), scenario, browser)
        return
    root = ROOT / "dist" / f"{scenario}-example"
    root.mkdir(parents=True, exist_ok=True)
    source = source_zip(ROOT / "examples" / scenario)
    digest = write_bundle(root, source, scenario, example=True)
    package = root / f"{scenario}-compose.zip"
    print(f"Example: {package} (SHA-256 {digest})")
    if args.test:
        proof = root / "checks" / digest[:12] / browser
        proof.mkdir(parents=True, exist_ok=True)
        verify(package, digest, proof, scenario)


if __name__ == "__main__":
    main()
