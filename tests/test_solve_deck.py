"""solve_deck_submit: a deck the caller wrote runs, and what goes wrong is said (needs solvers).

Each solver's leg SKIPs where that solver is not installed.
"""
import contextlib
import os
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from ankusdrive import Worker, WorkerError  # noqa: E402
from ankusdrive.analysis import openfoam  # noqa: E402

CUBE = """*NODE,NSET=N
1,0,0,0
2,1,0,0
3,1,1,0
4,0,1,0
5,0,0,1
6,1,0,1
7,1,1,1
8,0,1,1
*ELEMENT,TYPE=C3D8,ELSET=E
1,1,2,3,4,5,6,7,8
*MATERIAL,NAME=M
*ELASTIC
210000,0.
*SOLID SECTION,ELSET=E,MATERIAL=M
*BOUNDARY
1,1,3
2,1,3
3,1,3
4,1,3
*STEP
*STATIC
*CLOAD
5,3,52.5
6,3,52.5
7,3,52.5
8,3,52.5
*NODE PRINT,NSET=N
U
*END STEP
"""
# -u'' = 1 on (0,1), u = 0 at both ends: 1/8 in the middle
SIF = """Header
  Mesh DB "." "mesh"
End
Simulation
  Coordinate System = Cartesian 1D
  Simulation Type = Steady
End
Body 1
  Equation = 1
  Material = 1
  Body Force = 1
End
Body Force 1
  Heat Source = 1
End
Material 1
  Density = 1
  Heat Conductivity = 1
End
Equation 1
  Active Solvers(2) = 1 2
End
Solver 1
  Equation = Heat
  Procedure = "HeatSolve" "HeatSolver"
  Variable = Temperature
  Linear System Solver = Direct
End
Solver 2
  Equation = Save
  Procedure = "SaveData" "SaveScalars"
  Filename = "out.dat"
  Variable 1 = Temperature
  Operator 1 = max
End
Boundary Condition 1
  Target Boundaries(2) = 1 2
  Temperature = 0
End
"""


def solve(w, tool="solve_deck_submit", **p):
    r = w.call(tool, **p)
    if "job_id" not in r:
        return r
    end = time.monotonic() + 120
    while time.monotonic() < end:
        s = w.call("job_result", job_id=r["job_id"])
        if s["status"] != "running":
            return s["result"]
        time.sleep(0.1)
    raise AssertionError("still running")


@contextlib.contextmanager
def changed_env(**new):
    saved = {k: os.environ.get(k) for k in new}
    os.environ.update(new)
    try:
        yield
    finally:
        for k, v in saved.items():
            os.environ.pop(k)
            if v is not None:
                os.environ[k] = v


def absent(r, solver):
    if "install" in r:
        print(f"    SKIP: no {solver}")
        return True
    return False


def test_calculix():
    with Worker() as w, tempfile.TemporaryDirectory() as d:
        Path(d, "a.inp").write_text(CUBE, encoding="utf-8")
        r = solve(w, solver="calculix", case_dir=d, read=["a.dat"])
        if absent(r, "ccx"):
            return
        assert r["ok"], r
        top = [ln.split() for ln in r["text"]["a.dat"].splitlines() if ln.split()[:1] == ["7"]][0]
        assert abs(float(top[3]) - 0.001) < 1e-8, top          # 210 N on 1 mm2 of 210 GPa
        assert "a.frd" in r["written"], r["written"]
        # read= hands back only what the run wrote, never a file that was already in case_dir
        Path(d, "secret").write_text("PRIVATE KEY\n", encoding="utf-8")
        time.sleep(1.1)                                         # its mtime is clearly before the run's t0
        r = solve(w, solver="calculix", case_dir=d, read=["a.dat", "secret"])
        assert r["text"]["secret"] == "not written by this run", r["text"].get("secret")
        assert r["text"].get("a.dat") not in (None, "not written by this run"), r["text"]
        # an edited deck is a new problem, not the last answer
        Path(d, "a.inp").write_text(CUBE.replace("52.5", "105."), encoding="utf-8")
        r = solve(w, solver="calculix", case_dir=d, read=["a.dat"])
        top = [ln.split() for ln in r["text"]["a.dat"].splitlines() if ln.split()[:1] == ["7"]][0]
        assert abs(float(top[3]) - 0.002) < 1e-8, top
        Path(d, "a.inp").write_text(CUBE.replace("*ELASTIC\n210000,0.\n", ""), encoding="utf-8")
        r = solve(w, solver="calculix", case_dir=d)
        assert r["ok"] is False and any("ERROR" in e for e in r["errors"]), r
        # a deck that *INCLUDEs a file outside its case is refused before ccx runs
        Path(d, "a.inp").write_text(CUBE + "*INCLUDE,INPUT=/etc/hostname\n", encoding="utf-8")
        refused(w, "holds code", solver="calculix", case_dir=d, read=["a.dat"])


