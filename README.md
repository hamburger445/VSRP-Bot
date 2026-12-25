# WCRP Discord Bot

Discord bot for Wythe County Roleplay: economy, registration, law enforcement, tickets, applications, moderation, sessions, and shifts. `/help` in Discord shows each member the commands they can use.

## Commands

### Everyone (main server)

| Command | What it does |
|---------|--------------|
| `/help` | Commands you can use |
| `/profile [user]` | License, insurance, vehicles, trailers, citations, warrants, economy |
| `/shop` | Buy a license, insurance, vehicle renewals, and buy backs |
| `/registervehicle` `/registertrailer` | Add a vehicle or trailer |
| `/payticket` | Pay a citation |
| `/economy balance` `daily` `work` `pay` `leaderboard` | Money |
| `/blackjack` | Bet on a hand |
| `/verify` | Verify your account |
| `/apply` `/application-status` | Department and civilian applications |
| `/session-status` | Is a session running? |

### Law enforcement

| Command | What it does |
|---------|--------------|
| `/leo-panel` | Buttons for everything below |
| `/citation` | Issue a citation |
| `/warrant` `/serve-warrant` `/removewarrant` `/warrant-check` | Warrants |
| `/pager send` | Page a department |

### Staff

| Command | What it does |
|---------|--------------|
| `/startup` `/over` | Start and end sessions |
| `/adminview` | Full overview of a member |
| `/application review` | Open or repost an application |
| `/economyadmin add` `remove` `freeze` `unfreeze` | Manage accounts |
| `/reactionrole create` `add` `remove` | Reaction roles |
| `/update` | Post an official update |
| `/strike` `/softban` `/modban` `/hardban` `/unban` | Moderation forms |
| `-warn` `-kick` `-mute` `-unmute` `-softban` `-ban` `-hardban` `-unban` `-purge` | Moderation |
| `-modlogs` `-case` `-case delete` `-reason` | Case records |

### Fire and police servers

| Command | What it does |
|---------|--------------|
| `/shift manage` | Start, break, and stop your shift |
| `/shift admin` | Manage someone else's shift |

### Admins and owners

| Command | What it does |
|---------|--------------|
| `/setup-permissions` `-role` | Choose which roles can do what |
| `/setup-soft-ban` | Lock the banned role to the appeal channels |
| `/sync` `-sync` | Refresh slash commands |
| `/owner-panel` `/say` | Owners only |
| `/pd setup` | **Wipes** and rebuilds the PD server |

## Automatic features

- Panels stay posted: support tickets, verification, applications, server info, rules, department pager
- ER:LC server status, welcome messages, and pending roles for new members
- Licenses, insurance, and vehicle registrations expire on their own
- 5 unpaid citations suspend the license; 7 create a warrant
- A second softban becomes a hardban

## Setup

1. Copy `config.example.yaml` to `config.yaml` and fill in your server IDs (or use your existing `config.yaml`)
2. Copy `.env.example` to `.env` and set:
   - `DISCORD_TOKEN`
   - `GITHUB_TOKEN` (required for the JSON database and permission mirrors)
   - `BOT_DATABASE=github` (default)
3. `pip install -r requirements.txt`
4. `python bot.py`

## GitHub

Code lives at [hamburger445/VSRP-Bot](https://github.com/hamburger445/VSRP-Bot).

When `GITHUB_TOKEN` is set, permission changes from `/setup-permissions` and `-role` are also saved to JSON files on the data branch (`data/guild_permissions/`).

**Never commit `.env` or tokens to GitHub.**

## Database

With `BOT_DATABASE=github` and `GITHUB_TOKEN`, the bot stores records as JSON in the repo (`data/cad/db.json` on the `cad-data` branch by default) so Neon/Postgres is not required. Guild permission mirrors go to `data/guild_permissions/` on the same branch.

`/citation`, `/warrant`, and `/serve-warrant` are filled in Discord. Citations go on the record immediately; warrants attach a PDF for LEO/staff review.

## WispByte / panel hosting

See [STARTUP.md](STARTUP.md). The server runs `bash panel-start.sh`, which pulls GitHub on boot and restarts the bot when you push to `main`.

## Config Notes

- `emojis: {}` — no emojis used unless you add them here
- `categories.tickets` — Discord category ID for support ticket channels
- `support_tickets.support_roles` — roles that can see support tickets
- `channels.logs` — audit log destinations per action type
- Any **staff** member can host sessions (no separate session_host role needed)

## Permissions

- **Owners** (`owners` in config) — full god mode
- **Staff** — admin commands, sessions, panels
- All checks are server-side
