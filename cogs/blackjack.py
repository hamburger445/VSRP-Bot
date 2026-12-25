import json
import random

import discord
from discord import app_commands
from discord.ext import commands

from utils.core import load_config, reply
from utils.database import get_db
from utils.economy import AccountFrozen, InsufficientFunds, modify_wallet
from utils.embeds import BRAND, DANGER, SUCCESS, WARNING, member_embed
from utils.helpers import log_action

SUITS = {"Spades": "♠", "Hearts": "♥", "Diamonds": "♦", "Clubs": "♣"}
RANKS = ["A", "2", "3", "4", "5", "6", "7", "8", "9", "10", "J", "Q", "K"]


def _shuffled_deck(used: list[str]) -> list[str]:
    deck = [f"{rank} of {suit}" for suit in SUITS for rank in RANKS]
    deck = [card for card in deck if card not in used]
    random.shuffle(deck)
    return deck


def _hand_value(cards: list[str]) -> int:
    value = 0
    aces = 0
    for card in cards:
        rank = card.split(" of ")[0]
        if rank in ("J", "Q", "K"):
            value += 10
        elif rank == "A":
            aces += 1
            value += 11
        else:
            value += int(rank)
    while value > 21 and aces:
        value -= 10
        aces -= 1
    return value


def _format_hand(cards: list[str], *, hide_first: bool = False) -> str:
    faces = [f"`{rank}{SUITS[suit]}`" for rank, suit in (card.split(" of ") for card in cards)]
    if hide_first:
        faces[0] = "`??`"
    return " ".join(faces)


async def _get_game(user_id: int) -> dict | None:
    db = await get_db()
    row = await db.execute_fetchone(
        "SELECT * FROM blackjack_games WHERE user_id = ? AND status = 'active'", (user_id,)
    )
    if row:
        row["player"] = json.loads(row["player_cards"])
        row["dealer"] = json.loads(row["dealer_cards"])
    return row


def _game_embed(member: discord.Member, game: dict, *, result: str | None = None, color: int = BRAND) -> discord.Embed:
    embed = member_embed(member, "Blackjack", result, color)
    player, dealer = game["player"], game["dealer"]
    embed.add_field(name=f"Your hand ({_hand_value(player)})", value=_format_hand(player), inline=False)
    if result:
        embed.add_field(name=f"Dealer ({_hand_value(dealer)})", value=_format_hand(dealer), inline=False)
    else:
        embed.add_field(name="Dealer", value=_format_hand(dealer, hide_first=True), inline=False)
    embed.add_field(name="Bet", value=f"${game['bet']:,}")
    return embed


def _game_view(game: dict) -> discord.ui.View:
    view = discord.ui.View(timeout=600)
    view.add_item(BlackjackButton("hit", game["user_id"]))
    view.add_item(BlackjackButton("stand", game["user_id"]))
    if len(game["player"]) == 2 and not game["doubled"]:
        view.add_item(BlackjackButton("double", game["user_id"]))
    return view


async def _save_player(game: dict) -> None:
    db = await get_db()
    await db.execute(
        "UPDATE blackjack_games SET player_cards = ?, bet = ?, doubled = ?, updated_at = NOW() WHERE user_id = ?",
        (json.dumps(game["player"]), game["bet"], game["doubled"], game["user_id"]),
    )


async def _finish(member: discord.Member, game: dict, *, natural: bool = False) -> tuple[discord.Embed, dict]:
    """Settle the hand. Returns the final message and what to write to the log."""
    player, bet = _hand_value(game["player"]), game["bet"]
    if not natural and player <= 21:
        deck = _shuffled_deck(game["player"] + game["dealer"])
        while _hand_value(game["dealer"]) < 17:
            game["dealer"].append(deck.pop())
    dealer = _hand_value(game["dealer"])

    if natural:
        outcome, payout, text, color = "blackjack", int(bet * 2.5), "**Blackjack!**", SUCCESS
    elif player > 21:
        outcome, payout, text, color = "bust", 0, "**Bust.**", DANGER
    elif dealer > 21 or player > dealer:
        outcome, payout, text, color = "win", bet * 2, "**You win!**", SUCCESS
    elif player == dealer:
        outcome, payout, text, color = "push", bet, "**Push.** Your bet was returned.", WARNING
    else:
        outcome, payout, text, color = "loss", 0, "**Dealer wins.**", DANGER

    db = await get_db()
    closed = await db.execute(
        "UPDATE blackjack_games SET status = ?, updated_at = NOW() WHERE user_id = ? AND status = 'active'",
        (outcome, game["user_id"]),
    )
    if payout and closed.rowcount:
        await modify_wallet(game["user_id"], payout, "blackjack", f"Blackjack {outcome}")
    if payout > bet:
        text += f" You made **${payout - bet:,}**."
    elif not payout:
        text += f" You lost **${bet:,}**."
    details = {"action": "blackjack", "outcome": outcome, "bet": bet, "payout": payout}
    return _game_embed(member, game, result=text, color=color), details


