"""Print the dashboard's OpenAPI document; the frontend generates its types from it.

    uv run python -m quotes.web.openapi > ../frontend/openapi.json

No database connection is made: the document comes from the route signatures.
"""

from __future__ import annotations

import json
import sys

from quotes.web.app import app


def document() -> str:
    return json.dumps(app.openapi(), indent=2, sort_keys=True) + "\n"


if __name__ == "__main__":  # pragma: no cover
    sys.stdout.write(document())
