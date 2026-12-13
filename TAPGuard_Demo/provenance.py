"""Capture the actual analysis environment without executing manifest code.

Fingerprints describe installed files and loaded module origins at capture time;
they are not signatures, certification of those files, or export-time guesses.
"""
from __future__ import annotations

import hashlib
import copy
import importlib.metadata
import json
import os
import platform
import re
import sys
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

from version import RUNTIME_SCHEMA_VERSION, STUDIO_VERSION

_SKIP_DIRS = {".git", ".venv", "venv", ".venv-cases", "venv-cases", "reruns",
              "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache"}
_SKIP_FILES = {".DS_Store", "Thumbs.db", "desktop.ini"}
_STUDIO_FILES = ("adapter.py", "analysis_service.py", "experimental_extensions.py",
                 "experiment.py", "experiment_evidence.py", "evidence.py", "provenance.py",
                 "reproduction.py", "version.py", "jobs.py", "job_worker.py")
_CORE_CACHE: dict[tuple, dict] = {}


def _digest(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=False, allow_nan=False).encode("utf-8")).hexdigest()


def _file_digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _safe_relative(name: str) -> bool:
    path = PurePosixPath(name)
    return bool(name and "\\" not in name and not path.is_absolute()
                and all(part not in {"", ".", ".."} for part in path.parts)
                and not re.match(r"^[A-Za-z]:", name))


def core_fingerprint(root: Path) -> dict:
    """Check the manifest against the actual selected core, without subprocesses."""
    root = Path(root).resolve()
    files = []
    unsafe = []
    active_env = os.environ.get("VIRTUAL_ENV")
    active_path = Path(active_env).resolve() if active_env else None
    for directory, dirnames, filenames in os.walk(root, followlinks=False):
        here = Path(directory)
        dirnames[:] = [name for name in dirnames if name not in _SKIP_DIRS
                      and not (here / name).is_symlink()
                      and (active_path is None or (here / name).resolve() != active_path)]
        for name in filenames:
            path = here / name
            if name in _SKIP_FILES:
                continue
            relative = path.relative_to(root).as_posix()
            if path.is_symlink():
                unsafe.append(relative)
                continue
            if path.is_file():
                stat = path.stat()
                files.append((relative, stat.st_size, stat.st_mtime_ns))
    cache_key = (str(root), tuple(sorted(files)), tuple(sorted(unsafe)))
    if cache_key in _CORE_CACHE:
        # The caller may attach timestamps but must not mutate the cached record.
        return json.loads(json.dumps(_CORE_CACHE[cache_key]))
    actual = {relative: _file_digest(root / relative)
              for relative, _, _ in files if relative != "MANIFEST.sha256"}
    manifest = root / "MANIFEST.sha256"
    expected, manifest_error = {}, None
    if manifest.is_file() and not manifest.is_symlink():
        manifest_hash = _file_digest(manifest)
        try:
            for line in manifest.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                digest, relative = line.split("  ", 1)
                if (not re.fullmatch(r"[0-9a-fA-F]{64}", digest)
                        or not _safe_relative(relative) or relative in expected):
                    raise ValueError("Invalid or duplicate manifest entry")
                expected[relative] = digest.lower()
        except (ValueError, UnicodeError) as exc:
            manifest_error = str(exc)
    else:
        manifest_hash = None
        manifest_error = "Manifest unavailable"
    missing = sorted(set(expected) - set(actual))
    extra = sorted(set(actual) - set(expected))
    changed = sorted(name for name in expected.keys() & actual.keys() if expected[name] != actual[name])
    status = ("missing" if manifest_hash is None else "invalid" if manifest_error else
              "mismatch" if missing or extra or changed or unsafe else "verified")
    record = {"root": str(root), "manifest_sha256": manifest_hash,
              "content_sha256": _digest(actual), "manifest_check": status,
              "tracked_files": len(expected), "actual_files": len(actual),
              "missing": missing, "extra": extra, "changed": changed,
              "symlinks_not_hashed": unsafe, "error": manifest_error,
              "meaning": "Consistency with the manifest in this core directory; not an authenticated signature."}
    _CORE_CACHE.clear()  # bounded process-local cache; a later change gets rehashed
    _CORE_CACHE[cache_key] = record
    return json.loads(json.dumps(record))


