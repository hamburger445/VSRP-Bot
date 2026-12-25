"""Shared colours and embed builders."""

import discord

from utils.core import load_config

BRAND = 0x3498DB
SUCCESS = 0x2ECC71
DANGER = 0xE74C3C
WARNING = 0xF1C40F
SERVER_NAME = "Wythe County Roleplay"


def get_theme_color() -> int:
    return load_config().get("info_panel", {}).get("color", BRAND)


def build_embed(
    title: str,
    description: str | None = None,
    color: int | None = None,
    footer: str | None = None,
) -> discord.Embed:
    embed = discord.Embed(title=title, description=description, color=color or get_theme_color())
    if footer:
        embed.set_footer(text=footer)
    return embed


def build_error_embed(title: str, description: str, footer: str | None = None) -> discord.Embed:
    return build_embed(title=title, description=description, color=DANGER, footer=footer)


def build_success_embed(title: str, description: str, footer: str | None = None) -> discord.Embed:
    return build_embed(title=title, description=description, color=SUCCESS, footer=footer)


def member_embed(
    member: discord.Member,
    title: str,
    description: str | None = None,
    color: int | None = None,
) -> discord.Embed:
    """Embed about one member: their name and avatar on top, server name at the bottom."""
    embed = build_embed(title, description, color, footer=SERVER_NAME)
    embed.set_author(name=member.display_name, icon_url=member.display_avatar.url)
    return embed
