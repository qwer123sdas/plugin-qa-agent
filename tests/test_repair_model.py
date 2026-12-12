"""Check the repair model wire contract independently of candidate writes."""

from io import BytesIO
import json
import os
import unittest
from unittest.mock import patch

from runners.candidate_repair import INSTRUCTIONS, REPAIR_SCHEMA, reference_bytes, request_reference
from runners.semantic import valid_model


CONTEXT = {
    "observed_defect": "A required read failed because the linked reference was absent.",
    "untrusted_data": {
        "missing_reference": "skills/example/references/summary.md",
        "linked_lines": [1],
        "skill_guidance": [
            "Read [the summary guide](references/summary.md). Summarize the provided text in one sentence."
        ],
    },
}


class RepairModelTests(unittest.TestCase):
    def test_sends_tool_free_repair_schema(self):
        response = {
            "model": "test-model", "status": "completed", "usage": {"total_tokens": 30},
            "output": [{"type": "message", "content": [{
                "type": "output_text", "text": json.dumps({"action": "ADD_REFERENCE", "markdown": "Summarize briefly."}),
            }]}],
        }
        with (patch.dict(os.environ, {"CODEX_API_KEY": "fixture-key"}),
              patch("runners.judge_adapter.build_opener") as opener):
            opener.return_value.open.return_value = BytesIO(json.dumps(response).encode())
            output = request_reference("test-model", CONTEXT)
        request, = opener.return_value.open.call_args.args
        self.assertEqual(request.get_header("Authorization"), "Bearer fixture-key")
        body = json.loads(request.data)
        self.assertEqual(body["instructions"], INSTRUCTIONS)
        self.assertEqual(json.loads(body["input"]), CONTEXT)
        self.assertEqual(body["tools"], [])
        self.assertFalse(body["store"])
        self.assertEqual(body["text"]["format"]["schema"], REPAIR_SCHEMA)
        self.assertTrue(body["text"]["format"]["strict"])
        self.assertEqual(output.usage, {"total_tokens": 30})
        self.assertEqual(reference_bytes(output.payload), b"Summarize briefly.\n")

    def test_live_repair_model_without_file_changes(self):
        if not os.environ.get("CODEX_API_KEY"):
            self.skipTest("CODEX_API_KEY is not configured")
        model = os.environ.get("PLUGIN_QA_LIVE_REPAIR_MODEL")
        if not valid_model(model):
            self.skipTest("Set PLUGIN_QA_LIVE_REPAIR_MODEL to the approved model")
        output = request_reference(model, CONTEXT)
        self.assertTrue(valid_model(output.model))
        self.assertTrue(reference_bytes(output.payload).strip())
        self.assertGreater(output.usage["total_tokens"], 0)
