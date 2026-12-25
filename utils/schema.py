"""Table definitions shared by Postgres and the GitHub JSON database."""

SCHEMA_STATEMENTS = [
    """
    CREATE TABLE IF NOT EXISTS users (
        user_id BIGINT PRIMARY KEY,
        registration_suspended INTEGER DEFAULT 0,
        license_suspended INTEGER DEFAULT 0,
        license_expires_at TIMESTAMPTZ,
        insurance_expires_at TIMESTAMPTZ,
        verified_at TIMESTAMPTZ,
        created_at TIMESTAMPTZ DEFAULT NOW()
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS vehicles (
        id SERIAL PRIMARY KEY,
        user_id BIGINT NOT NULL,
        make TEXT NOT NULL,
        model TEXT NOT NULL,
        year INTEGER NOT NULL,
        color TEXT NOT NULL,
        plate TEXT NOT NULL UNIQUE,
        status TEXT DEFAULT 'active',
        expires_at TIMESTAMPTZ,
        created_at TIMESTAMPTZ DEFAULT NOW()
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS trailers (
        id SERIAL PRIMARY KEY,
        user_id BIGINT NOT NULL,
        trailer_type TEXT NOT NULL,
        plate TEXT NOT NULL UNIQUE,
        status TEXT DEFAULT 'active',
        created_at TIMESTAMPTZ DEFAULT NOW()
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS citation_tickets (
        id SERIAL PRIMARY KEY,
        user_id BIGINT NOT NULL,
        violation TEXT NOT NULL,
        fine INTEGER NOT NULL DEFAULT 0,
        issued_by BIGINT NOT NULL,
        payment_status TEXT DEFAULT 'unpaid',
        paid_at TIMESTAMPTZ,
        created_at TIMESTAMPTZ DEFAULT NOW()
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS warrants (
        id SERIAL PRIMARY KEY,
        user_id BIGINT NOT NULL,
        reason TEXT NOT NULL,
        issued_by BIGINT NOT NULL,
        active INTEGER DEFAULT 1,
        status TEXT DEFAULT 'active',
        cleared_at TIMESTAMPTZ,
        created_at TIMESTAMPTZ DEFAULT NOW()
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS economy_accounts (
        user_id BIGINT PRIMARY KEY,
        wallet BIGINT NOT NULL DEFAULT 0,
        bank BIGINT NOT NULL DEFAULT 0,
        frozen INTEGER DEFAULT 0,
        daily_last TIMESTAMPTZ,
        work_last TIMESTAMPTZ,
        created_at TIMESTAMPTZ DEFAULT NOW()
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS economy_transactions (
        id SERIAL PRIMARY KEY,
        user_id BIGINT NOT NULL,
        tx_type TEXT NOT NULL,
        amount BIGINT NOT NULL,
        balance_after BIGINT NOT NULL,
        related_user BIGINT,
        description TEXT,
        created_at TIMESTAMPTZ DEFAULT NOW()
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS shop_items (
        id SERIAL PRIMARY KEY,
        name TEXT NOT NULL,
        category TEXT NOT NULL DEFAULT 'general',
        description TEXT DEFAULT '',
        price BIGINT NOT NULL DEFAULT 0,
        stock INTEGER DEFAULT -1,
        active INTEGER DEFAULT 1,
        item_key TEXT UNIQUE,
        created_at TIMESTAMPTZ DEFAULT NOW()
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS shop_inventory (
        id SERIAL PRIMARY KEY,
        user_id BIGINT NOT NULL,
        item_id INTEGER NOT NULL REFERENCES shop_items(id) ON DELETE CASCADE,
        quantity INTEGER NOT NULL DEFAULT 1,
        UNIQUE(user_id, item_id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS audit_logs (
        id SERIAL PRIMARY KEY,
        action_type TEXT NOT NULL,
        actor_id BIGINT NOT NULL,
        target_id BIGINT,
        details TEXT,
        created_at TIMESTAMPTZ DEFAULT NOW()
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS blackjack_games (
        user_id BIGINT PRIMARY KEY,
        bet BIGINT NOT NULL,
        player_cards TEXT NOT NULL,
        dealer_cards TEXT NOT NULL,
        status TEXT DEFAULT 'active',
        doubled INTEGER DEFAULT 0,
        created_at TIMESTAMPTZ DEFAULT NOW(),
        updated_at TIMESTAMPTZ DEFAULT NOW()
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS support_tickets (
        id SERIAL PRIMARY KEY,
        channel_id BIGINT NOT NULL UNIQUE,
        user_id BIGINT NOT NULL,
        category TEXT NOT NULL,
        status TEXT DEFAULT 'open',
        frozen INTEGER DEFAULT 0,
        created_at TIMESTAMPTZ DEFAULT NOW()
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS reaction_roles (
        id SERIAL PRIMARY KEY,
        message_id BIGINT NOT NULL UNIQUE,
        channel_id BIGINT NOT NULL,
        guild_id BIGINT NOT NULL,
        title TEXT NOT NULL,
        created_at TIMESTAMPTZ DEFAULT NOW()
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS reaction_role_entries (
        id SERIAL PRIMARY KEY,
        message_id BIGINT NOT NULL REFERENCES reaction_roles(message_id) ON DELETE CASCADE,
        emoji TEXT NOT NULL,
        role_id BIGINT NOT NULL,
        UNIQUE(message_id, emoji)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS session_state (
        guild_id BIGINT PRIMARY KEY,
        active INTEGER DEFAULT 0,
        started_by BIGINT,
        started_at TIMESTAMPTZ
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS moderation_strikes (
        id SERIAL PRIMARY KEY,
        user_id BIGINT NOT NULL,
        discord_id BIGINT NOT NULL,
        roblox_username TEXT NOT NULL,
        strike_number INTEGER NOT NULL,
        proof TEXT NOT NULL,
        issued_by BIGINT NOT NULL,
        created_at TIMESTAMPTZ DEFAULT NOW()
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS moderation_bans (
        id SERIAL PRIMARY KEY,
        user_id BIGINT NOT NULL,
        discord_id BIGINT NOT NULL,
        roblox_username TEXT NOT NULL,
        ban_type TEXT NOT NULL,
        proof TEXT NOT NULL,
        appealable INTEGER NOT NULL DEFAULT 1,
        issued_by BIGINT NOT NULL,
        created_at TIMESTAMPTZ DEFAULT NOW()
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS mod_cases (
        id SERIAL PRIMARY KEY,
        guild_id BIGINT NOT NULL,
        user_id BIGINT NOT NULL,
        action_type TEXT NOT NULL,
        reason TEXT NOT NULL,
        moderator_id BIGINT NOT NULL,
        active INTEGER DEFAULT 1,
        appealable INTEGER DEFAULT 1,
        duration TEXT,
        extra TEXT,
        created_at TIMESTAMPTZ DEFAULT NOW()
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS bot_state (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS guild_settings (
        guild_id BIGINT PRIMARY KEY,
        staff_role_id BIGINT,
        admin_role_id BIGINT,
        permissions_json TEXT,
        configured_at TIMESTAMPTZ DEFAULT NOW()
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS shift_sessions (
        id SERIAL PRIMARY KEY,
        guild_id BIGINT NOT NULL,
        user_id BIGINT NOT NULL,
        status TEXT NOT NULL DEFAULT 'active',
        started_at TIMESTAMPTZ NOT NULL,
        ended_at TIMESTAMPTZ,
        break_seconds INTEGER NOT NULL DEFAULT 0,
        break_started_at TIMESTAMPTZ,
        adjust_seconds INTEGER NOT NULL DEFAULT 0,
        started_by BIGINT,
        ended_by BIGINT,
        deleted INTEGER NOT NULL DEFAULT 0,
        created_at TIMESTAMPTZ DEFAULT NOW()
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS mod_appeals (
        id SERIAL PRIMARY KEY,
        case_id INTEGER NOT NULL REFERENCES mod_cases(id) ON DELETE CASCADE,
        user_id BIGINT NOT NULL,
        status TEXT DEFAULT 'pending',
        events TEXT NOT NULL,
        why_reduced TEXT NOT NULL,
        rules_ack TEXT NOT NULL,
        learned_prevent TEXT NOT NULL,
        additional TEXT,
        reviewed_by BIGINT,
        message_id BIGINT,
        channel_id BIGINT,
        created_at TIMESTAMPTZ DEFAULT NOW()
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS soft_bans (
        guild_id BIGINT NOT NULL,
        user_id BIGINT NOT NULL,
        saved_roles_json TEXT NOT NULL DEFAULT '[]',
        active INTEGER NOT NULL DEFAULT 1,
        case_id BIGINT,
        moderator_id BIGINT,
        created_at TIMESTAMPTZ DEFAULT NOW(),
        lifted_at TIMESTAMPTZ,
        PRIMARY KEY (guild_id, user_id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS applications (
        id SERIAL PRIMARY KEY,
        user_id BIGINT NOT NULL,
        status TEXT DEFAULT 'pending',
        reviewer_id BIGINT,
        reviewed_at TIMESTAMPTZ,
        review_reason TEXT,
        channel_id BIGINT,
        message_id BIGINT,
        created_at TIMESTAMPTZ DEFAULT NOW()
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS application_answers (
        id SERIAL PRIMARY KEY,
        application_id INTEGER NOT NULL REFERENCES applications(id) ON DELETE CASCADE,
        question TEXT NOT NULL,
        answer TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS form_reviews (
        id SERIAL PRIMARY KEY,
        kind TEXT NOT NULL,
        case_number TEXT,
        officer_id BIGINT,
        subject_id BIGINT,
        guild_id BIGINT,
        jti TEXT,
        record_id BIGINT,
        status TEXT DEFAULT 'pending',
        reviewer_id BIGINT,
        created_at TIMESTAMPTZ DEFAULT NOW()
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_shift_sessions_guild_user ON shift_sessions(guild_id, user_id, deleted)",
    "CREATE INDEX IF NOT EXISTS idx_shift_sessions_active ON shift_sessions(guild_id, ended_at)",
    "CREATE INDEX IF NOT EXISTS idx_mod_cases_user ON mod_cases(user_id, active)",
    "CREATE INDEX IF NOT EXISTS idx_mod_appeals_case ON mod_appeals(case_id)",
    "CREATE INDEX IF NOT EXISTS idx_vehicles_user_id ON vehicles(user_id)",
    "CREATE INDEX IF NOT EXISTS idx_vehicles_plate ON vehicles(plate)",
    "CREATE INDEX IF NOT EXISTS idx_trailers_user_id ON trailers(user_id)",
    "CREATE INDEX IF NOT EXISTS idx_citation_tickets_user ON citation_tickets(user_id, payment_status)",
    "CREATE INDEX IF NOT EXISTS idx_warrants_user_active ON warrants(user_id, active)",
    "CREATE INDEX IF NOT EXISTS idx_economy_tx_user ON economy_transactions(user_id)",
    "CREATE INDEX IF NOT EXISTS idx_support_tickets_user ON support_tickets(user_id, status)",
    "CREATE INDEX IF NOT EXISTS idx_applications_user_pending ON applications(user_id) WHERE status = 'pending'",
    "CREATE INDEX IF NOT EXISTS idx_application_answers_app ON application_answers(application_id)",
    "CREATE INDEX IF NOT EXISTS idx_audit_logs_type ON audit_logs(action_type)",
]

# Columns added after a table first shipped.
COLUMN_MIGRATIONS = [
    ("vehicles", "status", "TEXT DEFAULT 'active'"),
    ("trailers", "status", "TEXT DEFAULT 'active'"),
    ("warrants", "status", "TEXT DEFAULT 'active'"),
    ("warrants", "cleared_at", "TIMESTAMPTZ"),
    ("citation_tickets", "payment_status", "TEXT DEFAULT 'unpaid'"),
    ("citation_tickets", "paid_at", "TIMESTAMPTZ"),
    ("users", "registration_suspended", "INTEGER DEFAULT 0"),
    ("users", "license_suspended", "INTEGER DEFAULT 0"),
    ("users", "license_expires_at", "TIMESTAMPTZ"),
    ("users", "insurance_expires_at", "TIMESTAMPTZ"),
    ("users", "verified_at", "TIMESTAMPTZ"),
    ("vehicles", "expires_at", "TIMESTAMPTZ"),
    ("shop_items", "item_key", "TEXT"),
    ("economy_accounts", "frozen", "INTEGER DEFAULT 0"),
    ("economy_accounts", "daily_last", "TIMESTAMPTZ"),
    ("economy_accounts", "work_last", "TIMESTAMPTZ"),
    ("blackjack_games", "doubled", "INTEGER DEFAULT 0"),
    ("blackjack_games", "updated_at", "TIMESTAMPTZ DEFAULT NOW()"),
    ("support_tickets", "frozen", "INTEGER DEFAULT 0"),
    ("guild_settings", "permissions_json", "TEXT"),
    ("soft_bans", "lifted_at", "TIMESTAMPTZ"),
    ("applications", "reviewer_id", "BIGINT"),
    ("applications", "reviewed_at", "TIMESTAMPTZ"),
    ("applications", "review_reason", "TEXT"),
    ("applications", "department", "TEXT DEFAULT 'civilian'"),
    ("warrants", "form_json", "TEXT"),
    ("warrants", "case_number", "TEXT"),
    ("warrants", "served_at", "TIMESTAMPTZ"),
    ("warrants", "served_by", "BIGINT"),
    ("warrants", "serve_form_json", "TEXT"),
    ("citation_tickets", "form_json", "TEXT"),
    ("citation_tickets", "case_number", "TEXT"),
]
