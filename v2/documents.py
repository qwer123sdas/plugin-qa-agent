"""Load selected QA Manager instructions and verify the documentation graph."""

import re
from pathlib import Path

import yaml

from .contracts import require
from .definitions import REPOSITORY, UniqueLoader


ROOT = Path(__file__).resolve().parent
HEADINGS = {"입력과 출력", "선행 조건", "완료 기준", "허용 도구", "실패 처리"}
TOOLS = {"read.bound", "run.script", "write.record", "infer.author", "infer.judge", "infer.repair",
         "run.target", "write.candidate", "manage.schedule"}
ROLE_TOOLS = {"qa-plan-authoring": "infer.author", "qa-independent-judge": "infer.judge",
              "qa-repair-proposal": "infer.repair"}
BASE_TOOLS = {"read.bound", "run.script", "write.record"}
TARGET_TOOLS = BASE_TOOLS | {"run.target"}
LINK = re.compile(r"\[[^\]\n]+\]\(([^)\s]+)\)")
FRONTMATTER = re.compile(r"\A---\n(.+?)\n---\n(.*)\Z", re.DOTALL)


def document(path):
    match = FRONTMATTER.fullmatch(path.read_text(encoding="utf-8"))
    require(match is not None, "INVALID_DOCUMENT")
    metadata = yaml.load(match[1], Loader=UniqueLoader)
    require(isinstance(metadata, dict), "INVALID_DOCUMENT")
    return metadata, match[2]


