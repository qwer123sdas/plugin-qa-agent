"""Load and validate the STEP 2/3 command, workflow and loop definitions."""

from collections import Counter, deque
from pathlib import Path
import re

import yaml

from runners.contracts import require_fields, version
from runners.integrity import json_sha256

from .contracts import PRIMITIVES, TASK_STATES, VERDICTS, require


REPOSITORY = Path(__file__).resolve().parent.parent
DESIGN = REPOSITORY / "docs/v2"
EXECUTIONS = {"runtime", "judge", "repair_proposal"}


class UniqueLoader(yaml.SafeLoader):
    def construct_mapping(self, node, deep=False):
        result = super().construct_pairs(node, deep=deep)
        require(all(isinstance(key, str) for key, _ in result), "INVALID_REGISTRY")
        mapping = dict(result)
        require(len(mapping) == len(result), "DUPLICATE_FIELD", "Duplicate YAML key")
        return mapping


def read_yaml(path):
    data = yaml.load(path.read_text(encoding="utf-8"), Loader=UniqueLoader)
    require(isinstance(data, dict), "INVALID_REGISTRY")
    version(data.get("schema_version"))
    return data


class Definitions:
    def __init__(self, commands, workflow, policy):
        for spec in (commands, workflow, policy):
            version(spec.get("schema_version"))
        self.revision = commands["command_revision"]
        self.commands = commands["commands"]
        self.workflow = workflow
        self.policy = policy
        self.nodes = workflow["nodes"]
        self.digest = json_sha256([commands, workflow, policy])
        self._validate()

    @classmethod
    def load(cls, design=DESIGN, registry=None):
        instance = cls(read_yaml(registry or Path(__file__).parent / "registry/commands.yaml"),
                       read_yaml(design / "workflow.yaml"), read_yaml(design / "loop-policy.yaml"))
        catalog = (design / "skill-command-catalog.md").read_text(encoding="utf-8")
        ids = re.findall(r"^### `(qa\.[a-z.]+)`$", catalog, re.MULTILINE)
        require(len(ids) == len(instance.commands) and set(ids) == set(instance.commands), "INVALID_REGISTRY")
        return instance

    def command(self, name, revision):
        require(type(revision) is int and revision == self.revision and isinstance(name, str)
                and name in self.commands, "COMMAND_UNSUPPORTED")
        return self.commands[name]

    def edge(self, node, event):
        rows = self.nodes[node]["transitions"]
        if node not in self.workflow["terminal"] + self.workflow["suspended"] + ["report"]:
            rows = self.workflow["global_precedence"] + rows
        for row in rows:
            if row[0] == event:
                return row[1], row[2] if len(row) == 3 else None
        require(False, "INVALID_TRANSITION", "Event is unavailable from the current node")

    def charge(self, node, event):
        rules = self.workflow["charge_edges"]
        if event == "VALID_DISAGREEMENT":
            return rules["judge_resolution_entry"]
        if node in self.workflow["suspended"]:
            return rules["suspended"].get(event)
        return rules.get(node, {}).get(event)

    def command_candidates(self, flow, *, parent_command=None):
        """Project candidates from committed workflow position, never authorization."""
        node = flow["node"]
        if parent_command:
            return [{"command_id": parent_command, "node": node, "admission": "requires_validation"}]
        if node in self.workflow["suspended"] or node == "report" and flow["disposition"] in {
            "WAITING", "BLOCKED", "INTERRUPTED"
        }:
            nodes = ["resume"]
        elif node in {"report", *self.workflow["terminal"]}:
            nodes = []
        elif self.nodes[node].get("command"):
            nodes = [node]
        else:
            nodes = []
            for event, target, *_ in self.nodes[node]["transitions"]:
                constraint = self.workflow["event_constraints"].get(event, {})
                if constraint.get("recovery_origin", flow.get("origin")) != flow.get("origin"):
                    continue
                if target == "$cursor":
                    target = flow.get("cursor")
                if target in self.nodes and self.nodes[target].get("command") and target not in nodes:
                    nodes.append(target)
        return [{"command_id": self.nodes[item]["command"], "node": item, "admission": "requires_validation"}
                for item in nodes]

    def _validate(self):
        w = self.workflow
        require(type(self.revision) is int and self.revision == w["command_revision"] == 1, "INVALID_REGISTRY")
        require(set(w["task_statuses"]) == TASK_STATES == set(w["task_status_routes"]), "INVALID_REGISTRY")
        require(set(w["qa_verdicts"]) == VERDICTS, "INVALID_REGISTRY")
        require(w["initial"] in self.nodes, "INVALID_REGISTRY")
        for name, definition in self.commands.items():
            require(bool(re.fullmatch(r"qa\.[a-z]+(?:\.[a-z]+)+", name)), "INVALID_REGISTRY")
            require_fields(definition, ("inputs", "outputs"), ("optional", "approval", "skill", "execution", "one_of", "variants"))
            for field in ("inputs", "outputs", "optional"):
                for kind in definition.get(field, {}).values():
                    enum = isinstance(kind, list) and kind and all(isinstance(x, str) for x in kind)
                    require(bool(enum) or isinstance(kind, str) and kind in PRIMITIVES, "INVALID_REGISTRY")
            require(definition.get("execution") in EXECUTIONS | {None}, "INVALID_REGISTRY")
            require(set(definition.get("one_of", [])) <= definition.get("optional", {}).keys(), "INVALID_REGISTRY")
            if variants := definition.get("variants"):
                require_fields(variants, ("field", "require"), ("exclusive",))
                allowed = definition["inputs"].get(variants["field"])
                require(isinstance(allowed, list) and set(allowed) == set(variants["require"]), "INVALID_REGISTRY")
                require(all(set(fields) <= definition.get("optional", {}).keys() for fields in variants["require"].values()),
                        "INVALID_REGISTRY")
        used = set(w["entry_commands"]) | {w["resume_command"]} | set(w["child_dispatch"])
        used.update(child for children in w["child_dispatch"].values() for child in children)
        used.update(node["command"] for node in self.nodes.values() if "command" in node)
        require(used == set(self.commands), "INVALID_REGISTRY")
        sink = set(w["terminal"]) | set(w["suspended"])
        dynamic = w["dynamic_targets"]
        require(set(dynamic["$disposition"].values()) == sink <= self.nodes.keys(), "INVALID_REGISTRY")
        require(set(dynamic["$cursor"]) <= self.nodes.keys() - sink - {"report", "resume", "recover"}, "INVALID_REGISTRY")
        events = set()
        for rows in [w["global_precedence"], *(node["transitions"] for node in self.nodes.values())]:
            local = set()
            for row in rows:
                require(len(row) in (2, 3) and row[0] not in local
                        and row[1] in self.nodes.keys() | dynamic.keys(), "INVALID_REGISTRY")
                require((len(row) == 3 and row[2] in dynamic["$disposition"]) if row[1] == "report"
                        else len(row) == 2, "INVALID_REGISTRY")
                local.add(row[0])
            events.update(local)
        require(set(w["event_constraints"]) <= events, "INVALID_REGISTRY")
        require(all(set(route) <= events if isinstance(route, list)
                    else route in {"no_outcome_transition", "use_node_decision_event"}
                    for route in w["task_status_routes"].values()), "INVALID_REGISTRY")
        require(all(not self.nodes[node]["transitions"] for node in w["terminal"]), "INVALID_REGISTRY")
        require(w["event_constraints"]["RESTORED"]["recovery_origin"] == "resume", "INVALID_REGISTRY")
        budget = self.policy["budget"]
        require_fields(budget, ("max_elapsed_seconds", "cleanup_reserve_seconds", "max_cases_per_plan", "max_tasks",
                                "max_runtime_launches", "max_judge_attempts", "max_repair_proposal_attempts",
                                "max_tokens", "max_cost_microusd", "spending_mode", "max_resume_attempts",
                                "max_execution_retries", "max_judge_resolutions", "max_repair_cycles", "max_regression_cycles"))
        limits = set(budget) - {"max_cost_microusd", "spending_mode"}
        require(all(type(budget[key]) is int and budget[key] > 0 for key in limits), "INVALID_POLICY")
        require(budget["spending_mode"] in {"strict", "observed"}
                and (budget["max_cost_microusd"] is None or type(budget["max_cost_microusd"]) is int
                     and budget["max_cost_microusd"] > 0), "INVALID_POLICY")
        require(budget["cleanup_reserve_seconds"] < budget["max_elapsed_seconds"], "INVALID_POLICY")
        require(self.policy["loops"]["judge_resolution"]["max_new_model_attempts_per_review"] == 0, "INVALID_POLICY")
        require(self.policy["loops"]["regression"]["plan_stage_new_starts"] == 0, "INVALID_POLICY")
        require(self.policy["max_in_flight_starts"] == 1, "INVALID_POLICY")
        for node in self.nodes:
            for event, *_ in self.nodes[node]["transitions"]:
                if counter := self.charge(node, event):
                    require("max_" + counter in budget, "INVALID_POLICY")
        self._validate_graph()

    def _validate_graph(self):
        """Overapproximate admitted facts; retain the recorded report disposition."""
        w = self.workflow
        seeds = tuple((node, None, None) for node in self.nodes if node != "report")
        outgoing = {}
        queue = deque(seeds)
        while queue:
            state = queue.popleft()
            if state in outgoing:
                continue
            node, disposition, origin = state
            outgoing[state] = []
            rows = self.nodes[node]["transitions"]
            if node not in w["terminal"] + w["suspended"] + ["report"]:
                rows = rows + w["global_precedence"]
            for event, dst, *report in rows:
                if w["event_constraints"].get(event, {}).get("recovery_origin", origin) != origin:
                    continue
                if self.charge(node, event):
                    continue
                if dst == "$cursor":
                    # This branch requires entry through the charged resume edge.
                    require(node == "recover" and event == "RESTORED", "INVALID_REGISTRY")
                    continue
                if dst == "$disposition":
                    dst = w["dynamic_targets"][dst][disposition]
                next_origin = {"RETRY_CANDIDATE": node, "RESUME_VALIDATED": "resume"}.get(event, origin)
                next_state = (dst, report[0] if report else None, next_origin if dst == "recover" else None)
                outgoing[state].append(next_state)
                queue.append(next_state)
        degrees = Counter(target for targets in outgoing.values() for target in targets)
        ready = deque(state for state in outgoing if not degrees[state])
        visited = 0
        while ready:
            visited += 1
            for target in outgoing[ready.popleft()]:
                degrees[target] -= 1
                if not degrees[target]:
                    ready.append(target)
        require(visited == len(outgoing), "UNCHARGED_CYCLE")

        reachable = {w["initial"]}
        queue = deque(reachable)
        while queue:
            node = queue.popleft()
            rows = self.nodes[node]["transitions"]
            if node not in w["terminal"] + w["suspended"] + ["report"]:
                rows = rows + w["global_precedence"]
            for _, name, *_ in rows:
                targets = w["dynamic_targets"].get(name, [name])
                if isinstance(targets, dict):
                    targets = targets.values()
                for target in targets:
                    if target not in reachable:
                        reachable.add(target)
                        queue.append(target)
        require(reachable == self.nodes.keys(), "UNREACHABLE_NODE")