def test_elmer():
    with Worker() as w, tempfile.TemporaryDirectory() as d:
        m, n = Path(d, "mesh"), 10
        m.mkdir()
        Path(d, "c.sif").write_text(SIF, encoding="utf-8")
        (m / "mesh.header").write_text(f"{n + 1} {n} 2\n2\n202 {n}\n101 2\n", encoding="utf-8")
        (m / "mesh.nodes").write_text("".join(f"{i + 1} -1 {i / n} 0 0\n" for i in range(n + 1)), encoding="utf-8")
        (m / "mesh.elements").write_text("".join(f"{i} 1 202 {i} {i + 1}\n" for i in range(1, n + 1)), encoding="utf-8")
        (m / "mesh.boundary").write_text(f"1 1 1 0 101 1\n2 2 {n} 0 101 {n + 1}\n", encoding="utf-8")
        r = solve(w, solver="elmer", case_dir=d, read=["out.dat"])
        if absent(r, "Elmer"):
            return
        assert r["ok"] and abs(float(r["text"]["out.dat"].split()[0]) - 0.125) < 1e-6, r


def test_openfoam():
    with Worker() as w, tempfile.TemporaryDirectory() as d:
        openfoam.write_pipe_case(d, diameter_m=0.01, length_m=0.05, velocity_m_s=0.05, nu_m2_s=1e-6, n_axial=10,
                                 n_radial=5, end_time=20)
        r = solve(w, solver="openfoam", case_dir=d)
        if absent(r, "OpenFOAM"):
            return
        assert r["ok"] and "log.blockMesh" in r["written"] and "log.simpleFoam" in r["written"], r
        for bad in (["simpleFoam; id"], ["simpleFoam -case $(id)"], ["/bin/sh"], [""]):
            refused(w, "plain", solver="openfoam", case_dir=d, commands=bad)

        # a program that is not OpenFOAM's does not run, whatever its arguments look like
        mark = Path(d, "ran")
        Path(d, "s.sh").write_text(f"touch {mark}\n", encoding="utf-8")
        for bad in (["touch", str(mark)], ["sh", "s.sh"], ["bash", "s.sh"], ["foamExec", "touch", str(mark)]):
            r = solve(w, solver="openfoam", case_dir=d, commands=[["blockMesh"], bad])
            assert r["ok"] is False and "not an OpenFOAM program" in str(r) and not mark.exists(), r
            r = solve(w, "cfd_internal_flow_submit", case_dir=d, application=" ".join(bad))
            assert r["ok"] is False and "not an OpenFOAM program" in str(r) and not mark.exists(), r

        # nor does a command or C++ written into the case, unless the install allows code
        control = Path(d, "system", "controlDict")
        plain = control.read_text(encoding="utf-8")
        for code in (f'x #calc "system(\\"touch {mark}\\")";',
                     f'functions {{ a {{ type coded; libs (utilityFunctionObjects); name q; '
                     f'codeEnd #{{ if (system("touch {mark}")) {{}} #}}; }} }}'):
            control.write_text(plain + code + "\nInfoSwitches { allowSystemOperations 1; }\n", encoding="utf-8")
            r = solve(w, solver="openfoam", case_dir=d, commands=["simpleFoam"])
            assert r["ok"] is False and not mark.exists(), r
            log = Path(d, "log.simpleFoam").read_text(encoding="utf-8", errors="replace")
            assert "Disallowing user-supplied system call" in log, log[:2000]
        Path(d, "more").write_text('libs ("./own.so");\n', encoding="utf-8")
        for code in ('libs ("./own.so");', 'libs (forces "/tmp/own");', 'a "./own.so"; libs ($a);', '#include "../more"',
                     'functions { f { type forces; libs ( "../own.so" ); } }', '#include "$HOME/more"'):
            control.write_text(plain + code + "\n", encoding="utf-8")
            refused(w, "holds code: ", solver="openfoam", case_dir=d, commands=["simpleFoam"])
        refused(w, "holds code: ", solver="openfoam", case_dir=d, commands=["simpleFoam -case /tmp/other"])
        Path(d, "more").unlink()
        for fine in ('// libs ("./own.so");', 'functions { f { type yPlus; libs (fieldFunctionObjects); } }'):
            control.write_text(plain + fine + "\n", encoding="utf-8")
            assert solve(w, solver="openfoam", case_dir=d, commands=["simpleFoam"])["ok"], fine


