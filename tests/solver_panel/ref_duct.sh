#!/usr/bin/env bash
# S5's reference: the stepped tube as a 5 degree wedge, OpenFOAM simpleFoam, three meshes.
#   bash ref_duct.sh [cells across the small radius ...]     in the control image
set -e
. /usr/lib/openfoam/openfoam2512/etc/bashrc || true
for N in "${@:-10 20 40}"; do for n in $N; do
d=$(mktemp -d); cd "$d"; mkdir -p 0 constant system
python3 - "$n" <<'P'
import math, sys
n = int(sys.argv[1])
r1, r2, z1, z2 = 5e-3, 10e-3, 20e-3, 140e-3
c, s = math.cos(math.radians(2.5)), math.sin(math.radians(2.5))
hdr = lambda cls, obj: "FoamFile{version 2.0;format ascii;class %s;object %s;}\n" % (cls, obj)
pts, idx = [], {}
for z in (0, z1, z2):
    for r in (0, r1, r2):
        for sg in ((0,) if r == 0 else (-1, 1)):
            idx[z, r, sg] = len(pts)
            pts.append((r * c, sg * r * s, z))
def block(za, zb, ra, rb, nr, nz, gz):
    P = lambda z, r, sg: idx[z, r, 0 if r == 0 else sg]
    v = [P(za, ra, -1), P(za, rb, -1), P(za, rb, 1), P(za, ra, 1), P(zb, ra, -1), P(zb, rb, -1), P(zb, rb, 1), P(zb, ra, 1)]
    return "hex (%s) (%d 1 %d) simpleGrading (1 1 %g)" % (" ".join(map(str, v)), nr, nz, gz)
P = lambda z, r, sg: idx[z, r, 0 if r == 0 else sg]
f = lambda *a: "(" + " ".join(map(str, a)) + ")"
face_z = lambda z, a, b: f(P(z, a, -1), P(z, b, -1), P(z, b, 1), P(z, a, 1))
side = lambda za, zb, a, b, sg: f(P(za, a, sg), P(za, b, sg), P(zb, b, sg), P(zb, a, sg))
cyl = lambda za, zb, r: f(P(za, r, -1), P(za, r, 1), P(zb, r, 1), P(zb, r, -1))
rows = [(0, z1, 0, r1), (z1, z2, 0, r1), (z1, z2, r1, r2)]
open("system/blockMeshDict", "w").write(hdr("dictionary", "blockMeshDict") + "scale 1;\nvertices (" + "\n".join("(%.12g %.12g %.12g)" % p for p in pts) + ");\nblocks (\n" + "\n".join([
    block(0, z1, 0, r1, n, 2 * n, 0.5), block(z1, z2, 0, r1, n, 10 * n, 3), block(z1, z2, r1, r2, n, 10 * n, 3)]) + ");\nedges ();\nboundary (\n"
    + "inlet {type patch; faces (%s);}\n" % face_z(0, 0, r1) + "outlet {type patch; faces (%s %s);}\n" % (face_z(z2, 0, r1), face_z(z2, r1, r2))
    + "small {type wall; faces (%s);}\n" % cyl(0, z1, r1) + "step {type wall; faces (%s);}\n" % face_z(z1, r1, r2) + "wall {type wall; faces (%s);}\n" % cyl(z1, z2, r2)
    + "".join("w%d {type wedge; faces (%s);}\n" % (k, " ".join(side(*r, sg) for r in rows)) for k, sg in ((0, -1), (1, 1))) + ");\n")
