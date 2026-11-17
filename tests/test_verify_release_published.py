"""The published-release verifier must check the tag identity and both digests."""

from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "verify-release.sh"
IDENTITY = "refs/tags/"


def _fixture(tmp: Path) -> None:
    (tmp / "astra-grc-ce-release-files.tar.gz").write_bytes(b"bundle")
    (tmp / "astra-grc-ce-api.spdx.json").write_bytes(b"{}")
    (tmp / "image-digests.txt").write_text(
        "ghcr.io/astra-ssj/astra-grc-ce-api@sha256:" + "a" * 64 + "\n"
        "ghcr.io/astra-ssj/astra-grc-ce-frontend@sha256:" + "b" * 64 + "\n",
        encoding="utf-8",
    )
    subprocess.run(
        ["sha256sum", "astra-grc-ce-release-files.tar.gz", "astra-grc-ce-api.spdx.json", "image-digests.txt"],
        cwd=tmp,
        check=True,
        stdout=(tmp / "SHA256SUMS").open("w", encoding="utf-8"),
    )
    (tmp / "SHA256SUMS.sigstore.json").write_text("{}\n", encoding="utf-8")


def _stub_cosign(bin_dir: Path, log: Path) -> None:
    stub = bin_dir / "cosign"
    stub.write_text(
        "#!/bin/sh\n"
        f"printf '%s\\n' \"$*\" >> {log}\n"
        "exit 0\n",
        encoding="utf-8",
    )
    stub.chmod(stub.stat().st_mode | stat.S_IEXEC)


def test_published_verifier_checks_bundle_and_both_digests(tmp_path: Path) -> None:
    _fixture(tmp_path)
    log = tmp_path / "cosign.log"
    bindir = tmp_path / "bin"
    bindir.mkdir()
    _stub_cosign(bindir, log)
    env = os.environ.copy()
    env["PATH"] = f"{bindir}{os.pathsep}{env['PATH']}"
    completed = subprocess.run(
        [str(SCRIPT), "--published", str(tmp_path), "v1.1.1-rc.1"],
        cwd=ROOT,
        env=env,
        check=False,
        capture_output=True,
        text=True,
    )
    assert completed.returncode == 0, completed.stderr
    recorded = log.read_text(encoding="utf-8")
    assert "verify-blob" in recorded
    assert IDENTITY in recorded
    assert recorded.count("verify ") >= 2
    assert "astra-grc-ce-api@sha256:" + "a" * 64 in recorded
    assert "astra-grc-ce-frontend@sha256:" + "b" * 64 in recorded


def test_published_verifier_rejects_a_foreign_digest(tmp_path: Path) -> None:
    _fixture(tmp_path)
    (tmp_path / "image-digests.txt").write_text(
        "ghcr.io/example/other@sha256:" + "c" * 64 + "\n"
        "ghcr.io/astra-ssj/astra-grc-ce-frontend@sha256:" + "b" * 64 + "\n",
        encoding="utf-8",
    )
    subprocess.run(
        ["sha256sum", "astra-grc-ce-release-files.tar.gz", "astra-grc-ce-api.spdx.json", "image-digests.txt"],
        cwd=tmp_path,
        check=True,
        stdout=(tmp_path / "SHA256SUMS").open("w", encoding="utf-8"),
    )
    log = tmp_path / "cosign.log"
    bindir = tmp_path / "bin"
    bindir.mkdir()
    _stub_cosign(bindir, log)
    env = os.environ.copy()
    env["PATH"] = f"{bindir}{os.pathsep}{env['PATH']}"
    completed = subprocess.run(
        [str(SCRIPT), "--published", str(tmp_path), "v1.1.1"],
        cwd=ROOT,
        env=env,
        check=False,
        capture_output=True,
        text=True,
    )
    assert completed.returncode != 0
    assert "unexpected reference" in completed.stderr
