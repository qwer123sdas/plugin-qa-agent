"""Content-addressed V2 evidence and read-only references to approved roots."""

import json
import os
from pathlib import Path
import re
import stat
from tempfile import NamedTemporaryFile

from runners.codex_runner import SECRET_PATTERNS
from runners.contracts import ContractError, strict_json
from runners.integrity import checked_path, regular, sha256

from .contracts import artifact_ref, check_type, require


class ArtifactStore:
    def __init__(self, root, *, read_roots=None, secret_values=()):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        regular(self.root, stat.S_ISDIR)
        roots = {name: Path(path) for name, path in (read_roots or {}).items()}
        require("v2-artifacts" not in roots, "INVALID_ROOT")
        for path in roots.values():
            regular(path, stat.S_ISDIR)
        self.roots = roots | {"v2-artifacts": self.root}
        self.secret_values = tuple(value for value in (*secret_values, os.getenv("CODEX_API_KEY"),
                                                        os.getenv("OPENAI_API_KEY")) if value)

    def sanitize(self, raw):
        for value in self.secret_values:
            for literal in (value.encode("utf-8"), json.dumps(value, ensure_ascii=True)[1:-1].encode("ascii")):
                raw = raw.replace(literal, b"[REDACTED]")
        for pattern in SECRET_PATTERNS:
            def replacement(match):
                matched = match.group()
                if matched.endswith(b"[REDACTED") and match.string[match.end():match.end()+1] == b"]":
                    return matched
                return (match[1] if match.lastindex else b"") + b"[REDACTED]"

            raw = re.sub(pattern, replacement, raw)
        return raw

    def assert_safe(self, raw):
        require(self.sanitize(raw) == raw, "CREDENTIAL_MATERIAL", "Sensitive data cannot be stored")

    def capture(self, kind, data):
        check_type(kind, "id")
        require(isinstance(data, bytes))
        raw = self.sanitize(data)
        digest = sha256(raw)
        ref = {"root_id": "v2-artifacts", "path": digest + ".bin", "kind": kind,
               "sha256": digest, "size_bytes": len(raw)}
        target = self.root / ref["path"]
        if not os.path.lexists(target):
            with NamedTemporaryFile(dir=self.root, prefix=".pending-", delete=False) as pending:
                name = Path(pending.name)
                try:
                    pending.write(raw)
                    pending.flush()
                    os.fsync(pending.fileno())
                    pending.close()
                    os.replace(name, target)
                finally:
                    name.unlink(missing_ok=True)
        self.read(ref)
        return ref

    def read(self, ref):
        artifact_ref(ref)
        root = self.roots.get(ref["root_id"])
        require(root is not None, "INVALID_ROOT")
        if ref["root_id"] == "v2-artifacts":
            require(ref["path"] == ref["sha256"] + ".bin", "EVIDENCE_CHANGED")
        try:
            path = checked_path(root, ref["path"], stat.S_ISREG)
            with path.open("rb") as stream:
                raw = stream.read(ref["size_bytes"] + 1)
        except (OSError, ValueError, OverflowError):
            raise ContractError("EVIDENCE_CHANGED", "Artifact is unavailable or no longer a regular file") from None
        require(len(raw) == ref["size_bytes"] and sha256(raw) == ref["sha256"], "EVIDENCE_CHANGED")
        self.assert_safe(raw)
        return raw

    def verify_references(self, value):
        if isinstance(value, list):
            for entry in value:
                self.verify_references(entry)
        elif isinstance(value, dict):
            if "root_id" in value:
                self.read(value)
            else:
                for entry in value.values():
                    self.verify_references(entry)

    def read_json(self, ref):
        return strict_json(self.read(ref))
