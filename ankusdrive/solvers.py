"""External-solver discovery + graceful degradation — the P2 twin of the renderer
provisioning glue.

Pure-Python, FreeCAD-free (the same property ``jobs.py`` has), so the degradation
contract is testable on the no-FreeCAD CI lane. This is the solver-side mirror of
``worker.py``'s ``_RENDERERS`` registry + ``_find_renderer_exec`` /
``_resolve_renderer_exec`` / ``render_capabilities``: the heavy P2 families (CFD,
multibody dynamics, topology optimization, transient/radiation thermal, optics)
ride on external solvers that are *not* vendored in the repo, so every family must
discover its solver, and degrade to a clean structured dict — never an import
crash — when it is absent.

Two solver shapes:
  * **wheel** — a pip-installable Python package (MuJoCo, topology libs,
    rayoptics). "Available" means the module imports. Installed via an optional
    extra: ``pip install ankusdrive[mbd]``.
  * **binary** — an external executable resolved cross-platform exactly the way the
    renderers are: ``ANKUSDRIVE_<SOLVER>_PATH`` env override -> PATH (``shutil.which``)
    -> common per-OS install dirs. OpenFOAM / Elmer / SU2 ship via apt/conda, are
    documented (not vendored), and only *execute* on the provisioned/self-hosted
    runner. On Windows the OpenFOAM-backed families additionally resolve *inside*
    the WSL2 distro (probed glob-only through \\wsl$; launched via ``bash_argv`` —
    issue #193), reported with ``via: "wsl"``; on macOS they resolve inside the
    Multipass VM, whose filesystem the host cannot probe, so there they resolve
    only from explicit in-VM ``ANKUSDRIVE_*`` overrides, reported with
    ``via: "multipass"``.

The degradation contract (the part that gates every PR, no solver needed):
  ``require_solver(name)`` returns ``{ok: True, ...}`` when the solver resolves, or
  ``{ok: False, reason: "solver not installed", install: <hint>, solver: name}``
  when it does not. A family's ``*_submit`` calls this first and returns the dict
  verbatim on a miss, so it never raises on a missing solver.
``capabilities()`` reports what resolves right now (the ``solve_capabilities`` tool).
"""
from __future__ import annotations

import importlib.util
import os
import platform
import re
import shutil
import sys

from ankusdrive import config as _config
from ankusdrive import install_kind as _install_kind

# Registry of the P2 external solvers, keyed by the name agents pass (and the
# ANKUSDRIVE_<NAME>_PATH env override is the upper-cased key). Ordered by the
# milestone sequence in docs/archive/SIMULATION_P2_KICKOFF.md. Each family lists every
# solver that can satisfy it; a family is reachable if ANY of its solvers resolves
# (e.g. topology's entry accepts topopt OR solidspy).
_SOLVERS: dict = {
    # --- MBD: a pip wheel on every platform (ankusdrive_analysis/mbd_mujoco.py) --
    "mujoco": {
        "kind": "wheel",
        "family": "mbd",
        "extra": "mbd",
        "modules": ("mujoco",),
        "install_hint": "pip install 'ankusdrive[mbd]'  (pulls mujoco), "
                        "or: pip install mujoco",
    },
    # Flexible links beside it (ankusdrive_analysis/mbd_exudyn.py). BSD-3-Clause terms under
    # its own name, "EXUDYN General License". scipy does its linearised eigenproblem.
    "exudyn": {
        "kind": "wheel",
        "family": "mbd_flex",
        "extra": "mbd_flex",
        "modules": ("exudyn",),
        "install_hint": "pip install 'ankusdrive[mbd_flex]'  (pulls exudyn and scipy; Python 3.11 or newer), "
                        "or: pip install exudyn scipy",
    },
    # --- EM on CAD: cavity resonances, nonlinear magnetostatics (analysis/em_resonance.py,
    # em_magnetostatic.py). Always another process: the wheel brings its own OpenCASCADE,
    # which must not meet FreeCAD's.
    "ngsolve": {
        "kind": "wheel",
        "family": "em_fem",
        "extra": "em",
        "modules": ("ngsolve",),
        "license": "LGPL-2.1",
        "isolation": "subprocess",
        "install_hint": "pip install 'ankusdrive[em]'  (pulls ngsolve, LGPL-2.1), "
                        "or: pip install ngsolve",
        "interpreter": {"env": "ANKUSDRIVE_NGSOLVE_PYTHON", "venv": ".venv",
                        "requires": ("ngsolve",)},
    },
    # --- M3 topology: pip wheels, returns geometry ---------------------------
    "topopt": {
        "kind": "wheel",
        "family": "topology",
        "extra": "topology",
        "modules": ("topopt", "solidspy"),
        "install_hint": "pip install 'ankusdrive[topology]'  (pulls topopt/solidspy), "
                        "or: pip install topopt solidspy",
    },
    # --- M4 transient/radiation thermal: Elmer (apt/conda, not vendored) -----
    "elmer": {
        "kind": "binary",
        "family": "thermal_transient",
        "extra": None,                       # system package, not a pip extra
        "binaries": ("ElmerSolver", "ElmerSolver_mpi"),
        # routed through `<engine> exec` under ANKUSDRIVE_SUBSTRATE=container (#419);
        # its ElmerGrid / ViewFactors siblings cross with it (sibling_bin)
        "container": True,
        "dirs": {
            "Linux":   ("/usr/bin", "/usr/local/bin", "/opt/elmer/bin"),
            "Darwin":  ("/usr/local/bin", "/opt/homebrew/bin",
                        "/Applications/Elmer.app/Contents/MacOS"),
            "Windows": (r"C:\Program Files\Elmer\bin",),
        },
        # NB: there is NO conda-forge/Homebrew Elmer package (issue #194, same class
        # of stale hint as the brew calculix one in #192) — don't suggest conda.
        "install_hint": "'apt install elmerfem-csc' (Linux amd64), the portable no-GUI "
                        "zip via scripts/install-solvers.ps1 elmer (Windows), or "
                        "scripts/install-solvers.sh elmer — a source build of a pinned "
                        "release for arm64 Linux and macOS, where no package exists — "
                        "then ensure ElmerSolver is on PATH or set ANKUSDRIVE_ELMER_PATH",
    },
    # --- M5 CFD: OpenFOAM / SU2 (apt/conda, not vendored), heaviest, last ----
    "openfoam": {
        "kind": "binary",
        "family": "cfd",
        "extra": None,
        # foamRun is the modern (openfoam.org v11+) unified app; simpleFoam is the
        # classic steady incompressible solver; blockMesh proves the toolchain.
        "binaries": ("foamRun", "simpleFoam", "blockMesh"),
        "dirs": {
            "Linux":   ("/usr/bin", "/usr/local/bin",
                        "/opt/openfoam/platforms/linux64GccDPInt32Opt/bin"),
            "Darwin":  ("/usr/local/bin", "/opt/homebrew/bin"),
            "Windows": (r"C:\Program Files\OpenFOAM\bin",),
        },
        "install_hint": "OpenFOAM via apt (openfoam.org / openfoam.com repos), "
                        "conda ('conda install -c conda-forge openfoam'), or the "
                        "FreeCAD CfdOF workbench — then ensure foamRun/simpleFoam is "
                        "on PATH or set ANKUSDRIVE_OPENFOAM_PATH; on Windows install "
                        "WSL2 ('wsl --install -d Ubuntu') and provision inside the "
                        "distro (scripts/install-solvers.ps1 wsl)",
        # in-substrate install layouts (issue #193): POSIX glob dirs matched against
        # each registry binary, probed through \\wsl$ on Windows. Deliberately NOT
        # dirs["Linux"] — those are expanduser'd on the Windows side at import. The
        # key also marks this solver as substrate-routable, which on macOS is what
        # lets an in-VM (Multipass) override resolve — see _vm_binary_path.
        "substrate_bins": ("/usr/lib/openfoam/openfoam*/platforms/*/bin",
                           "/opt/openfoam*/platforms/*/bin",
                           "/opt/OpenFOAM*/platforms/*/bin",
                           "~/OpenFOAM/OpenFOAM-*/platforms/*/bin"),
        # installed-but-unwired probe (issue #177): foamRun/simpleFoam only land on
        # PATH *after* an etc/bashrc is sourced, so a bare shell reports the binary
        # absent even when OpenFOAM is fully installed. A standard-location etc/bashrc
        # is the evidence that it is installed but not wired into this shell.
        "unwired": {
            "probe": "bashrc",
            "globs": ("/usr/share/openfoam/etc/bashrc",
                      "/usr/lib/openfoam/openfoam*/etc/bashrc",
                      "/opt/openfoam*/etc/bashrc", "/opt/OpenFOAM*/etc/bashrc"),
            "hint": "set ANKUSDRIVE_OPENFOAM_BASHRC={found} (or source it)",
            # a \\wsl$ hit means "wired" once the WSL launcher is used (issue #193)
            "hint_wsl": "set ANKUSDRIVE_OPENFOAM_BASHRC={found} "
                        "(runs via WSL distro '{distro}')",
            # macOS: OpenFOAM lives inside the Multipass VM (issue #193), so there is
            # no host-visible bashrc to glob. The `multipass` CLI on PATH is the honest
            # side-effect-free signal that the substrate exists; the solver inside the
            # VM can't be confirmed without executing it, so this is reported as
            # unwired (substrate present, provisioning unverified), never as ready.
            # Three of them (issue #237): "unwired" is one word for three different
            # machine states, and only one of them is fixed by provisioning. A
            # `multipass info` READ (side-effect-free, timeout-bounded — see
            # multipass_vm_state) tells them apart, so the hint names the step that
            # is actually missing instead of telling someone with a running,
            # provisioned VM to go build one.
            "darwin_multipass": (
                "provision OpenFOAM in the Multipass VM — "
                "`multipass shell {inst}` then `bash scripts/install-solvers.sh cfd`; "
                "then export the IN-VM paths, which macOS trusts unstat'd (the VM "
                "filesystem is opaque from the host): ANKUSDRIVE_OPENFOAM_BASHRC="
                "/usr/lib/openfoam/openfoam<ver>/etc/bashrc and ANKUSDRIVE_OPENFOAM_PATH="
                "<that prefix>/platforms/linuxARM64GccDPInt32Opt/bin/interFoam. "
                "Set ANKUSDRIVE_OPENFOAM_INSTANCE={inst} if the instance is named "
                "otherwise. See docs/MACOS.md"),
            "darwin_multipass_stopped": (
                "the Multipass VM '{inst}' exists but is not running — start it: "
                "`multipass start {inst}` (then re-check; if OpenFOAM was never "
                "provisioned inside it, `multipass shell {inst}` and "
                "`bash scripts/install-solvers.sh cfd`). See docs/MACOS.md"),
            "darwin_multipass_running": (
                "the Multipass VM '{inst}' is running — only this shell's env is "
                "missing. Export the IN-VM paths, which macOS trusts unstat'd (the "
                "VM filesystem is opaque from the host): "
                "export TMPDIR=$HOME/fsi-run (the host side of `multipass mount`, so "
                "case dirs land at a path that resolves in the VM too), "
                "export ANKUSDRIVE_OPENFOAM_BASHRC="
                "/usr/lib/openfoam/openfoam<ver>/etc/bashrc, "
                "export ANKUSDRIVE_OPENFOAM_PATH="
                "<that prefix>/platforms/linuxARM64GccDPInt32Opt/bin/simpleFoam. "
                "If OpenFOAM is not installed in the VM yet, `multipass shell {inst}` "
                "then `bash scripts/install-solvers.sh cfd` first. See docs/MACOS.md"),
            # ANKUSDRIVE_SUBSTRATE=container (issue #361): the same three states,
            # read from `<engine> container inspect` instead of `multipass info`.
            # {engine}/{name}/{run} are filled by _unwired_found.
            "container": (
                "no solver container '{name}' — create it from the prebuilt solver "
                "image, with the host scratch mounted at the same path: {run} "
                "(needs `{engine}` on PATH; ANKUSDRIVE_CONTAINER_ENGINE=podman|nerdctl "
                "to use another engine). Then export the IN-CONTAINER paths, which are "
                "trusted unstat'd — the image publishes them: "
                "`{engine} exec {name} env | grep ANKUSDRIVE_`. See "
                "docs/CONTAINER_SUBSTRATE.md"),
            "container_stopped": (
                "the solver container '{name}' exists but is not running — "
                "`{engine} start {name}`. See docs/CONTAINER_SUBSTRATE.md"),
            "container_running": (
                "the solver container '{name}' is running — only this shell's env is "
                "missing. Export the IN-CONTAINER paths (trusted unstat'd): "
                "`{engine} exec {name} env | grep ANKUSDRIVE_` lists them, at minimum "
                "ANKUSDRIVE_OPENFOAM_PATH and ANKUSDRIVE_OPENFOAM_BASHRC. Case dirs "
                "must live under the mounted scratch ($TMPDIR). See "
                "docs/CONTAINER_SUBSTRATE.md"),
        },
    },
    "su2": {
        "kind": "binary",
        "family": "cfd",
        "extra": None,
        "binaries": ("SU2_CFD",),
        "dirs": {
            "Linux":   ("/usr/local/bin", "/usr/bin", "/opt/SU2/bin"),
            "Darwin":  ("/usr/local/bin", "/opt/homebrew/bin"),
            "Windows": (r"C:\Program Files\SU2\bin",),
        },
        "install_hint": "download SU2 from https://su2code.github.io/download.html "
                        "(provides SU2_CFD) and put it on PATH, or set "
                        "ANKUSDRIVE_SU2_PATH",
        # `prepared_case_only` was set here from #237 item 2 until item 3 landed: no
        # AnkusDrive tool could BUILD an SU2 case, so SU2 resolving must not make the
        # cfd family read "available" to an agent hunting for a solver to escalate
        # into. That is now false — analysis/su2_case.py writes the plane-Poiseuille
        # validation case (cfd_internal_flow_submit's `channel_height_mm` mode), it
        # runs natively with no VM, and it is gated live against the closed form. So
        # SU2 counts toward the cfd family again, which is what makes docs/MACOS.md's
        # "CFD degrades to SU2" true on Apple Silicon rather than aspirational.
        #
        # The OpenFOAM-only modes (the straight pipe, the snappyHexMesh geometry
        # bridge, the flat plate, the wind tunnel) are still OpenFOAM-only; the
        # family being available means SOME built-in case can run, not every one.
    },
    # --- optics: pip wheels (the `optics` extra) -----------------------------
    # Two lanes (see memory optics-library-selection). SEQUENTIAL imaging/lens
    # design + optimization runs IN-PROCESS on optiland (MIT). Rays through real
    # solids need no solver (analysis/optics.trace_solid). KrakenOS is kept as a cross-check
    # for tests and examples: GPL-3.0, so invoked ONLY out-of-process via
    # ankusdrive/optics_gpl_runner.py; discovery below never imports it.
    "rayoptics": {
        "kind": "wheel",
        "family": "optics",
        "extra": "optics",
        "modules": ("rayoptics", "optiland"),
        "install_hint": "pip install 'ankusdrive[optics]'  (pulls rayoptics), "
                        "or: pip install rayoptics optiland",
    },
    "optiland": {
        "kind": "wheel",
        "family": "optics",
        "extra": "optics",
        "modules": ("optiland",),
        "install_hint": "pip install 'ankusdrive[optics]'  (pulls optiland), "
                        "or: pip install optiland",
    },
    "kraken": {
        "kind": "wheel",
        "family": "optics_nonseq",
        "extra": "optics_gpl",
        "modules": ("KrakenOS",),
        # GPL-3.0: never imported in-process; run via optics_gpl_runner subprocess.
        "license": "GPL-3.0",
        "isolation": "subprocess",
        "install_hint": "Optional, optics_solid_trace works without it: "
                        "pip install 'ankusdrive[optics_gpl]'  (pulls KrakenOS, GPL-3.0; "
                        "run out-of-process only), or: pip install KrakenOS",
        # runs under a DEDICATED interpreter (issue #351): discovery probes the one
        # the worker will launch, not this process — see solver_python()
        "interpreter": {"env": "ANKUSDRIVE_OPTICS_GPL_PYTHON", "venv": ".venv",
                        "requires": ("KrakenOS",)},
    },
    # --- exterior acoustics: Bempp BEM (MIT, but meshio>=4 clashes with solidspy) ---
    # A cross-check for tests: acoustic_radiation_submit solves with its own elements
    # (analysis/acoustics_bem). Bempp is MIT — NOT a license boundary. The subprocess isolation is purely a
    # DEPENDENCY clash: bempp needs meshio>=4 (cells_dict) while the shared venv pins
    # meshio==3.0 for solidspy (ankusdrive_analysis/topology.py). So bempp lives in a
    # DEDICATED venv (.venv-bempp) and is invoked out-of-process via
    # ankusdrive/bempp_runner.py; discovery resolves that interpreter
    # through the one solver_python() (issue #351).
    "bempp": {
        "kind": "wheel",
        "family": "acoustics_bem",
        "extra": "acoustics_bem",
        "modules": ("bempp_cl",),
        # MIT — no copyleft. The subprocess is for the meshio>=4 dependency clash.
        "license": "MIT",
        "isolation": "subprocess",
        "install_hint": "Optional, acoustic_radiation_submit works without it. "
                        "Bempp needs meshio>=4 (cells_dict), which clashes with the "
                        "shared venv's meshio==3 (solidspy). Install it in a DEDICATED "
                        "venv and run out-of-process: python3 -m venv .venv-bempp && "
                        ".venv-bempp/bin/pip install bempp-cl 'gmsh<5' 'meshio>=5'  "
                        "(scripts/install-solvers.sh acoustics_bem); then point "
                        "ANKUSDRIVE_BEMPP_PYTHON at that venv's python.",
        "interpreter": {"env": "ANKUSDRIVE_BEMPP_PYTHON", "venv": ".venv-bempp",
                        "requires": ("bempp_cl",),
                        # the heavy image's venv, probed when the env is unset (#419)
                        "container_python": "/opt/venv-bempp/bin/python"},
        "container": True,
        # bempp_cl's @njit(cache=True) writes beside its own sources by default, and the
        # image's venv is not writable for the host uid the container runs as (#419)
        "container_env": {"NUMBA_CACHE_DIR": "/tmp/ankusdrive-numba-cache"},
        # installed-but-unwired probe (issue #177): bempp lives in the dedicated
        # .venv-bempp (meshio>=5), not this interpreter; the venv beside the repo is
        # the evidence it is installed but ANKUSDRIVE_BEMPP_PYTHON is not set here.
        "unwired": {
            "probe": "venv",
            "venv": ".venv-bempp",
            "hint": "set ANKUSDRIVE_BEMPP_PYTHON={found}/bin/python3",
        },
    },
    # --- granular DEM: YADE (GPL-3.0, source-built, NOT a pip wheel) ----------
    # YADE is GPL-3.0 and ships no PyPI/conda-noble wheel, so it is source-built
    # (scripts/install-solvers.sh dem_gpl) and driven ONLY out-of-process: the
    # worker shells out to the `yade` EXECUTABLE running ankusdrive/dem_gpl_runner.py
    # (sentinel-JSON over stdin/stdout). AnkusDrive never imports YADE in-process, so
    # the copyleft does not link into the permissive code — the same arm's-length
    # isolation used for the GPL Elmer/OpenFOAM binaries and the KrakenOS optics
    # runner. Resolved as a BINARY (ANKUSDRIVE_YADE_PATH env → PATH → the documented
    # ~/opt/yade/bin source-build prefix); the worker also honors a bare
    # ANKUSDRIVE_YADE override.
    "yade": {
        "kind": "binary",
        "family": "dem",
        "extra": "dem_gpl",
        # GPL-3.0: never imported in-process; run via dem_gpl_runner subprocess.
        "license": "GPL-3.0",
        "isolation": "subprocess",
        "binaries": ("yade", "yade-batch"),
        "container": True,                   # #419
        # the bare variable the worker (and the heavy image) sets; honoring it here
        # keeps discovery — and so `ankusdrive doctor` — in step with the solve
        "env_aliases": ("ANKUSDRIVE_YADE",),
        "dirs": {
            "Linux":   (os.path.expanduser("~/opt/yade/bin"),
                        "/usr/bin", "/usr/local/bin", "/opt/yade/bin"),
            "Darwin":  ("/usr/local/bin", "/opt/homebrew/bin"),
            "Windows": (r"C:\Program Files\yade\bin",),
        },
        # YADE is Linux-only: upstream ships no Windows build, so on Windows the
        # distro install IS the install (issue #463). Probed glob-only through
        # \\wsl$ and launched by _wsl_routed_argv — the same key that makes
        # the OpenFOAM families resolvable there. dirs["Windows"] above stays for a
        # hypothetical native port; it is not what resolves in practice.
        "substrate_bins": ("/usr/bin", "/usr/local/bin", "/opt/yade/bin",
                           "~/opt/yade/bin"),
        "install_hint": "source-build YADE (GPL-3.0; not on PyPI/conda-noble): "
                        "scripts/install-solvers.sh dem_gpl  (cmake build into "
                        "~/opt/yade), or your distro's 'yade'/'yade-dem' package "
                        "(Ubuntu 26.04+ ships one). On Windows install it INSIDE "
                        "the WSL distro: the in-distro binary is what resolves and "
                        "what `wsl -e` launches (#463). "
                        "Then ensure `yade` is on PATH or set ANKUSDRIVE_YADE / "
                        "ANKUSDRIVE_YADE_PATH. Driven out-of-process only via "
                        "ankusdrive/dem_gpl_runner.py.",
    },
    # --- full-wave EM: openEMS FDTD (GPL-3.0, source-built, NOT a pip wheel) ---
    # Like KrakenOS, openEMS is GPL-3.0 and is therefore invoked ONLY out-of-process
    # via ankusdrive/em_fullwave_gpl_runner.py — AnkusDrive never imports openEMS/CSXCAD
    # in-process, so the copyleft does not link into AnkusDrive's permissive code. The
    # python bindings (openEMS, CSXCAD) live in a DEDICATED venv (.venv-openems);
    # discovery and the worker resolve that interpreter through the one
    # solver_python() (issue #351), probing with find_spec — never an import.
    "openems": {
        "kind": "wheel",
        "family": "em_fullwave",
        "extra": "em_gpl",
        "modules": ("openEMS",),
        # GPL-3.0: never imported in-process; run via em_fullwave_gpl_runner subprocess.
        "license": "GPL-3.0",
        "isolation": "subprocess",
        "install_hint": "source-build openEMS (GPL-3.0; not on PyPI/conda): "
                        "scripts/install-solvers.sh em_gpl  (clones openEMS-Project, "
                        "runs update_openEMS.sh --python into a dedicated venv); then "
                        "point ANKUSDRIVE_OPENEMS_PYTHON at that venv's python. Run "
                        "out-of-process only via ankusdrive/em_fullwave_gpl_runner.py.",
        # the runner needs BOTH bindings, so the interpreter must carry both
        "interpreter": {"env": "ANKUSDRIVE_OPENEMS_PYTHON", "venv": ".venv-openems",
                        "requires": ("openEMS", "CSXCAD"),
                        "container_python": "/opt/venv-openems/bin/python"},
        "container": True,
        # installed-but-unwired probe (issue #177): openEMS lives in a dedicated
        # .venv-openems, NOT this interpreter, so the find_spec probe above reports it
        # absent in a bare shell. The venv sitting beside the repo is the evidence
        # that it is installed but ANKUSDRIVE_OPENEMS_PYTHON is not set in this shell.
        "unwired": {
            "probe": "venv",
            "venv": ".venv-openems",
            "hint": "set ANKUSDRIVE_OPENEMS_PYTHON={found}/bin/python3",
        },
    },
    # --- FSI coupling: preCICE OpenFOAM<->CalculiX (LGPL core, source adapters) -
    # The partitioned fluid-structure-interaction family. preCICE (LGPL-3.0) is the
    # coupling library; it is only ever invoked OUT-OF-PROCESS (the two heavy
    # solvers — OpenFOAM pimpleFoam and the preCICE-enabled ccx_preCICE — run as
    # their own subprocesses, the same arm's-length boundary OpenFOAM/Elmer already
    # use), so the copyleft never links into AnkusDrive's permissive code. The stack
    # is version-sensitive and NOT a pip wheel: it needs (a) libprecice (LGPL,
    # conda-forge `precice`/`pyprecice` OR source-built serial — see below), (b) the
    # `precice/calculix-adapter` built against CalculiX 2.20 source + SPOOLES +
    # ARPACK, producing the `ccx_preCICE` binary, and (c) the
    # `precice/openfoam-adapter` function-object lib built with `wmake` against an
    # OpenFOAM with dev headers (ESI openfoam2512-dev). scripts/install-solvers.sh
    # fsi documents the full build; this entry RESOLVES the stack and degrades
    # cleanly — it keys on the `ccx_preCICE` binary (the linchpin that proves the
    # adapter chain built) and the helper resolvers below find the lib/OF dirs.
    # NOTE on the MPI gotcha: conda's libprecice is MPI-enabled (libmpi.so.12,
    # MPICH); a non-MPI standalone run alongside OpenFOAM's OpenMPI (libmpi.so.40)
    # double-loads MPI and segfaults in MPI_Comm_rank. The serial source build
    # (PRECICE_FEATURE_MPI_COMMUNICATION=OFF) avoids this; both adapters must then
    # link that serial libprecice (and the ccx adapter built with gcc/gfortran, not
    # mpicc). install-solvers.sh fsi captures exactly this.
    "precice": {
        "kind": "binary",
        "family": "fsi",
        "extra": "fsi",
        # LGPL-3.0 core; invoked out-of-process only (never imported in-process).
        "license": "LGPL-3.0",
        "isolation": "subprocess",
        # The ccx_preCICE binary is the linchpin: it exists only if the CalculiX
        # adapter built against libprecice + CalculiX source, so it proves the
        # whole stack. ANKUSDRIVE_PRECICE_PATH / ANKUSDRIVE_CCX_PRECICE override.
        "binaries": ("ccx_preCICE",),
        "dirs": {
            "Linux":   (os.path.expanduser("~/calculix-adapter/bin"),
                        "/usr/local/bin", "/usr/bin",
                        os.path.expanduser("~/opt/calculix-adapter/bin")),
            "Darwin":  ("/usr/local/bin", "/opt/homebrew/bin"),
            "Windows": (),
        },
        # in-substrate build layouts (issue #193): globbed through \\wsl$ on Windows;
        # on macOS the key marks the solver in-VM-routable (see _vm_binary_path).
        "substrate_bins": ("~/calculix-adapter/bin", "~/opt/calculix-adapter/bin",
                           "/usr/local/bin"),
        # ANKUSDRIVE_CCX_PRECICE is the variable the FSI docs/provisioning set (and
        # what ccx_precice_bin() reads); honoring it here too keeps discovery — and
        # so `ankusdrive doctor` — in step with what the solve actually runs.
        "env_aliases": ("ANKUSDRIVE_CCX_PRECICE",),
        "install_hint": "build the preCICE FSI stack (LGPL core + two source "
                        "adapters; not a pip wheel): scripts/install-solvers.sh fsi "
                        "— installs serial libprecice (MPI off), builds "
                        "precice/calculix-adapter (ccx_preCICE, CalculiX 2.20 src + "
                        "SPOOLES + ARPACK) and precice/openfoam-adapter (wmake vs "
                        "openfoam2512-dev). Then set ANKUSDRIVE_CCX_PRECICE, "
                        "ANKUSDRIVE_PRECICE_LIB, ANKUSDRIVE_OPENFOAM_ADAPTER_LIB and "
                        "ANKUSDRIVE_OPENFOAM_BASHRC (the v2512 bashrc). Driven out-of-"
                        "process only via ankusdrive/analysis/fsi_case.py.",
        # installed-but-unwired probe (issue #177): the ccx_preCICE binary is the
        # linchpin, but the two source-built adapter libraries (libprecice /
        # libpreciceAdapterFunctionObject) are the evidence the stack was partly built
        # even when ccx_preCICE is not resolvable / the ANKUSDRIVE_* envs are unset.
        "unwired": {
            "probe": "fsi_adapter",
            "hint": "FSI stack partly built at {found}; finish the build "
                    "(scripts/install-solvers.sh fsi) and set ANKUSDRIVE_CCX_PRECICE / "
                    "ANKUSDRIVE_PRECICE_LIB / ANKUSDRIVE_OPENFOAM_ADAPTER_LIB / "
                    "ANKUSDRIVE_FSI_OPENFOAM_BASHRC",
        },
    },
    # --- Sprint 4 follow-on: slicer CLI (apt/AppImage, not vendored) ----------
    "prusaslicer": {
        "kind": "binary",
        "family": "slicing",
        "extra": None,
        # prusa-slicer is the apt/AppImage binary; the console build and the
        # capitalised AppImage name cover the other common installs.
        "binaries": ("prusa-slicer", "prusa-slicer-console", "PrusaSlicer"),
        "dirs": {
            "Linux":   ("/usr/bin", "/usr/local/bin",
                        os.path.expanduser("~/Applications")),
            "Darwin":  ("/usr/local/bin", "/opt/homebrew/bin",
                        "/Applications/PrusaSlicer.app/Contents/MacOS"),
            "Windows": (r"C:\Program Files\Prusa3D\PrusaSlicer",),
        },
        "install_hint": "'apt install prusa-slicer' (Linux), the PrusaSlicer "
                        "AppImage/installer from https://www.prusa3d.com/prusaslicer/ "
                        "— then ensure prusa-slicer is on PATH or set "
                        "ANKUSDRIVE_PRUSASLICER_PATH",
    },
    # --- structural CalculiX (plain ccx; the warpage thermo-elastic post-step) -
    # The bare `ccx` binary (GPL, invoked out-of-process only — never imported),
    # distinct from the preCICE-patched `ccx_preCICE` above. The molding warpage
    # path (#113 Part B) writes a thermo-elastic .inp deck and runs it directly.
    # FreeCAD ships a bundled ccx too; PATH / the apt `calculix-ccx` cover the rest.
    "calculix": {
        "kind": "binary",
        "family": "warpage",
        "extra": None,
        "license": "GPL-2.0",
        "isolation": "subprocess",
        "binaries": ("ccx", "ccx_2.22", "ccx_2.21", "ccx_2.20", "ccx_2.19", "CalculiX"),
        "dirs": {
            "Linux":   ("/usr/bin", "/usr/local/bin",
                        os.path.expanduser("~/opt/CalculiX/bin")),
            "Darwin":  ("/usr/local/bin", "/opt/homebrew/bin"),
            "Windows": (r"C:\Program Files\CalculiX\bin",),
        },
        # FreeCAD SHIPS ccx (+ gmsh) in its own bin/ on every OS, so the warpage family
        # resolves with no separate CalculiX install — the discovery below adds FreeCAD's
        # bundled bin after the standard install dirs. (Verified on Windows: FreeCAD 1.1
        # bundles ccx 2.22 in `…\FreeCAD 1.1\bin\ccx.exe`.)
        "freecad_bundled": True,
        # NB: there is NO `calculix` formula in core Homebrew (issue #192) — on macOS the
        # bundled FreeCAD ccx (auto-detected above) is the path, so don't suggest brew.
        # A conda-forge FreeCAD is the exception: its package does not pull calculix
        # (#311 — the hosted macOS lane found it), so that env needs it named.
        "install_hint": "auto-detected from FreeCAD's bundled ccx (the FreeCAD.app / "
                        "AppImage / Windows installs ship it) when FreeCAD is installed; a "
                        "conda FreeCAD does not — 'conda install -c conda-forge calculix' "
                        "(all OSes); otherwise 'apt install calculix-ccx' (Linux) or point "
                        "ANKUSDRIVE_CALCULIX_PATH at a ccx binary",
    },
    # --- studio render: full Blender (Cycles) headless (issue #335) -----------
    # The render_photoreal backend for assemblies, per-part appearance and the studio
    # scene. Full Blender, NOT the stripped standalone `cycles` the Render add-on
    # drives (_RENDERERS["Cycles"] in worker.py): run as `blender --background
    # --python ankusdrive/blender_scene.py`, so it is GPL at arm's length like ccx —
    # a subprocess running a script we ship, never linked or imported.
    "blender": {
        "kind": "binary",
        "family": "studio_render",
        "extra": None,
        "license": "GPL-3.0",
        "isolation": "subprocess",
        "binaries": ("blender", "Blender"),
        "dirs": {
            "Linux":   ("/usr/bin", "/usr/local/bin", "/snap/bin"),
            "Darwin":  ("/Applications/Blender.app/Contents/MacOS",
                        os.path.expanduser("~/Applications/Blender.app/Contents/MacOS")),
            "Windows": (),
        },
        # Versioned install dirs a literal `dirs` entry cannot name: the official
        # installer's `Blender Foundation\Blender 5.2`, and the tarball extracts
        # scripts/install-renderers.sh writes (root -> /opt, user -> ~/.local/opt).
        # Globbed newest-version first, so a provisioned box resolves with no env var.
        "dir_globs": {
            "Linux":   ("/opt/blender-*", "~/.local/opt/blender-*"),
            "Darwin":  (),
            "Windows": (r"%ProgramFiles%\Blender Foundation\Blender *",
                        r"%LOCALAPPDATA%\Programs\Blender Foundation\Blender *"),
        },
        "install_hint": "Blender 4.2+ (5.2 LTS recommended; free, GPL-3.0, run only as a "
                        "subprocess): Linux 'scripts/install-renderers.sh blender' (pinned "
                        "official tarball, auto-discovered) or 'sudo snap install blender "
                        "--classic'; macOS (Apple Silicon) 'brew install --cask blender' (or "
                        "'scripts/install-renderers.sh blender'; Intel Macs: Blender 4.5 "
                        "LTS from blender.org); Windows 'scripts/install-solvers.ps1 blender' "
                        "(pinned portable zip, no admin, auto-discovered — prefer it: "
                        "'winget install BlenderFoundation.Blender' currently fails 403 "
                        "because winget fetches the MSI from download.blender.org, which "
                        "challenges scripted clients) "
                        "— or set ANKUSDRIVE_BLENDER_PATH to the blender executable",
    },
}


