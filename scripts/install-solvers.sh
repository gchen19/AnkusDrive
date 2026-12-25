#!/usr/bin/env bash
#
# install-solvers.sh — provision the external P2 solvers AnkusDrive's heavy
# simulation families shell out to, and make them discoverable by the agent. The
# solver twin of scripts/install-renderers.sh (see docs/archive/SIMULATION_P2_KICKOFF.md).
#
# WHAT IT DOES
#   Two solver shapes, two install paths:
#     * pip-wheel solvers (MBD: MuJoCo, Exudyn; EM: NGSolve; topology: solidspy/topopt; optics:
#     * pip-wheel solvers (MBD: MuJoCo; topology: solidspy/topopt; optics:
#       rayoptics + optiland for sequential lens design/optimize; fluids: CoolProp
#       for thermophysical f(T,P) props — the DEFAULT source behind the convection/
#       CFD screens, issue #100) — a thin `pip install '.[<extra>]'` into the worker's
#       Python env. Clean, no system package; this script automates it. BSD-3, in-
#       process (like optiland); when absent the screens fall back to constants.
#     * GPL opt-in wheel (optics_gpl: KrakenOS, for non-sequential tracing through STL
#       solids) — GPL-3.0, so it is NOT installed by the default (no-arg) run; request
#       it explicitly (`install-solvers.sh optics_gpl`). AnkusDrive only ever runs it
#       out-of-process via ankusdrive/optics_gpl_runner.py, so its copyleft does not reach
#       AnkusDrive's own code (same arm's-length boundary as the GPL Elmer/OpenFOAM bins).
#     * dedicated-venv wheel (acoustics_bem: bempp-cl, exterior-acoustics BEM) — MIT,
#       NOT a license boundary, but it needs meshio>=4 which clashes with solidspy's
#       meshio==3 in the shared venv. So it installs into a DEDICATED venv (.venv-bempp)
#       and runs out-of-process via ankusdrive/bempp_runner.py. Request it explicitly
#       (`install-solvers.sh acoustics_bem`); never installed in the no-arg run.
#     * GPL opt-in SOURCE BUILD (em_gpl: openEMS FDTD full-wave EM) — GPL-3.0 AND not
#       on PyPI/conda, so it is source-built from the openEMS-Project meta-repo into a
#       DEDICATED venv (.venv-openems) and run ONLY out-of-process via
#       ankusdrive/em_fullwave_gpl_runner.py. Request it explicitly
#       (`install-solvers.sh em_gpl`); never installed in the no-arg run. Same
#       arm's-length copyleft boundary as KrakenOS / the GPL Elmer/OpenFOAM bins.
#     * FSI coupling SOURCE BUILD (fsi: preCICE OpenFOAM<->CalculiX) — LGPL-3.0 core
#       + two C++ adapters, version-sensitive and NOT a pip wheel for this path, so it
#       is source-built (serial libprecice + calculix-adapter ccx_preCICE +
#       openfoam-adapter .so) and the two heavy solvers run ONLY out-of-process via
#       ankusdrive/analysis/fsi_case.py. Request it explicitly (`install-solvers.sh fsi`);
#       capped at -j8 + ccache to spare the co-located CI runner.
#     * system-package solvers (CFD: OpenFOAM/SU2; transient/radiation thermal:
#       Elmer) — large apt/conda installs that vary by distro and need root, so this
#       script PRINTS the documented commands rather than running them. Install them,
#       then ensure their binary is on PATH (or set ANKUSDRIVE_<SOLVER>_PATH).
#
# DISCOVERY (mirrors the renderers)
#   A family resolves its solver via ankusdrive/solvers.py: for a wheel, the module
#   must import in the worker's env; for a binary, ANKUSDRIVE_<SOLVER>_PATH env ->
#   PATH (shutil.which) -> common per-OS install dirs. So the wheel installs MUST
#   target the SAME interpreter that launches `python -m ankusdrive mcp`, and a
#   system binary must be on that env's PATH. Verify with the solve_capabilities
#   MCP tool (or `do_list` below) — absent -> a family degrades to a clean
#   {ok:false, reason, install} dict; present -> the family can solve.
#
# USAGE
#   scripts/install-solvers.sh                  # pip-install permissive wheel extras + print system guidance
#   scripts/install-solvers.sh freecad          # Linux: FreeCAD ITSELF from the official AppImage
#                                               # (Ubuntu 24.04 dropped the package — issue #280);
#                                               # delegates to scripts/install-freecad-appimage.sh
#   scripts/install-solvers.sh mbd              # just the mechanism-dynamics wheel (MuJoCo)
#   scripts/install-solvers.sh em               # cavity modes and magnetostatics on CAD (NGSolve, LGPL-2.1)
#   scripts/install-solvers.sh topology optics  # several extras
#   scripts/install-solvers.sh optics_gpl       # opt-in GPL-3.0 non-sequential engine (KrakenOS)
#   scripts/install-solvers.sh acoustics_bem    # opt-in exterior-acoustics BEM (bempp-cl, dedicated venv)
#   scripts/install-solvers.sh em_gpl           # opt-in GPL-3.0 full-wave FDTD (openEMS, source-built)
#   scripts/install-solvers.sh --optics-gallery # bootstrap: install BOTH optics lanes + render every gallery figure
#   scripts/install-solvers.sh elmer            # Elmer from source (Linux any arch, macOS; #384)
#   scripts/install-solvers.sh thermal          # print Elmer package guidance (no auto-install)
#   scripts/install-solvers.sh cfd              # print OpenFOAM/SU2 install guidance (no auto-install)
#   scripts/install-solvers.sh multipass        # macOS: the OpenFOAM families via a Multipass VM
#                                               # (the twin of install-solvers.ps1's `wsl` target, #193)
#   scripts/install-solvers.sh su2              # macOS: download the official SU2 binary into the
#                                               #   provisioner dir (auto-discovered); Linux: guidance
#   scripts/install-solvers.sh prusaslicer      # macOS: brew cask (auto-discovered); Linux: guidance
#   scripts/install-solvers.sh --list           # show what resolves right now (per solve_capabilities)
#
# macOS (issue #194): the pip-wheel extras install the same way. `su2` and `prusaslicer` are the two
# native binaries with a turnkey path; both land where ankusdrive/solvers.py discovers
# them with NO env vars (~/Library/Application Support/AnkusDrive/solvers and
# /Applications). The apt/source-build recipes (dem_gpl, em_gpl, fsi) and the
# OpenFOAM families are Linux-only — see docs/MACOS.md.
#
# ENV OVERRIDES
#   PY       interpreter whose env gets the wheels (default: ./.venv/bin/python3 if
#            present, else python3 — MUST match the MCP server's interpreter)
#   FORCE=1  pass --force-reinstall to pip
#   SOLVERS_DIR  where macOS portable binaries are extracted
#            (default: ~/Library/Application Support/AnkusDrive/solvers)
#
# Idempotent: pip skips an already-satisfied wheel; re-running is safe. Heavy
# *solves* belong on the provisioned/self-hosted FreeCAD runner — this script only
# provisions + verifies discovery, which is CI-checkable on any box.
set -euo pipefail

