# Moving the `shib-idp` repo to GitHub Enterprise Cloud (GHEC)

Plan — mirrors what we did for the `login` repo
(`../login.at.internet2.edu_repo/GHEC_migration.md`), **adapted to this repo's two
big differences:**

1. **This repo pushes to Docker Hub (`i2incommon/shib-idp`), not AWS ECR.** The
   entire AWS half of the `login` plan — OIDC provider, IAM push role, two-account
   ECR split, ECS auto-deploy — **does not apply here.** It is replaced by one
   small thing: a Docker Hub access token stored as a GitHub secret.
2. **This repo has a real test suite** (`bats tests`), including a full-cycle SAML
   login test — unlike `login`, whose Jenkins `Test` stage was a stub. Porting
   that suite is the main work.

> **Status (2026-12-03): ✅ ACCEPTANCE GATE MET — green build + publish on both
> arches.** On branch `ghec-migration` the full pipeline went green end-to-end
> (static checks → build → container tests → **Playwright SAML login** → Trivy →
> multi-arch publish) and pushed `i2incommon/shib-idp:ghec-migration` to Docker Hub
> for **amd64 and arm64**. Repo mirror-pushed (`incommon/shibboleth-idp-container`);
> Docker Hub creds ✅; `SLACK_BOT_TOKEN` org secret ✅; `SLACK_CHANNEL` repo var set.
> **Three workflows** live — reusable `_checks.yml` gate called by
> `build-push-dockerhub.yml` (push) and `pr-checks.yml` (PRs), see §2.
> **Resolved during bring-up:** native `ubuntu-24.04-arm` runners ARE available (no
> QEMU needed); the arm64 SP image + both Rocky bases have arm64 variants; the
> Trivy fatal gate is OS-only (matches Jenkins — see §6). Bring-up fixes: hadolint
> ADD→COPY; compose builds on the `default` builder; runner disk cleanup; two
> arm64-only package issues in the LDAP fixture (curl-full, php71-mcrypt).
> **Still pending (owner):** enable GHAS (SARIF upload no-ops until then); set the
> branch-protection ruleset + required PR check (§5); then cut over (§8).
> **Next step:** propagate the workflow to `master`/release branches and retire the
> old `bats`/`webisoget` harness (§8) now that pytest is green.

### Resolved decisions (your answers, 2026-12-02)
| # | Decision | Resolution |
|---|---|---|
| 1 | GHEC org | **`incommon`** (not `internet2-ti`). Repo already created. |
| 2 | Repo name | **`shibboleth-idp-container`** (renamed from `shib-idp`). |
| 3 | Docker Hub creds | **Done.** `DOCKERHUB_USER` = repo **variable**; `DOCKERHUB_TOKEN` = repo **secret**. |
| 4 | Slack | **Reuse** the existing bot token; post to `#trusted-access-platform-build-log`. |
| 5 | GHES archive / Jenkins disconnect | Owner will do **at the appropriate time** (cutover). |
| 6 | Trigger branches | **All branches** (`branches: ['**']`) — see the nuance in §2. |
| 7 | Test scope | **Full-cycle SAML test is critical to every published build** — the whole `bats` suite gates each push, on **both** arches. |
| 8 | Multi-arch | **Matrix on native runners** (amd64 + arm64), each fully tested before the manifest is published. |

**⚠️ The published image name is NOT the GitHub repo name.** The GitHub repo is
`incommon/shibboleth-idp-container`, but the Docker Hub image stays
**`i2incommon/shib-idp`** (from `common.bash`: `maintainer="i2incommon"` +
`imagename="shib-idp"`). Consumers pull `i2incommon/shib-idp` and that must not
change. The workflow therefore hardcodes the image name from `common.bash` — it
must **not** use `github.event.repository.name` (which is what `login`'s ECR
workflow did).

**Current state**
- GHES remote: `git@github.internet2.edu:docker/shib-idp.git`
- GHEC target: `git@github.com:incommon/shibboleth-idp-container.git` (created, **not** mirror-pushed yet).
- Default branch today: `master` (keep).
- No `.github/workflows/` yet. The pipeline today is the `Jenkinsfile`.
- Docker Hub image (unchanged): `i2incommon/shib-idp`.

---

## What shib-idp's pipeline does today

From the `Jenkinsfile` (multibranch, self-hosted node labeled `docker-multi-arch`):

