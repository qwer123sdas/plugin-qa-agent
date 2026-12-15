"""Validate the V2 registries without creating state or starting models."""

import json

from v2.definitions import Definitions
from v2.documents import ManagerLibrary


def main():
    definitions = Definitions.load()
    documents = ManagerLibrary(definitions).validate()
    print(json.dumps({**documents, "nodes": len(definitions.nodes), "definitions_sha256": definitions.digest}, sort_keys=True))


if __name__ == "__main__":
    main()
