# SPDX-License-Identifier: Apache-2.0
"""Source provenance of the locked Wolfi packages: pure functions, no network.

Wolfi packages carry no license texts and Wolfi publishes no source packages. The
Corresponding Source of a package is its public build recipe in wolfi-dev/os (the
melange YAML and the files beside it, including patches) plus the upstream sources
that recipe pins: a Git commit (with any cherry-picked commits and submodules) or a
URL with a digest. scripts/lock-apk.py resolves and pins them in
dependencies/apk-sources.lock.json; scripts/prepare-sources.py acquires and verifies them.
"""
import re

EXPRESSION = re.compile(r"\$\{\{\s*([A-Za-z0-9_.-]+)\s*\}\}")
COMMIT = re.compile(r"[0-9a-f]{40}")
FULL_VERSION = re.compile(r"(.+)-r(\d+)")
# Top-level license and notice material, as upstream projects name it.
NOTICE_NAME = re.compile(
    r"(?i)^(copying|copyright|licen[cs]e|notice|authors|patents|unlicense|"
    r"(?:l?gpl|mpl|mit|bsd|apache)[-_.]?[0-9.]*)([-_.].*)?$")
NOTICE_DIRECTORY = re.compile(r"(?i)^licen[cs]es?$")


def expand(text, values):
    """Expand melange ${{...}} expressions; an unknown expression is an error."""
    def replace(match):
        if match.group(1) not in values:
            raise ValueError(f"Unsupported recipe expression: {match.group(0)}")
        return values[match.group(1)]
    return EXPRESSION.sub(replace, str(text))


def substitutions(recipe):
    package = recipe["package"]
    version, epoch = str(package["version"]), int(package.get("epoch", 0))
    values = {
        "package.name": str(package["name"]),
        "package.version": version,
        "package.epoch": str(epoch),
        "package.full-version": f"{version}-r{epoch}",
        "build.arch": "x86_64",
        "build.goarch": "amd64",
    }
    for name, value in (recipe.get("vars") or {}).items():
        values[f"vars.{name}"] = expand(value, values)
    for transform in recipe.get("var-transforms") or []:
        source = expand(transform["from"], values)
        # Go regexp replacement syntax ($1, ${1}) to Python's.
        replacement = re.sub(r"\$\{(\d+)\}|\$(\d+)",
                             lambda m: "\\g<" + (m.group(1) or m.group(2)) + ">",
                             str(transform["replace"]))
        values[f"vars.{transform['to']}"] = re.sub(str(transform["match"]), replacement, source)
    return values


def _steps(pipeline):
    for step in pipeline or []:
        yield step
        yield from _steps(step.get("pipeline"))


def resolve_sources(recipe, origin, full_version, packages):
    """Upstream sources a locked origin was built from, fully expanded and pinned.

    packages: names of the locked packages built by this recipe. The main pipeline
    always applies (it builds every subpackage); a subpackage's own pipeline applies
    only when that subpackage is locked.
    """
    package = recipe["package"]
    if str(package["name"]) != origin:
        raise ValueError(f"Recipe {package['name']} does not build origin {origin}")
    values = substitutions(recipe)
    if values["package.full-version"] != full_version:
        raise ValueError(f"Recipe {origin} is {values['package.full-version']}, locked {full_version}")
    pipelines = [(recipe.get("pipeline"), values)]
    known = {str(package["name"])}
    data = {str(d["name"]): d.get("items") or {} for d in recipe.get("data") or []}
    for subpackage in recipe.get("subpackages") or []:
        # A ranged subpackage is one subpackage per item of the named data set.
        scopes = [values]
        if subpackage.get("range"):
            items = data.get(str(subpackage["range"]))
            if items is None:
                raise ValueError(f"Recipe {origin}: unknown range {subpackage['range']}")
            scopes = [{**values, "range.key": str(k), "range.value": str(v)} for k, v in items.items()]
        for scope in scopes:
            name = expand(subpackage["name"], scope)
            known.add(name)
            if name in packages:
                pipelines.append((subpackage.get("pipeline"), scope))
    unknown = set(packages) - known
    if unknown:
        raise ValueError(f"Recipe {origin} does not build {sorted(unknown)}")
    sources = []
    for pipeline, values in pipelines:
        for step in _steps(pipeline):
            options = step.get("with") or {}
            if step.get("uses") == "git-checkout":
                commit = str(options.get("expected-commit", ""))
                if not COMMIT.fullmatch(commit):
                    raise ValueError(f"Recipe {origin}: git-checkout without an expected commit")
                ref = options.get("tag") or options.get("branch")
                picks = []
                for line in str(options.get("cherry-picks") or "").splitlines():
                    line = line.split("#", 1)[0].strip()
                    if not line:
                        continue
                    match = re.fullmatch(r"([^:\s]+)/([0-9a-f]{40}):.*", line)
                    if not match:
                        raise ValueError(f"Recipe {origin}: unsupported cherry-pick {line!r}")
                    picks.append({"branch": match.group(1), "commit": match.group(2)})
                source = {"type": "git", "repository": expand(options["repository"], values),
                          "commit": commit, "ref": expand(ref, values) if ref else None,
                          "submodules": bool(options.get("recurse-submodules")),
                          "cherry_picks": picks}
            elif step.get("uses") == "fetch":
                digests = {k: str(options[f"expected-{k}"]) for k in ("sha256", "sha512")
                           if options.get(f"expected-{k}")}
                if not digests:
                    raise ValueError(f"Recipe {origin}: fetch without an expected digest")
                source = {"type": "url", "url": expand(options["uri"], values), **digests}
            else:
                continue
            if source not in sources:
                sources.append(source)
    return sources


def notice_members(names):
    """Archive member names that are license or notice material of the project root.

    Accepts the root itself or a single leading directory (release tarballs)."""
    names = sorted({n for n in names if n and not n.endswith("/")})
    prefixes = {n.split("/", 1)[0] for n in names if "/" in n}
    roots = [""]
    if len(prefixes) == 1 and not any("/" not in n for n in names):
        roots = [prefixes.pop() + "/"]
    selected = []
    for name in names:
        root = next((r for r in roots if name.startswith(r)), None)
        if root is None:
            continue
        parts = name[len(root):].split("/")
        if (len(parts) == 1 and NOTICE_NAME.match(parts[0])) or (
                len(parts) == 2 and NOTICE_DIRECTORY.match(parts[0])):
            selected.append(name)
    return sorted(selected)


def head(data, lines=None):
    """The first lines of a file (a license header), or the whole file."""
    if not lines:
        return data
    return b"".join(data.splitlines(keepends=True)[:int(lines)])


def license_identifiers(expression):
    """SPDX identifiers (and exceptions) named by a license expression."""
    tokens = re.split(r"\s+|[()]", str(expression))
    return sorted({t for t in tokens if t and t.upper() not in {"AND", "OR", "WITH"}})


def split_full_version(full_version):
    match = FULL_VERSION.fullmatch(full_version)
    if not match:
        raise ValueError(f"Malformed package version: {full_version}")
    return match.group(1), int(match.group(2))
