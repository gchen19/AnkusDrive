"""S13's reference: drag of a round-nosed, flat-based pod at Re = 100, as a 5 degree wedge in
OpenFOAM simpleFoam on gmsh meshes. In the control image:

    /opt/cad/bin/python3 ref_pod.py SCALE [HALF_WIDTH_IN_DIAMETERS]      SCALE = cell size factor, 1, 0.7, 0.5 ...
"""
import math
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import gmsh

R, LEN, V, NU, RHO = 0.010, 0.030, 0.05, 1e-5, 1.2      # m: radius, straight length, speed; Re_D = 100


def mesh(path, s, far):
    g = gmsh.model.occ
    gmsh.initialize()
    gmsh.option.setNumber("General.Terminal", 0)
    xi, xo, h = -10 * 2 * R, 25 * 2 * R, far * 2 * R
    box = g.addRectangle(xi, 0, 0, xo - xi, h)
    pod = g.fuse([(2, g.addDisk(0, 0, 0, R, R))], [(2, g.addRectangle(0, -R, 0, LEN, 2 * R))])[0]
    g.cut([(2, box)], pod)
    g.synchronize()
    surf = gmsh.model.getEntities(2)
    f = gmsh.model.mesh.field
    wall = [t for _, t in gmsh.model.getBoundary(surf, oriented=False)
            if all(abs(a) < 0.05 for a in gmsh.model.getBoundingBox(1, t)) and gmsh.model.getBoundingBox(1, t)[4] > 1e-6]
    f.add("Distance", 1)
    f.setNumbers(1, "CurvesList", wall)
    f.setNumber(1, "Sampling", 400)
    f.add("MathEval", 2)                                  # 0.04 D at the wall, growing with distance
    f.setString(2, "F", f"{s}*(0.0006 + 0.09*F1 + 0*x)")
    f.add("Box", 3)                                       # the wake
    for k, v in dict(VIn=s * 0.0016, VOut=1, XMin=0, XMax=0.12, YMin=-1, YMax=0.016, ZMin=-1, ZMax=1, Thickness=0.0).items():
        f.setNumber(3, k, v)
    f.add("Min", 4)
    f.setNumbers(4, "FieldsList", [2, 3])
    f.setAsBackgroundMesh(4)
    for k in ("MeshSizeFromPoints", "MeshSizeFromCurvature", "MeshSizeExtendFromBoundary"):
        gmsh.option.setNumber("Mesh." + k, 0)
    a = math.radians(5)
    g.rotate(surf, 0, 0, 0, 1, 0, 0, -a / 2)
    out = g.revolve(surf, 0, 0, 0, 1, 0, 0, a, numElements=[1], recombine=True)
    g.synchronize()
    vol = [t for d, t in out if d == 3]
    names = {"w0": [surf[0][1]], "w1": [out[0][1]], "inlet": [], "outlet": [], "side": [], "pod": []}
    for d, t in gmsh.model.getBoundary([(3, vol[0])], oriented=False):
        b = gmsh.model.getBoundingBox(2, t)
        if t in names["w0"] + names["w1"]:
            continue
        key = "inlet" if b[3] < xi + 1e-4 else "outlet" if b[0] > xo - 1e-4 else "side" if b[4] > h * 0.9 else "pod"
        names[key].append(t)
    for k, ts in names.items():
        gmsh.model.addPhysicalGroup(2, ts, name=k)
    gmsh.model.addPhysicalGroup(3, vol, name="fluid")
    gmsh.model.mesh.generate(3)
    gmsh.option.setNumber("Mesh.MshFileVersion", 2.2)
    gmsh.write(str(path))
    gmsh.finalize()


def head(cls, obj):
    return "FoamFile{version 2.0;format ascii;class %s;object %s;}\n" % (cls, obj)


