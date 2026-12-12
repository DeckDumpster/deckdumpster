"""Shared utilities for MTG Collector."""

import json
import os
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional


def get_mtgc_home() -> Path:
    """Return the MTGC home directory (MTGC_HOME env or ~/.mtgc)."""
    if "MTGC_HOME" in os.environ:
        return Path(os.environ["MTGC_HOME"])
    return Path.home() / ".mtgc"


def now_iso() -> str:
    """Return current time as ISO 8601 string."""
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def parse_json_array(value: Optional[str]) -> list:
    """Parse a JSON array string, returning empty list for None/empty."""
    if not value:
        return []
    try:
        return json.loads(value)
    except (json.JSONDecodeError, TypeError):
        return []


def to_json_array(value: Optional[list]) -> Optional[str]:
    """Convert a list to JSON string, returning None for empty/None."""
    if not value:
        return None
    return json.dumps(value)


#: The five values `collection.condition` accepts.  The CHECK constraint in
#: schema.py is the authority; this mirrors it so a caller can reject an
#: unknown condition with a 400 instead of taking an IntegrityError.
CONDITIONS = (
    "Near Mint",
    "Lightly Played",
    "Moderately Played",
    "Heavily Played",
    "Damaged",
)

# The most copies one add may make, on the website and through the /mcp tool.
MAX_ADD_QTY = 1000


def normalize_condition(condition: str) -> str:
    """Normalize condition strings to standard format."""
    condition = condition.strip()

    # Common abbreviations
    abbrevs = {
        "NM": "Near Mint",
        "LP": "Lightly Played",
        "MP": "Moderately Played",
        "HP": "Heavily Played",
        "D": "Damaged",
        "DM": "Damaged",
        "DMG": "Damaged",
        "PL": "Lightly Played",
        "SP": "Lightly Played",  # Slightly Played -> Lightly Played
        "EX": "Lightly Played",  # Excellent -> Lightly Played
        "GD": "Lightly Played",  # Good -> Lightly Played
        "VG": "Lightly Played",  # Very Good -> Lightly Played
    }

    upper = condition.upper()
    if upper in abbrevs:
        return abbrevs[upper]

    # Already in full form
    for v in CONDITIONS:
        if v.lower() == condition.lower():
            return v

    # Default to Near Mint if unrecognized
    return "Near Mint"


def normalize_finish(finish: str) -> str:
    """Normalize finish strings to standard format."""
    finish = finish.strip().lower()

    if finish in ("foil", "f", "yes", "true", "1"):
        return "foil"
    elif finish in ("etched", "e"):
        return "etched"
    else:
        return "nonfoil"


def store_source_image(tenant_id: Optional[str], data_or_path, original_name: str) -> str:
    """Put a source image in the tenant's `source` store and return its bare name.

    `tenant_id` None is single-tenant mode. `data_or_path` is bytes or a local
    path. The name is `<stem>_<uuid8><suffix>` of `original_name`, so two photos
    with one name never collide.
    """
    from mtg_collector.tenancy import images

    orig = Path(original_name)
    unique_name = f"{orig.stem}_{uuid.uuid4().hex[:8]}{orig.suffix}"
    if not isinstance(data_or_path, (bytes, bytearray)):
        data_or_path = Path(data_or_path).expanduser().resolve()
    images.put(tenant_id, "source", unique_name, data_or_path)
    return unique_name


def format_box(title: str, width: int = 100) -> str:
    """Format a box title for CLI output."""
    return f"{'═' * width}\n{title.center(width)}\n{'═' * width}"