# --- low-level probes (monkeypatch these in tests to simulate absent/present) --

def _module_available(module: str) -> bool:
    """True if ``module`` is importable in this interpreter, WITHOUT importing it
    (find_spec only). Heavy wheels (mujoco, optiland) have real import-time cost;
    discovery must stay cheap. Any lookup error -> treat as absent."""
    try:
        return importlib.util.find_spec(module) is not None
    except (ImportError, ValueError):
        # ValueError: a parent package exists but isn't a package; ImportError /
        # ModuleNotFoundError: a parent in the dotted path is missing. Either way
        # the module is not usable here.
        return False


def _freecad_bundled_bin_dirs() -> list:
    """FreeCAD ships solver binaries (ccx, gmsh) in the SAME ``bin/`` as freecadcmd, on
    every OS. Reuse the client's cross-platform freecadcmd discovery to locate that bin,
    so a FreeCAD-bundled solver resolves with no separate install and no env var. Lazy
    import keeps this module standalone/importable on the no-FreeCAD lane; any failure
    yields no dirs (clean degradation). Read-only — no execution, no env mutation."""
    try:
        from ankusdrive.client import _freecadcmd_candidates, _resolve_freecadcmd
    except Exception:
        return []
    dirs = []
    # _resolve_freecadcmd() honours ANKUSDRIVE_FREECADCMD / PATH / the globbed installs and
    # returns the real freecadcmd; its candidates cover the not-yet-resolved installs too.
    # A freecadcmd outside bin/ still has its solvers in bin/: the Windows portable 7z
    # carries a FreeCADCmd.exe launcher at the archive ROOT beside the real bin\, and a
    # recursive search (or a user) picks the root one first — so probe <dir>\bin too,
    # or bundled ccx silently goes absent (#316: the hosted Windows lane did exactly this).
    for c in [_resolve_freecadcmd(), *_freecadcmd_candidates()]:
        d = os.path.dirname(c)
        for cand in (d, os.path.join(d, "bin") if d else ""):
            if cand and os.path.isdir(cand) and cand not in dirs:
                dirs.append(cand)
    return dirs


# --- WSL bridge (issue #193) -----------------------------------------------------
# On Windows the OpenFOAM-backed families (CFD / FSI / injection molding) run their
# bash scripts inside a WSL2 distro: the launcher swaps ["bash","-c",script] for
# ["wsl","-d",<distro>,"-e","bash","-c",script] (wsl.exe auto-maps a Windows cwd to
# /mnt/<drive>/..., so case dirs cross with zero path translation), and discovery
# probes the distro's filesystem through its \\wsl$\<distro> UNC mirror — glob-only,
# nothing is ever executed. Resolvers return POSIX paths on Windows (/usr/lib/...):
# that is the only form ever consumed (embedded into the scripts bash runs
# in-distro); the UNC form exists purely as the probe vehicle.

