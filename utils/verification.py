from __future__ import annotations

from datetime import datetime, timezone

import discord

from utils.core import load_config
from utils.database import get_db
from utils.embeds import build_embed


def verification_channel_id() -> int:
    return int(load_config().get("verification", {}).get("channel_id", 1250612127891197953))


def verified_role_id() -> int:
    return int(load_config().get("verification", {}).get("verified_role_id", 1250612203850170390))


def pending_verify_role_id() -> int | None:
    pending_role = load_config().get("verification", {}).get("pending_role_id")
    return int(pending_role) if pending_role else None


async def mark_verified(user_id: int) -> None:
    db = await get_db()
    await db.execute(
        "INSERT INTO users (user_id, verified_at) VALUES (?, NOW()) ON CONFLICT (user_id) DO UPDATE SET verified_at = NOW()",
        (user_id,),
    )
    await db.commit()


async def is_verified_user(user: discord.User | discord.Member) -> bool:
    verified_role = None
    if isinstance(user, discord.Member):
        role_id = load_config().get("verification", {}).get("verified_role_id")
        if role_id:
            verified_role = discord.utils.get(user.roles, id=int(role_id))
    if verified_role is not None:
        return True

    db = await get_db()
    row = await db.execute_fetchone(
        "SELECT verified_at FROM users WHERE user_id = ?",
        (user.id,),
    )
    return bool(row and row["verified_at"])


def build_verification_embed() -> discord.Embed:
    return build_embed(
        title="Account Verification",
        description=(
            "Verification is required before you can access department information or apply for civilian positions.\n\n"
            "Verification helps prevent spam and alternate accounts.\n\n"
            "Press **Verify** below, or run `/verify` in this channel."
        ),
        footer="WCRP Verification System",
    )


def account_age_days(member: discord.Member) -> int:
    if not member.created_at:
        return 0
    now = datetime.now(timezone.utc)
    delta = now - member.created_at
    return delta.days
