import logging

import discord
from discord import app_commands
from discord.ext import commands

from utils.core import defer, format_date, load_config, reply
from utils.database import DatabaseError, DatabaseTimeoutError, get_db
from utils.economy import get_account
from utils.embeds import BRAND, DANGER, SERVER_NAME, SUCCESS, build_embed
from utils.helpers import log_action, notify_license_restored, notify_registration_restored
from utils.users import (
    get_user_row,
    grant_insurance,
    grant_license,
    insurance_is_valid,
    license_is_valid,
    renew_vehicle_registration,
    set_license_suspended,
    set_registration_suspended,
    sync_member_roles,
)

log = logging.getLogger("wcrp_bot.shop")

DB_ERROR = "The database is not responding. Please try again in a moment."


class ShopError(Exception):
    """A purchase that can't go through. The text is shown to the buyer."""


def _shop_items() -> list[tuple[str, str, str, int]]:
    reg = load_config().get("registration", {})
    return [
        (
            "drivers_license",
            "Driver's License",
            f"Valid for {reg.get('license_months', 2)} month(s). Required to register vehicles.",
            reg.get("license_cost", 37),
        ),
        (
            "insurance",
            "Vehicle Insurance",
            f"Valid for {reg.get('insurance_months', 1)} month(s). Covers your registered vehicles.",
            reg.get("insurance_cost", 31),
        ),
        (
            "vehicle_renewal",
            "Vehicle Registration Renewal",
            f"Renews one vehicle for {reg.get('vehicle_month_days', 30)} days.",
            reg.get("vehicle_renew_cost", 32),
        ),
        (
            "license_buyback",
            "License Buy Back",
            "Restores a suspended driver's license.",
            reg.get("license_buyback_cost", 500),
        ),
        (
            "registration_buyback",
            "Registration Buy Back",
            "Restores suspended vehicle and trailer registrations.",
            reg.get("registration_buyback_cost", 500),
        ),
    ]


async def sync_registration_shop_items() -> None:
    db = await get_db()
    for item_key, name, description, price in _shop_items():
        await db.execute(
            """
            INSERT INTO shop_items (name, category, description, price, stock, active, item_key)
            VALUES (?, 'registration', ?, ?, -1, 1, ?)
            ON CONFLICT (item_key) DO UPDATE SET
                name = EXCLUDED.name, category = EXCLUDED.category,
                description = EXCLUDED.description, price = EXCLUDED.price, active = 1
            """,
            (name, description, price, item_key),
        )


async def _user_vehicles(user_id: int) -> list[dict]:
    db = await get_db()
    return await db.execute_fetchall("SELECT * FROM vehicles WHERE user_id = ? ORDER BY id", (user_id,))


def _availability(item_key: str, row: dict, vehicles: list[dict]) -> tuple[bool, str]:
    """Can this person use the item right now, and the status line shown under it."""
    license_suspended = bool(row.get("license_suspended"))
    if item_key == "drivers_license":
        if license_suspended:
            return False, "Your license is suspended. Use License Buy Back."
        if license_is_valid(row):
            return False, f"You have this until **{format_date(row['license_expires_at'])}**"
    elif item_key == "insurance" and insurance_is_valid(row):
        return True, f"Active until **{format_date(row['insurance_expires_at'])}**. Buying again extends it."
    elif item_key == "vehicle_renewal" and not vehicles:
        return False, "You have no registered vehicles. Use `/registervehicle` first."
    elif item_key == "license_buyback" and not license_suspended:
        return False, "Your license is not suspended"
    elif item_key == "registration_buyback" and not row.get("registration_suspended"):
        return False, "Your registration is not suspended"
    return True, ""