def _wsl_registry_distro() -> str | None:
    """Name of the default WSL distro, read from the registry
    (HKCU\\...\\Lxss -> DefaultDistribution GUID -> DistributionName). A pure
    winreg READ: never executes wsl.exe and never starts the distro VM, so
    discovery stays side-effect-free. None when no distro is registered."""
    if platform.system() != "Windows":
        return None
    try:
        import winreg
        base = r"Software\Microsoft\Windows\CurrentVersion\Lxss"
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, base) as key:
            guid, _ = winreg.QueryValueEx(key, "DefaultDistribution")
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, base + "\\" + guid) as sub:
            return winreg.QueryValueEx(sub, "DistributionName")[0]
    except OSError:
        return None


def wsl_distro() -> str | None:
    """The WSL distro AnkusDrive probes and launches into on Windows:
    ``ANKUSDRIVE_WSL_DISTRO`` (env -> config.toml) -> the registry default.
    None off-Windows or when no distro is registered."""
    if platform.system() != "Windows":
        return None
    return _config.get("ANKUSDRIVE_WSL_DISTRO") or _wsl_registry_distro()


def wsl_available() -> bool:
    """True when Windows can reach a WSL distro (wsl.exe on PATH and a registered
    distro). Side-effect-free."""
    return (platform.system() == "Windows"
            and shutil.which("wsl") is not None
            and wsl_distro() is not None)


def wsl_unc(posix_path: str, distro: str | None = None) -> str:
    """Windows-visible UNC mirror of an in-distro POSIX path:
    ``/usr/lib/...`` -> ``\\\\wsl$\\<distro>\\usr\\lib\\...``.

    CAUTION: merely statting/globbing \\\\wsl$ can auto-start the distro VM — a
    filesystem-only side effect (nothing is executed) that issue #193 accepts."""
    d = distro or wsl_distro() or ""
    return "\\\\wsl$\\" + d + posix_path.replace("/", "\\")


def wsl_posix(path: str) -> str:
    """Normalize a user-supplied path to the POSIX form embedded into in-distro
    scripts: ``\\\\wsl$\\<d>\\usr\\...`` or ``\\\\wsl.localhost\\<d>\\usr\\...`` ->
    ``/usr/...`` (either slash direction accepted). Anything else passes through
    unchanged, so ordinary Windows/POSIX paths are unaffected."""
    p = path.replace("/", "\\")
    for prefix in ("\\\\wsl$\\", "\\\\wsl.localhost\\"):
        if p.lower().startswith(prefix):
            rest = p[len(prefix):].split("\\", 1)   # ["<distro>", "usr\lib\..."]
            return "/" + (rest[1].replace("\\", "/") if len(rest) > 1 else "")
    return path


def win_to_posix(path: str) -> str:
    """A Windows drive path as the WSL distro sees it: ``C:\\x\\y`` -> ``/mnt/c/x/y``.

    The mirror image of :func:`wsl_posix` (\\\\wsl$ -> POSIX). This direction is what
    hands a HOST file to an in-distro program: the ``*_runner.py`` scripts live in the
    installed package directory on the Windows filesystem, and a ``wsl -e <prog>``
    launch needs the ``/mnt`` form to read them (issue #463).

    Anything that is not a drive-letter path — a POSIX path, a bare flag, a JSON
    blob — passes through untouched, so this is safe to map over a whole argv.
    Assumes the default automount at ``/mnt``; a distro with ``automount`` disabled,
    or a non-default ``root =`` in /etc/wsl.conf, is not covered."""
    if len(path) >= 2 and path[1] == ":" and path[0].isalpha():
        rest = path[2:].replace("\\", "/")
        return "/mnt/" + path[0].lower() + (rest if rest.startswith("/") else "/" + rest)
    return path


def _posix_isfile(path: str) -> bool:
    """``os.path.isfile`` that, on Windows, checks a leading-``/`` POSIX path
    through the \\\\wsl$ mirror of the resolved distro.

    A SYMLINK in the distro cannot be stat'd through that redirector: ``isfile`` and
    ``exists`` both answer False for it while ``lexists`` sees the link itself. Distro
    binaries are routinely symlinks (anything under Debian alternatives;
    ``/usr/bin/python3 -> python3.x``), and :func:`_posix_glob` lists them happily — so
    taking ``isfile`` alone would discover a solver and then declare it missing. The
    link is accepted, guarded by ``isdir`` so a symlinked DIRECTORY is never mistaken
    for a program. Filesystem-only either way: nothing in the distro is executed
    (see :func:`wsl_unc`)."""
    if platform.system() == "Windows" and path.startswith("/"):
        if not wsl_available():
            return False
        unc = wsl_unc(path)
        return os.path.isfile(unc) or (os.path.lexists(unc) and not os.path.isdir(unc))
    return os.path.isfile(path)


def _posix_isdir(path: str) -> bool:
    """``os.path.isdir`` twin of :func:`_posix_isfile`."""
    if platform.system() == "Windows" and path.startswith("/"):
        return wsl_available() and os.path.isdir(wsl_unc(path))
    return os.path.isdir(path)


def _expand_linux_home(pattern: str) -> list:
    """``~/...`` patterns name the LINUX home when probed through \\\\wsl$
    (``expanduser`` would wrongly substitute ``C:\\Users\\...``): expand to
    ``/home/*/...`` + ``/root/...``. Non-``~`` patterns pass through."""
    if pattern == "~" or pattern.startswith("~/"):
        rest = pattern[2:]
        return [("/home/*/" + rest).rstrip("/"), ("/root/" + rest).rstrip("/")]
    return [pattern]


def _posix_glob(patterns) -> list:
    """Sorted existing POSIX paths for POSIX glob patterns. Linux/macOS: a plain
    ``expanduser`` + ``glob``. Windows: glob the \\\\wsl$ mirror of the resolved
    distro and map hits BACK to POSIX — the form the wsl-launched bash scripts
    consume. Glob-only, never executes anything (see :func:`wsl_unc`'s
    VM-auto-start caveat)."""
    import glob as _glob
    out = []
    if platform.system() == "Windows":
        if not wsl_available():
            return []
        for pat in patterns:
            for p in _expand_linux_home(pat):
                out.extend(wsl_posix(h) for h in _glob.glob(wsl_unc(p)))
    else:
        for pat in patterns:
            out.extend(_glob.glob(os.path.expanduser(pat)))
    return sorted(set(out))


# --- substrate selection (issue #361) ------------------------------------------
# WHERE the OpenFOAM-backed families (CFD, FSI, molding fill, meshbridge) run. It used
# to be implied by the host OS alone; ANKUSDRIVE_SUBSTRATE makes it a choice, and adds
# a container backend. Unset keeps the per-OS defaults exactly — no existing install
# changes behavior.
#
#   native     bash on this host                          (default: Linux)
#   wsl        `wsl -e bash` into the WSL2 distro         (default: Windows)
#   multipass  `multipass exec` into the OpenFOAM VM      (default: macOS)
#   container  `<engine> exec` into a running container  (docker / podman / nerdctl)
#
# `container` has the same contract as `multipass`, which is why it slots into the
# same seams: an exec relay, a filesystem the host cannot see (overrides name paths
# INSIDE it and are trusted, not stat'd), and the host scratch mounted at the SAME
# absolute path so a case dir means the same thing on both sides.
#
# Beyond the OpenFOAM set, `container` also carries the solvers the registry marks
# ``"container": True`` — YADE, Elmer, openEMS and Bempp (#419) — so a host with no
# Linux solver stack (macOS) gets every family the image holds. Those are launched
# directly (solver_argv), not through bash, and are PROBED inside the running
# container rather than trusted: nothing on the host proves the image carries them.

_SUBSTRATES = ("native", "wsl", "multipass", "container")
_CONTAINER_ENGINES = ("docker", "podman", "nerdctl")
_DEFAULT_CONTAINER = "ankusdrive-solvers"
# The image `container_run_command()` hands a user: the SLIM solver image (#422) —
# solvers and their runtime libraries only. ankusdrive-heavy is the CI image and works
# here too, at roughly four times the download for the same solvers.
_SOLVER_IMAGE = "ghcr.io/gchen19/ankusdrive-solvers"


def substrate() -> str:
    """The selected substrate: ``ANKUSDRIVE_SUBSTRATE`` (env -> config.toml) when set,
    else the host OS default (Windows -> ``wsl``, macOS -> ``multipass``, otherwise
    ``native``).

    An explicit value is validated rather than silently defaulted — a typo'd
    substrate that quietly fell back to ``native`` would run (or fail to find) the
    solvers somewhere the user never chose. Raises ValueError naming the problem."""
    raw = (_config.get("ANKUSDRIVE_SUBSTRATE") or "").strip().lower()
    system = platform.system()
    if not raw:
        return {"Windows": "wsl", "Darwin": "multipass"}.get(system, "native")
    if raw not in _SUBSTRATES:
        raise ValueError(f"ANKUSDRIVE_SUBSTRATE={raw!r} is not a substrate; "
                         f"expected one of: {', '.join(_SUBSTRATES)}")
    if raw == "wsl" and system != "Windows":
        raise ValueError("ANKUSDRIVE_SUBSTRATE=wsl only applies on Windows hosts")
    return raw


def container_engine() -> str:
    """The container CLI for the ``container`` substrate: ``ANKUSDRIVE_CONTAINER_ENGINE``
    (``docker`` default, ``podman``, ``nerdctl``). Raises ValueError on anything else."""
    eng = (_config.get("ANKUSDRIVE_CONTAINER_ENGINE") or "docker").strip().lower()
    if eng not in _CONTAINER_ENGINES:
        raise ValueError(f"ANKUSDRIVE_CONTAINER_ENGINE={eng!r} is not supported; "
                         f"expected one of: {', '.join(_CONTAINER_ENGINES)}")
    return eng


def container_name() -> str:
    """The running container the ``container`` substrate execs into:
    ``ANKUSDRIVE_CONTAINER`` (env -> config.toml), default ``ankusdrive-solvers``."""
    return _config.get("ANKUSDRIVE_CONTAINER") or _DEFAULT_CONTAINER


# --- the container substrate on Windows: the engine lives in WSL ------------------
# A Linux container needs a Linux engine, and on Windows that engine runs inside the
# WSL2 distro: Docker Engine installed there (scripts/install-solvers.ps1 docker), or
# Docker Desktop with its WSL integration, which puts the same `docker` CLI in the
# distro. So every engine call is relayed as `wsl -d <distro> -e <engine> ...` — the
# same distro the wsl substrate uses — and the same-path scratch contract holds in
# the distro's view of the Windows disk: the container mounts %TEMP% at its
# /mnt/<drive>/... path, and every host path handed across is translated to that form
# (:func:`container_path`). One Windows path, one Linux path, both sides agree.

def container_relay() -> list:
    """The argv prefix that reaches the container engine: ``[]`` where the engine is a
    host CLI, ``["wsl", "-d", <distro>, "-e"]`` on Windows, where it lives in WSL."""
    if platform.system() != "Windows":
        return []
    d = wsl_distro()
    return ["wsl", *(["-d", d] if d else []), "-e"]


# Booting an idle WSL distro, then dockerd, then the restart-policy container takes
# ~15-20 s (measured: 17 s on a Windows 11 box). A 5 s inspect would call a healthy
# container "absent" on the first tool call after every idle shutdown.
_WSL_COLD_START_S = 60.0


def _engine_timeout(env_var: str, default: float) -> float:
    """``env_var`` when set, else ``default`` — raised to cover a WSL cold start when
    the engine is relayed into WSL."""
    raw = _config.get(env_var)
    if raw:
        return float(raw)
    return max(default, _WSL_COLD_START_S) if container_relay() else default


def _engine_cmd(engine: str) -> list:
    """``[*relay, engine]`` — the head of every engine invocation."""
    return [*container_relay(), engine]


def container_cli() -> str:
    """The engine command as a user types it, for hints: ``docker``, or
    ``wsl -d Ubuntu -e docker`` on Windows."""
    return " ".join(_engine_cmd(container_engine()))


_WIN_DRIVE = re.compile(r"^([A-Za-z]):[\\/]")


def container_path(path: str) -> str:
    """A host path as the container sees it. On Windows a drive path is rewritten to
    the distro's mount of that drive — ``C:\\Users\\you\\AppData\\Local\\Temp\\x`` ->
    ``/mnt/c/Users/you/AppData/Local/Temp/x`` — which is where the container mounts
    the scratch. Everything else, and every path off Windows, passes through: there
    the scratch is mounted at its own path."""
    if platform.system() != "Windows" or not isinstance(path, str):
        return path
    m = _WIN_DRIVE.match(path)
    if not m:
        return path
    return f"/mnt/{m.group(1).lower()}/" + path[3:].replace("\\", "/")


def _no_engine_note() -> str:
    """Why :func:`container_available` is False, for a ``found_at``."""
    if platform.system() == "Windows":
        return "(no WSL distro to run the engine in — `wsl --install -d Ubuntu`)"
    return f"(no `{container_engine()}` on PATH)"


def container_available() -> bool:
    """True when the ``container`` substrate is selected AND its engine can be reached
    — its CLI on PATH, or on Windows a WSL distro to relay into (the engine is inside
    it, where the host cannot look without running it; :func:`container_state` does).
    The container twin of :func:`multipass_available`, and just as weak a signal: the
    container's filesystem is opaque from the host, so this proves the substrate can
    be reached, never that a solver is provisioned inside it."""
    if substrate() != "container":
        return False
    if platform.system() == "Windows":
        return wsl_available()
    return shutil.which(container_engine()) is not None


def _opaque_substrate_available() -> bool:
    """A reachable substrate whose filesystem the host cannot see (Multipass VM or
    container) — where an absolute override path is trusted rather than stat'd."""
    return multipass_available() or container_available()


def _host_discovery_applies() -> bool:
    """Whether host-filesystem fallbacks (PATH, ~/…, /usr/lib/openfoam/…) may resolve a
    SUBSTRATE solver. Not under ``container``: whatever is installed on the host is
    not what `<engine> exec` will run, so only the in-container overrides count."""
    return substrate() != "container"


def multipass_available() -> bool:
    """True when the Multipass substrate is selected (the macOS default) and the
    ``multipass`` CLI is on PATH. The Darwin twin of :func:`wsl_available` and, like
    it, side-effect-free — but a weaker signal: \\\\wsl$ lets Windows *see* into the
    distro, while a Multipass VM's filesystem is opaque from the host, so this proves
    only that the substrate exists, never that a solver is provisioned inside it."""
    return substrate() == "multipass" and shutil.which("multipass") is not None


def foam_instance() -> str:
    """The Multipass instance name that hosts OpenFOAM on macOS (issue #193).
    ``ANKUSDRIVE_OPENFOAM_INSTANCE`` (env -> config.toml) overrides; the default
    ``openfoam`` matches openfoam.org's documented ``multipass launch -n openfoam``."""
    return _config.get("ANKUSDRIVE_OPENFOAM_INSTANCE") or "openfoam"


# --- Multipass VM state (issue #237) -------------------------------------------
# `multipass` on PATH proves the substrate exists but says nothing about the VM, so
# discovery used to collapse "no VM", "VM stopped" and "VM running but this shell is
# unwired" into one hint that told all three to provision. `multipass info` is a
# READ — it starts nothing, mutates nothing — so discovery may run it and stay
# side-effect-free. It is still a subprocess against a daemon that can hang, so it is
# timeout-bounded, cached for a few seconds (capabilities() probes every solver in a
# row), and degrades to the absent state on any failure.

_VM_INFO_TTL_S = 5.0
_vm_info_cache: dict = {}          # instance -> (monotonic_deadline, payload|None)


def _multipass_info_exec(instance: str, timeout_s: float):
    """Run ``multipass info <instance> --format json`` and return its stdout, or None
    when multipass is missing, errors (no such instance), hangs past ``timeout_s``, or
    is otherwise unreadable. Read-only: ``info`` neither starts nor changes a VM."""
    import subprocess
    try:
        proc = subprocess.run(
            ["multipass", "info", instance, "--format", "json"],
            capture_output=True, text=True, timeout=timeout_s,
            stdin=subprocess.DEVNULL)      # never steal the caller's stdin (#237/#223)
    except (OSError, subprocess.SubprocessError):
        return None                        # not installed, or hung past the timeout
    return proc.stdout if proc.returncode == 0 else None


def _multipass_info(instance: str):
    """Cached ``multipass info`` payload for ``instance`` (raw JSON text, or None).

    THE INJECTABLE SEAM: tests fake a VM state by replacing this function, which also
    bypasses the cache. ``ANKUSDRIVE_MULTIPASS_TIMEOUT_S`` bounds the read (default 5 s)
    and ``ANKUSDRIVE_MULTIPASS_CACHE_S`` the reuse window (default 5 s) — long enough to
    cover one capabilities() sweep, short enough that starting the VM shows up right
    after."""
    import time as _time
    ttl = float(_config.get("ANKUSDRIVE_MULTIPASS_CACHE_S") or _VM_INFO_TTL_S)
    now = _time.monotonic()
    hit = _vm_info_cache.get(instance)
    if hit and hit[0] > now:
        return hit[1]
    timeout_s = float(_config.get("ANKUSDRIVE_MULTIPASS_TIMEOUT_S") or 5.0)
    payload = _multipass_info_exec(instance, timeout_s)
    _vm_info_cache[instance] = (now + ttl, payload)
    return payload


def multipass_vm_state(instance: str | None = None) -> str:
    """Which of the three substrate states the OpenFOAM VM is in, read-only:

      * ``"absent"``  — not macOS, no ``multipass`` CLI, no such instance, or the
        read failed/timed out (degrade to the provision hint, never to a wrong one).
      * ``"stopped"`` — the instance exists but is not running (Stopped, Suspended,
        Starting, …): the fix is ``multipass start``, not another provisioning pass.
      * ``"running"`` — the VM is up, so anything still unresolved is this shell's
        environment.

    Never starts, stops or otherwise touches the VM."""
    if not multipass_available():
        return "absent"
    inst = instance or foam_instance()
    payload = _multipass_info(inst)
    if not payload:
        return "absent"
    import json as _json
    try:
        data = _json.loads(payload)
    except (ValueError, TypeError):
        return "absent"
    if not isinstance(data, dict):
        return "absent"
    entry = (data.get("info") or {}).get(inst) or {}
    state = str(entry.get("state") or "")
    if state == "Running":
        return "running"
    # "Deleted" (purge pending) and an unparseable/empty state are provisioning
    # problems, not start-the-VM problems.
    if not state or state in ("Deleted", "Unknown"):
        return "absent"
    return "stopped"


