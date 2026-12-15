"""Host-facing mailbox. This surface offers no state transition or approval operation."""

from runners.contracts import strict_json
from runners.integrity import json_sha256, sha256

from .contracts import require, typed_fields
from .state import encoded


class HostAdapter:
    """Use behind a trusted broker; never give a host the controller or state path."""

    def __init__(self, controller, task_id):
        self._controller = controller
        self._task_id = task_id

    def offer(self, *, active_only=False):
        with self._controller.state.transaction() as db:
            task = self._controller._task(db, self._task_id)
            request = task["request"]
            if active_only:
                flow = self._controller._flow(db, request["workflow_id"])
                self._controller._active(flow, task)
            offer = {"task_id": self._task_id, "status": task["status"], "command_id": request["command_id"],
                     "command_revision": request["command_revision"], "binding_sha256": request["binding_sha256"],
                     "result_ref": task["result_ref"]}
            if request["command_id"] != "qa.runtime.run":
                offer.update(inputs=request["inputs"], scope=request["scope"], skill_refs=request["bindings"].get("skill_refs", []))
            return offer

    def result(self):
        ref = self.offer()["result_ref"]
        if ref is None:
            return None
        result = self._controller.artifacts.read_json(ref)
        self._controller.artifacts.verify_references(result)
        return result

    def capture(self, data):
        """Capture data as a host proposal, never as a trusted execution receipt."""
        require(isinstance(data, bytes) and 0 < len(data) <= 4_194_304, "INVALID_FIELDS")
        with self._controller.state.transaction() as db:
            task = self._controller._task(db, self._task_id)
            flow = self._controller._flow(db, task["request"]["workflow_id"])
            self._controller._active(flow, task)
            digest = sha256(self._controller.artifacts.sanitize(data))
            row = db.execute("SELECT digest, data FROM uploads WHERE task=?", (self._task_id,)).fetchone()
            if row:
                require(row[0] == digest, "DUPLICATE_SUBMISSION")
                ref = strict_json(row[1])
                self._controller.artifacts.read(ref)
                return ref
            ref = self._controller.artifacts.capture("host_proposal", data)
            db.execute("INSERT INTO uploads VALUES (?, ?, ?)", (self._task_id, digest, encoded(ref)))
            return ref

    def submit(self, submission):
        typed_fields(submission, {"submission_id": "id", "task_id": "id", "binding_sha256": "id", "proposal_ref": "ref"})
        require(submission["task_id"] == self._task_id, "BINDING_CHANGED")
        require(submission["proposal_ref"]["root_id"] == "v2-artifacts"
                and submission["proposal_ref"]["kind"] == "host_proposal", "INVALID_FIELDS")
        self._controller._safe(submission)
        with self._controller.state.transaction() as db:
            task = self._controller._task(db, self._task_id)
            require(task["request"]["binding_sha256"] == submission["binding_sha256"], "BINDING_CHANGED")
            digest = json_sha256(submission)
            row = db.execute("SELECT submission, digest, data FROM submissions WHERE task=?",
                             (self._task_id,)).fetchone()
            if row:
                require(row[:2] == (submission["submission_id"], digest) and strict_json(row[2]) == submission,
                        "DUPLICATE_SUBMISSION")
                return {"accepted": True, "created": False, "submission_sha256": digest}
            flow = self._controller._flow(db, task["request"]["workflow_id"])
            self._controller._active(flow, task)
            row = db.execute("SELECT data FROM uploads WHERE task=?", (self._task_id,)).fetchone()
            require(row and strict_json(row[0]) == submission["proposal_ref"], "REFERENCE_MISMATCH")
            self._controller.artifacts.read(submission["proposal_ref"])
            db.execute("INSERT INTO submissions VALUES (?, ?, ?, ?)",
                       (self._task_id, submission["submission_id"], digest, encoded(submission)))
            return {"accepted": True, "created": True, "submission_sha256": digest}
