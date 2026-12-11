# syntax=docker/dockerfile:1
#
# AstraBox — in-sandbox Hermes runtime image (per-user "assistant" engine).
#
# This is the container the sandbox backend spawns for an assistant (per-user)
# workspace, the counterpart to the per-session claude-code image. It bakes the
# public MIT-licensed Hermes agent (`hermes-agent`) into an image-owned
# virtualenv and supervises Hermes' gateway daemon (`hermes gateway run`), which
# serves every conversation of the workspace; the platform reaches it through
# the in-box bridge below. Per-user HERMES_HOME/profile/session state is
# supplied at runtime, not baked in.
#
# Build (repo-root context):
#   docker build -t astrabox/sandbox-hermes:latest -f containers/sandbox-hermes/Dockerfile .
#
# Base image: the same PUBLIC AIO Sandbox base as the Claude Code image. Its
# entrypoint creates the workload account and keeps the base lifecycle alive.
# OpenSandbox's native execd and Filesystem APIs provide commands and file
# transport.
ARG SANDBOX_BASE_IMAGE=ghcr.io/agent-infra/sandbox:1.11.0

# Official release source retains the supplier's bundled assets beside its Python
# modules. The archive is a checksum-pinned stage of its own: a standalone build
# downloads it here and BuildKit verifies the digest, and a build host that
# already holds the same verified bytes supplies them with
# `--build-context hermes-source=DIR` instead of downloading again.
FROM scratch AS hermes-source
ADD --checksum=sha256:3dffc702249874db2e6f60d93370a8d3c11e57e3ab5ee321447969e170a51aef https://github.com/NousResearch/hermes-agent/archive/caafe5389ae585ef77387a962aee05b1bcf17029.tar.gz /hermes-source.tar.gz

FROM ${SANDBOX_BASE_IMAGE} AS hermes-runtime

# The native install stamp binds the release to its checksum-pinned source.
ARG HERMES_AGENT_VERSION=0.23.3
ARG HERMES_EXTRAS=all
ARG HERMES_VENV=/opt/hermes/.venv
# Optional memory-provider client(s) to pre-bake for fast first-use, as a
# pip-installable spec (e.g. "openviking"). Empty by default: the image stays
# plugin-neutral (Hermes runs with no external memory provider, and providers in
# hermes lazy_deps install on demand). A deployment that standardizes on a
# provider sets this to bake its client — the provider itself is still selected
# in Hermes' own configuration (`memory.provider`), never in the image.
ARG HERMES_MEMORY_PROVIDER_PIP=

USER root

ENV HERMES_VENV=${HERMES_VENV} \
    BOOTSTRAP_CMD="bash -c '/usr/local/bin/astrabox-hermes-bootstrap'"

# Keep the vendor source and virtualenv outside the mutable profile home.
# Native PM owns the pinned interpreter, tools and dependency lock; the fixed
# source location keeps its editable entry points valid in this image.
RUN --mount=type=bind,from=hermes-source,source=/hermes-source.tar.gz,target=/tmp/astrabox-hermes-source.tar.gz \
    set -eux; \
    mkdir -p /opt/hermes/source; \
    tar -xzf /tmp/astrabox-hermes-source.tar.gz --strip-components=1 --no-same-owner -C /opt/hermes/source; \
    cd /opt/hermes/source; \
    export HERMES_RUNTIME_DIR=/opt/hermes/source/tools; \
    python3.12 -c 'from pm import ensure; [ensure(name, explicit=True) for name in ("python", "uv", "npm", "chromium", "ffmpeg", "ripgrep")]'; \
    hermes_python="$(python3.12 -c 'from pm import installed_package; print(installed_package("python").binary)')"; \
    set --; \
    if [ -n "${HERMES_EXTRAS}" ]; then set -- --extra "${HERMES_EXTRAS}"; fi; \
    CC=gcc CXX=g++ python3.12 -m pm.build_env --source /opt/hermes/source \
      --python "${hermes_python}" --out "${HERMES_VENV}" \
      --cache /opt/hermes/source/uv-cache "$@" --record-selection; \
    ln -s "${HERMES_VENV}" /opt/hermes/source/.venv; \
    "${hermes_python}" -c 'from pathlib import Path; from pm import stage_manager_runtime; from scripts.bundles.payload import seal_pm_runtime; root = Path("/opt/hermes/source"); import sys; python = Path(sys.executable).resolve(); stage_manager_runtime(python=python, destination=root / "pm-runtime", project=root / "pm"); seal_pm_runtime(root, python)'; \
    python3.12 scripts/write_install_stamp.py --output install-stamp.json \
      --commit caafe5389ae585ef77387a962aee05b1bcf17029 --base-version "${HERMES_AGENT_VERSION}" \
      --display-version "${HERMES_AGENT_VERSION}" --distance 0 \
      --source docker --distribution docker --update-mechanism external --runtime-dir /opt/hermes/source/tools; \
    "${hermes_python}" -c 'import json; from pathlib import Path; path = Path("install-stamp.json"); stamp = json.loads(path.read_text()); stamp["pmRuntime"] = "/opt/hermes/source/pm-runtime"; path.write_text(json.dumps(stamp) + "\n")'; \
    ln -sf "${HERMES_VENV}/bin/hermes" /usr/local/bin/hermes; \
    "${HERMES_VENV}/bin/python" -c 'from hermes_cli.version_info import get_version_info; import sys; info = get_version_info(); assert info.base_version == sys.argv[1] and info.commit == "caafe5389ae585ef77387a962aee05b1bcf17029"' "${HERMES_AGENT_VERSION}"; \
    unset HERMES_RUNTIME_DIR; \
    command -v hermes; \
    hermes --version; \
    hermes gateway run --help; \
    hermes backup --help; \
    hermes import --help; \
    "${HERMES_VENV}/bin/python" -c 'import gateway.session_controls'