class ManagerLibrary:
    def __init__(self, definitions, root=ROOT):
        self.definitions = definitions
        self.root = root.resolve()

    def command(self, command_id):
        definition = self.definitions.command(command_id, self.definitions.revision)
        path = self.root / "commands" / f"{command_id}.md"
        meta, body = document(path)
        fields = {"command_id": command_id, "command_revision": self.definitions.revision,
                  "inputs": list(definition["inputs"]), "optional": list(definition.get("optional", ())),
                  "outputs": list(definition["outputs"]), "skills": [definition["skill"]] if "skill" in definition else []}
        require(meta.keys() == fields.keys() | {"tools", "loads"} and all(meta.get(k) == v for k, v in fields.items()),
                "DOCUMENT_CONTRACT_MISMATCH", command_id)
        headings = re.findall(r"^## (.+)$", body, re.MULTILINE)
        require(set(headings) == HEADINGS and len(headings) == len(HEADINGS), "INVALID_DOCUMENT", command_id)
        schema_text = body.split("## 입력과 출력\n", 1)[1].split("\n## ", 1)[0]
        schema_names = re.findall(r"`([a-z][a-z0-9_]+)`", schema_text)
        require(schema_names == fields["inputs"] + fields["optional"] + fields["outputs"],
                "DOCUMENT_CONTRACT_MISMATCH", command_id)
        tools = meta["tools"]
        expected = BASE_TOOLS.copy()
        if skill := definition.get("skill"):
            expected.add(ROLE_TOOLS[skill])
        if command_id == "qa.runtime.run":
            expected = TARGET_TOOLS
        if command_id == "qa.repair.apply":
            expected.add("write.candidate")
        if command_id == "qa.schedule.manage":
            expected.add("manage.schedule")
        require(isinstance(tools, list) and len(tools) == len(expected) and set(tools) == expected <= TOOLS,
                "DOCUMENT_ROLE_OVERLAP", command_id)
        tool_text = body.split("## 허용 도구\n", 1)[1].split("\n## ", 1)[0]
        require(re.findall(r"`([a-z.]+)`", tool_text) == tools, "DOCUMENT_ROLE_OVERLAP", command_id)
        return path, meta, body

    def selected(self, command_id):
        """Return the selected leaf documents only; the target role has no access."""
        require(command_id != "qa.runtime.run", "ROLE_MISMATCH")
        path, meta, body = self.command(command_id)
        material = {path.name: body}
        references = [(path, ref) for ref in meta["loads"]]
        for name in meta["skills"]:
            skill = self.root / "skills" / name / "SKILL.md"
            info, guidance = document(skill)
            require(info.get("name") == name, "INVALID_DOCUMENT")
            material[f"{name}/SKILL.md"] = guidance
            if ref := info.get("metadata", {}).get("qa-reference"):
                references.append((skill, ref))
        for owner, ref in references:
            leaf = self._reference(owner, ref)
            material[leaf.name] = leaf.read_text(encoding="utf-8")
        return material

    def _reference(self, owner, ref):
        require(isinstance(ref, str), "INVALID_DOCUMENT")
        path = (owner.parent / ref).resolve()
        require(path.is_relative_to(self.root / "references") and path.suffix == ".md" and path.is_file(),
                "MISSING_DOCUMENT_REFERENCE", str(owner.name))
        return path

    def validate(self):
        commands = self.definitions.commands
        require({p.stem for p in (self.root / "commands").glob("*.md")} == set(commands), "MISSING_DOCUMENT_REFERENCE")
        skills = {p.parent.name: p for p in (self.root / "skills").glob("*/SKILL.md")}
        require(set(skills) == set(ROLE_TOOLS) | {"qa-task-routing"}, "MISSING_DOCUMENT_REFERENCE")
        paths = {p.resolve() for pattern in ("commands/*.md", "skills/*/SKILL.md", "references/*.md", "hosts/*.md")
                 for p in self.root.glob(pattern)}
        graph = {path: set() for path in paths}
        references = set()
        for name in commands:
            path, meta, body = self.command(name)
            for ref in meta["loads"]:
                require(ref in LINK.findall(body), "MISSING_DOCUMENT_REFERENCE", name)
                references.add(self._reference(path, ref))
            graph[path].update(skills[skill].resolve() for skill in meta["skills"])
        for name, path in skills.items():
            info, body = document(path)
            require(info.get("name") == name and bool(info.get("description")), "INVALID_DOCUMENT")
            if ref := info.get("metadata", {}).get("qa-reference"):
                require(ref in LINK.findall(body), "MISSING_DOCUMENT_REFERENCE", name)
                references.add(self._reference(path, ref))
        require(references == {p.resolve() for p in (self.root / "references").glob("*.md")}, "UNREFERENCED_DOCUMENT")
        for path in paths:
            for link in LINK.findall(path.read_text(encoding="utf-8")):
                if link.startswith(("https://", "http://")):
                    continue
                relative, _, anchor = link.partition("#")
                dest = (path.parent / relative).resolve() if relative else path
                require(dest.is_relative_to(REPOSITORY) and dest.is_file(), "MISSING_DOCUMENT_REFERENCE", link)
                if anchor:
                    self._validate_anchor(dest, anchor)
                if dest in paths and path != dest:
                    graph[path].add(dest)
        visited, pending = set(), set()

        def visit(path):
            require(path not in pending, "DOCUMENT_REFERENCE_CYCLE", path.name)
            if path not in visited:
                pending.add(path)
                for link in graph[path]:
                    visit(link)
                pending.remove(path)
                visited.add(path)

        for path in graph:
            visit(path)
        return {"commands": len(commands), "skills": len(skills), "references": len(references), "documents": len(paths)}

    @staticmethod
    def _validate_anchor(path, anchor):
        text = path.read_text(encoding="utf-8")
        if re.fullmatch(r"L[1-9]\d*", anchor):
            require(int(anchor[1:]) <= len(text.splitlines()), "MISSING_DOCUMENT_REFERENCE", anchor)
            return
        headings = {re.sub(r"[^\w -]", "", title.lower()).replace(" ", "-")
                    for title in re.findall(r"^#{1,6} (.+)$", text, re.MULTILINE)}
        require(f'id="{anchor}"' in text or anchor in headings, "MISSING_DOCUMENT_REFERENCE", anchor)
