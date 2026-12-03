"""Shared pytest fixtures for the shib-idp image tests.

Two kinds of test share this file:

* ``container`` tests (test_container.py) — assert things about the built image
  directly (files present, port 443 serving, /idp/status up, upstream versions
  current). They use the ``running_idp`` fixture: one bare ``docker run`` of the
  image under test.

* the ``e2e`` test (test_e2e_login.py) — a real SAML login driven through
  headless Chromium against the full IdP+SP+LDAP federation. It uses the
  ``idp_federation`` fixture: ``docker compose up`` of test-compose/, with the
  IdP service rebuilt FROM the image under test (via the BASE_IMAGE build arg).

The image under test is named by the ``IDP_TEST_IMAGE`` env var (the CI workflow
sets it to the freshly-built ``shib-idp_<tag>``); it defaults to the published
``i2incommon/shib-idp:latest5`` so a bare ``pytest`` works locally too.

Readiness is polled (IdP/Tomcat startup is ~1-2 min) rather than slept on, which
is the main robustness win over the retired bats suite.
"""

from __future__ import annotations

import os
import socket
import subprocess
import time
from pathlib import Path

import pytest
import requests
import urllib3

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

REPO_ROOT = Path(__file__).resolve().parent.parent
TEST_COMPOSE_DIR = REPO_ROOT / "test-compose"
COMPOSE_FILE = TEST_COMPOSE_DIR / "docker-compose.yml"

DEFAULT_IMAGE = "i2incommon/shib-idp:latest5"
IMAGE = os.environ.get("IDP_TEST_IMAGE", DEFAULT_IMAGE)

# Federation hostnames the test IdP and SP use (must resolve to loopback).
IDP_HOST = "idp.example.edu"
SP_HOST = "sptest.example.edu"
IDP_STATUS_URL = f"https://{IDP_HOST}/idp/status"
SP_SECURE_URL = f"https://{SP_HOST}:8443/secure/index.php"

# IdP + Tomcat are slow to come up; keep generous (and larger still under QEMU).
BOOT_TIMEOUT = int(os.environ.get("IDP_BOOT_TIMEOUT", "300"))


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #
def _run(cmd, **kwargs):
    """Run a command, returning the CompletedProcess (text mode, captured)."""
    kwargs.setdefault("text", True)
    kwargs.setdefault("capture_output", True)
    return subprocess.run(cmd, **kwargs)


def _compose(*args, check=True):
    """Invoke `docker compose` for the test-compose project.

    Run from the compose file's own directory so the relative build contexts
    (./idp/, ./data/, ./sp/) resolve, and pass IDP_TEST_IMAGE through so the
    BASE_IMAGE build arg picks up the image under test.

    BUILDX_BUILDER=default forces the compose build onto the docker-driver
    builder, which resolves the idp service's `FROM ${BASE_IMAGE}` from the LOCAL
    image store. In CI, docker/setup-buildx-action makes an isolated
    `docker-container` builder current; that one resolves FROM from a registry
    and fails with "pull access denied" on the local-only `shib-idp_<tag>` image.
    The main build + push-by-digest keep using the container builder (they need
    it for the gha cache and multi-arch); only this compose build is pinned to
    `default`. Harmless locally — `default` is already the docker driver there.
    """
    env = {**os.environ, "IDP_TEST_IMAGE": IMAGE, "BUILDX_BUILDER": "default"}
    cp = _run(
        ["docker", "compose", "-f", "docker-compose.yml", *args],
        cwd=str(TEST_COMPOSE_DIR),
        env=env,
    )
    if check and cp.returncode != 0:
        raise RuntimeError(
            f"`docker compose {' '.join(args)}` failed ({cp.returncode}):\n"
            f"{cp.stdout}\n{cp.stderr}"
        )
    return cp