**Set build context (branch → tag) → Clean → Build (buildx amd64 + arm64) → Test (`bats tests`) → Scan (Trivy) → Push (multi-arch manifest to Docker Hub) → Cleanup → Slack.**

Branch/tag model (**branch-driven, no git tags**):
- `master` → image tag `latest`
- any other branch → image tag = the branch name (e.g. `5.3.0_20261202_rocky9_multiarch`)
- Image name is always `i2incommon/shib-idp`; only the tag changes.

Credential today: `DOCKERHUBPW = credentials('tieradmin-dockerhub-pw')`, used as
`docker login -u tieradmin -p $DOCKERHUBPW` — pushes authenticate as `tieradmin`
into the `i2incommon` namespace. (GHA replaces this with the `DOCKERHUB_USER` /
`DOCKERHUB_TOKEN` pair already added to the repo.)

**Stages that disappear on GHA:** `Clean` and `Cleanup` (ephemeral runners — nothing
to clean) and, with `Clean`, the `github.internet2.edu/docker/util.git` GHES
dependency (`bin/destroy.sh`). The Jenkins HTML-report plugin for Trivy output is
replaced by the run summary + Security tab.

---

## 1. Move the repo itself
- [x] Repo **created** in `incommon` as `shibboleth-idp-container` (internal/private). ✅
- [x] **Mirror-push** done ✅ (`git clone --mirror git@github.internet2.edu:docker/shib-idp.git` → `git push --mirror git@github.com:incommon/shibboleth-idp-container.git`). Brought `master`, `latest5`, and every version-dated branch (no tags exist).
- [ ] **Set the default branch** to `master`.
- [ ] **Recreate teams/collaborators & permissions** in `incommon`.
- [ ] **Repoint local clones:** `git remote set-url origin git@github.com:incommon/shibboleth-idp-container.git`. (This working copy currently points at the GHES remote.)
- [ ] **Repo settings:** merge options, auto-delete head branches, etc.

## 2. The GitHub Actions workflows
Three files, so the **same gate** runs on pushes and on pull requests without
duplicating the test logic (enroll's `_checks.yml` + `pr-checks.yml` pattern,
adapted — see the note below on why the *build* is inside the gate here):

| File | Trigger | Role |
|---|---|---|
| **`_checks.yml`** | `workflow_call` (reusable) | The single definition of the gate: static checks → native-matrix **build** both arches → **pytest + Playwright** → Trivy. Takes a `push` input; when `true` it also pushes-by-digest and publishes the manifest. |
| **`build-push-dockerhub.yml`** | `on: push` (all branches) | Slack start/result + calls `_checks.yml` with `push: true` → build, test **and publish** to Docker Hub. |
| **`pr-checks.yml`** | `on: pull_request` | Calls `_checks.yml` with `push: false` → build + test both arches, **publish nothing**. Make its `checks` job a required status check to gate merges. |

**Why the build lives *inside* the reusable gate (unlike enroll).** Enroll's tests
are hermetic (in-memory SQLite, mock SSO) so they run natively with no image, and
its `_checks.yml` tests without building. shib-idp's suite **needs the built image**
(the container checks boot it; the e2e rebuilds the compose stack `FROM` it via
`BASE_IMAGE`), so build + test are inseparable and both live in `_checks.yml`. The
push is then just a trailing, `inputs.push`-gated step on the already-tested image —
PRs exercise the exact same build + test path, they just stop before publishing.