# --- container state (issue #361) ----------------------------------------------
# The container twin of the Multipass state read above, with the same discipline:
# `<engine> container inspect` is a READ, timeout-bounded, cached briefly, and any
# failure degrades to "absent". Shares the VM-info TTL/timeout knobs.

_ctr_info_cache: dict = {}         # (engine, name) -> (monotonic_deadline, payload|None)


def _container_inspect_exec(engine: str, name: str, timeout_s: float):
    """``<engine> container inspect --format '{{json .State}}' <name>`` -> stdout, or
    None when the engine is missing, errors (no such container), or hangs."""
    import subprocess
    try:
        proc = subprocess.run(
            [*_engine_cmd(engine), "container", "inspect", "--format", "{{json .State}}",
             name],
            capture_output=True, text=True, timeout=timeout_s,
            stdin=subprocess.DEVNULL)      # never steal the caller's stdin (#223)
    except (OSError, subprocess.SubprocessError):
        return None
    return proc.stdout if proc.returncode == 0 else None


def _container_inspect(engine: str, name: str):
    """Cached inspect payload (raw JSON text, or None). THE INJECTABLE SEAM: tests
    fake a container state by replacing this function, which also bypasses the cache."""
    import time as _time
    ttl = float(_config.get("ANKUSDRIVE_MULTIPASS_CACHE_S") or _VM_INFO_TTL_S)
    now = _time.monotonic()
    hit = _ctr_info_cache.get((engine, name))
    if hit and hit[0] > now:
        return hit[1]
    timeout_s = _engine_timeout("ANKUSDRIVE_MULTIPASS_TIMEOUT_S", 5.0)
    payload = _container_inspect_exec(engine, name, timeout_s)
    _ctr_info_cache[(engine, name)] = (now + ttl, payload)
    return payload


def container_state(name: str | None = None) -> str:
    """``"absent"`` (substrate not selected, no engine, no such container, unreadable),
    ``"stopped"`` (exists, not running — the fix is ``<engine> start``) or
    ``"running"``. Read-only: never starts, stops or creates a container."""
    if not container_available():
        return "absent"
    payload = _container_inspect(container_engine(), name or container_name())
    if not payload:
        return "absent"
    import json as _json
    try:
        data = _json.loads(payload)
    except (ValueError, TypeError):
        return "absent"
    if not isinstance(data, dict):
        return "absent"
    if data.get("Running") is True:
        return "running"
    # docker/podman/nerdctl all report a Status string beside the Running bool
    status = str(data.get("Status") or "").lower()
    if status in ("created", "exited", "paused", "stopped", "restarting"):
        return "stopped"
    return "absent"


def container_run_command() -> str:
    """The one-line command that creates the solver container this substrate expects:
    detached, the host scratch ($TMPDIR) bind-mounted at the SAME path, kept alive, and
    running as the HOST user — otherwise every file a solve writes into a case dir is
    root-owned on a native Linux engine and the host cannot clean it up (#362). HOME
    points somewhere writable, since that uid has no home inside the image, and
    ``--tmpfs /tmp`` gives the solvers their own scratch: OpenMPI session files,
    openEMS simulation dirs and numba's cache all land there, and on a host whose
    Docker disk is full each one fails looking like a solver bug (#422).

    The rest is least privilege (#423), and each flag is here because the solvers
    genuinely do not need what it removes — verified by running the live suites with
    them on:

      ``--network none``            no solver fetches anything; a mesh is not a reason
                                    to reach the internet
      ``--cap-drop ALL``            none of them needs a Linux capability
      ``--security-opt no-new-privileges``  nothing inside should gain privilege
      ``--read-only``               the image is prebuilt; everything written goes to
                                    the case dir (your scratch) or /tmp (the tmpfs)

    They are not a sandbox for hostile code — a bind-mounted scratch is still a hole,
    and an agent chooses the geometry the solver reads. They are the difference
    between a solver bug being contained and being a foothold."""
    if platform.system() == "Windows":
        # Engine in WSL: the distro's default user (uid 1000 on a stock install) and
        # %TEMP% at its /mnt/<drive> path. `ankusdrive container setup` runs it with
        # the distro's real uid.
        import tempfile
        return " ".join(_q(a) for a in container_run_argv(
            "1000:1000", container_path(tempfile.gettempdir())))
    argv = container_run_argv('"$(id -u):$(id -g)"', "$TMPDIR")
    return " ".join('"$TMPDIR:$TMPDIR"' if a == "$TMPDIR:$TMPDIR" else a for a in argv)


# Least privilege (#423) — see container_run_command for why each is here.
_RUN_FLAGS = ("-e", "HOME=/tmp", "--network", "none", "--cap-drop", "ALL",
              "--security-opt", "no-new-privileges", "--read-only",
              "--tmpfs", "/tmp:rw,exec,size=2g")


def container_run_argv(user: str, scratch: str, image: str = _SOLVER_IMAGE) -> list:
    """The argv behind :func:`container_run_command`: create the solver container
    running as ``user`` with ``scratch`` bind-mounted at the same path. On Windows it
    is relayed into WSL and gets ``--restart unless-stopped``: WSL shuts an idle
    distro down, and the next relayed call boots the distro, dockerd and — with the
    policy — the container."""
    restart = ["--restart", "unless-stopped"] if platform.system() == "Windows" else []
    return [*_engine_cmd(container_engine()), "run", "-d", "--name", container_name(),
            *restart, "--user", user, *_RUN_FLAGS, "-v", f"{scratch}:{scratch}",
            image, "sleep", "infinity"]


def _q(arg: str) -> str:
    """Double-quote an argument with a space for a copy-paste hint (PowerShell and
    bash both read "a b" as one argument)."""
    return f'"{arg}"' if " " in arg else arg


# --- container-routed solvers beyond OpenFOAM (issue #419) ------------------------

def _container_routed(spec: dict) -> bool:
    """True when ``spec``'s solver runs inside the container: the ``container``
    substrate is selected and the solver is one it carries — the OpenFOAM-backed set
    (``substrate_bins``) or a ``"container": True`` entry. Host installs of a routed
    solver are ignored: they are not what ``<engine> exec`` runs."""
    return (bool(spec.get("substrate_bins") or spec.get("container"))
            and substrate() == "container")


def container_carries(name: str) -> bool:
    """Whether the solver image carries solver ``name`` (the OpenFOAM-backed set or a
    ``"container": True`` entry), whichever substrate is selected — what doctor asks
    before offering the container route for a family that is not ready."""
    try:
        spec = _spec(name)
    except ValueError:
        return False
    return bool(spec.get("substrate_bins") or spec.get("container"))


def routes_through_container(name: str) -> bool:
    """Public :func:`_container_routed` by solver name — what the worker asks before
    wrapping a launch in :func:`solver_argv` / staging a runner. Raises ValueError
    for an unknown solver."""
    return _container_routed(_spec(name))


_ctr_probe_cache: dict = {}        # (engine, name, argv) -> (monotonic_deadline, (rc, out)|None)


