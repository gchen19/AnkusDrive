"""Does an OpenFOAM case, as submitted, bring native code of its own?

OpenFOAM's ``allowSystemOperations`` switch covers commands and compiled snippets, not
``libs (...)``: any dictionary can name a shared library, and it is loaded. There are too many
spellings of that to look for the keyword (``"libs"``, ``#sinclude``, a macro, a string that
holds ``/*``). What they share is that a library from elsewhere is named by its path, in which
OpenFOAM fills in environment variables and nothing else. So this looks at every path a case
spells out, whatever it is for, and follows those that lead to more dictionaries.

It reads the case once, before the run. It is no sandbox: whoever can change the files while the
solver runs is not stopped by it. Run strangers' cases in the container (docs/CONTAINER_SUBSTRATE.md).
Standard library only.
"""
import os
import re
import zlib

_BINARY = (b"\x7fELF", b"MZ", b"\xcf\xfa\xed\xfe", b"\xce\xfa\xed\xfe", b"\xca\xfe\xba\xbe")
_LIBRARY_NAME = re.compile(r"\.(?:so(?:\.\d+)*|dylib|dll)$", re.I)
_LIMIT = 1 << 29
_LIBS = re.compile(rb'\blibs?"?\s+([^;]*);|\blibs?"?\s*(\([^)]*\))')


def _read(path):
    """The file's text, unpacked if it is packed (a cut-off one as far as it goes, as OpenFOAM
    does), or None when it is too large to look through."""
    with open(path, "rb") as fh:
        raw = fh.read(_LIMIT + 1)
    out = b""
    while raw[:2] == b"\x1f\x8b" and len(out) <= _LIMIT:
        unpack = zlib.decompressobj(31)
        try:
            out += unpack.decompress(raw, _LIMIT + 1 - len(out))
        except zlib.error:
            for k in range(0, len(raw), 64):                  # what there is before the damage
                if k == 0:
                    unpack = zlib.decompressobj(31)
                try:
                    out += unpack.decompress(raw[k:k + 64], _LIMIT + 1)
                except zlib.error:
                    break
            break
        raw = unpack.unused_data
    data = out or raw
    return None if len(data) > _LIMIT else data


def _live(data):
    """`data` without the lines that are only a comment, strings that run on joined up. Where a
    line starting with // might belong to a string or a verbatim block, it stays."""
    if b"#{" not in data:
        data = re.sub(rb"(?m)(?<!\\\n)(?<!\\\r\n)^[ \t]*//[^\n]*", b"", data)
    return re.sub(rb"\\\r?\n", b"", data)


def _filled(data, env):
    """`data` with $NAME, ${NAME}, ${NAME:-this instead} and ${NAME:+this then} filled in as
    OpenFOAM does for a file name. A name `env` does not have stays, and OpenFOAM stops at it."""
    def value(m):
        name, how, other = m[1] or m[2], m[3], m[4]
        have = env.get(name.decode())
        if how == b":+":
            return other if have else b""
        return have.encode() if have or (have == "" and not how) else other if how else m[0]
    for _ in range(9):                                         # one inside the other
        now = re.sub(rb"\$(?:(\w+)|\{(\w+)(?:(:[-+])([^{}\n]*))?\})", value, data)
        if now == data:
            break
        data = now
    return data


def _files(folder):
    """Every file under `folder`, through linked folders too."""
    seen, out = set(), []
    for root, dirs, names in os.walk(folder, followlinks=True):
        real = os.path.realpath(root)
        if real in seen:
            dirs[:] = []
            continue
        seen.add(real)
        out += [os.path.join(root, n) for n in names]
    return out


def _is_library(path):
    try:
        with open(path, "rb") as fh:
            return fh.read(4).startswith(_BINARY)
    except OSError:
        return False


def _spelled(path):
    """The files `libs` would try for this name."""
    head, name = os.path.split(path)
    return [os.path.join(head, pre + name + post) for pre in ("", "lib") for post in ("", ".so", ".dylib", ".dll")]


def _inside(path, folder):
    path, folder = os.path.realpath(path), os.path.realpath(folder)
    return path == folder or path.startswith(folder.rstrip(os.sep) + os.sep)


def _foreign_libdirs(env):
    """The directories the runtime linker searches for a plain `libs` name that are NOT the
    installation's own — i.e. the user and site library bins, where a caller plants code. A bare
    name resolved from there (or shadowing an installed one there) runs just like a path would.
    This relies on the installation's own lib dirs being read-only, as a normal install has them."""
    def real(d):
        return os.path.realpath(d) if d else None
    install = {real(env.get(k)) for k in ("FOAM_LIBBIN", "FOAM_EXT_LIBBIN")}
    install |= {real(os.path.join(d, env.get("FOAM_MPI", ""))) for d in (env.get("FOAM_LIBBIN"), env.get("FOAM_EXT_LIBBIN")) if d}
    dirs, seen = [], set()
    for d in [env.get("FOAM_USER_LIBBIN"), env.get("FOAM_SITE_LIBBIN"), *env.get("LD_LIBRARY_PATH", "").split(":")]:
        r = real(d)
        if r and r not in install and r not in seen and os.path.isdir(d):
            seen.add(r)
            dirs.append(d)
    return dirs