async def _shop_page(
    user_id: int, notice: str | None = None, *, failed: bool = False
) -> tuple[discord.Embed, discord.ui.View]:
    db = await get_db()
    account = await get_account(user_id)
    row = await get_user_row(db, user_id)
    vehicles = await _user_vehicles(user_id)
    items = await db.execute_fetchall(
        "SELECT * FROM shop_items WHERE active = 1 AND item_key IS NOT NULL ORDER BY id LIMIT 25"
    )

    color = BRAND if not notice else DANGER if failed else SUCCESS
    embed = build_embed("Shop", color=color, footer=SERVER_NAME)
    lines = [f"**Wallet:** ${account['wallet']:,}"]
    if account.get("frozen"):
        lines.append("Your account is frozen, so you can't buy anything right now.")
    if notice:
        lines.insert(0, f"{notice}\n")
    embed.description = "\n".join(lines)

    view = discord.ui.View(timeout=600)
    for item in items:
        usable, status = _availability(item["item_key"], row, vehicles)
        affordable = account["wallet"] >= item["price"]
        if usable and not affordable:
            status = "You can't afford this yet"
        elif item["stock"] == 0:
            status = "Out of stock"
        text = item["description"] or "No description"
        embed.add_field(
            name=f"{item['name']} · ${item['price']:,}",
            value=f"{text}\n{status}" if status else text,
            inline=False,
        )
        view.add_item(
            ShopBuyButton(
                item["item_key"],
                label=f"{item['name'][:60]} · ${item['price']:,}",
                disabled=not usable or not affordable or item["stock"] == 0 or bool(account.get("frozen")),
            )
        )
    if not items:
        embed.description += "\n\nThe shop has no items listed yet."
    return embed, view


async def _charge(user_id: int, item_key: str) -> dict:
    """Take the money and record the sale. Nothing is charged if this raises."""
    db = await get_db()
    async with db._pool.acquire() as conn:  # noqa: SLF001
        async with conn.transaction():
            item = await conn.fetchrow(
                "SELECT * FROM shop_items WHERE item_key = $1 AND active = 1 FOR UPDATE", item_key
            )
            if not item or item["stock"] == 0:
                raise ShopError("That item is not available.")
            account = await conn.fetchrow(
                "SELECT wallet, frozen FROM economy_accounts WHERE user_id = $1 FOR UPDATE", user_id
            )
            if account["frozen"]:
                raise ShopError("Your account is frozen.")
            balance = account["wallet"] - item["price"]
            if balance < 0:
                raise ShopError(f"You need ${item['price']:,} but only have ${account['wallet']:,}.")
            await conn.execute("UPDATE economy_accounts SET wallet = $1 WHERE user_id = $2", balance, user_id)
            await conn.execute(
                """
                INSERT INTO economy_transactions (user_id, tx_type, amount, balance_after, description)
                VALUES ($1, 'shop_purchase', $2, $3, $4)
                """,
                user_id,
                -item["price"],
                balance,
                f"Purchased {item['name']}",
            )
            if item["stock"] > 0:
                await conn.execute("UPDATE shop_items SET stock = stock - 1 WHERE item_key = $1", item_key)
    return dict(item)


async def _deliver(user_id: int, item_key: str, vehicle: dict | None) -> str:
    if item_key == "drivers_license":
        return f"Active until **{format_date(await grant_license(user_id))}**."
    if item_key == "insurance":
        return f"Active until **{format_date(await grant_insurance(user_id))}**."
    if item_key == "vehicle_renewal":
        expires = await renew_vehicle_registration(vehicle["id"], user_id)
        return f"**{vehicle['plate']}** is registered until **{format_date(expires)}**."
    if item_key == "license_buyback":
        await set_license_suspended(user_id, False)
        return f"Your license is active until **{format_date(await grant_license(user_id))}**."
    if item_key == "registration_buyback":
        await set_registration_suspended(user_id, False)
        return "Your suspended vehicles and trailers are active again."
    return ""


