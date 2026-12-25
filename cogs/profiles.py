from datetime import datetime, timezone

import discord
from discord import app_commands
from discord.ext import commands

from utils.core import defer, format_date, reply
from utils.database import DatabaseError, DatabaseTimeoutError, get_db
from utils.economy import get_account, get_transactions
from utils.embeds import DANGER, SUCCESS, member_embed
from utils.leo_case import format_case_number
from utils.leo_forms import ticket_status_emoji, warrant_status_emoji
from utils.users import get_user_row, insurance_is_valid, license_is_valid

DB_ERROR = "The database is not responding. Please try again in a moment."
SECTIONS = {
    "reg": ("Vehicles", discord.ButtonStyle.primary),
    "trl": ("Trailers", discord.ButtonStyle.primary),
    "tix": ("Citations", discord.ButtonStyle.secondary),
    "war": ("Warrants", discord.ButtonStyle.secondary),
    "eco": ("Economy", discord.ButtonStyle.success),
}


def vehicle_registration_status(vehicle: dict) -> str:
    status = vehicle.get("status") or "active"
    expires = vehicle.get("expires_at")
    if status == "active" and expires and expires <= datetime.now(timezone.utc):
        status = "expired"
    dot = {"active": "🟢", "expired": "⚪"}.get(status, "🔴")
    if not expires:
        return f"{dot} {status.title()}"
    verb = "expired" if status == "expired" else "expires"
    return f"{dot} {status.title()}, {verb} {format_date(expires)}"


def _officer_name(guild: discord.Guild | None, user_id: int | None) -> str:
    if not user_id:
        return "System"
    member = guild.get_member(user_id) if guild else None
    return member.display_name if member else f"<@{user_id}>"


async def _vehicles(member: discord.Member) -> discord.Embed:
    db = await get_db()
    rows = await db.execute_fetchall("SELECT * FROM vehicles WHERE user_id = ? ORDER BY id", (member.id,))
    embed = member_embed(member, "Registered Vehicles")
    if not rows:
        embed.description = "No vehicles registered. Add one with `/registervehicle`."
    for v in rows[:25]:
        embed.add_field(
            name=f"{v['plate']} · {v['year']} {v['make']} {v['model']}"[:256],
            value=(
                f"**Registration status:** {vehicle_registration_status(v)}\n"
                f"**Color:** {v['color']}\n"
                f"**Registered:** {format_date(v['created_at'])}"
            ),
            inline=False,
        )
    return embed


async def _trailers(member: discord.Member) -> discord.Embed:
    db = await get_db()
    rows = await db.execute_fetchall("SELECT * FROM trailers WHERE user_id = ? ORDER BY id", (member.id,))
    embed = member_embed(member, "Trailers")
    if not rows:
        embed.description = "No trailers registered. Add one with `/registertrailer`."
    for t in rows[:25]:
        value = f"**Type:** {t['trailer_type']}\n**Registered:** {format_date(t['created_at'])}"
        if (t.get("status") or "active") != "active":
            value += f"\n🔴 {t['status'].title()}"
        embed.add_field(name=t["plate"][:256], value=value[:1024], inline=False)
    return embed


async def _citations(member: discord.Member) -> discord.Embed:
    db = await get_db()
    rows = await db.execute_fetchall(
        "SELECT * FROM citation_tickets WHERE user_id = ? ORDER BY id DESC", (member.id,)
    )
    unpaid = [r for r in rows if r["payment_status"] == "unpaid"]
    embed = member_embed(member, "Citations", color=DANGER if unpaid else SUCCESS)
    if not rows:
        embed.description = "No citations on record."
        return embed
    total = sum(r["fine"] for r in unpaid)
    embed.description = f"**{len(unpaid)}** unpaid, **${total:,}** owed. Pay with `/payticket`."
    for r in rows[:10]:
        embed.add_field(
            name=f"{ticket_status_emoji(r['payment_status'])} Ticket #{r['id']} · {r['payment_status'].title()}",
            value=(
                f"**Charge:** {r['violation'][:500]}\n"
                f"**Fine:** ${r['fine']:,}\n"
                f"**Case:** #{format_case_number(r.get('case_number') or r['id'])}\n"
                f"**Issued:** {format_date(r['created_at'])} by {_officer_name(member.guild, r['issued_by'])}"
            ),
            inline=False,
        )
    if len(rows) > 10:
        embed.set_footer(text=f"Showing the latest 10 of {len(rows)}")
    return _fit(embed)


async def _warrants(member: discord.Member) -> discord.Embed:
    db = await get_db()
    rows = await db.execute_fetchall("SELECT * FROM warrants WHERE user_id = ? ORDER BY id DESC", (member.id,))
    embed = member_embed(member, "Warrants", color=DANGER if any(r["active"] for r in rows) else SUCCESS)
    if not rows:
        embed.description = "No warrants on record."
    for r in rows[:10]:
        status = r.get("status") or ("active" if r["active"] else "cleared")
        embed.add_field(
            name=(
                f"{warrant_status_emoji(int(r['active'] or 0), status)} "
                f"Case #{format_case_number(r.get('case_number') or r['id'])} · {status.title()}"
            ),
            value=(
                f"{r['reason'][:500]}\n"
                f"**Issued:** {format_date(r['created_at'])} by {_officer_name(member.guild, r['issued_by'])}"
            ),
            inline=False,
        )
    if len(rows) > 10:
        embed.set_footer(text=f"Showing the latest 10 of {len(rows)}")
    return _fit(embed)


