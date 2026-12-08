"""Verify a local release and inventory its package without executing it."""

from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
import re
import stat

from .contracts import DIGEST, SCHEMA_VERSION, ContractError, identifier, strict_json
from .integrity import RunIntegrity, checked_path, read_regular, relative_parts, sha256, verdict


RELEASE_ID = re.compile(r"pluginrel_[0-9a-f]{32}")
SKILL_NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
PLUGIN_MANIFESTS = (".codex-plugin/plugin.json", "plugin.json")


@dataclass(frozen=True)
class RegisteredPackage:
    source: Path
    metadata_path: Path
    metadata_sha256: str
    manifest: dict[str, tuple[int, str]]
    display_name: str
    inventory: dict


def manifest_entries(records):
    if not isinstance(records, list):
        raise ContractError("INVALID_MANIFEST", "Expected a list of snapshot files")
    files = {}
    for item in records:
        path, size, digest = item["path"], item["size_bytes"], item["sha256"]
        relative_parts(path)
        if (path in files or type(size) is not int or size < 0
                or not isinstance(digest, str) or not DIGEST.fullmatch(digest)):
            raise ContractError("INVALID_MANIFEST", "Duplicate path or invalid size or digest")
        files[path] = (size, digest)
    return files


def inventory_files(source, manifest, plugin, verification):
    def location(path):
        if isinstance(path, str) and path.startswith("./"):
            path = path[2:]
        relative_parts(path)
        return path

    def entry(path):
        path = location(path)
        if path not in manifest:
            raise ContractError("BROKEN_REFERENCE", "Declared file is missing from the verified package")
        size, digest = manifest[path]
        return {"path": path, "size_bytes": size, "sha256": digest}

    def declarations(key):
        paths = verification.get(key, [])
        if not isinstance(paths, list):
            raise ContractError("INVALID_MANIFEST", "Expected a list of declared package paths")
        return {entry(path)["path"] for path in paths}

    manifests = [entry(path) for path in PLUGIN_MANIFESTS if path in manifest]
    if not manifests:
        raise ContractError("BROKEN_REFERENCE", "Missing Plugin manifest")
    assets = declarations("manifest_asset_paths")
    skill_roots = set()
    for record in manifests:
        raw = read_regular(checked_path(source, record["path"], stat.S_ISREG))
        if sha256(raw) != record["sha256"]:
            raise ContractError("SOURCE_CHANGED", "Plugin manifest changed while it was being read")
        declared = strict_json(raw.decode("utf-8-sig"))
        if not isinstance(declared, dict) or any(declared.get(key) != plugin[key] for key in ("name", "version")):
            raise ContractError("INVALID_MANIFEST", "Plugin name or version differs from snapshot metadata")
        if "skills" in declared:
            skill_roots.add(location(declared["skills"]))
        extensions = declared.get("extensions", {})
        if not isinstance(extensions, dict) or not isinstance(extensions.get("com.openai", {}), dict):
            raise ContractError("INVALID_MANIFEST", "Expected an object for manifest extensions")
        interfaces = (declared.get("interface", {}), extensions.get("com.openai", {}).get("interface", {}))
        for interface in interfaces:
            if not isinstance(interface, dict):
                raise ContractError("INVALID_MANIFEST", "Expected an object for the manifest interface")
            for field in ("logo", "composerIcon"):
                if field in interface:
                    assets.add(entry(interface[field])["path"])

    skills = {}
    for directory in sorted(skill_roots or {"skills"}):
        prefix = directory + "/"
        entries = [path for path in manifest if path.startswith(prefix)
                   and len(path.removeprefix(prefix).split("/")) == 2 and path.endswith("/SKILL.md")]
        if not entries:
            raise ContractError("BROKEN_REFERENCE", "Skill directory contains no packaged SKILL.md")
        for path in sorted(entries):
            name = path.split("/")[-2]
            if not SKILL_NAME.fullmatch(name) or name in skills:
                raise ContractError("INVALID_MANIFEST", "Invalid or duplicate packaged Skill name")
            skills[name] = {"skill_id": name, "entry_point": entry(path), "references": []}

    if "skill_entry_point" in verification:
        primary = entry(verification["skill_entry_point"])["path"]
        if primary not in {skill["entry_point"]["path"] for skill in skills.values()}:
            raise ContractError("BROKEN_REFERENCE", "Snapshot Skill entry is outside the declared Skill inventory")

    references = declarations("declared_reference_documents")
    for skill in skills.values():
        prefix = skill["entry_point"]["path"].removesuffix("SKILL.md")
        skill["references"] = [entry(path) for path in sorted(references) if path.startswith(prefix)]
    return {
        "plugin_manifests": manifests,
        "skills": list(skills.values()),
        "references": [entry(path) for path in sorted(references)],
        "assets": [entry(path) for path in sorted(assets)],
        "files": [entry(path) for path in sorted(manifest)],
    }