cd "$(dirname "$0")/.."
REPO_ROOT="$(pwd)"

# Pick the worker's interpreter: the repo venv if it exists (what tests use), else
# system python3. Override with PY=... to target the exact env the MCP server runs.
if [ -z "${PY:-}" ]; then
  if [ -x "$REPO_ROOT/.venv/bin/python3" ]; then PY="$REPO_ROOT/.venv/bin/python3"; else PY="python3"; fi
fi
FORCE="${FORCE:-0}"
OS="$(uname -s)"
# Root (a container build, #339) has no sudo to call and needs none.
SUDO="sudo"; [ "$(id -u)" = "0" ] && SUDO=""
# macOS provisioner dir — the Darwin analog of the Windows %LOCALAPPDATA%\AnkusDrive\
# solvers layout; ankusdrive/solvers.py globs it, so binaries extracted here resolve
# with NO env vars (the way a minimal-env MCP host launches `ankusdrive mcp`).
SOLVERS_DIR="${SOLVERS_DIR:-$HOME/Library/Application Support/AnkusDrive/solvers}"

# Wheel-installable extras (pyproject [project.optional-dependencies]) -> the pip
# install this script automates. Keep in lockstep with pyproject.toml. WHEEL_EXTRAS
# are permissive-licensed and run by default; GPL_EXTRAS are GPL-3.0 and install ONLY
# when named explicitly (never in the no-arg run).
WHEEL_EXTRAS="mbd mbd_flex em topology optics fluids"
GPL_EXTRAS="optics_gpl"

# --- logging (matches install-renderers.sh) -----------------------------------
_c() { [ -t 1 ] && printf '\033[%sm' "$1" || true; }
log()  { printf '%s==>%s %s\n' "$(_c '1;34')" "$(_c 0)" "$*"; }
ok()   { printf '%s  ok%s %s\n' "$(_c '1;32')" "$(_c 0)" "$*"; }
warn() { printf '%swarn%s %s\n' "$(_c '1;33')" "$(_c 0)" "$*" >&2; }
die()  { printf '%serror%s %s\n' "$(_c '1;31')" "$(_c 0)" "$*" >&2; exit 1; }

# --- pip-wheel extras ----------------------------------------------------------
pip_install_extra() {  # extra
  local extra="$1"
  case " $WHEEL_EXTRAS $GPL_EXTRAS " in *" $extra "*) ;; *) die "unknown wheel extra: $extra (have: $WHEEL_EXTRAS $GPL_EXTRAS)";; esac
  command -v "$PY" >/dev/null 2>&1 || [ -x "$PY" ] || die "interpreter not found: $PY (set PY=...)"
  case " $GPL_EXTRAS " in *" $extra "*)
    warn "'$extra' pulls GPL-3.0 software (e.g. KrakenOS). AnkusDrive runs it only"
    warn "out-of-process (ankusdrive/optics_gpl_runner.py), keeping its own license clean."
  ;; esac
  local force_flag=""; [ "$FORCE" = "1" ] && force_flag="--force-reinstall"
  log "pip install '.[$extra]'  (into $PY)"
  # The analysis package rides along: ankusdrive pins its exact version, and a
  # --force-reinstall would otherwise look for it on PyPI (#573).
  "$PY" -m pip install $force_flag ./packages/ankusdrive-analysis ".[$extra]" \
    || die "pip install of '.[$extra]' failed"
  ok "$extra wheels installed into $($PY -c 'import sys; print(sys.prefix)')"
}

