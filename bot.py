import asyncio
import logging
import signal
import sys
import time

import discord
from discord import app_commands
from discord.ext import commands

from utils.core import (
    all_guild_ids,
    all_guild_objects,
    format_sync_summary,
    get_token,
    load_config,
    materialize_config_from_example,
    main_guild_objects,
    pd_guild_objects,
    reply,
    restrict_cog_guilds,
    shift_guild_objects,
    sync_app_commands,
)
from utils.database import close_db, get_db

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)],
)
log = logging.getLogger("wcrp_bot")

COGS = [
    "cogs.erlc_status",
    "cogs.sessions",
    "cogs.profiles",
    "cogs.leo",
    "cogs.admin",
    "cogs.economy",
    "cogs.blackjack",
    "cogs.shop",
    "cogs.owner_panel",
    "cogs.reaction_roles",
    "cogs.tickets",
    "cogs.info_panel",
    "cogs.department_pings",
    "cogs.verification",
    "cogs.applications",
    "cogs.moderation",
    "cogs.help",
    "cogs.autorole",
    "cogs.misc",
    "cogs.shifts",
    "cogs.pd_setup",
    "cogs.setup",
]

MAIN_ONLY_MODULES = frozenset({
    "cogs.erlc_status",
    "cogs.sessions",
    "cogs.profiles",
    "cogs.leo",
    "cogs.admin",
    "cogs.economy",
    "cogs.blackjack",
    "cogs.shop",
    "cogs.owner_panel",
    "cogs.reaction_roles",
    "cogs.tickets",
    "cogs.info_panel",
    "cogs.department_pings",
    "cogs.verification",
    "cogs.applications",
    "cogs.autorole",
})

SHIFT_ONLY_MODULES = frozenset({"cogs.shifts"})
PD_ONLY_MODULES = frozenset({"cogs.pd_setup"})

ALL_GUILD_MODULES = frozenset({
    "cogs.moderation",
    "cogs.help",
    "cogs.misc",
    "cogs.setup",
})

ACTIVITY_TYPES = {
    "playing": discord.ActivityType.playing,
    "watching": discord.ActivityType.watching,
    "listening": discord.ActivityType.listening,
    "competing": discord.ActivityType.competing,
}


