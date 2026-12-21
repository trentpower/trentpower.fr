#!/usr/bin/env python3
"""Execution-level regression tests for the fail-closed OSV manifest scan."""

from __future__ import annotations

import hashlib
import os
import pathlib
import subprocess
import tempfile
import unittest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]
SCAN_SCRIPT = REPO_ROOT / "tools/security/scan_dependencies.sh"
CI_LOCK_NAMES = (
    "build-check",
    "coverage",
    "release-gate",
    "reuse",
    "sbom",
    "source-quality",
    "visual-qa",
)


def _write(path: pathlib.Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _digest(path: pathlib.Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class ScaManifestCoverage(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self._tmp.name)
        _write(self.root / "package.json", '{"name":"fixture"}\n')
        _write(self.root / "package-lock.json", '{"lockfileVersion":3}\n')
        _write(self.root / "osv-scanner.toml", "# fixture config\n")
        _write(self.root / "tools/requirements.txt", "rich>=15.0.0\n")
        _write(
            self.root / "tools/score-ledger/requirements.txt",
            "requests>=2.33.0\n",
        )
        for index, name in enumerate(CI_LOCK_NAMES):
            _write(self.root / f".github/requirements/{name}.in", f"package-{index}\n")
            _write(
                self.root / f".github/requirements/{name}.txt",
                f"package-{index}==1.0.0 \\\n    --hash=sha256:{index:064x}\n",
            )

        self.log = self.root / "scanner.log"
        self.scanner = self.root / "fake-osv-scanner"
        _write(
            self.scanner,
            "#!/usr/bin/env python3\n"
            "import hashlib, os, pathlib, sys\n"
            "args = sys.argv[1:]\n"
            "lock_arg = next((a for a in args if a.startswith('--lockfile=')), None)\n"
            "if lock_arg is None:\n"
            "    raise SystemExit(90)\n"
            "lock = pathlib.Path(lock_arg.split('=', 1)[1])\n"
            "if not lock.is_file():\n"
            "    raise SystemExit(91)\n"
            "label = lock.parent.name if lock.name == 'requirements.txt' else lock.name\n"
            "if label == os.environ.get('SCA_FAIL_LABEL'):\n"
            "    raise SystemExit(92)\n"
            "digest = hashlib.sha256(lock.read_bytes()).hexdigest()\n"
            "with pathlib.Path(os.environ['SCA_SCANNER_LOG']).open('a') as out:\n"
            "    out.write(f'{label}\\t{lock}\\t{digest}\\n')\n",
        )
        self.scanner.chmod(0o755)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _run(self, **extra_env: str) -> subprocess.CompletedProcess[str]:
        env = os.environ.copy()
        env.update(
            {
                "SCA_REPO_ROOT": str(self.root),
                "SCA_OSV_SCANNER": str(self.scanner),
                "SCA_SCANNER_LOG": str(self.log),
            }
        )
        env.update(extra_env)
        return subprocess.run(
            ["bash", str(SCAN_SCRIPT)],
            cwd=self.root,
            env=env,
            text=True,
            capture_output=True,
            check=False,
        )

    def test_executes_scanner_for_every_lock_and_preserves_ci_lock_bytes(self) -> None:
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        rows = [line.split("\t") for line in self.log.read_text().splitlines()]
        self.assertEqual(len(rows), 10)
        observed = {label: digest for label, _path, digest in rows}
        self.assertEqual(observed["package-lock.json"], _digest(self.root / "package-lock.json"))
        self.assertEqual(observed["tools"], _digest(self.root / "tools/requirements.txt"))
        self.assertEqual(
            observed["score-ledger"],
            _digest(self.root / "tools/score-ledger/requirements.txt"),
        )
        for name in CI_LOCK_NAMES:
            self.assertEqual(
                observed[name],
                _digest(self.root / f".github/requirements/{name}.txt"),
            )
        self.assertIn("SCA manifest coverage: 10/10 locks scanned", result.stdout)

    def test_fails_closed_when_a_required_compiled_lock_is_missing(self) -> None:
        (self.root / ".github/requirements/sbom.txt").unlink()
        result = self._run()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("compiled lock missing", result.stderr)

    def test_fails_closed_when_scanner_rejects_a_manifest(self) -> None:
        result = self._run(SCA_FAIL_LABEL="sbom")
        self.assertNotEqual(result.returncode, 0)


if __name__ == "__main__":
    unittest.main()
