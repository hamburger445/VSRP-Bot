from datetime import datetime, timedelta, timezone

import discord
from discord import app_commands
from discord.ext import commands

from utils.helpers import log_action
from utils.core import load_config
from utils.database import DatabaseError, DatabaseTimeoutError, get_db
from utils.core import defer, reply
from utils.economy import EconomyError, ensure_account, modify_wallet, set_balances
from utils.embeds import member_embed
from utils.permissions import is_staff
from utils.helpers import (
    notify_account_frozen,
    notify_account_unfrozen,
    notify_ticket_paid,
    notify_trailer_registered,
    notify_vehicle_registered,
    notify_wallet_adjustment,
)
from utils.tickets import check_registration_allowed
from utils.users import ensure_user, set_license_suspended, sync_member_roles


def _when(value: datetime | None) -> str:
    return f"<t:{int(value.timestamp())}:D>" if value else "Unknown"


async def _overview_embed(member: discord.Member) -> discord.Embed:
    db = await get_db()

    async def rows(sql: str) -> list[dict]:
        return await db.execute_fetchall(sql, (member.id,))

    user = await db.execute_fetchone("SELECT verified_at FROM users WHERE user_id = ?", (member.id,))
    apps = [r["status"] for r in await rows("SELECT status FROM applications WHERE user_id = ?")]
    tickets = [r["status"] for r in await rows("SELECT status FROM support_tickets WHERE user_id = ?")]
    cases = await rows("SELECT action_type, active FROM mod_cases WHERE user_id = ?")
    kinds = [c["action_type"] for c in cases]
    bans = sum(kinds.count(k) for k in ("softban", "hardban", "ban", "modban"))

    departments = load_config().get("roles", {}).get("departments", {}) or {}
    dept_ids = {int(v) for v in departments.values() if isinstance(v, int) and v}
    dept_roles = [r.mention for r in member.roles if r.id in dept_ids]
    verified_at = user.get("verified_at") if user else None

    embed = member_embed(member, "Member Overview")
    embed.set_thumbnail(url=member.display_avatar.url)
    embed.add_field(name="Account", value=f"{member.mention}\n`{member.id}`")
    embed.add_field(name="Created", value=_when(member.created_at))
    embed.add_field(name="Joined", value=_when(member.joined_at))
    embed.add_field(name="Verified", value=_when(verified_at) if verified_at else "No")
    embed.add_field(name="Highest Role", value=member.top_role.mention)
    embed.add_field(name="Departments", value=", ".join(dept_roles)[:1024] or "None")
    embed.add_field(
        name="Applications",
        value=f"{apps.count('pending')} pending\n{apps.count('accepted')} accepted\n{apps.count('denied')} denied",
    )
    embed.add_field(name="Support Tickets", value=f"{tickets.count('open')} open\n{tickets.count('closed')} closed")
    embed.add_field(
        name="Moderation",
        value=f"{kinds.count('warn')} warnings\n{kinds.count('strike')} strikes\n{bans} bans\n{len(cases)} cases total",
    )
    return embed


