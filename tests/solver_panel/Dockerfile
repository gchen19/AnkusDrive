# syntax=docker/dockerfile:1.7
#
# The solver panel's agent images (tests/solver_panel/README.md). Two targets on top of the
# published heavy-solver image (docker/heavy-solvers):
#
#   control  every solver AnkusDrive can drive (CalculiX, Elmer, OpenFOAM, openEMS, YADE,
#            Bempp, MuJoCo, ...), FreeCAD, gmsh, CadQuery and scipy. No AnkusDrive.
#   tools    the same layers plus AnkusDrive from this checkout.
#
# Build: python3 tests/solver_panel/agents.py build
# Behind a TLS-inspecting proxy, set PIP_CERT to its CA bundle first; `build` passes it as a
# secret, so it is not in the image.
ARG HEAVY=ghcr.io/gchen19/ankusdrive-heavy@sha256:49c40da29eee2fc984b81527bbeb4b601dd511d3915aeb01b92ca33c7548004d

FROM ${HEAVY} AS control
RUN --mount=type=secret,id=ca,target=/run/ca.pem \
    if [ -s /run/ca.pem ]; then export PIP_CERT=/run/ca.pem; fi; \
    python3 -m venv /opt/cad \
 && /opt/cad/bin/pip install -q --no-cache-dir "cadquery==2.8.0" "PyYAML==6.0.3" scipy matplotlib meshio gmsh CoolProp \
 && /opt/venv/bin/pip install -q --no-cache-dir "mujoco>=3.2" \
 && /opt/cad/bin/pip install -q --no-cache-dir "mujoco>=3.2" \
 && /opt/venv/bin/pip uninstall -q -y ankusdrive-analysis \
 && rm -rf /src
RUN rm -rf /opt/venv/lib/python3*/site-packages/ankusdrive*
# What the agent's shell gets, in both arms: the solvers, and nothing named after AnkusDrive.
ENV BOX_PATH=/opt/cad/bin:/usr/local/bin:/usr/bin:/bin
WORKDIR /work

FROM control AS tools
COPY pyproject.toml README.md LICENSE NOTICE TRADEMARKS.md MANIFEST.in MIGRATION.md /tmp/src/
COPY ankusdrive /tmp/src/ankusdrive
COPY scripts /tmp/src/scripts
COPY packages /tmp/src/packages
RUN --mount=type=secret,id=ca,target=/run/ca.pem \
    if [ -s /run/ca.pem ]; then export PIP_CERT=/run/ca.pem; fi; \
    /opt/venv/bin/pip install -q --no-cache-dir /tmp/src/packages/ankusdrive-analysis /tmp/src \
 && rm -rf /tmp/src
