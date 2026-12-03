# Bianbu Agent Runtime Native riscv64 Build

[English (primary)](BUILDING.md) | [简体中文](BUILDING.zh-CN.md)

This document explains how to build `bianbu-agent-runtime` natively on a SpacemiT K3 (`riscv64`, Bianbu Desktop), and how to build and install its Debian package. Only native riscv64 builds are supported; no cross-compilation flow is provided.

Version numbers come from the repository itself: the Debian version is at the top of [debian/changelog](debian/changelog), the source metadata is in [pyproject.toml](pyproject.toml), and the dependency lock is [uv.lock](uv.lock). This document does not copy these values, so it cannot drift from the repository. The console port is likewise not a fixed value: after DEB installation it is derived from the service account UID (§7); only `config/development.yaml` in the source tree fixes `9899`.

> Verify the required dependency sources and Gateway version for the target environment.

## 1. Supported environment and tools

| Item | Requirement |
| --- | --- |
| Architecture/OS | SpacemiT K3, `riscv64`, Bianbu Desktop |
| Python | `>=3.14,<3.15` (`pyproject.toml`; `.python-version`) |
| Build backend | hatchling `>=1.27,<2` (`pyproject.toml`) |
| Python package manager | `uv 0.11.x`; `debian/rules` invokes it via `python3 -m uv` and pre-checks the version at the start of the build |
| C/C++ | `gcc`, `libfst-dev` (`debian/control`) |
| Debian tooling | `debhelper-compat (= 13)`, `dpkg-dev`, `python3.14`, `python3-hatchling`, `python3-pip`, `curl` (`debian/control`) |
| Runtime dependencies | `systemd`, `polkitd`, `adduser`, `ca-certificates`, `auditd`, `python3.14`, plus `spacemit-ai-gateway`, `bianbu-agent-memory`, `bianbu-agent-securityd`, `bibit-intent`, `agent-browser`, `searxng`, `llama.cpp-tools-spacemit`, `libfst26` (`debian/control`) |

Building Runtime itself does not require CMake, Node or Rust; Python 3.14 is a hard requirement.

## 2. Get the source

