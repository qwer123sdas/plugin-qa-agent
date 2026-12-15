---
name: qa-repair-proposal
description: Propose a minimal candidate repair for an evidence-confirmed Plugin defect within the authorized qa.repair.propose scope.
metadata:
  qa-reference: ../../references/candidate-policy.md
---

# Propose a candidate repair

Read the [candidate policy](../../references/candidate-policy.md). The controller supplies the confirmed defect and authorized destination. Return supported missing-reference content or `NEEDS_REVIEW` under the V1 output contract. Ineligible defects are filtered by the controller before this Skill is called.

Return the proposed content, reason, and evidence links in the assigned schema. Apply, test, and approve the candidate through separate commands. Preserve source, frozen expectations, and raw evidence.