# The vendor's builder and its npm dependencies stay out of the final image.
FROM hermes-runtime AS hermes-webapp
RUN cd /opt/hermes/source && \
    hermes webapp --build-only && \
    test -f apps/desktop/dist-webapp/index.html

FROM hermes-runtime
COPY --from=hermes-webapp /opt/hermes/source/apps/desktop/dist-webapp /opt/hermes/source/apps/desktop/dist-webapp

# Native PM metadata is non-secret and must be readable by sandbox accounts.
RUN chmod 0644 /opt/hermes/source/tools/facts.json && \
    rm -f "${HERMES_VENV}/.lock" /opt/hermes/source/pm-runtime/.lock

# Hermes runs from its editable source tree, which the install leaves without
# bytecode, and the profile account cannot write __pycache__ there: every
# gateway, bridge and mirror start compiled each module it imported, on the
# box's one CPU while the Assistant waited. Hash-checked bytecode stays valid
# whatever timestamps the image export writes.
RUN "${HERMES_VENV}/bin/python" -m compileall -q -j 0 --invalidation-mode checked-hash \
      -x '(/uv-cache/|/tests?/|/node_modules/|/skills/|/optional-skills/|/website/|/docs/|/evals/)' \
      /opt/hermes/source

# astrabox-hermes-config-merge installs plugin dependencies with Hermes' own
# installer, and the profile setup writes the owner's configuration to its
# managed scope; a Hermes that moved either fails here, not in a box.
RUN "${HERMES_VENV}/bin/python" -c 'from pm import sync_venv, venv_is_current; from hermes_cli.managed_scope import get_managed_dir'

# Optionally pre-bake a memory-provider client (see HERMES_MEMORY_PROVIDER_PIP).
# Empty → plugin-neutral image: Hermes runs with no external memory provider, and
# providers in hermes lazy_deps install on demand at first use given sandbox egress.
RUN set -eux; \
    if [ -n "${HERMES_MEMORY_PROVIDER_PIP}" ]; then \
      uv pip install --python "${HERMES_VENV}/bin/python" --no-cache ${HERMES_MEMORY_PROVIDER_PIP}; \
    fi

# Generic profile config.yaml merger — the single contract between host and image.
COPY --chmod=u=rwX,go=rX scripts/runtime/hermes_config_merge.py /usr/local/bin/astrabox-hermes-config-merge
RUN chmod +x /usr/local/bin/astrabox-hermes-config-merge

# Identity provisioning is a fixed platform capability. Bake it before a box
# can enter either prewarm layer; a conversation claim only triggers it with
# profile-specific values.
COPY --chmod=u=rwX,go=rX astrabox/core/service/orchestrator/runtime/provision-conversation /usr/local/bin/astrabox-provision-conversation
RUN chmod 0555 /usr/local/bin/astrabox-provision-conversation && \
    bash -n /usr/local/bin/astrabox-provision-conversation

COPY --chmod=u=rwX,go=rX astrabox/core/service/orchestrator/runtime/provision-assistant-profile /usr/local/bin/astrabox-provision-assistant-profile
RUN chmod 0555 /usr/local/bin/astrabox-provision-assistant-profile && \
    bash -n /usr/local/bin/astrabox-provision-assistant-profile

COPY --chmod=u=rwX,go=rX astrabox/core/service/orchestrator/runtime/astrabox-assistant-workspace-storage /usr/local/bin/astrabox-assistant-workspace-storage
COPY --chmod=u=rwX,go=rX astrabox/core/service/orchestrator/runtime/hermes-profile-setup /usr/local/bin/astrabox-hermes-profile-setup
RUN chmod 0555 /usr/local/bin/astrabox-assistant-workspace-storage && \
    chmod 0555 /usr/local/bin/astrabox-hermes-profile-setup && \
    bash -n /usr/local/bin/astrabox-assistant-workspace-storage && \
    bash -n /usr/local/bin/astrabox-hermes-profile-setup

