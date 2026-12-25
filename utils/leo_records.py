"""Save citations and warrants."""

from __future__ import annotations

import json

from utils.database import get_db
from utils.leo_case import allocate_case_number
from utils.users import ensure_user


async def create_citation(*, subject_id: int, issued_by: int, form_data: dict, fine: int, violation: str) -> dict:
    case_no = await allocate_case_number()
    db = await get_db()
    await ensure_user(db, subject_id)
    return await db.execute_fetchone(
        """
        INSERT INTO citation_tickets (
            user_id, violation, fine, issued_by, payment_status, form_json, case_number
        )
        VALUES (?, ?, ?, ?, 'unpaid', ?, ?)
        RETURNING *
        """,
        (subject_id, violation, fine, issued_by, json.dumps(form_data), case_no),
    )


async def create_warrant(*, subject_id: int, issued_by: int, form_data: dict, reason: str) -> dict:
    case_no = await allocate_case_number()
    db = await get_db()
    await ensure_user(db, subject_id)
    return await db.execute_fetchone(
        """
        INSERT INTO warrants (
            user_id, reason, issued_by, active, status, form_json, case_number
        )
        VALUES (?, ?, ?, 1, 'active', ?, ?)
        RETURNING *
        """,
        (subject_id, reason, issued_by, json.dumps(form_data), case_no),
    )
