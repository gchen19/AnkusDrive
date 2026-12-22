# syntax=docker/dockerfile:1.7
#
# The A/B panel's agent images (tests/ab_panel/README.md). Two targets:
#
#   control  Claude Code, a shell, FreeCAD (with its ccx and gmsh) and CadQuery.
#            Nothing in it mentions AnkusDrive; `run.py check` proves that.
#   tools    the same layers plus AnkusDrive from this checkout, in its own venv.
#
# The grader runs in `control` too, with no network, so every run is graded by the same
# pinned CadQuery. tasks.yaml, reference.py and the fixtures are never copied into an
# image: they hold the answers.
#
# Build: python3 tests/ab_panel/run.py build
ARG CLAUDE_CODE_VERSION=2.1.356

FROM node:22-bookworm-slim AS node

FROM ubuntu:24.04 AS control
ARG CLAUDE_CODE_VERSION
ENV DEBIAN_FRONTEND=noninteractive LANG=C.UTF-8
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      ca-certificates curl git procps ripgrep file python3 python3-venv \
      libgl1 libglib2.0-0t64 libfontconfig1 libxkbcommon0 libdbus-1-3 libxrender1 libxext6 \
 && rm -rf /var/lib/apt/lists/*
# FreeCAD from the pinned, checksummed AppImage. The script is bind-mounted for this one
# step, so no file from the repo stays behind in the control image.
RUN --mount=type=bind,source=scripts,target=/src/scripts \
    PREFIX=/opt/freecad BINDIR=/usr/local/bin bash /src/scripts/install-freecad-appimage.sh --no-verify
RUN python3 -m venv /opt/cad \
 && /opt/cad/bin/pip install -q --no-cache-dir "cadquery==2.8.0" "PyYAML==6.0.3"
COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY --from=node /usr/local/lib/node_modules /usr/local/lib/node_modules
RUN ln -s ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
 && npm install -g --no-fund --no-audit "@anthropic-ai/claude-code@${CLAUDE_CODE_VERSION}" \
 && claude --version
# `python3` is the CadQuery interpreter in both arms.
ENV PATH=/opt/cad/bin:/usr/local/bin:/usr/bin:/bin \
    CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1 DISABLE_AUTOUPDATER=1
WORKDIR /work

FROM control AS tools
COPY pyproject.toml README.md LICENSE NOTICE TRADEMARKS.md MANIFEST.in MIGRATION.md /opt/src/
COPY ankusdrive /opt/src/ankusdrive
COPY scripts /opt/src/scripts
COPY packages /opt/src/packages
RUN python3 -m venv /opt/ankusdrive \
 && /opt/ankusdrive/bin/pip install -q --no-cache-dir /opt/src/packages/ankusdrive-analysis /opt/src \
 && rm -rf /opt/src
ENV ANKUSDRIVE_FREECADCMD=/usr/local/bin/freecadcmd
