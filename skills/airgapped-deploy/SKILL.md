---
name: airgapped-deploy
description: "Prepares and verifies offline or air-gapped deployments (government on-prem): bundles images by digest, target-platform wheels, npm/pnpm stores, Helm charts, Hugging Face models, checksums and SBOMs; loads an internal registry; proves no runtime egress; refreshes vulnerability databases offline."
disable-model-invocation: true
---

# Air-gapped deployment

## When to use

Shipping software into a network with no internet route: building the bundle on a connected machine, transferring it, loading it inside, and proving the deployed system never tries to reach out. Also for auditing a deployment for hidden downloads. A host with an approved proxy or mirror needs less of this.

## Boundary

Building the bundle needs network access on the connected side; every step inside the enclave must work offline. Propose tool installs (Zarf, skopeo, Syft, osv-scanner) to the user instead of installing them. The transfer process and media rules are the customer's; ask for them.

An audit stops at a read-only report: inventory, bundle contents, manifests and egress findings. `zarf init`, `zarf package deploy`, registry pushes and `helm install` change the enclave. Run them only after the user approves that release for a named cluster, registry, namespace and package digest; approval to install tools or of the transfer process does not cover them.

## Procedure

1. **Inventory the target.** CPU architecture, OS and glibc level, Python minor version, Node version, Kubernetes or Compose, whether an internal OCI registry exists, and the transfer route and size limit. Then list everything the system fetches at build, install, start and first use: images, Python wheels, the Python interpreter itself, npm packages, Helm charts and their dependencies, model weights and tokenizers, OS packages, CA certificates, vulnerability databases.
2. **Pin everything.** Images by digest (`repo@sha256:...`; tags are mutable). Python from `uv.lock`, Node from `pnpm-lock.yaml`/`package-lock.json`, charts from `Chart.lock`, models by full 40-character commit hash.
3. **Build the bundle** (connected machine), one directory per artifact type:

```sh
skopeo copy --multi-arch all --preserve-digests \
  docker://registry.example.com/app@sha256:<digest> oci:bundle/images/app:1.4.2
docker image save --platform linux/amd64 -o bundle/images/worker.tar worker:1.4.2

uv export --frozen --no-dev --no-emit-project --format requirements.txt -o bundle/python/requirements.txt
python -m pip download --only-binary=:all: --platform manylinux_2_28_x86_64 \
  --platform manylinux2014_x86_64 --python-version 3.12 --implementation cp \
  -r bundle/python/requirements.txt -d bundle/python/wheels

pnpm fetch --prod

helm dependency build charts/app
helm package charts/app -d bundle/charts
```
   - `uv export` includes hashes unless `--no-hashes`; pip then runs in hash-checking mode. `--platform`/`--python-version` require `--only-binary=:all:` and default to the build machine, so set them all. Packages without target wheels fail here by design: build those on a machine matching the target.
   - Build the project's own wheel separately; `--no-emit-project` keeps the local path out of the requirements. The checked file is the install manifest; pip follows `-r`/`-c`, expands `${VAR}` and fetches direct URLs even under `--no-index`. Reject includes, editables, variables, local paths and URLs; this check prints only line numbers and must print nothing: `grep -nE '^[[:space:]]*(-[rce]|--(requirement|constraint|editable)|[./~])|\$\{|://|\.(whl|zip|t?gz|bz2|xz)([[:space:];]|$)|^[[:space:]]*[^#[:space:]][^#]*/' bundle/python/requirements.txt | cut -d: -f1`; replace such a dependency with a wheel you built, pinned by version and hash.
   - `skopeo --preserve-digests` fails rather than silently changing a digest; copy the whole index (`--multi-arch all`) when you pinned an index digest, or pin the platform-specific manifest. Use `docker image save` for locally built, tagged images; `--platform` fails if that platform is not in the local store.
   - pnpm: `pnpm fetch` fills the store from the lockfile alone; ship the store and run `pnpm install --offline --prod` inside, with the same `--prod` as the fetch, or it asks for never-fetched dev packages. npm: ship the cache and run `npm ci --offline`.
   - Models: fetch exactly the files the code loads.

```python
from huggingface_hub import snapshot_download
snapshot_download(repo_id="org/embedding-model", revision="<full commit hash>",
                  allow_patterns=["*.json", "*.safetensors", "*.txt"],
                  local_dir="bundle/models/embedding-model")
```
4. **Kubernetes targets: prefer Zarf** over hand-built bundles. `zarf package create . --confirm --signing-key cosign.key` pulls the images, charts, manifests, files and repositories in `zarf.yaml` into one `.tar.zst` with Syft SBOMs. Inside: `zarf init` seeds an in-cluster registry (or `--registry-*` flags point at an existing one) and an admission webhook that rewrites pod images to it; then `zarf package deploy <package> --key cosign.pub --verify=always --confirm` (`--verify` takes a value only with `=`; `--verify always` passes `always` as a second package argument). A disconnected `zarf init` needs the init package: on the connected side run `zarf tools download-init -o bundle/zarf` with the same Zarf version you ship and `-a <target arch>`, ship it with the matching `zarf` binary and checksum both; `zarf init` finds it in the working directory or beside the binary. Write `zarf.yaml` in the schema version (v1alpha1 or v1beta1) the installed Zarf uses. `--differential` packages only changed images and repos.
5. **Checksums and SBOMs.** `sha256sum` every file into `SHA256SUMS` (sign it if the customer has a signing process). SBOMs: `syft --from oci-dir bundle/images/app -o cyclonedx-json=bundle/sbom/app.cdx.json -o spdx-json=bundle/sbom/app.spdx.json` (`--from docker-archive` for `docker save` tars); for Python, `uv export --format cyclonedx1.5` (preview). Zarf: `zarf package inspect sbom <package> --output sbom/`.
6. **Vulnerability database.** Connected side: `OSV_SCANNER_LOCAL_DB_CACHE_DIRECTORY=bundle/osv osv-scanner --offline-vulnerabilities --download-offline-databases .` (or fetch `https://osv-vulnerabilities.storage.googleapis.com/<ECOSYSTEM>/all.zip` into `<dir>/osv-scalibr/<ECOSYSTEM>/all.zip`). Inside: set the same variable and run `osv-scanner --offline <path>`; commit-level scanning is unavailable offline. Re-ship the database with every update and record its date.
7. **Transfer and verify.** `sha256sum -c SHA256SUMS` on the far side before loading anything.
8. **Load inside.**
   - Images: `skopeo copy --multi-arch all --preserve-digests oci:bundle/images/app:1.4.2 docker://registry.internal/app:1.4.2`, or `docker image load -i worker.tar` then tag and push.
   - Charts: `helm push bundle/charts/app-1.4.2.tgz oci://registry.internal/charts`; install with `helm install app oci://registry.internal/charts/app@sha256:<digest>` and override image values to `registry.internal`.
   - Docker's `registry-mirrors` setting only mirrors Docker Hub, so every non-Hub reference must be rewritten (Zarf does this; Compose files and Helm values need it by hand).
   - Python: rerun the manifest check, then `python -m pip install --no-index --find-links wheels/ --require-hashes -r requirements.txt`. With uv, the same arguments (including `--require-hashes`) to `UV_OFFLINE=1 uv pip install`, and `UV_PYTHON_DOWNLOADS=never` with a bundled interpreter.
9. **Prove there is no runtime egress** (next section), then run the checklist.

## Runtime offline settings

| Component | Setting |
| --- | --- |
| Hugging Face libraries | `HF_HUB_OFFLINE=1` (no Hub HTTP calls; missing cache files raise), `HF_HUB_DISABLE_TELEMETRY=1` or `DO_NOT_TRACK=1`, `HF_HUB_DISABLE_UPDATE_CHECK=1`; `HF_HOME`/`HF_HUB_CACHE` to the bundled cache |
| transformers | Load from the local directory with `local_files_only=True` |
| uv | `UV_OFFLINE=1`, `UV_PYTHON_DOWNLOADS=never` |
| npm | `offline=true`, `audit=false`, `fund=false`, `update-notifier=false` |
| Qdrant | `QDRANT__TELEMETRY_DISABLED=true` (or `telemetry_disabled: true`) |
| Chroma | 1.5.4+ collects no product telemetry; check the setting for older versions |

Hugging Face reads its variables at import time; set them in the unit or container environment. Without `HF_HUB_OFFLINE`, even cached files trigger a version-check request.

## Proving no egress

- Smoke-test each image with no network: `docker run --rm --pull=never --network none <image> <startup or self-test command>`; any download then fails loudly. `--network none` does not stop the daemon pulling a missing image; `--pull=never` errors instead.
- Run the full stack once in a staging enclave with outbound traffic blocked and logged; exercise first-use paths (model load, embedding, tokenizer, PDF/OCR libraries, admin UI assets from CDNs). Any blocked connection or DNS lookup is a defect to fix in the bundle, not a firewall exception.
- Search code and configs for hard-coded hosts: `huggingface.co`, `pypi.org`, `registry.npmjs.org`, `docker.io`, `ghcr.io`, CDN URLs, telemetry endpoints.

## Pitfalls

- A chart's default `image.repository` or a sidecar/init image still pointing at a public registry.
- Model loaded by repo name with a branch: offline it needs a cached commit mapping; load from the local path instead.
- The Hugging Face cache (`HF_HUB_CACHE`) uses symlinks; copying it with a tool that drops them breaks or duplicates files. Prefer `local_dir` bundles (their `.cache/huggingface/` metadata folder may be removed).
- Expired TLS certificates or CA bundles inside the enclave; ship the internal CA and point tools at it (uv honors `SSL_CERT_FILE`).

## Pre-deployment checklist

- [ ] Every image referenced by digest and present in the internal registry; no public registry hostnames left in manifests, values or Compose files.
- [ ] Python, Node, Helm dependencies install with network disabled; hashes verified.
- [ ] Interpreter and runtime versions match the target; wheels match its platform tags.
- [ ] Models present at pinned revisions; offline variables set in the service environment.
- [ ] `SHA256SUMS` verified after transfer; signatures verified where used.
- [ ] SBOMs delivered for each image and the Python environment.
- [ ] Offline vulnerability scan run against a database of recorded date; findings reported.
- [ ] Stack started with egress blocked and no blocked-connection log entries during a full user journey.
- [ ] Update path rehearsed: the next bundle (or Zarf differential package) loads over this one.

## Sources

- https://docs.zarf.dev/getting-started/ , /ref/create/ , /ref/packages/ , /ref/components/ , /ref/init-package/ , /ref/sboms/ , /commands/zarf_package_create/ , /commands/zarf_package_deploy/ , /commands/zarf_init/ , /commands/zarf_tools_download-init/
- https://github.com/zarf-dev/zarf/blob/main/src/cmd/package.go (`--verify` NoOptDefVal, deploy `MaximumNArgs(1)`)
- https://docs.docker.com/reference/cli/docker/image/save/ , /image/load/ , /image/pull/
- https://docs.docker.com/docker-hub/image-library/mirror/
- https://docs.docker.com/engine/network/drivers/none/ , https://docs.docker.com/reference/cli/docker/container/run/ (`--pull`)
- https://github.com/containers/skopeo/blob/main/docs/skopeo-copy.1.md
- https://helm.sh/docs/topics/registries/ , /helm/helm_package/ , /helm/helm_dependency_build/
- https://docs.astral.sh/uv/reference/settings/ , /reference/environment/ , /reference/cli/ , /concepts/projects/export/ , /concepts/projects/sync/
- https://pip.pypa.io/en/stable/cli/pip_download/ , /cli/pip_install/ , /topics/repeatable-installs/ , /reference/requirements-file-format/
- https://pnpm.io/cli/fetch
- https://docs.npmjs.com/cli/v11/ : using-npm/config , commands/npm-ci
- https://google.github.io/osv-scanner/usage/offline-mode/
- https://github.com/anchore/syft , https://oss.anchore.com/docs/guides/sbom/scan-targets/
- https://huggingface.co/docs/ : huggingface_hub/package_reference/environment_variables , huggingface_hub/guides/download , transformers/installation
- https://qdrant.tech/documentation/ops-configuration/usage-statistics/
- https://docs.trychroma.com/docs/overview/oss.md