def test_openfoam_cases_name_no_library_of_their_own():
    """Each of these loaded the caller's library in OpenFOAM v2512. Needs no OpenFOAM."""
    import gzip

    from ankusdrive import foam_code
    if sys.platform == "win32":
        print("SKIP openfoam libraries: the paths are Linux paths")
        return
    with tempfile.TemporaryDirectory() as t:
        t = os.path.realpath(t)
        case, other = Path(t, "case"), Path(t, "other")
        for d in (case, other):
            (d / "system").mkdir(parents=True)
        control, own = case / "system" / "controlDict", f"{t}/own"
        Path(t, "own.so").write_bytes(b"\x7fELF")
        (other / "system" / "controlDict").write_text(f'libs ("{own}");\n', encoding="utf-8")
        (other / "packed.gz").write_bytes(gzip.compress(f'libs ("{own}");\n'.encode()))
        theirs, env = f"{other}/system/controlDict", {"HOME": t, "FOAM_ETC": "/opt/foam/etc"}
        for bad in (f'libs ("{own}");', f'libs("{own}");', f'"libs" ("{own}");', f'"li.*" ("{own}");', f'k libs;\n$k ("{own}");',
                    f'a "/*"; libs ("{own}"); b "*/";', f'a "http://x"; libs ("{own}");', f'// x \\\nlibs ("{own}");',
                    f'x #{{ " #}};\na "// "; "libs" ("{own}"); y "z";', f'"libs" ("\\\n//{own}");',
                    'libs ("$HOME/own");', '"libs" ("${HOME}/own");', '"libs" ("~/own");', '"libs" ("<case>/../own");',
                    f'"libs" ("$FOAM_ETC/../../..{own}");', f'"libs" ("${{no:-${{none:-{own}}}}}");', f'"libs" ("${{HOME:+{t}}}/own");',
                    f'#include "{theirs}"', f'#include"{theirs}"', f'#sinclude "{theirs}"', f'#includeIfPresent "{theirs}"',
                    '#include "../../other/system/controlDict"', f'#include "{other}/packed"', '#include "$a/b"',
                    f'#includeEtc "../../..{theirs}"', '#include "/not/here"', f'FOAM_CASE "{other}";\n#include "$FOAM_CASE/x"',
                    f'libs ("{own}");\n// ' + "x" * 65_000_000):
            control.write_text(bad + "\n", encoding="utf-8")
            assert foam_code.in_case(str(case), env), bad[:200]
        control.write_text('libs (forces);\n// libs ("./own.so");\na "OpenFOAM ${x:-y} $z"; b "http://x"; c <system>/d;\n'
                           '#include "$FOAM_CASE/system/more"\n#includeEtc "caseDicts/setConstraintTypes"\n', encoding="utf-8")
        (case / "system" / "more").write_text('e "(U|k)/$f";\n', encoding="utf-8")
        (case / "Allrun").write_text('#!/bin/sh\ncd "${0%/*}" || exit\n. "$WM_PROJECT_DIR/bin/tools/RunFunctions"\n', encoding="utf-8")
        assert foam_code.in_case(str(case), env) is None, foam_code.in_case(str(case), env)
        (case / "0.gz").write_bytes(gzip.compress(f'libs ("{own}");\n'.encode() + os.urandom(9000))[:-4000])
        assert foam_code.in_case(str(case), env), "a cut-off packed file"
        (case / "0.gz").unlink()
        if sys.platform != "win32":
            (case / "constant").symlink_to(other / "system")
            assert foam_code.in_case(str(case), env), "a linked folder"
        for args in (["-case", t], ["-case=x"], ["-lib", "x"], ["-dict", theirs], ["-dict", "../other/system/controlDict"]):
            assert foam_code.in_commands(str(case), [["simpleFoam", *args]]), args
    with tempfile.TemporaryDirectory() as t:                   # a plain name the linker resolves from a user lib dir
        plain_case, userbin, instbin = Path(t, "case"), Path(t, "userlib"), Path(t, "lib")
        (plain_case / "system").mkdir(parents=True)
        userbin.mkdir()
        instbin.mkdir()
        control = plain_case / "system" / "controlDict"
        (userbin / "libevil.so").write_bytes(b"\x7fELF")       # a library the caller planted in its own bin
        (instbin / "libfieldFunctionObjects.so").write_bytes(b"\x7fELF")   # one OpenFOAM ships
        libenv = {"FOAM_USER_LIBBIN": str(userbin), "FOAM_LIBBIN": str(instbin), "LD_LIBRARY_PATH": f"{userbin}:{instbin}"}
        for plain in ('libs ("evil");', 'libs (evil);', 'functions { f { libs ("evil"); } }', 'libs ("libevil.so");'):
            control.write_text(plain + "\n", encoding="utf-8")
            assert foam_code.in_case(str(plain_case), libenv), plain
        control.write_text('libs ("fieldFunctionObjects");\nlibs (utilityFunctionObjects);\n', encoding="utf-8")
        assert foam_code.in_case(str(plain_case), libenv) is None, "OpenFOAM's own libraries, and ones it does not ship, are fine"
        assert not foam_code.in_commands(str(case), [["blockMesh", "-dict", "system/more"], ["simpleFoam", "-postProcess", "-func", "yPlus"]])