Public source: [spacemit-com/bianbu-agent-runtime](https://github.com/spacemit-com/bianbu-agent-runtime). Use the build instructions for the revision you check out; public source availability does not imply access to the internal package sources.

From the repository root, check and record the source revision:

```bash
git status --porcelain   # should be empty
git rev-parse HEAD
```

## 3. System dependencies

```bash
sudo apt-get update
sudo apt-get install -y --no-install-recommends \
  build-essential git curl ca-certificates \
  python3.14 python3.14-venv python3-pip python3-hatchling \
  libfst-dev debhelper dpkg-dev
```

`uv 0.11.x` has to be prepared separately. `debian/rules` does not use a standalone `uv` command; it defines `UV` as `python3 -m uv`: at the start of the build it runs `python3 -m uv --version`, and the output must match the `uv 0.11.` pre-check. When it does not match, the rules fall back to `python3 -m pip install 'uv>=0.11,<0.12' ... --break-system-packages` to install it from an internal source hard-coded in the rules. That fallback installs uv directly into the system-wide Python, so treat it only as an emergency path for this repository's CI; **do not** treat it as the default for a clean or public environment. The recommendation is to install uv 0.11.x into a separate tool venv first and put that venv's `python3` first in `PATH`, so that `python3 -m uv` hits the pre-check:

```bash
uv_tools=$(mktemp -d)
python3.14 -m venv "$uv_tools"
"$uv_tools/bin/python" -m pip install 'uv==0.11.*'
export PATH="$uv_tools/bin:$PATH"
python3 -m uv --version   # must match debian/rules' `^uv 0\.11\.`
```

The source-tree build (§4) calls the `uv` command directly; it is the same tool as `python3 -m uv` in the DEB build. The `bashlex` in `debian/requirements-extra.txt` and the `sqlite_vec` wheel downloaded by `debian/rules` also point to internal sources (hard-coded inside `debian/rules`; this document does not repeat the full URLs); a public build needs accessible replacement sources (see §11).

## 4. Source-tree build

```bash
uv sync --locked
uv build
uv run bianbu-agent --config config/development.yaml --help
```

Notes:

- `uv sync --locked` installs according to `uv.lock`. `pyproject.toml` configures the Spacemit explicit index and the default Tsinghua PyPI index; the riscv64 wheels (cffi/cryptography/orjson etc.) come from the Spacemit index; a public environment must replace these indexes with accessible sources, otherwise `--locked` cannot complete.
- The default listener in `config/development.yaml` is `0.0.0.0:9899`; change it to `127.0.0.1` when using it only on the local machine.
- A global model must exist before the first run: `bianbu-agent ... model bootstrap-chat` interactively asks for the Provider ID, the OpenAI-compatible Base URL, the model name and the API Key, and creates and activates the first global model (`current_model` in `models/index.yaml`). Model entries are immutable `models/entries/<provider_id>__<model>.yaml` files that carry their own connection information and credentials; Experts without a pinned model share this selection; records that pin `provider`/`name` use that pinned selection instead. When no model is selected, a Run fails with `global_model_required`, and the console guides the user to add a model. Do not commit real API keys to the repository.

## 5. Debian package build

```bash
dpkg-buildpackage -us -uc -b
```

Key steps in `debian/rules`:

- Create a relocatable venv with `uv venv --clear --relocatable --system-site-packages --python /usr/bin/python3.14`, reusing the system Python 3.14 and the system site-packages;
- Install the locked dependencies with `uv sync --locked --no-dev --no-install-project`; on riscv64 append `--no-install-package sqlite-vec` and install the wheel verified below instead;
- Install `debian/requirements-extra.txt` (`bashlex`);
- On riscv64, download the `sqlite_vec` wheel and verify its SHA256;
- Install this project with `uv pip install --no-deps --reinstall --no-build-isolation .` (the dependencies were installed in the previous step, hence `--no-deps`);
- Clean build leftovers from the venv, such as `__pycache__`, `activate*` and `CACHEDIR.TAG`;
- In `override_dh_auto_test`, run the build-dependency, source-package contract, offline-install, desktop-cleanup, postrm-cleanup, starter-profile and system-profile checks under `debian/tests/`, plus `bianbu-agent --help`;
- In the install phase, copy the venv and wrapper, install the systemd units, polkit rules and tmpfiles, copy `resources/` to `/usr/share/bianbu-agent-runtime`, render the starter Agent, and pre-compile the venv bytecode.

The build needs access to the private sources described above; `dpkg-buildpackage` itself does not need root, but the sources and wheels for `uv`/pip must be available.

The artifact is written to the parent directory of the source tree, named like `bianbu-agent-runtime_<DEB version>_<arch>.deb`.

## 6. Package contents

| Path | Content |
| --- | --- |
| `/usr/lib/bianbu-agent-runtime/venv` | Locked Python venv |
| `/usr/bin/bianbu-agent` | CLI wrapper |
| `/usr/bin/bianbu-agent-runtime` | Runtime entry point |
| `/usr/bin/bianbu-agent-runtime-token` | Management credential helper |
| `/usr/share/bianbu-agent-runtime/` | Resource tree: `config.yaml`, Agents, MCP, skills, plugins; no model entries or API credentials are shipped |
| `/usr/lib/systemd/system/bianbu-agent-runtime.service` | System-level Runtime service |
| `/usr/lib/systemd/system/bianbu-agent-runtime-register.service` | Registration/preparation before start |
| `/usr/lib/systemd/system/bianbu-agent-runtime-keepalive.{service,timer}` | Keep-alive |
| `/usr/share/polkit-1/rules.d/60-bianbu-agent-runtime.rules` | polkit rules |
| `/usr/lib/tmpfiles.d/bianbu-agent-runtime.conf` | Runtime directories |

## 7. Install, configure, start, port

```bash
package_version=$(dpkg-parsechangelog -S Version)
package_arch=$(dpkg-architecture -qDEB_HOST_ARCH)
sudo apt install "../bianbu-agent-runtime_${package_version}_${package_arch}.deb"
sudo systemctl status bianbu-agent-runtime.service
```

- The service is **system-level**, with `WantedBy=multi-user.target` (`debian/bianbu-agent-runtime.service`); it starts at boot and is independent of who logs in.
- The default is `User=bianbu-runtime`; during installation postinst resolves the device user and writes `/etc/systemd/system/bianbu-agent-runtime.service.d/10-service-user.conf` (`debian/postinst`). When no device user is found, the `bianbu-runtime` fallback account is kept.
- The service has `Requires=bianbu-securityd.service` and `After=...bianbu-agent-runtime-register.service`.
- The console port is derived from the service account UID: UID 1000 and UIDs below 1000 use `9899`; others use `9899 + ((uid - 1000) % 55637)` (`debian/provision-user.py`; see [README.md](README.md) and [debian/README.Debian](debian/README.Debian)). Open `http://<device>:<port>/chat`.
- Config/data: the service account's `~/.bianbu-agent/config.yaml`; the resolution order is `BIANBU_AGENT_CONFIG` → the `~/.bianbu-agent/config.yaml` of the account recorded in `/etc/bianbu-agent-runtime/service-user` → the caller's own `~/.bianbu-agent/config.yaml`.
- Runtime status API: `GET /api/v1/runtime/status`.

## 8. Installation side effects

The following lists what package installation does, so that installers can assess it:

- postinst creates the `bianbu-runtime` group/user and the `bianbu-agent` group, `/var/lib/bianbu-agent-runtime` 0750, `/etc/bianbu-agent` 0750, generates the admin token, writes the service-user drop-in, and enables/starts the service (`debian/postinst`).
- **Models and credentials are not distributed with the package**: `resources/models` presets no model or Provider entries, and the DEB contains no API key; on first use the deployer must create a global model in the console or via `model bootstrap-chat`. Model entries and credentials are stored in `models/entries/*.yaml` (`0600`) under the Runtime data directory; `models/index.yaml` only records the identifier of the current model. The source-package validation explicitly rejects packaging `resources/models/custom-bibit` and `resources/models/index.yaml` (`debian/tests/validate-source-package.sh`), so there is also no "credential-free build switch".
- postinst enables/starts the service; if you only want to unpack without starting, do that in an isolated root or an image build rather than installing directly on a shared board.

## 9. Gateway dependency and version

- Runtime depends on the external package `spacemit-ai-gateway` (`debian/control`) but **does not build it in this repository**; install it as an external package. This repository does not modify it, restart it, or register models with it.
- Read-only queries: `AI_GATEWAY_BASE_URL` defaults to `http://127.0.0.1:18790` (`bianbu_agent/api/local_models.py`), reading `/v1/{model_type}/models`; Intent is on 8765, reading `/v1/models`.
- The Gateway minimum version follows the publisher's documentation; this document does not hard-code a specific version.

## 10. Minimal functional check

On a machine that is installed and started and whose Gateway has been prepared externally:

```bash
# Replace the port per the UID formula in §7
curl -fsS "http://127.0.0.1:<port>/api/v1/runtime/status"
```

Expected: HTTP 200, returning `service_user` and `data_dir`; `/chat` opens the console. A freshly installed device has no global model yet, and the console prompts to add one; starting a Run at this point yields `global_model_required`, which is not an installation failure. Open the model list in the console to add, test and select a model; alternatively, the service user can run `bianbu-agent model bootstrap-chat` (it does not probe the server and exits directly when a current model already exists). Then send a simple test message to verify that the selected model can reply.

Source-tree regression:

```bash
uv run pytest -q
uv build
```

Expected: passes according to the pytest configuration in `pyproject.toml`.

## 11. Known limitations and public gaps

- **Python 3.14 is a hard requirement**: both the source and the DEB require 3.14, and public Bianbu/Debian images do not guarantee it.
- **Private sources**: the uv fallback install, the `sqlite_vec` wheel and the `bashlex` dependency use internal sources (hard-coded in `debian/rules`; `debian/requirements-extra.txt`); this document does not repeat their full URLs; a public build needs replacement sources, which are not provided at present.
- **A global model is required the first time**: the package contains no model entries or credentials, so a global model must be created in the console or via `model bootstrap-chat` after installation, otherwise a Run reports `global_model_required` (`bianbu_agent/models/catalog.py`).
- **External package gaps**: `spacemit-ai-gateway`, `bianbu-agent-memory`, `bianbu-agent-securityd`, `bibit-intent`, `agent-browser`, `searxng`, `llama.cpp-tools-spacemit` and `libfst26` are all provided by other packages or partners, and their public sources are to be confirmed.
- **Listening surface**: the default is `0.0.0.0:9899` (`config/development.yaml`); change it back to loopback when using it only on the local machine.
- This document does not describe building the Gateway; the Gateway is an external package whose installation source is the package-source wheel, not a build performed in this repository.
