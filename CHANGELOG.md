# Changelog

All notable changes to AnkusDrive are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), with one addition: each
release opens with a short paragraph saying what it was *for*. At this project's
rate of change a bare list of bullets is not something anyone finishes reading,
and the paragraph is what makes a release legible.

Every entry ends with the pull request or issue number that carried it.

## Versioning

AnkusDrive is **pre-1.0, and a minor release may break compatibility.** That is not
an accident of the numbering — 0.5.0 renamed the project and 0.6.0 deletes the
shims that made the rename survivable. Read a minor bump as "check the entry below
before upgrading", and pin an exact version if you need the guarantee.

Only the latest release is patched; there are no maintenance branches. See
[`SECURITY.md`](SECURITY.md).

GitHub release notes are generated from the sections below rather than written
separately, so this file is the source and the release page is the copy.

## [Unreleased]

### Changed

- **Contact now states which CalculiX it needs.** The `ccx` inside FreeCAD 1.1 does not balance
  face-to-face contact, so those runs came back without contact forces or slip and did not say so. The
  warning and the error now say what is missing, which `ccx` ran and how to install 2.24. Nothing else
  about the solve changes. (#637)

## [0.9.1] — 2026-12-31

Fixes for structural and thermal analysis on FreeCAD 26.3. Several FEM tools raised an error there, and
a mesh made without a size could be far too coarse, with wrong results and no warning. If you use
FreeCAD 26.3, upgrade, and solve again what the second entry names. Nothing changes on FreeCAD 1.1.

### Fixed

- **FEM on FreeCAD 26.3.** 26.3 renamed properties that AnkusDrive sets, so `fem_mesh_refinement`,
  `fem_set_nonlinear_material`, and `fem_add_constraint` with `initial_temperature` or a `DFlux` heat
  flux raised an error there. They work on 1.1 and 26.3 now, and `flux_type` stays `DFlux` on both.
- **Meshes on FreeCAD 26.3 are as fine as on 1.1 when no size is given.** 26.3 turned off Gmsh's own
  limit of a tenth of the part's diagonal, without an error: `impact_dynamics_submit` ran a 30 x 30 x 2 mm
  sheet on 12 elements, where 1.1 makes 666. If you solved on 26.3 without a `char_length`, or with
  one above a tenth of the diagonal, solve again.
- The weekly lane for FreeCAD 26.3 and the development builds now runs the FEM suites too.

## [0.9.0] — 2026-12-30

The solver tools are asked what they cannot answer: a model outside its physics, a value in the
wrong unit, a magnitude no part has. They now refuse, or mark the answer as not to be trusted and
say why ([the audit](docs/SOLVER_AUDIT.md)). Some defaults, numbers and verdicts changed; read the
"Changed" list before upgrading. AnkusDrive is also a plugin for Claude Code and Codex now, and a file
path that starts with `~` goes to the home folder.

### Added

- **A plugin for Claude Code and Codex** (`plugins/ankusdrive/`): the MCP server and the three
  design skills, installed from this repo with `claude plugin marketplace add gchen19/AnkusDrive` or
  `codex plugin marketplace add gchen19/AnkusDrive`. It needs `uv` and FreeCAD, and starts with the
  core, drawings and FEM tools. The README also covers OpenCode. (#624)
- The solver bench asks questions no tool should answer: a model used outside its physics, a
  value in the wrong unit, a magnitude no part has. A case passes when the tool refuses, or
  returns its number marked not trusted with a warning that names the reason. Slips that also
  make a sensible question are listed as known gaps, each with its reason. `run.py --fast` runs
  the hand calculations without FreeCAD or any solver, and does so on every pull request.
- One table of plausible magnitudes (`plausibility.py`) for the solver tools: moduli, densities,
  viscosities, conductivities and so on, each from the least to the greatest any material has.
- The solver bench has a family for several solvers on one problem, `tandem`: the answer of MuJoCo, Elmer,
  OpenFOAM, NGSolve or the topology optimiser passed on to CalculiX, or one question put to several. One case runs
  seven solves at once and compares each with its answer alone. The heavy lanes now also take a moulding
  solve through to CalculiX's warpage.
- FEM results carry `trust: {trusted, reasons, not_checked?}`. A linear stress is not trusted once
  a whole wall is past the material's yield, a buckling factor once its critical stress is over
  half of yield, a deflection once the part turns by over 0.15 rad, a temperature past melting. A
  preload is held to the same limits before a modal or buckling answer is trusted. Bonded parts are
  each judged by their own stress, brittle ones in compression too.
- New arguments: `gear_rating` takes `dynamic_factor`, `belt_drive` takes `belt_mass_kg_m`,
  `thermal_lumped` takes `k_w_mk` and `density_kg_m3`, `spring_check` takes `end_condition`, and
  `topology_optimize_submit` on a body takes `yield_mpa` or `material` and returns the peak stress and
  a safety factor.

### Changed

- Nearly every tool that calculates now says whether it stands behind its answer:
  `valid_range_ok` (or `trust`, or `gated`) with the reasons in `warnings`. Out of regime or with a
  value that looks like a unit slip, the number still comes back, marked false, and a `pass` beside
  it is not true: false, or null where a solver's gate then gives no verdict or no limit was given.
  `valid_range_ok: null` means that something needed to judge was not given.
- The tools that calculate refuse NaN, infinite and negative sizes, speeds, limits and properties
  by name. Several returned them as a valid answer or a pass, and a few ran without end.
- `verify_performance`, `study_submit` and `optimize_submit` no longer count a number as proof when
  its solve failed or the tool that gave it does not stand behind it. When the tool could not tell
  (`valid_range_ok: null`), the requirement is `indeterminate`.
- `merge_assembly` does the same for `min_first_mode_hz`: a first mode its own solve disowns fails the
  merge (steel typed as 7.9 kg/m3 passed at half the frequency asked for), and one it could not check
  is `skipped`. A `material` without `YoungsModulus`, `PoissonRatio` or `Density` fails; it was skipped.
  A `bore_fit` or `sliding` check whose `basic_size_mm` is not in mm, or no size on the pin, fails too.
- `substitutability_check` gives no verdict when the merge skipped a requirement, or a swapped
  subassembly did in its own. `merge_assembly` lists the latter under `children`.
- `render_fem_results` and `ankusdrive fem cantilever` give the run's `trust` with its result, and
  `topology_to_solid` the job's `valid_range_ok`.
- `harmonic_response_submit` returns `valid_range_ok`: false when the tip swings past a tenth of the length
  at resonance or the root past any strength. It refuses a modulus, density or Poisson's ratio no solid has.
- A prepared `case_dir` of an Elmer or moulding tool is run as it stands and returns `valid_range_ok: null`,
  so a performance requirement on it is `indeterminate`. An Elmer case that AnkusDrive built keeps the verdict
  of its build for as long as its deck and mesh are unchanged.
- `thermal_lumped` checks the Biot number, which its one temperature rests on. Without `k_w_mk` and
  `density_kg_m3`, or a `material`, it may not be able to tell: `valid_range_ok` is then null, and a
  performance requirement `indeterminate`.
- A solver that exits cleanly and writes nothing is `ok: false`, and a failed solve no longer comes
  back marked trusted. `molding_fill_submit` with `stages='fill_pack'` fails when its packing run does.
- `sheet_*` tools refuse a K-factor outside 0 to 1. `gdt_check` refuses an `offset` with keys other
  than x and y, which it read as zero and passed. `dfa_check` refuses a `symmetric_fraction` outside
  0 to 1. `dfm_check` and `cnc_machinability_check` refuse limits given in metres.
- `mass_properties`, `gdt_check`, `fit_check` and `grid_convergence` return `valid_range_ok`: false for
  a density in kg/m3, a zone or deviation in um, mesh levels that diverge, oscillate or creep by more than 5 %.
  Levels that diverge or creep by 0.5 to 5 % give null. The band of levels that oscillate covers their spread.
- `beam_modal` returns by default only the modes its theory holds for, up to three.
- Glass is taken as 70 GPa and 2500 kg/m3 (was 72 and 2520), and has a strength.
- CFD: a gas above Mach 0.3 or losing over a tenth of its pressure, a laminar solve of a turbulent
  flow, and a viscosity far from the named fluid's are not trusted. `cfd_pipe_flow` refuses a
  velocity and a flow rate that contradict each other; it used to ignore one.
- Machine elements: `gear_rating` above 10 m/s needs `dynamic_factor`, `belt_drive` above 30 m/s
  needs `belt_mass_kg_m`, and `bearing_life` past half the dynamic rating, or past the static rating
  of a named bearing, is not a rating. A material name that is not in the list no longer borrows
  steel's strength unsaid.
- `mechanism_flex_submit` is not gated once a link passes its yield, and `mechanism_simulate_submit`
  with `check_dt=false` judges its time step instead of skipping that gate.
- `monopole_sphere` and `acoustic_radiation_submit` doubt a skin that swings further than the body's
  radius. The default `u_amp` of 1 m/s does that to small or slow bodies: give the real one.
- `cfd_body_drag` judges each shape by the Reynolds numbers its drag was measured at, so a car on a
  motorway is trusted and one at walking pace is not. It refuses an argument the shape does not use,
  such as `cd` for a sphere; it used to drop it.
- `spring_check` takes a spring's ends as flat and parallel unless told otherwise, so it flags buckling
  from 5.26 coil diameters of free length (was 2.6, the limit for hinged ends).
- `laminate_properties` trusts an unsymmetric stack, which it solves exactly. A `force_n` on one is
  doubted when the bending it causes matters and `moment_nmm` does not say what holds it.
- `h_estimate` trusts a laminar plate in oil and a long laminar duct without its length, when the note
  says from what length that holds. A hot plate facing down uses a newer correlation, 0.52 Ra^(1/5),
  named `radziemska_lewandowski_hot_side_down` (was `lloyd_moran_hot_side_down`) and good for Ra 1e4 to 1e9
  (was 1e5 to 1e10). At 80 C in air at 20 C its h is 10 % lower for a characteristic length of 100 mm and
  19 % lower for 200.
- `gear_rating` reads the Lewis form factor from the table, so a bending stress is up to 8 % higher: 4 to
  8 % from 17 to 50 teeth, under 3 % outside 16 to 75. `seal_check` allows 25 % squeeze on a moving ring
  under 2 mm thick, and its warnings name a missed limit.
- A density, Young's modulus, yield strength, conductivity or heat capacity given beside a named material, and
  more than nine times above or below that material's own, is not trusted:
  790 kg/m3 for steel is a lost digit. Nothing compared the two before.
- The closed-form tools give at least six significant digits. Fixed decimals turned a watch part's
  torque, a pin's mass or a bond wire's section into 0 or a single digit.
- Other pairs of facts in one call that cannot both be true are not trusted: a solid as stiff as steel
  and lighter than water, a shear modulus twice off the named metal's (its Young's modulus, say), a
  hardness under the named metal's strength (HB or HRC read as MPa), a Prandtl number that is not the
  named liquid's, a `mu_r` over 1.1 for copper, an area and a second moment no section has together.
- `creep_flag` weighs the stress of a metal near its creep range: 304 at 750 C and 100 MPa passed. Carbon steel
  is held to about what P265GH bears for 100 000 hours (EN 10216-2).
- `weld_group` measures each continuous run of weld against four times its leg (AWS D1.1), so two separate
  15 mm welds with a 6 mm leg fail. `beam_modal` counts shear by how the ends are held: a clamped beam
  loses nearly twice what a hinged one does.
- `plastic_collapse` does not trust the collapse load of a brittle material, which breaks at
  `yield_load_n`. `press_fit_stress` fails a hub without a yield on file, such as cast iron, once it is
  past the strength it breaks at.
- `molding_screen` gives `cooling_time_s: null`, not 0, where its formula has no answer, and does not trust
  a melt or ejection temperature far off the named resin's.
- `wear_estimate` does not trust a wear deeper than ten times the width of the face, nor `beam_buckling` an
  explicit section with a slenderness over 500 that no `load_n` shows to be meant.
- These give `valid_range_ok: null`, because the input alone does not settle them:
  - `h_estimate` for a forced flow that buoyancy may shift by more than the correlation's band;
  - the analysis package's `flat_plate_drag` for a Reynolds number of 100 to 1000;
  - a density of 3 to 10 kg/m3 (melamine foam, or steel in g/cm3) in `mass_properties` and `cost_estimate`;
  - a linear iron core that only grain-oriented steel could be;
  - a fluid as dense as a liquid with a gas's speed of sound, or the reverse;
  - a duct of 170 to 850 m in `acoustic_fem_submit` driven below 1 Hz;
  - a GD&T zone of 10 to 100 mm that is over ten times the deviation;
  - a gravity of 100 000 to 2 000 000 g, or from 15 000 g up a whole number of g in mm/s2;
  - a brittle material pressed with 20 to 50 times its tensile strength when no compressive strength is known.
- `gear_rating` on a face wider than 40 modules or two pitch diameters, and `cfd_pipe_flow` for a liquid
  past 50 m/s, give `valid_range_ok: null`.
- Trusted where they were not: `plate_check` with a `poisson` other than 0.3, which it now applies;
  `fsi_plate_deflection` of a cantilever up to a deflection of 0.2 of its length; `bar_impact` past yield
  with a `tangent_mpa`; `molding_screen` for a thick wall or a short shot, which stay as warnings.
- `cost_estimate` and `slice_gcode_submit` return `valid_range_ok`. The `material` of the slicing tools
  defaults to none, taken as PLA.

### Fixed

- **File paths that start with `~`.** `save_document`, `export_shape` and the other tools that take a file or
  folder wrote `~/box.step` into a folder named `~` under the server's working directory, and reported success.
  `~` is now the home folder, and results give the full path, for a relative path too. A session transcript
  still links that full path to the file an earlier step wrote. Files saved before are in that `~` folder.
  Reported by hendryyeh. (#624)
- **Diverged OpenFOAM solves.** A solve whose residuals turned nan went on for hours as "running",
  and one that then ended by itself could come back `ok: true`. It is now stopped at once, natively, in WSL,
  in the VM and in the container, and the job is `ok: false` with a `reason` that says at what simulated time.
- **Injection fill on other meshes.** `molding_fill_submit` with openInjMoldSim diverged at `nx=40`, and its
  packing run on most meshes but the default one. The case cooled the outlet like a mould wall, and the air
  there overheated, by hundreds of kelvin on the default mesh as well. The outlet no longer cools. On the
  default mesh the shrinkage and the temperature difference through the wall move by about 1 %.
- **Front of a prepared fill.** `molding_fill_submit` on a prepared openInjMoldSim case took any `nx`, and 60 where
  the case did not tell its own, and put the reported front in the wrong place. A contradicting `nx` is now
  refused, and where none is known the front's place is left out, with a warning. The gate never depended on it.
- **Warpage from a cooling solve.** `molding_warpage_submit` with a `cooling_case_dir` took the case's mesh as
  60x8 cells unless `cooling_nx` and `cooling_ny` said otherwise, and gave half the warp for a 60x16 case. It
  now reads the mesh from the case, and refuses counts that contradict it. A 3-D case, or one without a
  plain `blockMeshDict`, needs them; one of several blocks is refused. `molding_fill_submit` on a prepared
  case also takes the cells along the flow from it.
- **Solver images.** The heavy CI lanes ran an image from before MuJoCo, Exudyn and NGSolve, and installed them at
  run time. They now run `ankusdrive-heavy` and `ankusdrive-solvers:full` `sha-bcb3e18`, which have what they
  should, and install nothing. The agent panel is on the same image, with Exudyn and NGSolve in both arms. A new
  solver version in `pyproject.toml` now rebuilds the images.
- **Cooling in a channel.** `cht_graetz_submit` gave no Nusselt number when the wall was colder than
  the fluid.
- **Tolerances.** `suggest_loosening` reported success, with an infinite Cpk, for a chain that
  missed its limits by its nominal sizes alone. `tolerance_stackup`, `tolerance_cost_check` and `fit_check`
  took limits of size (50.1 and 49.9 on 50) as deviations without a word. They now mark the answer not
  trusted, and `suggest_loosening` refuses them.
- **GD&T bonus.** `gdt_check` added `mmc_bonus` to controls that have none, and passed a runout of 0.08 in a
  zone of 0.05. It and `add_gdt_callout` now refuse a bonus on circularity, cylindricity, concentricity,
  runout and profile (ASME Y14.5), and `fai_report` does not count one already on a drawing. From
  `gdt_check`, a flatness or straightness that passes only by its bonus gets `pass: null`: a feature of size
  has the bonus, a surface has none. `fai_report` passes it as the drawing states it, with a note.
- **RFQ prices of tiny parts.** The quantity breaks of `release_package` were rounded to four decimals, so a
  1 mm3 part had free material and a unit price of three digits.
- **Units of material cards.** A property given in GPa, µm/m/K or kJ/kg/K was read as if it were in
  MPa, m/m/K or J/kg/K by the tools that take a material's name, a factor of 1000 to a million.
  FreeCAD's own Graphite card has its modulus a thousand times too low, and is corrected.
  A unit is now read in any usual spelling (`g/cm3`, `g/cc`, `kJ/(kg*K)`, `W/mK`, `kN/mm^2`, `°C`, `K^-1`), on a card or in an
  argument such as `c_p`. One that is unknown, or of another quantity, is refused by name; it was taken as the
  property's own unit. `material_select` and `material_list` count such a value as missing and say so in `warnings`.
- **Flow through a round bore.** `cfd_internal_flow_submit` with a `body` could start its mesh from a point
  on the bore's axis, exactly on an edge between cells, where the mesher stopped on ARM Linux. The
  point now keeps off the cell faces.
- **Drag of a half sphere.** `cfd_body_drag` gave `hemisphere_open_back` the drag of a parachute, 1.42,
  where the dome faces the wind and has 0.38. `hemisphere_open_front` is new and has the 1.42. The old name says so in
  its `warnings`, for scripts that meant the parachute.
- **Fine threads.** `bolted_joint_check` and `recommended_preload` gave a fine thread the stress area of
  the coarse one, 7 % low for M8x1. The pitch is now read from the name. One coarser than the size's
  standard pitch, or finer than 1/44 of its diameter (1/100 for a pitch of 1 mm or more), is refused or not
  trusted; any between them is taken as given.
- **Roller chains.** `chain_drive` rated drives that the rollers limit, at high speed, 1.7 times too
  high, and No. 41 chain up to 5 times. The constants are now those of the American Chain
  Association's rating. A 12.7 mm pitch without `chain_number` is rated as No. 40 with a warning, and is
  `valid_range_ok: null` for a load the light No. 41 of that pitch would not carry.
- **Warpage by resin.** `molding_warpage_submit` with a `material` used the same modulus, Poisson's
  ratio and expansion for every resin. It now uses the card's.
- **Random vibration of lightly damped parts.** `random_vibration` of a modal run counted the flanks of a resonance too
  heavily above a Q of about 100 000: 7 % too much there, four times at ten million.
- **A negative force** in `fem_add_constraint` lost its sign. It now pushes the other way, so a saved
  script that relied on the old behaviour changes its answer.

## [0.8.0] — 2026-12-26

This release is about whether the solver tools give the right answer. An audit put
off-design engineering questions to every solver family through the MCP server and
checked the replies against independent references. Many tools with green tests gave
confident wrong answers: they had only ever been asked the textbook case their deck was
written for. The faults are fixed, mechanism dynamics has a new engine, and two
evaluations now guard the result ([the audit](docs/SOLVER_AUDIT.md)). Some defaults and
refusals changed; read the "Changed" list before upgrading.

### Added

- `tests/solver_bench/`: engineering questions with independent references, asked
  through the real MCP server. Free. Runs on the heavy CI lane, where a missing solver
  fails it.
- `tests/solver_panel/`: 18 analysis tasks for the same agent with the solvers and a
  shell, with those plus AnkusDrive, and with AnkusDrive alone. Reports pass rate, cost,
  time, tokens and which solvers each run used.
- `mechanism_simulate_submit` runs on MuJoCo: closed loops, real CAD masses and
  inertias, springs, stops, friction, time-varying and saturating drives, gears, contact
  between links, joint and pin reactions. Its gates check loop closure, energy and the
  time step.
- `impact_dynamics_submit` solves an elastic drop itself, in seconds rather than
  minutes, and follows the part until it leaves the floor.
- `solve_deck_submit` runs a CalculiX, Elmer, OpenFOAM or SU2 deck the caller wrote. It starts
  only the solver's own programs, refuses code inside an OpenFOAM or Elmer deck, and holds a
  CalculiX `*INCLUDE` or an SU2 config's file names to the case (neither loads deck-supplied code
  of its own), unless `ANKUSDRIVE_ALLOW_RUN_SCRIPT` is on.
- `body_conduction_submit`: heat, DC current and electrostatics on one or more CAD
  solids, each with its own material, steady or transient.
- `acoustic_fem_submit kind='body'`: eigenfrequencies of a CAD air volume.
- `mechanism_flex_submit`: mechanisms with links that bend, on Exudyn (the `mbd_flex` extra).
  Takes the links and joints of `mechanism_simulate_submit`. Returns stress, tip deflection,
  ringing after a move, how far the motion strays from the rigid one, natural frequencies, and
  how near a link comes to buckling.
- `em_cavity_modes_submit`: resonances of a CAD cavity with their Q from wall and dielectric
  loss, symmetry planes, degenerate modes kept, layers of elements at sharp metal edges. NGSolve,
  the new `em` extra.
- `em_magnetostatic_submit`: coils, saturating iron and permanent magnets on CAD solids: B,
  force, torque, flux, inductance and energy, in open space without an air box, each with its own
  error. Named steels carry the source of their B-H curve.
- FEM: `fem_add_constraint` kinds `bolt_preload` (tightened first, then locked, so the bolt force
  follows the load as in a real joint), `bearing` (a pin's push on a hole), `spring` (elastic
  support) and `tie` (joins parts that contact keeps apart). Results give each bolt's force before
  and after the load and the force across each contact. `fem_solve` takes `contacts`, so a bolted
  joint is one call. A run in which a contact slips, or parts end up inside each other, says so or
  is refused.
- `access_check`: whether a key, driver, socket or wrench reaches each screw and can turn it,
  whether the screw goes in, which way a part comes out, and room for a hand. It names what blocks
  and by how much.
- Solver panel: twelve harder tasks (`--tasks H`), five graded by analysing the submitted design
  again and two that cannot be met as asked. Several models in one run; the report gives a pass
  rate with an interval, and the cost per correct answer, per task set, model and arm.
- `fem_solve`: a static, modal or buckling study of a part in one call, solved on two
  meshes, with how much the answer moved between them.
- FEM: several bodies and materials in one mesh, bonded or in contact; gravity,
  centrifugal and remote loads; reactions; principal and component stresses;
  prestressed modes.
- Topology optimisation of a real part (`body`, `fixed_faces`, loads in newtons, load
  cases). Integer, step and list variables in `optimize_submit`.
- `dfm_check` screens a part for FDM, SLA and SLS: overhangs, bridges, supports, sealed
  voids and the best way up.
- `mechanism_kinematics` returns how far a four-bar's crank can turn.

### Changed

- An argument a tool does not take is an error that names the nearest one. It used to be
  dropped, and the answer looked complete.
- FEM meshes use quadratic tetrahedra by default. Linear ones made a column buckle at
  2.7 times its real load.
- FEM meshes are optimised after they are made. As FreeCAD leaves Gmsh, a plain
  100 x 20 x 2 mm strip and most blocks with a small bore stopped CalculiX with
  "nonpositive jacobian".
- `fem_add_constraint` refuses a value its kind ignores, a missing one, and a displacement
  that holds nothing. A moment on a `force` was dropped.
- A part its supports do not hold fully solves with a warning: its displacement is drift.
- `job_status` and `job_result` wait for the job, up to `wait_s` (45 s unless told
  otherwise, 55 at most; 0 answers at once). An agent used to spend 40 to 60 calls on one solve.
- A CalculiX deck with several materials is written in seconds. FreeCAD took 100 s for
  60,000 nodes, and past 120 s the client gave up and the open document was lost.
- `fem_mesh` called again replaces the mesh and keeps its refinements. It used to add a
  second one, which `fem_run` then refused.
- `fem_cantilever_demo` moved from the `fem` toolset to `simulation`.
- FEM temperatures are in Celsius. A bare number used to be read as kelvin.
- `cfd_*_flow_submit` with a `case_dir` runs only OpenFOAM's or SU2's own programs, and
  OpenFOAM's `#calc`, `coded`, `systemCall` and libraries of the case's own (however it
  names them: another `-case`, an include, a linked folder, or a plain library name the linker
  would resolve from a user library directory) are off unless `ANKUSDRIVE_ALLOW_RUN_SCRIPT`
  is on. The same for Elmer (MATC file calls, Lua, a library a deck names, a shell command a deck
  reaches through `Mesh Command` or `Solver Input File`, and a mesh, restart, results directory or
  output file it points outside the case). An SU2 config may name files — a mesh, a
  restart, results, `CONFIG_LIST` sub-configs — only inside the case; like CalculiX, SU2 loads no
  deck-supplied code of its own. `application` used to run any program.
- PyBullet is gone; the `mbd` extra installs MuJoCo, which has wheels for every platform.
- `drop_impact` counts the part's own weight: G = 1 + h/d.
- `em_conduction_submit` is replaced by `body_conduction_submit physics='current'`.
- `molding_warpage_submit` refuses a part with walls in several directions unless told
  which faces are hot.
- `molding_fill_submit` answers from a lubrication-front equation in under a second. The
  two-phase solve runs on request.
- A performance contract refuses keys it does not know.

### Fixed

- **Parts that touch in contact.** A support or load on one part also held or loaded the other
  where their edges meet, so a contact could miss a third of its force. A force on a face with
  round edges came out up to 1% short.
- **Forces left unscaled in silence.** The rescaling that cancels that 1% loss is skipped when a
  deck's force cards don't line up with the applied loads — the right fallback, so nothing is
  ever mis-scaled, but until now it passed without a word. A run that hits it now reports the
  possible shortfall as a warning.
- **Mechanisms.** The bending moment of a joint on a part that also carries a loop closure was
  wrong: 5.9 N·m for 2.4 on a slider-crank's guide.
- **Stale answers.** A solve was reused when only the position of a hole, the mesh order or
  the contents of a case file had changed. The key now covers everything a solve reads.
- **Structural.** Buckling factors were wrong above about 1.4 times the critical load;
  thermal loads were left out of static runs, and tension out of modal ones; contact broke
  equilibrium on the CalculiX 2.23 that FreeCAD 1.1 bundles, and is solved another way there
  now; mode shapes were reported as stress.
- **CalculiX's threads.** Its multi-threaded equation solver gave a wrong stress field in 9 of
  700 identical runs, with exit code 0. It now runs on one thread. Set
  `CCX_NPROC_EQUATION_SOLVER` if your build uses another solver.
- **CFD.** Internal pressure drop was twice the mean pressure instead of the difference
  between the openings; an elbow could be meshed outside the pipe; a laminar solve at a
  turbulent Reynolds number was trusted.
- **Heat and electromagnetics.** The first time step was reported as the last; radiation
  ignored the gap between plates, and the dielectric in a waveguide was ignored.
- **Optimisation.** The optimiser returned designs that broke the limit, and claimed
  proof without an error band; topology lost its volume constraint at real loads.
- **Granular.** Hopper flow was less than half the measured correlation.
- **Manufacturing.** Holes were lost from sheet-metal flat patterns; wall thickness added up
  every wall a ray crossed; every process was judged by moulding rules; the CNC verdict
  changed when the part was turned.
- **Acoustics, optics and moulding.** Radiated power came from a 12-triangle mesh; light in
  a pipe was lost after its first reflections; warpage used the whole part's height as
  its wall.
- Pip-installed solvers were not found by the FreeCAD worker, so the tools that need them
  refused on machines that had them.

## [0.7.0] — 2026-12-22

0.7.0 splits AnkusDrive in two. The engineering math that never needed FreeCAD (the
hand calculations, manufacturing checks, and materials and standards data) now lives
in its own package, `ankusdrive-analysis`, first released as 0.1.0 just ahead of this
one. It runs as an MCP server of its own, `ankusdrive-analysis mcp`, on a machine with
no FreeCAD at all. `ankusdrive` pins it exactly, so `pip install ankusdrive` (and the
Claude Desktop bundle) pulls it in, and an existing setup needs no change: every tool
keeps its name, parameters and answers, and `ankusdrive.analysis` still imports. The
one visible difference is the order of the tools in `tools/list`. A git checkout now
installs both packages, with `pip install -e packages/ankusdrive-analysis -e .`.

The split is what lets analysis start from a STEP file instead of a FreeCAD document.
A new sidecar format, `ankusdrive.sidecar/1`, carries what STEP leaves out (materials
per body, named face regions, loads, constraints, requirements) and is locked to its
STEP file by hash. `step_open` and `step_check` open a STEP file with its sidecar and
bind every body and region, or refuse with the reason rather than guess, and FEM
constraints can name faces by region. Alongside it: `mirrored` makes the opposite-hand
version of any solid, imported STEP parts included; a FreeCAD workbench for the Addon
Manager; a worked multi-agent assembly example; three modeling fixes (a second
`through="wall"` pocket, a second `merge_assembly`, `check_shape` on a Body that is
one solid); and a solver image that takes Ubuntu's security updates.
It also fixes three faults that made FEM peak stress read low without saying so: a
probe on a curved face missed most of its nodes, mesh refinement now actually
remeshes, and results warn when the mesh is too coarse at the peak.

### Added

- An A/B panel, `tests/ab_panel/`: 26 CAD and analysis tasks for the same agent with
  and without AnkusDrive, graded from the exported files by CadQuery rather than by
  AnkusDrive's own tools. The runner gives each trial a container that can reach only
  the Claude API, and a spend cap is required. The grader's self-test runs in CI.
  (#601)
- The release workflows publish `ankusdrive-analysis` before `ankusdrive`. It gets
  its own `analysis-vA.B.C` tags and its own MCP Registry listing,
  `io.github.gchen19/ankusdrive-analysis`, from `packages/ankusdrive-analysis/server.json`.
  `scripts/prepare_release.py X.Y.Z --analysis A.B.C` bumps both packages and the
  exact pin together, and it refuses an `ankusdrive` release whose pin is a `.dev`
  version. On merge, `release-tag.yml` tags and publishes the analysis package
  first, and `publish.yml` holds the `ankusdrive` upload until PyPI has the exact
  pinned version. Nothing is released by this change. (#573)
- STEP round-trip tests: the eval panel's six parts are built natively, exported to
  STEP with a sidecar measured before the export, and opened again through
  `step_open` and the analysis server's `step_check`. Mass properties and every
  face (bound by fingerprint) must come back unchanged, and an L-bracket's static
  FEM run from the STEP file, with faces named by sidecar region, must match the
  native run. A STEP-in eval scenario, `step_in_bracket_fem`, is replayed free on
  every CI run but stays out of the paid panel unless `SCENARIOS` names it
  (#573, step 6).
- `step_check` in `ankusdrive-analysis mcp`: open the STEP file a sidecar names with a
  geometry backend, bind it as `step_open` does, measure each body's volume and mass
  and the clearance between bodies and from regions to other bodies, and judge the
  requirements those answer (FEM ones stay unanswered). `ankusdrive` now registers
  its FreeCAD backend under the `ankusdrive_analysis.backends` entry point; it runs
  a FreeCAD worker of its own. The provisional backend protocol drops the FEM, DFM
  and interference methods until a backend implements them. (#573, step 5)
- `step_open`: open a STEP file with its `ankusdrive.sidecar/1` sidecar. It checks the
  file's hash, binds every body by volume and centroid and every region to exactly
  the faces it declares, and refuses the whole open, with the stage and the
  problems, rather than guess. Each body becomes an object with a handle at the
  file's own coordinates, and `{"region": name}` works as a face ref in
  `fem_add_constraint`, found again by tag as a tag ref is. The journal hashes the
  STEP file as well as the sidecar. In the `core` family. (#573, step 5)
- `ankusdrive-analysis mcp`, an MCP server of its own for the analysis package, that
  runs with no FreeCAD. It serves the 43 hand calculations and manufacturing checks
  that need no geometry, with the names, parameters, descriptions and answers they
  have in `ankusdrive`; `sidecar_check` and `sidecar_requirements` for the sidecar
  format; and `geometry_backends`, which lists the packages that can open STEP files
  for it, found through the `ankusdrive_analysis.backends` entry point. None ships
  yet. (#573, step 4)
- The analysis sidecar format, `ankusdrive.sidecar/1`, in `ankusdrive-analysis`: a
  JSON file beside a STEP export that names what STEP leaves out (materials per
  body, face regions, loads, constraints, requirements) and is locked to its STEP
  file by SHA-256. It comes with a JSON Schema, a stdlib validator, and the binding
  rules: bodies by volume and centroid, listed faces by STEP id and fingerprint
  together, rule regions by an exact count, and a refusal with the near misses
  whenever a name fits no face or more than one. Spec in `docs/SIDECAR.md`, a
  generated example block in `packages/ankusdrive-analysis/examples/sidecar/`. No
  tool reads it yet (#573, step 3).
- `examples/multi_agent_assembly/`: a worked multi-agent build of a six-part NEMA 17
  drive end. A lead agent writes the contract, six builder agents each build one
  part in their own context, and the lead merges and gates the result. It ships
  every logged call, a replay that rebuilds the run without an LLM, and the
  measured context per agent against one agent doing everything. (#563)
- A FreeCAD workbench for AnkusDrive, `freecad-addon/`, for FreeCAD's Addon Manager.
  It has three commands. **Check setup** finds the `ankusdrive` program and runs
  `ankusdrive doctor` against the FreeCAD it is open in. **Connect an AI app** shows
  the entry for Claude Desktop, Claude Code or Cursor with this FreeCAD's
  `freecadcmd` filled in, and can write it to the app's config file after saving a
  copy of the old one. **AnkusDrive website** opens the docs. It needs no Python
  packages, and `scripts/publish-freecad-addon.sh` publishes it to the
  `freecad-addon` branch, which is what the Addon Manager installs. It was tested
  through the Addon Manager in FreeCAD 1.1.3; the screenshots are in
  `docs/freecad-addon/`. Until it is in FreeCAD's addon index, add it in the Addon
  Manager as a custom repository. (#571)
- The FreeCAD workbench's **Connect an AI app** dialog warns, in the dialog itself,
  that the AI app uses AnkusDrive with the user's full permissions and that its
  approval prompt is the check, as FreeCAD's addon index now requires of AI addons.
  Workbench 0.1.1; tested in FreeCAD 26.3, screenshots in `docs/freecad-addon/`. (#571)

### Changed

- `mirrored` makes the opposite-hand version of any solid, imported STEP parts and
  whole Bodies included, as a new solid that leaves the source as it is. It used to
  take only a PartDesign feature inside a Body, and no other tool could reflect a
  part. `offset` moves a named plane, so `plane="YZ", offset=40` mirrors about X = 40.
  Mirroring a feature inside a Body is unchanged. (#603)
- The 43 hand calculations and manufacturing checks that need no geometry are now
  written once, in `ankusdrive-analysis` (`ankusdrive_analysis/mcp_tools.py`).
  `ankusdrive mcp` registers them from there and still runs each through its FreeCAD
  worker, so names, parameters, descriptions, answers and the journal are unchanged;
  `ankusdrive-analysis mcp` runs the same functions in-process. They now come one
  after another in `ankusdrive`'s tools/list. Code that read the tools from
  `mcp_server.py` by `ast` (the replay exporter, the static tests) reads both files
  through `ankusdrive/tool_sources.py`. (#573, step 5)
- The heavy-solver CI lanes now run the images built with the security updates from
  #588 and the setuptools fix from #594: `ankusdrive-heavy` and
  `ankusdrive-solvers:full`, both `sha-ed84659`, pinned by digest in
  `heavy-solves.yml`.
- The repository is now a uv workspace with a second, still empty package,
  `packages/ankusdrive-analysis`, the first step of splitting the CAD-neutral
  analysis layer out of the FreeCAD server. Nothing installs or imports it yet; the
  FreeCAD worker can already find it from a git checkout, where FreeCAD's Python
  cannot read an editable install. (#573)
- The pure-Python analysis modules (`ankusdrive/analysis/`, all but `fsi_case`) and
  `ankusdrive/sheetmetal.py` moved into `ankusdrive-analysis`, import name
  `ankusdrive_analysis`, together with the materials and standards corpora.
  `ankusdrive.analysis.X` and `ankusdrive.sheetmetal` still work and are the same
  module objects as the new ones, and no tool changed. `ankusdrive` now depends on
  `ankusdrive-analysis` at an exact version, 0.1.0 for this release, which `pip`
  installs from PyPI. From a clone, install both with
  `pip install -e packages/ankusdrive-analysis -e .`. (#573)
- The PyPI, MCP registry, Smithery and Claude Desktop bundle listings now give
  [www.ankusdrive.com](https://www.ankusdrive.com) as the project homepage, and the
  README links to it. (#561)
- When `render_photoreal` through the Render add-on writes no image, the error now
  ends with the renderer's own last lines and its exit code, in place of a pointer
  to a FreeCAD report log that a headless run never shows. (#560)
- `open_document` returns a handle with every object it lists, so an opened or imported
  part goes straight into the next call. It used to return names only, which the other
  tools refuse until `register_handle` is called on each. (#604)

### Fixed

- `fem_mesh`, `fem_mesh_refinement` and `fem_cantilever_demo` raise an error, with
  Gmsh's message, when Gmsh fails. FreeCAD keeps the old mesh in that case, so a failed
  refinement was reported as done and the solve ran on the unrefined mesh. A failed
  refinement leaves the mesh and its earlier refinements as they were. (#606)
- FEM stress at a peak, three faults that made it read low without saying so. (#605)
  - `fem_result_probe` on a curved face looked at a fraction of its nodes, usually not
    the most stressed one: the solver's file rounds coordinates, and the lookup did not
    allow for it. On a 5 mm fillet it reported 69.8 MPa where the same results hold 76.4.
  - `fem_mesh_refinement` noted the refinement and left the mesh as it was. It now meshes
    again, returns the new `nodes` and `tets`, goes below the mesh's `min_length` when
    asked to, and takes effect on a face that was refined before.
  - `fem_results` and `fem_result_probe` return `warnings` when the mesh is too coarse at
    the peak to trust the stress, or its elements there are linear.
- `step_open`, given a STEP file that has no sidecar, now says to use `open_document`,
  in its description and in a `hint` on every sidecar refusal. It used to answer with
  JSON and schema errors only, and in the A/B panel's pilot agents took those as
  instructions and wrote sidecars by hand. (#602)
- **The heavy image's real setuptools is patched, and the `optics_gpl` extra no
  longer holds setuptools back.** The driver venv, FreeCAD's Python and Blender's
  Python shipped setuptools 80.x, with CVE-2026-59890 and GHSA-xmj3-9gf7-h52w; all
  three now take `>=84.1.0`. The venv was stuck because `optics_gpl` pinned
  `setuptools<81` to keep KrakenOS's `import pkg_resources` working. KrakenOS never
  uses that module, so the runner now supplies an empty one when none is installed,
  and installing the extra no longer downgrades setuptools. (#594)
- **The published solver image now takes Ubuntu security updates.** Its runtime stage
  installed packages on whatever the `ubuntu:24.04` tag carried, and the registry
  cache kept that layer through the monthly rebuild, so the image shipped glibc
  2.39-0ubuntu8.12 with a privilege-escalation fix (8.13) already published. The
  stage now runs `apt-get upgrade`, and the scheduled build rebuilds it. Three setuptools
  advisories (CVE-2025-47273, CVE-2026-59890, GHSA-xmj3-9gf7-h52w) that trivy reads
  from pip's bundled SBOM are waived in `.trivyignore.yaml`, for that package only, each with its reason and an
  expiry: pip does not ship the vulnerable modules. Ubuntu's own `python3-setuptools`
  does, and takes its fixes from the upgrade.

- **The heavy CI image is scanned, and takes security updates too.** Only the slim
  amd64 image was ever scanned. `ankusdrive-heavy`, and both images' arm64 builds, now
  go through the same secret and CVE gate, each under its own code-scanning category.
  The heavy image upgrades its Ubuntu packages and the fixable CVEs in the Python
  packages FreeCAD and Blender bundle (three critical), and no longer ships a pip cache.
  `docs/CONTAINER_SUBSTRATE.md` now says what the scan reports, which image each
  kernel-header finding belongs to, and that the kernel to patch is the host's.

- **A second `through="wall"` pocket in a Body no longer fails.** After the first
  pocket, FreeCAD hands back the Body's shape as a compound wrapping one solid, and
  the wall-depth probe read its `CenterOfMass`, which a compound does not have. The
  call failed with `'Part.Compound' object has no attribute 'CenterOfMass'` and was
  rolled back. `hole` with `through="wall"` shares the probe. The probe now takes the
  centroid from the solids
  ([#564](https://github.com/gchen19/AnkusDrive/issues/564)).
- **`merge_assembly` works a second time in the same session.** The first merge's
  links counted as users of each part's Body, even though they live in the assembly's
  document, so the second merge treated the Body as consumed and linked the file's
  last feature instead. It failed with `child has no published interface ... (has [])`.
  Only users in a part's own document now count, which also keeps an open assembly
  from changing what `export_shape` picks in a part file
  ([#565](https://github.com/gchen19/AnkusDrive/issues/565)).
- **`check_shape` calls a Body that is one solid a `Solid`.** FreeCAD hands back a
  Body's shape as a compound wrapping its one solid after a pocket or fillet, and
  `check_shape` reported that raw type, `Compound`, which reads as several bodies. A
  compound that holds one solid and nothing else now reports `shape_type: "Solid"`,
  with the raw type in a new `wrapped_in` key. A compound of two or more solids still
  reports `Compound` ([#566](https://github.com/gchen19/AnkusDrive/issues/566)).

## [0.6.0] — 2026-12-09

0.6.0 is the release where AnkusDrive stops being lenient. It finishes the rename by
deleting the DriftPin shims, turns arbitrary code execution off unless you ask for it,
and makes a failed call leave nothing behind: the worker rolls it back, says what kind
of failure it was, and a replay now checks the shapes each step built, not just the
numbers it returned. It also runs on mcp 2.x and supports FreeCAD 26.3 alongside
1.1.x. Three of these changes can break an existing setup; the paragraphs below say
which and how to keep the old behaviour.

0.6.0 deletes the DriftPin rename shims, as 0.5.0 promised. The old command, the
`DRIFTPIN_*` environment variables, the old config file and the old solver directory
are no longer read. Each of those now fails silently on a machine that never
migrated, so `ankusdrive doctor` names every one it finds and says how to move it.
The `DP_*` document properties are the exception and keep working: they live inside
users' saved parts, and dropping them without a document migration would make an
annotated part read back as a bare solid.

0.6.0 also turns the `run_script` tool **off by default** for pip, pipx, uvx and clone
installs, as the Claude Desktop extension already was. If your agent relies on it, set
`ANKUSDRIVE_ALLOW_RUN_SCRIPT=true` in the MCP server's environment, or
`allow_run_script = "true"` in `config.toml`, and restart the server.

0.6.0 also sends renders as MCP image content instead of base64 text, so the model
sees the picture and stops paying for a string it cannot read. A client or script that
parses `png_base64` out of the JSON can set `ANKUSDRIVE_IMAGE_RESULTS=base64` to keep
the old shape.

### Removed

- The `driftpin` console script and `ankusdrive/_legacy_cli.py`. Use `ankusdrive`,
  and point MCP host configs, scripts and aliases at it [#519](https://github.com/gchen19/AnkusDrive/issues/519).
- `DRIFTPIN_*` environment variables are no longer promoted to `ANKUSDRIVE_*` at
  import. A leftover one is simply unset [#519](https://github.com/gchen19/AnkusDrive/issues/519).
- `~/.config/driftpin/config.toml` and `%APPDATA%\driftpin\config.toml` are no
  longer read. Move the file to the `ankusdrive` directory [#519](https://github.com/gchen19/AnkusDrive/issues/519).
- Solvers under a `DriftPin/solvers` directory are no longer discovered on Windows
  or macOS. Move them to `AnkusDrive/solvers` or re-run the solver installer [#519](https://github.com/gchen19/AnkusDrive/issues/519).

### Changed

- **A failed tool call says what kind of failure it was.** The error text keeps its
  first line exactly as before (`Error executing tool <name>: <message>`) and adds a
  last line of JSON, `{"error": {code, message, retryable, hint, tool, type}}`, on
  both SDK lines. `code` is one of a fixed list in `ankusdrive/tool_errors.py`
  (`invalid_arguments`, `invalid_value`, `unknown_handle`, `no_document`,
  `geometry_failed`, `outcome_unknown`, `worker_unavailable`, `workspace_pool_full`
  and others), `retryable` is true only when the same call may succeed if sent again,
  and `hint` names the AnkusDrive tool to use next. A call the worker rolled back says
  `rolled_back: true`, so the agent knows the model is as it was. A FreeCAD that
  cannot be launched now reads as `worker_unavailable` rather than a bare
  `FileNotFoundError`. The session journal records the code as `error_code` on each
  failed call, and the release ledger carries it. Tool descriptions are unchanged.
  (review item 11)
- **Renders come back as images, not base64 text.** `render_view`, `render_views`,
  `render_fem_results`, `render_photoreal` and `render_job` used to put each PNG in
  the JSON as `png_base64`, which the model paid for in full as text it could not
  look at (tens of thousands of characters for a 512x512 preview). Each PNG now goes
  back as an MCP image content block, after a text block holding the same JSON with
  `png_base64` replaced by `image`, the PNG's position among the image blocks
  (`render_views` numbers one per view). Results without a PNG are unchanged. Set
  `ANKUSDRIVE_IMAGE_RESULTS=base64` (or `image_results = "base64"` in `config.toml`)
  to get the old JSON back; any other value stops the server from starting. The
  Python functions and the session journal still carry `png_base64`, and the
  journal's `result_digest` is over the PNG the client received. `setup_status` and
  `ankusdrive doctor` report the mode. (review item 10)
- **`run_script` is off unless you turn it on, in every install.** An unset
  `ANKUSDRIVE_ALLOW_RUN_SCRIPT` used to mean allowed for pip, pipx, uvx and clone
  installs. It now means off, so the tool is not offered and the worker refuses agent
  code. The tool runs arbitrary Python with full file and process access, so a single
  prompt-injected instruction could use it; FreeCAD's Addons "AI Agents" rules also
  expect code execution to be opt-in. `true`/`false` behave as before, a typo still
  stops the server from starting, and `setup_status` and `ankusdrive doctor` say how to
  turn it on. Your own `ankusdrive run script.py`, feature templates and other
  package-internal callers are not affected. A session transcript that used
  `run_script` now needs the switch on to replay that step, and says so
  ([#378](https://github.com/gchen19/AnkusDrive/issues/378)).
- **`strict=True` failures no longer keep the degenerate object.** `boolean_op`,
  `pocket` and `hole` used to leave the object they built in the document "for
  inspection" when strict raised; it is now rolled back with the rest of the failed
  call, so the document matches the session record. The error still carries the
  volumes; to look at the degenerate result, repeat the call without `strict`.
- `ankusdrive doctor` reports, as `IGNORED`, each `DRIFTPIN_*` variable still set,
  a pre-rename config file, a pre-rename solver directory that still exists, and a
  `driftpin` command still on `PATH`, each with its fix. `--json` carries them under
  `config` as `legacy_env`, `legacy_config`, `legacy_solver_dirs` and
  `legacy_command`. Two of those keys existed in 0.5 with another shape:
  `legacy_env` was a list of names and is now a list of `{name, new, new_set}`
  objects, and `legacy_config` was a bool and is now the old file's path or `null`
  [#519](https://github.com/gchen19/AnkusDrive/issues/519).
- **The MCP server runs on mcp 2.x.** The `mcp` pin is now `>=1.10,<3` (was `<2`),
  so a fresh install resolves the current SDK instead of being held on 1.x. The
  server takes `MCPServer` on 2.x and `FastMCP` on 1.x from one compatibility
  module. Tool names, titles, annotations and schemas are identical on both lines,
  and so is the text of a failed call: mcp 2.x would otherwise send only
  `Error executing tool <name>` and drop the message that says what went wrong. On
  2.x, sync tools run in a worker thread, so calls to different workspaces now
  execute at the same time instead of one after another
  ([#516](https://github.com/gchen19/AnkusDrive/issues/516)).
- **A plain plate is no longer refused by `sheet_unfold`.** A constant-thickness solid
  the sheet tools did not build is developed from its solid and labelled
  `source: "recovered_from_solid"`; only a solid with no planar face is still
  "not a sheet-metal part" ([#497](https://github.com/gchen19/AnkusDrive/issues/497)).
- **A release is not tagged while the slow lanes are red.** `release-tag.yml` now
  checks the latest completed `heavy-solves.yml` and `paid-evals.yml` runs on main
  and tags only if both succeeded. Re-run it from the Actions tab once they are
  green; `skip_release_gate` with a `skip_reason` overrides it, and the reason is
  logged.
- **The weekly paid evals gate harder.** Tool selection and M2 may drop 5 points
  from their baseline instead of 15 (tool selection at 96.8% now fails at 90%; it
  used to pass down to ~82%), never less than two standard errors of a run that
  size. Any miss in tool selection's `controls` cluster fails the run. The suites
  now run one after another instead of in parallel.

### Added

- **FreeCAD 26.3 is supported.** 1.1.x stays the reference version and runs the full
  suite on every PR; 26.3 is supported and tested weekly from the Linux AppImage in
  the new `freecad-weekly.yml` lane, alongside the 27.1 development builds (tested,
  not supported) and a 1.1.3 control. Windows and macOS on 26.3 are not tested yet,
  and 1.0 and older are not supported. The README has a supported-versions table. When
  several FreeCADs are installed, auto-discovery picks the newest; set
  `ANKUSDRIVE_FREECADCMD` to pin one
  ([#553](https://github.com/gchen19/AnkusDrive/pull/553),
  [#554](https://github.com/gchen19/AnkusDrive/pull/554)).
- **`visual_review`: an opt-in second opinion from Claude's vision.** It renders the
  standard views of a part and asks an independent Claude vision model, through the
  Anthropic API, whether they match the stated intent or the part's `declare_intent`
  contract, and returns `{matches_intent, confidence, observed_features,
  discrepancies, notes}` with the model and token usage. It is advisory and does not
  replace the geometric gates. It is off by default and sends nothing until you
  install the `review` extra and set `ANKUSDRIVE_VISUAL_REVIEW=1` plus an Anthropic
  key; PRIVACY.md says what is sent
  ([#509](https://github.com/gchen19/AnkusDrive/issues/509),
  [#513](https://github.com/gchen19/AnkusDrive/pull/513)).

- **A transcript can say why each step was made.** `note_rationale(rationale,
  req_ids=None, handle=None)` records the agent's reason for the change it is about
  to make and the requirements it serves. The journal attaches it to the next
  successful model change in that workspace as `rationale: {text, req_ids,
  noted_at}`; reads, plumbing and failed calls leave it waiting. The exported script
  prints it as `# Why:` and `# Requirements:` comments above that step, and both
  ledgers (the on-disk journal's and the one saved in a `.FCStd`) carry it. A note
  with `handle` is about an existing object and stays where it was made. It is one
  tool in the `intent` family, not optional arguments on every mutating tool: those
  would have added about 18k characters to the Claude Desktop bundle's tool list
  (over its budget) and about 35k to a full install. `ANKUSDRIVE_JOURNAL_REDACT`
  hashes the text and the ids.

- **A replay now fails when a step builds a different shape.** After each mutating
  call that succeeds, the worker fingerprints every shape the call built or changed:
  solid, shell, face, edge and vertex counts, volume, area, edge length, and a hash of
  the vertex positions. The journal keeps the fingerprints on the call's entry, and an
  exported script checks them with `s.geometry(...)` right after the call. A box
  moved, a hole drilled somewhere else, or a bar rebuilt in other proportions at the
  same volume used to pass a replay, because it compared only the numbers a tool
  returned. Tool results are unchanged: the fingerprints travel beside them. Both
  ledgers carry a `geometry_digest` per call. `ANKUSDRIVE_GEOMETRY_FINGERPRINT=0`
  records without them [#543](https://github.com/gchen19/AnkusDrive/pull/543).

- **A dollar cap on the paid evals.** `paid-evals.yml` stops a run once it has
  billed `spend_cap_usd` (default $5) at list price, metered per API call in
  `orchestration/spend_cap.py` (`ANKUSDRIVE_SPEND_CAP_USD`), so an `opus` dispatch
  can no longer bill ~40x the weekly run unnoticed. Tool selection's trials per case
  (`TOOL_SELECTION_TRIALS`) and toolsets are now dispatch inputs; the defaults are
  unchanged.

- **`open_document` imports STEP, IGES and BREP.** It used to open FreeCAD documents
  only; a STEP file died inside FreeCAD with "Invalid project file ... iostream
  error". An import keeps the assembly structure (one `App::Part` per level, one
  named leaf per part) and the reply gains an `imported` summary; the object listing
  is capped at `max_objects`, because a real assembly holds thousands. STL is
  refused by name ([#498](https://github.com/gchen19/AnkusDrive/issues/498)).
- **The sheet tools work on parts they did not build.** `sheet_unfold`,
  `sheet_flat_export` and `sheet_check` used to refuse any handle that did not come
  from `sheet_base`. A FreeCAD SheetMetal-addon body or an imported bracket is now
  developed from its solid: one skin is walked plane-bend-plane and unbent by rigid
  motions, so mitres, reliefs, slots and holes survive, and non-circular cut-outs
  reach the DXF. The addon's stored thickness and K-factor are read off the document
  without importing the addon. Each result carries `volume_gate` — at K = 0.5
  unfolding conserves volume, so the flat must hold the solid's material — and a
  part that fails it is reported, not developed quietly. All 12 sheet-metal parts of
  the OCP Discovery enclosure develop with a volume error under 0.06 %
  ([#497](https://github.com/gchen19/AnkusDrive/issues/497)).
- **A2plus assemblies open as assemblies.** A2plus keeps loose parts and constraint
  objects with no container, so no assembly tool could take one. `open_document`
  now groups the placed parts under a view container (in the open document only),
  reports it as `a2plus`, names the parts whose cached shape is invalid, and
  `bom_extract` identifies each part by the file it was imported from
  ([#497](https://github.com/gchen19/AnkusDrive/issues/497)).
- **Opt-in third-party fixtures.** `scripts/fetch-ocp-fixtures.sh` fetches two pinned,
  MIT-licensed Open Compute Project designs into a cache outside the repo; the tests
  that use them skip when it is absent. See
  [`docs/OCP_FIXTURES.md`](docs/OCP_FIXTURES.md)
  ([#497](https://github.com/gchen19/AnkusDrive/issues/497),
  [#498](https://github.com/gchen19/AnkusDrive/issues/498)).
- **Formal journal mode for design reviews.** `ANKUSDRIVE_JOURNAL_FORMAL=1` (or
  `journal_formal = true`), with `ANKUSDRIVE_JOURNAL_DIR`, makes the durable journal a
  record a review can cite: retention never deletes a session (by default ~50 MCP
  client restarts erased the history), every line is fsync'd, and a call the journal
  cannot record is refused before it runs — or, if the write fails after it ran, its
  result carries `journal_error` and the entry is written first once the journal
  recovers. `setup_status` / `ankusdrive doctor` report the journal's mode. The
  default journal behaves as before.
- **More reproducibility inputs in the record.** Each file a call opens
  (`open_document`, an `add_part` part file, an `stl_path`, …) is journaled with the
  SHA-256 of its content and listed with it under the transcript's Prerequisites; the
  environment header names the AnkusDrive git commit and a dirty flag when running
  from a clone; the worker's `version` (and its ready line, so the journal's worker
  line) reports the OCCT kernel FreeCAD links, which provenance drift now compares.
- **Recovered flat patterns are checked against the SheetMetal addon's own
  unfolder.** The addon unfolds 7 of the 12 Discovery parts headless; on those,
  blank area, flat size, outline length and every opening agree with
  `sheet_unfold`. It produces nothing for the other five, and on three parts it
  splits bend lines where AnkusDrive draws one. The addon's numbers are recorded in
  `tests/fixtures/`; AnkusDrive still does not import the addon
  ([#530](https://github.com/gchen19/AnkusDrive/issues/530)).

### Fixed

- **FEM solver setup works on FreeCAD 26.3.** 26.3 made CalculiX's geometric and
  material nonlinearity settings booleans, so every write of `"linear"` or
  `"nonlinear"` raised. Solver settings now accept either form on either version. The
  TechDraw template lookup also finds the 27.1 dev layout, and its error lists what it
  found ([#554](https://github.com/gchen19/AnkusDrive/pull/554)).

- **`interference_check` with `budget_s=0` checks nothing, on Windows too.** The
  budget was compared with a strict `>` on the wall clock, which on Windows ticks
  about every 16 ms, so a zero budget could read as "0.0 s spent, not over" and run
  one boolean before stopping. It now uses the monotonic clock and stops once the
  budget is reached.
- **A timed-out worker call no longer leaves the workspace answering the wrong
  question.** On a timeout the reader thread stayed blocked on the worker's stdout and
  the worker kept computing, so the next call could receive the late reply (`id
  mismatch`) while the leaked thread swallowed its own; both operations had run in
  FreeCAD but were journaled as failed, and the replay commented them out. Now a
  timeout, an out-of-turn reply or junk on stdout kills the worker's process tree and
  raises `WorkerTimeout` / `WorkerDesync` (subclasses of `WorkerDied`; the timeout is
  also a `TimeoutError`), whose message says the call's outcome is unknown and the
  workspace's documents are lost. The server drops that worker and the next call
  spawns a fresh one. The journal records such a call as `ok: null` with
  `outcome: "unknown"` (the only schema addition; absent on every other call) against
  the worker it killed; `session_transcript` / `journal_export` flag it as a GAP in
  the script header and at the step (new `outcome_unknown` key), and an attached
  `.FCStd` record lists it in `scope.outcome_unknown` / `outcome_unknown_earlier`.
- **The idle reaper killed workspaces in the middle of a call.** Idle time was counted
  from the start of the last call, so a call longer than `ANKUSDRIVE_WORKSPACE_IDLE_S`
  (900 s; `open_document` allows 7200 s) was reaped when another workspace spawned. A
  workspace with a call in flight is never reaped now, and idle time counts from the
  end of the last call.
- **Concurrent calls to one workspace were journaled in the wrong order.** `seq` was
  assigned when a tool call started, but calls queue on the worker afterwards, so two
  overlapping calls could be recorded, exported and replayed in the reverse of the
  order the worker ran them. `seq` is now taken when the call's first request holds
  the worker's call lock; sequential sessions number exactly as before.
  `tests/test_mcp_concurrency.py`, which guards this area, now runs in `run_all.sh`,
  `run_all.ps1` and (its FreeCAD-free fake-worker tier) the fast checks.
- **A failed call no longer leaves half its work behind.** Handlers raise wherever
  they find a problem, often after they have already added an object, registered a
  handle and hidden its inputs: `boolean_op(strict=True)` raised with its Cut built
  and both operands hidden, `pocket`/`hole` strict with the feature in the Body as
  its Tip. The journal, `session_transcript` and the provenance a saved `.FCStd`
  carries all leave a failed call out of the record, so the next call built on state
  the record never mentions, and a replay built a different part. The worker now
  rolls back every failed call that can change a document: objects it created,
  documents it opened, Body tips, visibility, the active document, and the handle
  registry with its counters, so the next handle is the one a replay hands out. The
  error says what was undone, in its message (the text the journal records) and as
  `rolled_back` on `WorkerError`. Read-only tools and the document/transaction
  plumbing are not snapshotted; a rollback inside `transaction_open` is part of the
  transaction, so `transaction_abort` still restores the state at its open.
- **A boolean the kernel could not compute is an error, not `volume: 0`.** FreeCAD
  records a failed recompute on the object's `State` and `recompute()` does not
  raise, so a fuse or common that failed returned `{volume: 0, removed_volume:
  <base>}` with no warning. A call whose newly created shape-bearing object is left
  `Invalid` now fails with `RecomputeFailed`, naming the object, its State and
  FreeCAD's message (`failed_objects` on `WorkerError`), and is rolled back. Sketches
  are exempt (a conflicting constraint is reported by `close_sketch`), as is
  `run_script`.
- **The provenance header recorded `run_script_allowed` backwards.** It read
  `bool(ANKUSDRIVE_ALLOW_RUN_SCRIPT)`, so a default install (code execution on)
  recorded `False` and `ANKUSDRIVE_ALLOW_RUN_SCRIPT=false` recorded `True`, and
  `allow_run_script` in config.toml was ignored. It now uses the same resolution as
  the server's switch; an invalid value records `null` plus `run_script_error`.
- **`dfm_check` on an assembly answers instead of timing out.** An assembly handle's
  shape is a compound of every placed part, and the screen runs three booleans per
  face against the whole of it: 23 s per face on the 52-part, 11,123-face OCP
  Discovery enclosure, so the call never returned. The handle is now refused at
  once, naming the assembly and the parts to pass one at a time, each with its own
  `pull_axis` and `process`. A container holding exactly one part is screened as that
  part. `moldability_check` and `optics_moldability_check` share the per-face
  routine and refuse the same way ([#529](https://github.com/gchen19/AnkusDrive/issues/529)).
- **`interference_check` moved directly placed parts twice.** A part held directly by
  an assembly (not through a Link) had its placement applied on top of a shape that
  already carried it. Every instance of an imported assembly is placed that way: four
  identical packages rotated 180° all landed on one spot and were reported as
  clashing, and real clashes were missed. The same double placement is fixed in the
  requirements gate's mass and centre-of-gravity roll-up
  ([#498](https://github.com/gchen19/AnkusDrive/issues/498)).
- **`interference_check` ran one boolean per pair of parts.** On a 3,773-part board
  that is 7.1 million booleans and never finished. Pairs whose bounding boxes do not
  overlap are now skipped, and the same board takes about a second. Each hit also
  carries the parts' labels ([#498](https://github.com/gchen19/AnkusDrive/issues/498)).
- **`interference_check` never finished inside a housing.** A housing's box encloses
  every part in it, so the box filter kept 29,600 pairs on the 7,060-part Evenstar
  unit and the call was stopped at 3 hours. A pair whose surfaces cannot meet now
  costs no boolean, and a large part takes its small neighbours a group at a time:
  the same assembly completes in 54 minutes with the same volumes. New `budget_s`
  stops after about that many seconds and returns `{hits, complete, pairs_checked,
  pairs_remaining, untested, ...}`, where `untested` names the pairs whose boolean
  failed ([#528](https://github.com/gchen19/AnkusDrive/issues/528)).
- **`bom_extract` gave an imported assembly one row per instance.** An importer makes
  an object per placement; congruent instances now share a row
  ([#498](https://github.com/gchen19/AnkusDrive/issues/498)).
- **`release_package` returned `ok: true` even when its own verification failed.**
  `ok` was a constant next to a `verify` block that could say the opposite. It is
  now true only when the gate passes AND the written package verifies, with the
  failure in `problems`. The package is also staged in a directory beside `out_dir`,
  verified there, and only then published: a new `out_dir` is one rename, an existing
  one has its files replaced with the manifest last, and a failure rolls back, so a
  crash or a failed check no longer leaves a half-written release in `out_dir`. New
  result keys: `committed` (whether `out_dir` now holds the new package) and
  `document_changes`.
- **A release into a directory holding an earlier release's files passed.**
  `verify_package` checked only the files the manifest lists, so last revision's
  drawing, or a kind this release no longer ships, sat in the package looking like
  part of it. `verify_package` now reports such files as `unlisted` and fails, and
  `release_package` refuses an `out_dir` that already holds any, writing nothing
  (`unlisted_files`). Re-releasing the same item and revision into its own directory
  still works; otherwise release into a new or empty directory.
- **The ECO title-block stamp was an unrecorded edit to the open document.**
  `release_package` stamps the ECO into the live title block, so the source print
  agrees with the one shipped, but it neither saved nor reported the edit. The stamp
  stays, still unsaved, and `document_changes` now lists each one (`document`,
  `page`, `field`, `before`, `after`, `saved: false`); `save_document` persists it.
  It is kept out of the manifest, so a re-release stays byte-identical. The manifest
  is now written with `\n` line endings on every platform (Windows wrote `\r\n`).
- **Two workspaces could hand out the same part number, and a crash could empty
  `items.json`.** `items_new`, `lifecycle_transition`, `lifecycle_apply_change`,
  `family_materialize` and `scaffold_project` rewrote the registry with a plain
  read-modify-write: two worker processes allocating at once both read the same
  counter, and a write cut short left a truncated file. Every registry write now runs
  under an advisory cross-process lock (`items.json.lock` beside the registry,
  released by the OS if its holder dies; waits up to 30 s, then fails naming the
  lock) and is written atomically (temp file in the same directory, fsync,
  `os.replace`), through the new FreeCAD-free `ankusdrive/atomic_io.py`.
  `family_materialize` holds the lock for the whole family build. `assembly_lock`,
  `project_resolve_manifest`, and the `out` files of `eco_create` and
  `baseline_create` are written atomically too. The lock file is left in place, so
  add `*.json.lock` to a project's `.gitignore`. Registries written on Windows now
  use `\n` line endings, like everywhere else.

### Kept

- **`DP_*` document properties still read, and a write still updates the old
  property in place.** This is a decision, not an oversight: the fallback goes only
  together with an explicit document migration, which does not exist yet. New parts
  are stamped `AD_*` as before [#519](https://github.com/gchen19/AnkusDrive/issues/519).

## [0.5.7] — 2026-10-29

Concurrent agents on one server stop stepping on each other. Several agents sharing
an MCP server (Claude Code subagents share their parent session's) could only
separate their work with `use_workspace`, whose selection is server-wide, so one
agent's switch quietly retargeted every other agent's calls. Each call can now name
its own workspace. Two FEM changes ride along: a default mesh-size floor that stops
sliver edges in imported CAD from exploding a mesh, and a ccx working directory per
worker so concurrent workspaces no longer share one.

Windows gets the Linux-only solvers. OpenFOAM, FSI, molding, YADE, openEMS and Bempp
now run from the prebuilt solver image through Docker inside WSL, set up with one
command, where they previously needed hours of source builds. A saved `.FCStd` can
also carry the record of the session that built it.

### Added

- **Every tool takes an optional `workspace` argument.** It pins that one call to the
  named workspace (created on first use) without changing the server's current
  selection, and the session journal records the workspace the call actually ran in.
  On a shared server each concurrent agent should pass `workspace=<name>` on every
  call; `use_workspace` remains for a single agent and is server-wide. See
  `docs/MULTI_AGENT.md` §7 ([#483](https://github.com/gchen19/AnkusDrive/pull/483)).
- `fem_mesh` takes `min_length` (mm), the smallest element size Gmsh may use, and
  returns the value it applied ([#483](https://github.com/gchen19/AnkusDrive/pull/483)).
- **Linux-only solver families run on Windows from the prebuilt image.** Under the
  `container` substrate every engine call is relayed through `wsl -d <distro> -e
  docker`, with `%TEMP%` and host paths translated into the container.
  `ankusdrive container setup [--install-engine]` installs the engine, pulls the
  image, starts the container and writes the substrate to `config.toml`, and `doctor`
  offers it for Linux-only families on Windows. See `docs/WINDOWS.md` ([#470](https://github.com/gchen19/AnkusDrive/pull/470)).
- `save_document` takes `attach_provenance` (default `False`). The saved `.FCStd`
  then carries the `journal_export` record for the calls that built that document:
  replay script, environment and solver identities, and a SHA-256 for each result.
  Read it back with `ankusdrive journal export file.FCStd`. A save without the flag
  drops an earlier record. `ANKUSDRIVE_JOURNAL_REDACT` applies as it does to the
  journal ([#462](https://github.com/gchen19/AnkusDrive/issues/462), [#474](https://github.com/gchen19/AnkusDrive/pull/474)).

### Changed

- **`fem_mesh` now floors the element size at `char_length/10` by default.** A call
  that passes `char_length` gets `CharacteristicLengthMin = char_length/10` where it
  previously got FreeCAD's floor of 0, so a mesh of the same body can come out with
  fewer, larger elements around small features. Pass `min_length=0` for the old
  behavior. A `min_length` larger than `char_length` is rejected
  ([#483](https://github.com/gchen19/AnkusDrive/pull/483)).
- **`fem_run`'s default workdir is `<TMPDIR>/ankusdrive_fem_<pid>`**, keyed by the
  worker's process id, instead of a single shared `<TMPDIR>/ankusdrive_fem`, so
  concurrent workspaces cannot write decks and results into the same directory. A
  `workdir` you pass is used as before. A worker removes its own default workdir
  when it exits, and its first default solve sweeps those left by killed workers
  (dead pid and untouched for an hour); `ANKUSDRIVE_KEEP_SCRATCH=1` keeps them
  ([#483](https://github.com/gchen19/AnkusDrive/pull/483),
  [#487](https://github.com/gchen19/AnkusDrive/issues/487)).
- **`list_workspaces` and `close_workspace` report the pinned workspace.** `current`
  is the workspace the call ran in (its `workspace` pin, else the server-wide
  selection), and a new `selected` field gives the server-wide selection. Closing a
  pinned workspace leaves the server-wide selection alone
  ([#487](https://github.com/gchen19/AnkusDrive/issues/487)).
- **`dem_pack_submit`'s `in_band` gates the bulk packing fraction.** It compared the
  whole-bed fraction, deflated by the loose wall and free-surface layers, against the
  0.60–0.66 random-close-packing band, so the default run reported `in_band: false`
  at a bulk fraction of 0.602. The bulk fraction is gated when the runner can define
  an interior cell, and the result reports `gated_on` and `gated_fraction`
  ([#471](https://github.com/gchen19/AnkusDrive/issues/471), [#472](https://github.com/gchen19/AnkusDrive/pull/472)).
- The default toolsets' longest docstrings are shorter: the default bundle's
  `tools/list` is about 124,000 characters, down from 139,099 against a 140,000
  budget. No argument's meaning changed ([#459](https://github.com/gchen19/AnkusDrive/issues/459), [#473](https://github.com/gchen19/AnkusDrive/pull/473)).
- The examples live in one `examples/` tree (`design/`, `optics/`, `simulation/`);
  `example/` is gone ([#478](https://github.com/gchen19/AnkusDrive/issues/478), [#479](https://github.com/gchen19/AnkusDrive/pull/479)).

### Fixed

- **DEM works on Windows with YADE installed inside WSL.** An in-distro YADE was
  discovered and then launched as a native Windows process, so `dem` reported absent
  whatever was installed. It now launches through `wsl -d <distro> -e`, and a
  symlinked binary in the distro is no longer declared missing
  ([#463](https://github.com/gchen19/AnkusDrive/issues/463), [#467](https://github.com/gchen19/AnkusDrive/pull/467)).
- **A wheel install (pipx, uv tool, venv) no longer breaks FreeCAD's Qt.** The host
  venv's PySide6 and numpy shadowed FreeCAD's own ("DLL load failed while importing
  QtCore"); FreeCAD's bundled packages now win. `doctor` warns when the venv's Python
  differs from FreeCAD's ([#468](https://github.com/gchen19/AnkusDrive/issues/468), [#469](https://github.com/gchen19/AnkusDrive/pull/469)).
- The session journal records tool calls rejected at argument validation, and
  unknown tool names, as `rejected: true`. Before, those calls were missing from both
  `session_transcript` and the durable journal. The durable journal's FreeCAD
  identity now includes the build hash ([#457](https://github.com/gchen19/AnkusDrive/issues/457), [#458](https://github.com/gchen19/AnkusDrive/issues/458),
  [#475](https://github.com/gchen19/AnkusDrive/pull/475)).
- Under `container`, a stale FSI override (`ANKUSDRIVE_CCX_PRECICE`, the FSI bashrc)
  is reported by name with the path the image publishes. Before, `doctor` called FSI
  ready and the override silently fell back to another variable
  ([#460](https://github.com/gchen19/AnkusDrive/issues/460), [#476](https://github.com/gchen19/AnkusDrive/pull/476)).

## [0.5.6] — 2026-09-23

The release that makes a result auditable and a Mac a real solver host. Every tool
call is now journalled, so a session can be exported as a Python script that
regenerates the model and its simulations. The script checks every number a solve
reported, names the exact solver binary and version that produced it, and diffs the
input deck the solver was handed. With one setting the journal also goes to disk,
where it outlasts the session. On macOS, YADE, Elmer, openEMS and Bempp now run
through the container substrate alongside OpenFOAM. That container is a new
runtime-only solver image, about a fifth of the CI image's download, signed and
scanned, and it records which solvers it contains so `doctor` cannot report a missing
one as ready. There is also a new explicit impact solver and one checked against an
exact closed-form answer, CalculiX that no longer blocks the MCP channel, and fixes to
STEP export and to the openEMS gate that change what a user gets back.

### Added

- **Session journal and `session_transcript`.** Every MCP tool call is recorded in
  memory with its full arguments and a trimmed result. `session_transcript` returns the
  session as a Python script that regenerates the model, drawings and simulations
  through the same tools in a fresh worker. Handles become variables, job polls
  become `s.wait(job)`, and absolute paths become `WORKDIR`-relative. Inspection
  calls are dropped unless a later call used them, but analysis calls (hand calcs,
  FEM, every `*_submit`) never are. Each analysis result is checked whole: every
  number becomes `s.check`, and its verdict fields (fidelity, correlation, solver,
  gate pass) become `s.expect`. A replay that reaches a different solver therefore
  stops at that step rather than returning a plausible figure. The script opens
  with a `PROVENANCE` record (AnkusDrive, FreeCAD, platform, substrate, and every
  solver the session reached with its path, substrate and probed version).
  `s.provenance()` re-resolves that record on the replaying machine and prints what
  moved. `run_script` code is carried verbatim with its SHA-256
  ([#407](https://github.com/gchen19/AnkusDrive/issues/407),
  [#408](https://github.com/gchen19/AnkusDrive/issues/408),
  [#409](https://github.com/gchen19/AnkusDrive/issues/409),
  [#410](https://github.com/gchen19/AnkusDrive/issues/410),
  [#433](https://github.com/gchen19/AnkusDrive/issues/433)).
- **Durable journal and `journal_export`**, opt-in. `ANKUSDRIVE_JOURNAL_DIR` (or
  `journal_dir` in config.toml) writes one JSONL file per session: an environment
  header, then one line per call with a SHA-256 of the full result. Old files are
  removed oldest-first past 50 files or 512 MB, never the live session's file.
  `ANKUSDRIVE_JOURNAL_REDACT=1` hashes paths and names, but never `run_script` code; a
  redacted journal can be checked but not replayed. `journal_export` and
  `ankusdrive journal list|export` turn a past session's file into the same record
  `session_transcript` gives. Off by default
  ([#433](https://github.com/gchen19/AnkusDrive/issues/433)).
- **Every solve records the deck it was handed.** A job snapshots its case (file
  list plus per-file SHA-256) when its first solver step launches, and the result
  carries it as `deck` next to `case_dir`. On replay, `s.deck(...)` reports whether the
  input matched, so a drifted number is attributed to the problem or to the solver
  ([#437](https://github.com/gchen19/AnkusDrive/issues/437)).
- **Impact dynamics:** `impact_dynamics_submit` (a CalculiX `*DYNAMIC` penalty-contact
  solve) and `bar_impact` (the closed form). They are gated against St-Venant's exact
  elastic bar striking a rigid wall (face stress `ρ·c₀·v₀`, contact time `2L/c₀`,
  rebound at the strike speed) and against the plastic-wave cap past yield. This was
  the last unbuilt row of `docs/SIMULATION_NEXT.md`
  ([#311](https://github.com/gchen19/AnkusDrive/issues/311)).
- **`fem_run_submit`** runs a CalculiX solve as a background job, so a long FEM run no
  longer blocks the MCP channel. `fem_run` stays for solves that take seconds
  ([#308](https://github.com/gchen19/AnkusDrive/issues/308)).
- **YADE, Elmer, openEMS and Bempp run through the container substrate**
  (`ANKUSDRIVE_SUBSTRATE=container`), probed inside the running container with no
  exports needed. On a Mac this brings DEM, every Elmer family, full-wave EM and
  acoustic BEM in with one `docker pull`
  ([#419](https://github.com/gchen19/AnkusDrive/issues/419)).
- **`ghcr.io/gchen19/ankusdrive-solvers`**, a runtime-only solver image for the
  container substrate: 0.88 GB compressed on arm64 and 1.15 GB on amd64, against 4.5 /
  5.3 GB for the CI image. Tags: `:latest`/`:full` for every solver, and `:openfoam`
  for OpenFOAM alone. `tools/build_solver_image.sh --solvers "…" --from-published`
  builds any other set in minutes with no compile. Every image writes
  `/etc/ankusdrive/solvers.json`, and discovery reads it first, so a solver an image
  leaves out is reported as "this image does not include …", never as ready
  ([#422](https://github.com/gchen19/AnkusDrive/issues/422)).
- **Signed, scanned solver images.** Both images carry Sigstore build provenance and a
  CycloneDX SBOM, and are scanned for secrets and fixable critical CVEs.
  `scripts/verify-container-image.sh` and `ankusdrive doctor --verify-image` check an
  image against this repository's workflow. `doctor` also reports a container that
  runs with more privilege than the documented `docker run` grants
  ([#423](https://github.com/gchen19/AnkusDrive/issues/423)).
- `scripts/install-solvers.sh elmer` source-builds a pinned Elmer on Linux (including
  arm64, which has no package) and on macOS
  ([#384](https://github.com/gchen19/AnkusDrive/issues/384)).
- `pocket` and `hole` accept `strict=True`, which escalates their "removed everything"
  and "removed nothing" warnings to errors, as `boolean_op` already did
  ([#287](https://github.com/gchen19/AnkusDrive/issues/287)).
- `solve_capabilities` reports the case root, with its live size and the retention
  policy ([#437](https://github.com/gchen19/AnkusDrive/issues/437)).

### Changed

- **Solver case directories live under one root with a stated retention.** Cases are
  written to `<system temp>/ankusdrive-cases` (`ANKUSDRIVE_CASE_ROOT` moves it). Past
  64 directories or 4 GB, the oldest are removed first, but never one written in the
  last hour (`ANKUSDRIVE_CASE_KEEP` / `_MAX_GB` / `_GRACE_S`;
  `ANKUSDRIVE_KEEP_SCRATCH=1` keeps everything). A directory you pass in is never
  touched. Directories left loose in the system temp dir by earlier versions are not
  moved or cleaned up
  ([#437](https://github.com/gchen19/AnkusDrive/issues/437)).
- **Under the container substrate, an override the container cannot use is now
  reported instead of replaced.** A stale `ANKUSDRIVE_ELMER_PATH`, `ANKUSDRIVE_YADE`,
  `ANKUSDRIVE_OPENEMS_PYTHON` or `ANKUSDRIVE_BEMPP_PYTHON`, or a host install's path
  in config.toml, now leaves that family not ready. The hint names the variable and the
  image's own copy that clearing it would give. **Check `ankusdrive doctor` after
  upgrading** if you moved a Mac from a native or Multipass setup
  ([#443](https://github.com/gchen19/AnkusDrive/issues/443),
  [#422](https://github.com/gchen19/AnkusDrive/issues/422)).
- **`em_fullwave` is gated on the solved field.** The documented `fc_ratio` gate never
  read the FDTD field: openEMS computes the port's `beta` analytically, so even a
  truncated run passed. A new `alpha_ratio` gate fits the solved field's decay below
  cutoff against the exact value, and the dipole mesh is now resolved finely enough
  for its resonance to be meaningful
  ([#398](https://github.com/gchen19/AnkusDrive/issues/398)–[#403](https://github.com/gchen19/AnkusDrive/issues/403)).
- `docs/SOLVERS_MACOS.md` and `docs/MACOS.md` no longer call the container-reachable
  families unavailable, and recommend the solver image over the CI image. The macOS
  Gatekeeper caveat is retired: a server Claude Desktop launches from a never-run,
  notarized FreeCAD passes without a dialog, and `doctor` diagnoses a blocked boot
  ([#310](https://github.com/gchen19/AnkusDrive/issues/310),
  [#432](https://github.com/gchen19/AnkusDrive/pull/432)).

### Fixed

- **STEP/IGES export of an assembly wrote an empty file and reported success.**
  Exporting an `App::Part` (links or plain features) produced 1,640 bytes with no
  faces, and `release_package` shipped that to vendors. The resolved shape is now
  exported, and an export with no geometry is an error
  ([#434](https://github.com/gchen19/AnkusDrive/issues/434)).
- `export_shape` with no `object` exported the first shape in the document (after a
  cut, the consumed base) instead of the final one. It also crashed once an FEM mesh
  existed. Both are fixed at every site that walked the document the same way
  ([#414](https://github.com/gchen19/AnkusDrive/issues/414)).
- A transcript replay now lists a prepared `case_dir` / `sif` / `case` / `deck` under
  Prerequisites instead of pointing at a directory nobody was asked to create
  ([#437](https://github.com/gchen19/AnkusDrive/issues/437)).
- A native install's `config.toml` path is no longer sourced inside a container that
  lacks it, which used to fail with `blockMesh: command not found`
  ([#422](https://github.com/gchen19/AnkusDrive/issues/422)).
- `pocket`/`hole` no longer reject `strict` on the MCP surface with `TypeError`
  ([#287](https://github.com/gchen19/AnkusDrive/issues/287)).

### Security

- The solver images' build inputs are pinned: CalculiX over HTTPS with a SHA-256,
  preCICE by commit, and the OpenFOAM apt repo key checked instead of piped to
  `bash`. The documented `docker run` is least-privilege (`--network none`,
  `--cap-drop ALL`, `--read-only`, `no-new-privileges`, non-root)
  ([#423](https://github.com/gchen19/AnkusDrive/issues/423)).

## [0.5.5] — 2026-09-13

The release that answers Anthropic's Software Directory Policy point by point. A
session used to pay ~114k tokens of tool definitions before its first call; tools now
come in families an install switches on, and the Claude Desktop extension starts with
the model → drawing → analysis loop at ~31k. `run_script`, which runs agent-written
Python with full file access, is off in the extension unless the user turns it on.
And a reviewer guide gives three example prompts whose results are checked against
the real server on every change, including an FEM run held to beam theory.

### Added

- **Tool families (toolsets).** The 281 tools are grouped into 12 families — `core`
  (always on), `drawings`, `fem`, `components`, `sheet_metal`, `assembly`, `intent`,
  `manufacturing`, `hand_calcs`, `simulation`, `plm`, `rendering` — and only enabled
  families are registered, so a disabled family costs no context. Selected with
  `ANKUSDRIVE_TOOLSETS` (env, or `toolsets` in config.toml). **Unset keeps every
  family**, so existing installs are unchanged; an unknown name refuses to start
  rather than silently dropping a family. `setup_status`, `ankusdrive doctor` and
  `solve_capabilities` report each disabled family with exactly how to enable it
  ([#377](https://github.com/gchen19/AnkusDrive/issues/377)).

- **`ANKUSDRIVE_ALLOW_RUN_SCRIPT`** gates the `run_script` tool, which executes
  agent-written Python with full file and process access. **Unset means allowed**, so
  pip / pipx / uvx / clone installs keep their current behaviour; `false` unregisters
  the tool, and `setup_status` / `doctor` report how to enable it. An unparseable
  value refuses to start. The worker also refuses `run_script` calls from the MCP
  tool while the switch is off; package-internal callers (feature templates) and
  `ankusdrive run script.py` are unaffected
  ([#378](https://github.com/gchen19/AnkusDrive/issues/378)).

- `docs/REVIEWER_GUIDE.md`, for anyone evaluating the Claude Desktop extension:
  install, a `setup_status` check, three example prompts (a modeled plate's volume and
  mass, a cantilever FEM checked against beam theory, a drawing exported to DXF with an
  honest manufacturability gate), the default configuration, and troubleshooting. Each
  prompt's tool sequence runs in the extension's default configuration as
  `tests/test_reviewer_scenarios.py`, which asserts the numbers the guide quotes
  ([#368](https://github.com/gchen19/AnkusDrive/issues/368)).

### Changed

- **The Claude Desktop extension's `run_script` is off by default**: it's an
  install-dialog toggle, and the launcher treats a toggle the host did not pass as
  off ([#378](https://github.com/gchen19/AnkusDrive/issues/378)).
- `feature_instantiate` is annotated destructive (was additive): it hides the host
  body after stamping the feature, which edits an existing object
  ([#378](https://github.com/gchen19/AnkusDrive/issues/378)).
- The Claude Desktop extension now defaults to `core`, `drawings` and `fem`: 111 tools
  (`run_script` is off by default), ~125k characters of tool list (~31k
  tokens) instead of all 281 (~457k, ~114k tokens). Each other family is an install-dialog toggle. A tools/list budget test
  holds the default under 140k characters
  ([#377](https://github.com/gchen19/AnkusDrive/issues/377)).

## [0.5.4] — 2026-09-13

The release that makes AnkusDrive reviewable as a desktop extension. Every one of the
281 tools now says what it is and whether it can change your work, so clients can run
the read-only ones unasked and confirm the rest; the package ships a privacy policy
backed by an audit that found no network access in its code; and the `.mcpb` carries
both, which Anthropic's extension directory requires. Two capabilities arrive with it:
a Blender studio backend for photoreal renders, and a container backend for the
OpenFOAM-backed solver families.

### Added

- Every MCP tool now carries a display `title` and behaviour hints (`readOnlyHint`,
  `destructiveHint`, `openWorldHint: false`), so clients can auto-approve the 143
  read-only tools and ask before the 46 that may change or remove existing state
  (closing documents, overwriting files, editing objects, `run_script`). The
  classification lives in one registry, `ankusdrive/tool_annotations.py`, with each
  destructive mark's reason. The server refuses to import with an unclassified tool,
  and a fast-lane test fails a read-only tool whose handler visibly mutates
  ([#368](https://github.com/gchen19/AnkusDrive/issues/368)).
- `PRIVACY.md`, plus a README Privacy Policy section and `privacy_policies` in the
  MCPB manifest. AnkusDrive collects nothing and its code makes no network requests;
  the policy lists exactly what is stored locally and where
  ([#368](https://github.com/gchen19/AnkusDrive/issues/368)).
- A **Blender (Cycles) backend for `render_photoreal`**: assemblies with per-part
  appearance (the 14 Render card names or a neutral PBR dict), a studio scene
  (cyclorama plus key/fill/rim/top lights scaled to the model), `quality` draft /
  preview / final with OIDN denoising, GPU `device` auto-selection with CPU fallback,
  and a `.blend` alongside the PNG for refinement in Blender. Blender is discovered
  like a solver (`ANKUSDRIVE_BLENDER_PATH`, PATH, per-OS dirs), reported by
  `setup_status` / `render_capabilities` with an install hint, and installable with
  `scripts/install-renderers.sh blender` / `install-solvers.ps1 blender`
  ([#357](https://github.com/gchen19/AnkusDrive/pull/357)).
- A **container substrate** for the OpenFOAM-backed families: `ANKUSDRIVE_SUBSTRATE`
  = `native | wsl | multipass | container`, with docker / podman / nerdctl via
  `ANKUSDRIVE_CONTAINER_ENGINE`. Unset keeps each OS's existing default; an invalid
  selection raises a named error rather than silently defaulting. See
  `docs/CONTAINER_SUBSTRATE.md` ([#366](https://github.com/gchen19/AnkusDrive/pull/366)).

### Fixed

- `solve_capabilities`, `setup_status` and `doctor` reported openEMS, Bempp and KrakenOS
  as absent on installs where the worker actually runs them: discovery checked the
  module in its own process, not the dedicated interpreter the solve uses. One
  resolver, `solvers.solver_python`, now probes each candidate interpreter in a child
  process (find_spec only, so the GPL boundary holds) and is shared by discovery and
  the worker ([#353](https://github.com/gchen19/AnkusDrive/pull/353)).
- The release's `.mcpb.sha256` named `dist/ankusdrive-<version>.mcpb`, so
  `sha256sum -c` beside a downloaded bundle failed; it now names the bare filename
  ([#355](https://github.com/gchen19/AnkusDrive/pull/355)).

### Changed

- `render_photoreal`'s default `renderer` is now `"auto"` (was `"Povray"`): Blender,
  else POV-Ray, else any add-on renderer, reported as `auto_selected`
  ([#357](https://github.com/gchen19/AnkusDrive/pull/357)).
- The `mcp` floor rises from 1.2 to **1.10**, the first release whose FastMCP tools
  carry a `title`. Below it the annotations would be silently dropped
  ([#368](https://github.com/gchen19/AnkusDrive/issues/368)).

## [0.5.3] — 2026-09-12

The release that makes AnkusDrive a one-click install. Every GitHub release now
carries an `.mcpb` bundle for Claude Desktop, the same file the Smithery listing
distributes, and it was verified end to end in Claude Desktop — including on a machine
with no `uv`, where the host downloads its own. Installing that way exposed a quieter
defect: the install hints assumed a plain venv, and every managed install (the
extension, `uvx` from the MCP Registry, pipx, `uv tool`) was being told to run a `pip`
that could not reach it. Both land here, with a reproducible FEM mesh behind them.

### Added

- **Blender backend for `render_photoreal`**: whole assemblies (an assembly handle or a
  `parts` list) with a different appearance per part — the 14 Render card names or a
  neutral PBR dict (`color`, `metallic`, `roughness`, `emission`, `transmission`,
  `finish`: `fdm_layers` / `brushed`) — rendered in a `studio` scene (cyclorama, soft
  area lights, contact shadows) at `quality` `draft`/`preview`/`final` with Cycles, OIDN
  denoising and GPU when present. Full Blender 4.2+ runs headless on a checked-in scene
  script, meshing each B-rep face with exact surface normals, and the result carries
  `blend_path` for refinement in Blender (optionally via Blender's own MCP server,
  which AnkusDrive does not depend on). **`render_photoreal`'s default `renderer` is now
  `"auto"`** (was `"Povray"`): Blender when it resolves, else POV-Ray, else any add-on
  renderer, with `auto_selected` in the result; pass `renderer="Povray"` for the old
  behaviour. Blender is discovered like a solver (`studio_render` family,
  `ANKUSDRIVE_BLENDER_PATH`), so `render_capabilities`, `setup_status` / `ankusdrive
  doctor` and a fallback render's `suggestion` all hand out the install command.
  Installers: `scripts/install-renderers.sh blender` (Linux tarball / macOS cask or DMG)
  and `scripts/install-solvers.ps1 blender` (Windows portable zip, no admin; `blender-msi`
  for the per-machine `Program Files` install, elevated), pinned to 5.2.1 LTS — x64 **and
  arm64** — with SHA-256 checks and official mirrors first: `download.blender.org` returns
  403 to scripted clients, which also breaks `winget install BlenderFoundation.Blender`
  ([#335](https://github.com/gchen19/AnkusDrive/issues/335)).
- An MCPB bundle, `ankusdrive-<version>.mcpb`, attached to every GitHub release — the
  one-click Claude Desktop install and the artifact the Smithery listing distributes.
  It carries no AnkusDrive code: `mcpb/pyproject.toml` pins the matching PyPI release
  and the host resolves it with `uv` (manifest 0.4, `server.type: "uv"`), so the bundle
  is ~34 kB and handles numpy/Pillow on every platform. One optional install field,
  the FreeCAD command path. A launcher shim drops `ANKUSDRIVE_*` values that arrive as
  unexpanded `${user_config.*}` text, which the MCPB reference host leaves in place for
  an unset option and AnkusDrive would otherwise read as an explicit, nonexistent
  FreeCAD path. `publish.yml` builds it after the PyPI upload and creates the GitHub
  release from the changelog section when it does not exist yet
  ([#201](https://github.com/gchen19/AnkusDrive/issues/201)).

### Fixed

- Install hints now match how AnkusDrive was installed. `setup_status`, `doctor`,
  `solve_capabilities` and every `*_submit` degradation used to say
  `pip install 'ankusdrive[X]'`, which under pipx, `uv tool`, `uvx` (the MCP Registry
  launch) and the Claude Desktop extension installs into a different Python and
  leaves the family missing with no explanation. `ankusdrive/install_kind.py`
  detects the install (`ANKUSDRIVE_INSTALL_KIND`, else the interpreter path) and
  rewrites pip hints: `pipx runpip ankusdrive install …`, `uv tool install
  --reinstall 'ankusdrive[X]'`, `uvx --from 'ankusdrive[X]' ankusdrive mcp`, and for
  the extension a plain statement that extras cannot be added, with the pipx route.
  Non-pip hints and plain venvs are unchanged. The report gains `install: {kind,
  source}`; the FreeCAD worker receives the host's kind, since its own interpreter is
  FreeCAD's; the MCPB launcher announces `mcpb`. A fast-lane test fails any hint
  string that bypasses the routing
  ([#347](https://github.com/gchen19/AnkusDrive/issues/347)).
- `solve_capabilities`, `setup_status` and `doctor` no longer report openEMS, Bempp
  and KrakenOS absent on an install where they run. All three run under a dedicated
  interpreter (`ANKUSDRIVE_OPENEMS_PYTHON` / `_BEMPP_PYTHON` / `_OPTICS_GPL_PYTHON`),
  but discovery asked whether the module imports in its *own* process, so agents were
  told the `em_fullwave`, `acoustics_bem` and `optics_nonseq` families could not run.
  Discovery and the worker now share one resolver, `solvers.solver_python()`: the
  override, then the venv that owns the module, then the dedicated venv beside the
  repo, then the current interpreter, each probed with find_spec in that interpreter.
  An available solver reports that interpreter as `path`
  ([#351](https://github.com/gchen19/AnkusDrive/issues/351)).

- `fem_mesh` and `fem_cantilever_demo` mesh with serial Gmsh, like the Elmer and
  warpage bridges already did. Gmsh's threaded 3-D Delaunay is nondeterministic, so
  the same model meshed to a different tet count run to run (390–406 tets, max
  displacement 0.0497–0.0512 mm on one 24-core box) and a FEM test flaked; the result
  is now identical across runs, for ~3% more meshing time on a 440k-tet part
  ([#344](https://github.com/gchen19/AnkusDrive/pull/344)).

### Changed

- The FreeCAD-path config key is `freecadcmd` everywhere: `smithery.yaml` said
  `freecadCmd` while `config.toml` and the bundle say `freecadcmd`
  ([#201](https://github.com/gchen19/AnkusDrive/issues/201)).

## [0.5.2] — 2026-09-12

The release that puts AnkusDrive on the official MCP Registry. The registry proves
PyPI ownership by reading an `mcp-name:` token out of the README *as uploaded*, and
0.5.1's upload predates that token — so, as with 0.5.1's frozen project page, only a
new version can carry it. This is the first release whose tag push lists itself.

### Added

- AnkusDrive is listed on the official [MCP Registry](https://registry.modelcontextprotocol.io/)
  as `io.github.gchen19/ankusdrive`. `server.json` describes the PyPI package
  (`uvx ankusdrive mcp`, optional `ANKUSDRIVE_FREECADCMD`); the README carries the
  `mcp-name:` ownership token the registry reads from the PyPI upload; and
  `publish.yml` publishes to the registry after every PyPI release, via GitHub OIDC
  with a pinned, checksum-verified `mcp-publisher`. A fast-lane contract test
  fails any release PR whose `server.json` version drifts from `__version__`
  ([#201](https://github.com/gchen19/AnkusDrive/issues/201)).

### Changed

- `fem_run` and `fem_cantilever_demo` default their workdir to
  `<TMPDIR>/ankusdrive_fem` instead of a literal `/tmp` path, so the default follows
  the platform's temp directory. Callers that pass `workdir` see no change. The FEM
  tests now remove their CalculiX scratch dirs at exit instead of stranding
  multi-MB result files on the runners; `ANKUSDRIVE_KEEP_SCRATCH=1` keeps them for
  debugging ([#336](https://github.com/gchen19/AnkusDrive/pull/336)).

## [0.5.1] — 2026-09-10

The first release cut after the repository became public. Its reason for existing
is unglamorous: a PyPI project page's description is frozen at upload time, so
0.5.0's page keeps a broken wordmark and ~30 dead links to a repository that was
private when it was published. Only a new version picks up a working README.
Everything else here is hardening that accumulated behind it.

### Added

- `ankusdrive doctor` certifies the MCP server itself — a real stdio handshake —
  rather than stopping at FreeCAD resolution ([#289](https://github.com/gchen19/AnkusDrive/pull/289)).
- `scripts/install-core.ps1`: the whole Windows first run as one script — venv,
  the pins that matter, `doctor`, an MCP handshake, and a registration block with
  absolute paths filled in ([#290](https://github.com/gchen19/AnkusDrive/pull/290)).
- A documented install path for Ubuntu 24.04+ and containers, where `apt` has no
  FreeCAD candidate and snap/flatpak both fail: the official AppImage, extracted
  ([#291](https://github.com/gchen19/AnkusDrive/pull/291)).
- `SECURITY.md` — a private reporting route, a scope statement for a project whose
  headline feature is executing Python, and what is handled upstream
  ([#305](https://github.com/gchen19/AnkusDrive/pull/305)).
- Per-platform solver install guides — macOS, Linux, and Windows — transcribed
  from the reference machines and scrubbed to placeholders
  ([#320](https://github.com/gchen19/AnkusDrive/pull/320)).
- `CONTRIBUTING.md` (the seven registration points a new tool touches, the CI
  lanes, and a Releasing section), a Contributor Covenant 2.1
  `CODE_OF_CONDUCT.md`, and this changelog
  ([#318](https://github.com/gchen19/AnkusDrive/pull/318)).
- An issue chooser whose contact link routes a suspected vulnerability to
  private reporting instead of a public issue — plus bug / question /
  tool-request forms and a PR template
  ([#322](https://github.com/gchen19/AnkusDrive/pull/322)).

### Changed

- `bounding_box` reports the analytic box as the upper bound it is, and can measure
  the tight one instead of implying it already did
  ([#294](https://github.com/gchen19/AnkusDrive/pull/294)).
- Three `docs/` plans whose work had shipped moved to `docs/archive/`; three more
  that survived the sweep were rewritten, because surviving an archive pass is not
  the same as having been read ([#305](https://github.com/gchen19/AnkusDrive/pull/305)).
- Every PR-triggered CI lane runs on GitHub-hosted runners. A green Windows run
  now certifies the documented install path end to end — the FreeCAD portable
  archive plus `scripts/install-solvers.ps1 su2 elmer`, landing exactly where
  solver discovery probes ([#326](https://github.com/gchen19/AnkusDrive/pull/326)).
- `tests/run_all.sh` falls back to `python3` when there is no `.venv`, so a
  machine where one interpreter satisfies every import runs the whole suite
  under it ([#326](https://github.com/gchen19/AnkusDrive/pull/326)).

### Fixed

- `boolean_op` names the two degenerate cuts — no intersection, and a cut that
  removes everything — instead of returning a volume that looks like a result
  ([#292](https://github.com/gchen19/AnkusDrive/pull/292)).
- `fillet_edges` validates the blend before handing back a handle, and names the
  edge that broke it ([#293](https://github.com/gchen19/AnkusDrive/pull/293)).
- The macOS heavy-solver lane reports the stale-rename failure by name, and stops
  reading a stderr warning as a verdict
  ([#304](https://github.com/gchen19/AnkusDrive/pull/304)).
- The MCP test suite forwards `ANKUSDRIVE_*` to the server it spawns. The stdio
  client's scrubbed default environment silently dropped every override, so the
  suite passed only where FreeCAD was findable by PATH or glob luck
  ([#326](https://github.com/gchen19/AnkusDrive/pull/326)).
- Two tests asserted environment variables the CI box merely happened not to
  export ([#319](https://github.com/gchen19/AnkusDrive/pull/319)).

### Security

- Every commit on every ref is scanned for credentials in CI, by a gitleaks binary
  pinned to a version and verified against its published checksum rather than
  trusted by tag ([#300](https://github.com/gchen19/AnkusDrive/pull/300)).
- All 18 GitHub Action references are pinned to commit SHAs, each resolving the tag
  already in use rather than silently taking a major bump
  ([#301](https://github.com/gchen19/AnkusDrive/pull/301)).
- Fork pull requests cannot reach a persistent machine, structurally. First the
  self-hosted lanes learned to skip them ([#302](https://github.com/gchen19/AnkusDrive/pull/302));
  then every PR-triggered lane moved to hosted runners outright, so fork PRs run
  the FULL suite and the exposure class is gone rather than trigger-guarded
  ([#326](https://github.com/gchen19/AnkusDrive/pull/326)). Self-hosted machines
  serve only scheduled solver regressions.
- The repository is public as of 2026-09-10, with the protections that only
  exist on public repos turned on the same hour: branch protection with five
  required hosted checks and linear history, a `v*` tag ruleset, secret scanning
  with push protection, SHA-pinning enforcement for every action, private
  vulnerability reporting, and Dependabot
  ([#303](https://github.com/gchen19/AnkusDrive/issues/303)).
- A fast-lane guard sweeps every tracked file and path for machine-identifying
  content — home directories, hostnames, tailnet names, ANY contributor's, in
  any encoding — without itself naming what it forbids
  ([#323](https://github.com/gchen19/AnkusDrive/pull/323)); self-hosted job logs
  mask the runner's identity before the first step prints
  ([#325](https://github.com/gchen19/AnkusDrive/pull/325)).

## [0.5.0] — 2026-08-24

**The project was renamed from DriftPin to AnkusDrive, and published to PyPI.**
Under that headline sits the largest release so far: the simulation surface grew
past structural FEM into molding, full-wave EM, granular mechanics, exterior
acoustics and coupled FSI; a design-control layer arrived so an agent can manage
*designs* rather than files; Windows and Apple Silicon became first-class rather
than aspirational; and the CFD work grew a trust layer, so a number now arrives
with the evidence that it converged.

Upgrading from 0.4.x is a rename, and every surface keeps accepting the old
spelling for exactly this one release. Read
[`MIGRATION.md`](MIGRATION.md) first — especially the part about `DP_*` document
properties, whose failure mode if the shims are ignored is silent.

### Added

**Simulation — new physics.**

- Nonlinear structural analysis via CalculiX: plasticity, large deflection, contact
  ([#94](https://github.com/gchen19/AnkusDrive/pull/94)).
- Full-wave FDTD electromagnetics via openEMS — waveguide cutoff, dipole resonance
  ([#95](https://github.com/gchen19/AnkusDrive/pull/95)).
- Granular and powder mechanics via YADE (DEM): random close packing, Beverloo
  discharge, angle of repose ([#96](https://github.com/gchen19/AnkusDrive/pull/96)).
- Exterior acoustics via Bempp (BEM): monopole radiation, Mie scattering
  ([#97](https://github.com/gchen19/AnkusDrive/pull/97)).
- Partitioned fluid–structure interaction via preCICE, coupling OpenFOAM to
  CalculiX ([#98](https://github.com/gchen19/AnkusDrive/pull/98)).
- Injection molding end to end: analytic moldability screen, an interFoam fill
  solve, the openInjMoldSim OF7 fill case, the packing/cooling stage, and warpage
  as a CalculiX thermo-elastic post-step
  ([#109](https://github.com/gchen19/AnkusDrive/pull/109),
  [#112](https://github.com/gchen19/AnkusDrive/pull/112),
  [#114](https://github.com/gchen19/AnkusDrive/pull/114),
  [#115](https://github.com/gchen19/AnkusDrive/pull/115),
  [#133](https://github.com/gchen19/AnkusDrive/pull/133)).
- Optics: lens design and optimization via optiland, non-sequential STL tracing via
  KrakenOS ([#89](https://github.com/gchen19/AnkusDrive/pull/89)).
- Laminates: classical lamination theory effective properties, bimetal warp,
  first-ply failure ([#129](https://github.com/gchen19/AnkusDrive/pull/129)).

**Simulation — trust and search.**

- The virtual wind tunnel: arbitrary solids in external flow, not just the library
  of canonical shapes ([#253](https://github.com/gchen19/AnkusDrive/pull/253)).
- A CFD trust layer — convergence history, `checkMesh`, measured y+, Richardson
  extrapolation and GCI — so a drag number arrives with its own evidence
  ([#255](https://github.com/gchen19/AnkusDrive/pull/255)).
- A verified oracle for turbulent external flow: "gated" became per (model, case
  family) rather than a single blanket claim
  ([#266](https://github.com/gchen19/AnkusDrive/pull/266)).
- Performance contracts: `declare_performance` / `verify_performance`, which then
  became gates consulted by merge, substitutability and the builder brief
  ([#256](https://github.com/gchen19/AnkusDrive/pull/256),
  [#267](https://github.com/gchen19/AnkusDrive/pull/267)).
- `study_submit` (DOE / parameter sweeps) and `optimize_submit` (vary parameters
  until the spec is met, then prove it), the latter running over a recipe on a
  main-thread work queue ([#258](https://github.com/gchen19/AnkusDrive/pull/258),
  [#259](https://github.com/gchen19/AnkusDrive/pull/259),
  [#273](https://github.com/gchen19/AnkusDrive/pull/273)).
- `fem_result_probe` — stress and displacement at a point or a face
  ([#126](https://github.com/gchen19/AnkusDrive/pull/126)).

**Designs, not just parts — the design-control layer.**

- Item model and part numbering ([#150](https://github.com/gchen19/AnkusDrive/pull/150)),
  part recipes ([#151](https://github.com/gchen19/AnkusDrive/pull/151)), a
  driving/driven parameter DAG ([#153](https://github.com/gchen19/AnkusDrive/pull/153)),
  revision and lifecycle state ([#154](https://github.com/gchen19/AnkusDrive/pull/154)),
  a Liskov substitutability gate ([#155](https://github.com/gchen19/AnkusDrive/pull/155)),
  variant families from a design table ([#156](https://github.com/gchen19/AnkusDrive/pull/156)),
  declared-input feature recipes ([#157](https://github.com/gchen19/AnkusDrive/pull/157)),
  a project container with a master skeleton and reference-integrity guard
  ([#158](https://github.com/gchen19/AnkusDrive/pull/158)), versioned interface types
  with a conformance gate ([#159](https://github.com/gchen19/AnkusDrive/pull/159)), and
  ECO records with where-used impact and baselines
  ([#160](https://github.com/gchen19/AnkusDrive/pull/160)).

**Manufacturing and release.**

- Sheet metal: bends and flanges, K-factor unfold, flat pattern, layered DXF
  ([#243](https://github.com/gchen19/AnkusDrive/pull/243)).
- An honest CNC machining time, and a reason to loosen a tolerance rather than a
  bare cost number ([#242](https://github.com/gchen19/AnkusDrive/pull/242)).
- Inspection: ballooned drawings, an inspection plan, an AS9102-shaped FAI report
  ([#240](https://github.com/gchen19/AnkusDrive/pull/240)).
- `release_package` — a one-call vendor/RFQ bundle, gated by lifecycle state, ECO
  and the title block ([#241](https://github.com/gchen19/AnkusDrive/pull/241)).
- Orderable standard parts: canonical designations and an off-the-shelf catalog
  ([#244](https://github.com/gchen19/AnkusDrive/pull/244)).
- Headless 2D drawings: multi-view PDF/SVG/DXF with dimensions, a manufacturability
  and legibility gate, lane packing, a title block, an iso pictorial and an
  automatic cross-section ([#80](https://github.com/gchen19/AnkusDrive/pull/80),
  [#86](https://github.com/gchen19/AnkusDrive/pull/86),
  [#87](https://github.com/gchen19/AnkusDrive/pull/87)).

**Reference corpora.**

- Mechanical properties with FreeCAD's own material cards first-class, plus
  provenance and basis ([#119](https://github.com/gchen19/AnkusDrive/pull/119)).
- ISO threads and fasteners, bearing C/C0 ratings, ISO 286 fits, stock tables
  ([#118](https://github.com/gchen19/AnkusDrive/pull/118)).
- Thermophysical fluid properties via CoolProp
  ([#117](https://github.com/gchen19/AnkusDrive/pull/117)).
- A typed units and quantity layer at the tool boundary
  ([#128](https://github.com/gchen19/AnkusDrive/pull/128)).

**Platforms.**

- **Windows is a first-class target**: FreeCAD and `ccx` discovery, `doctor`, native
  solvers, a CI lane, a native bash-free SU2 runner, verified Elmer thermal
  families, and the OpenFOAM-backed families routed through WSL
  ([#206](https://github.com/gchen19/AnkusDrive/pull/206),
  [#207](https://github.com/gchen19/AnkusDrive/pull/207),
  [#209](https://github.com/gchen19/AnkusDrive/pull/209),
  [#214](https://github.com/gchen19/AnkusDrive/pull/214)).
- **Apple Silicon**: a Darwin solver path and discovery glob, a per-OS substrate
  launcher with Multipass discovery, the coupled FSI solve routed through the VM,
  the molding and CFD families reaching the same in-VM trust, and openInjMoldSim
  arm64-enabled and live-verified
  ([#213](https://github.com/gchen19/AnkusDrive/pull/213),
  [#217](https://github.com/gchen19/AnkusDrive/pull/217),
  [#218](https://github.com/gchen19/AnkusDrive/pull/218),
  [#221](https://github.com/gchen19/AnkusDrive/pull/221),
  [#275](https://github.com/gchen19/AnkusDrive/pull/275),
  [#286](https://github.com/gchen19/AnkusDrive/pull/286)).
- A persistent config file as a resolution layer — env → `config.toml` → auto —
  because MCP hosts launch with a minimal environment and a shell `export` never
  reaches them ([#210](https://github.com/gchen19/AnkusDrive/pull/210)).
- Agent-guided setup: a `setup_status` tool, a `diagnose_setup` prompt, an
  `ankusdrive://setup` resource, and an interactive provisioner with
  `--print-mcp-config` ([#211](https://github.com/gchen19/AnkusDrive/pull/211),
  [#212](https://github.com/gchen19/AnkusDrive/pull/212)).

**Multi-agent design.**

- A motion oracle — does the assembly actually move? (RFC §11.9,
  [#76](https://github.com/gchen19/AnkusDrive/pull/76)) — and
  geometry-realizes-declaration, which asks whether the metal backs the claim
  (RFC §11.10, [#78](https://github.com/gchen19/AnkusDrive/pull/78)).
- Agents built an oracle-certified functional gearbox, with a train-ratio gate
  ([#77](https://github.com/gchen19/AnkusDrive/pull/77)).

### Changed

- **The project is named AnkusDrive.** Package, console script, environment
  variables, config directory, MCP tool prefix, document properties and repository
  all changed, with a CI guard that keeps it renamed
  ([#295](https://github.com/gchen19/AnkusDrive/issues/295),
  [#297](https://github.com/gchen19/AnkusDrive/pull/297)).
- The MCP server is safe for a team of agents: the shared `Worker` is serialized and
  each agent gets an isolated workspace
  ([#184](https://github.com/gchen19/AnkusDrive/pull/184)).
- Solver discovery distinguishes "unwired" from "absent", so a solver you have
  installed stops being reported as missing
  ([#181](https://github.com/gchen19/AnkusDrive/pull/181)).
- All text file I/O opens with an explicit UTF-8 encoding, guarded by a contract
  test ([#215](https://github.com/gchen19/AnkusDrive/pull/215)).
- Errors that told you what to do now tell you something you can actually run —
  `cost_estimate`, `slice_estimate`, and `press_fit_stress`, which additionally
  refuses an assumed modulus rather than passing an unrun check
  ([#263](https://github.com/gchen19/AnkusDrive/pull/263),
  [#268](https://github.com/gchen19/AnkusDrive/pull/268),
  [#270](https://github.com/gchen19/AnkusDrive/pull/270)).

### Deprecated

Everything below still works in 0.5.x and **is removed in 0.6.0**. See
[`MIGRATION.md`](MIGRATION.md).

- The `driftpin` console script. Installed, prints a rename notice, delegates.
- `DRIFTPIN_*` environment variables, promoted to their `ANKUSDRIVE_*` names at
  startup unless the new name is already set.
- `~/.config/driftpin/config.toml` and `%APPDATA%\driftpin\config.toml`, still read
  when no `ankusdrive` config exists. Writes always go to the new path.
- Solvers provisioned under a `DriftPin/solvers` directory, still discovered on
  Windows and macOS.
- `DP_*` document properties. Reads accept either spelling and a write updates the
  old property in place. **This is the shim worth understanding**: had the old names
  simply been dropped, an annotated part would open fine and read back as though it
  had never been annotated — no interfaces, no intent, no verdict, and no error.
  Removing the fallback in 0.6 will come with an explicit document migration.

### Fixed

- `mcp` is pinned below 2.0, which installs cleanly and then breaks `ankusdrive mcp`
  by dropping `mcp.server.fastmcp`
  ([#285](https://github.com/gchen19/AnkusDrive/pull/285)).
- `add_primitive` honours `name=` by setting the object's Label
  ([#250](https://github.com/gchen19/AnkusDrive/pull/250)).
- A modal solve that never finished is reported as its own outcome rather than as a
  floppy part ([#252](https://github.com/gchen19/AnkusDrive/pull/252)).
- The built wheel and sdist are tested for the runtime corpora they must carry, so a
  package-data omission fails in CI instead of at a pip-installed user's first
  `thread()` ([#251](https://github.com/gchen19/AnkusDrive/pull/251)).

## [0.4.0] — 2026-06-13

The release where AnkusDrive stopped being a CAD wrapper with FEM attached and
became a simulation surface. Two large bodies of work landed in parallel: the
physical-simulation tool families (thermal, CFD, EM, acoustics, multibody
dynamics, topology optimization, optics), each gated against an analytic oracle
rather than trusted because a solver returned; and the multi-agent RFC, which
turned "partition a product across agents and merge it back" from an experiment
into a mechanism with typed interfaces and merge gates.

### Added

- 21 MCAD commands across three tiers — the gears family, feature operations,
  inspection ([#7](https://github.com/gchen19/AnkusDrive/pull/7)).
- The physical-simulation tool families, P2 and P3: random vibration, contact,
  topology optimization, transient thermal, CFD, radiation thermal, external flow,
  conjugate heat transfer, low-frequency EM, optics, multibody dynamics, plus a
  geometry-driven meshing bridge from a FreeCAD solid to Gmsh/ElmerGrid and
  snappyHexMesh ([#26](https://github.com/gchen19/AnkusDrive/pull/26)–[#59](https://github.com/gchen19/AnkusDrive/pull/59)).
- Elmer and OpenFOAM case builders, with heavy solves gated against analytic
  oracles so the cheap half still runs on every push
  ([#34](https://github.com/gchen19/AnkusDrive/pull/34)).
- A screening tier — `acoustic_screen`, `plate_check`, `beam_buckling`,
  `molding_screen`, `drop_impact` — and a fidelity contract with an `h_estimate`
  convection screen ([#49](https://github.com/gchen19/AnkusDrive/pull/49),
  [#56](https://github.com/gchen19/AnkusDrive/pull/56)).
- Photoreal rendering through the FreeCAD Render workbench, with capability
  discovery, an installer, and externally built pbrt-v4, Cycles and OSPRay Studio
  ([#18](https://github.com/gchen19/AnkusDrive/pull/18),
  [#23](https://github.com/gchen19/AnkusDrive/pull/23),
  [#24](https://github.com/gchen19/AnkusDrive/pull/24)).
- G-code slicing via PrusaSlicer (`slice_gcode_submit`,
  [#45](https://github.com/gchen19/AnkusDrive/pull/45)).
- Multi-agent RFC §11.1–§11.8: global constraints resolved into literal slices,
  typed interfaces as merge gates, builder-side `verify_contract`, hierarchical
  manifests, standard parts generated at merge, requirements gates over the merged
  product, a formalized manifest schema with contract-drift hashing, and a pipelined
  coordinator ([#62](https://github.com/gchen19/AnkusDrive/pull/62)–[#70](https://github.com/gchen19/AnkusDrive/pull/70)).
- Functional invariants for enclosed-flow parts — is the airtight path actually
  airtight? ([#20](https://github.com/gchen19/AnkusDrive/pull/20)).

### Changed

- CI grew a FreeCAD-free fast lane: ruff, byte-compilation, and static contract
  tests over the two parallel command registries, giving PRs signal in seconds even
  when the FreeCAD box is busy ([#8](https://github.com/gchen19/AnkusDrive/pull/8)).
- A producer smoke test asserts every solid-producing command yields a watertight
  solid, and a golden table pins the mating dimensions of the parametric generators
  ([#9](https://github.com/gchen19/AnkusDrive/pull/9),
  [#11](https://github.com/gchen19/AnkusDrive/pull/11)).
- A nightly hosted-FreeCAD lane on conda-forge, so CI is not a single point of
  failure on one self-hosted machine
  ([#12](https://github.com/gchen19/AnkusDrive/pull/12)).

### Fixed

- Centre of mass is computed robustly for compound shapes, which the `gear_mesh`
  interface and the requirements gates both depend on
  ([#72](https://github.com/gchen19/AnkusDrive/pull/72)).

## [0.3.0] — 2026-05-10

The first tagged release, and the point at which the tool surface started
*encoding design intent* rather than just exposing FreeCAD operations — a tool that
knows what a hole is for can refuse to make a wrong one, which a generic
`pad`/`pocket` pair cannot.

### Added

- Design intent encoded across the tool surface: visibility hygiene, explicit
  direction, `verify_feature`, `through=wall`, `register_handle`, `intended_for`
  with `list_thread_options`, and a revolve pre-check.
- A single-source `__version__` with a `--version` CLI flag.
- The initial CI workflow, running the full suite on pushes to `main` and on PRs.

### Fixed

- A stale worker self-heals its active document, and `restart_worker` exists for
  when it cannot.

### Earlier

Before the first tag, in April 2026: the initial CLI and MCP scaffold over FreeCAD
1.1.1, and Phase 2 — the full core mechanical-design surface, roughly 72 MCP tools.
Those commits are in the git history rather than in this file.

[Unreleased]: https://github.com/gchen19/AnkusDrive/compare/v0.9.1...HEAD
[0.9.1]: https://github.com/gchen19/AnkusDrive/compare/v0.9.0...v0.9.1
[0.9.0]: https://github.com/gchen19/AnkusDrive/compare/v0.8.0...v0.9.0
[0.8.0]: https://github.com/gchen19/AnkusDrive/compare/v0.7.0...v0.8.0
[0.7.0]: https://github.com/gchen19/AnkusDrive/compare/v0.6.0...v0.7.0
[0.6.0]: https://github.com/gchen19/AnkusDrive/compare/v0.5.7...v0.6.0
[0.5.7]: https://github.com/gchen19/AnkusDrive/compare/v0.5.6...v0.5.7
[0.5.6]: https://github.com/gchen19/AnkusDrive/compare/v0.5.5...v0.5.6
[0.5.5]: https://github.com/gchen19/AnkusDrive/compare/v0.5.4...v0.5.5
[0.5.4]: https://github.com/gchen19/AnkusDrive/compare/v0.5.3...v0.5.4
[0.5.3]: https://github.com/gchen19/AnkusDrive/compare/v0.5.2...v0.5.3
[0.5.2]: https://github.com/gchen19/AnkusDrive/compare/v0.5.1...v0.5.2
[0.5.1]: https://github.com/gchen19/AnkusDrive/compare/v0.5.0...v0.5.1
[0.5.0]: https://github.com/gchen19/AnkusDrive/compare/v0.4.0...v0.5.0
[0.4.0]: https://github.com/gchen19/AnkusDrive/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/gchen19/AnkusDrive/releases/tag/v0.3.0