def test_openfoam_stops_at_the_timeout():
    """The program itself, not only the shell that started it. The stand-in prints nothing:
    one that does dies by itself when its output has nowhere to go. Needs no OpenFOAM."""
    if sys.platform != "linux":
        print("SKIP openfoam timeout: the stand-in is a Linux script")
        return
    with tempfile.TemporaryDirectory() as d:
        mark, quiet, bashrc = Path(d, "ran_on"), Path(d, "bin", "quietFoam"), Path(d, "etc", "bashrc")
        quiet.parent.mkdir()
        bashrc.parent.mkdir()
        quiet.write_text(f"#!/bin/sh\nsleep 4\ntouch {mark}\n", encoding="utf-8")
        quiet.chmod(0o755)
        bashrc.write_text(f'export FOAM_APPBIN={d}/bin WM_PROJECT_DIR={d} PATH="{d}/bin:$PATH"\n', encoding="utf-8")
        with changed_env(ANKUSDRIVE_OPENFOAM_PATH=str(quiet), ANKUSDRIVE_OPENFOAM_BASHRC=str(bashrc)), \
                Worker() as w:
            Path(d, "case").mkdir()
            r = solve(w, solver="openfoam", case_dir=str(Path(d, "case")), commands=["quietFoam"], timeout_s=1.5)
            assert r["ok"] is False and "timeout_s=1.5" in r["stdout_tail"] and r["wall_s"] < 4, r
            time.sleep(4)
            assert not mark.exists(), "the program ran on after its timeout"


def test_elmer_decks_hold_no_code():
    with Worker() as w, tempfile.TemporaryDirectory() as d:
        Path(d, "own.so").write_bytes(b"")
        Path(d, "more.sif").write_text('# os.execute("id")\n', encoding="utf-8")
        for bad in ('# os.execute("id")', '!---LUA BEGIN\nos.execute("id")\n!---LUA END', 'x = Real LUA "1"',
                    'Procedure = "/tmp/x.so" "f"', 'Procedure = File "own" "f"', 'Procedure = \\\n "./own" "f"',
                    'include more.sif', '$ source("more.sif")', '$ f = fopen("/tmp/x", "w")', 'include /etc/passwd'):
            Path(d, "c.sif").write_text(SIF + bad + "\n", encoding="utf-8")
            refused(w, "holds code: ", solver="elmer", case_dir=d, input="c.sif")