def _dependency_versions() -> dict:
    """Record installed direct dependencies and their installed required closure."""
    pending = ["streamlit", "graphviz"]
    versions = {}
    while pending:
        name = pending.pop().lower().replace("_", "-")
        if name in versions:
            continue
        try:
            distribution = importlib.metadata.distribution(name)
        except importlib.metadata.PackageNotFoundError:
            versions[name] = None
            continue
        versions[name] = distribution.version
        for requirement in distribution.requires or []:
            # Extra feature dependencies are not part of the Studio baseline.
            if re.search(r"\bextra\s*==", requirement):
                continue
            match = re.match(r"([A-Za-z0-9_.-]+)", requirement)
            if match:
                dependency = match.group(1).lower().replace("_", "-")
                try:
                    importlib.metadata.distribution(dependency)
                except importlib.metadata.PackageNotFoundError:
                    continue  # platform-conditioned dependency is not installed
                pending.append(dependency)
    return dict(sorted(versions.items()))


def capture_runtime(*, capture_point: str = "operation_start") -> dict:
    # Use the root actually selected by the adapter, including TAPGUARD_ROOT.
    import adapter
    root = Path(adapter.ROOT).resolve()
    here = Path(__file__).resolve().parent
    core = core_fingerprint(root)
    origins = {}
    for name in ("tapguard.actions", "tapguard.explorer", "tapguard.game", "tapguard.io", "tapguard.properties"):
        module = sys.modules.get(name)
        if module is not None and getattr(module, "__file__", None):
            origins[name] = str(Path(module.__file__).resolve())
    origin_match = bool(origins) and all(Path(path).is_relative_to(root) for path in origins.values())
    studio_files = {name: _file_digest(here / name) for name in _STUDIO_FILES if (here / name).is_file()}
    identity = {
        "python": {"version": platform.python_version(), "implementation": platform.python_implementation()},
        "platform": {"system": platform.system(), "release": platform.release(), "machine": platform.machine()},
        "dependencies": _dependency_versions(),
        "core": {key: core[key] for key in ("manifest_sha256", "content_sha256", "manifest_check")},
        "studio": {"version": STUDIO_VERSION, "files_sha256": studio_files,
                   "content_sha256": _digest(studio_files)},
        "loaded_core_matches_selected_root": origin_match,
    }
    return {"schema_version": RUNTIME_SCHEMA_VERSION,
            "captured_at_utc": datetime.now(timezone.utc).isoformat(timespec="microseconds"),
            "capture_point": capture_point, "fingerprint": _digest(identity),
            **identity, "python_executable": sys.executable,
            "core_details": core, "loaded_core_paths": origins}


def compare_runtime(recorded: dict | None, current: dict) -> dict:
    if not isinstance(recorded, dict) or not recorded.get("fingerprint"):
        return {"status": "unavailable", "differences": [],
                "message": "Historical runtime metadata was not recorded; it cannot be reconstructed at export or replay time."}
    differences = []
    # Locations and capture times are intentionally not environment identities.
    for field in ("python", "platform", "dependencies", "core", "studio", "loaded_core_matches_selected_root"):
        if recorded.get(field) != current.get(field):
            differences.append({"field": field, "recorded": recorded.get(field), "current": current.get(field)})
    return {"status": "match" if not differences else "different", "differences": differences}


def validate_runtime(recorded: dict | None) -> None:
    """Check internal fingerprint consistency; this does not authenticate data."""
    if recorded is None:
        return
    if not isinstance(recorded, dict) or recorded.get("schema_version") != RUNTIME_SCHEMA_VERSION:
        raise ValueError("Unsupported or malformed runtime metadata")
    fields = ("python", "platform", "dependencies", "core", "studio", "loaded_core_matches_selected_root")
    if not all(field in recorded for field in fields):
        raise ValueError("Runtime metadata is incomplete")
    identity = {field: recorded[field] for field in fields}
    if recorded.get("fingerprint") != _digest(identity):
        raise ValueError("Runtime metadata fingerprint is inconsistent")


def export_runtime(recorded: dict | None) -> dict | None:
    """Copy historical metadata without disclosing local account/directory paths."""
    if recorded is None:
        return None
    public = copy.deepcopy(recorded)
    public.pop("python_executable", None)
    origins = public.pop("loaded_core_paths", None)
    if isinstance(origins, dict):
        public["loaded_core_modules"] = sorted(origins)
    if isinstance(public.get("core_details"), dict):
        public["core_details"].pop("root", None)
    return public