# --- system-package solvers (documented, not auto-installed) -------------------
system_guidance() {  # which: cfd|thermal|all
  local which="${1:-all}"
  if [ "$which" = "cfd" ] || [ "$which" = "all" ]; then
    cat <<'EOF'

CFD (OpenFOAM / SU2) — system package, install manually then put on PATH:
  Linux (OpenFOAM, openfoam.org) — https + a scoped keyring, not apt-key (deprecated,
  and a key in trusted.gpg.d can vouch for packages from ANY repo):
      sudo install -d -m 0755 /etc/apt/keyrings
      wget -qO- https://dl.openfoam.org/gpg.key \\
        | sudo gpg --dearmor -o /etc/apt/keyrings/openfoam-org.gpg
      echo "deb [signed-by=/etc/apt/keyrings/openfoam-org.gpg] https://dl.openfoam.org/ubuntu \\
$(lsb_release -cs) main" | sudo tee /etc/apt/sources.list.d/openfoam-org.list
      sudo apt-get update && sudo apt-get install -y openfoam11
      # then: source /opt/openfoam11/etc/bashrc   (puts foamRun/simpleFoam on PATH)
  conda (Linux):  conda install -c conda-forge openfoam
  macOS:   SU2:      scripts/install-solvers.sh su2   (official binary, auto-discovered)
           OpenFOAM: Docker only — the runner glue is Linux-only (issue #193)
  FreeCAD CfdOF workbench bundles a usable OpenFOAM on some platforms.
  SU2 alternative:  download from https://su2code.github.io/download.html
  Verify:  foamRun -help  (or set ANKUSDRIVE_OPENFOAM_PATH / ANKUSDRIVE_SU2_PATH)
EOF
  fi
  if [ "$which" = "thermal" ] || [ "$which" = "all" ]; then
    cat <<'EOF'

Transient/radiation thermal (Elmer) — system package:
  Linux amd64: sudo apt-get install -y elmerfem-csc
  Linux arm64 / macOS: no package exists — scripts/install-solvers.sh elmer
           (source build of a pinned release; auto-discovered, #384)
  Windows: pwsh scripts/install-solvers.ps1 elmer   (portable no-GUI zip)
  Verify:  ElmerSolver -v  (or set ANKUSDRIVE_ELMER_PATH)
EOF
  fi
}

# --- macOS native binaries (issue #194 — the Darwin analog of install-solvers.ps1)
# SU2's official macOS release is x86_64-only; on Apple Silicon it runs under
# Rosetta 2 (which translates x86_64 *macOS* binaries — unlike the linux64 renderer
# tarballs, which can never run here). Refuse to install without Rosetta rather
# than leave a discovered-but-unrunnable binary behind.
require_rosetta() {
  [ "$(uname -m)" = "arm64" ] || return 0
  /usr/bin/pgrep -q oahd 2>/dev/null && return 0
  warn "SU2's official macOS binary is x86_64 and needs Rosetta 2 on Apple Silicon."
  die  "install it first:  softwareupdate --install-rosetta --agree-to-license"
}

SU2_VER="8.5.0"
SU2_URL="https://github.com/su2code/SU2/releases/download/v${SU2_VER}/SU2-v${SU2_VER}-macos64.zip"

install_su2_darwin() {
  [ "$OS" = "Darwin" ] || die "the 'su2' download target is macOS-only (Linux: see 'cfd' guidance; Windows: install-solvers.ps1 su2)"
  require_rosetta
  local dest="$SOLVERS_DIR/SU2-$SU2_VER"
  local zip="$SOLVERS_DIR/su2-$SU2_VER.zip"
  mkdir -p "$SOLVERS_DIR"
  log "download SU2 $SU2_VER (official macos64 build, x86_64) -> $zip"
  curl -fL --retry 3 --connect-timeout 30 -o "$zip" "$SU2_URL" || die "download failed: $SU2_URL"
  rm -rf "$dest" && mkdir -p "$dest"
  unzip -o -q "$zip" -d "$dest" || die "unzip failed: $zip"
  # the release zip nests a second zip (same quirk install-solvers.ps1 handles)
  local inner; inner="$(find "$dest" -maxdepth 2 -name '*.zip' | head -1)"
  if [ -n "$inner" ]; then
    unzip -o -q "$inner" -d "$dest" || die "inner unzip failed: $inner"
    rm -f "$inner"
  fi
  rm -f "$zip"
  local exe; exe="$(find "$dest" -type f -name SU2_CFD | head -1)"
  [ -n "$exe" ] || die "SU2_CFD not found under $dest"
  chmod +x "$(dirname "$exe")"/* 2>/dev/null || true
  ok "SU2_CFD -> $exe"
  ok "auto-discovered from $SOLVERS_DIR (no env var needed);"
  ok "for a non-default SOLVERS_DIR set ANKUSDRIVE_SU2_PATH=$exe"
  [ "$(uname -m)" = "arm64" ] && ok "(x86_64 binary — runs under Rosetta 2 on this arm64 Mac)"
  ok "verify with a live solve:  python3 tests/test_su2_native.py"
}

install_prusa_darwin() {
  [ "$OS" = "Darwin" ] || die "the 'prusaslicer' target is macOS-only (Linux: apt install prusa-slicer; Windows: install-solvers.ps1 prusaslicer)"
  command -v brew >/dev/null 2>&1 \
    || die "Homebrew not found — install PrusaSlicer manually from https://www.prusa3d.com/prusaslicer/ (the /Applications bundle is auto-discovered)"
  if [ -d "/Applications/PrusaSlicer.app" ]; then
    ok "PrusaSlicer.app already present in /Applications"
  else
    log "brew install --cask prusaslicer"
    brew install --cask prusaslicer || die "brew install failed"
  fi
  ok "auto-discovered at /Applications/PrusaSlicer.app/Contents/MacOS (no env var needed)"
  ok "verify with a live slice:  python3 tests/test_slicing.py"
}

# --- em_gpl: openEMS FDTD full-wave EM (GPL-3.0, source build) ------------------
# openEMS is NOT a pip wheel — it is built from the openEMS-Project meta-repo with
# its update_openEMS.sh into a prefix + a DEDICATED venv (.venv-openems) carrying
# the openEMS/CSXCAD python bindings. AnkusDrive runs it only out-of-process
# (ankusdrive/em_fullwave_gpl_runner.py); set ANKUSDRIVE_OPENEMS_PYTHON to that venv's
# python so the worker resolves it. Override the prefix/clone/venv with EM_PREFIX /
# EM_SRC / EM_VENV.
build_openems() {
  [ "$OS" = "Linux" ] || die "the em_gpl build recipe is Linux-only (apt toolchain) — see docs/MACOS.md / docs/WINDOWS.md"
  warn "openEMS is GPL-3.0. AnkusDrive runs it ONLY out-of-process"
  warn "(ankusdrive/em_fullwave_gpl_runner.py), keeping its own license clean."
  local prefix="${EM_PREFIX:-$HOME/opt/openEMS}"
  local src="${EM_SRC:-$HOME/openEMS-Project}"
  local venv="${EM_VENV:-$REPO_ROOT/.venv-openems}"

  log "openEMS build deps (apt — needs sudo; adjust package names per distro)"
  cat <<'EOF'
  sudo apt-get install -y build-essential cmake git libhdf5-dev libvtk9-dev \
       libboost-all-dev libcgal-dev libtinyxml-dev libqt5xml5 qtbase5-dev
EOF
  if [ ! -d "$src" ]; then
    log "clone openEMS-Project -> $src"
    git clone --recursive https://github.com/thliebig/openEMS-Project.git "$src" \
      || die "git clone failed"
  fi
  log "build openEMS (+ python bindings) into $prefix  (this takes a while)"
  # EM_UPDATE_FLAGS: extra update_openEMS.sh flags — a headless image (#339) passes
  # --disable-GUI (skips AppCSXCAD's Qt/VTK-Qt deps) and --njobs=N.
  # shellcheck disable=SC2086
  ( cd "$src" && ./update_openEMS.sh "$prefix" --python ${EM_UPDATE_FLAGS:-} ) || die "update_openEMS.sh failed"

  log "dedicated venv -> $venv  (openEMS/CSXCAD python bindings)"
  python3 -m venv "$venv" || die "venv create failed"
  "$venv/bin/pip" install --quiet --upgrade pip numpy h5py cython || die "venv deps failed"
  CSXCAD_INSTALL_PATH="$prefix" "$venv/bin/pip" install --quiet "$src/CSXCAD/python" \
    || die "CSXCAD python install failed"
  CSXCAD_INSTALL_PATH="$prefix" OPENEMS_INSTALL_PATH="$prefix" \
    "$venv/bin/pip" install --quiet "$src/openEMS/python" || die "openEMS python install failed"

  log "smoke-test the engine"
  "$venv/bin/python" -c "import openEMS, CSXCAD; print('openEMS', openEMS.__version__)" \
    || die "openEMS import failed — check $prefix/lib is on the runtime path"
  ok "openEMS built. Point the worker at it:"
  ok "    export ANKUSDRIVE_OPENEMS_PYTHON=$venv/bin/python"
  ok "(or it is auto-discovered if .venv-openems sits beside the repo)"
}

# --- FSI: preCICE OpenFOAM<->CalculiX coupling (LGPL core + two source adapters) -
# preCICE is LGPL-3.0 and AnkusDrive runs both heavy solvers ONLY out-of-process
# (ankusdrive/analysis/fsi_case.py), so the copyleft never links in. This builds the
# version-sensitive stack EXACTLY as validated on the self-hosted runner. RESOURCE
# GUARDRAIL: every compile is capped at -j8 (never -j$(nproc)) + ccache — this host
# also runs the CI runner and parallel full-core builds crash it.
build_fsi() {
  [ "$OS" = "Linux" ] || die "the fsi build recipe is Linux-only (apt + OpenFOAM wmake) — see docs/MACOS.md / docs/WINDOWS.md"
  warn "preCICE FSI stack (LGPL core + precice/calculix-adapter + precice/openfoam-adapter)."
  warn "Both heavy solvers run out-of-process (fsi_case.py) — AnkusDrive never imports preCICE."
  local jobs="${FSI_JOBS:-8}"        # -j cap: NEVER $(nproc) on the CI host
  local pserial="${PRECICE_PREFIX:-$HOME/precice-serial}"
  local ccxadapter="${CCX_ADAPTER:-$HOME/calculix-adapter}"
  local ofadapter="${OF_ADAPTER:-$HOME/openfoam-adapter}"
  local ofver="${OF_VERSION:-2512}"  # ESI OpenFOAM with dev headers + wmake
  export CCACHE_DIR="${CCACHE_DIR:-$HOME/.ccache}"

  cat <<EOF
  # ---- 0) apt deps (sudo) ----------------------------------------------------
  sudo apt-get install -y cmake g++ gfortran pkg-config ccache libboost-all-dev \\
       libeigen3-dev libxml2-dev libspooles-dev libarpack2-dev liblapack-dev libblas-dev \\
       bzip2   # bzip2 is NOT in the minimal Ubuntu cloud image (macOS Multipass); tar xjf the ccx src needs it
  # ESI OpenFOAM WITH dev headers + wmake (the apt 'openfoam' 1912 ships runtime
  # libs only — no headers/wmake, so the OF adapter cannot compile against it):
  # NOT \`curl … | sudo bash\` (what ESI documents): that runs whatever the URL serves
  # today as root, and apt then trusts its key. This adds the same repo with the key
  # checked against a pinned fingerprint + checksum (#423).
  sudo bash scripts/add-openfoam-repo.sh
  sudo apt-get install -y openfoam${ofver}-dev      # gives \$FOAM_SRC + wmake

  # ---- 1) serial libprecice (MPI OFF) ---------------------------------------
  # GOTCHA: conda-forge 'precice'/'pyprecice' are MPI-enabled (MPICH libmpi.so.12);
  # run standalone next to OpenFOAM's OpenMPI (libmpi.so.40) they double-load MPI and
  # segfault in MPI_Comm_rank. Build preCICE serial (no MPI) and link BOTH adapters
  # against it — the validated, conflict-free path.
  # Clone the tag, then VERIFY the commit: preCICE derives its version from tags, so a
  # bare-SHA checkout builds a library the adapter cannot link. A moved tag fails here (#423).
  git clone --depth 1 --branch v3.4.0 https://github.com/precice/precice.git ~/precice-src
  [ "$(git -C ~/precice-src rev-parse HEAD)" = 95b2bbd16bd1ec1f410d9f11ce4e8a06fcb4bed4 ] \\
    || { echo "preCICE v3.4.0 moved off the pinned commit"; exit 1; }
  cmake -S ~/precice-src -B ~/precice-src/build -DCMAKE_BUILD_TYPE=Release \\
        -DCMAKE_INSTALL_PREFIX=$pserial -DPRECICE_FEATURE_MPI_COMMUNICATION=OFF \\
        -DPRECICE_FEATURE_PETSC_MAPPING=OFF -DPRECICE_FEATURE_PYTHON_ACTIONS=OFF \\
        -DBUILD_TESTING=OFF -DCMAKE_CXX_COMPILER_LAUNCHER=ccache
  cmake --build ~/precice-src/build -j${jobs} && cmake --install ~/precice-src/build

  # ---- 2) CalculiX-preCICE adapter -> ccx_preCICE ---------------------------
  # Needs CalculiX 2.20 SOURCE (matches the adapter; the resulting solver is its own
  # binary, independent of the system ccx). Build with gcc/gfortran (NOT mpicc) so it
  # carries no MPI.
  # download to ~ (NOT /tmp — tmpfs since Ubuntu 24.10, gone when a WSL VM idles
  # out); the tarball's members carry a leading ./ so strip 2, not 1 (verified
  # live on the Windows runner's distro, issue #193)
  # https + a pinned checksum: this source becomes ccx_preCICE, the solid participant
  # of every FSI solve (#423)
  wget https://www.dhondt.de/ccx_2.20.src.tar.bz2 -O ~/ccx.tbz2
  echo "63bf6ea09e7edcae93e0145b1bb0579ea7ae82e046f6075a27c8145b72761bcf  \$HOME/ccx.tbz2" \\
    | sha256sum -c -
  mkdir -p ~/CalculiX && tar xjf ~/ccx.tbz2 -C ~/CalculiX --strip-components=2 \\
       ./CalculiX/ccx_2.20    # -> ~/CalculiX/ccx_2.20/src
  git clone --depth 1 https://github.com/precice/calculix-adapter.git $ccxadapter
  ( cd $ccxadapter && \\
    PKG_CONFIG_PATH=$pserial/lib/pkgconfig \\
    make -j${jobs} CC="ccache gcc" CXX="ccache g++" FC=gfortran )
  #  -> $ccxadapter/bin/ccx_preCICE

  # ---- 3) OpenFOAM-preCICE adapter -> libpreciceAdapterFunctionObject.so -----
  git clone --depth 1 https://github.com/precice/openfoam-adapter.git $ofadapter
  ( cd $ofadapter && source /usr/lib/openfoam/openfoam${ofver}/etc/bashrc && \\
    WM_NCOMPPROCS=${jobs} PKG_CONFIG_PATH=$pserial/lib/pkgconfig ./Allwmake )
  #  -> ~/OpenFOAM/<user>-v${ofver}/platforms/*/lib/libpreciceAdapterFunctionObject.so
  #  (Allwmake's post-build ldd may warn 'undefined symbols' — harmless; the .so
  #   resolves once $pserial/lib is on LD_LIBRARY_PATH at run time.)

  # ---- 4) point AnkusDrive at the stack ---------------------------------------
  export ANKUSDRIVE_CCX_PRECICE=$ccxadapter/bin/ccx_preCICE
  export ANKUSDRIVE_PRECICE_LIB=$pserial/lib
  export ANKUSDRIVE_OPENFOAM_ADAPTER_LIB=\$(echo ~/OpenFOAM/*-v${ofver}/platforms/*/lib)
  export ANKUSDRIVE_OPENFOAM_BASHRC=/usr/lib/openfoam/openfoam${ofver}/etc/bashrc
  # (all four are auto-discovered at the default build paths above, so the env
  #  overrides are only needed for non-default prefixes.)
EOF
  warn "This prints the exact validated build; run the steps above (they need sudo +"
  warn "network and take a few minutes). Verify with the solve_capabilities tool"
  warn "(family 'fsi') or: python3 -c \"from ankusdrive import solvers; print(solvers.fsi_stack_status())\""
  ok "smoke-test the coupled stack: python3 tests/test_fsi.py  (runs the live solve when present)"
}

# --- optics gallery bootstrap (install both lanes + render every figure) -------
build_optics_gallery() {
  log "bootstrapping the optics gallery (install both lanes, then render every figure)"
  pip_install_extra optics            # sequential: optiland + rayoptics (permissive)
  pip_install_extra optics_gpl        # non-sequential: KrakenOS (GPL-3.0, prints its notice)
  local gens="examples/optics/optics_gallery.py examples/optics/optics_gallery_3d.py examples/optics/optics_ball_lens.py"
  for g in $gens; do
    [ -f "$REPO_ROOT/$g" ] || die "generator not found: $g (run from a AnkusDrive checkout)"
    log "render $g"
    ( cd "$REPO_ROOT" && "$PY" "$g" >/dev/null ) || die "rendering $g failed"
  done
  ok "optics gallery written to $REPO_ROOT/examples/optics/optics_gallery/  ($(ls "$REPO_ROOT"/examples/optics/optics_gallery/*.png 2>/dev/null | wc -l | tr -d ' ') PNGs)"
}

# --- acoustics_bem: Bempp exterior-acoustics BEM (MIT, dedicated venv) ----------
# Bempp is MIT — NOT a license boundary. It still installs into a DEDICATED venv
# (.venv-bempp) and runs out-of-process (ankusdrive/bempp_runner.py) for a DEPENDENCY
# reason: bempp needs meshio>=4 (cells_dict) while the shared venv pins meshio==3
# for solidspy (the `topology` extra). Installing bempp into the shared venv would
# break topology optimisation. Override the venv path with BEMPP_VENV.
build_bempp() {
  warn "Bempp is MIT, but it needs meshio>=4 — which clashes with solidspy's"
  warn "meshio==3 in the shared venv. Installing it in a DEDICATED venv to keep"
  warn "topology optimisation working; AnkusDrive runs it out-of-process."
  local venv="${BEMPP_VENV:-$REPO_ROOT/.venv-bempp}"
  log "dedicated venv -> $venv  (bempp-cl + meshio>=5, and gmsh: pip wheel or the CLI on PATH)"
  python3 -m venv "$venv" || die "venv create failed"
  "$venv/bin/pip" install --quiet --upgrade pip || die "pip upgrade failed"
  "$venv/bin/pip" install --quiet bempp-cl "meshio>=5" || die "bempp-cl install failed"
  # Bempp's shape generators shell out to a `gmsh` CLI. The pip wheel ships one — but
  # PyPI publishes NO Linux aarch64 gmsh wheel (#363), so on those hosts use a gmsh
  # binary already on PATH (Ubuntu/Debian: apt install gmsh). bempp_runner.py only
  # prepends the venv's bin/, so a system gmsh is found just the same.
  # gmsh 5 writes a mesh file that meshio 5.3 cannot read ("Python int too large").
  if ! "$venv/bin/pip" install --quiet "gmsh<5"; then
    command -v gmsh >/dev/null 2>&1 \
      || die "no gmsh wheel for $(uname -s)/$(uname -m) and no gmsh on PATH — install the CLI (apt install gmsh), then re-run"
    warn "no pip gmsh wheel for this platform — using the gmsh CLI on PATH: $(command -v gmsh)"
  fi
  log "smoke-test the engine (sphere mesh + Helmholtz single-layer)"
  PATH="$venv/bin:$PATH" "$venv/bin/python" - <<'PYEOF' || die "bempp smoke-test failed"
import bempp_cl.api as bem
from bempp_cl.api.operators.boundary import helmholtz
g = bem.shapes.sphere(h=0.4)
sp = bem.function_space(g, "P", 1)
n = helmholtz.single_layer(sp, sp, sp, 2.0).weak_form().shape
print("bempp-cl", bem.__version__ if hasattr(bem, "__version__") else "ok",
      "sphere", g.number_of_elements, "slp", n)
PYEOF
  ok "Bempp built. Point the worker at it:"
  ok "    export ANKUSDRIVE_BEMPP_PYTHON=$venv/bin/python"
  ok "(or it is auto-discovered if .venv-bempp sits beside the repo)"
}

# --- DEM source-build: YADE (GPL-3.0, not a pip wheel) -------------------------
# YADE ships no PyPI/conda-noble wheel, so the `dem_gpl` extra is a SOURCE BUILD,
# not a pip install. AnkusDrive drives it only out-of-process via the `yade`
# executable running ankusdrive/dem_gpl_runner.py, so its GPL-3.0 copyleft does not
# reach into AnkusDrive's own (permissive) code. Installs into ~/opt/yade by default.
# RESOURCE NOTE: caps the build at -j8 so it never starves a co-resident CI runner.
build_dem_gpl() {
  [ "$OS" = "Linux" ] || die "the dem_gpl build recipe is Linux-only (apt toolchain) — see docs/MACOS.md / docs/WINDOWS.md"
  warn "'dem_gpl' source-builds YADE (GPL-3.0). AnkusDrive runs it only out-of-process"
  warn "(ankusdrive/dem_gpl_runner.py via the \`yade\` executable), keeping its own license clean."
  local prefix="${YADE_PREFIX:-$HOME/opt/yade}"
  local src="${YADE_SRC:-$HOME/yade-trunk}"
  local jobs="${YADE_JOBS:-8}"   # cap parallelism — do NOT use -j$(nproc) on a CI host
  log "build deps (apt) — boost, gmp/mpfr, cgal, eigen, vtk, gts, metis, ccache"
  $SUDO apt-get install -y cmake git build-essential ccache libboost-all-dev \
      libgmp-dev libmpfr-dev libcgal-dev libeigen3-dev python3-dev python3-numpy \
      python3-mpmath libvtk9-dev libgts-dev libmetis-dev libopenblas-dev \
      libsuitesparse-dev zlib1g-dev \
      `# YADE's cmake REQUIRES these importable (cMake/YadePythonHelpers.cmake) - #339` \
      ipython3 python3-matplotlib python3-pygraphviz python3-xlib python3-sphinx \
      python3-tk || die "apt build-deps failed"
  if [ ! -d "$src/.git" ]; then
    log "clone YADE (gitlab.com/yade-dev/trunk) -> $src"
    git clone --depth 1 https://gitlab.com/yade-dev/trunk.git "$src" || die "git clone failed"
  fi
  log "cmake configure (prefix=$prefix, GUI off, VTK on, ccache, PYTHON_VERSION=3)"
  cmake -B "$src/build" -S "$src" \
      -DCMAKE_INSTALL_PREFIX="$prefix" -DENABLE_GUI=OFF -DENABLE_VTK=ON \
      -DENABLE_GTS=ON -DENABLE_MPI=OFF -DENABLE_LBMFLOW=OFF \
      -DCMAKE_CXX_COMPILER_LAUNCHER=ccache -DCMAKE_BUILD_TYPE=Release \
      -DPYTHON_VERSION=3 || die "cmake configure failed"
  log "cmake build -j$jobs  (capped — keep headroom for any co-resident runner)"
  cmake --build "$src/build" -j"$jobs" || die "cmake build failed"
  cmake --build "$src/build" --target install || die "cmake install failed"
  # YADE installs VERSIONED executables (yade-<date>.git-<sha>[-batch]); discovery
  # (ankusdrive/solvers.py) looks for plain `yade` / `yade-batch`, so without these
  # links a finished build does not resolve (#339).
  local exe
  exe="$(find "$prefix/bin" -maxdepth 1 -type f -name 'yade-*' ! -name '*-batch' | sort | tail -1)"
  [ -n "$exe" ] || die "no yade-* executable under $prefix/bin after install"
  ln -sfn "$(basename "$exe")" "$prefix/bin/yade"
  [ -f "$exe-batch" ] && ln -sfn "$(basename "$exe")-batch" "$prefix/bin/yade-batch"
  ok "YADE installed to $prefix ($(basename "$exe"), linked as yade) — verify: $prefix/bin/yade --version  (or set ANKUSDRIVE_YADE)"
}

# --- Elmer from source (issue #384) --------------------------------------------
# The PPA (`elmerfem-csc`) publishes amd64 only, Ubuntu noble ships no elmer package,
# and macOS has no Homebrew formula or conda-forge build, so arm64 Linux and every
# Mac had no Elmer at all. This builds the solver alone (no GUI, no MPI: AnkusDrive
# runs ElmerSolver serial, out-of-process) from a pinned release tag, with Elmer's
# bundled UMFPACK (the direct method the thermal/EM/acoustic cases use). ~2 min on 16
# cores. GPL-2.0+; the same arm's-length boundary as the packaged binaries.
#   Linux   -> /opt/elmer (ELMER_PREFIX), which discovery already searches
#   macOS   -> $SOLVERS_DIR/elmer-<version>, which discovery globs (no env var needed)
ELMER_TAG="${ELMER_TAG:-release-26.2.1}"

build_elmer() {
  local jobs="${ELMER_JOBS:-8}"   # cap parallelism — do NOT use -j$(nproc) on a CI host
  local src="${ELMER_SRC:-${TMPDIR:-/tmp}/elmerfem-$ELMER_TAG}"
  local prefix install_sudo="" openmp=ON extra=()
  case "$OS" in
    Linux)
      prefix="${ELMER_PREFIX:-/opt/elmer}"
      [ -w "$(dirname "$prefix")" ] || install_sudo="$SUDO"
      log "build deps (apt) — cmake, gfortran, BLAS/LAPACK"
      $SUDO apt-get install -y --no-install-recommends ca-certificates cmake git \
          build-essential gfortran libblas-dev liblapack-dev || die "apt build-deps failed"
      ;;
    Darwin)
      prefix="${ELMER_PREFIX:-$SOLVERS_DIR/elmer-${ELMER_TAG#release-}}"
      command -v brew >/dev/null || die "Homebrew is required for the Elmer build (cmake + gfortran)"
      log "build deps (brew) — cmake, gcc (gfortran); BLAS/LAPACK from Accelerate"
      # Only what is missing: a blanket `brew install` upgrades the user's existing ones.
      local f
      for f in cmake gcc; do brew list --formula "$f" >/dev/null 2>&1 || brew install "$f" \
        || die "brew install $f failed"; done
      # HOMEBREW_PREFIX explicitly: Elmer's CMake refuses a box with MacPorts AND
      # Homebrew unless one is named. Apple clang has no OpenMP; Elmer runs serial here.
      openmp=OFF
      extra=(-DHOMEBREW_PREFIX="$(brew --prefix)" -DBLA_VENDOR=Apple
             -DCMAKE_Fortran_COMPILER="$(brew --prefix)/bin/gfortran")
      ;;
    *) die "build_elmer supports Linux and macOS (Windows: scripts/install-solvers.ps1 elmer)" ;;
  esac
  if [ "$FORCE" != "1" ] && [ -x "$prefix/bin/ElmerSolver" ]; then
    ok "Elmer already installed ($prefix/bin/ElmerSolver); skipping (FORCE=1 to rebuild)"
    return
  fi
  if [ ! -d "$src/.git" ]; then
    log "clone ElmerCSC/elmerfem @ $ELMER_TAG -> $src"
    git clone -q --depth 1 --branch "$ELMER_TAG" https://github.com/ElmerCSC/elmerfem.git "$src" \
      || die "git clone failed"
  fi
  log "cmake configure (prefix=$prefix, MPI off, GUI off, OpenMP $openmp)"
  cmake -S "$src" -B "$src/build" -DCMAKE_BUILD_TYPE=Release -DCMAKE_INSTALL_PREFIX="$prefix" \
      -DWITH_MPI=OFF -DWITH_OpenMP="$openmp" -DWITH_ELMERGUI=OFF -DWITH_LUA=OFF \
      ${extra[@]+"${extra[@]}"} || die "cmake configure failed"
  log "cmake build -j$jobs"
  cmake --build "$src/build" -j"$jobs" || die "cmake build failed"
  $install_sudo cmake --install "$src/build" >/dev/null || die "cmake install failed"
  local b
  for b in ElmerSolver ElmerGrid ViewFactors; do   # the worker resolves all three as siblings
    [ -x "$prefix/bin/$b" ] || die "no $b under $prefix/bin after install"
  done
  # Captured, not piped to `grep -q`: under pipefail its early exit SIGPIPEs ElmerSolver.
  local banner; banner="$("$prefix/bin/ElmerSolver" -v 2>&1 || true)"
  case "$banner" in *"ELMER SOLVER"*) ;; *) die "installed, but '$prefix/bin/ElmerSolver -v' did not run" ;; esac
  ok "Elmer ($ELMER_TAG) installed to $prefix — verify: scripts/install-solvers.sh --list  (elmer)"
}