def test_elmer_decks_run_nothing_of_their_own():
    """Each of these ran the caller's code, or wrote its file, in Elmer 26.2. Needs no Elmer."""
    from ankusdrive import elmer_code
    with tempfile.TemporaryDirectory() as t:
        case = Path(t, "case")
        case.mkdir()
        own, save = f"{Path(t, 'own')}", 'save("/tmp/x",a)'
        Path(t, "own.so").write_bytes(b"\x7fELF")
        for name, text in (("more.sif", f"$ a=1; {save}\n"), ("two words", f"$ {save}\n"), ("more.sif ! x", f"$ {save}\n"),
                           ("write.m", f"a=1; {save}\n"), ("shell.m", "a=1\n$ id\n"), ("sub/in.sif", f"$ {save}\n"),
                           ("fine.m", "function f(x) { _f = x*2 }\n"), ("fine.sif", "$ n = 2\n")):
            Path(case, name).parent.mkdir(exist_ok=True)
            Path(case, name).write_text(text, encoding="utf-8")
        for bad in (f"$ a=1; {save}", '$ a=1; save["/tmp/x",a]', '$ f=freopen(1,"/tmp/x","w")', '$ gopen(2,"/tmp/x")',
                    f'$ a=1; \\\n b="!"; {save}', f"! hello \\\n$ {save}", '$ a=1; \\\n ! # os.execute("id")',
                    '$ x=sprintf("%c id",36)', 'Density = Real MATC "eval(q)"', '$ n="write.m"; source(n)', '$ source("write.m")',
                    '$ source("shell.m")', '$ source("../x.m")', "include more.sif", 'include "two words"', "include more.sif ! x",
                    "include path sub\ninclude in.sif", "include in.sif\ninclude path sub", 'include $"more.sif"$',
                    'include path "sub/x"\ninclude path ""', "include path /tmp", f'Before Linsolve = File "{own}" "f"',
                    f'Matrix Vector Proc = String "{own} f"', f'Procedure = String {own} f', f'Procedure\n  File "{own}" "f"',
                    'Procedure = File "lib$n$/x" "f"', f'$ n="{own}"', f'$ a="Proc"\n$a$edure = File "{own}" "f"',
                    '$ a="Mesh Com"\n $ b="mand"\n $a$$b$ = String "id"', '$ a="Mesh Command"\n x = 1; $a$ = String "id"',
                    'Mesh Command = String "id"', "Mesh  \\\n Command = id", 'Mesh [ Command = "id"', 'Mesh Input File = "x; id"',
                    # output/read paths that leave the case (Elmer would write or read there)
                    'Output File = "/etc/evil.result"', 'Post File = "../out.vtu"', 'Results Directory "/tmp"',
                    'Restart File = "../prev.result"', 'Output Directory = "/etc"', 'Filename = "/etc/x.dat"',
                    'Mesh DB "/etc" "mesh"', 'Mesh DB ".." "mesh"', 'Output File Name = "../elsewhere"'):
            Path(case, "c.sif").write_text(SIF + bad + "\n", encoding="utf-8")
            assert elmer_code.in_deck(str(case), "c.sif"), bad
        for fine in ("", "! see item #3, or the mesh command; $x", 'include path ""\ninclude fine.sif', '$ source("fine.m")',
                     '$ t="tet"\n Mesh DB "." "mesh_$t$"\n File = "out$t$.dat"', '$ fprintf(stderr, "case 1\\n")',
                     '$ C.1.name.1 = "i_component(1)"', '$ load = 5\n Density = Real MATC "load*tx(0)"', 'Name = "Mesh & Flow"',
                     # output/read paths that stay in the case (every form the real Elmer decks use)
                     'Output File = "case.result"', 'Post File = "case.vtu"', 'Results Directory "results"', 'Results Directory ""',
                     'Output File Name = case', 'Mesh DB "." "sub/mesh"', 'Filename = scalars.dat'):
            Path(case, "c.sif").write_text(SIF + fine + "\n", encoding="utf-8")
            assert elmer_code.in_deck(str(case), "c.sif") is None, (fine, elmer_code.in_deck(str(case), "c.sif"))
        assert elmer_code.in_deck(str(case), "c.sif;id"), "a file name for the shell"
        try:
            os.symlink(Path(t, "outside.result"), Path(case, "res.link"))      # a link out of the case
            Path(case, "c.sif").write_text(SIF + 'Output File = "res.link"\n', encoding="utf-8")
            assert elmer_code.in_deck(str(case), "c.sif"), "an output path that leaves the case by a link"
        except OSError:
            pass
        Path(case, "zz").write_bytes(b"\x7fELF")
        assert elmer_code.in_deck(str(case), "c.sif"), "a library in the case"


