"""Does an Elmer deck, as submitted, bring code of its own?

A deck can hold Lua, call MATC functions that write files, name a shared library, and name
commands that Elmer hands to a shell. It can also name a mesh, restart, results directory or
output file; one that resolved outside the case would read or overwrite a file there, so those
are held inside the case, as foam_code, su2_code and ccx_code hold the other solvers' decks.
This reads the deck the way Elmer's ``ReadAndTrim`` does:
``!`` ends a line, quoted or not, except where the line continues an earlier one, and there it
ends nothing. MATC's results are pasted into the deck before it is understood, so what MATC text
may hold, and where it may land, is limited; otherwise it could spell out any of the rest.

Like foam_code it reads the case once, before the run, and is no sandbox. Standard library only.
"""
import glob
import os
import re

from ankusdrive.foam_code import _files, _inside, _is_library, _spelled

# what MATC has beyond arithmetic: files, text, and running text
_CALLS = re.compile(r"\b(fopen|freopen|sprintf|sscanf|save|load|"
                    r"eval|source|env|exists|cvtmat|matcvt|system|g[a-z0-9]+)\s*[(\[]")
_LISTS = re.compile(r"\b(who|help|funclist)\b(?!\s*=)")
_GRAPHICS = {"gopen", "gclose", "gclear", "gflush", "gdefcolor", "gcolor", "gpolyline", "gdraw", "gmove", "gpolymarker",
             "gmarker", "gareafill", "gimage", "gtext", "gwindow", "gviewport", "gtranslate", "grotate", "gscale",
             "gviewpoint", "gdbuffer", "gsbuffer", "gswapbuf", "ggetmatrix", "gsetmatrix", "gperspective", "gc3d",
             "gc3dlevels"}
_TELLS = re.compile(r'\bf(?:printf|puts)\s*[(\[](?:[^"$()]|"[^"$]*"|\([^"$()]*\))*[)\]]')   # to a file it cannot open
_SETS = re.compile(r"\s*(?:$|function\b|[\w.]+\s*(?:[(\[][^=]*[)\]])?\s*=(?!=))")
_SOURCE = re.compile(r'\bsource\s*[(\[]\s*"([^"$]+)"\s*[)\]]')
# keywords whose value is "library function"
_LOADS = re.compile(r"\b(procedure|linsolve|matrix\s+vector\s+proc|umat\s+subroutine|"
                    r"(?:viscosity|conductivity|factor)\s+function)\b", re.I)
_COMMAND = re.compile(r"\bmesh(?:\s+conversion)?\s*(?:\[|command\b)", re.I)
_SHELL = re.compile(r"\b(?:mesh\s+db|mesh\s+input\s+file|mesh\s*=|directory|openfoam)[^;&|`<>]*[;&|`<>]", re.I)
_KEYS = ("procedure", "before linsolve", "after linsolve", "matrix vector proc", "umat subroutine", "viscosity function",
         "heat conductivity function", "glen enhancement factor function", "bulk element procedure", "mesh command",
         "boundary element procedure", "control procedure", "mesh conversion command", "mesh db", "mesh input file")
# keywords whose value is a file Elmer reads or writes: a mesh to read, a restart, a results dir, a
# result/post/scalars file to write. An output that escaped the case would overwrite a file outside it.
_OUTPATH = re.compile(r"^\s*(?:output\s+file(?:\s+name)?|post\s+file|restart\s+file|output\s+directory|"
                      r"results\s+directory|file\s*name|mesh\s+db)\b", re.I)


def _out_targets(rest):
    """The file names a path keyword's value holds: the quoted strings, or the one bare token with a
    `File`/`String`/... type word dropped (`Mesh DB "." "x"` gives two; `Filename = f.dat` gives one)."""
    rest = rest.strip()
    if rest.startswith("="):
        rest = rest[1:]
    quoted = re.findall(r'"([^"]*)"', rest)
    if quoted:
        return quoted
    return re.sub(r"^\s*(?:File|String|Real|Integer|Logical)\b", "", rest, flags=re.I).split()[:1]


