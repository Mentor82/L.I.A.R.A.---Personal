"""Membership in a JSON array, independent of tag order or other tags."""
from sqlalchemy import func, select

from .base_models import Note


def has_note_tag(db, tag):
    if db.get_bind().dialect.name == "postgresql":
        values = func.json_array_elements_text(Note.tags).table_valued("value")
    else:
        values = func.json_each(Note.tags).table_valued("value")
    return select(1).select_from(values).where(
        func.lower(values.c.value) == func.lower(tag.strip().lstrip("#"))
    ).exists()