class AdminView(discord.ui.View):
    def __init__(self, member: discord.Member):
        super().__init__(timeout=900)
        self.member = member

    async def _show(self, interaction: discord.Interaction, title: str, sql: str, line) -> None:
        db = await get_db()
        rows = await db.execute_fetchall(sql, (self.member.id,))
        text = "\n".join(line(r) for r in rows) or "Nothing on record."
        await reply(interaction, embed=member_embed(self.member, title, text[:4096]), ephemeral=True)

    @discord.ui.button(label="Applications", style=discord.ButtonStyle.primary)
    async def applications(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._show(
            interaction,
            "Applications",
            "SELECT * FROM applications WHERE user_id = ? ORDER BY id DESC LIMIT 10",
            lambda r: f"**#{r['id']}** {r['status'].title()}, {_when(r['created_at'])}"
            + (f"\n{r['review_reason'][:200]}" if r.get("review_reason") else ""),
        )

    @discord.ui.button(label="Tickets", style=discord.ButtonStyle.primary)
    async def tickets(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._show(
            interaction,
            "Support Tickets",
            "SELECT * FROM support_tickets WHERE user_id = ? ORDER BY id DESC LIMIT 10",
            lambda r: f"**#{r['id']}** {r['category'].title()}: {r['status'].title()}, {_when(r['created_at'])}",
        )

    @discord.ui.button(label="Moderation", style=discord.ButtonStyle.danger)
    async def moderation(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._show(
            interaction,
            "Moderation History",
            "SELECT * FROM mod_cases WHERE user_id = ? ORDER BY id DESC LIMIT 10",
            lambda r: f"**#{r['id']}** {r['action_type'].title()} by <@{r['moderator_id']}>, "
            f"{_when(r['created_at'])}\n{r['reason'][:200]}",
        )

    @discord.ui.button(label="Refresh", style=discord.ButtonStyle.secondary)
    async def refresh(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.edit_message(embed=await _overview_embed(self.member), view=self)


class PaymentError(Exception):
    """A ticket that can't be paid. The text is shown to the member."""


class Admin(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="adminview", description="View a complete overview for a member (staff only)")
    @app_commands.describe(member="Member to inspect")
    async def adminview(self, interaction: discord.Interaction, member: discord.Member):
        if not is_staff(interaction.user):
            await reply(interaction, "Staff only.", ephemeral=True)
            return
        await defer(interaction, ephemeral=True)
        try:
            embed = await _overview_embed(member)
        except (DatabaseTimeoutError, DatabaseError):
            await reply(interaction, "Database error. Please try again.", ephemeral=True)
            return
        await reply(interaction, embed=embed, view=AdminView(member), ephemeral=True)

    def _max_vehicles(self) -> int:
        return load_config().get("vehicles", {}).get("max_per_member", 5)

    @app_commands.command(name="payticket", description="Pay a citation ticket by ID")
    @app_commands.describe(ticket_id="Ticket ID to pay")
    async def pay_ticket(self, interaction: discord.Interaction, ticket_id: int):
        await defer(interaction, ephemeral=True)
        user_id = interaction.user.id
        try:
            await ensure_account(user_id)
            db = await get_db()
            async with db._pool.acquire() as conn:  # noqa: SLF001
                async with conn.transaction():
                    ticket = await conn.fetchrow(
                        "SELECT * FROM citation_tickets WHERE id = $1 AND user_id = $2 FOR UPDATE",
                        ticket_id,
                        user_id,
                    )
                    if not ticket:
                        raise PaymentError("Ticket not found. Ticket IDs are listed under Citations in `/profile`.")
                    if ticket["payment_status"] == "paid":
                        raise PaymentError("This ticket is already paid.")
                    fine = ticket["fine"]
                    account = await conn.fetchrow(
                        "SELECT wallet, frozen FROM economy_accounts WHERE user_id = $1 FOR UPDATE", user_id
                    )
                    if account["frozen"]:
                        raise PaymentError("Your account is frozen.")
                    balance = account["wallet"] - fine
                    if balance < 0:
                        raise PaymentError(f"You need ${fine:,} but only have ${account['wallet']:,}.")
                    await conn.execute(
                        "UPDATE economy_accounts SET wallet = $1 WHERE user_id = $2", balance, user_id
                    )
                    await conn.execute(
                        """
                        INSERT INTO economy_transactions (user_id, tx_type, amount, balance_after, description)
                        VALUES ($1, 'ticket_payment', $2, $3, $4)
                        """,
                        user_id,
                        -fine,
                        balance,
                        f"Paid ticket #{ticket_id}",
                    )
                    await conn.execute(
                        "UPDATE citation_tickets SET payment_status = 'paid', paid_at = NOW() WHERE id = $1",
                        ticket_id,
                    )
                    unpaid = await conn.fetchval(
                        "SELECT COUNT(*) FROM citation_tickets WHERE user_id = $1 AND payment_status = 'unpaid'",
                        user_id,
                    )
            all_paid = unpaid == 0
        except PaymentError as exc:
            await reply(interaction, str(exc), ephemeral=True)
            return
        except (DatabaseTimeoutError, DatabaseError):
            await reply(interaction, "Database error. Please try again.", ephemeral=True)
            return

        license_restored = False
        if all_paid:
            license_restored = await set_license_suspended(
                interaction.user.id,
                False,
                notify_client=self.bot,
                guild=interaction.guild,
                reason="All citation tickets have been paid.",
            )

        await notify_ticket_paid(
            self.bot,
            interaction.user.id,
            ticket_id=ticket_id,
            fine=fine,
            registration_restored=license_restored,
            guild=interaction.guild,
        )

        await log_action(
            self.bot,
            "ticket_payment",
            interaction.user.id,
            target_id=interaction.user.id,
            details={"ticket_id": ticket_id, "fine": fine},
            channel_key="tickets",
        )
        await reply(interaction, f"Ticket #{ticket_id} paid for ${fine:,}.", ephemeral=True)

    @app_commands.command(name="registervehicle", description="Register a vehicle to your profile")
    @app_commands.describe(make="Make", model="Model", year="Year", color="Color", plate="Plate")
    async def register_vehicle(
        self,
        interaction: discord.Interaction,
        make: str,
        model: str,
        year: app_commands.Range[int, 1900, 2100],
        color: str,
        plate: str,
    ):
        member = interaction.user
        allowed, msg = await check_registration_allowed(member.id)
        if not allowed:
            await reply(interaction, msg, ephemeral=True)
            return
        await defer(interaction, ephemeral=True)
        plate_upper = plate.strip().upper()
        try:
            db = await get_db()
            count = await db.execute_fetchone(
                "SELECT COUNT(*) AS cnt FROM vehicles WHERE user_id = ?", (member.id,)
            )
            if count["cnt"] >= self._max_vehicles():
                await reply(
                    interaction,
                    f"You have reached the vehicle limit ({self._max_vehicles()}).",
                    ephemeral=True,
                )
                return
            existing = await db.execute_fetchone("SELECT id FROM vehicles WHERE plate = ?", (plate_upper,))
            if existing:
                await reply(interaction, f"Plate {plate_upper} is already registered.", ephemeral=True)
                return
            await ensure_user(db, member.id)
            days = load_config().get("registration", {}).get("vehicle_month_days", 30)
            expires_at = datetime.now(timezone.utc) + timedelta(days=days)
            await db.execute(
                """
                INSERT INTO vehicles (user_id, make, model, year, color, plate, status, expires_at)
                VALUES (?, ?, ?, ?, ?, ?, 'active', ?)
                """,
                (member.id, make.strip(), model.strip(), year, color.strip(), plate_upper, expires_at),
            )
            await db.commit()
        except (DatabaseTimeoutError, DatabaseError):
            await reply(interaction, "Database error. Please try again.", ephemeral=True)
            return
        await log_action(
            self.bot,
            "vehicle_registration",
            interaction.user.id,
            target_id=member.id,
            details={"plate": plate_upper, "make": make, "model": model},
        )
        channel_id = load_config().get("channels", {}).get("vehicle_registration")
        if channel_id:
            ch = interaction.guild.get_channel(channel_id)
            if ch:
                embed = discord.Embed(title="Vehicle Registered", color=0x27AE60)
                embed.add_field(name="Owner", value=member.mention, inline=True)
                embed.add_field(name="Plate", value=plate_upper, inline=True)
                embed.add_field(name="Vehicle", value=f"{year} {color} {make} {model}", inline=False)
                await ch.send(embed=embed)
        await notify_vehicle_registered(
            self.bot,
            member.id,
            plate=plate_upper,
            vehicle=f"{year} {color} {make} {model}",
            guild=interaction.guild,
        )
        if interaction.guild:
            await sync_member_roles(self.bot, interaction.guild, member.id)
        reg = load_config().get("registration", {})
        await reply(
            interaction,
            f"Vehicle {plate_upper} registered. Registration expires in {reg.get('vehicle_month_days', 30)} days. "
            f"Renew for ${reg.get('vehicle_renew_cost', 32):,} in the shop (`/shop`).",
            ephemeral=True,
        )

    @app_commands.command(name="registertrailer", description="Register a trailer to your profile")
    @app_commands.describe(trailer_type="Trailer type", plate="Plate number")
    async def register_trailer(
        self,
        interaction: discord.Interaction,
        trailer_type: str,
        plate: str,
    ):
        member = interaction.user
        allowed, msg = await check_registration_allowed(member.id)
        if not allowed:
            await reply(interaction, msg, ephemeral=True)
            return
        await defer(interaction, ephemeral=True)
        plate_upper = plate.strip().upper()
        try:
            db = await get_db()
            existing = await db.execute_fetchone("SELECT id FROM trailers WHERE plate = ?", (plate_upper,))
            if existing:
                await reply(interaction, f"Plate {plate_upper} is already registered.", ephemeral=True)
                return
            await ensure_user(db, member.id)
            await db.execute(
                "INSERT INTO trailers (user_id, trailer_type, plate, status) VALUES (?, ?, ?, 'active')",
                (member.id, trailer_type.strip(), plate_upper),
            )
            await db.commit()
        except (DatabaseTimeoutError, DatabaseError):
            await reply(interaction, "Database error. Please try again.", ephemeral=True)
            return
        await log_action(
            self.bot,
            "trailer_registration",
            interaction.user.id,
            target_id=member.id,
            details={"plate": plate_upper, "type": trailer_type},
        )
        await notify_trailer_registered(
            self.bot,
            member.id,
            plate=plate_upper,
            trailer_type=trailer_type.strip(),
            guild=interaction.guild,
        )
        await reply(interaction, f"Trailer {plate_upper} registered to your profile.", ephemeral=True)

    economyadmin = app_commands.Group(name="economyadmin", description="Economy management (staff only)")

    @economyadmin.command(name="add", description="Add money to a user's wallet")
    async def eco_add(self, interaction: discord.Interaction, member: discord.Member, amount: app_commands.Range[int, 1]):
        if not is_staff(interaction.user):
            await reply(interaction, "Staff only.", ephemeral=True)
            return
        await defer(interaction, ephemeral=True)
        try:
            await modify_wallet(member.id, amount, "admin_add", f"Added by {interaction.user.id}")
        except EconomyError as exc:
            await reply(interaction, str(exc), ephemeral=True)
            return
        except (DatabaseTimeoutError, DatabaseError):
            await reply(interaction, "Database error.", ephemeral=True)
            return
        await log_action(
            self.bot, "economy", interaction.user.id, target_id=member.id, details={"action": "add", "amount": amount}
        )
        await notify_wallet_adjustment(
            self.bot,
            member.id,
            amount=amount,
            action="Staff added funds",
            by_staff=interaction.user.display_name,
            guild=interaction.guild,
        )
        await reply(interaction, f"Added ${amount:,} to {member.mention}'s wallet.", ephemeral=True)

    @economyadmin.command(name="remove", description="Remove money from a user's wallet")
    async def eco_remove(self, interaction: discord.Interaction, member: discord.Member, amount: app_commands.Range[int, 1]):
        if not is_staff(interaction.user):
            await reply(interaction, "Staff only.", ephemeral=True)
            return
        await defer(interaction, ephemeral=True)
        try:
            await modify_wallet(member.id, -amount, "admin_remove", f"Removed by {interaction.user.id}")
        except EconomyError as exc:
            await reply(interaction, str(exc), ephemeral=True)
            return
        except (DatabaseTimeoutError, DatabaseError):
            await reply(interaction, "Database error.", ephemeral=True)
            return
        await log_action(
            self.bot, "economy", interaction.user.id, target_id=member.id, details={"action": "remove", "amount": amount}
        )
        await notify_wallet_adjustment(
            self.bot,
            member.id,
            amount=-amount,
            action="Staff removed funds",
            by_staff=interaction.user.display_name,
            guild=interaction.guild,
        )
        await reply(interaction, f"Removed ${amount:,} from {member.mention}'s wallet.", ephemeral=True)

    @economyadmin.command(name="freeze", description="Freeze a user's economy account")
    async def eco_freeze(self, interaction: discord.Interaction, member: discord.Member):
        if not is_staff(interaction.user):
            await reply(interaction, "Staff only.", ephemeral=True)
            return
        await defer(interaction, ephemeral=True)
        try:
            await set_balances(member.id, frozen=True)
        except (DatabaseTimeoutError, DatabaseError):
            await reply(interaction, "Database error.", ephemeral=True)
            return
        await log_action(
            self.bot, "economy", interaction.user.id, target_id=member.id, details={"action": "freeze"}
        )
        await notify_account_frozen(
            self.bot,
            member.id,
            by_staff=interaction.user.display_name,
            guild=interaction.guild,
        )
        await reply(interaction, f"Froze {member.mention}'s account.", ephemeral=True)

    @economyadmin.command(name="unfreeze", description="Unfreeze a user's economy account")
    async def eco_unfreeze(self, interaction: discord.Interaction, member: discord.Member):
        if not is_staff(interaction.user):
            await reply(interaction, "Staff only.", ephemeral=True)
            return
        await defer(interaction, ephemeral=True)
        try:
            await set_balances(member.id, frozen=False)
        except (DatabaseTimeoutError, DatabaseError):
            await reply(interaction, "Database error.", ephemeral=True)
            return
        await log_action(
            self.bot, "economy", interaction.user.id, target_id=member.id, details={"action": "unfreeze"}
        )
        await notify_account_unfrozen(
            self.bot,
            member.id,
            by_staff=interaction.user.display_name,
            guild=interaction.guild,
        )
        await reply(interaction, f"Unfroze {member.mention}'s account.", ephemeral=True)

    @app_commands.command(name="update", description="Post an official server or bot update.")
    @app_commands.describe(
        title="The title of the update",
        description="The full update details.",
        update_type="Select the update category.",
        version="Optional update version, e.g. v2.3.1.",
        ping="Ping the configured Updates role.",
    )
    @app_commands.choices(
        update_type=[
            app_commands.Choice(name="Server Update", value="Server Update"),
            app_commands.Choice(name="Bot Update", value="Bot Update"),
            app_commands.Choice(name="Hotfix", value="Hotfix"),
            app_commands.Choice(name="Announcement", value="Announcement"),
            app_commands.Choice(name="Maintenance", value="Maintenance"),
        ]
    )
    async def update(
        self,
        interaction: discord.Interaction,
        title: str,
        description: str,
        update_type: app_commands.Choice[str] | None = None,
        version: str | None = None,
        ping: bool = False,
    ):
        if not any(role.id == 1522402531484110888 for role in interaction.user.roles):
            await reply(interaction, "You do not have permission to use this command.", ephemeral=True)
            return

        await defer(interaction, ephemeral=True)

        config = load_config()
        channel_id = int(config.get("channels", {}).get("updates", 1250622030240546887))
        target_channel = self.bot.get_channel(channel_id) or interaction.guild.get_channel(channel_id)
        if not target_channel or not isinstance(target_channel, discord.TextChannel):
            await reply(
                interaction,
                "Unable to post the update because the configured updates channel was not found.",
                ephemeral=True,
            )
            return

        embed_title = "WCRP Update"
        if version:
            embed_title = f"{embed_title} • {version.strip()}"

        embed = discord.Embed(
            title=embed_title,
            description=f"## {title.strip()}\n{description.strip()}",
            color=config.get("info_panel", {}).get("color", 0x3498DB),
            timestamp=datetime.now(timezone.utc),
        )
        if interaction.guild and interaction.guild.icon:
            embed.set_thumbnail(url=interaction.guild.icon.url)

        category_value = update_type.value if update_type else "General Update"
        embed.add_field(name="Category", value=category_value, inline=True)
        embed.add_field(name="Posted By", value=interaction.user.mention, inline=True)
        embed.add_field(
            name="Date",
            value=f"<t:{int(datetime.now(timezone.utc).timestamp())}:F>",
            inline=False,
        )
        embed.set_footer(text="Wythe County Roleplay • Official Updates")

        updates_role_id = config.get("roles", {}).get("updates")
        content = None
        if ping and updates_role_id:
            content = f"<@&{int(updates_role_id)}>"

        try:
            await target_channel.send(content=content, embed=embed, allowed_mentions=discord.AllowedMentions(roles=True))
        except discord.Forbidden:
            await reply(interaction, "The bot does not have permission to send messages in the updates channel.", ephemeral=True)
            return
        except discord.HTTPException:
            await reply(interaction, "Failed to post the update. Please try again later.", ephemeral=True)
            return

        note = "Update posted."
        if ping and not updates_role_id:
            note += " Nobody was pinged, because `roles.updates` is not set in config.yaml."
        await reply(interaction, note, ephemeral=True)


async def setup(bot: commands.Bot):
    await bot.add_cog(Admin(bot))
