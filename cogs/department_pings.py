import discord
from discord.ext import commands

from utils.core import load_config
from utils.helpers import department_display_name, get_emoji
from utils.panels import is_panel_message, post_panel
from utils.permissions import is_staff


def _dept_roles(guild: discord.Guild, department: str) -> list[discord.Role]:
    dept_cfg = load_config().get("roles", {}).get("departments", {})
    role_ids = dept_cfg.get(department, [])
    if isinstance(role_ids, int):
        role_ids = [role_ids]
    roles = []
    for rid in role_ids:
        role = guild.get_role(rid)
        if role:
            roles.append(role)
    return roles


class DepartmentPingView(discord.ui.View):
    def __init__(self, events: dict):
        super().__init__(timeout=None)
        for event_id, event in events.items():
            self.add_item(DepartmentPingButton(event_id, event))


class DepartmentPingButton(discord.ui.Button):
    def __init__(self, event_id: str, event: dict):
        kwargs = {
            "label": event.get("label", event_id.replace("_", " ").title()),
            "style": discord.ButtonStyle.danger,
            "custom_id": f"dept_ping_{event_id}",
        }
        emoji = get_emoji(f"dept_{event_id}") or event.get("emoji")
        if emoji:
            kwargs["emoji"] = emoji
        super().__init__(**kwargs)
        self.event_id = event_id
        self.event = event

    async def callback(self, interaction: discord.Interaction):
        if not is_staff(interaction.user):
            await interaction.response.send_message("Staff only.", ephemeral=True)
            return

        departments = self.event.get("departments") or [self.event.get("department")]
        if not departments or not departments[0]:
            await interaction.response.send_message("Department not configured.", ephemeral=True)
            return

        roles = []
        for dept in departments:
            roles.extend(_dept_roles(interaction.guild, dept))
        if not roles:
            await interaction.response.send_message("Department roles not found.", ephemeral=True)
            return

        message = self.event.get("message", f"{self.event.get('label', self.event_id)}. Respond immediately.")
        channel_id = load_config().get("channels", {}).get("department_pings")
        channel = interaction.guild.get_channel(channel_id) if channel_id else interaction.channel
        if channel is None:
            channel = interaction.channel

        mentions = " ".join(r.mention for r in roles)
        embed = discord.Embed(
            title=self.event.get("label", "Department Alert"),
            description=message,
            color=0xE74C3C,
        )
        embed.set_footer(text=f"Triggered by {interaction.user.display_name}")

        try:
            await channel.send(content=mentions, embed=embed, allowed_mentions=discord.AllowedMentions(roles=True))
        except discord.HTTPException:
            await interaction.response.send_message(f"I can't send messages in {channel.mention}.", ephemeral=True)
            return
        await interaction.response.send_message(
            f"Department alert sent for {self.event.get('label')}.",
            ephemeral=True,
        )


class DepartmentPings(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def _ensure_posted(self):
        await self.bot.wait_until_ready()
        await self.post_panel()

    def _events(self) -> dict:
        return (load_config().get("department_pings") or {}).get("events") or {}

    # dept-ping-panel command removed — department pager panel is auto-posted on startup.

    async def setup_persistent_views(self):
        events = self._events()
        if events:
            self.bot.add_view(DepartmentPingView(events))

    async def post_panel(self):
        events = self._events()
        if not events:
            return
        embed = discord.Embed(
            title="Department Pager",
            description="Staff: click a button below to page the corresponding department.",
            color=0xE74C3C,
        )
        for event_id, event in events.items():
            depts = event.get("departments") or [event.get("department", "unknown")]
            dept_labels = ", ".join(department_display_name(dept) for dept in depts)
            embed.add_field(
                name=event.get("label", event_id),
                value=f"Pages: {dept_labels}",
                inline=True,
            )
        channel_id = load_config().get("channels", {}).get("department_pings")
        await post_panel(self.bot, channel_id, self._state_key(), embed, DepartmentPingView(events))

    def _state_key(self) -> str:
        return f"dept_ping_panel:{load_config().get('channels', {}).get('department_pings')}"

    @commands.Cog.listener()
    async def on_raw_message_delete(self, payload: discord.RawMessageDeleteEvent):
        if await is_panel_message(payload, self._state_key()):
            await self.post_panel()


async def setup(bot: commands.Bot):
    cog = DepartmentPings(bot)
    await bot.add_cog(cog)
    await cog.setup_persistent_views()
    bot.loop.create_task(cog._ensure_posted())