def _lines(text):
    """(physical lines, logical lines) with the comments off where Elmer takes them off."""
    physical, logical, goes_on = text.split("\n"), [], False
    for line in physical:
        line = line.rstrip()
        if not goes_on:
            line = line.split("!")[0].rstrip()
        goes_on, was = line.endswith("\\"), goes_on
        line = line[:-1] if goes_on else line
        logical[-1:] = [logical[-1] + " " + line] if was else [*logical[-1:], line]
    return physical, logical


def _matc(text):
    """The call in this MATC text that does more than arithmetic, or None."""
    for m in _CALLS.finditer(text):
        if not m[1].startswith("g") or m[1] in _GRAPHICS:
            return m[1]
    return None


def _spells(line):
    """Whether MATC text on this line could finish one of those keywords, not only be a value."""
    parts = line.split("$")
    for i in range(1, len(parts), 2):
        if parts[i].lstrip().startswith("function") or all(_SETS.match(p) for p in parts[i].split(";")):
            continue                                           # gives nothing back
        before, after = "".join(parts[:i:2]), "".join(parts[i + 1::2])
        key, *value = re.split(r"[;:(\[]", before)[-1].lower().split("=")
        start = " ".join((value or [key])[-1].split())
        if not (value and "=" not in after) and any(k.startswith(start) for k in _KEYS):
            return True
    return False