**Triggers — "all branches" (decision #6):**
```yaml
on:
  push:
    branches: ['**']
  workflow_dispatch:
```
**The nuance you asked about — "is 'all' a bad idea?" → No, and here's why it's
actually safe:** a GitHub Actions workflow only runs from a branch **that contains
the workflow file**. The historical version-dated branches won't have
`.github/workflows/build-push-dockerhub.yml`, so the one-time **mirror-push will not
kick off 35 simultaneous builds** — nothing triggers on branches without the file.
Only branches you add the workflow to will build. Practical consequence: **cut each
new release branch from a branch that already has the workflow** (e.g. `master`) so
the file propagates and the new branch builds automatically — exactly the Jenkins
multibranch behavior, minus the surprise mass-build. (If you ever did want to stop a
specific branch from building without deleting the file, add a `paths-ignore` or a
branch guard; not needed now.)

**Jobs (defined in `_checks.yml`, run by both callers):**
- `context` — map ref → image tag: `master` → `latest`, else the branch name with `/` → `-`. Surfaced as the reusable workflow's `image`/`tag` outputs.
- `static-checks` — `hadolint` on the Dockerfile + a YAML syntax sweep of config/compose (cheap Tier-0 gate).
- `build-test` — **matrix: `{amd64 → ubuntu-latest, arm64 → ubuntu-24.04-arm}`, `fail-fast: false`.** Per arch, natively: buildx + Docker Hub login → build `--load` (no-cache) tagged `shib-idp_<tag>` → **pytest gate** (container checks + the Playwright SAML login — see §7a) → **Trivy fatal-on-CRITICAL** gate → *(push only)* push the arch **by digest** (cache-reused from the test build) and emit the per-arch digest. The Docker Hub login stays unconditional (even PR builds pull base/compose images — logging in dodges the anonymous rate limit); only the push/export/upload-digest steps are gated on `inputs.push`.
  - **arm64 runner vs QEMU (both wired):** prefers the native `ubuntu-24.04-arm` runner. If that runner isn't in the GHEC plan, switch to QEMU by changing the arm64 matrix `runner` to `ubuntu-latest` — a conditional `setup-qemu-action` step activates automatically. QEMU works but the full-cycle test runs emulated and is much slower (the job's `timeout-minutes` is 120 to allow for it).