def _wait_http(url, timeout, accept=lambda r: r.status_code < 500):
    """Poll an HTTPS URL (self-signed OK) until `accept(response)` is true."""
    deadline = time.time() + timeout
    last = ""
    while time.time() < deadline:
        try:
            r = requests.get(url, verify=False, timeout=5, allow_redirects=True)
            if accept(r):
                return r
            last = f"HTTP {r.status_code}"
        except requests.RequestException as exc:
            last = str(exc)
        time.sleep(3)
    raise TimeoutError(f"{url} not ready within {timeout}s (last: {last})")


def _ensure_hosts():
    """Make sure the federation hostnames resolve to loopback.

    CI adds these to /etc/hosts before pytest runs, so normally this just
    verifies. If missing and we're root, add them; otherwise fail with the fix.
    """
    missing = []
    for host in (IDP_HOST, SP_HOST):
        try:
            if socket.gethostbyname(host) not in ("127.0.0.1", "::1"):
                missing.append(host)
        except socket.gaierror:
            missing.append(host)
    if not missing:
        return
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        with open("/etc/hosts", "a", encoding="utf-8") as fh:
            fh.write(f"\n127.0.0.1 {' '.join(missing)}\n")
        return
    raise RuntimeError(
        f"These hostnames must resolve to 127.0.0.1 for the SAML flow: {missing}. "
        f"Add to /etc/hosts:  127.0.0.1 {IDP_HOST} {SP_HOST}"
    )


# --------------------------------------------------------------------------- #
# fixtures
# --------------------------------------------------------------------------- #
@pytest.fixture(scope="session")
def image_under_test():
    """The image name the suite builds/pulls assertions around."""
    return IMAGE


@pytest.fixture(scope="session")
def running_idp(image_under_test):
    """One bare `docker run` of the image under test, ready to serve /idp/status.

    Yields the container id. Used by the container-level checks (and reused for
    free by tests/checktomcatver.sh / checkidpver.sh, which find a running
    container matching the image name instead of launching their own).
    """
    cp = _run(["docker", "run", "-d", image_under_test])
    if cp.returncode != 0:
        pytest.fail(f"could not start {image_under_test}:\n{cp.stderr}")
    cid = cp.stdout.strip()

    try:
        deadline = time.time() + BOOT_TIMEOUT
        ready = False
        while time.time() < deadline:
            probe = _run(
                ["docker", "exec", cid, "curl", "-skf", "https://127.0.0.1/idp/status"]
            )
            if probe.returncode == 0:
                ready = True
                break
            time.sleep(3)
        if not ready:
            logs = _run(["docker", "logs", "--tail", "100", cid]).stdout
            pytest.fail(f"{image_under_test} did not serve /idp/status in {BOOT_TIMEOUT}s\n{logs}")
        yield cid
    finally:
        _run(["docker", "kill", cid])
        _run(["docker", "rm", "-f", cid])


@pytest.fixture(scope="session")
def idp_federation(image_under_test):
    """Bring up the full IdP+SP+LDAP stack (test-compose/) for the e2e login.

    The IdP is rebuilt FROM the image under test via BASE_IMAGE. Yields the URLs
    the browser drives. Tears the stack (and its LDAP volume) down afterwards.
    """
    _ensure_hosts()
    _compose("down", "-v", check=False)  # clear any leftover stack first
    _compose("up", "--build", "-d")
    try:
        _wait_http(IDP_STATUS_URL, BOOT_TIMEOUT)
        # SP is up once it answers at all (it 302s to the IdP when unauthenticated).
        _wait_http(SP_SECURE_URL, BOOT_TIMEOUT, accept=lambda r: True)
        yield {
            "idp_status_url": IDP_STATUS_URL,
            "sp_secure_url": SP_SECURE_URL,
            "idp_host": IDP_HOST,
            "sp_host": SP_HOST,
        }
    except Exception:
        logs = _compose("logs", "--no-color", check=False).stdout
        print("\n=== docker compose logs ===\n" + (logs or "")[-8000:])
        raise
    finally:
        _compose("down", "-v", check=False)
