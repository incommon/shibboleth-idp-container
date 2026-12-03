"""Container-level checks against the built image — the pytest replacement for
bats tests 010-060 (main.bats). No federation; these only need the image.

Version currency (050/060) stays INLINE and FATAL, matching the old behavior:
we reuse the existing checktomcatver.sh / checkidpver.sh unchanged. They find the
already-running container from the `running_idp` fixture, so they don't launch
their own or sleep.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent

pytestmark = pytest.mark.container


def _run(cmd, **kwargs):
    kwargs.setdefault("text", True)
    kwargs.setdefault("capture_output", True)
    return subprocess.run(cmd, **kwargs)


# 010 — image present ---------------------------------------------------------
def test_image_present(image_under_test):
    cp = _run(["docker", "image", "inspect", image_under_test])
    assert cp.returncode == 0, f"{image_under_test} not found:\n{cp.stderr}"


# 020 — key files baked into the image ---------------------------------------
def test_key_files_present(running_idp):
    expected = [
        "/opt/shibboleth-idp/credentials/idp-encryption.crt",
        "/opt/shibboleth-idp/credentials/idp-encryption.key",
        "/opt/shibboleth-idp/credentials/idp-signing.crt",
        "/opt/shibboleth-idp/credentials/idp-signing.key",
        "/usr/local/tomcat/",
        "/usr/bin/java",
    ]
    cp = _run(["docker", "exec", running_idp, "find", *expected])
    assert cp.returncode == 0, f"a key file is missing:\n{cp.stdout}\n{cp.stderr}"


# 030 — port 443 is listening inside the container ---------------------------
def test_port_443_listening(running_idp):
    cp = _run(
        ["docker", "exec", running_idp, "sh", "-c",
         "cat < /dev/null > /dev/tcp/127.0.0.1/443"]
    )
    assert cp.returncode == 0, "nothing listening on 443 inside the container"


# 040 — the IdP status page answers ------------------------------------------
def test_idp_status_page(running_idp):
    cp = _run(
        ["docker", "exec", running_idp, "curl", "-Iksf", "https://127.0.0.1/idp/status"]
    )
    assert cp.returncode == 0, "GET /idp/status did not return success"


# 050 — Tomcat version is current (inline + fatal) ---------------------------
def test_tomcat_version_current(running_idp, image_under_test):
    cp = _run([str(REPO_ROOT / "tests" / "checktomcatver.sh"), image_under_test],
              cwd=str(REPO_ROOT))
    assert cp.returncode == 0, f"Tomcat is behind the current release:\n{cp.stdout}"


# 060 — IdP version is current (inline + fatal) ------------------------------
def test_idp_version_current(running_idp, image_under_test):
    cp = _run([str(REPO_ROOT / "tests" / "checkidpver.sh"), image_under_test],
              cwd=str(REPO_ROOT))
    assert cp.returncode == 0, f"the IdP is behind the current release:\n{cp.stdout}"