- `merge` — *(push only; `if: inputs.push`)* assemble + push the multi-arch manifest `i2incommon/shib-idp:<tag>` from both digests via `docker buildx imagetools create`. **Only runs if both arches passed**, so a failed full-cycle test on either arch means nothing is published (satisfies decision #7).

**Push-side wrapper (`build-push-dockerhub.yml`):** `notify-start` (Slack) → `checks`
(the `_checks.yml` call, `push: true`) → `notify-done` (Slack, reporting the gate's
aggregate result + the published `image:tag`). Slack lives only on the push side; PRs
run silent. *(Trade-off: `notify-done` now reports one aggregate pass/fail for the
whole gate rather than the old per-stage `checks / build+test / publish` breakdown —
the per-job detail is still on the Actions run page.)*

**Semantics this gives you:** the tag `i2incommon/shib-idp:<tag>` appears on Docker
Hub **only after both amd64 and arm64 built, passed the full pytest + Playwright
suite, and passed the Trivy CRITICAL gate** — and every PR is held to that same
build + test path before merge. No partially-tested manifest is ever published.

## 3. Docker Hub access — DONE
- [x] `DOCKERHUB_USER` (repo **variable**) and `DOCKERHUB_TOKEN` (repo **secret**) added.
- Workflow logs in with `docker/login-action` using `${{ vars.DOCKERHUB_USER }}` / `${{ secrets.DOCKERHUB_TOKEN }}`.
- **Security note (vs ECR/OIDC):** this is a long-lived stored credential (unlike
  `login`'s keyless OIDC). Keep the token scoped **Read & Write** (not Delete/Admin),
  prefer an org/bot-owned account over a person's, and rotate on a schedule.

## 4. Secrets & variables
- **Variable:** `DOCKERHUB_USER` ✅, `SLACK_CHANNEL` ✅ (set to `trusted-access-platform-build-log` — a bare name resolves fine; `#name` or the channel ID also work). Default if unset: `#trusted-access-platform-build-log`.
- **Secrets:** `DOCKERHUB_TOKEN` ✅, and `SLACK_BOT_TOKEN` ✅ (now present as an **org secret** — visible to this repo's workflows, so the notify jobs can post).
- **No runtime secrets in CI.** The IdP's runtime config/keys live in the deployment layer, not the image build.

## 5. Branch protection & Dependabot
- [ ] Keep `master` as default branch (auto-protects from deletion).
- [x] **`.github/dependabot.yml`** added (`github-actions` ecosystem, weekly) ✅. Dependabot reads it from the **default branch**, so turn on Dependabot alerts/security updates in Settings → Code security once `master` carries the file.

### Branch-protection ruleset — steps (owner, in GHEC UI)
**Basic protection** (recommended regardless of PR usage):
1. Repo **Settings → Rules → Rulesets → New ruleset → New branch ruleset**.
2. Name it (e.g. `protect-release-branches`); **Enforcement status: Active**.
3. **Target branches → Add target**: include the default branch (`master`) and
   your release-branch pattern (e.g. `fnmatch`: `*_rocky*_multiarch`, plus any
   version-dated pattern you cut). You can add several targets.
4. Under **Rules**, enable **Restrict deletions** and **Block force pushes**.
5. **Create**. (Single-maintainer, push-to-branch flow → stop here; no required PRs.)

**Optional — gate merges on the test suite** (only if you start using PRs):
6. Open one PR first so `pr-checks.yml` runs once — that registers the check names.
7. Edit the ruleset → enable **Require a pull request before merging** (set required
   approvals to 0 if solo) **and Require status checks to pass**.
8. In **Require status checks**, search and add the two legs — they appear as
   **`checks / Build, test and push amd64`** and **`checks / Build, test and push
   arm64`** (the `checks` job in `pr-checks.yml` calling `_checks.yml`). Also tick
   **Require branches to be up to date before merging** if you want.
9. **Save.** Now a PR into a protected branch can't merge until both legs pass.
   *(This is why `pr-checks.yml` has no `paths-ignore`: a required check that gets
   skipped by a path filter stays "pending" forever and blocks the PR.)*

## 6. Security features on GHEC
- **Dependabot** — free, no GHAS.
- **Trivy → Security tab** via SARIF — needs GHAS on a private/internal repo (the upload step is `continue-on-error`, so it no-ops without GHAS; the fatal CRITICAL gate works regardless).
- **Trivy gate scope (matches Jenkins' deliberate choice):** the SARIF *report* scans `os,library` (HIGH,CRITICAL) for full visibility, but the **fatal gate scans OS packages only** (`TRIVY_PKG_TYPES=os`, `--ignore-unfixed`, CRITICAL). The Jenkinsfile did exactly this — its `os,library` fatal line is commented, the `os` one active — because the image repackages upstream Shibboleth, whose bundled Java jars (netty, bouncycastle, etc.) carry CVEs this project can't fix without an upstream release. Those still surface in the report/Security tab; they just don't block a build. First green build (2026-12-03) hit two such CRITICALs (netty-handler `CVE-2026-75595`, bcprov-jdk18on `CVE-2026-8763`) — track upstream, or add a `.trivyignore` if you later want a library gate that whitelists known-unfixable ones.
- **Secret scanning + push protection** — needs GHAS; worth enabling.
- **CodeQL** — low value here (Dockerfile + shell + config, not an app codebase). Skip.
- ⚠️ **GHAS is not enabled yet (2026-12-02).** Until it is, the "Upload Trivy SARIF" step simply no-ops (`continue-on-error`) and secret scanning is unavailable — **the build is unaffected**, and the Trivy **fatal-on-CRITICAL gate still runs** (it doesn't need GHAS). Enable GHAS later to light up the Security tab + secret scanning.

## 7. Decisions — RESOLVED
See the table at the top. In short: org `incommon`, repo `shibboleth-idp-container`,
all branches trigger, full `bats` suite (incl. full-cycle) gates every build on both
arches, matrix on native runners, Docker Hub creds in place, Slack reused.

## 7a. Testing — modernized to pytest + Playwright (implemented 2026-12-03)
The antiquated `bats` + `webisoget` harness is **replaced by a pytest suite** (the
single runner) with a **Playwright + headless Chromium** end-to-end login — the
same browser-driven idiom used in the enroll service. The containerized IdP+SP+LDAP
stack stays (a real SAML login needs it); only the driver and the wrapper changed.

**New files (all under `tests/`):**
- `requirements-dev.txt` — `pytest`, `pytest-playwright`, `requests`.
- `pytest.ini` — config + `container` / `e2e` markers.
- `conftest.py` — lifecycle fixtures:
  - `running_idp` — one bare `docker run` of the image under test, **polled** to
    readiness on `/idp/status` (replaces `sleep 25/60/120`).
  - `idp_federation` — `docker compose up --build` of `test-compose/`, with the IdP
    rebuilt **FROM the image under test** via the new `BASE_IMAGE` build arg
    (replaces `fulltest.sh`'s in-place `sed`). Polls IdP + SP readiness, dumps
    `docker compose logs` on failure, and `down -v`s afterwards.
- `test_container.py` — the old 010–060 as pytest cases. **050/060 stay inline and
  FATAL** (decision #2): they call the existing `checktomcatver.sh` /
  `checkidpver.sh` unchanged, which reuse the already-running `running_idp`
  container (no extra boot).
- `test_e2e_login.py` — the old 070, as Playwright: drive the SP secure URL → IdP
  login (`kwhite`/`password`) → attribute release → assert the SP page shows the
  released `mail` (`kwhite@example.edu`). `ignore_https_errors` for the self-signed
  certs; `--no-sandbox` when root; screenshots + traces captured on failure.

**Image-under-test wiring:** the workflow builds `shib-idp_<tag>` (`--load`) and
exports `IDP_TEST_IMAGE=shib-idp_<tag>`; `conftest.py` and the compose `BASE_IMAGE`
arg both read it, so the exact image that gets pushed is the one tested. Default
(`i2incommon/shib-idp:latest5`) keeps `pytest` / `docker compose up` working locally.

**Compose stack modernized:** dropped the obsolete `version:` key; `docker compose`
(v2) is used directly — so the earlier **v1 shim is gone**. `webisoget` (a C tool
compiled from an unmaintained GitHub repo at every run) is **no longer invoked** —
its removal is a supply-chain win; delete the dir at cutover (§8).

**Arch / Chromium:** the e2e uses Playwright's **bundled Chromium**
(`playwright install --with-deps chromium`), which exists for both amd64 and arm64
(Google ships no arm64 Chrome for Linux). Under the QEMU fallback only the IdP
*container* is emulated — **Chromium runs natively** on the amd64 host and drives it
over loopback, so the e2e is far less painful under QEMU than a fully-emulated test.

**Two things to confirm on the first real run (on each arch):**
1. **arm64 SP image** — the stack builds `SP ← i2incommon/shibboleth_sp:3.6.1_11302026_rocky9_multiarch`
   (use the `rocky10` variant on rocky10 branches; per-branch value in
   `test-compose/sp/Dockerfile`). Confirm its arm64 variant pulls.
2. **Selector resilience** — the e2e targets the stock Shibboleth login form
   (`input[name=j_username|j_password]`) and advances through any attribute-release
   consent generically. If a view is customized later, re-check the selectors.
Treat the first green e2e on **both** arches as the migration's acceptance gate.

## 8. Retire / transition (owner-driven, decision #5)
- [x] **Pipeline validated** — green build → pytest (incl. Playwright login) → multi-arch publish on both arches (2026-12-03, `ghec-migration`).
- [x] **Removed the `Jenkinsfile`** from the GHEC repo (2026-12-03, on `ghec-migration`).
- [x] **Deleted the retired test harness** (2026-12-03): `tests/main.bats`, `tests/fulltest.sh`, `tests/cleanup.sh`, `tests/sptest.login`, and the whole `test-compose/webisoget/` dir. *(Still present as further legacy cruft, not yet removed: `tests/clairscan.sh` + `tests/centos7-clair-whitelist.yaml` — the old Clair scanner, superseded by Trivy.)*
- [ ] **Disconnect Jenkins** (org-level integration): **archive the GHES repo, then re-scan the org** so the multibranch job is dropped (no job ⇒ no webhook trigger *and* no manual "Build Now"). Deleting the webhook alone does **not** stop a manual Build Now. *(Confirm which Jenkins org folder scans the `docker` GHES org — it may differ from the one that scanned `login`/`enroll` under `ICP-OPs`.)*
- [ ] **Archive the old GHES repo** (`docker/shib-idp`) → read-only; add a README note pointing to the GHEC location.
- [ ] **Update references** that assumed the GHES remote or Jenkins flow. Note `fulltest.sh` rewrites `test-compose/idp/Dockerfile`'s `FROM` at test time (self-contained — fine). Docker Hub coordinates don't change, so anything that pulls `i2incommon/shib-idp:<tag>` is unaffected.

---

### Suggested next step
✅ **Acceptance gate met** — the full pipeline (incl. the Playwright login) is green on
both arches on `ghec-migration`, and a multi-arch image is published. Remaining work:

1. **Propagate the workflow to the real branches.** Merge `ghec-migration` → `master`
   (so `master` builds and publishes `:latest`) and cut each live release branch from a
   branch that already has `.github/workflows/` so it builds (§2).
2. **Retire the old harness** now that pytest is green: delete `tests/main.bats`,
   `tests/fulltest.sh`, `tests/cleanup.sh`, the `test-compose/webisoget/` dir, and
   remove the `Jenkinsfile` (§8). Optionally parallel-run first.
3. **Branch protection + required PR check** (§5): add the ruleset and mark the
   `pr-checks.yml` checks required so the gate blocks merges.
4. **Enable GHAS** to light up the Security tab (Trivy SARIF) + secret scanning (§6).
5. **Cut over:** archive the GHES repo, disconnect Jenkins (§8).

The `ghec-migration` tag on Docker Hub is a throwaway from this validation run and can
be deleted once `master`/release builds publish the real tags.
