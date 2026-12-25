"""Discord forms for citations and warrants.

Discord won't open one popup from another, so each form is a single message that
moves through its steps: dropdowns, popup, button, popup.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

import discord

from utils.core import format_datetime
from utils.embeds import BRAND, DANGER, build_embed
from utils.helpers import officer_agency_name
from utils.leo_forms import (
    CHARGE_CLASSES,
    CITATION_AGENCIES,
    COURT_TYPES,
    JURISDICTIONS,
    WARRANT_TYPES,
)

if TYPE_CHECKING:
    from cogs.leo import LawEnforcement

WARRANT_COURTS = {
    "general_district": "General District Court",
    "criminal": "Criminal Division",
    "traffic": "Traffic Division",
    "jdr": "Juvenile & Domestic Relations",
}
CITATION_FLAGS = {
    "commercial_motor_vehicle": "Commercial motor vehicle",
    "hazardous_materials": "Hazardous materials",
    "resulted_in_fatality": "Resulted in fatality",
    "highway_safety_corridor": "Highway safety corridor",
}


def citation_step_embed(member: discord.Member, step: int, note: str) -> discord.Embed:
    return build_embed(f"New Citation · Step {step} of 3", f"**Subject:** {member.mention}\n\n{note}", BRAND)


def warrant_step_embed(member: discord.Member, step: int, note: str) -> discord.Embed:
    return build_embed(f"New Warrant · Step {step} of 3", f"**Subject:** {member.mention}\n\n{note}", DANGER)


class FormSelect(discord.ui.Select):
    """Dropdown that remembers the choice in the form and keeps showing it."""

    def __init__(self, data: dict[str, Any], key: str, placeholder: str, choices, *, multiple: bool = False):
        pairs = list(choices.items()) if isinstance(choices, dict) else [(c, c) for c in choices]
        chosen = data.get(key) or []
        chosen = chosen if isinstance(chosen, list) else [chosen]
        super().__init__(
            placeholder=placeholder,
            min_values=0 if multiple else 1,
            max_values=len(pairs) if multiple else 1,
            options=[
                discord.SelectOption(label=label[:100], value=value, default=value in chosen)
                for value, label in pairs
            ],
        )
        self.data = data
        self.key = key
        self.multiple = multiple

    async def callback(self, interaction: discord.Interaction):
        self.data[self.key] = list(self.values) if self.multiple else self.values[0]
        for option in self.options:
            option.default = option.value in self.values
        await interaction.response.defer()


class NextStepView(discord.ui.View):
    """One button that opens the next popup."""

    def __init__(self, label: str, make_modal):
        super().__init__(timeout=900)
        self.make_modal = make_modal
        self.open_modal.label = label

    @discord.ui.button(style=discord.ButtonStyle.primary, label="Continue")
    async def open_modal(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(self.make_modal())


# --- warrant ---


class WarrantOptionsView(discord.ui.View):
    def __init__(self, cog: "LawEnforcement", member: discord.Member):
        super().__init__(timeout=900)
        self.cog = cog
        self.member = member
        self.data: dict[str, Any] = {
            "warrant_type": WARRANT_TYPES[0],
            "charge_class": "Misdemeanor",
            "jurisdiction": "County",
        }
        self.clear_items()
        self.add_item(FormSelect(self.data, "warrant_type", "Warrant type", {x: f"{x} warrant" for x in WARRANT_TYPES}))
        self.add_item(FormSelect(self.data, "charge_class", "Felony or misdemeanor", CHARGE_CLASSES))
        self.add_item(FormSelect(self.data, "jurisdiction", "State or county", JURISDICTIONS))
        self.add_item(FormSelect(self.data, "court_list", "Courts (pick any that apply)", WARRANT_COURTS, multiple=True))
        self.add_item(self.continue_btn)

    @discord.ui.button(label="Continue", style=discord.ButtonStyle.primary, row=4)
    async def continue_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        picked = self.data.get("court_list") or []
        self.data["courts"] = {key: key in picked for key in WARRANT_COURTS}
        await interaction.response.send_modal(WarrantAccusedModal(self.cog, self.member, self.data))


class WarrantAccusedModal(discord.ui.Modal, title="Warrant: Accused"):
    accused = discord.ui.TextInput(label="Accused (Last, First, Middle)", max_length=120)
    sex = discord.ui.TextInput(label="Sex (M or F)", max_length=1, placeholder="M")
    race = discord.ui.TextInput(label="Race", max_length=40)
    eyes = discord.ui.TextInput(label="Eye color", max_length=30)
    hair = discord.ui.TextInput(label="Hair color", max_length=30)

    def __init__(self, cog: "LawEnforcement", member: discord.Member, data: dict[str, Any]):
        super().__init__()
        self.cog = cog
        self.member = member
        self.data = data

    async def on_submit(self, interaction: discord.Interaction):
        self.data.update(
            accused=self.accused.value.strip(),
            sex=self.sex.value.strip().upper()[:1],
            race=self.race.value.strip(),
            eyes=self.eyes.value.strip(),
            hair=self.hair.value.strip(),
        )
        await interaction.response.edit_message(
            embed=warrant_step_embed(
                self.member, 3, f"**Accused:** {self.data['accused']}\n\nLast step: the charge and the issue date."
            ),
            view=NextStepView("Add charge and issue", lambda: WarrantCodeModal(self.cog, self.member, self.data)),
        )


class WarrantCodeModal(discord.ui.Modal, title="Warrant: Charge"):
    va_code = discord.ui.TextInput(label="Code of Virginia #", max_length=80)
    code_description = discord.ui.TextInput(
        label="Code description", style=discord.TextStyle.paragraph, max_length=500
    )
    issued_datetime = discord.ui.TextInput(label="Date & time issued", max_length=120)

    def __init__(self, cog: "LawEnforcement", member: discord.Member, data: dict[str, Any]):
        super().__init__()
        self.cog = cog
        self.member = member
        self.data = data
        self.issued_datetime.default = format_datetime(datetime.now(timezone.utc))

    async def on_submit(self, interaction: discord.Interaction):
        self.data.update(
            va_code=self.va_code.value.strip(),
            code_description=self.code_description.value.strip(),
            issued_datetime=self.issued_datetime.value.strip(),
        )
        await self.cog._finalize_warrant(interaction, self.member, self.data)


# --- citation ---


class CitationOptionsView(discord.ui.View):
    def __init__(self, cog: "LawEnforcement", member: discord.Member, officer: discord.Member):
        super().__init__(timeout=900)
        self.cog = cog
        self.member = member
        agency = officer_agency_name(officer)
        self.data: dict[str, Any] = {"court_type": COURT_TYPES[0], "am_pm": "AM"}
        if agency in CITATION_AGENCIES:
            self.data["agency"] = agency
        self.clear_items()
        self.add_item(FormSelect(self.data, "agency", "Agency", CITATION_AGENCIES))
        self.add_item(FormSelect(self.data, "court_type", "Court", COURT_TYPES))
        self.add_item(FormSelect(self.data, "am_pm", "Court time: AM or PM", {"AM": "Court time: AM", "PM": "Court time: PM"}))
        self.add_item(FormSelect(self.data, "flag_list", "Special conditions (optional)", CITATION_FLAGS, multiple=True))
        self.add_item(self.continue_btn)

    @discord.ui.button(label="Continue", style=discord.ButtonStyle.primary, row=4)
    async def continue_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not self.data.get("agency"):
            await interaction.response.send_message("Pick an agency first.", ephemeral=True)
            return
        picked = self.data.get("flag_list") or []
        for key in CITATION_FLAGS:
            self.data[key] = "Y" if key in picked else "N"
        await interaction.response.send_modal(CitationDetailsModal(self.cog, self.member, self.data))


class CitationDetailsModal(discord.ui.Modal, title="Virginia Uniform Summons"):
    court_date = discord.ui.TextInput(label="Court date (Month DD, 20XX)", max_length=60)
    court_time = discord.ui.TextInput(label="Court time", placeholder="10:30", max_length=20)
    va_code = discord.ui.TextInput(label="VA Code", max_length=80)
    local_code = discord.ui.TextInput(label="Local code", max_length=80, required=False)
    charge_description = discord.ui.TextInput(
        label="Describe charge", style=discord.TextStyle.paragraph, max_length=400
    )

    def __init__(self, cog: "LawEnforcement", member: discord.Member, data: dict[str, Any]):
        super().__init__()
        self.cog = cog
        self.member = member
        self.data = data

    async def on_submit(self, interaction: discord.Interaction):
        self.data.update(
            court_date=self.court_date.value.strip(),
            court_time=self.court_time.value.strip(),
            va_code=self.va_code.value.strip(),
            local_code=(self.local_code.value or "").strip() or "—",
            charge_description=self.charge_description.value.strip(),
        )
        officer = interaction.user
        await interaction.response.edit_message(
            embed=citation_step_embed(
                self.member, 3, f"**Charge:** {self.data['charge_description']}\n\nLast step: the fine and your details."
            ),
            view=NextStepView(
                "Set fine and issue", lambda: CitationIssueModal(self.cog, self.member, self.data, officer)
            ),
        )


class CitationIssueModal(discord.ui.Modal, title="Citation: Issue"):
    fine = discord.ui.TextInput(label="Fine amount ($)", placeholder="150", max_length=10)
    issued_by = discord.ui.TextInput(label="Issued by (Rank, Name, Callsign, Agency)", max_length=200)

    def __init__(self, cog: "LawEnforcement", member: discord.Member, data: dict[str, Any], officer: discord.Member):
        super().__init__()
        self.cog = cog
        self.member = member
        self.data = data
        bits = [officer.display_name, officer_agency_name(officer)]
        self.issued_by.default = ", ".join(x for x in bits if x)[:200]

    async def on_submit(self, interaction: discord.Interaction):
        raw = self.fine.value.replace(",", "").replace("$", "").strip()
        if not raw.isdigit():
            await interaction.response.send_message(
                "The fine must be a whole number. Press the button to try again.", ephemeral=True
            )
            return
        self.data["issued_by"] = self.issued_by.value.strip()
        self.data["county"] = "WYTHE"
        await self.cog._finalize_citation(interaction, self.member, self.data, int(raw))


# --- serve warrant ---


class ServeWarrantModal(discord.ui.Modal, title="Served Warrant"):
    arresting_officer = discord.ui.TextInput(label="Arresting officer (name)", max_length=120)
    badge_agency = discord.ui.TextInput(
        label="Badge no., agency, jurisdiction",
        placeholder="1234, WPD, Town of Wytheville",
        max_length=200,
    )
    served_datetime = discord.ui.TextInput(label="Date & time served", max_length=120)

    def __init__(self, cog: "LawEnforcement", warrant_id: int, officer: discord.Member):
        super().__init__()
        self.cog = cog
        self.warrant_id = warrant_id
        agency = officer_agency_name(officer)
        self.arresting_officer.default = officer.display_name[:120]
        self.badge_agency.default = ", ".join(x for x in [agency, "Wythe County"] if x)[:200]
        self.served_datetime.default = format_datetime(datetime.now(timezone.utc))

    async def on_submit(self, interaction: discord.Interaction):
        await self.cog._finalize_serve_warrant(
            interaction,
            self.warrant_id,
            {
                "arresting_officer": self.arresting_officer.value.strip(),
                "badge_agency_jurisdiction": self.badge_agency.value.strip(),
                "served_datetime": self.served_datetime.value.strip(),
            },
        )


class ServeWarrantView(discord.ui.View):
    def __init__(self, cog: "LawEnforcement", rows: list[dict]):
        super().__init__(timeout=600)
        self.cog = cog
        self.pick.options = [
            discord.SelectOption(
                label=f"Case #{row.get('case_number') or row['id']}"[:100],
                value=str(row["id"]),
                description=(row.get("reason") or "No reason given")[:100],
            )
            for row in rows[:25]
        ]

    @discord.ui.select(placeholder="Select the warrant that was served...")
    async def pick(self, interaction: discord.Interaction, select: discord.ui.Select):
        await interaction.response.send_modal(
            ServeWarrantModal(self.cog, int(select.values[0]), interaction.user)
        )