class WCRPBot(commands.Bot):
    def __init__(self):
        intents = discord.Intents.default()
        intents.message_content = True
        intents.members = True
        intents.reactions = True
        self.config = load_config()
        prefix = self.config.get("bot", {}).get("prefix", "-")
        super().__init__(command_prefix=prefix, intents=intents)

    async def setup_hook(self):
        from utils.health import start_health_server

        await start_health_server()
        await get_db()

        @self.tree.error
        async def on_tree_error(interaction: discord.Interaction, error: app_commands.AppCommandError):
            if isinstance(error, app_commands.CommandNotFound):
                msg = (
                    "That command is outdated or unavailable. "
                    "Try `/leo-panel`, `/citation`, `/pager send`, or `/profile`."
                )
                try:
                    if interaction.response.is_done():
                        await interaction.followup.send(msg, ephemeral=True)
                    else:
                        await interaction.response.send_message(msg, ephemeral=True)
                except discord.HTTPException:
                    pass
                return
            original = getattr(error, "original", None)
            if isinstance(original, discord.NotFound):
                log.warning("Slash command expired before reply (Discord 10062)")
                return
            if isinstance(original, discord.HTTPException) and original.status == 429:
                log.error("Discord is rate limiting this server's IP. A command could not be answered.")
                return
            log.error("Slash command error", exc_info=error)
            try:
                await reply(interaction, "Something went wrong with that command. Please try again.", ephemeral=True)
            except discord.HTTPException:
                pass

        failed_cogs: list[str] = []
        for cog in COGS:
            try:
                await self.load_extension(cog)
                log.info("Loaded cog: %s", cog)
            except Exception:
                failed_cogs.append(cog)
                log.exception("Failed to load cog: %s", cog)

        if failed_cogs:
            log.error("Cogs that failed to load: %s", ", ".join(failed_cogs))

        for cog in self.cogs.values():
            mod = cog.__module__
            if mod in MAIN_ONLY_MODULES:
                restrict_cog_guilds(self, cog, main_guild_objects())
            elif mod in SHIFT_ONLY_MODULES:
                restrict_cog_guilds(self, cog, shift_guild_objects())
            elif mod in PD_ONLY_MODULES:
                restrict_cog_guilds(self, cog, pd_guild_objects())
            elif mod in ALL_GUILD_MODULES:
                restrict_cog_guilds(self, cog, all_guild_objects())

        registered = []
        for gid in all_guild_ids():
            g = discord.Object(id=gid)
            registered.extend(f"{cmd.name}@{gid}" for cmd in self.tree.get_commands(guild=g))
        log.info("Guild-scoped slash commands: %s", ", ".join(sorted(set(registered))) or "(none)")

        results = await self._sync_commands(all_guild_ids())
        if results is not None:
            log.info("Startup slash sync: %s", format_sync_summary(results).replace("**", ""))
        self._resynced_commands = True

    async def on_interaction(self, interaction: discord.Interaction) -> None:
        """Answer buttons and forms that nothing else answered (expired or crashed).

        Discord gives up after 3 seconds and shows "This interaction failed".
        """
        if interaction.type not in (discord.InteractionType.component, discord.InteractionType.modal_submit):
            return
        await asyncio.sleep(2.2)
        if interaction.response.is_done():
            return
        try:
            await interaction.response.send_message(
                "That menu has expired. Please run the command again.", ephemeral=True
            )
        except (discord.HTTPException, discord.InteractionResponded):
            pass

    async def on_command_error(self, ctx: commands.Context, error: commands.CommandError) -> None:
        if isinstance(error, (commands.CommandNotFound, commands.CheckFailure)):
            return
        if isinstance(error, (commands.MissingRequiredArgument, commands.BadArgument)):
            usage = f"`{ctx.prefix}{ctx.command.qualified_name} {ctx.command.signature}`"
            text = f"{error}\nUsage: {usage}"
        else:
            log.error("Prefix command error", exc_info=error)
            text = "Something went wrong with that command. Please try again."
        try:
            await ctx.send(text, allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            pass

    async def _sync_commands(self, guild_ids: list[int]) -> dict[int, list[str]] | None:
        try:
            return await sync_app_commands(self.tree, guild_ids)
        except Exception:
            log.exception("Slash command sync failed")
            return None

    async def on_ready(self):
        if not getattr(self, "_resynced_commands", False):
            self._resynced_commands = True
            await self._sync_commands(all_guild_ids())

        bot_cfg = self.config.get("bot", {})
        activity_name = bot_cfg.get("activity_name", "WCRP Sessions")
        activity_type = ACTIVITY_TYPES.get(
            bot_cfg.get("activity_type", "watching"), discord.ActivityType.watching
        )
        await self.change_presence(
            activity=discord.Activity(type=activity_type, name=activity_name)
        )

        log.info("Logged in as %s (%s)", self.user, self.user.id)

        if not getattr(self, "_perms_preload_started", False):
            self._perms_preload_started = True
            self.loop.create_task(self._preload_permissions())

        if not getattr(self, "_expiry_task_started", False):
            self._expiry_task_started = True
            self.loop.create_task(self._expiry_loop())

        if not getattr(self, "_shift_ban_infra_started", False):
            self._shift_ban_infra_started = True
            self.loop.create_task(self._provision_shift_ban_infrastructure())

        if not getattr(self, "_deploy_watch_started", False):
            self._deploy_watch_started = True
            self.loop.create_task(self._deploy_watch())

    async def _preload_permissions(self) -> None:
        from utils.permissions import load_guild_permissions

        await self.wait_until_ready()
        for gid in all_guild_ids():
            try:
                await load_guild_permissions(gid)
            except Exception:
                log.exception("Failed to preload permissions for guild %s", gid)
            await asyncio.sleep(0.25)

    async def _provision_shift_ban_infrastructure(self) -> None:
        from utils.soft_ban import provision_shift_ban_infrastructure

        await self.wait_until_ready()
        try:
            await provision_shift_ban_infrastructure(self)
        except Exception:
            log.exception("Shift soft-ban infrastructure provisioning failed")

    async def _expiry_loop(self):
        from utils.users import process_expirations

        await self.wait_until_ready()
        while not self.is_closed():
            try:
                await process_expirations(self)
            except Exception:
                log.exception("Expiration check failed")
            await asyncio.sleep(3600)

    async def _deploy_watch(self) -> None:
        from utils.deploy_watch import deploy_watch_loop

        await self.wait_until_ready()
        await deploy_watch_loop()

    async def close(self):
        await close_db()
        await super().close()


async def main():
    materialize_config_from_example()
    bot = WCRPBot()
    try:
        # Hosts stop the bot with SIGTERM. Close properly so pending data is saved.
        asyncio.get_running_loop().add_signal_handler(
            signal.SIGTERM, lambda: asyncio.ensure_future(bot.close())
        )
    except NotImplementedError:
        pass  # Windows
    async with bot:
        await bot.start(get_token())


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        log.info("Bot stopped.")
    except ValueError as exc:
        log.error("%s", exc)
        sys.exit(1)
    except discord.HTTPException as exc:
        if exc.status != 429:
            raise
        # Restarting right away would keep the block going.
        log.error("Discord is blocking this server's IP for too many requests. Waiting 15 minutes.")
        time.sleep(15 * 60)
        sys.exit(1)
    except discord.LoginFailure:
        log.error(
            "Discord rejected the bot token (401 Unauthorized). "
            "Reset your token in the Developer Portal and update DISCORD_TOKEN."
        )
        sys.exit(1)