def in_case(case_dir, env=None):
    """What in the case would load code that is not OpenFOAM's own, in words, or None. `env` is
    the environment OpenFOAM will run in."""
    case_dir = os.path.realpath(case_dir)
    libdirs = _foreign_libdirs(env or {})
    todo, seen, bases = [(f, case_dir) for f in _files(case_dir)], set(), {case_dir}
    while todo:
        path, case = todo.pop()
        full = os.path.realpath(path)
        if full in seen or not os.path.isfile(full):
            continue
        seen.add(full)
        name = os.path.relpath(path, case_dir) if _inside(full, case_dir) else path
        if _is_library(full):
            return f"{name} is a program or library"
        data = _read(full)
        if data is None:
            return f"{name} is too large to check"
        script = data.startswith(b"#!")                       # which OpenFOAM's reader stops at

        data = _live(data).replace(b"<case>", b"$FOAM_CASE")
        if re.search(rb"(?<![${])FOAM_CASE\b", data) and not script:
            return f"{name} gives FOAM_CASE a meaning of its own"
        for m in () if script else re.finditer(rb'#s?include(\w*)\s*(?:"([^"\n]*)"|<([^>\n]*)>|([^\s"<;]+))', data):
            kind, target = m[1], next(g for g in m.groups()[1:] if g is not None).decode("utf-8", "replace")
            if kind in (b"Etc", b"Func"):
                if os.path.isabs(target) or ".." in target or "$" in target:
                    return f"#include{kind.decode()} {target} in {name}, from outside the installation"
                continue
            target = re.sub(r"\$(?:\{FOAM_CASE\}|FOAM_CASE\b)", lambda _m: case, target)
            target = re.sub(r"<(system|constant)>", lambda m: os.path.join(case, m[1]), target)
            if "$" in target or "<" in target:
                return f"#include {target} in {name}, which cannot be checked"
            found = [os.path.join(base, target) + packed for packed in ("", ".gz")
                     for base in (os.path.dirname(path), os.path.dirname(full), case)]
            resolved = target if os.path.isabs(target) else os.path.join(os.path.dirname(path), target)
            if not _inside(resolved, case):              # absolute or a relative `..` that leaves the case
                return f"#include {target} in {name}, from outside the case"
            todo += [(f, case) for f in found]

        # every path, by both readings of the quotes, so that no stray one can hide it
        data = _filled(data, {**(env or {}), "FOAM_CASE": case, "PWD": case, "FOAM_CASENAME": os.path.basename(case)})
        data = re.sub(rb"<(system|constant)>", lambda m: os.path.join(case.encode(), m[1]), data)
        for m in () if script else _LIBS.finditer(data):       # also where this computer cannot look
            libs = (m[1] or m[2]).decode("utf-8", "replace")
            if re.search(r"[/\\$]", libs):
                return f"{libs.strip()[:120]} in {name}"
            for quoted, bare in re.findall(r'"([^"]*)"|([\w.+-]+)', libs):   # a plain name the linker resolves
                tok = quoted or bare
                if tok and any(_is_library(p) for d in libdirs for p in _spelled(os.path.join(d, tok))):
                    return f"the library {tok[:120]} (from a user library directory) in {name}"
        words = {w for line in data.split(b"\n") if b"/" in line or b"\\" in line
                 for part in line.split(b'"') for w in (part, *re.split(rb"[\s'();{}<>]+", part))
                 if b"/" in w or b"\\" in w}
        for word in words:
            word = word.decode("utf-8", "surrogateescape").strip()
            shown = f"{word[-120:]} in {name}".encode("utf-8", "replace").decode()
            if len(word) > 4096 or "\0" in word:
                continue
            if _LIBRARY_NAME.search(word):
                return shown
            for at in {os.path.join(case, w) for w in (word, word.replace("\\", ""), os.path.normpath(word),
                                                      os.path.expanduser(word))}:
                if any(_is_library(p) for p in _spelled(at)):
                    if not script:
                        return shown
                elif os.path.isfile(at) or os.path.isfile(at + ".gz"):
                    todo += [] if script else [(at, case), (at + ".gz", case)]
                elif os.path.isdir(os.path.join(at, "system")) and os.path.realpath(at) not in bases:
                    bases.add(os.path.realpath(at))             # another case, which has libs of its own
                    todo += [(f, os.path.realpath(at)) for f in _files(at)]
    return None


def in_commands(case_dir, steps):
    """The argument that points a program at something this case_dir check has not read, or None."""
    for app, *args in steps:
        for arg in args:
            if re.fullmatch(r"--?(?:case|libs?)(?:=.*)?", arg, re.I):
                return f"{app} {arg}"
            for part in {arg, *re.split(r"[=,:]", arg)}:
                if ("/" in part or ".." in part) and not _inside(os.path.join(case_dir, part), case_dir):
                    return f"{app} {arg}, which is outside case_dir"
    return None
