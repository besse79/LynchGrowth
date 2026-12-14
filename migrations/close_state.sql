-- Additive. Apply to the isolated LynchGrowth ledger before the first close.
-- The account and valuation foreign key prevents a standalone or orphan state.
CREATE TABLE IF NOT EXISTS lg_paper_close (
    account_id TEXT NOT NULL,
    valuation_date DATE NOT NULL,
    state_text TEXT NOT NULL CHECK (jsonb_typeof(state_text::jsonb) = 'object'),
    state_sha256 TEXT NOT NULL CHECK (state_sha256 ~ '^[0-9a-f]{64}$'),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (account_id, valuation_date),
    FOREIGN KEY (account_id, valuation_date)
        REFERENCES lg_paper_valuation (account_id, valuation_date)
);
