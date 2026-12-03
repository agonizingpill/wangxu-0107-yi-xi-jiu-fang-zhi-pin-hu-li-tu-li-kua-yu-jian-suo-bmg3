-- 续办链：每份旧查词至多接出一份新查词。
-- renewed_lookup 先为空占位以原子认领旧查词，查词落库后再回填，保证并发续办只成一份。
CREATE TABLE IF NOT EXISTS lookup_renewals(
    prior_lookup TEXT PRIMARY KEY REFERENCES lookup_sessions(code),
    renewed_lookup TEXT UNIQUE REFERENCES lookup_sessions(code)
);
-- @guard migration:lookup_manual_selection SELECT 1 FROM pragma_table_info('lookup_sessions') WHERE name='manual_selection'
ALTER TABLE lookup_sessions ADD COLUMN manual_selection INTEGER NOT NULL DEFAULT 0 CHECK(manual_selection IN (0,1));