def _container_probe_exec(engine: str, name: str, argv: tuple, timeout_s: float):
    """``<engine> exec <name> <argv>`` -> ``(returncode, stdout)``, or None when the
    engine is missing or the exec hangs. Never ``-i``, and stdin is /dev/null: a probe
    has nothing to send."""
    import subprocess
    try:
        proc = subprocess.run([*_engine_cmd(engine), "exec", name, *argv], capture_output=True,
                              text=True, timeout=timeout_s, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return None
    return proc.returncode, proc.stdout


def _container_probe(engine: str, name: str, argv: tuple):
    """Cached :func:`_container_probe_exec`. THE INJECTABLE SEAM: tests fake what the
    container holds by replacing this function, which also bypasses the cache. Every
    probe is READ-ONLY (``command -v``, ``test -x``, a find_spec), so discovery stays
    side-effect-free in the sense capabilities() promises."""
    import time as _time
    ttl = float(_config.get("ANKUSDRIVE_MULTIPASS_CACHE_S") or _VM_INFO_TTL_S)
    key = (engine, name, tuple(argv))
    now = _time.monotonic()
    hit = _ctr_probe_cache.get(key)
    if hit and hit[0] > now:
        return hit[1]
    timeout_s = _engine_timeout("ANKUSDRIVE_CONTAINER_PROBE_TIMEOUT_S", 30.0)
    result = _container_probe_exec(engine, name, tuple(argv), timeout_s)
    _ctr_probe_cache[key] = (now + ttl, result)
    return result


def _container_binary(spec: dict):
    """The in-container path of a ``"container": True`` binary solver, found by
    probing the running container: each registry binary on its PATH, then in the
    spec's Linux install dirs. None when the container is not running or holds none —
    so an image that lacks the solver reports it missing instead of ready."""
    if container_state() != "running":
        return None
    names = " ".join(spec["binaries"])
    dirs = " ".join(spec["dirs"].get("Linux", ()))
    script = (f'for b in {names}; do p=$(command -v "$b") && {{ echo "$p"; exit 0; }}; '
              f'done; for d in {dirs}; do for b in {names}; do '
              f'[ -x "$d/$b" ] && {{ echo "$d/$b"; exit 0; }}; done; done; exit 1')
    r = _container_probe(container_engine(), container_name(), ("sh", "-c", script))
    if not r or r[0] != 0:
        return None
    lines = (r[1] or "").strip().splitlines()
    return lines[0] if lines and lines[0].startswith("/") else None


# --- what the image says it contains (#422 part C) ----------------------------------
# The host cannot see inside the container, so an in-container path is trusted rather
# than stat'd (#361). That is safe while every image carries every solver; once an
# image can legitimately omit one, the same trust becomes "ready via yade (in
# container)" followed by a failed solve. So the image states its contents at
# /etc/ankusdrive/solvers.json and that answer wins. An image without one — anything
# built before #422 — falls back to probing, unchanged.

_MANIFEST_PATH = "/etc/ankusdrive/solvers.json"


def container_manifest():
    """The running container's solver manifest as a dict, or None when it has none
    (an older image), is not running, or the file does not parse. Cached with the
    other container reads. The manifest is DATA: paths and reasons are reported to the
    user, never executed."""
    if container_state() != "running":
        return None
    r = _container_probe(container_engine(), container_name(), ("cat", _MANIFEST_PATH))
    if not r or r[0] != 0:
        return None
    import json as _json
    try:
        data = _json.loads(r[1])
    except (ValueError, TypeError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("solvers"), dict):
        return None
    return data


def manifest_key(name: str) -> str:
    """The name the IMAGE uses for registry solver ``name``. They agree except for the
    FSI stack, which the registry keys on its linchpin binary (``precice``) while the
    image — and tools/build_solver_image.sh — calls the whole stack ``fsi``. A hint
    that told the reader to rebuild with `precice` would name a solver the build
    script rejects."""
    return {"precice": "fsi", "openinjmoldsim": "oims"}.get(name, name)


def container_excludes(name: str):
    """The reason the running container's image deliberately lacks solver ``name``, or
    None when it carries it, has no manifest, or does not mention it. Registry names
    map to manifest keys one-to-one except the FSI stack, which the image records
    under ``fsi`` (the registry calls its linchpin binary ``precice``)."""
    manifest = container_manifest()
    if manifest is None:
        return None
    key = manifest_key(name)
    if key in manifest["solvers"]:
        return None
    excluded = manifest.get("excluded")
    if isinstance(excluded, dict) and key in excluded:
        reason = excluded[key]
        return (reason.get("reason") if isinstance(reason, dict) else str(reason)) \
            or "not in this image"
    return None


def container_image() -> dict | None:
    """What image the running solver container was created from:
    ``{"ref": <repo:tag or repo@digest as given>, "digest": "sha256:…"|None}``, or
    None when nothing is running (#423).

    The digest is what a signature is over, so it is what `doctor` prints and what
    scripts/verify-container-image.sh takes. A locally built image has no registry
    digest; that is reported as None rather than guessed at."""
    if not container_available():
        return None
    payload = _container_inspect_config(container_engine(), container_name())
    if not payload:
        return None
    import json as _json
    try:
        data = _json.loads(payload)
    except (ValueError, TypeError):
        return None
    if not isinstance(data, dict):
        return None
    ref = data.get("Image") or None
    digests = data.get("RepoDigests") or []
    digest = None
    for rd in digests if isinstance(digests, list) else []:
        if "@" in str(rd):
            digest = str(rd).split("@", 1)[1]
            if ref and str(rd).startswith(str(ref).split(":")[0]):
                break
    return {"ref": ref, "digest": digest}


def _container_inspect_config_exec(engine: str, name: str, timeout_s: float):
    """``<engine> inspect`` of the container's image reference + repo digests, as JSON
    text, or None. Two reads in one: the container names its image, the image carries
    the digest the registry served it under."""
    import subprocess
    try:
        # container -> image ref, then image -> repo digests (the container object
        # does not carry them)
        proc = subprocess.run([*_engine_cmd(engine), "container", "inspect", "--format",
                               "{{.Config.Image}}", name],
                              capture_output=True, text=True, timeout=timeout_s,
                              stdin=subprocess.DEVNULL)
        if proc.returncode != 0:
            return None
        ref = (proc.stdout or "").strip()
        if not ref:
            return None
        proc = subprocess.run([*_engine_cmd(engine), "image", "inspect", "--format",
                               "{{json .RepoDigests}}", ref],
                              capture_output=True, text=True, timeout=timeout_s,
                              stdin=subprocess.DEVNULL)
        rds = (proc.stdout or "").strip() if proc.returncode == 0 else "[]"
    except (OSError, subprocess.SubprocessError):
        return None
    import json as _json
    return _json.dumps({"Image": ref, "RepoDigests": _json.loads(rds or "[]")})


def _container_inspect_config(engine: str, name: str):
    """Cached :func:`_container_inspect_config_exec`. THE INJECTABLE SEAM for tests."""
    import time as _time
    ttl = float(_config.get("ANKUSDRIVE_MULTIPASS_CACHE_S") or _VM_INFO_TTL_S)
    key = (engine, name, "image")
    now = _time.monotonic()
    hit = _ctr_probe_cache.get(key)
    if hit and hit[0] > now:
        return hit[1]
    timeout_s = _engine_timeout("ANKUSDRIVE_MULTIPASS_TIMEOUT_S", 5.0)
    payload = _container_inspect_config_exec(engine, name, timeout_s)
    _ctr_probe_cache[key] = (now + ttl, payload)
    return payload


# --- is this image ours? (#423) -----------------------------------------------------
# Signing the published images is only half the answer; the other half is a user
# asking "what am I running my geometry through?" and getting a checkable reply.
#
# There are THREE outcomes, and conflating them is how a security signal becomes
# noise people learn to ignore:
#
#   verified   provenance names THIS repo and the workflow that builds images.
#   unsigned   no attestation at all — an image built with
#              tools/build_solver_image.sh, one published before signing existed, or
#              simply no network / no `gh`. Legitimate and common; it warns once and
#              can be silenced with ANKUSDRIVE_ALLOW_UNVERIFIED_IMAGE=1.
#   mismatch   an attestation EXISTS but does not name this repo/workflow. That is an
#              image claiming to be ours, which no setting silences.
#
# Nothing here blocks a solve. A check that stranded someone offline, or someone
# running the image they built themselves, would be worse than the risk it covers.

_IMAGE_REPO = "gchen19/AnkusDrive"
_IMAGE_WORKFLOW = ".github/workflows/heavy-image.yml"


def image_base(ref: str) -> str:
    """``ghcr.io/o/i:tag`` or ``ghcr.io/o/i@sha256:…`` -> ``ghcr.io/o/i``.

    Naive splitting on ':' breaks on both of the shapes that matter: a digest-pinned
    ref (which is what users are told to pin) and a registry with a port. Only a colon
    in the LAST path segment is a tag."""
    base = (ref or "").split("@", 1)[0]
    head, sep, tail = base.rpartition("/")
    if ":" in tail:
        tail = tail.rsplit(":", 1)[0]
    return f"{head}{sep}{tail}"


def _classify_verify_output(rc: int, text: str) -> tuple:
    """``(status, reason)`` from the verifier's exit code and output.

    gh has no machine-readable "why it failed", so this reads its message — and when
    the message is one it does not recognise, it says ``unavailable`` rather than
    guessing. Calling an unrecognised failure ``mismatch`` would cry wolf; calling it
    ``unsigned`` would wave through the one case worth alarm."""
    if rc == 0:
        return "verified", ""
    low = (text or "").lower()
    for needle in ("no attestation", "no matching attestation", "not found",
                   "could not find", "failed to fetch attestation"):
        if needle in low:
            return "unsigned", "no attestation was published for this digest"
    for needle in ("verification failed", "does not match", "no trusted",
                   "signature", "certificate identity", "predicate"):
        if needle in low:
            return "mismatch", "an attestation exists but does not name this repository"
    if "authentication" in low or "gh auth login" in low or "http 401" in low:
        return "unavailable", "gh is not authenticated (`gh auth login`)"
    # An old gh answers "unknown command" and prints its entire usage; quoting that
    # back at the reader tells them nothing about their image.
    if "unknown command" in low or "available commands:" in low:
        return "unavailable", ("this gh has no `attestation` command — it needs "
                               ">= 2.49 (https://cli.github.com)")
    tail = " ".join((text or "").split())[-200:]
    return "unavailable", tail or f"verifier exited {rc}"


def _gh_verify_exec(ref: str, timeout_s: float):
    """Run ``gh attestation verify`` for ``ref``, returning ``(rc, combined output)``
    or None when gh is missing. THE INJECTABLE SEAM: tests replace this."""
    import subprocess
    if not shutil.which("gh"):
        return None
    try:
        proc = subprocess.run(
            ["gh", "attestation", "verify", f"oci://{ref}", "--repo", _IMAGE_REPO,
             "--signer-workflow", f"{_IMAGE_REPO}/{_IMAGE_WORKFLOW}"],
            capture_output=True, text=True, timeout=timeout_s,
            stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return None
    return proc.returncode, (proc.stdout or "") + (proc.stderr or "")


def allow_unverified_image() -> bool:
    """Whether the user has accepted running an UNSIGNED image —
    ``ANKUSDRIVE_ALLOW_UNVERIFIED_IMAGE`` (env -> config.toml). It silences the
    ``unsigned`` warning only; a ``mismatch`` is never silenced by it."""
    raw = str(_config.get("ANKUSDRIVE_ALLOW_UNVERIFIED_IMAGE") or "").strip().lower()
    return raw in ("1", "true", "yes", "on")


def verify_container_image(ref: str | None = None, *, timeout_s: float = 60.0) -> dict:
    """Check that the solver container's image was built by this repository (#423).

    NETWORK: this is the one solver call that reaches the internet, so it is never on
    a default path — ``doctor --verify-image`` / ``setup_status(verify_image=True)``
    ask for it explicitly. Returns
    ``{status, digest, ref, repo, workflow, reason, allowed_by_config, self_declared}``
    with ``status`` one of ``verified`` / ``unsigned`` / ``mismatch`` /
    ``unavailable``.

    The caller chooses WHAT to verify; it can never choose WHO must have signed it —
    the repo and workflow are constants above, or the answer would mean nothing.

    ``self_declared`` is what the image says about itself (the #422 manifest: a local
    build stamps its commit). It is used to PHRASE the result — "the image you built
    here" reads differently from an anonymous one — and never as evidence: anything
    can write that file. Only the signature is evidence."""
    img = container_image() if ref is None else {"ref": ref, "digest": None}
    out = {"status": "unavailable", "ref": None, "digest": None,
           "repo": _IMAGE_REPO, "workflow": _IMAGE_WORKFLOW, "reason": "",
           "allowed_by_config": allow_unverified_image(), "self_declared": None}
    if not img:
        out["reason"] = "no solver container is running"
        return out
    out["ref"], out["digest"] = img.get("ref"), img.get("digest")
    manifest = container_manifest()
    if isinstance(manifest, dict) and isinstance(manifest.get("built"), dict):
        out["self_declared"] = manifest["built"]
    if ref is None and not out["digest"]:
        # A locally built image has no registry digest, so there is nothing published
        # to verify it against — that is a fact about the image, not a failure.
        out["status"] = "unsigned"
        out["reason"] = "built locally, so no published digest exists to verify"
        return out
    target = ref or f"{image_base(str(out['ref']))}@{out['digest']}"
    result = _gh_verify_exec(target, timeout_s)
    if result is None:
        out["reason"] = ("the GitHub CLI (gh >= 2.49) is needed to check the "
                         "signature: https://cli.github.com")
        return out
    out["status"], out["reason"] = _classify_verify_output(*result)
    return out


def container_privileges() -> dict | None:
    """How much the running solver container is allowed to do, against what the
    documented `docker run` grants (#423): ``{network, root, capabilities, writable,
    loose: [what is looser than documented]}``, or None when nothing is running.

    Reported, never enforced. A user may have good reasons — an engine that cannot do
    `--network none`, a container someone else created — and a solver that refuses to
    run because its container is too permissive helps nobody. But a solver container
    with the network up and root inside is worth saying out loud once."""
    if not container_available():
        return None
    payload = _container_inspect_privileges(container_engine(), container_name())
    if not payload:
        return None
    # "<network>|<user>|<capdrop json>|<readonly>" — see the exec below for why this
    # is four fields and not one JSON object
    parts = payload.strip().split("|")
    if len(parts) != 4:
        return None
    import json as _json
    net, user, caps_raw, readonly_raw = parts
    try:
        caps = _json.loads(caps_raw or "[]") or []
    except (ValueError, TypeError):
        caps = []
    caps = [str(c).upper() for c in caps] if isinstance(caps, list) else []
    readonly = readonly_raw.strip().lower() == "true"
    out = {"network": net, "root": user in ("", "0", "root"),
           "capabilities": "dropped" if "ALL" in caps else "default",
           "writable": not readonly, "loose": []}
    if net not in ("none",):
        out["loose"].append("network is reachable (--network none)")
    if out["root"]:
        out["loose"].append('runs as root (--user "$(id -u):$(id -g)")')
    if out["capabilities"] != "dropped":
        out["loose"].append("keeps Linux capabilities (--cap-drop ALL)")
    if out["writable"]:
        out["loose"].append("root filesystem is writable (--read-only)")
    return out


def _container_inspect_privileges_exec(engine: str, name: str, timeout_s: float):
    """``<engine> container inspect`` of the bits that say what the container may do."""
    import subprocess
    # Four fields joined, not one JSON object: docker's template engine has no `dict`
    # function (podman/nerdctl differ again), and a format that fails to parse returns
    # nothing — which would silently read as "nothing to report".
    fmt = ('{{.HostConfig.NetworkMode}}|{{.Config.User}}'
           '|{{json .HostConfig.CapDrop}}|{{.HostConfig.ReadonlyRootfs}}')
    try:
        proc = subprocess.run([*_engine_cmd(engine), "container", "inspect", "--format", fmt,
                               name],
                              capture_output=True, text=True, timeout=timeout_s,
                              stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return None
    return proc.stdout if proc.returncode == 0 else None


def _container_inspect_privileges(engine: str, name: str):
    """Cached :func:`_container_inspect_privileges_exec`. THE INJECTABLE SEAM."""
    import time as _time
    ttl = float(_config.get("ANKUSDRIVE_MULTIPASS_CACHE_S") or _VM_INFO_TTL_S)
    key = (engine, name, "privileges")
    now = _time.monotonic()
    hit = _ctr_probe_cache.get(key)
    if hit and hit[0] > now:
        return hit[1]
    timeout_s = _engine_timeout("ANKUSDRIVE_MULTIPASS_TIMEOUT_S", 5.0)
    payload = _container_inspect_privileges_exec(engine, name, timeout_s)
    _ctr_probe_cache[key] = (now + ttl, payload)
    return payload


def container_path_exists(path: str, *, is_dir: bool = False) -> bool:
    """Whether ``path`` exists INSIDE the running container — a directory with
    ``is_dir``, else an executable file. False when the container is not running, so
    callers fall back to whatever they do for an unreachable substrate."""
    if not path.startswith("/") or container_state() != "running":
        return False
    r = _container_probe(container_engine(), container_name(),
                         ("test", "-d" if is_dir else "-e", path))
    return bool(r) and r[0] == 0


def container_file_exists(path: str) -> bool:
    """Whether ``path`` is an executable file INSIDE the running container — the
    routed twin of ``os.path.isfile`` for a companion binary the host cannot stat
    (ElmerGrid / ViewFactors next to an in-container ElmerSolver)."""
    if not path.startswith("/") or container_state() != "running":
        return False
    r = _container_probe(container_engine(), container_name(), ("test", "-x", path))
    return bool(r) and r[0] == 0


def solver_file_exists(solver: str, path: str) -> bool:
    """Whether ``path`` is an executable file where solver ``solver`` runs: inside the
    container when it is routed there (#419), else on the host. A plain
    ``os.path.isfile`` would answer False for every in-container binary, which is how
    a gate meant to skip an absent solver silently skips a present one."""
    if routes_through_container(solver):
        return container_file_exists(path)
    return os.path.isfile(path)


def _wsl_routed_argv(argv: list) -> list | None:
    """``argv`` wrapped in the wsl launcher when it names an IN-DISTRO program, else
    None (meaning: leave argv alone).

    The direct-launch twin of :func:`bash_argv`'s ``wsl`` branch (#193), for the
    runners that exec a solver binary or interpreter instead of a bash script — YADE's
    ``dem_gpl_runner`` is the case that motivated it (issue #463). Without this, a
    ``yade`` resolved inside the distro was discovered (``via: "wsl"``) and then handed
    to a native ``subprocess.run``, which cannot exec a Linux path.

    Routing is decided by the resolved program's SHAPE — a leading ``/`` on Windows
    under the ``wsl`` substrate — which is exactly the test that tags ``via: "wsl"`` in
    find_solver, so discovery and launch can never disagree about where a solver runs.
    Host arguments are mapped through :func:`win_to_posix`, so the runner script on
    ``C:`` is readable from inside the distro with no copy.

    No ``-i``: unlike ``<engine> exec``, wsl.exe passes the caller's stdin through
    already, which is what the sentinel-JSON runners need."""
    if not (argv and platform.system() == "Windows"
            and argv[0].startswith("/") and substrate() == "wsl"):
        return None
    d = wsl_distro()
    return ["wsl", *(["-d", d] if d else []), "-e", *[win_to_posix(a) for a in argv]]


def solver_argv(name: str, argv, cwd: str | None = None, *, stdin: bool = False) -> list:
    """The argv that launches solver ``name``'s process: ``argv`` unchanged unless the
    solver is container-routed (:func:`routes_through_container`), then
    ``[<engine>, "exec", ["-i"], ["-w", <cwd>], <container>, *argv]``, or resolved
    inside the WSL distro, then ``["wsl", "-d", <distro>, "-e", *argv]`` with host
    paths mapped to ``/mnt`` (:func:`_wsl_routed_argv`) — the direct-launch twin of
    :func:`bash_argv` (#419, #463).

    ``cwd`` is the case dir, meaningful inside the container because the host scratch
    is mounted at the same path. ``stdin=True`` adds ``-i`` and is ONLY for a launch
    whose stdin is a pipe the caller owns (``subprocess.run(input=...)`` — the
    sentinel-JSON runners), which would otherwise read EOF. Never for an inherited
    stdin: that is #223's stdin-theft class. A registry ``container_env`` crosses as
    ``-e`` (an ``env=`` on the host Popen would stop at the exec client)."""
    argv = [str(a) for a in argv]
    spec = _spec(name)
    if (wrapped := _wsl_routed_argv(argv)) is not None:
        return wrapped
    if not _container_routed(spec):
        return argv
    env = [f for k, v in spec.get("container_env", {}).items() for f in ("-e", f"{k}={v}")]
    return [*_engine_cmd(container_engine()), "exec", *(["-i"] if stdin else []), *env,
            *(["-w", container_path(cwd)] if cwd else []), container_name(),
            *(container_path(a) for a in argv)]


def stage_runner(name: str, runner: str) -> str:
    """The path solver ``name`` should run ``runner`` (a standalone ``*_runner.py``)
    from. Unrouted: ``runner`` itself. Container-routed: a copy under the host scratch
    (``tempfile.gettempdir()``, the directory mounted at the same path), keyed by
    content hash so concurrent solves share one file and an upgrade never runs a stale
    runner — the installed package directory is not visible inside the container.

    The scratch can be a shared ``/tmp``, where another local user could plant a file
    at that predictable path to have it executed. So a staged copy is reused only when
    this user owns it and its bytes are exactly the runner's; anything else is ignored
    and the runner is written into a fresh private (0700) directory instead."""
    if not routes_through_container(name):
        return runner
    import hashlib
    import tempfile
    with open(runner, "rb") as f:
        data = f.read()
    base = os.path.join(tempfile.gettempdir(), "ankusdrive-runners")
    dest = os.path.join(base, hashlib.sha256(data).hexdigest()[:16], os.path.basename(runner))
    if _owned_with_bytes(dest, data):
        return dest
    try:
        from ankusdrive import cases as _cases
        _cases.private_dir(base)
        _cases.private_dir(os.path.dirname(dest))
        if _owned_by_me(base) and _owned_by_me(os.path.dirname(dest)):
            tmp = f"{dest}.{os.getpid()}.tmp"
            with open(tmp, "wb") as f:
                f.write(data)
            os.replace(tmp, dest)            # atomic: a racing solve never reads half a file
            if _owned_with_bytes(dest, data):
                return dest
    except OSError:
        pass
    from ankusdrive import cases as _cases
    private = _cases.private_mkdtemp("ankusdrive-runner-")    # 0700, unpredictable name
    dest = os.path.join(private, os.path.basename(runner))
    with open(dest, "wb") as f:
        f.write(data)
    return dest


def _owned_by_me(path: str) -> bool:
    """``path`` exists, is not a symlink, and belongs to this user (POSIX; always True
    where there are no uids)."""
    try:
        st = os.lstat(path)
    except OSError:
        return False
    import stat as _stat
    if _stat.S_ISLNK(st.st_mode):
        return False
    return not hasattr(os, "getuid") or st.st_uid == os.getuid()


def _owned_with_bytes(path: str, data: bytes) -> bool:
    """``path`` is a regular file this user owns whose content is exactly ``data``."""
    if not _owned_by_me(path):
        return False
    try:
        with open(path, "rb") as f:
            return f.read() == data
    except OSError:
        return False


def bash_argv(script: str, case_dir: str | None = None) -> list:
    """The argv that runs ``script`` under bash in the caller's ``cwd`` (the case
    dir). One launcher per substrate (:func:`substrate`), the same bash script inside
    (issues #193, #361):

      * **POSIX/Linux** — ``["bash", "-c", script]``; the caller's ``cwd`` is used.
      * **Windows** — ``["wsl", "-d", <distro>, "-e", "bash", "-c", script]``.
        wsl.exe auto-maps a Windows ``cwd`` to ``/mnt/<drive>/...`` so callers pass
        their Windows case_dir unchanged, and ``-d`` pins the SAME distro discovery
        probed via \\\\wsl$ so probe and launch can never disagree.
      * **macOS** — ``["multipass", "exec", <inst>, "--", "bash", "-c", "cd <case>
        && " + script]``. OpenFOAM on macOS runs in a Multipass VM (openfoam.org's
        official, arm64-native substrate); ``multipass exec`` starts in the VM home,
        so the case dir is ``cd``'d into *inside* the script — the host scratch is
        expected mounted at the same absolute path in the VM (``multipass mount``),
        so the path lines up. The host ``cwd`` is then irrelevant.
      * **container** — ``[<engine>, "exec", "-w", <case>, <container>, "bash", "-c",
        script]``. Same contract as Multipass: the host scratch is bind-mounted at the
        same absolute path, so ``-w`` names the case dir inside the container. No
        ``-i``: the container never gets the caller's stdin (#223's stdin-theft class).

    The bash-launch twin of :func:`run_argvs` (the no-shell native path SU2 uses)."""
    sub = substrate()
    if sub == "wsl":
        d = wsl_distro()
        return ["wsl", *(["-d", d] if d else []), "-e", "bash", "-c", script]
    if sub == "multipass":
        import shlex
        body = f"cd {shlex.quote(case_dir)} && {script}" if case_dir else script
        return ["multipass", "exec", foam_instance(), "--", "bash", "-c", body]
    if sub == "container":
        return [*_engine_cmd(container_engine()), "exec",
                *(["-w", container_path(case_dir)] if case_dir else []),
                container_name(), "bash", "-c", script]
    return ["bash", "-c", script]


def runs_in_substrate() -> bool:
    """True when :func:`bash_argv` wraps the script in a separate *relay* process —
    ``wsl.exe``, ``multipass`` or ``<engine> exec`` (issues #193, #361) — rather than
    launching bash directly. Behind a relay, terminating the launched Popen only
    reaches the relay, not the solver inside the distro/VM/container, so callers that
    must actually stop the solver (FSI's ``_stop_participant``) sweep it by pidfile
    instead. False for ``native``, where the Popen IS the solver's process tree."""
    return substrate() != "native"


def clean_wsl_text(s: str) -> str:
    """Strip the NULs wsl.exe's own UTF-16LE messages leave in text-mode capture
    (e.g. a missing-distro error) so log tails stay readable. Solver output is
    plain UTF-8 and passes through untouched; no-op off-Windows."""
    return s.replace("\x00", "") if s else s


def _substrate_override(value: str, *, is_dir: bool) -> str | None:
    """Validate a user-supplied ``ANKUSDRIVE_*`` path override for a solver that may
    live inside the platform's Linux substrate (issue #193) — the OpenFOAM-backed
    families: CFD, the preCICE FSI stack, and injection-molding fill.

    Windows normalizes a \\\\wsl$ override and checks it through the mirror; Linux
    checks the host directly. macOS trusts an absolute POSIX override as an in-VM
    path when ``multipass`` is present — the Multipass VM filesystem is opaque from
    the host, so the override (which the provisioning step sets to a VM path) can't
    be stat'd from macOS, and rejecting it would leave every OpenFOAM-exclusive
    family permanently unresolvable there. The ``container`` substrate is trusted the
    same way, for the same reason (#361). Returns the normalized path, or None if it
    doesn't check out."""
    p = wsl_posix(value)                     # \\wsl$ overrides normalize to POSIX
    # Under `container` a file on the HOST proves nothing (#460): a native install's
    # path exists here and not in the image, which is exactly the trap below.
    in_container = substrate() == "container"
    if not in_container and (_posix_isdir(p) if is_dir else _posix_isfile(p)):
        return p
    if not (_opaque_substrate_available() and p.startswith("/")):
        return None
    # A Multipass VM can only be trusted — there is nothing to ask. A RUNNING container
    # can be asked, and should be (#422): a config.toml or ANKUSDRIVE_* written for a
    # HOST install is an absolute path too, so it is trusted here and then sourced
    # inside a container that has no such file. The solve dies with `blockMesh: command
    # not found`, naming nothing that points at the real cause. Asking turns that into
    # a named miss at discovery time. An unreachable/older container still trusts.
    if in_container and container_state() == "running":
        return p if container_path_exists(p, is_dir=is_dir) else None
    return p                                 # in-VM path; host can't confirm


def _override_candidates(name: str, spec: dict) -> list:
    """The user-supplied path overrides for a binary solver, in precedence order:
    ``ANKUSDRIVE_<NAME>_PATH`` then the spec's ``env_aliases`` (the documented
    per-solver variable names, e.g. the FSI stack's ANKUSDRIVE_CCX_PRECICE). Each
    resolves through the config layer (env -> config.toml). No existence check."""
    return [value for _, value in _override_vars(name, spec)]


def _override_vars(name: str, spec: dict) -> list:
    """:func:`_override_candidates` with the variable each came from, as
    ``[(var, value)]`` — so a hint names the variable the user actually set."""
    out = []
    for var in (f"ANKUSDRIVE_{name.upper()}_PATH", *spec.get("env_aliases", ())):
        if value := _config.get(var):
            out.append((var, value))
    return out


def _version_key(path: str) -> list:
    """Natural sort key, so `Blender 10.0` sorts after `Blender 9.9`."""
    import re
    return [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", path)]


# Windows machine-wide roots that an MCP host does NOT pass to the server. The MCP
# SDK's get_default_environment() forwards APPDATA, LOCALAPPDATA, PATH, USERPROFILE
# and friends but NOT ProgramFiles — so `%ProgramFiles%\...` in a dir_glob went
# unexpanded, the pattern was dropped, and a per-machine install (the `blender-msi`
# / `blender-winget` shape, or a hand-run vendor installer) was invisible to
# `ankusdrive mcp` even though `ankusdrive doctor` in a normal shell resolved it —
# the worst failure shape there is: doctor says ready, the tool says not installed.
# These roots are fixed by Windows itself, so falling back to them is safe.
_WINDOWS_ROOT_FALLBACKS = {
    "ProgramFiles": r"{drive}\Program Files",
    "ProgramFiles(x86)": r"{drive}\Program Files (x86)",
    "ProgramW6432": r"{drive}\Program Files",
    "ProgramData": r"{drive}\ProgramData",
}


def _expand_win_roots(pat: str) -> str:
    """Substitute the well-known Windows roots os.path.expandvars could not, because
    the variable is absent from a scrubbed MCP-host environment. Env wins when set;
    names are matched case-insensitively, the way Windows treats them."""
    import re
    if "%" not in pat:
        return pat
    drive = os.environ.get("SystemDrive") or "C:"
    for name, default in _WINDOWS_ROOT_FALLBACKS.items():
        value = os.environ.get(name) or default.format(drive=drive)
        pat = re.sub(re.escape(f"%{name}%"), lambda _, v=value: v, pat, flags=re.I)
    return pat


def _versioned_dirs(patterns) -> list:
    """Existing directories matching a spec's ``dir_globs`` (``~`` and ``%VAR%``
    expanded), newest version first. A ``%VAR%`` naming a well-known Windows root
    falls back to its standard location (see ``_WINDOWS_ROOT_FALLBACKS``); any other
    unset ``%VAR%`` drops its pattern rather than globbing a literal
    ``%SOMETHING%`` directory."""
    import glob as _glob
    out = []
    for pat in patterns:
        pat = _expand_win_roots(os.path.expandvars(os.path.expanduser(pat)))
        if "%" in pat or "$" in pat:
            continue
        out.extend(sorted((d for d in _glob.glob(pat) if os.path.isdir(d)),
                          key=_version_key, reverse=True))
    return out


def _binary_candidates(name: str, spec: dict) -> list:
    """Ordered candidate paths for a binary solver, most-preferred first:
    ANKUSDRIVE_<NAME>_PATH env override -> PATH (shutil.which) -> common per-OS
    install dirs -> FreeCAD's bundled bin/ (for ``freecad_bundled`` solvers). Pure
    lookup — no side effects, no existence check (the caller filters). Mirrors
    worker.py's _renderer_exec_candidates, minus the FreeCAD prefs step."""
    candidates = list(_override_candidates(name, spec))  # 1) env -> config file
    for binname in spec["binaries"]:                 # 2) PATH (honors Windows PATHEXT)
        if found := shutil.which(binname):
            candidates.append(found)
    for d in spec["dirs"].get(platform.system(), ()):  # 3) common install dirs
        for binname in spec["binaries"]:
            for exe in (binname, binname + ".exe"):
                candidates.append(os.path.join(d, exe))
    for d in _versioned_dirs(spec.get("dir_globs", {}).get(platform.system(), ())):
        for binname in spec["binaries"]:             # 3b) versioned install dirs
            for exe in (binname, binname + ".exe"):
                candidates.append(os.path.join(d, exe))
    # 4) the provisioners' portable extracts: scripts/install-solvers.ps1 unzips
    #    SU2/PrusaSlicer/Elmer under %LOCALAPPDATA%\AnkusDrive\solvers, and
    #    scripts/install-solvers.sh (Darwin) unzips SU2 under
    #    ~/Library/Application Support/AnkusDrive/solvers — so a provisioned box
    #    resolves them with NO env var, the way an MCP host with a minimal
    #    environment launches `ankusdrive mcp` (issue #205 / #199 / #194).
    #    A box provisioned by <=0.4.x under the pre-rename directory is no longer
    #    probed (removed in 0.6, #519); `ankusdrive doctor` names that directory
    #    when it still holds solvers, so the miss is never silent.
    prov_bases = []
    if platform.system() == "Windows" and (lad := os.environ.get("LOCALAPPDATA")):
        prov_bases = [os.path.join(lad, "AnkusDrive", "solvers")]
    elif platform.system() == "Darwin":
        prov_bases = [os.path.expanduser("~/Library/Application Support/AnkusDrive/solvers")]
    if prov_bases:
        import glob as _glob
        suffix = ".exe" if platform.system() == "Windows" else ""
        for prov_base in prov_bases:
            for binname in spec["binaries"]:
                candidates.extend(sorted(_glob.glob(
                    os.path.join(prov_base, "*", "**", binname + suffix),
                    recursive=True), reverse=True))   # newest versioned dir first
    if spec.get("freecad_bundled"):                  # 5) FreeCAD's bundled bin/ (ccx, gmsh)
        for d in _freecad_bundled_bin_dirs():
            for binname in spec["binaries"]:
                for exe in (binname, binname + ".exe"):
                    candidates.append(os.path.join(d, exe))
    # 6) inside the WSL distro (issue #193): the OpenFOAM-backed families run via
    #    `wsl -e bash` on Windows, so an in-distro binary counts as resolvable.
    #    Probed glob-only through the \\wsl$ mirror; the candidates are the POSIX
    #    paths the in-distro bash scripts consume. (No macOS twin: a Multipass VM's
    #    filesystem is opaque from the host, so there is nothing to glob — the
    #    in-VM binary resolves only from an explicit override, see _vm_binary_path.)
    if platform.system() == "Windows" and spec.get("substrate_bins") and wsl_available():
        for d in spec["substrate_bins"]:
            for binname in spec["binaries"]:
                candidates.extend(_posix_glob((d + "/" + binname,)))
    return candidates


def _binary_path(name: str, spec: dict):
    """First existing candidate path for a binary solver, or None. Side-effect-free
    (does not mutate any environment) — safe for the capabilities probe."""
    for c in _binary_candidates(name, spec):
        if c and _posix_isfile(c):
            return c
    return None


def _vm_binary_path(name: str, spec: dict):
    """macOS only: the in-VM path of a substrate solver, taken from an explicit
    override (issue #193). OpenFOAM and the preCICE stack live inside the Multipass
    VM, whose filesystem the host cannot stat or glob — so unlike WSL there is no
    discovery here, only trust: an absolute POSIX override for a substrate solver
    (``substrate_bins``) is accepted when ``multipass`` is present, because that is
    exactly the path ``bash_argv`` will hand to ``multipass exec``. The ``container``
    substrate resolves the same way (#361). Returns the path or None; None whenever
    no opaque substrate is reachable, where :func:`_binary_path` governs."""
    if spec.get("container") and _container_routed(spec):
        # #419 (YADE, Elmer): without an override the running container is probed,
        # never assumed to hold the solver. An override is honoured, but checked
        # inside the container (#422) — a host path in a config.toml is absolute too.
        # One that names nothing there is REPORTED, not stepped over (#443): falling
        # back to the image's copy would quietly discard what the user set, and the
        # override that wins by precedence is the one they meant. _unwired_found names
        # it in the hint. Only a stopped/absent container still trusts it — there is
        # nothing to ask.
        if not container_available():
            return None
        if container_excludes(name):         # the image says it left this one out
            return None
        if override := next(iter(_override_candidates(name, spec)), None):
            if not override.startswith("/"):
                return None                  # can never name an in-container file
            if container_state() == "running" and not container_file_exists(override):
                return None                  # names nothing in this image
            return override
        return _container_binary(spec)
    if not (spec.get("substrate_bins") and _opaque_substrate_available()):
        return None
    if substrate() == "container":
        # #460: the same rule as above for the OpenFOAM/FSI set — the override that
        # wins by precedence is the one meant; one the container rejects is a miss
        # (reported by _unwired_found), never a cue to try the next variable.
        if container_excludes(name):         # the image says it left this one out
            return None
        if override := next(iter(_override_candidates(name, spec)), None):
            return _substrate_override(override, is_dir=False)
        return None
    for c in _override_candidates(name, spec):
        if r := _substrate_override(c, is_dir=False):
            return r
    return None


# --- installed-but-unwired probe (issue #177) ----------------------------------
# A solver's discovery can be *env-scoped*: its binary only lands on PATH after an
# etc/bashrc is sourced (OpenFOAM), or its python lives in a dedicated venv reached
# via a ANKUSDRIVE_*_PYTHON env var (openEMS, bempp). In a bare shell — env unset —
# find_solver() then reports it flatly absent even though it is installed and green
# in CI. These probes look, READ-ONLY (never source a bashrc, never set an env var),
# for a well-known artifact that proves "installed but not wired into this shell",
# so discovery can report the third state ``unwired`` with the exact wire-up hint.

def _repo_root() -> str:
    """Repo root used to locate the dedicated per-solver venvs (``.venv-openems``,
    ``.venv-bempp``) beside the checkout. Honors ``ANKUSDRIVE_REPO_ROOT`` — a read-only
    discovery override tests point at a tmp dir — else the checkout holding this file."""
    return _config.get("ANKUSDRIVE_REPO_ROOT") or \
        os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _standard_bashrc(cfg: dict):
    """Probe standard OpenFOAM install prefixes for an ``etc/bashrc`` (the unwired
    evidence). ``ANKUSDRIVE_OPENFOAM_DIRS`` (a pathsep-joined list of install prefixes;
    a read-only discovery override tests point at a tmp dir) is searched first, each
    prefix for ``<prefix>/etc/bashrc``; then the entry's standard-location globs.
    Returns the bashrc path or None. Side-effect-free."""
    roots = _config.get("ANKUSDRIVE_OPENFOAM_DIRS")
    if roots:
        for root in roots.split(os.pathsep):     # POSIX prefixes carry no ';'
            root = wsl_posix(root)
            cand = (root.rstrip("/") + "/etc/bashrc" if root.startswith("/")
                    else os.path.join(root, "etc", "bashrc"))
            if _posix_isfile(cand):
                return cand
    for pat in cfg["globs"]:
        hits = _posix_glob((pat,))
        if hits:
            return hits[-1]
    return None


def _unwired_found(name: str, spec: dict):
    """When a solver fails to resolve, cheaply probe well-known artifact locations for
    evidence it is *installed but not wired into this shell*. READ-ONLY — never sources
    a bashrc, never sets an env var (discovery stays side-effect-free). Returns
    ``(found_at, wire_hint)`` when such evidence exists, else None."""
    # The image says it left this one out (#422) — true for every container-routed
    # solver, including the OpenFOAM-backed set, whose own unwired probes would
    # otherwise answer with a host bashrc or a host FSI build instead.
    if _container_routed(spec) and (reason := container_excludes(name)):
        cname, key = container_name(), manifest_key(name)
        return (f"container {cname!r} (running)",
                f"this image does not include {key} ({reason}). Rebuild with it: "
                f"`bash tools/build_solver_image.sh --solvers \"<yours> {key}\"`, "
                f"or use the full {_SOLVER_IMAGE}. See docs/CONTAINER_SUBSTRATE.md")
    if name == "precice" and _container_routed(spec) and container_state() == "running":
        # #460: the FSI stack is not probed — it resolves only from the exported
        # in-container paths — so what is wrong is one of those overrides (named, with
        # the image's own path) or that none is exported. Never the host's build.
        eng, cname = container_cli(), container_name()
        if hint := _fsi_override_hint():
            return f"container {cname!r} (running)", hint
        return (f"container {cname!r} (running)",
                f"the solver container {cname!r} is running but the FSI stack is not "
                f"wired into this shell — export ANKUSDRIVE_CCX_PRECICE, "
                f"ANKUSDRIVE_PRECICE_LIB, ANKUSDRIVE_OPENFOAM_ADAPTER_LIB and "
                f"ANKUSDRIVE_FSI_OPENFOAM_BASHRC as the image publishes them: "
                f"`{eng} exec {cname} env | grep ANKUSDRIVE_`. "
                f"See docs/CONTAINER_SUBSTRATE.md")
    # precice arrives here only with the container stopped or absent (running is
    # answered above), where the container's state is the whole hint
    if (spec.get("container") or name == "precice") and _container_routed(spec):
        # #419: under `container` a host venv or binary is irrelevant; what is missing
        # is the container, its running state, or the solver inside that image
        eng, cname = container_cli(), container_name()
        state = container_state(cname)
        if state == "absent":
            found_at = ("container substrate" if container_available()
                        else f"container substrate {_no_engine_note()}")
            hint = (f"no solver container {cname!r} — create it from the prebuilt solver "
                    f"image, with the host scratch mounted at the same path: "
                    f"{container_run_command()}. See docs/CONTAINER_SUBSTRATE.md")
        elif state == "stopped":
            found_at = f"container {cname!r} (stopped)"
            hint = (f"the solver container {cname!r} exists but is not running — "
                    f"`{eng} start {cname}`. See docs/CONTAINER_SUBSTRATE.md")
        else:
            found_at = f"container {cname!r} (running)"
            env = (spec.get("interpreter", {}).get("env")
                   or f"ANKUSDRIVE_{name.upper()}_PATH")
            reason = container_excludes(name)
            interp = spec.get("interpreter")
            override = _config.get(env) if interp else None
            if not interp and (set_ := _override_vars(name, spec)):
                env, override = set_[0]          # the variable that won by precedence
            if reason:
                # the image SAYS it left this one out (#422) — no point hunting paths
                key = manifest_key(name)
                hint = (f"this image does not include {key} ({reason}). Rebuild with it: "
                        f"`bash tools/build_solver_image.sh --solvers \"<yours> {key}\"`, "
                        f"or use the full {_SOLVER_IMAGE}. "
                        f"See docs/CONTAINER_SUBSTRATE.md")
            elif override:
                # #443: an override the container cannot use is reported, not stepped
                # over — say which one, why, and whether the image would have its own
                where = f"container {cname!r}"
                if not override.startswith("/"):
                    why = f"is not an absolute path, so it names nothing inside {where}"
                elif not container_file_exists(override):
                    # a HOST path is the config.toml trap (#422): absolute, so it looks
                    # like an in-container path
                    why = (f"does not exist inside {where} — that looks like a path from "
                           f"a HOST install or an older image")
                else:
                    why = (f"exists inside {where} but does not import "
                           f"{', '.join(interp['requires'])}" if interp
                           else f"is not runnable inside {where}")
                own = (interp.get("container_python") if interp
                       else _container_binary(spec))
                fix = (f"Clear it and the image's own {own} is used"
                       if own and own != override
                       else f"Clear it, or set it to what the image publishes: "
                            f"`{eng} exec {cname} env | grep ANKUSDRIVE_`")
                hint = (f"{env}={override} {why}. An override that is set is used, "
                        f"never stepped over. {fix}. See docs/CONTAINER_SUBSTRATE.md")
            else:
                hint = (f"the solver container {cname!r} is running but {name} did not "
                        f"resolve inside it — the image may not include it (the full "
                        f"{_SOLVER_IMAGE} does), or it lives elsewhere: set {env} to its "
                        f"IN-CONTAINER path. See docs/CONTAINER_SUBSTRATE.md")
        return found_at, hint
    cfg = spec.get("unwired")
    if not cfg:
        return None
    probe = cfg["probe"]
    if probe == "venv":
        # reached only when solver_python() found no interpreter that imports the
        # solver: a dedicated venv beside the repo (or one level up) is then evidence
        # it was installed but is not usable from here yet
        for base in (_repo_root(), os.path.dirname(_repo_root())):
            venv = os.path.join(base, cfg["venv"])
            for rel in ("bin/python3", "bin/python", "Scripts/python.exe"):
                if os.path.isfile(os.path.join(venv, *rel.split("/"))):
                    return venv, cfg["hint"].format(found=venv)
    elif probe == "bashrc":
        # container substrate (#361): a host bashrc is irrelevant — it is not what
        # `<engine> exec` sources — so the container's state decides the hint, the
        # same three-way read as the Multipass branch below.
        if cfg.get("container") and substrate() == "container":
            eng, name = container_cli(), container_name()
            state = container_state(name)
            if state == "absent" and not container_available():
                found_at = f"container substrate {_no_engine_note()}"
            elif state == "absent":
                found_at = "container substrate"
            else:
                found_at = f"container {name!r} ({state})"
            tmpl = cfg.get(f"container_{state}") or cfg["container"]
            return found_at, tmpl.format(engine=eng, name=name,
                                         run=container_run_command())
        found = _standard_bashrc(cfg)
        if found:
            # a POSIX hit on Windows came through the \\wsl$ mirror — the wire-up
            # hint must say the solver runs in-distro (issue #193). The Linux hint
            # string stays byte-identical (pinned by test_solve_degradation).
            wsl_hit = platform.system() == "Windows" and found.startswith("/")
            tmpl = cfg.get("hint_wsl") if wsl_hit else None
            return found, (tmpl or cfg["hint"]).format(found=found,
                                                       distro=wsl_distro())
        # macOS: no host-visible bashrc — OpenFOAM lives in the Multipass VM (#193).
        # `multipass` on PATH is the read-only signal the substrate is present (the
        # solver inside the VM can't be confirmed without executing it). WHICH hint
        # is right depends on the VM, so read its state (issue #237): telling someone
        # whose VM is provisioned and running to go provision one is the single most
        # common way this hint used to be wrong.
        if cfg.get("darwin_multipass") and multipass_available():
            inst = foam_instance()
            state = multipass_vm_state(inst)
            tmpl = cfg.get(f"darwin_multipass_{state}") or cfg["darwin_multipass"]
            found_at = ("multipass" if state == "absent"
                        else f"multipass VM {inst!r} ({state})")
            return found_at, tmpl.format(inst=inst)
    elif probe == "fsi_adapter":
        found = openfoam_adapter_lib_dir() or precice_lib_dir()
        if found:
            return found, cfg["hint"].format(found=found)
    return None


# --- dedicated-interpreter solvers (issue #351) ----------------------------------
# openEMS (GPL), KrakenOS (GPL) and Bempp (meshio clash) never run in this process:
# the worker launches their runner under a DEDICATED interpreter. "Available" for
# them therefore means "some interpreter the worker would launch can import the
# modules" — asked of THAT interpreter, not of this one. discovery (find_solver ->
# capabilities / doctor) and the worker's solves share this one resolver, so the two
# can never again disagree about whether a family runs.

_INTERP_TTL_S = 10.0
_interp_cache: dict = {}            # (exe, requires) -> (monotonic_deadline, bool)


def _interpreter_imports_exec(exe: str, modules, timeout_s: float) -> bool:
    """Run ``exe`` on a find_spec probe for every module in ``modules``; True when all
    resolve. find_spec never imports, so the GPL copyleft boundary holds. Any failure
    (not executable, hung, nonzero exit) is False."""
    import subprocess
    probe = ("import importlib.util,sys;"
             f"sys.exit(0 if all(importlib.util.find_spec(m) for m in {tuple(modules)!r}) "
             "else 1)")
    try:
        r = subprocess.run([exe, "-c", probe], capture_output=True, timeout=timeout_s,
                           stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return False
    return r.returncode == 0


def _interpreter_imports(exe: str, modules) -> bool:
    """Cached :func:`_interpreter_imports_exec`. THE INJECTABLE SEAM: tests fake which
    interpreters carry a solver by replacing this function. The short cache covers one
    capabilities() sweep plus the doctor's follow-up lookups."""
    import time as _time
    key = (exe, tuple(modules))
    now = _time.monotonic()
    hit = _interp_cache.get(key)
    if hit and hit[0] > now:
        return hit[1]
    ok = _interpreter_imports_exec(exe, modules, 30.0)
    _interp_cache[key] = (now + _INTERP_TTL_S, ok)
    return ok


def _module_origin(module: str):
    """This interpreter's find_spec origin for ``module`` (a file path), or None."""
    try:
        spec = importlib.util.find_spec(module)
    except (ImportError, ValueError):
        return None
    return spec.origin if spec and spec.origin else None


def _venv_pythons(venv: str) -> list:
    return [os.path.join(venv, "bin", "python3"), os.path.join(venv, "bin", "python"),
            os.path.join(venv, "Scripts", "python.exe")]


def host_python() -> str | None:
    """The interpreter AnkusDrive's MCP server or CLI runs under, as seen from the FreeCAD
    worker; None in the host itself, or in a worker started without a host.

    It is where ``pip install 'ankusdrive[mbd]'`` puts a solver wheel. FreeCAD's bundled
    Python often has another minor version (3.11 in FreeCAD 1.1), and a compiled wheel
    only loads in the version it was built for, so the worker cannot import it: every
    wheel family then said "not installed" while ``doctor``, asking in the host, said
    "ready". The worker runs those solvers in this interpreter instead (:func:`run_wheel`)."""
    exe = os.environ.get("ANKUSDRIVE_HOST_PYTHON", "").strip()
    if not exe or not os.path.isfile(exe) or os.path.abspath(exe) == os.path.abspath(sys.executable):
        return None
    return exe


def run_wheel(target: str, kwargs: dict, timeout_s: float = 1800.0, exe: str | None = None):
    """Call ``ankusdrive_analysis.<module>:<function>`` with JSON ``kwargs`` in the host's
    interpreter and return its JSON result; in this process when there is no host. ``exe``
    names another interpreter, for a wheel that must never load in this process.
    A ValueError there is raised as a ValueError here, anything else as RuntimeError."""
    import json
    import subprocess

    from ankusdrive import wheel_runner
    exe = exe or host_python()
    if exe is None:
        return wheel_runner.call(target, kwargs)
    # the runner finds ankusdrive_analysis where this process did; PYTHONPATH/PYTHONHOME
    # belong to FreeCAD's Python and would break another version's standard library
    import ankusdrive_analysis
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "PYTHONHOME", "LD_LIBRARY_PATH")}
    if target.startswith("mbd_exudyn"):                 # many small matrices: threads only wait for each other there
        for k in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS"):
            env.setdefault(k, "1")
    parent = os.path.dirname(os.path.dirname(os.path.abspath(ankusdrive_analysis.__file__)))
    try:
        proc = subprocess.run([exe, os.path.abspath(wheel_runner.__file__)],
                              input=json.dumps({"target": target, "kwargs": kwargs, "path": parent}),
                              capture_output=True, text=True, timeout=timeout_s, env=env)
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"{target} did not finish within {timeout_s:.0f} s") from None
    _, _, rest = proc.stdout.rpartition(wheel_runner.HEAD)
    body, mark, _ = rest.partition(wheel_runner.TAIL)
    if not mark:
        raise RuntimeError(f"{target} stopped without a result (exit {proc.returncode}): {proc.stderr[-600:]}")
    out = json.loads(body)
    if "error" in out:
        raise (ValueError if out["type"] == "ValueError" else RuntimeError)(out["error"])
    return out["result"]


def _interpreter_candidates(spec: dict) -> list:
    """Ordered interpreters to probe for a dedicated-interpreter solver: the
    ``*_PYTHON`` override (env -> config.toml) -> the host's interpreter (from the
    worker) -> the venv that owns the module here (ascending from find_spec's origin) ->
    the dedicated ``.venv-<x>`` beside the repo or one level up. No existence check (the
    caller filters)."""
    cfg = spec["interpreter"]
    out = []
    if env := _config.get(cfg["env"]):
        out.append(env)
    if host := host_python():
        out.append(host)
    if origin := _module_origin(cfg["requires"][0]):
        d = os.path.dirname(origin)
        for _ in range(5):                               # ascend toward the venv root
            d = os.path.dirname(d)
            out += _venv_pythons(d)
    for base in (_repo_root(), os.path.dirname(_repo_root())):
        out += _venv_pythons(os.path.join(base, cfg["venv"]))
    return out


def _container_imports(python: str, requires) -> bool:
    """Whether in-container interpreter ``python`` imports every module in
    ``requires`` — asked IN the running container, via find_spec (no import runs)."""
    probe = ("import importlib.util,sys;"
             f"sys.exit(0 if all(importlib.util.find_spec(m) for m in {tuple(requires)!r}) "
             "else 1)")
    r = _container_probe(container_engine(), container_name(), (python, "-c", probe))
    return bool(r) and r[0] == 0


def _interpreter_python(name: str, spec: dict):
    """The interpreter that runs dedicated-interpreter solver ``name``, or None.

    Each candidate from :func:`_interpreter_candidates`, then ``sys.executable``, is
    probed IN that interpreter. This process's executable is probed in a child too,
    never answered in-process: under the worker it is ``freecadcmd``, which a module
    importable in-process does not make a Python the runner can be launched with."""
    requires = spec["interpreter"]["requires"]
    if spec.get("container") and _container_routed(spec):
        # #419: only an in-container interpreter counts, and it is asked IN the
        # container — the override first, then the image's dedicated venv
        if container_state() != "running":
            return None
        if container_excludes(name):         # the image says it left this one out
            return None
        # An override is the only candidate when set (#443): one the container cannot
        # run is reported by _unwired_found, never silently replaced by the image's
        # own venv — the same rule as a binary override in _vm_binary_path.
        cfg = spec["interpreter"]
        c = _config.get(cfg["env"]) or cfg.get("container_python")
        if not c or not c.startswith("/"):
            return None
        return c if _container_imports(c, requires) else None
    seen = set()
    for c in [*_interpreter_candidates(spec), sys.executable]:
        if not c or c in seen or not os.path.isfile(c):
            continue
        seen.add(c)
        if _interpreter_imports(c, requires):
            return c
    return None


def solver_python(name: str):
    """Public resolver for a dedicated-interpreter solver (openems / bempp / kraken):
    the Python executable whose environment imports its modules, or None. The worker's
    solves and :func:`find_solver` both go through here. Raises ValueError for an
    unknown solver or one that does not run under a dedicated interpreter."""
    spec = _spec(name)
    if "interpreter" not in spec:
        raise ValueError(f"solver {name!r} does not run under a dedicated interpreter")
    return _interpreter_python(name, spec)


# --- discovery -----------------------------------------------------------------

def known_solvers() -> list:
    """Sorted names of every solver in the registry."""
    return sorted(_SOLVERS)


def _spec(name: str) -> dict:
    spec = _SOLVERS.get(name)
    if spec is None:
        raise ValueError(
            f"unknown solver {name!r}; known solvers: {known_solvers()}"
        )
    return spec


def find_solver(name: str) -> dict:
    """Side-effect-free probe of a single solver. Returns
    ``{name, kind, family, extra, available, status}`` plus, when available (status
    ``ok``), ``path`` (a binary) or ``module`` (a resolved wheel module) — both for a
    dedicated-interpreter solver, whose ``path`` is that interpreter. When it does
    not resolve, ``install_hint`` is always present and ``status`` is one of:

      * ``unwired`` — not resolvable in *this* shell, but a well-known artifact proves
        it is installed (an env-scoped discovery whose env is unset); carries
        ``found_at`` + ``wire_hint`` (the exact ``set ANKUSDRIVE_…`` fix).
      * ``absent`` — no evidence it is installed anywhere; ``install_hint`` is the
        install path.

    A solver AnkusDrive cannot build a case for additionally carries
    ``prepared_case_only`` (issue #237) — the reason string, always present when the
    registry declares it, resolved or not. It still runs (``require_solver`` is
    unaffected: a hand-prepared ``case_dir`` is a legitimate way to use it), but it
    cannot satisfy its family on its own — see :func:`capabilities`.

    Raises ValueError for an unknown name."""
    spec = _spec(name)
    info = {
        "name": name,
        "kind": spec["kind"],
        "family": spec["family"],
        "extra": spec["extra"],
        "available": False,
    }
    if spec.get("prepared_case_only"):
        info["prepared_case_only"] = spec["prepared_case_only"]
    if "interpreter" in spec:
        # runs out-of-process under a dedicated interpreter (issue #351): ask the
        # interpreter the worker will launch, not this one
        exe = _interpreter_python(name, spec)
        if exe is not None:
            info["available"] = True
            info["module"] = spec["interpreter"]["requires"][0]
            info["path"] = exe
            if spec.get("container") and _container_routed(spec):
                info["via"] = "container"          # launched by solver_argv (#419)
    elif spec["kind"] == "wheel":
        # In the worker, ask the host's interpreter, which is where run_wheel runs it.
        # Finding the module on this path proves nothing: a wheel install shares its
        # site-packages with the worker, whose Python may not load what is in there.
        host = host_python()
        resolved = next((m for m in spec["modules"]
                         if (_interpreter_imports(host, (m,)) if host else _module_available(m))), None)
        if resolved is not None:
            info["available"] = True
            info["module"] = resolved
            if host:
                info["path"], info["via"] = host, "host_python"
    else:                                            # binary
        # a substrate solver under `container` resolves ONLY from the in-container
        # override: a host install is not what `<engine> exec` runs (#361)
        host_ok = not _container_routed(spec)
        path = _binary_path(name, spec) if host_ok else None
        if path is not None:
            info["available"] = True
            info["path"] = path
            if platform.system() == "Windows" and path.startswith("/"):
                # resolved inside the WSL distro — the runner must launch it via
                # `wsl -e bash` (bash_argv), never a native subprocess (issue #193)
                info["via"] = "wsl"
        elif (vm_path := _vm_binary_path(name, spec)) is not None:
            # nothing on the host, but an explicit override names the binary inside
            # the Multipass VM or container — launched via `multipass exec` / `<engine>
            # exec` (bash_argv). Tagged from the resolution branch, not the path shape:
            # a plain macOS host path is absolute POSIX too (issues #193, #361).
            info["available"] = True
            info["path"] = vm_path
            # which opaque substrate answered — from the branch that is reachable, not
            # from substrate(): the two agree in production, and #349's guard fakes
            # multipass_available() on hosts whose default substrate is not multipass
            info["via"] = "container" if container_available() else "multipass"
    if info["available"] and name == "precice" and fsi_override_problems():
        # #460: ccx_preCICE alone is not the stack. A library/bashrc override the
        # container rejects makes the solve fail just the same, so the family is not
        # ready — _unwired_found names the variable instead of `doctor` saying ready.
        info["available"] = False
        info.pop("path", None)
        info.pop("via", None)
    if info["available"]:
        info["status"] = "ok"
        return info
    # not resolvable here — installed-but-unwired, or truly absent?
    unwired = _unwired_found(name, spec)
    if unwired:
        found_at, wire_hint = unwired
        info["status"] = "unwired"
        info["found_at"] = found_at
        info["wire_hint"] = wire_hint
    else:
        info["status"] = "absent"
    info["install_hint"] = install_hint(name)
    return info


def install_hint(name: str) -> str:
    """``name``'s install hint, written for how THIS AnkusDrive was installed (#347).

    The registry strings are the plain-venv form (``pip install 'ankusdrive[X]'``);
    under pipx / uv tool / uvx / the Claude Desktop extension that command installs
    into a different Python and changes nothing, so it is rewritten here — the one
    place every ``install_hint`` and ``require_solver`` ``install`` field comes from.
    Raises ValueError for an unknown name."""
    return _install_kind.adapt(_spec(name)["install_hint"])


def is_available(name: str) -> bool:
    """True if ``name`` resolves to an installed solver right now."""
    return find_solver(name)["available"]


def require_solver(name: str) -> dict:
    """The graceful-degradation gate every P2 family calls before solving.

    Returns ``{ok: True, name, kind, family, path|module}`` when the solver
    resolves, else the structured miss dict
    ``{ok: False, solver: name, status, reason, install: <hint>}`` — which a family's
    ``*_submit`` returns verbatim, so a missing solver is a clean result, never an
    exception. ``status`` distinguishes ``absent`` (not installed; ``install`` is the
    install path) from ``unwired`` (installed but env-scoped and unset in this shell;
    ``install`` is the ``set ANKUSDRIVE_…`` fix and ``found_at`` names the evidence).
    Raises ValueError only for an unknown solver name (a wiring bug, not a missing
    install)."""
    info = find_solver(name)
    if info["available"]:
        out = {"ok": True, "name": name, "kind": info["kind"],
               "family": info["family"]}
        if "path" in info:
            out["path"] = info["path"]
        if "module" in info:
            out["module"] = info["module"]
        if "via" in info:
            out["via"] = info["via"]
        return out
    if info["status"] == "unwired":
        return {
            "ok": False,
            "solver": name,
            "status": "unwired",
            "reason": "solver installed but env not wired in this shell",
            "install": info["wire_hint"],
            "found_at": info["found_at"],
        }
    return {
        "ok": False,
        "solver": name,
        "status": "absent",
        "reason": "solver not installed",
        "install": info["install_hint"],
    }


def openfoam_bashrc() -> str | None:
    """Locate the OpenFOAM environment file to ``source`` before running its apps.

    OpenFOAM binaries need WM_PROJECT_DIR / FOAM_ETC exported or they abort with
    "Could not find mandatory etc entry 'controlDict'" — so a bare ``subprocess.run``
    of blockMesh/simpleFoam fails. Resolution order, side-effect-free:
    ``ANKUSDRIVE_OPENFOAM_BASHRC`` env -> ``$WM_PROJECT_DIR/etc/bashrc`` -> the source-
    build layout next to the resolved binary (``<foamdir>/platforms/.../bin`` ->
    ``<foamdir>/etc/bashrc``) -> common install dirs (incl. the apt
    ``/usr/share/openfoam`` layout). Returns the path, or None when none resolves."""
    env = _config.get("ANKUSDRIVE_OPENFOAM_BASHRC")
    if env:
        # normalized + checked per substrate: \\wsl$ -> POSIX through the mirror on
        # Windows, host stat on Linux, trusted as an in-VM path on macOS (#193)
        if r := _substrate_override(env, is_dir=False):
            return r
    if not _host_discovery_applies():      # container: only the in-container override counts (#361)
        return None
    wm = os.environ.get("WM_PROJECT_DIR")
    if wm:
        cand = os.path.join(wm, "etc", "bashrc")
        if os.path.isfile(cand):
            return cand
    binpath = find_solver("openfoam").get("path")
    if binpath:
        # source builds: <foamdir>/platforms/<arch>/bin/<app> -> <foamdir>/etc/bashrc
        if binpath.startswith("/") and platform.system() == "Windows":
            # in-distro (WSL) resolution — keep it POSIX (realpath would mangle it)
            if "/platforms/" in binpath:
                cand = binpath.split("/platforms/")[0] + "/etc/bashrc"
                if _posix_isfile(cand):
                    return cand
        else:
            marker = os.sep + "platforms" + os.sep
            real = os.path.realpath(binpath)
            if marker in real:
                cand = os.path.join(real.split(marker)[0], "etc", "bashrc")
                if os.path.isfile(cand):
                    return cand
    for pat in ("/usr/share/openfoam/etc/bashrc",
                "/usr/lib/openfoam/openfoam*/etc/bashrc",
                "/opt/openfoam*/etc/bashrc", "/opt/OpenFOAM*/etc/bashrc"):
        hits = _posix_glob((pat,))
        if hits:
            return hits[-1]
    return None


# --- FSI (preCICE OpenFOAM<->CalculiX) stack resolvers -------------------------
# Side-effect-free path resolution for the three pieces the partitioned solve
# needs at run time. Each honours a ANKUSDRIVE_* env override first (the documented
# install path), then a small set of build-default locations, mirroring the
# openfoam_bashrc() resolution style. The FSI handler/runner consumes these.

def ccx_precice_bin() -> str | None:
    """The preCICE-enabled CalculiX solver (``ccx_preCICE``) — the solid
    participant. ANKUSDRIVE_CCX_PRECICE / ANKUSDRIVE_PRECICE_PATH env -> the registry
    binary resolution (~/calculix-adapter/bin etc.). Returns the path or None."""
    if env := _config.get("ANKUSDRIVE_CCX_PRECICE"):
        if r := _substrate_override(env, is_dir=False):
            return r
        if not _host_discovery_applies():  # container: rejected is reported, not stepped over (#460)
            return None
    # the binary alone — find_solver("precice") also judges the rest of the stack
    spec = _SOLVERS["precice"]
    return ((None if _container_routed(spec) else _binary_path("precice", spec))
            or _vm_binary_path("precice", spec))


def precice_lib_dir() -> str | None:
    """Directory holding ``libprecice.so`` (the serial, MPI-off build that the
    adapters link). ANKUSDRIVE_PRECICE_LIB env -> the conda-forge env lib ->
    the documented source-build prefix. Returns the dir or None."""
    if env := _config.get("ANKUSDRIVE_PRECICE_LIB"):
        if r := _substrate_override(env, is_dir=True):
            return r
    if not _host_discovery_applies():      # container: only the in-container override counts (#361)
        return None
    for base in ("~/precice-serial/lib",
                 "~/miniforge3/envs/precice/lib",
                 "~/miniconda3/envs/precice/lib",
                 "/usr/local/lib", "/usr/lib/x86_64-linux-gnu"):
        hits = _posix_glob((base + "/libprecice.so*",))
        if hits:
            return os.path.dirname(hits[0])  # ntpath.dirname handles '/' fine
    return None


def openfoam_adapter_lib_dir() -> str | None:
    """Directory holding ``libpreciceAdapterFunctionObject.so`` (the OpenFOAM
    function-object adapter the fluid participant loads). ANKUSDRIVE_OPENFOAM_ADAPTER_LIB
    env -> the wmake user-lib build prefix. Returns the dir or None."""
    if env := _config.get("ANKUSDRIVE_OPENFOAM_ADAPTER_LIB"):
        if r := _substrate_override(env, is_dir=True):
            return r
    if not _host_discovery_applies():      # container: only the in-container override counts (#361)
        return None
    hits = _posix_glob(
        ("~/OpenFOAM/*/platforms/*/lib/libpreciceAdapterFunctionObject.so",))
    if hits:
        return os.path.dirname(hits[0])      # ntpath.dirname handles '/' fine
    return None


def fsi_openfoam_bashrc() -> str | None:
    """The OpenFOAM env file the FSI *fluid* (``pimpleFoam`` + the preCICE
    function-object adapter) must source — which MUST match the OpenFOAM version
    the adapter (``openfoam_adapter_lib_dir``) was built against.

    This is deliberately distinct from the general ``openfoam_bashrc()``: a
    function-object library is version/ABI-specific, so a ``pimpleFoam`` from a
    *different* OpenFOAM than the adapter aborts at startup with
    ``functionObject::New ... FOAM exiting`` (the adapter isn't in its registry).
    The fluid then never connects and the Solid hangs at the preCICE handshake
    until the deadline. On a box with several OpenFOAM installs (e.g. an apt
    upgrade past the version the adapter was wmade against) the general resolver
    picks the newest, which is exactly the mismatch that bites.

    Resolution: ``ANKUSDRIVE_FSI_OPENFOAM_BASHRC`` env -> the install whose version
    matches the adapter lib path (``~/OpenFOAM/<user>-v2512/...`` -> the
    ``…openfoam2512…`` / ``…-v2512…`` bashrc) -> the general ``openfoam_bashrc()``."""
    if env := _config.get("ANKUSDRIVE_FSI_OPENFOAM_BASHRC"):
        if r := _substrate_override(env, is_dir=False):
            return r
        if not _host_discovery_applies():  # container: rejected is reported, not stepped over (#460)
            return None
    if not _host_discovery_applies():      # container: no host globs, override only (#361)
        return openfoam_bashrc()
    ofa = openfoam_adapter_lib_dir()
    if ofa:
        import re as _re
        m = _re.search(r"v?(\d{4})", os.path.basename(os.path.dirname(
            os.path.dirname(os.path.dirname(ofa)))) or ofa)
        # fall back to scanning the whole adapter path for a 4-digit version token
        if not m:
            m = _re.search(r"v?(\d{4})", ofa)
        if m:
            ver = m.group(1)
            for cand in (f"/usr/lib/openfoam/openfoam{ver}/etc/bashrc",
                         f"~/OpenFOAM/OpenFOAM-v{ver}/etc/bashrc",
                         f"/opt/openfoam{ver}/etc/bashrc",
                         f"/opt/OpenFOAM-v{ver}/etc/bashrc",
                         f"/usr/share/openfoam{ver}/etc/bashrc"):
                hits = _posix_glob((cand,))
                if hits:
                    return hits[-1]
    return openfoam_bashrc()


# --- FSI overrides under the container substrate (#460) ---------------------------
# The FSI stack is not a probed solver: under `container` it resolves ONLY from these
# exported in-container paths, so a stale one (a host build's, an older image's) is
# the whole failure. The #443 rule applies: such an override is reported — naming the
# variable and the path the image publishes for it — never silently stepped over.
# (variable, is_dir, the variable the image publishes the equivalent path under)
_FSI_OVERRIDES = (
    ("ANKUSDRIVE_CCX_PRECICE", False, "ANKUSDRIVE_CCX_PRECICE"),
    ("ANKUSDRIVE_PRECICE_PATH", False, "ANKUSDRIVE_CCX_PRECICE"),
    ("ANKUSDRIVE_PRECICE_LIB", True, "ANKUSDRIVE_PRECICE_LIB"),
    ("ANKUSDRIVE_OPENFOAM_ADAPTER_LIB", True, "ANKUSDRIVE_OPENFOAM_ADAPTER_LIB"),
    ("ANKUSDRIVE_FSI_OPENFOAM_BASHRC", False, "ANKUSDRIVE_FSI_OPENFOAM_BASHRC"),
)


def container_published(var: str):
    """The value the running container's image publishes for ``var`` in its own
    environment (``<engine> exec <name> printenv <var>``) — only an absolute path,
    else None. A read-only, cached probe; the value is DATA, reported, never run."""
    if container_state() != "running":
        return None
    r = _container_probe(container_engine(), container_name(), ("printenv", var))
    if not r or r[0] != 0:
        return None
    value = (r[1] or "").strip()
    return value if value.startswith("/") and "\n" not in value else None


def fsi_override_problems() -> list:
    """The FSI overrides the RUNNING solver container rejects, as
    ``[{var, value, why, image_path}]`` — ``image_path`` is what the image publishes
    for that variable (None when it publishes nothing). Empty off the container
    substrate, with the container stopped/absent (nothing to ask; the override is
    trusted), and when the image's manifest says it lacks the stack: that is a
    different report (#422), not a bad override."""
    try:
        if substrate() != "container" or container_state() != "running":
            return []
    except ValueError:
        return []
    if container_excludes("precice"):
        return []
    rows = list(_FSI_OVERRIDES)
    if not _config.get("ANKUSDRIVE_FSI_OPENFOAM_BASHRC"):
        # what the FSI fluid sources instead (fsi_openfoam_bashrc)
        rows.append(("ANKUSDRIVE_OPENFOAM_BASHRC", False, "ANKUSDRIVE_OPENFOAM_BASHRC"))
    cname, out = container_name(), []
    for var, is_dir, published in rows:
        value = _config.get(var)
        if not value or _substrate_override(value, is_dir=is_dir):
            continue
        if not wsl_posix(value).startswith("/"):
            why = f"is not an absolute path, so it names nothing inside container {cname!r}"
        else:
            why = (f"does not exist inside container {cname!r} — that looks like a path "
                   f"from a HOST install or an older image")
        out.append({"var": var, "value": value, "why": why,
                    "image_path": container_published(published)})
    return out


def _fsi_override_hint(problems=None):
    """One hint naming every rejected FSI override (#460) and, for each, the path the
    image publishes — or None when there is nothing to report. Unlike a probed solver,
    clearing the variable does NOT fall back to the image's copy (the FSI stack is
    never probed), so the fix is to set it to that path."""
    problems = fsi_override_problems() if problems is None else problems
    if not problems:
        return None
    eng, cname = container_cli(), container_name()
    parts = []
    for p in problems:
        own = (f"the image's own is {p['image_path']} — set {p['var']}={p['image_path']}"
               if p["image_path"] and p["image_path"] != p["value"] else
               f"the image publishes no {p['var']}, so it may not carry the FSI stack "
               f"(the full {_SOLVER_IMAGE} does)")
        parts.append(f"{p['var']}={p['value']} {p['why']}; {own}")
    return ("; ".join(parts) + ". An override that is set is used, never stepped over "
            f"(`{eng} exec {cname} env | grep ANKUSDRIVE_` lists what the image "
            "publishes). See docs/CONTAINER_SUBSTRATE.md")


def fsi_stack_status() -> dict:
    """Resolve the full FSI stack side-effect-free for the capabilities/degradation
    report: ``{ok, ccx_precice, precice_lib, openfoam_adapter_lib, openfoam_bashrc,
    missing, overrides, hint}``. ``ok`` is true only when all four resolve.
    ``openfoam_bashrc`` is the *FSI-matched* one (``fsi_openfoam_bashrc``), i.e. the
    version the adapter was built against — what ``run_coupled_fsi`` actually sources.

    Under the container substrate (#460) ``overrides`` lists each exported path the
    running container rejects (:func:`fsi_override_problems`), and ``hint`` says what
    to do — naming the variable and the image's own path, or, when the image's
    manifest says it was built without the stack, that. Otherwise ``[]`` / None."""
    ccx = ccx_precice_bin()
    lib = precice_lib_dir()
    ofa = openfoam_adapter_lib_dir()
    of = fsi_openfoam_bashrc()
    missing = [n for n, v in (("ccx_preCICE", ccx), ("libprecice", lib),
                              ("openfoam-adapter", ofa),
                              ("openfoam-bashrc", of)) if not v]
    overrides = fsi_override_problems()
    hint = _fsi_override_hint(overrides)
    if missing and not hint and _container_routed(_SOLVERS["precice"]) \
            and (reason := container_excludes("precice")):
        hint = (f"this image does not include fsi ({reason}). Rebuild with it: "
                f"`bash tools/build_solver_image.sh --solvers \"<yours> fsi\"`, or "
                f"use the full {_SOLVER_IMAGE}. See docs/CONTAINER_SUBSTRATE.md")
    return {
        "ok": not missing,
        "ccx_precice": ccx,
        "precice_lib": lib,
        "openfoam_adapter_lib": ofa,
        "openfoam_bashrc": of,
        "missing": missing,
        "overrides": overrides,
        "hint": hint,
    }


def ccx_bin() -> str | None:
    """Locate the plain ``ccx`` (CalculiX) executable for a direct subprocess solve —
    the molding warpage thermo-elastic post-step (#113 Part B) writes its own ``.inp``
    deck and runs ccx itself (the GPL solver stays out-of-process, never imported).

    Distinct from :func:`ccx_precice_bin` (the preCICE-patched ``ccx_preCICE``).
    Resolution is the registry's standard order — ``ANKUSDRIVE_CALCULIX_PATH`` env ->
    PATH (``shutil.which``) -> common install dirs — via the ``calculix`` spec.
    Returns the path or None."""
    return _binary_path("calculix", _SOLVERS["calculix"])


def openinjmoldsim_bin() -> str | None:
    """Locate the ``openInjMoldSim`` executable (the GPL-3.0 injection-molding solver,
    a modified compressibleInterFoam built against OpenFOAM 7 .org).

    This is the higher-fidelity twin the molding-fill family prefers when present;
    when it is absent the family degrades to ``interFoam`` on the existing
    OpenFOAM (.com/ESI) — see ``ankusdrive_analysis/molding_fill.py`` and
    ``tools/build_openinjmoldsim.sh``. Side-effect-free resolution:
    ``ANKUSDRIVE_OPENINJMOLDSIM`` / ``ANKUSDRIVE_OPENINJMOLDSIM_PATH`` env -> PATH
    (``shutil.which``) -> the documented source-build prefix
    (``~/opt/openInjMoldSim/...``). Returns the path, or None when it does not
    resolve (the common case until the OF7-org build lands).

    Substrate-aware (issue #193): the globs probe the WSL distro through \\\\wsl$ on
    Windows, and on macOS — where OF7-org can only be built inside the Multipass VM,
    invisible to the host — the env override is trusted as an in-VM path. Either
    way the returned POSIX path is what ``bash_argv`` runs inside the substrate."""
    for var in ("ANKUSDRIVE_OPENINJMOLDSIM", "ANKUSDRIVE_OPENINJMOLDSIM_PATH"):
        env = _config.get(var)
        if env:
            # \\wsl$ -> POSIX on Windows; in-VM (Multipass) path trusted on macOS,
            # where the OF7-org build is only ever reachable inside the VM (#193)
            if r := _substrate_override(env, is_dir=False):
                return r
    if not _host_discovery_applies():      # container: only the in-container override counts (#361)
        return None
    found = shutil.which("openInjMoldSim")
    if found:
        return found
    for pat in ("~/opt/openInjMoldSim/*/bin/openInjMoldSim",
                "~/OpenFOAM/*/platforms/*/bin/openInjMoldSim",
                "/opt/openInjMoldSim/*/bin/openInjMoldSim"):
        hits = _posix_glob((pat,))
        if hits:
            return hits[-1]
    return None


def openinjmoldsim_bashrc() -> str | None:
    """The OpenFOAM-7 (.org) environment file to source before running
    ``openInjMoldSim`` — distinct from ``openfoam_bashrc()`` (which resolves the
    ESI v19xx/v25xx build). ``ANKUSDRIVE_OPENINJMOLDSIM_BASHRC`` env -> the OF7-org
    source-build / apt layouts. Returns the path or None."""
    env = _config.get("ANKUSDRIVE_OPENINJMOLDSIM_BASHRC")
    if env:
        if r := _substrate_override(env, is_dir=False):   # \\wsl$ / in-VM (#193)
            return r
    if not _host_discovery_applies():      # container: only the in-container override counts (#361)
        return None
    for pat in ("~/OpenFOAM/OpenFOAM-7/etc/bashrc",
                "~/opt/OpenFOAM-7/etc/bashrc",
                "/opt/openfoam7/etc/bashrc",
                "/usr/lib/openfoam/openfoam7/etc/bashrc"):
        hits = _posix_glob((pat,))
        if hits:
            return hits[-1]
    return None


def run_argvs(case_dir: str, argv_list, timeout: float | None = None) -> tuple:
    """Run a sequence of solver argv lists directly in ``case_dir`` — no shell.

    The native counterpart of the worker's bash-based OpenFOAM chain, for solvers
    that need no environment sourcing (SU2 today — issue #203): each ``argv`` is
    passed straight to ``subprocess.run`` with ``cwd=case_dir``, so Windows paths
    survive untouched and neither ``bash`` nor WSL is required. Apps run
    left-to-right, stopping at the first failure. Returns
    ``(returncode, combined_output_tail)`` — the same contract as the worker's
    ``_run_foam``. ``timeout`` seconds cover the whole sequence; past them the running app
    is killed and ``subprocess.TimeoutExpired`` raised."""
    import subprocess
    import time
    out, rc = "", 0
    end = None if timeout is None else time.monotonic() + timeout
    for argv in argv_list:
        proc = subprocess.run([str(a) for a in argv], cwd=case_dir, capture_output=True, text=True,
                              timeout=None if end is None else max(0.0, end - time.monotonic()))
        out += (proc.stdout or "") + (proc.stderr or "")
        rc = proc.returncode
        if rc != 0:
            break
    return rc, out[-2000:]


def sibling_bin(main_bin: str, name: str, solver: str | None = None) -> str:
    """Resolve a companion executable that ships next to ``main_bin`` (ElmerGrid /
    ViewFactors next to ElmerSolver): PATH first, then the sibling path — with the
    ``.exe`` suffix Windows needs (a bare ``os.path.join(dir, name)`` never passes
    ``isfile`` there, which silently skipped the ViewFactors/ElmerGrid legs on an
    otherwise-complete native Windows Elmer install; issue #205). Existence is the
    caller's check — the returned path may not exist.

    With ``solver`` container-routed (#419) the sibling is the in-container path next
    to ``main_bin`` — a host PATH hit is not what `<engine> exec` would run. Check it
    with :func:`container_file_exists`, not ``os.path.isfile``."""
    if solver and routes_through_container(solver):
        return main_bin.rsplit("/", 1)[0] + "/" + name
    found = shutil.which(name)
    if found:
        return found
    cand = os.path.join(os.path.dirname(main_bin), name)
    if os.name == "nt" and not os.path.isfile(cand):
        cand += ".exe"
    return cand


def su2_case_config(case_dir: str) -> str | None:
    """The SU2 ``.cfg`` a prepared ``case_dir`` should be solved with.

    ``SU2_CFD`` takes its config filename as a positional argument (there is no
    default), so the native runner must name one. Preference: the conventional
    names, then a lone ``*.cfg``. Returns ``None`` when the case has no config —
    or several ambiguous ones — and the caller lets SU2 print its own usage
    error."""
    import glob as _glob
    cfgs = sorted(os.path.basename(p)
                  for p in _glob.glob(os.path.join(case_dir, "*.cfg")))
    for name in ("config.cfg", "su2.cfg", "case.cfg"):
        if name in cfgs:
            return name
    return cfgs[0] if len(cfgs) == 1 else None


def capabilities() -> dict:
    """Report which P2 solvers (and which families) are usable *right now* —
    the ``solve_capabilities`` tool's payload, the solver twin of
    ``render_capabilities``. Resolves every solver side-effect-free (no env mutation;
    the only execution is read-only probes — a find_spec in a dedicated interpreter,
    ``multipass info``).

    ``any_available`` is the family gate, and it answers "can AnkusDrive actually
    DRIVE this family here?", not merely "did some binary resolve?" (issue #237). A
    solver the registry marks ``prepared_case_only`` — it resolves, but nothing in
    AnkusDrive can BUILD a case for it, so only a hand-prepared ``case_dir`` reaches it
    — is listed in the family's ``available`` and ``prepared_case_only`` but does NOT
    set ``any_available``. Without that, macOS reported the cfd family available on a
    bare SU2 install, and an agent following ``cfd_pipe_flow``'s ``escalate_to`` hint
    dead-ended: every built-in CFD case mode emits OpenFOAM dictionaries.

    Returns ``{platform, substrate (native|wsl|multipass|container, issue #361),
    available (sorted ready solver names), unwired (sorted
    installed-but-unwired names, issue #177), prepared_case_only (sorted resolved-but-
    undrivable names, issue #237), solvers: {name: {available, status, kind, family,
    extra, and either path/module or install_hint (+found_at/wire_hint when unwired,
    +prepared_case_only when undrivable)}}, families: {family: {solvers, available,
    unwired, prepared_case_only, any_available}}, extras: {extra: [solver names]}}``."""
    solvers = {name: find_solver(name) for name in _SOLVERS}

    families: dict = {}
    for name, info in solvers.items():
        fam = families.setdefault(
            info["family"],
            {"solvers": [], "available": [], "unwired": [],
             "prepared_case_only": [], "any_available": False},
        )
        fam["solvers"].append(name)
        if info["available"]:
            fam["available"].append(name)
            if info.get("prepared_case_only"):
                fam["prepared_case_only"].append(name)
            else:
                fam["any_available"] = True
        elif info.get("status") == "unwired":
            fam["unwired"].append(name)

    extras: dict = {}
    for name, spec in _SOLVERS.items():
        if spec["extra"]:
            extras.setdefault(spec["extra"], []).append(name)

    return {
        "platform": platform.system(),
        # where the OpenFOAM-backed families run: native | wsl | multipass | container
        "substrate": substrate(),
        "available": sorted(n for n, i in solvers.items() if i["available"]),
        "unwired": sorted(
            n for n, i in solvers.items() if i.get("status") == "unwired"),
        "prepared_case_only": sorted(
            n for n, i in solvers.items()
            if i["available"] and i.get("prepared_case_only")),
        "solvers": solvers,
        "families": families,
        "extras": {k: sorted(v) for k, v in extras.items()},
    }