class BlackjackButton(
    discord.ui.DynamicItem[discord.ui.Button], template=r"bj_(?P<move>hit|stand|double)_(?P<user_id>\d+)"
):
    LABELS = {
        "hit": ("Hit", discord.ButtonStyle.primary),
        "stand": ("Stand", discord.ButtonStyle.secondary),
        "double": ("Double Down", discord.ButtonStyle.success),
    }

    def __init__(self, move: str, user_id: int):
        label, style = self.LABELS[move]
        super().__init__(discord.ui.Button(label=label, style=style, custom_id=f"bj_{move}_{user_id}"))
        self.move = move
        self.user_id = user_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(match["move"], int(match["user_id"]))

    async def callback(self, interaction: discord.Interaction) -> None:
        if interaction.user.id != self.user_id:
            await reply(interaction, "This is not your game.", ephemeral=True)
            return
        game = await _get_game(self.user_id)
        if not game:
            await reply(interaction, "This game is over. Start a new one with `/blackjack`.", ephemeral=True)
            return

        if self.move == "double":
            if len(game["player"]) != 2 or game["doubled"]:
                await reply(interaction, "You can only double down on your first move.", ephemeral=True)
                return
            try:
                await modify_wallet(self.user_id, -game["bet"], "blackjack_double", "Blackjack double down")
            except (InsufficientFunds, AccountFrozen) as exc:
                await reply(interaction, str(exc), ephemeral=True)
                return
            game["bet"] *= 2
            game["doubled"] = 1
        if self.move != "stand":
            game["player"].append(_shuffled_deck(game["player"] + game["dealer"]).pop())
            await _save_player(game)
        if self.move == "hit" and _hand_value(game["player"]) < 21:
            await interaction.response.edit_message(embed=_game_embed(interaction.user, game), view=_game_view(game))
            return
        embed, details = await _finish(interaction.user, game)
        await interaction.response.edit_message(embed=embed, view=None)
        await log_action(interaction.client, "economy", self.user_id, details=details)


class Blackjack(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="blackjack", description="Play a hand of blackjack")
    @app_commands.describe(bet="Bet amount")
    async def blackjack(self, interaction: discord.Interaction, bet: int):
        member = interaction.user
        existing = await _get_game(member.id)
        if existing:
            embed = _game_embed(member, existing)
            embed.description = "You still have a hand in play. Finish it first."
            await reply(interaction, embed=embed, view=_game_view(existing), ephemeral=True)
            return

        cfg = load_config().get("blackjack", {})
        low, high = cfg.get("min_bet", 10), cfg.get("max_bet", 10000)
        if not low <= bet <= high:
            await reply(interaction, f"Bet between ${low:,} and ${high:,}.", ephemeral=True)
            return
        try:
            await modify_wallet(member.id, -bet, "blackjack_bet", "Blackjack bet placed")
        except (InsufficientFunds, AccountFrozen) as exc:
            await reply(interaction, str(exc), ephemeral=True)
            return

        deck = _shuffled_deck([])
        player, dealer = [deck.pop(), deck.pop()], [deck.pop(), deck.pop()]
        db = await get_db()
        await db.execute(
            """
            INSERT INTO blackjack_games (user_id, bet, player_cards, dealer_cards, status)
            VALUES (?, ?, ?, ?, 'active')
            ON CONFLICT (user_id) DO UPDATE SET
                bet = excluded.bet, player_cards = excluded.player_cards,
                dealer_cards = excluded.dealer_cards, status = 'active',
                doubled = 0, updated_at = NOW()
            """,
            (member.id, bet, json.dumps(player), json.dumps(dealer)),
        )
        game = await _get_game(member.id)
        if _hand_value(player) == 21:
            embed, details = await _finish(member, game, natural=True)
            await reply(interaction, embed=embed, ephemeral=True)
            await log_action(self.bot, "economy", member.id, details=details)
            return
        await reply(interaction, embed=_game_embed(member, game), view=_game_view(game), ephemeral=True)


async def setup(bot: commands.Bot):
    bot.add_dynamic_items(BlackjackButton)
    await bot.add_cog(Blackjack(bot))
