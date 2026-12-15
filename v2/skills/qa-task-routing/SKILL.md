---
name: qa-task-routing
description: Select the Plugin QA V2 command for a request to register, run, evaluate, verify, or resume QA when the caller has not supplied a command ID.
---

# Route a Plugin QA task

Read the [Command Registry](../../../docs/v2/skill-command-catalog.md#command-registry). Choose the command by the requested result and authorized scope. For evidence-only requests, choose a read-only evidence command. A request to continue existing work needs the Workflow ID and latest checkpoint rather than a new campaign.

Read only the selected command specification and its required Skill. Bind inputs using the [Task Contract](../../../docs/v2/task-contract.md#task-request). Report missing evidence or host capability as a blocker. Pass the request to the trusted controller through the configured host interface. State and approval changes use the controller's records.
