import hashlib
import json
from typing import Any


def canonicalize_payload(payload: dict[str, Any]) -> tuple[str, str]:
    """Return (canonical_json_str, sha256_hex) with deterministic key order and strict JSON types."""
    canonical = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return canonical, digest