fv = lambda name, cls, dim, val, bcs: open("0/" + name, "w").write(hdr(cls, name) + "dimensions %s;\ninternalField uniform %s;\nboundaryField {\n%s\nw0 {type wedge;} w1 {type wedge;}}\n" % (dim, val, bcs))
fv("U", "volVectorField", "[0 1 -1 0 0 0 0]", "(0 0 0.1)", """inlet {type fixedValue; value nonuniform List<vector> %d (%s);}
outlet {type inletOutlet; inletValue uniform (0 0 0); value uniform (0 0 0);} small {type noSlip;} step {type noSlip;} wall {type noSlip;}""" % (n, " ".join("(0 0 %.10g)" % (1 - ((i + 0.5) / n) ** 2) for i in range(n))))   # faces run from the axis out
fv("p", "volScalarField", "[0 2 -2 0 0 0 0]", "0", "inlet {type zeroGradient;} outlet {type fixedValue; value uniform 0;} small {type zeroGradient;} step {type zeroGradient;} wall {type zeroGradient;}")
open("constant/transportProperties", "w").write(hdr("dictionary", "transportProperties") + "transportModel Newtonian; nu 5e-5;")
open("constant/turbulenceProperties", "w").write(hdr("dictionary", "turbulenceProperties") + "simulationType laminar;")
open("system/fvSchemes", "w").write(hdr("dictionary", "fvSchemes") + "ddtSchemes{default steadyState;} gradSchemes{default Gauss linear;} divSchemes{default none; div(phi,U) Gauss linearUpwind grad(U); div((nuEff*dev2(T(grad(U))))) Gauss linear;} laplacianSchemes{default Gauss linear corrected;} interpolationSchemes{default linear;} snGradSchemes{default corrected;}")
open("system/fvSolution", "w").write(hdr("dictionary", "fvSolution") + "solvers{p{solver GAMG;smoother GaussSeidel;tolerance 1e-10;relTol 0.05;} U{solver smoothSolver;smoother symGaussSeidel;tolerance 1e-11;relTol 0.05;}} SIMPLE{consistent yes; residualControl{p 1e-7;U 1e-8;}} relaxationFactors{equations{U 0.9;}}")
open("system/controlDict", "w").write(hdr("dictionary", "controlDict") + """application simpleFoam; startFrom startTime; startTime 0; stopAt endTime; endTime 6000; deltaT 1; writeControl timeStep; writeInterval 6000; writeFormat ascii; writePrecision 10; runTimeModifiable no; allowSystemOperations 1;
functions { pin {type surfaceFieldValue; libs (fieldFunctionObjects); fields (p); operation areaAverage; regionType patch; name inlet; writeFields no; log no; writeControl onEnd;}
 tau {type wallShearStress; libs (fieldFunctionObjects); patches (wall); writeControl onEnd;} }""")
P
blockMesh > b.log; simpleFoam > s.log
python3 - "$n" <<'P'
import glob, re, sys
p = [l.split() for l in open(glob.glob("postProcessing/pin/*/surfaceFieldValue.dat")[0]) if l[0] != "#"][-1]
t = max((g for g in glob.glob("[0-9]*") if g != "0"), key=float)
txt = open(t + "/wallShearStress").read()
w = re.search(r"wall\s*\{[^}]*?List<vector>\s*\d+\s*\((.*?)\)\s*;", txt, re.S).group(1)
tz = [float(m.split()[2]) for m in re.findall(r"\(([^()]*)\)", w)]
n = int(sys.argv[1]); nz = 10 * n; g = 3 ** (1 / (nz - 1)); L = 0.12
d = [g ** i for i in range(nz)]; k = L / sum(d); zf = [0]
for x in d: zf.append(zf[-1] + x * k)
zc = [(a + b) / 2 for a, b in zip(zf, zf[1:])]
zero = [zc[i] + (zc[i + 1] - zc[i]) * tz[i] / (tz[i] - tz[i + 1]) for i in range(3, nz - 1) if tz[i] * tz[i + 1] < 0]
print(f"  S5 {n} cells across the small radius: iterations {t}, inlet minus outlet {900 * float(p[1]):.3f} Pa, wall shear changes sign {[round(1000 * z, 2) for z in zero]} mm after the step", flush=True)
P
rm -rf "$d"; done; done