# --- freecad: the CORE dependency, not a solver (issue #280) -------------------
# Every other target here provisions an OPTIONAL solver; this one provisions FreeCAD
# itself, because on Ubuntu 24.04+ there is no package to install (dropped from
# universe) and snap/flatpak are unusable in a container. The real work — pinned
# download, checksum, --appimage-extract, symlinks, live verify — lives in its own
# script so it can also be run standalone before AnkusDrive is even pip-installed.
install_freecad() {
  local script="$REPO_ROOT/scripts/install-freecad-appimage.sh"
  [ -f "$script" ] || die "missing $script (run from a AnkusDrive checkout)"
  case "$OS" in
    Linux)  PY="$PY" bash "$script" ;;
    Darwin) die "on macOS install the FreeCAD .app from https://www.freecad.org/ (drag to /Applications — auto-discovered)" ;;
    *)      die "on Windows run the FreeCAD installer (C:\\Program Files\\FreeCAD 1.1 is auto-discovered) — see docs/WINDOWS.md" ;;
  esac
}

# --- list / status (delegates to ankusdrive.solvers — same probe as the tool) ----
do_list() {
  printf 'P2 solver discovery (what resolves in %s right now):\n\n' "$PY"
  PY="$PY" "$PY" - <<'PYEOF' || warn "could not import ankusdrive.solvers (run from a checkout with ankusdrive importable)"
import os, sys
sys.path.insert(0, os.getcwd())
from ankusdrive import solvers
caps = solvers.capabilities()
print(f"  platform: {caps['platform']}")
for name in solvers.known_solvers():
    info = caps["solvers"][name]
    status = info.get("status", "ok" if info["available"] else "absent")
    mark = {"ok": "ok     ", "unwired": "unwired", "absent": "--     "}.get(status, "--     ")
    if status == "unwired":
        # installed-but-unwired (issue #177): show WHERE it was found + the wire-up fix
        where = f"{info.get('found_at', '')}  ({info.get('wire_hint', '')})"
    else:
        where = info.get("path") or info.get("module") or "(absent)"
    extra = f"  [pip install 'ankusdrive[{info['extra']}]']" if info["extra"] else "  [system package]"
    print(f"  {mark} {name:10s} {info['kind']:6s} family={info['family']:18s} {where}{'' if info['available'] or status == 'unwired' else extra}")
print()
for fam, fi in sorted(caps["families"].items()):
    if fi["any_available"]:
        state = "READY"
    elif fi.get("unwired"):
        state = "unwired (" + ", ".join(fi["unwired"]) + ")"
    else:
        state = "no solver"
    print(f"  family {fam:18s} {state}  (solvers: {', '.join(fi['solvers'])})")
PYEOF
}

