-- Parser settings saved for the whole deployment (contract 9.9: the MinerU setting kb-gateway hands
-- over). One row per key; without a row the KBS_* variables apply. Additive only.

CREATE TABLE IF NOT EXISTS parser_settings (
    key        text PRIMARY KEY,
    value      jsonb NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT now()
);
