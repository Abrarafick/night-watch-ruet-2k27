from datetime import date, datetime, timezone, timedelta
import re

BST_OFFSET = timezone(timedelta(hours=6))
_BST_TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+06:00$")
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def parse_bst_timestamp(value: str) -> datetime:
    """Strictly parse a whole-second Bangladesh time timestamp (YYYY-MM-DDTHH:MM:SS+06:00)."""
    if not isinstance(value, str) or not _BST_TS_RE.match(value):
        raise ValueError("Timestamp must match YYYY-MM-DDTHH:MM:SS+06:00")
    dt = datetime.fromisoformat(value)
    if dt.utcoffset() != timedelta(hours=6):
        raise ValueError("Timestamp must have +06:00 offset")
    return dt


def parse_iso_date(value: str) -> date:
    """Strictly parse a YYYY-MM-DD calendar date."""
    if not isinstance(value, str) or not _ISO_DATE_RE.match(value):
        raise ValueError("Date must match YYYY-MM-DD")
    return date.fromisoformat(value)


def dhaka_hour_bucket(dt: datetime) -> str:
    """Return the Dhaka clock hour bucket (YYYY-MM-DDTHH) for analyst hold capacity."""
    return to_bst(dt).strftime("%Y-%m-%dT%H")


def ensure_utc(dt: datetime) -> datetime:
    """Normalize any datetime (tz-aware or naive UTC from SQLite) to UTC-aware."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def to_bst(dt: datetime) -> datetime:
    """Convert any datetime to Bangladesh Standard Time (UTC+06:00)."""
    return ensure_utc(dt).astimezone(BST_OFFSET)