# Root the in-box python-server workspace at /home/conversations — the prefix
# under which every per-(user, assistant) Hermes profile (mode 700) lives.
COPY --chmod=u=rwX,go=rX scripts/runtime/patch-aio-python-server.sh /usr/local/bin/astrabox-patch-aio-python-server
RUN set -eux; \
    chmod +x /usr/local/bin/astrabox-patch-aio-python-server; \
    bash /usr/local/bin/astrabox-patch-aio-python-server /home/conversations

# Hermes' gateway daemon, as a service of this image, kept off every messaging
# platform, with its state mirror and the bridge that publishes its loopback,
# ticket-gated WebSocket on the sandbox's outward port (astrabox-hermes-serve,
# hermes_gateway_platforms.py, hermes_gateway_bridge.py).
COPY --chmod=u=rwX,go=rX containers/sandbox-hermes/astrabox-hermes-serve /usr/local/bin/astrabox-hermes-serve
# Hermes seeds these defaults into each writable profile and keeps user edits
# through its native bundled-skill manifest, including across image updates.
COPY --chmod=u=rwX,go=rX containers/sandbox-hermes/skills/ /opt/hermes/source/skills/astrabox-platform/
COPY --chmod=u=rwX,go=rX astrabox/core/service/orchestrator/runtime/assistant-state/astrabox_state_transport.py astrabox/core/service/orchestrator/runtime/assistant-state/astrabox_state_gate.py astrabox/core/service/orchestrator/runtime/assistant-state/astrabox_state_mirror.py containers/sandbox-hermes/hermes_native_store.py containers/sandbox-hermes/hermes_profile_state.py containers/sandbox-hermes/hermes_state_bootstrap.py containers/sandbox-hermes/hermes_state_mirror.py containers/sandbox-hermes/hermes_gateway_bridge.py containers/sandbox-hermes/hermes_gateway_platforms.py containers/sandbox-hermes/hermes_gateway_prepare.py /opt/astrabox/hermes/
COPY --chmod=u=rwX,go=rX astrabox/core/service/orchestrator/runtime/astrabox-transcript-mirror /usr/local/bin/astrabox-transcript-mirror
COPY --chmod=u=rwX,go=rX containers/sandbox-hermes/supervisord.hermes.conf /opt/gem/supervisord/supervisord.hermes.conf
RUN set -eux; \
    chmod 0555 /usr/local/bin/astrabox-hermes-serve; \
    chmod 0555 /usr/local/bin/astrabox-transcript-mirror; \
    bash -n /usr/local/bin/astrabox-hermes-serve; \
    "${HERMES_VENV}/bin/python" -c 'import ast, pathlib; [ast.parse(p.read_text()) for p in pathlib.Path("/opt/astrabox/hermes").glob("*.py")]'; \
    "${HERMES_VENV}/bin/python" -c 'import ast, pathlib; ast.parse(pathlib.Path("/usr/local/bin/astrabox-transcript-mirror").read_text())'; \
    PYTHONPATH=/opt/astrabox/hermes "${HERMES_VENV}/bin/python" -c 'import astrabox_state_transport, astrabox_state_gate, astrabox_state_mirror, hermes_native_store, hermes_profile_state, hermes_state_bootstrap, hermes_state_mirror, hermes_gateway_bridge, hermes_gateway_platforms, hermes_gateway_prepare'; \
    supervisord --version

# Bootstrap only the base sandbox services; the gateway above is supervised.
RUN set -eux; \
    { \
      printf '%s\n' '#!/usr/bin/env bash'; \
      printf '%s\n' 'set -euo pipefail'; \
      printf '%s\n' ''; \
      printf '%s\n' 'exec /opt/gem/run.sh'; \
    } > /usr/local/bin/astrabox-hermes-bootstrap; \
    chmod +x /usr/local/bin/astrabox-hermes-bootstrap

WORKDIR /home/conversations

# Image-owned static previews use nginx's expiring links and no-symlink file opens.
COPY --chmod=u=rwX,go=rX containers/workspace-viewer/nginx.conf /opt/astrabox/workspace-viewer/nginx.conf
COPY --chmod=0555 containers/workspace-viewer/astrabox-workspace-viewer /usr/local/bin/astrabox-workspace-viewer
COPY --chmod=u=rwX,go=rX containers/workspace-viewer/supervisord.workspace-viewer.conf /opt/gem/supervisord/supervisord.workspace-viewer.conf
RUN apt-get update && apt-get install -y --no-install-recommends nginx-extras poppler-utils && \
    rm -rf /var/lib/apt/lists/* && \
    nginx -V 2>&1 | grep -q -- --with-http_secure_link_module && \
    python3 -c "import ast; ast.parse(open('/usr/local/bin/astrabox-workspace-viewer').read())"

COPY --chmod=0444 containers/sandbox-hermes/hermes-webapp.nginx.conf /opt/astrabox/hermes/
COPY --chmod=0444 containers/sandbox-hermes/hermes_webapp_link.py /opt/astrabox/hermes/