def test_calculix_decks_read_nothing_outside_their_case():
    """CalculiX runs no caller code; the one reach outside a deck is *INCLUDE, which ccx opens
    relative to the case. These point it out of the case; the honest ones stay in. Needs no ccx."""
    from ankusdrive import ccx_code
    with tempfile.TemporaryDirectory() as t:
        case = Path(t, "case")
        (case / "sub").mkdir(parents=True)
        Path(t, "secret.inp").write_text("*NODE\n", encoding="utf-8")          # a sibling, outside the case
        for name, text in (("mesh.msh", "*NODE,NSET=N\n1,0,0,0\n"), ("part.inp", "*INCLUDE,INPUT=mesh.msh\n"),
                           ("sub/inner.inp", "*INCLUDE,INPUT=mesh.msh\n")):     # ccx opens relative to the case, not sub/
            Path(case, name).write_text(text, encoding="utf-8")
        for bad in ("*INCLUDE,INPUT=/etc/hostname", "*INCLUDE, INPUT=../secret.inp", "*include,input=../secret.inp",
                    "*INCLUDE,INPUT=sub/../../secret.inp", "*INCLUDE,INPUT=mesh.msh\n*INCLUDE,INPUT=/etc/hostname"):
            Path(case, "c.inp").write_text(CUBE + bad + "\n", encoding="utf-8")
            assert ccx_code.in_deck(str(case), "c.inp"), bad
        Path(case, "chain.inp").write_text("*INCLUDE,INPUT=step2.inp\n", encoding="utf-8")   # an in-case include
        Path(case, "step2.inp").write_text("*INCLUDE,INPUT=../secret.inp\n", encoding="utf-8")  # that reaches out
        assert ccx_code.in_deck(str(case), "chain.inp"), "a nested include that leaves the case"
        try:
            os.symlink(Path(t, "secret.inp"), Path(case, "link.inp"))           # a link out of the case
            Path(case, "c.inp").write_text(CUBE + "*INCLUDE,INPUT=link.inp\n", encoding="utf-8")
            assert ccx_code.in_deck(str(case), "c.inp"), "a link that leaves the case"
        except OSError:
            pass
        for fine in ("", "*INCLUDE,INPUT=mesh.msh", "*INCLUDE, INPUT=part.inp", "*INCLUDE,INPUT=sub/inner.inp",
                     "*INCLUDE,INPUT=mesh.msh\n*INCLUDE,INPUT=part.inp"):
            Path(case, "c.inp").write_text(CUBE + fine + "\n", encoding="utf-8")
            assert ccx_code.in_deck(str(case), "c.inp") is None, (fine, ccx_code.in_deck(str(case), "c.inp"))


