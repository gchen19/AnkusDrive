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
   passed all 18 panel tasks without it, and never called it when it was there. See
   [the panel](#the-agent-panel). The tools earn their place where there is no shell, where an
   answer needs a check on it, and where the solver is hard to drive.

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

## Family by family

| Family | Verdict on the solver | Main repairs | Still weak |
|---|---|---|---|
| Mechanisms | **Replaced** PyBullet with MuJoCo | Closed loops, CAD inertia, springs, stops, friction, gears, contact, reactions; gates on loop closure, energy and time step | No flexible links. A planet gear on a moving carrier needs a workaround. The force of hitting a stop depends on the time step |
| Impact | Own elastic solver first, CalculiX for plastic | Seconds instead of minutes; follows the part until it leaves the floor | Thin plates landing flat: contact time 23 to 55 % long (it warns). No fracture, no crash |
| Manufacturability | Own geometry checks | One ray caster for walls, undercuts and tool reach; rules per process; additive screen; flat patterns keep their holes | Works face by face. No feature recognition, tool, fastener or service access, casting depth, or toolpath time |
| Structural | Keep CalculiX | Buckling, thermal stress, prestress, contact, several bodies, reactions, principal stress | Bolt preload, tie, springs, bearing loads; harmonic sweep of a CAD part; angled composite plies |
| CFD | Keep OpenFOAM | Pressure between openings, mesh inside the pipe, regime checks, several outlets | Wing lift and drag, unsteady flow, rotating parts, heat transfer through a CAD body |
| Heat and EM | Keep Elmer and openEMS | One tool for heat, current and electrostatics on CAD solids; radiation between faces | Magnetostatics with saturation, force, torque; properties that vary with temperature |
| Optimisation | Keep | Never returns a design that breaks a limit; discrete variables; real parts in topology | The search can stop 1.5 to 4 % short of the best when a limit is active |
| Granular | Keep YADE | Hopper flow, wall friction | Size distributions, cones, cohesion. Slow |
| Acoustics, optics, moulding | Own solvers replace Bempp and KrakenOS | Sound power in seconds, rays on exact CAD faces, fill time in under a second | Muffler transmission loss. The two-phase moulding solve was not run to the end |

## Other open-source solvers

"Tested" means run here on the same problem as the incumbent. The rest is from package data and
documentation.

| Need | Candidate | Licence | Verdict |
|---|---|---|---|
| Mechanisms, contact | [MuJoCo](https://pypi.org/project/mujoco/) | Apache-2.0 | **Adopted.** Tested. Wheels for Linux, macOS and Windows; PyBullet has none past Python 3.11 |
| Flexible links, exact joints | [Exudyn](https://pypi.org/project/exudyn/) | BSD-like | **Next to add.** Tested: slider-crank torque within 0.1 % at a 1 ms step, where PyBullet was 4 % off |
| Joints, contact and flexible bodies in one | [Project Chrono](https://anaconda.org/conda-forge/pychrono) | BSD-3 | Tested, accurate. Conda only, and several of its solver settings fail silently |
| Motion of FreeCAD assemblies | Ondsel, inside FreeCAD | LGPL | Worth a trial: runs headless and needs no retyped joints. Gives motion, not forces |
| Crash, fracture | OpenRadioss | AGPL-3 | Wait. Reported closed in October 2026; the OpenCourant fork is months old |
| EM resonances on CAD | [NGSolve](https://pypi.org/project/ngsolve/) | LGPL-2.1 | **Good next step.** Tested: cavity modes within 0.02 % in 0.3 s. Installs with pip, unlike openEMS |
| Feature recognition for DFX | [quiddity](https://pypi.org/project/quiddity/) | Apache-2.0 | Evaluate first. Not tested |
| Machining time from real toolpaths | FreeCAD CAM | LGPL | Later. Already installed with FreeCAD |
| Stress limits in topology | [pyMOTO](https://pypi.org/project/pymoto/) | MIT | Later |
| Search with failing or discrete solves | [Optuna](https://pypi.org/project/optuna/) | MIT | Later |
| General FEM | code_aster, FEniCSx, MOOSE | various | No gap here that needs one |
| CFD | Code_Saturne, OpenLB, PyFR | various | Not better for flow on CAD parts |
| Robotics dynamics | Drake, Pinocchio, OpenSim | various | Not better for this use |

Two licence notes: PyPI lists gmsh 5 as AGPL-3, and CoolProp as MIT.

## The agent panel

PANEL
