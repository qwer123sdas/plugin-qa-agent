"""Private state store. State mutations are transactions owned by the controller."""

from contextlib import contextmanager
import json
from pathlib import Path
import sqlite3
import stat

from runners.contracts import strict_json
from runners.integrity import json_sha256, regular

from .contracts import require


SCHEMA = """
CREATE TABLE IF NOT EXISTS campaigns (id TEXT PRIMARY KEY, scope_key TEXT UNIQUE NOT NULL, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS workflows (id TEXT PRIMARY KEY, campaign TEXT NOT NULL REFERENCES campaigns(id), entry_key TEXT NOT NULL,
    data TEXT NOT NULL, UNIQUE (campaign, entry_key));
CREATE TABLE IF NOT EXISTS checkpoints (workflow TEXT NOT NULL REFERENCES workflows(id), revision INTEGER NOT NULL,
    digest TEXT NOT NULL, data TEXT NOT NULL, PRIMARY KEY (workflow, revision));
CREATE TABLE IF NOT EXISTS tasks (id TEXT PRIMARY KEY, workflow TEXT NOT NULL REFERENCES workflows(id), slot TEXT NOT NULL,
    data TEXT NOT NULL, UNIQUE (workflow, slot));
CREATE TABLE IF NOT EXISTS attempts (id TEXT PRIMARY KEY, campaign TEXT NOT NULL REFERENCES campaigns(id),
    workflow TEXT NOT NULL REFERENCES workflows(id), task TEXT NOT NULL REFERENCES tasks(id), slot TEXT NOT NULL,
    number INTEGER NOT NULL, data TEXT NOT NULL, UNIQUE (campaign, slot, number));
CREATE TABLE IF NOT EXISTS approvals (digest TEXT PRIMARY KEY, workflow TEXT NOT NULL REFERENCES workflows(id), data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS submissions (task TEXT NOT NULL REFERENCES tasks(id), submission TEXT NOT NULL,
    digest TEXT NOT NULL, data TEXT NOT NULL, PRIMARY KEY (task, submission));
CREATE TABLE IF NOT EXISTS uploads (task TEXT PRIMARY KEY REFERENCES tasks(id), digest TEXT NOT NULL, data TEXT NOT NULL);
"""


def encoded(data):
    return json.dumps(data, ensure_ascii=True, sort_keys=True, allow_nan=False)


class StateStore:
    def __init__(self, directory):
        root = Path(directory)
        root.mkdir(parents=True, exist_ok=True)
        regular(root, stat.S_ISDIR)
        self.path = root / "state.sqlite3"
        if self.path.exists() or self.path.is_symlink():
            regular(self.path, stat.S_ISREG)
        with self.transaction() as db:
            for statement in SCHEMA.strip().split(";"):
                if statement.strip():
                    db.execute(statement)

    @contextmanager
    def transaction(self):
        db = sqlite3.connect(self.path, timeout=5, isolation_level=None)
        try:
            db.execute("PRAGMA foreign_keys = ON")
            db.execute("PRAGMA synchronous = FULL")
            db.execute("BEGIN IMMEDIATE")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    @staticmethod
    def checkpoint(db, flow, cause, counters):
        prior = db.execute("SELECT revision, digest FROM checkpoints WHERE workflow=? ORDER BY revision DESC LIMIT 1",
                           (flow["id"],)).fetchone()
        require(prior is None or flow["revision"] == prior[0], "CHECKPOINT_CHANGED")
        require(prior is not None or flow["revision"] == 0, "CHECKPOINT_CHANGED")
        flow["revision"] += 1
        payload = {"workflow": flow, "previous_sha256": prior[1] if prior else None,
                   "cause": cause, "campaign_counters": counters}
        digest = json_sha256(payload)
        db.execute("INSERT INTO checkpoints VALUES (?, ?, ?, ?)",
                   (flow["id"], flow["revision"], digest, encoded(payload)))
        db.execute("UPDATE workflows SET data=? WHERE id=?", (encoded(flow), flow["id"]))
        return {"revision": flow["revision"], "sha256": digest}

    @staticmethod
    def check_history(db, flow, *, full=False):
        rows = db.execute("SELECT revision, digest, data FROM checkpoints WHERE workflow=? ORDER BY revision DESC",
                          (flow["id"],))
        expected_revision, expected_digest = flow["revision"], None
        head = None
        for revision, digest, raw in rows:
            record = strict_json(raw)
            require(revision == expected_revision and json_sha256(record) == digest, "CHECKPOINT_CHANGED")
            if head is None:
                require(record["workflow"] == flow, "CHECKPOINT_CHANGED")
                head = {"revision": revision, "sha256": digest}
            else:
                require(digest == expected_digest, "CHECKPOINT_CHANGED")
            if not full:
                break
            expected_revision -= 1
            expected_digest = record["previous_sha256"]
        require(head is not None and (not full or expected_revision == 0 and expected_digest is None), "CHECKPOINT_CHANGED")
        return head
