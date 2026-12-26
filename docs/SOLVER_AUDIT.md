# Solver audit, December 2026

Do AnkusDrive's solver tools give the right answer to the questions engineers ask, and does an
agent do better with them than with the solvers and a shell? Every solver family of 0.7.0 was
audited through the MCP server, repaired, and then attacked by a second reviewer who had not
written the repair.

## The answers

1. **0.7.0's solver tools were often wrong, and said they were fine.** Of 145 off-design
   questions, 32 came back right, 76 came back wrong, and 37 got no answer. The same questions
   on the repaired tools: 145 right.
2. **The existing tests could not see it.** They ask each solver the textbook case its deck was
   written for, with the arguments that make it converge. None called a simulation tool over
   MCP, and a missing solver counted as a pass.
3. **A strong agent with a shell and the solvers does not need AnkusDrive for these tasks.** It
   passed all 18 panel tasks without it, for less money, and mostly ignored it when it was
   there. The tools earn their place where there is no shell. There they were slow to use, and
   are now 40 % cheaper with 60 % fewer tokens. See [the panel](#the-agent-panel).

The 145 questions were chosen from what the audit found, so 32 of 145 is not the share of all
answers that were right. It is a list of faults that existed, most of them in ordinary use.

## Before and after

| Family | Questions | 0.7.0 right | wrong | no answer | Now right |
|---|---|---|---|---|---|
| Structural FEM | 24 | 5 | 14 | 5 | 24 |
| Design optimisation, topology, granular | 24 | 5 | 17 | 2 | 24 |
| Acoustics, optics, moulding, FSI | 23 | 6 | 5 | 12 | 23 |
| Heat and electromagnetics | 20 | 4 | 13 | 3 | 20 |
| Manufacturability (DFX) | 20 | 6 | 13 | 1 | 20 |
| CFD | 19 | 4 | 12 | 3 | 19 |
| Mechanisms and impact | 15 | 2 | 2 | 11 | 15 |
| **All** | **145** | **32** | **76** | **37** | **145** |

Some of the "no answer" column is packaging: PyBullet was not in the solver image, and the
FreeCAD worker could not see optics solvers that were. Some is ability 0.7.0 did not have.

Run it: `python3 tests/solver_bench/run.py` ([how](../tests/solver_bench/README.md)). On the
heavy CI lane it runs with `--no-skips`, so an absent solver fails it.

## What was wrong

The same five causes ran through every family.

| Cause | Example in 0.7.0 |
|---|---|
| An input was dropped and the answer looked complete | `loop_closures` was accepted and ignored: a four-bar was simulated as an open chain. Any misspelt argument vanished |
| The gate checked the wrong thing | Two pressed blocks at 101 and 311 MPa, with supports that did not balance, came back `ok` |
| The oracle was the tool's own formula | Buckling was checked at one load. At 2.3 times critical it returned a safety factor of 1.72 |
| The default did not converge | Linear tetrahedra: 51 mm of deflection where beam theory gives 88 |
| A solve was reused after its input changed | Moving a hole left the cached temperature unchanged |

One fault is in CalculiX. Its multi-threaded equation solver (SPOOLES, Ubuntu's 2.21) is a race: 9
of 700 identical runs on a busy machine gave a wrong stress field, with exit code 0. On one
thread, 0 of 700 did. The new check that supports balance the load is what found it.
AnkusDrive now runs the equation solver on one thread.

## Questions no tool should answer

Right answers to fair questions are half of it. The other half is a question the model cannot
answer: turbulent flow in a laminar solve, stress past yield in a linear one, a viscosity in cP
where Pa.s is asked. The tools used to return a confident number for most of these.

The bench now asks each family such questions: a model outside its physics, a value in the wrong
unit, a magnitude no part has. A tool must refuse, or return its number marked not trusted, for the
right reason. Beside them stand controls, real work just inside each limit, which must stay
trusted. Some slips make another sensible question (a 25 um pipe is a capillary). Those are listed
as known gaps, with the reason.

The limits come from three places: published ranges of the correlations, material strengths and
properties, and one table of plausible magnitudes
([`plausibility.py`](../packages/ankusdrive-analysis/src/ankusdrive_analysis/plausibility.py)).
A few rest on engineering judgement, such as 500 times too strong for a gear.

Most were first written from memory. A check of about 240 of them against published sources bore out
93 and found 34 wrong or too tight, which have been changed: carbon steel's creep strength, weld length, stocky
clamped beams, slow flat plates, forced flow with buoyancy, large chains and the ends of
several bands. Page text was often out of reach, so many sources were read as search
extracts. No source was found, or none was looked for, for these. Treat them as judgement until
someone checks them against the standard:

- **Creep and wear**: how fast aluminium, titanium, magnesium, copper and cast iron lose their
  long-term strength in `creep_flag`, and quenched and tempered steel, which is held to carbon steel's curve;
  the coating hardness and wear depth limits of `wear_estimate`; a fatigue limit of 0.4 of tensile strength.
- **The table of magnitudes**: the ends of modulus, hardness, bulk density, bore, film coefficient,
  permittivity, electric field, current density, sound speed and the moulding rows; the
  strain at which rubber and plastics are taken to fail.
- **Machine elements**: the constants of the chain galling formula and the 40 m/s of `chain_drive`;
  the 10 m/s and the width limits of `gear_rating`; the pull and mass limits of `belt_drive`; press-fit
  friction and length; the weld leg's 0.5 to 75 mm.
- **Flow and heat**: the cylinder drag formula and most single drag coefficients of
  `cfd_body_drag`; the range of the hot-side-down plate; the slip and entry-loss limits.
- **Structures and FEM**: the coefficients for tipping beams in `plastic_collapse`; the 5 % of strain energy
  that marks a locked mesh; the highest yields assumed for a metal named without a grade.
- **Fields and making**: the highest permeability of drawn 304 and of AlNiCo; the smallest
  waveguide, end mill and micro-milled wall; which GD&T controls take no bonus (read in a tutorial, not in Y14.5).

## Family by family

| Family | Verdict on the solver | Main repairs | Still weak |
|---|---|---|---|
| Mechanisms | **Replaced** PyBullet with MuJoCo | Closed loops, CAD inertia, springs, stops, friction, gears, contact, reactions; gates on loop closure, energy and time step. Exudyn beside it for links that bend | Flexible links are uniform beams: no CAD parts, contact, stops, dry friction or whirling. A planet gear on a moving carrier needs a workaround. The force of hitting a stop depends on the time step |
| Impact | Own elastic solver first, CalculiX for plastic | Seconds instead of minutes; follows the part until it leaves the floor | Thin plates landing flat: contact time 23 to 55 % long (it warns). No fracture, no crash |
| Manufacturability | Own geometry checks | One ray caster for walls, undercuts and tool reach; rules per process; additive screen; flat patterns keep their holes. `access_check`: tools, screws, parts and hands on assemblies | Straight moves only, in a finite list of directions: no tilting a part out, no room kept for the hand on a tool. A press fit is "cannot tell". Only hexagon drives; slotted, cross and Torx screws come back unknown. Most tool sizes are typical, not from a standard. DFX rules still work face by face. No casting depth or toolpath time |
| Structural | Keep CalculiX | `fem_solve`, a study in one call with its convergence; buckling, thermal stress, prestress, contact, several bodies, reactions, principal stress. Since then bolt preload, pin loads on holes, springs and ties, in static and modal runs | A bolted joint takes minutes with friction, needs the bolt modelled as a solid, and cannot go into a buckling run; harmonic sweep of a CAD part; angled composite plies |
| CFD | Keep OpenFOAM | Pressure between openings, mesh inside the pipe, regime checks, several outlets | Wing lift and drag, unsteady flow, rotating parts, heat transfer through a CAD body |
| Heat and EM | Keep Elmer and openEMS, **add** NGSolve | One tool for heat, current and electrostatics on CAD solids; radiation between faces; cavity resonances with Q; magnetostatics with saturation, force and torque | Eddy currents and motion in CAD parts, lamination, magnets past their knee; open or coupled cavities; properties that vary with temperature |
| Optimisation | Keep | Never returns a design that breaks a limit; discrete variables; real parts in topology | The search can stop 1.5 to 4 % short of the best when a limit is active |
| Granular | Keep YADE | Hopper flow, wall friction | Size distributions, cones, cohesion. Slow |
| Acoustics, optics, moulding | Own solvers replace Bempp and KrakenOS | Sound power in seconds, rays on exact CAD faces, fill time in under a second | Muffler transmission loss. The two-phase moulding solve was not run to the end |

## Other open-source solvers

"Tested" means run here on the same problem as the incumbent. The rest is from package data and
documentation.

| Need | Candidate | Licence | Verdict |
| Mechanisms, contact | [MuJoCo](https://pypi.org/project/mujoco/) | Apache-2.0 | **Adopted.** Tested. Wheels for Linux, macOS and Windows; PyBullet has none past Python 3.11 |
| Flexible links, exact joints | [Exudyn](https://pypi.org/project/exudyn/) | BSD-like | **Adopted** for links that bend. Tested: slider-crank torque within 0.1 % at a 1 ms step, where PyBullet was 4 % off |
| Joints, contact and flexible bodies in one | [Project Chrono](https://anaconda.org/conda-forge/pychrono) | BSD-3 | Tested, accurate. Conda only, and several of its solver settings fail silently |
| Motion of FreeCAD assemblies | Ondsel, inside FreeCAD | LGPL | Worth a trial: runs headless and needs no retyped joints. Gives motion, not forces |
| Crash, fracture | OpenRadioss | AGPL-3 | Wait. Reported closed in October 2026; the OpenCourant fork is months old |
| EM resonances on CAD | [NGSolve](https://pypi.org/project/ngsolve/) | LGPL-2.1 | **Adopted**, for magnetostatics too. Installs with pip on Linux x86-64, macOS and Windows; no wheel for Linux on ARM |
| Feature recognition for DFX | [quiddity](https://pypi.org/project/quiddity/) | Apache-2.0 | **Not adopted.** Tested, [below](#quiddity-for-feature-recognition) |
| Machining time from real toolpaths | FreeCAD CAM | LGPL | Later. Already installed with FreeCAD |
| Stress limits in topology | [pyMOTO](https://pypi.org/project/pymoto/) | MIT | Later |
| Search with failing or discrete solves | [Optuna](https://pypi.org/project/optuna/) | MIT | Later |
| General FEM | code_aster, FEniCSx, MOOSE | various | No gap here that needs one |
| CFD | Code_Saturne, OpenLB, PyFR | various | Not better for flow on CAD parts |
| Robotics dynamics | Drake, Pinocchio, OpenSim | various | Not better for this use |

Two licence notes: PyPI lists gmsh 5 as AGPL-3, and CoolProp as MIT.

## quiddity for feature recognition

quiddity 0.7.3 on 13 parts with 96 planted features. The scores were the same after a STEP round
trip through FreeCAD.

| Parts | Right | Missed | False |
| 8 machined | 62 | 3 | 1 |
| 3 moulded | 16 | 6 | 2 |
| 2 sheet metal | 9 | 0 | 0 |
| **All** | **87** | **9** | **3** |

- Holes 39 of 41, fillets 27 of 27, ribs 7 of 7 (straight ribs come back as pads), bends 3 of 3.
  Pockets 3 of 6, bosses 2 of 6: it missed all four drafted ones.
- It lists features and gives no verdicts. On 9 parts with a planted defect and 2 clean ones,
  `dfm_check` named all 9 and passed the 2. quiddity reported an undercut cavity as a plain blind
  hole, which hides the defect.
- It does not recognise screws, which `access_check` needs, and wants Python 3.11 where AnkusDrive
  supports 3.10.

Worth another look if a feature list is wanted for its own sake, such as hole tables.

## The agent panel

18 engineering tasks, the same strong agent, three sets of hands, graded pass or fail
([how](../tests/solver_panel/README.md)). One trial per task.

| Hands | Version | Passed | Mean cost | Turns | Tokens | Called AnkusDrive |
|---|---|---|---|---|---|---|
| Solvers and a shell | | 18/18 | $0.14 | 5 | 50k | |
| Those plus AnkusDrive | 0.7.0 | 18/18 | $0.18 | 5 | 74k | 0/18 |
| Those plus AnkusDrive | now | 18/18 | $0.18 | 6 | 82k | 3/18 |
| AnkusDrive only, no shell | 0.7.0 | 18/18 | $0.51 | 37 | 497k | 13/18 |
| AnkusDrive only, no shell | now | 18/18 | $0.31 | 15 | 191k | 17/18 |

What it says:

- **With a shell, the agent writes its own script.** It is quick, right, and cheaper than the tools.
  Having AnkusDrive's tools listed adds about 30 % to its bill.
- **Without a shell, every task still gets done.** That is the case for the tools: a chat client has
  no other way to run a solver on a part.
- **Right answers did not make the tools cheaper.** A run after the solver repairs cost $0.49 and
  40 turns. `fem_solve` was already there, but no agent found it until the server's instructions
  named it. The transcripts showed where the turns went.

| Where the turns went | Change |
| Asking "is it done yet": 40 to 60 calls for one solve. The agent rendered pictures to pass the time, and one killed the session | `job_status` and `job_result` wait for the job |
| Building the same study again to check convergence, ten or more calls each time | `fem_solve`, named in the server's instructions; `fem_mesh` replaces the mesh |
| A model with two materials took over 120 s to write, and the session died with the document in it | FreeCAD's search replaced: 105 s became 2.4 s |

How far to trust it:

- One trial per task shows cost and behaviour, not a small difference in pass rate. All arms passing
  means the tasks are too easy to separate them on correctness.
- These changes were made after reading transcripts of these tasks. The saving on tasks nobody has
  read may be smaller.
- That earlier run had one failure in 36: with a shell, the agent stopped while its own
  solve was still running and wrote no answer. AnkusDrive was not involved.
- The runs cost about $40 of model use in all.

## What to do next

1. **Structural:** harmonic sweep of a CAD part, and bolts as beams, so that a flange with many of
   them solves in seconds. Bolt preload, bearing loads, springs and ties are done.
2. **Mechanisms:** flexible CAD parts, reduced to their low modes; stops and contact with flexible links; flexible rods moving through a guide.
3. **Manufacturability:** slotted, cross and Torx drives in `access_check`, then casting depth.
4. **EM:** eddy currents in CAD parts, and ports and openings on a cavity, both within reach of NGSolve.
5. **Panel:** twelve harder tasks exist (H1 to H12). Five are designs that are analysed again, and two
   cannot be met as asked. Still missing: a paid run on them, so whether they separate the arms is
   not known; more trials; and a weaker model, which may gain more from checked tools.
