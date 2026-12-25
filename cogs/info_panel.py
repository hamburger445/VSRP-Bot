import discord
from discord.ext import commands

from utils.core import load_config
from utils.embeds import DANGER, SERVER_NAME, build_embed
from utils.helpers import get_emoji
from utils.panels import is_panel_message, post_panel
from utils.verification import is_verified_user, verification_channel_id


class InfoSectionButton(discord.ui.Button):
    def __init__(self, section_id: str, section: dict, row: int | None = None):
        url = (section.get("url") or "").strip()
        if url:
            super().__init__(
                label=section.get("button_label", section_id.title()),
                style=discord.ButtonStyle.link,
                url=url,
                row=row,
            )
            self.section_id = section_id
            self.section = section
            return
        kwargs = {
            "label": section.get("button_label", section_id.title()),
            "style": discord.ButtonStyle.secondary,
            "custom_id": f"info_panel_{section_id}",
            "row": row,
        }
        emoji = get_emoji(f"info_{section_id}") or section.get("button_emoji")
        if emoji:
            kwargs["emoji"] = emoji
        super().__init__(**kwargs)
        self.section_id = section_id
        self.section = section

    async def callback(self, interaction: discord.Interaction):
        if self.section_id in {"departments", "applications"}:
            member = interaction.user
            if not isinstance(member, discord.Member) or not await is_verified_user(member):
                embed = build_embed(
                    "Verification Required",
                    (
                        "You must verify your Discord account before you can access department information or civilian applications.\n\n"
                        f"Please complete verification in <#{verification_channel_id()}>.\n\n"
                        "Once verified, you will automatically gain access to department information and applications."
                    ),
                    DANGER,
                    footer=SERVER_NAME,
                )
                await interaction.response.send_message(embed=embed, ephemeral=True)
                return

        embed = discord.Embed(
            title=self.section.get("title", self.section_id.title()),
            description=self.section.get("content", "No content configured."),
            color=load_config().get("info_panel", {}).get("color", 0x3498DB),
        )
        url = self.section.get("url")
        if url:
            embed.add_field(name="Link", value=url, inline=False)
        await interaction.response.send_message(embed=embed, ephemeral=True)


class InfoPanelView(discord.ui.View):
    def __init__(self, sections: dict):
        super().__init__(timeout=None)
        for idx, (section_id, section) in enumerate(sections.items()):
            row = 0 if idx < 4 else 1
            self.add_item(InfoSectionButton(section_id, section, row=row))


class InfoPanel(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def _ensure_posted(self):
        await self.bot.wait_until_ready()
        await self.post_info()
        await self.post_rules()

    def _panel_config(self) -> dict:
        return load_config().get("info_panel", {})

    # Panel posting commands removed — panels are auto-posted and sticky on startup.

    async def setup_persistent_views(self):
        sections = self._panel_config().get("sections", {})
        link_only = {k: v for k, v in sections.items() if not v.get("url")}
        if link_only:
            self.bot.add_view(InfoPanelView(link_only))

    def _info_key(self) -> str:
        return f"info_panel_message:{load_config().get('channels', {}).get('info_panel')}"

    def _rules_key(self) -> str:
        return f"rules_panel_message:{load_config().get('channels', {}).get('rules')}"

    async def post_info(self) -> None:
        cfg = self._panel_config()
        sections = cfg.get("sections") or {}
        if not sections:
            return
        embed = build_embed(
            cfg.get("title", "Server Information"),
            cfg.get("description", "Select a topic below."),
            footer=cfg.get("footer", "Thank you for being a member of our community."),
        )
        channel_id = load_config().get("channels", {}).get("info_panel")
        await post_panel(self.bot, channel_id, self._info_key(), embed, InfoPanelView(sections))

    async def post_rules(self) -> None:
        cfg = load_config().get("rules") or {}
        if not cfg:
            return
        embed = build_embed(
            cfg.get("title", "Server Rules"),
            cfg.get("content", "Rules not configured yet."),
            cfg.get("color", DANGER),
        )
        await post_panel(self.bot, load_config().get("channels", {}).get("rules"), self._rules_key(), embed)

    @commands.Cog.listener()
    async def on_raw_message_delete(self, payload: discord.RawMessageDeleteEvent):
        if await is_panel_message(payload, self._info_key()):
            await self.post_info()
        elif await is_panel_message(payload, self._rules_key()):
            await self.post_rules()


async def setup(bot: commands.Bot):
    cog = InfoPanel(bot)
    await bot.add_cog(cog)
    await cog.setup_persistent_views()
    # schedule auto-post of configured panels after bot is ready
    bot.loop.create_task(cog._ensure_posted())
