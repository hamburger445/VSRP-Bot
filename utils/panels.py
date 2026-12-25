"""Panels the bot keeps posted in a channel (tickets, verification, info, ...)."""

import logging

import discord

from utils.core import get_state, main_guild_id, set_state
from utils.database import DatabaseError, DatabaseTimeoutError

log = logging.getLogger("wcrp_bot.panels")


async def _existing_panel(
    bot: discord.Client, channel: discord.TextChannel, state_key: str, title: str | None
) -> discord.Message | None:
    saved = await get_state(state_key)
    if saved and saved.isdigit():
        try:
            return await channel.fetch_message(int(saved))
        except discord.HTTPException:
            pass
    async for message in channel.history(limit=50):
        if message.author.id == bot.user.id and message.embeds and message.embeds[0].title == title:
            return message
    return None


async def post_panel(
    bot: discord.Client,
    channel_id: int | None,
    state_key: str,
    embed: discord.Embed,
    view: discord.ui.View | None = None,
) -> None:
    """Update the panel already in the channel, or post it if it is gone."""
    guild = bot.get_guild(main_guild_id())
    channel = guild.get_channel(int(channel_id)) if guild and channel_id else None
    if not isinstance(channel, discord.TextChannel):
        log.warning("Panel %s skipped: channel %s not found", state_key, channel_id)
        return
    try:
        message = await _existing_panel(bot, channel, state_key, embed.title)
        if message:
            try:
                await message.edit(embed=embed, view=view)
            except discord.NotFound:
                message = None
        if message is None:
            message = await channel.send(embed=embed, view=view)
        await set_state(state_key, str(message.id))
    except (discord.HTTPException, DatabaseError, DatabaseTimeoutError):
        log.exception("Could not post panel %s", state_key)


async def is_panel_message(payload: discord.RawMessageDeleteEvent, state_key: str) -> bool:
    try:
        return await get_state(state_key) == str(payload.message_id)
    except (DatabaseError, DatabaseTimeoutError):
        return False