provision_multipass() {
  # The macOS twin of install-solvers.ps1's `wsl` target (issue #193). OpenFOAM has
  # no native macOS build, so the CFD/FSI/molding families run INSIDE a Multipass VM
  # and AnkusDrive launches into it with `multipass exec`; discovery trusts an absolute
  # in-VM path when `multipass` is present, because the VM filesystem is opaque from
  # the host. Same shape as WSL: provision in the substrate, run the server natively.
  echo "== OpenFOAM families (CFD / FSI / injection molding) via Multipass (issue #193) =="
  [ "$OS" = "Darwin" ] || die "the multipass target is macOS-only (Linux installs natively; Windows uses install-solvers.ps1 wsl)"
  command -v multipass >/dev/null 2>&1 || die "Multipass not installed: 'brew install --cask multipass', then re-run this target"
  local inst="${ANKUSDRIVE_OPENFOAM_INSTANCE:-openfoam}"
  local state
  state="$(multipass info "$inst" --format csv 2>/dev/null | awk -F, 'NR==2{print $2}')"
  if [ -z "$state" ]; then
    warn "no '$inst' instance yet — create one with (8G/4cpu/40G is comfortable for the validation cases):"
    warn "  multipass launch 24.04 --name $inst --cpus 4 --memory 8G --disk 40G"
    warn "  multipass mount \$HOME/fsi-run $inst:\$HOME/fsi-run   # the shared case dir"
    return 0
  fi
  [ "$state" = "Running" ] || warn "instance '$inst' is $state — 'multipass start $inst' first"

  # The repo is NOT visible in the VM by default (unlike WSL's /mnt/c), so the Linux
  # provisioning recipes are printed for in-VM use rather than piped through.
  echo
  warn "Inside the VM ('multipass shell $inst'), run the Linux recipes verbatim:"
  warn "  sudo apt update && sudo apt install -y openfoam2512-default   # CFD"
  warn "  bash scripts/install-solvers.sh fsi                           # preCICE adapters"
  warn "  bash tools/build_openinjmoldsim.sh --build                    # molding (multi-hour OF7-org build)"
  echo
  warn "Then export the IN-VM paths on the HOST (macOS trusts them unstat'd — the VM"
  warn "filesystem is opaque from here), and point TMPDIR at the mount so case dirs"
  warn "resolve at the same absolute path on both sides:"
  warn "  export TMPDIR=\$HOME/fsi-run"
  warn "  export ANKUSDRIVE_OPENFOAM_BASHRC=/usr/lib/openfoam/openfoam2512/etc/bashrc"
  warn "  export ANKUSDRIVE_OPENFOAM_PATH=<that prefix>/platforms/linuxARM64GccDPInt32Opt/bin/simpleFoam"
  warn "See docs/MACOS.md for the per-family variable table, and note that plain CFD"
  warn "also has a NATIVE path now: 'scripts/install-solvers.sh su2' needs no VM at all."
}