async def _economy(member: discord.Member) -> discord.Embed:
    account = await get_account(member.id)
    transactions = await get_transactions(member.id, 5)
    embed = member_embed(member, "Economy", color=DANGER if account.get("frozen") else None)
    if account.get("frozen"):
        embed.description = "🔴 This account is frozen."
    embed.add_field(name="Wallet", value=f"${account['wallet']:,}")
    embed.add_field(name="Bank", value=f"${account['bank']:,}")
    embed.add_field(name="Net Worth", value=f"${account['wallet'] + account['bank']:,}")
    if transactions:
        lines = [f"`{t['amount']:+,}` {t['description'] or t['tx_type']}"[:200] for t in transactions]
        embed.add_field(name="Recent Transactions", value="\n".join(lines), inline=False)
    return embed


def _fit(embed: discord.Embed) -> discord.Embed:
    """Discord rejects an embed over 6000 characters, so drop the oldest entries."""
    while len(embed) > 6000:
        embed.remove_field(len(embed.fields) - 1)
    return embed


_BUILDERS = {"reg": _vehicles, "trl": _trailers, "tix": _citations, "war": _warrants, "eco": _economy}


class ProfileButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"prof_(?P<section>reg|trl|tix|war|eco)_(?P<user_id>\d+)",
):
    """Works from its ID alone, so profile buttons never expire."""

    def __init__(self, section: str, user_id: int):
        label, style = SECTIONS[section]
        super().__init__(discord.ui.Button(label=label, style=style, custom_id=f"prof_{section}_{user_id}"))
        self.section = section
        self.user_id = user_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(match["section"], int(match["user_id"]))

    async def callback(self, interaction: discord.Interaction) -> None:
        member = interaction.guild.get_member(self.user_id) if interaction.guild else None
        if member is None:
            await reply(interaction, "That member is no longer in the server.", ephemeral=True)
            return
        try:
            embed = await _BUILDERS[self.section](member)
        except (DatabaseError, DatabaseTimeoutError):
            await reply(interaction, DB_ERROR, ephemeral=True)
            return
        await reply(interaction, embed=embed, ephemeral=True)


async def _profile_embed(member: discord.Member) -> discord.Embed:
    db = await get_db()
    row = await get_user_row(db, member.id)

    async def count(sql: str) -> int:
        return (await db.execute_fetchone(sql, (member.id,)))["cnt"]

    vehicles = await count("SELECT COUNT(*) AS cnt FROM vehicles WHERE user_id = ?")
    trailers = await count("SELECT COUNT(*) AS cnt FROM trailers WHERE user_id = ?")
    unpaid = await count(
        "SELECT COUNT(*) AS cnt FROM citation_tickets WHERE user_id = ? AND payment_status = 'unpaid'"
    )
    warrants = await count("SELECT COUNT(*) AS cnt FROM warrants WHERE user_id = ? AND active = 1")

    if row.get("license_suspended"):
        license_text = "🔴 Suspended\nPay your citations or use `/shop`"
    elif license_is_valid(row):
        license_text = f"🟢 Active\nExpires {format_date(row['license_expires_at'])}"
    elif row.get("license_expires_at"):
        license_text = "⚪ Expired\nRenew in `/shop`"
    else:
        license_text = "⚪ None\nBuy in `/shop`"
    if insurance_is_valid(row):
        insurance_text = f"🟢 Active\nExpires {format_date(row['insurance_expires_at'])}"
    else:
        insurance_text = "⚪ None\nBuy in `/shop`"

    embed = member_embed(member, "Member Profile", color=member.color.value or None)
    embed.set_thumbnail(url=member.display_avatar.url)
    embed.add_field(name="Driver's License", value=license_text)
    embed.add_field(name="Insurance", value=insurance_text)
    embed.add_field(name="\u200b", value="\u200b")
    embed.add_field(name="Vehicles", value=f"{vehicles} registered\n{trailers} trailer(s)")
    embed.add_field(name="Unpaid Citations", value=f"{'🔴' if unpaid else '🟢'} {unpaid}")
    embed.add_field(name="Active Warrants", value=f"{'🔴' if warrants else '🟢'} {warrants}")
    return embed


class Profiles(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="profile", description="View a member's profile")
    @app_commands.describe(user="Member to view (defaults to yourself)")
    async def profile(self, interaction: discord.Interaction, user: discord.Member | None = None):
        target = user or interaction.user
        await defer(interaction, ephemeral=False)
        try:
            embed = await _profile_embed(target)
        except (DatabaseError, DatabaseTimeoutError):
            await reply(interaction, DB_ERROR, ephemeral=True)
            return
        view = discord.ui.View(timeout=None)
        for section in SECTIONS:
            view.add_item(ProfileButton(section, target.id))
        await reply(interaction, embed=embed, view=view)


async def setup(bot: commands.Bot):
    bot.add_dynamic_items(ProfileButton)
    await bot.add_cog(Profiles(bot))
