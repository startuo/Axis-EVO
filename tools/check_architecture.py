"""Check Axis-Evo's frozen Core, Python module boundaries, and v0.2.0 Monorepo layering."""
import argparse
import ast
import json
import subprocess
import sys
from graphlib import CycleError, TopologicalSorter
from importlib.util import resolve_name
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
THESIS_FREEZE = "12c789b187a6bf8332b8d5222d00cc0702d4bdc8"
CORE_PATH = "src/axis_evo"

# Desktop workspace dependency allowlist (High Cohesion, Low Coupling).
WORKSPACE_ALLOWED_DEPS = {
    "@axis/desktop": set(),
}
def check_frozen_core(root, revision):
    """Compare each Git layer independently so compensating edits cannot hide drift."""
    checks = (
        ("committed", ["diff", "--name-status", revision, "HEAD"]),
        ("staged", ["diff", "--cached", "--name-status", revision]),
        ("working tree", ["diff", "--name-status"]),
        ("untracked", ["ls-files", "--others", "--exclude-standard"]),
    )
    if not (root / ".git").exists():
        print("Freeze check requires a Git checkout and the thesis-freeze commit.", file=sys.stderr)
        return False
    matches = True
    for layer, args in checks:
        result = subprocess.run(
            ["git", "-C", str(root), *args, "--", CORE_PATH], capture_output=True,
        )
        if result.returncode:
            print(result.stderr.decode(errors="replace").strip(), file=sys.stderr)
            return False
        if result.stdout:
            paths = result.stdout.decode(errors="replace").strip()
            print(f"Thesis freeze mismatch ({layer}):\n{paths}", file=sys.stderr)
            matches = False
    return matches


def modules():
    for base in (ROOT / "src", ROOT):
        package = "axis_evo" if base != ROOT else "web_api"
        for path in sorted((base / package).rglob("*.py")):
            parts = path.relative_to(base).with_suffix("").parts
            if "tests" in parts:
                continue
            name = ".".join(parts[:-1] if parts[-1] == "__init__" else parts)
            yield name, path


def imported_names(tree, package):
    # Walk deferred imports as well as module-level imports.
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield node.lineno, alias.name
        elif isinstance(node, ast.ImportFrom):
            base = resolve_name("." * node.level + (node.module or ""), package)
            yield node.lineno, base
            for alias in node.names:
                yield node.lineno, f"{base}.{alias.name}"


def forbidden(source, target):
    engine = "web_api.skills_connect"
    if source == engine or source.startswith(engine + "."):
        return not (target == engine or target.startswith(engine + ".")
                    or target.partition(".")[0] in sys.stdlib_module_names)
    if source.startswith("axis_evo.") or source == "axis_evo":
        return target == "web_api" or target.startswith("web_api.")
    if source == "web_api.release_meta":
        return target.startswith(("web_api.", "axis_evo."))
    if source == "web_api.update_feed" and target.startswith(("web_api.", "axis_evo.")):
        # The two Windows builders use the wire contract without loading a desktop runtime.
        return not any(target == module or target.startswith(module + ".") for module in (
            "web_api.release_meta", "web_api.schemas", "web_api.memory.schema",
        ))
    if source == "web_api.agent_transcript":
        return target in {"web_api.agent_service", "web_api.agent_http", "web_api.runtime_http"}
    if source == "web_api.runtime_storage":
        return target == "web_api.runtime_service"
    if source == "web_api.provider_store":
        return target == "web_api.runtime_storage"
    if source == "web_api.agent_http":
        return target == "web_api.app"
    if source == "web_api.workbench_http":
        return target in {"web_api.app", "web_api.agent_http", "web_api.runtime_http"}
    return False


def product_import_cycle(edges):
    """Find a cycle in product imports, including imports inside functions."""
    graph = {}
    for source, target in sorted(edges):
        if (source == "web_api" or source.startswith("web_api.")) and (
                target == "web_api" or target.startswith("web_api.")):
            graph.setdefault(source, []).append(target)
    try:
        tuple(TopologicalSorter(graph).static_order())
    except CycleError as error:
        # The sorter traverses dependency-to-dependent edges.
        return tuple(reversed(error.args[1]))
    return ()


def check_monorepo_boundaries(root):
    """Enforce allowed workspace package dependencies."""
    violations = []
    for base in ("packages", "apps"):
        folder = root / base
        if not folder.is_dir():
            continue
        for manifest in sorted(folder.glob("*/package.json")):
            data = json.loads(manifest.read_text(encoding="utf-8"))
            name = data.get("name")
            if name not in WORKSPACE_ALLOWED_DEPS:
                continue
            allowed = WORKSPACE_ALLOWED_DEPS[name]
            for section in ("dependencies", "devDependencies", "peerDependencies"):
                for dep in data.get(section, {}):
                    if dep.startswith("@axis/") and dep not in allowed:
                        violations.append(
                            f"{manifest.relative_to(root)}: disallowed internal dependency {dep} in {name}"
                        )
    return violations


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dot", action="store_true", help="print the internal Python import graph")
    parser.add_argument("--strict-legacy", action="store_true", help="compatibility alias for the default checks")
    options = parser.parse_args()
    if not check_frozen_core(ROOT, THESIS_FREEZE):
        return 1
    paths = dict(modules())
    edges = set()
    violations = set()
    for name, path in paths.items():
        package = name if path.stem == "__init__" else name.rpartition(".")[0]
        tree = ast.parse(path.read_text(encoding="utf-8-sig"), filename=str(path))
        for line, target in imported_names(tree, package):
            if target in paths and target != name:
                edges.add((name, target))
            if forbidden(name, target):
                violations.add((path.relative_to(ROOT), line, target))
    if options.dot:
        print("digraph imports {")
        for module in sorted(paths):
            print(f'  "{module}";')
        for source, target in sorted(edges):
            print(f'  "{source}" -> "{target}";')
        print("}")
    for path, line, target in sorted(violations):
        print(f"{path}:{line}: disallowed dependency on {target}", file=sys.stderr)
    cycle = product_import_cycle(edges)
    if cycle:
        print("Python product import cycle: " + " -> ".join(cycle), file=sys.stderr)
    mono_violations = check_monorepo_boundaries(ROOT)
    for item in mono_violations:
        print(item, file=sys.stderr)
    return int(bool(violations or cycle or mono_violations))


if __name__ == "__main__":
    sys.exit(main())
