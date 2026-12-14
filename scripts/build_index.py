#!/usr/bin/env python3
"""Validate Originals packages and build the static registry index.

Requires jsonschema. Optional Ed25519 signing requires cryptography and
ORIGINALS_SIGNING_KEY containing a PEM-encoded Ed25519 private key.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import sys
import tarfile
import zipfile
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from urllib.parse import quote

try:
    from jsonschema import Draft202012Validator, FormatChecker
except ImportError as exc:
    raise SystemExit("Missing dependency: install jsonschema>=4.20") from exc

ROOT = Path(__file__).resolve().parents[1]
ENGINE_ROOT = ROOT / "engines"
MANIFEST_SCHEMA = ROOT / "schemas" / "engine-manifest.schema.json"
INDEX_SCHEMA = ROOT / "schemas" / "registry-index.schema.json"
MAX_BUNDLE_BYTES = 50 * 1024 * 1024
REGISTRY_BASE = os.environ.get("REGISTRY_BASE_URL", "https://jayverclient.github.io/originals").rstrip("/")


class BuildError(Exception):
    pass


def load_json(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise BuildError(f"{path.relative_to(ROOT)}: cannot read valid UTF-8 JSON: {exc}") from exc
    if not isinstance(value, dict):
        raise BuildError(f"{path.relative_to(ROOT)}: expected a JSON object")
    return value


def validate_schema(value: dict, schema: dict, label: str) -> None:
    validator = Draft202012Validator(schema, format_checker=FormatChecker())
    errors = sorted(validator.iter_errors(value), key=lambda item: (list(map(str, item.path)), item.message))
    if errors:
        details = "; ".join(f"{label}{''.join(f'[{part!r}]' for part in error.path)}: {error.message}" for error in errors)
        raise BuildError(details)


def safe_file(engine_dir: Path, relative: str) -> Path:
    if not isinstance(relative, str) or not relative or "\\" in relative:
        raise BuildError(f"{engine_dir.name}: invalid package path {relative!r}")
    posix = PurePosixPath(relative)
    if posix.is_absolute() or any(part in ("", ".", "..") for part in posix.parts):
        raise BuildError(f"{engine_dir.name}: unsafe package path {relative!r}")
    try:
        resolved = engine_dir.joinpath(*posix.parts).resolve(strict=True)
        resolved.relative_to(engine_dir.resolve(strict=True))
    except (OSError, ValueError) as exc:
        raise BuildError(f"{engine_dir.name}: missing file or path escapes package: {relative}") from exc
    if not resolved.is_file():
        raise BuildError(f"{engine_dir.name}: expected regular file: {relative}")
    return resolved


def validate_archive_entry(bundle: Path, entrypoint: str, engine_id: str) -> None:
    if entrypoint == bundle.name:
        return
    if not entrypoint.startswith("archive:"):
        raise BuildError(f"{engine_id}: runtime entrypoint must equal bundle.file or use archive:member/path")
    member = entrypoint[len("archive:"):]
    posix = PurePosixPath(member)
    if not member or posix.is_absolute() or any(part in ("", ".", "..") for part in posix.parts) or "\\" in member:
        raise BuildError(f"{engine_id}: unsafe archive entrypoint")
    try:
        if bundle.name.endswith(".zip"):
            with zipfile.ZipFile(bundle) as archive:
                names = set(archive.namelist())
        elif bundle.name.endswith(".tar.gz"):
            with tarfile.open(bundle, "r:gz") as archive:
                names = {item.name for item in archive.getmembers() if item.isfile()}
        else:
            raise BuildError(f"{engine_id}: archive: entrypoints require .zip or .tar.gz bundles")
    except (OSError, zipfile.BadZipFile, tarfile.TarError) as exc:
        raise BuildError(f"{engine_id}: invalid engine archive: {exc}") from exc
    if member not in names:
        raise BuildError(f"{engine_id}: entrypoint {member!r} is absent from bundle")


def bundle_digest(path: Path) -> tuple[str, int]:
    size = path.stat().st_size
    if size < 1:
        raise BuildError(f"{path}: bundle is empty")
    if size > MAX_BUNDLE_BYTES:
        raise BuildError(f"{path}: bundle exceeds 50 MiB limit ({size} bytes)")
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest(), size


def sign_index(index_path: Path, signature_path: Path) -> None:
    key_pem = os.environ.get("ORIGINALS_SIGNING_KEY")
    if not key_pem:
        signature_path.unlink(missing_ok=True)
        return
    try:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        key = serialization.load_pem_private_key(key_pem.encode("utf-8"), password=None)
        if not isinstance(key, Ed25519PrivateKey):
            raise BuildError("ORIGINALS_SIGNING_KEY must be an Ed25519 PEM private key")
        signature = key.sign(index_path.read_bytes())
    except BuildError:
        raise
    except Exception as exc:
        raise BuildError(f"cannot sign index: {exc}") from exc
    signature_path.write_text(base64.b64encode(signature).decode("ascii") + "\n", encoding="ascii")


def build(output: Path) -> dict:
    manifest_schema = load_json(MANIFEST_SCHEMA)
    index_schema = load_json(INDEX_SCHEMA)
    engines = []
    seen_ids = set()
    if not ENGINE_ROOT.is_dir():
        raise BuildError("engines/ directory is required (retain engines/.gitkeep)")
    for engine_dir in sorted(ENGINE_ROOT.iterdir(), key=lambda item: item.name):
        if engine_dir.name.startswith("."):
            continue
        if not engine_dir.is_dir():
            raise BuildError(f"engines/{engine_dir.name}: expected an engine directory")
        manifest_path = engine_dir / "manifest.json"
        manifest = load_json(manifest_path)
        validate_schema(manifest, manifest_schema, f"engines/{engine_dir.name}/manifest.json")
        engine_id = manifest["id"]
        if engine_id != engine_dir.name:
            raise BuildError(f"engines/{engine_dir.name}: manifest id must match directory name")
        if engine_id in seen_ids:
            raise BuildError(f"duplicate engine id: {engine_id}")
        seen_ids.add(engine_id)

        for required in ("docs.md", "changelog.md", "LICENSE", "icon.png"):
            safe_file(engine_dir, required)
        bundle_file = manifest["bundle"]["file"]
        bundle_path = safe_file(engine_dir, bundle_file)
        validate_archive_entry(bundle_path, manifest["jep"]["runtime"]["entrypoint"], engine_id)
        digest, size = bundle_digest(bundle_path)

        rel = f"engines/{engine_id}"
        manifest_out = dict(manifest)
        manifest_out["bundle"] = {"file": bundle_file, "sha256": digest, "sizeBytes": size}
        destination = output / rel / "manifest.json"
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(json.dumps(manifest_out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        for source_name in ("docs.md", "changelog.md", "LICENSE", "icon.png", bundle_file):
            source = safe_file(engine_dir, source_name)
            target = output / rel / source_name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(source.read_bytes())

        engines.append({
            "id": engine_id,
            "name": manifest["name"],
            "version": manifest["version"],
            "description": manifest["description"],
            "category": manifest["category"],
            "manifest": f"{rel}/manifest.json",
            "icon": f"{rel}/icon.png",
            "documentation": f"{rel}/docs.md",
            "bundle": {
                "url": f"{REGISTRY_BASE}/{quote(rel, safe='/')}/{quote(bundle_file, safe='/._-')}",
                "sha256": digest,
                "sizeBytes": size
            }
        })

    index = {
        "schemaVersion": 1,
        "generatedAt": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "engines": sorted(engines, key=lambda item: item["id"])
    }
    validate_schema(index, index_schema, "index.json")
    output.mkdir(parents=True, exist_ok=True)
    index_path = output / "index.json"
    index_path.write_text(json.dumps(index, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    sign_index(index_path, output / "index.json.sig")
    return index


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "site")
    args = parser.parse_args()
    try:
        index = build(args.output.resolve())
    except BuildError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    print(f"Built registry with {len(index['engines'])} engine(s): {args.output / 'index.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