def main(s, far):
    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        for k in ("0", "constant", "system"):
            (d / k).mkdir()
        mesh(d / "m.msh", s, far)
        put = lambda name, cls, text: (d / name).write_text(head(cls, Path(name).name) + text, encoding="utf-8")  # noqa: E731
        w = "w0{type wedge;} w1{type wedge;}"
        put("0/U", "volVectorField", f"dimensions [0 1 -1 0 0 0 0]; internalField uniform ({V} 0 0); boundaryField{{"
            f"inlet{{type fixedValue; value uniform ({V} 0 0);}} side{{type slip;}} outlet{{type zeroGradient;}} pod{{type noSlip;}} {w}}}")
        put("0/p", "volScalarField", "dimensions [0 2 -2 0 0 0 0]; internalField uniform 0; boundaryField{inlet{type zeroGradient;} "
            f"side{{type zeroGradient;}} outlet{{type fixedValue; value uniform 0;}} pod{{type zeroGradient;}} {w}}}")
        put("constant/transportProperties", "dictionary", f"transportModel Newtonian; nu {NU};")
        put("constant/turbulenceProperties", "dictionary", "simulationType laminar;")
        put("system/fvSchemes", "dictionary", "ddtSchemes{default steadyState;} gradSchemes{default pointCellsLeastSquares;} divSchemes{default none; "
            "div(phi,U) Gauss linearUpwind grad(U); div((nuEff*dev2(T(grad(U))))) Gauss linear;} laplacianSchemes{default Gauss linear corrected;} "
            "interpolationSchemes{default linear;} snGradSchemes{default corrected;}")
        put("system/fvSolution", "dictionary", "solvers{p{solver GAMG;smoother GaussSeidel;tolerance 1e-9;relTol 0.05;} U{solver smoothSolver;"
            "smoother symGaussSeidel;tolerance 1e-10;relTol 0.1;}} SIMPLE{nNonOrthogonalCorrectors 1; consistent yes; residualControl{p 1e-5;U 1e-6;}} "
            "relaxationFactors{equations{U 0.9;}}")
        put("system/controlDict", "dictionary", "application simpleFoam; startFrom startTime; startTime 0; stopAt endTime; endTime 3000; deltaT 1; "
            "writeControl timeStep; writeInterval 3000; writePrecision 10; functions{f{type forces; libs (forces); patches (pod); rho rhoInf; "
            f"rhoInf {RHO}; CofR (0 0 0); log no;}}}}")
        run = lambda c: subprocess.run(["bash", "-c", ". /usr/lib/openfoam/openfoam2512/etc/bashrc; " + c], cwd=d, capture_output=True, text=True)  # noqa: E731
        r = run("gmshToFoam m.msh && sed -i -E '/^ *w[01]$/,/}/ s/type +patch/type wedge/; /^ *pod$/,/}/ s/type +patch/type wall/' constant/polyMesh/boundary && checkMesh > c.log; simpleFoam > s.log 2>&1; tail -5 s.log")
        out = sorted((d / "postProcessing").rglob("force*.dat"))
        if not out:
            sys.exit(r.stdout[-1500:] + r.stderr[-1500:])
        last = [float(x) for x in re.findall(r"[-+.\deE]+", out[0].read_text(encoding="utf-8").strip().splitlines()[-1])]
        force = last[1] * 360 / 5
        cells = re.search(r"cells: +(\d+)", (d / "c.log").read_text(encoding="utf-8"))
        cd = force / (0.5 * RHO * V * V * math.pi * R * R)
        print(f"  S13 scale {s}, sides at {far} D: {cells and cells[1]} cells, {int(last[0])} iterations, drag {force * 1e6:.4f} uN, Cd {cd:.4f} "
              f"(pressure {last[4] * 72e6:.3f}, friction {last[7] * 72e6:.3f} uN)", flush=True)


if __name__ == "__main__":
    main(float(sys.argv[1]), float(sys.argv[2]) if len(sys.argv) > 2 else 10.0)
