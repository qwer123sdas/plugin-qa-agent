"""Run one Judge request in a killable local child with a pipe-only protocol."""

from dataclasses import asdict
import json
import sys

from .candidate_repair import request_reference
from .judge_adapter import JudgeError, openai_judge


def main():
    model, instructions, data = json.load(sys.stdin.buffer)
    try:
        if instructions is None:
            output = request_reference(model, data)
        else:
            output = openai_judge(model, instructions, data)
    except JudgeError as error:
        result = {"error": str(error), **vars(error)}
    else:
        result = {"output": asdict(output)}
    sys.stdout.buffer.write(json.dumps(result).encode("utf-8"))


if __name__ == "__main__":
    main()