# --- main ----------------------------------------------------------------------
main() {
  local extras=() systems=() do_all=1
  while [ $# -gt 0 ]; do
    case "$1" in
      --list|-l) do_list; exit 0 ;;
      --optics-gallery) build_optics_gallery; exit 0 ;;
      -h|--help) sed -n '2,42p' "$0"; exit 0 ;;
      mbd|mbd_flex|em|topology|optics|fluids|optics_gpl) extras+=("$1"); do_all=0 ;;
      acoustics_bem|bempp) build_bempp; exit 0 ;;
      dem_gpl|dem|yade)  build_dem_gpl; exit 0 ;;   # GPL-3.0 source build, never default
      em_gpl|openems)    build_openems; exit 0 ;;
      fsi|precice)       build_fsi; exit 0 ;;
      cfd)               systems+=("cfd"); do_all=0 ;;
      thermal)           systems+=("thermal"); do_all=0 ;;
      elmer)             build_elmer; exit 0 ;;         # source build (#384)
      openfoam)          systems+=("cfd"); do_all=0 ;;
      su2)               if [ "$OS" = "Darwin" ]; then install_su2_darwin; exit 0
                         else systems+=("cfd"); do_all=0; fi ;;
      prusaslicer|prusa) install_prusa_darwin; exit 0 ;;
      multipass|vm)      provision_multipass; exit 0 ;;
      freecad|core|appimage) install_freecad; exit 0 ;;   # FreeCAD itself (#280)
      *) die "unknown argument: $1 (try --list or --help)" ;;
    esac
    shift
  done

  if [ "$do_all" = "1" ]; then
    # Best-effort, independently (subshell so a die inside doesn't abort the run):
    # one missing wheel (e.g. rayoptics on a Python without wheels) must not stop
    # the other extras — the corresponding family just degrades cleanly. Mirrors
    # install-solvers.ps1's per-extra loop (issue #194).
    for e in $WHEEL_EXTRAS; do
      ( pip_install_extra "$e" ) || warn "[$e] install failed — skipped (family degrades cleanly)"
    done
    system_guidance all
    if [ "$OS" = "Darwin" ]; then
      echo
      warn "macOS native binaries: 'scripts/install-solvers.sh su2 prusaslicer' provisions"
      warn "SU2 (official binary, Rosetta 2 on Apple Silicon) and PrusaSlicer (brew cask);"
      warn "both are auto-discovered with no env vars. See docs/MACOS.md."
    fi
    echo
    warn "GPL opt-in NOT installed by default: the non-sequential optics engine (KrakenOS)"
    warn "is GPL-3.0 — install it explicitly with: scripts/install-solvers.sh optics_gpl"
    warn "Exterior-acoustics BEM (bempp-cl) is MIT but needs meshio>=4 (clashes with"
    warn "solidspy) — install it in its own venv: scripts/install-solvers.sh acoustics_bem"
    warn "Granular DEM (YADE, GPL-3.0) is also opt-in and SOURCE-BUILT — install with:"
    warn "  scripts/install-solvers.sh dem_gpl   (cmake build into ~/opt/yade, -j8)"
    warn "Full-wave FDTD EM (openEMS) is GPL-3.0 AND source-built (not a pip wheel) —"
    warn "build it explicitly with: scripts/install-solvers.sh em_gpl"
    warn "FSI (preCICE OpenFOAM<->CalculiX) is LGPL core + two source-built adapters —"
    warn "build it explicitly with: scripts/install-solvers.sh fsi"
  else
    for e in "${extras[@]:-}";  do [ -n "$e" ] && pip_install_extra "$e"; done
    for s in "${systems[@]:-}"; do [ -n "$s" ] && system_guidance "$s"; done
  fi

  echo
  ok "done. Verify with the solve_capabilities MCP tool, or: scripts/install-solvers.sh --list"
}

main "$@"
