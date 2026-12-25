import discord
from discord import app_commands
from discord.ext import commands

from cogs.leo_forms_ui import (
    CitationOptionsView,
    ServeWarrantView,
    WarrantOptionsView,
    citation_step_embed,
    warrant_step_embed,
)
from utils.core import defer, format_datetime, load_config, reply
from utils.database import DatabaseError, DatabaseTimeoutError, get_db
from utils.embeds import BRAND, DANGER, SERVER_NAME, SUCCESS, build_embed, member_embed
from utils.helpers import department_display_name, log_action, notify_warrant_cleared
from utils.leo_case import format_case_number
from utils.leo_forms import warrant_status_emoji
from utils.form_store import get_review, set_review_status
from utils.leo_pdf import pdf_file
from utils.leo_submit import submit_citation, submit_serve_warrant, submit_warrant
from utils.permissions import is_leo, is_staff


def _dept_roles(guild: discord.Guild, department: str) -> list[discord.Role]:
    dept_cfg = load_config().get("roles", {}).get("departments", {})
    val = dept_cfg.get(department)
    role_ids = [val] if isinstance(val, int) else (val or [])
    return [r for rid in role_ids if (r := guild.get_role(rid))]


PAGER_DEPARTMENTS = ("fire1", "fire2", "fire3", "police1", "police2", "ems", "dot", "dispatch")


async def _leo_only(interaction: discord.Interaction) -> bool:
    if is_leo(interaction.user):
        return True
    await reply(interaction, "Law enforcement or staff only.", ephemeral=True)
    return False


class MemberPickView(discord.ui.View):
    """Asks which member, then runs the chosen action on them."""

    def __init__(self, action):
        super().__init__(timeout=300)
        self.action = action

    @discord.ui.select(cls=discord.ui.UserSelect, placeholder="Choose a member...")
    async def pick(self, interaction: discord.Interaction, select: discord.ui.UserSelect):
        member = select.values[0]
        if not isinstance(member, discord.Member):
            await reply(interaction, "That person is not in this server.", ephemeral=True)
            return
        await self.action(interaction, member)


class PagerModal(discord.ui.Modal, title="Page Department"):
    message = discord.ui.TextInput(label="Message", style=discord.TextStyle.paragraph, max_length=1000)

    def __init__(self, cog: "LawEnforcement", department: str):
        super().__init__()
        self.cog = cog
        self.department = department

    async def on_submit(self, interaction: discord.Interaction):
        await self.cog._send_page(interaction, self.department, self.message.value)


class PagerView(discord.ui.View):
    def __init__(self, cog: "LawEnforcement"):
        super().__init__(timeout=300)
        self.cog = cog
        self.pick.options = [
            discord.SelectOption(label=department_display_name(key)[:100], value=key) for key in PAGER_DEPARTMENTS
        ]

    @discord.ui.select(placeholder="Choose a department...")
    async def pick(self, interaction: discord.Interaction, select: discord.ui.Select):
        await interaction.response.send_modal(PagerModal(self.cog, select.values[0]))


class LeoPanelView(discord.ui.View):
    def __init__(self, cog: "LawEnforcement"):
        super().__init__(timeout=900)
        self.cog = cog

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return await _leo_only(interaction)

    async def _ask_member(self, interaction: discord.Interaction, text: str, action) -> None:
        await reply(interaction, text, view=MemberPickView(action), ephemeral=True)

    @discord.ui.button(label="Issue Citation", style=discord.ButtonStyle.primary, row=0)
    async def cite_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._ask_member(interaction, "Who are you citing?", self.cog._open_citation)

    @discord.ui.button(label="Issue Warrant", style=discord.ButtonStyle.danger, row=0)
    async def warrant_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._ask_member(interaction, "Who is the warrant for?", self.cog._open_warrant)

    @discord.ui.button(label="Serve Warrant", style=discord.ButtonStyle.success, row=0)
    async def serve_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._ask_member(interaction, "Whose warrant was served?", self.cog._open_serve)

    @discord.ui.button(label="Check Warrants", style=discord.ButtonStyle.secondary, row=1)
    async def check_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._ask_member(interaction, "Whose warrants do you want to see?", self.cog._show_warrants)

    @discord.ui.button(label="Page Department", style=discord.ButtonStyle.secondary, row=1)
    async def page_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await reply(interaction, "Which department?", view=PagerView(self.cog), ephemeral=True)