async def _purchase(interaction: discord.Interaction, item_key: str, *, vehicle_id: int | None = None) -> None:
    await defer(interaction)
    user_id = interaction.user.id
    item = None
    try:
        db = await get_db()
        row = await get_user_row(db, user_id)
        vehicles = await _user_vehicles(user_id)
        vehicle = next((v for v in vehicles if v["id"] == vehicle_id), None)
        usable, why = _availability(item_key, row, vehicles)
        if not usable:
            raise ShopError(why)
        if item_key == "vehicle_renewal" and vehicle is None:
            raise ShopError("That vehicle is not on your profile.")
        item = await _charge(user_id, item_key)
        result = await _deliver(user_id, item_key, vehicle)
        notice, failed = f"**Purchased {item['name']} for ${item['price']:,}.** {result}", False
    except ShopError as exc:
        notice, failed = str(exc), True
    except (DatabaseError, DatabaseTimeoutError):
        await interaction.followup.send(DB_ERROR, ephemeral=True)
        return

    embed, view = await _shop_page(user_id, notice, failed=failed)
    await interaction.edit_original_response(embed=embed, view=view)
    if failed:
        return

    # The buyer already has an answer, so the slower Discord calls come last.
    bot, guild = interaction.client, interaction.guild
    if guild:
        await sync_member_roles(bot, guild, user_id)
    if item_key == "license_buyback":
        await notify_license_restored(bot, user_id, reason="License restored through the shop.", guild=guild)
    elif item_key == "registration_buyback":
        await notify_registration_restored(bot, user_id, reason="Registration restored through the shop.", guild=guild)
    details = {"item": item["name"], "price": item["price"], "sku": item_key}
    if vehicle:
        details["plate"] = vehicle["plate"]
    await log_action(bot, "shop", user_id, details=details)


class ShopBuyButton(discord.ui.DynamicItem[discord.ui.Button], template=r"shop_item_(?P<key>\w+)"):
    """Works from its ID alone, so shop messages survive a bot restart."""

    def __init__(self, item_key: str, *, label: str = "Buy", disabled: bool = False):
        super().__init__(
            discord.ui.Button(
                label=label[:80],
                style=discord.ButtonStyle.success,
                custom_id=f"shop_item_{item_key}",
                disabled=disabled,
            )
        )
        self.item_key = item_key

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(match["key"])

    async def callback(self, interaction: discord.Interaction) -> None:
        if self.item_key != "vehicle_renewal":
            await _purchase(interaction, self.item_key)
            return
        vehicles = await _user_vehicles(interaction.user.id)
        if not vehicles:
            embed, view = await _shop_page(interaction.user.id, "You have no registered vehicles.", failed=True)
        else:
            embed = build_embed("Renew a vehicle", "Pick the vehicle you want to renew.", footer=SERVER_NAME)
            view = RenewVehicleView(vehicles)
        await interaction.response.edit_message(embed=embed, view=view)


class RenewVehicleView(discord.ui.View):
    def __init__(self, vehicles: list[dict]):
        super().__init__(timeout=600)
        self.pick.options = [
            discord.SelectOption(
                label=v["plate"][:100],
                value=str(v["id"]),
                description=f"{v['year']} {v['make']} {v['model']}, expires {format_date(v['expires_at'])}"[:100],
            )
            for v in vehicles[:25]
        ]

    @discord.ui.select(placeholder="Choose a vehicle...")
    async def pick(self, interaction: discord.Interaction, select: discord.ui.Select):
        await _purchase(interaction, "vehicle_renewal", vehicle_id=int(select.values[0]))

    @discord.ui.button(label="Back to shop", style=discord.ButtonStyle.secondary)
    async def back(self, interaction: discord.Interaction, button: discord.ui.Button):
        embed, view = await _shop_page(interaction.user.id)
        await interaction.response.edit_message(embed=embed, view=view)


class Shop(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="shop", description="Buy your license, insurance, and vehicle renewals")
    async def shop(self, interaction: discord.Interaction):
        try:
            embed, view = await _shop_page(interaction.user.id)
        except (DatabaseError, DatabaseTimeoutError):
            await reply(interaction, DB_ERROR, ephemeral=True)
            return
        await reply(interaction, embed=embed, view=view, ephemeral=True)


async def setup(bot: commands.Bot):
    try:
        await sync_registration_shop_items()
    except (DatabaseError, DatabaseTimeoutError):
        log.exception("Could not update shop items")
    bot.add_dynamic_items(ShopBuyButton)
    await bot.add_cog(Shop(bot))