def in_deck(case_dir, deck):
    """What in the deck would run code, in words, or None."""
    case_dir = os.path.realpath(case_dir)
    if re.search(r"[^\w .,/\\:+=@~-]", deck):                  # it goes on ViewFactors' shell line
        return f"the file name {deck!r}"
    for path in _files(case_dir):                              # Elmer looks for libraries here too
        if _is_library(path):
            return f"{os.path.relpath(path, case_dir)}, a program or library"
    todo, seen, included, paths, text_in, spells = [(deck, False)], set(), [], set(), "", ""
    while todo:
        name, matc = todo.pop()
        full = os.path.realpath(os.path.join(case_dir, name))
        if (full, matc) in seen or not os.path.isfile(full):
            continue
        seen.add((full, matc))
        with open(full, encoding="utf-8", errors="replace", newline="") as fh:
            text = fh.read()

        def follow(target, matc):
            if not _inside(os.path.join(case_dir, target), case_dir):
                return f"an include from elsewhere ({target}) in {name}"
            todo.append((target, matc))
            return None

        if matc:
            if "#" in text:                                    # a sourced file read as Lua, to be safe
                return f"'#' in {name}, which cannot be checked"
            call = _matc(_SOURCE.sub(" ", text))
            if "$" in text or call:
                return f"MATC's {call or 'system call'} in {name}"
            for m in _SOURCE.finditer(text):
                if (away := follow(m[1], True)):
                    return away
            continue

        physical, logical = _lines(text)
        for line in physical:
            if re.search(r"\blua\s+begin\b", line, re.I):     # the "!---LUA BEGIN ... !---LUA END" block, in comments
                return f"a Lua block in {name}"
            inc = re.match(r"\s*include\s+(.*)", line, re.I)
            if inc:
                target = inc[1].strip()
                if re.match(r"path\b", target, re.I):
                    paths.add(target[4:].strip())
                    if len(paths) > 1:                         # Elmer leaves the end of a longer one in place
                        return f"a second include path in {name}"
                    dirs = [p.strip(' "') for p in target[4:].split(";")]
                    for p in filter(None, dirs):
                        if (away := follow(p, False)):
                            return away
                    todo += [(os.path.join(p, i), False) for p in dirs if p for i in included]
                    continue
                target = target.strip('"').strip()
                if re.search(r'[$#"]', target):
                    return f"include {target} in {name}, which cannot be checked"
                if (away := follow(target, False)):
                    return away
                included.append(target)
                todo += [(os.path.join(p.strip(' "'), target), False) for path in paths for p in path.split(";") if p.strip(' "')]
        for line, after in zip(logical, [*logical[1:], ""]):
            if "#" in line:                                    # "# os.execute(...)" is Lua too
                return f"Lua ('#') in {name}"
            if re.search(r"\blua\b", line, re.I):              # "Real LUA \"...\"" and other live Lua
                return f"Lua in {name}"
            sif_in = re.match(r"\s*solver\s+input\s+file\s*=(.*)", line, re.I)
            if sif_in:
                if re.search(r"[^\w .,/\\:+=@~\"-]", sif_in[1]):   # it reaches ViewFactors' shell line
                    return f"a Solver Input File that reaches a shell in {name}: {sif_in[1].strip()[:80]}"
                for target in _out_targets(sif_in[1]):            # a relative `..` reads a .sif outside the case
                    if target and "$" not in target and not _inside(os.path.join(case_dir, target), case_dir):
                        return f"a Solver Input File outside the case ({target}) in {name}"
            outpath = _OUTPATH.match(line)                    # a mesh, restart, results dir or output file
            if outpath:                                       # must stay in the case, like SU2's file names
                for target in _out_targets(line[outpath.end():]):
                    if target and "$" not in target and not _inside(os.path.join(case_dir, target), case_dir):
                        return f"a path outside the case ({target}) on {outpath.group().strip()} in {name}"
            for m in _SOURCE.finditer(line):
                if (away := follow(m[1], True)):
                    return away
            line = _SOURCE.sub(" ", line)
            start = re.search(r"\$|\bmatc\b", line, re.I)
            call = start and _matc(line[start.start():])
            if call:
                return f"MATC's {call} in {name}"
            line = _TELLS.sub(" ", line)
            for expression in line.split("$")[1::2]:
                if _LISTS.search(expression):
                    return f"MATC's {_LISTS.search(expression)[1]} in {name}"
                for literal in re.findall(r'"([^"]*)("?)', expression):
                    if literal[1] == "" or not re.fullmatch(r"[\w .,+()-]*", literal[0]):
                        return f"MATC text that cannot be checked in {name}: ${expression.strip()[:80]}"
                    text_in = text_in or f"{expression.strip()[:80]} in {name}"
            if not spells and _spells(line):
                spells = f"{line.strip()[:80]} in {name}"
            if _COMMAND.search(line):
                return f"a mesh command, which is run by a shell, in {name}"
            plain = "" if start and start[0].lower() == "matc" else re.sub(r"\$[^$]*(\$|$)", "", line)
            if _SHELL.search(plain):
                return f"a shell line in {name}: {plain.strip()[:80]}"
            loads = _LOADS.search(line)
            value = loads and (line[loads.end():].strip(" =\t") or after)
            if loads and re.search(r"[/\\$]", value):
                return f"the library {value[:120]} in {name}"
            words = {w for part in line.split('"') for w in (part.strip(), *part.split())}
            for word in words:
                if loads and any(os.path.lexists(p) for w in (word, word.lower()) if w
                                 for p in _spelled(os.path.join(case_dir, w))):
                    return f"the library {word!r} in {name}"
                if not re.search(r"[/\\]", word) or len(word) > 4096 or "\0" in word:
                    continue
                pattern = "*".join(glob.escape(p) for p in word.split("$")[::2])
                for w in {word, word.lower(), *(glob.glob(os.path.join(case_dir, pattern + "*")) if "$" in word else ())}:
                    if any(_is_library(p) for p in _spelled(os.path.join(case_dir, w))):
                        return f"the library {word!r} in {name}"
    if text_in and spells:                                     # text MATC holds could be a keyword there
        return f"MATC text (${text_in}) that {spells} could make a keyword of"
    return None