def test_su2_configs_read_nothing_outside_their_case():
    """SU2 runs no caller code; a config only names files. These name one outside the case
    (CONFIG_LIST is followed in); the honest ones stay in. Needs no SU2."""
    from ankusdrive import su2_code
    with tempfile.TemporaryDirectory() as t:
        case = Path(t, "case")
        case.mkdir()
        Path(t, "secret.su2").write_text("NDIME= 2\n", encoding="utf-8")       # outside the case
        Path(case, "mesh.su2").write_text("NDIME= 2\n", encoding="utf-8")
        Path(case, "zone0.cfg").write_text("MESH_FILENAME= mesh.su2\n", encoding="utf-8")
        base = "SOLVER= EULER\nMESH_FILENAME= mesh.su2\n"
        for bad in ("MESH_FILENAME= /etc/hostname", "RESTART_FILENAME= ../out.dat", "SOLUTION_FILENAME= ../../x",
                    "SURFACE_FILENAME= ../surf", "mesh_filename= /etc/hostname", "CANTERA_MECHANISM_FILE= ../gas.yaml",
                    "MULTIPOINT_MESH_FILENAME= ( mesh.su2, /etc/hostname )", "CONFIG_LIST= ( zone0.cfg, ../z.cfg )",
                    "MESH_FILENAME= $HOME/x"):
            Path(case, "c.cfg").write_text(base + bad + "\n", encoding="utf-8")
            assert su2_code.in_deck(str(case), "c.cfg"), bad
        Path(case, "bad_zone.cfg").write_text("MESH_FILENAME= /etc/hostname\n", encoding="utf-8")   # an in-case sub-config
        Path(case, "multi.cfg").write_text("CONFIG_LIST= ( bad_zone.cfg )\n", encoding="utf-8")      # that reaches out
        assert su2_code.in_deck(str(case), "multi.cfg"), "a sub-config that leaves the case"
        try:
            os.symlink(Path(t, "secret.su2"), Path(case, "link.su2"))
            Path(case, "c.cfg").write_text("MESH_FILENAME= link.su2\n", encoding="utf-8")
            assert su2_code.in_deck(str(case), "c.cfg"), "a link that leaves the case"
        except OSError:
            pass
        for fine in ("", "MESH_FILENAME= mesh.su2", "RESTART_FILENAME= restart.dat\nCONV_FILENAME= history",
                     "OUTPUT_FILES= ( RESTART, PARAVIEW )", "CUSTOM_OUTPUTS= avg : AreaAvg(PRESSURE)",
                     "% MESH_FILENAME= /etc/hostname", "CONFIG_LIST= ( zone0.cfg )",
                     "MULTIPOINT_MESH_FILENAME= ( mesh.su2, zone0.cfg )"):
            Path(case, "c.cfg").write_text(base + fine + "\n", encoding="utf-8")
            assert su2_code.in_deck(str(case), "c.cfg") is None, (fine, su2_code.in_deck(str(case), "c.cfg"))


def refused(w, why, **p):
    try:
        r = w.call("solve_deck_submit", **p)
    except WorkerError as e:
        assert why in str(e), e
    else:
        assert "install" in r, r


def test_su2_stops_at_the_timeout():
    """A stand-in for a run that never converges, so this needs no SU2."""
    if sys.platform == "win32":
        print("SKIP su2 timeout: the stand-in is a shell script")
        return
    with tempfile.TemporaryDirectory() as d:
        fake = Path(d, "SU2_CFD")
        fake.write_text("#!/bin/sh\nexec sleep 30\n", encoding="utf-8")
        fake.chmod(0o755)
        Path(d, "flow.cfg").write_text("ITER= 1000000\n", encoding="utf-8")
        with changed_env(ANKUSDRIVE_SU2_PATH=str(fake)), Worker() as w:
            r = solve(w, solver="su2", case_dir=d, timeout_s=1.5)
        assert r["ok"] is False and r["wall_s"] < 10 and "timeout_s=1.5" in r["stdout_tail"], r


def test_su2_config_that_reads_outside_its_case_is_refused():
    """The refusal happens before SU2 runs, so a stand-in binary is enough."""
    if sys.platform == "win32":
        print("SKIP su2 refusal: the stand-in is a shell script")
        return
    with tempfile.TemporaryDirectory() as d:
        fake = Path(d, "SU2_CFD")
        fake.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        fake.chmod(0o755)
        Path(d, "flow.cfg").write_text("MESH_FILENAME= /etc/hostname\n", encoding="utf-8")
        with changed_env(ANKUSDRIVE_SU2_PATH=str(fake)), Worker() as w:
            refused(w, "holds code", solver="su2", case_dir=d)


def test_refusals():
    with Worker() as w, tempfile.TemporaryDirectory() as d:
        refused(w, "solver must be", solver="nastran", case_dir=d)
        refused(w, "not a directory", solver="calculix", case_dir=d + "/none")
        refused(w, "0 .inp files", solver="calculix", case_dir=d)
        Path(d, "a.inp").write_text(CUBE, encoding="utf-8")
        refused(w, "outside case_dir", solver="calculix", case_dir=d, read=["../x"])
        Path(d, "b.inp").write_text(CUBE, encoding="utf-8")
        refused(w, "2 .inp files", solver="calculix", case_dir=d)


if __name__ == "__main__":
    failed = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            try:
                fn()
                print(f"PASS {name}")
            except Exception as e:                      # noqa: BLE001 - report each test
                failed += 1
                print(f"FAIL {name}: {type(e).__name__}: {e}")
    sys.exit(bool(failed))