def register_package(root, target_id, target, release_id=None, *, checks=None):
    identifier(target_id)
    if target.get("target_id") != target_id:
        raise ContractError("INVALID_ID", "Target ID does not match its configuration")
    if release_id is not None and (not isinstance(release_id, str) or not RELEASE_ID.fullmatch(release_id)):
        raise ContractError("INVALID_RELEASE_ID", "Expected a pluginrel_ release identifier")

    source = checked_path(root, target["original_source"], stat.S_ISDIR)
    metadata_path = checked_path(root, target["source_metadata"], stat.S_ISREG)
    metadata_bytes = read_regular(metadata_path)
    metadata = strict_json(metadata_bytes.decode("utf-8-sig"))
    plugin = metadata["plugin"]
    if (plugin["name"] != target_id or metadata["source"]["package_path"] != source.relative_to(root).as_posix()
            or not isinstance(plugin["version"], str) or not plugin["version"].strip()):
        raise ContractError("INVALID_MANIFEST", "Source metadata does not match the configured package")
    recorded_release = plugin.get("release_id")
    if (not isinstance(recorded_release, str) or not RELEASE_ID.fullmatch(recorded_release)
            or (release_id is not None and release_id != recorded_release)):
        raise ContractError("INVALID_RELEASE_ID", "Release identifier differs from verified snapshot metadata")
    verification = metadata["verification"]
    if verification["hash_algorithm"] != "SHA-256" or verification["matches_registered_release"] is not True:
        raise ContractError("INVALID_MANIFEST", "Source metadata must identify a verified SHA-256 snapshot")
    expected = manifest_entries(metadata["files"])
    metadata_sha256 = sha256(metadata_bytes)
    if checks is None:
        checks = {}
    checks["before"] = RunIntegrity.source_snapshot(root, source, expected, metadata_path, metadata_sha256)
    if verdict(checks["before"].values()) != "PASS":
        observation = checks["before"]["source"]
        detail = observation.get("reason") or "Original package or source metadata differs from the verified snapshot"
        raise ContractError("SNAPSHOT_INVALID", detail)
    try:
        inventory = inventory_files(source, expected, plugin, verification)
    finally:
        checks["after"] = RunIntegrity.source_snapshot(root, source, expected, metadata_path, metadata_sha256)
    if verdict(checks["after"].values()) != "PASS":
        raise ContractError("SOURCE_CHANGED", "Original package or metadata changed during registration")
    inventory.update(
        schema_version=SCHEMA_VERSION,
        target_id=target_id,
        release_id=recorded_release,
        plugin_version=plugin["version"],
        verified_at=datetime.now(timezone.utc).isoformat(),
        source=source.relative_to(root).as_posix(),
        source_metadata=metadata_path.relative_to(root).as_posix(),
        metadata_sha256=metadata_sha256,
        manifest_sha256=checks["before"]["source"]["sha256"],
    )
    return RegisteredPackage(source, metadata_path, metadata_sha256, expected, plugin["display_name"], inventory)
