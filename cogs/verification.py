import logging

import discord
from discord import app_commands
from discord.ext import commands

from utils.embeds import build_embed, build_error_embed, build_success_embed
from utils.core import defer, reply
from utils.panels import is_panel_message, post_panel
from utils.verification import (
    account_age_days,
    build_verification_embed,
    is_verified_user,
    mark_verified,
    pending_verify_role_id,
    verification_channel_id,
    verified_role_id,
)

log = logging.getLogger("wcrp_bot.verification")


async def _update_verified_roles(member: discord.Member) -> None:
    verified = member.guild.get_role(verified_role_id())
    pending = member.guild.get_role(pending_verify_role_id() or 0)
    try:
        if verified and verified not in member.roles:
            await member.add_roles(verified, reason="Verified")
        if pending and pending in member.roles:
            await member.remove_roles(pending, reason="Verified")
    except discord.HTTPException:
        log.warning("Could not update verification roles for %s", member.id)


async def _process_verification(interaction: discord.Interaction) -> None:
    channel_id = verification_channel_id()
    if channel_id and interaction.channel_id != channel_id:
        await reply(
            interaction,
            embed=build_error_embed(
                "Wrong Channel",
                "Please use `/verify` in the designated verification channel.",
                footer="WCRP Verification System",
            ),
            ephemeral=True,
        )
        return

    member = interaction.user
    if not isinstance(member, discord.Member):
        await reply(
            interaction,
            embed=build_error_embed(
                "Verification Failed",
                "This command must be used in a server member context.",
                footer="WCRP Verification System",
            ),
            ephemeral=True,
        )
        return

    if await is_verified_user(member):
        await reply(
            interaction,
            embed=build_embed(
                title="Already Verified",
                description="You are already verified and may continue to applications.",
                footer="WCRP Verification System",
            ),
            ephemeral=True,
        )
        return

    age = account_age_days(member)
    if age < 14:
        await reply(
            interaction,
            embed=build_error_embed(
                "Account Too New",
                "Your account must be at least 14 days old to verify. Please try again later.",
                footer="WCRP Verification System",
            ),
            ephemeral=True,
        )
        return

    await defer(interaction, ephemeral=True)
    try:
        dm_embed = build_embed(
            title="Verification in Progress",
            description=(
                "Thank you for beginning verification. You are being marked as verified for department access and applications.\n\n"
                "If your DMs are closed, please enable them temporarily and try again."
            ),
            footer="WCRP Verification System",
        )
        await member.send(embed=dm_embed)
    except discord.Forbidden:
        await reply(
            interaction,
            embed=build_error_embed(
                "DMs Disabled",
                "Please enable direct messages from server members temporarily so verification can continue.",
                footer="WCRP Verification System",
            ),
            ephemeral=True,
        )
        return

    await mark_verified(member.id)
    await _update_verified_roles(member)

    success_embed = build_success_embed(
        title="Verified Successfully",
        description=(
            "Your account has been verified. You can now access department information and civilian applications."
        ),
        footer="WCRP Verification System",
    )
    try:
        await member.send(embed=success_embed)
    except discord.HTTPException:
        pass

    await reply(
        interaction,
        embed=build_embed(
            title="Verified",
            description="Verification complete.",
            footer="WCRP Verification System",
        ),
        ephemeral=True,
    )


class VerifyView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Verify", style=discord.ButtonStyle.success, custom_id="verify_start")
    async def verify(self, interaction: discord.Interaction, button: discord.ui.Button):
        await _process_verification(interaction)


class Verification(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="verify", description="Verify your account to access departments and applications.")
    async def verify(self, interaction: discord.Interaction):
        await _process_verification(interaction)

    def _state_key(self) -> str:
        return f"verification_panel:{verification_channel_id()}"

    async def setup_persistent_views(self):
        self.bot.add_view(VerifyView())

    async def post_panel(self):
        await post_panel(
            self.bot, verification_channel_id(), self._state_key(), build_verification_embed(), VerifyView()
        )

    async def _ensure_posted(self):
        await self.bot.wait_until_ready()
        await self.post_panel()

    @commands.Cog.listener()
    async def on_raw_message_delete(self, payload: discord.RawMessageDeleteEvent):
        if await is_panel_message(payload, self._state_key()):
            await self.post_panel()


async def setup(bot: commands.Bot):
    cog = Verification(bot)
    await bot.add_cog(cog)
    await cog.setup_persistent_views()
    bot.loop.create_task(cog._ensure_posted())