class LawEnforcement(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @commands.Cog.listener()
    async def on_interaction(self, interaction: discord.Interaction):
        if interaction.type != discord.InteractionType.component:
            return
        cid = ""
        if interaction.data:
            cid = str(interaction.data.get("custom_id") or "")
        if not (cid.startswith("wcrpdoc:") or cid.startswith("vsrpdoc:")):
            return
        parts = cid.split(":")
        if len(parts) != 3:
            return
        _, action, raw_id = parts
        if not is_leo(interaction.user) and not is_staff(interaction.user):
            await interaction.response.send_message("Only law enforcement or staff can review documents.", ephemeral=True)
            return
        try:
            review_id = int(raw_id)
        except ValueError:
            return
        row = await get_review(review_id)
        if not row:
            await interaction.response.send_message("That submission was not found.", ephemeral=True)
            return
        if row.get("status") != "pending":
            await interaction.response.send_message(f"Already {row.get('status')}.", ephemeral=True)
            return
        status = "approved" if action == "approve" else "rejected"
        updated = await set_review_status(review_id, status, interaction.user.id)
        if not updated or updated.get("status") != status:
            await interaction.response.send_message("Could not update this review.", ephemeral=True)
            return
        message = interaction.message
        embed = message.embeds[0].copy() if message and message.embeds else discord.Embed(title="Document")
        embed.color = SUCCESS if status == "approved" else DANGER
        embed.add_field(name="Review", value=f"**{status.title()}** by {interaction.user.mention}", inline=False)
        await interaction.response.edit_message(embed=embed, view=None)

    async def _finish_form(self, interaction: discord.Interaction, title: str, text: str) -> None:
        """Swap the form for a result so it can't be submitted twice."""
        try:
            await interaction.edit_original_response(
                content=None, embed=build_embed(title, text, SUCCESS), view=None
            )
        except discord.HTTPException:
            await interaction.followup.send(text, ephemeral=True)

    async def _finalize_citation(
        self,
        interaction: discord.Interaction,
        member: discord.Member,
        form_data: dict,
        fine: int,
    ) -> None:
        if not interaction.response.is_done():
            await defer(interaction, ephemeral=True)
        try:
            result = await submit_citation(
                self.bot,
                guild=interaction.guild,
                officer=interaction.user,
                subject=member,
                form_data=form_data,
                fine=fine,
            )
        except (DatabaseTimeoutError, DatabaseError):
            await reply(interaction, "Database error. Please try again.", ephemeral=True)
            return
        await self._finish_form(
            interaction,
            "Citation Issued",
            f"Case **#{result['case_number']}** (ticket #{result['ticket_id']}) is on {member.mention}'s record.\n"
            f"**Fine:** ${fine:,}",
        )
        await interaction.followup.send(file=pdf_file(result["pdf"], result["filename"]), ephemeral=True)

    async def _finalize_warrant(
        self,
        interaction: discord.Interaction,
        member: discord.Member,
        form_data: dict,
    ) -> None:
        if not interaction.response.is_done():
            await defer(interaction, ephemeral=True)
        try:
            result = await submit_warrant(
                self.bot,
                guild=interaction.guild,
                officer=interaction.user,
                subject=member,
                form_data=form_data,
            )
        except (DatabaseTimeoutError, DatabaseError):
            await reply(interaction, "Database error. Please try again.", ephemeral=True)
            return
        await self._finish_form(
            interaction,
            "Warrant Issued",
            f"Case **#{result['case_number']}** is active for {member.mention} and was posted for review.",
        )
        await interaction.followup.send(file=pdf_file(result["pdf"], result["filename"]), ephemeral=True)

    async def _finalize_serve_warrant(
        self,
        interaction: discord.Interaction,
        warrant_id: int,
        serve_data: dict,
    ) -> None:
        await defer(interaction, ephemeral=True)
        try:
            result = await submit_serve_warrant(
                self.bot,
                guild=interaction.guild,
                officer=interaction.user,
                warrant_id=warrant_id,
                serve_data=serve_data,
            )
        except ValueError as exc:
            await reply(interaction, str(exc), ephemeral=True)
            return
        except (DatabaseTimeoutError, DatabaseError):
            await reply(interaction, "Database error. Please try again.", ephemeral=True)
            return
        await self._finish_form(
            interaction,
            "Warrant Served",
            f"Case **#{result['case_number']}** is marked served. The record stays on file.",
        )
        await interaction.followup.send(file=pdf_file(result["pdf"], result["filename"]), ephemeral=True)

    async def _open_citation(self, interaction: discord.Interaction, member: discord.Member) -> None:
        if not await _leo_only(interaction):
            return
        await reply(
            interaction,
            embed=citation_step_embed(member, 1, "Choose the options below, then press **Continue**."),
            view=CitationOptionsView(self, member, interaction.user),
            ephemeral=True,
        )

    async def _open_warrant(self, interaction: discord.Interaction, member: discord.Member) -> None:
        if not await _leo_only(interaction):
            return
        await reply(
            interaction,
            embed=warrant_step_embed(member, 1, "Choose the options below, then press **Continue**."),
            view=WarrantOptionsView(self, member),
            ephemeral=True,
        )

    async def _open_serve(self, interaction: discord.Interaction, member: discord.Member) -> None:
        if not await _leo_only(interaction):
            return
        try:
            db = await get_db()
            rows = await db.execute_fetchall(
                "SELECT id, reason, case_number FROM warrants WHERE user_id = ? AND active = 1 ORDER BY id DESC",
                (member.id,),
            )
        except (DatabaseTimeoutError, DatabaseError):
            await reply(interaction, "Database error. Please try again.", ephemeral=True)
            return
        if not rows:
            await reply(interaction, f"No active warrants for {member.mention}.", ephemeral=True)
            return
        await reply(
            interaction,
            f"Which of {member.mention}'s warrants was served?",
            view=ServeWarrantView(self, rows),
            ephemeral=True,
        )

    @app_commands.command(name="citation", description="Issue a citation (Virginia Uniform Summons)")
    @app_commands.describe(member="Member being cited")
    async def citation(self, interaction: discord.Interaction, member: discord.Member):
        await self._open_citation(interaction, member)

    @app_commands.command(name="warrant", description="Issue a warrant (Virginia form)")
    @app_commands.describe(member="Subject of the warrant")
    async def warrant(self, interaction: discord.Interaction, member: discord.Member):
        await self._open_warrant(interaction, member)

    @app_commands.command(name="serve-warrant", description="Mark an active warrant as served")
    @app_commands.describe(member="Member whose warrant was served")
    async def serve_warrant(self, interaction: discord.Interaction, member: discord.Member):
        await self._open_serve(interaction, member)

    async def _remove_warrant(self, interaction: discord.Interaction, warrant_id: int) -> None:
        if not is_leo(interaction.user):
            await reply(interaction, "Law enforcement or staff only.", ephemeral=True)
            return
        await defer(interaction, ephemeral=True)
        try:
            db = await get_db()
            warrant = await db.execute_fetchone(
                "SELECT user_id, reason FROM warrants WHERE id = ? AND active = 1",
                (warrant_id,),
            )
            if not warrant:
                await reply(interaction, "Active warrant not found.", ephemeral=True)
                return
            result = await db.execute(
                "UPDATE warrants SET active = 0, status = 'cleared', cleared_at = NOW() WHERE id = ? AND active = 1",
                (warrant_id,),
            )
            await db.commit()
        except (DatabaseTimeoutError, DatabaseError):
            await reply(interaction, "Database error. Please try again.", ephemeral=True)
            return
        if result.rowcount == 0:
            await reply(interaction, "Active warrant not found.", ephemeral=True)
            return
        await notify_warrant_cleared(
            self.bot,
            warrant["user_id"],
            warrant_id=warrant_id,
            reason=warrant["reason"],
            cleared_by=interaction.user.display_name,
            guild=interaction.guild,
        )
        await log_action(self.bot, "warrant_removal", interaction.user.id, details={"warrant_id": warrant_id})
        await reply(
            interaction,
            f"{warrant_status_emoji(0, 'cleared')} Warrant #{warrant_id} cleared (record kept).",
            ephemeral=True,
        )

    @app_commands.command(name="removewarrant", description="Clear an active warrant by ID (administrative)")
    @app_commands.describe(warrant_id="Warrant ID")
    async def remove_warrant(self, interaction: discord.Interaction, warrant_id: int):
        await self._remove_warrant(interaction, warrant_id)

    @app_commands.command(name="warrant-check", description="Check warrants for a member")
    @app_commands.describe(member="Member to check")
    async def warrant_check(self, interaction: discord.Interaction, member: discord.Member):
        await self._show_warrants(interaction, member)

    async def _show_warrants(self, interaction: discord.Interaction, member: discord.Member) -> None:
        if not await _leo_only(interaction):
            return
        try:
            db = await get_db()
            rows = await db.execute_fetchall(
                """
                SELECT id, reason, status, active, case_number, created_at
                FROM warrants WHERE user_id = ? ORDER BY id DESC LIMIT 15
                """,
                (member.id,),
            )
        except (DatabaseTimeoutError, DatabaseError):
            await reply(interaction, "Database error. Please try again.", ephemeral=True)
            return
        if not rows:
            await reply(interaction, f"{member.display_name} has no warrants on record.", ephemeral=True)
            return
        embed = member_embed(member, "Warrants", color=DANGER if any(r["active"] for r in rows) else SUCCESS)
        for row in rows:
            emoji = warrant_status_emoji(int(row["active"] or 0), row.get("status"))
            case = format_case_number(row.get("case_number") or row["id"])
            st = (row.get("status") or "unknown").title()
            embed.add_field(
                name=f"{emoji} Case #{case} · {st}",
                value=f"{row['reason'][:300]}\nIssued: {format_datetime(row['created_at'])}\nWarrant ID: {row['id']}",
                inline=False,
            )
        await reply(interaction, embed=embed, ephemeral=True)

    pager = app_commands.Group(name="pager", description="Department pager commands")

    @pager.command(name="send", description="Send a pager alert to a department")
    @app_commands.describe(department="Department to page", message="Alert message")
    @app_commands.choices(
        department=[
            app_commands.Choice(name="Wytheville Fire & Rescue", value="fire1"),
            app_commands.Choice(name="Rural Retreat Volunteer Fire Department", value="fire2"),
            app_commands.Choice(
                name="Max Meadows Volunteer Fire Department",
                value="fire3",
            ),
            app_commands.Choice(name="Wythe County Sheriffs Office", value="police1"),
            app_commands.Choice(name="Wytheville Police Department", value="police2"),
            app_commands.Choice(name="EMS", value="ems"),
            app_commands.Choice(name="DOT", value="dot"),
            app_commands.Choice(name="Dispatch", value="dispatch"),
        ]
    )
    async def pager_send(
        self,
        interaction: discord.Interaction,
        department: app_commands.Choice[str],
        message: str,
    ):
        await self._send_page(interaction, department.value, message)

    async def _send_page(self, interaction: discord.Interaction, department: str, message: str) -> None:
        if not await _leo_only(interaction):
            return
        await defer(interaction, ephemeral=True)
        dept_name = department_display_name(department)
        roles = _dept_roles(interaction.guild, department)
        if not roles:
            await reply(interaction, f"No role is set up for **{dept_name}**.", ephemeral=True)
            return
        channel_id = load_config().get("channels", {}).get("department_pings") or interaction.channel_id
        channel = interaction.guild.get_channel(channel_id) or interaction.channel
        embed = build_embed(f"Pager: {dept_name}", message, DANGER)
        embed.set_footer(text=f"Paged by {interaction.user.display_name}")
        try:
            await channel.send(
                content=" ".join(r.mention for r in roles),
                embed=embed,
                allowed_mentions=discord.AllowedMentions(roles=True),
            )
        except discord.HTTPException:
            await reply(interaction, f"I can't send messages in {channel.mention}.", ephemeral=True)
            return
        await reply(interaction, f"Paged **{dept_name}** in {channel.mention}.", ephemeral=True)

    @app_commands.command(name="leo-panel", description="Open the law enforcement action panel")
    async def leo_panel(self, interaction: discord.Interaction):
        if not is_leo(interaction.user):
            await reply(interaction, "Law enforcement or staff only.", ephemeral=True)
            return
        embed = build_embed(
            "Law Enforcement Panel",
            "**Issue Citation**: goes on the member's record right away\n"
            "**Issue Warrant**: posts a PDF for review\n"
            "**Serve Warrant**: closes an active warrant\n"
            "**Check Warrants**: a member's full warrant history\n"
            "**Page Department**: ping fire, police, EMS, DOT, or dispatch\n\n"
            "🔴 Active · 🟢 Served or paid · ⚪ Cleared",
            BRAND,
            footer=SERVER_NAME,
        )
        view = LeoPanelView(self)
        await reply(interaction, embed=embed, view=view, ephemeral=True)


async def setup(bot: commands.Bot):
    await bot.add_cog(LawEnforcement(bot))
