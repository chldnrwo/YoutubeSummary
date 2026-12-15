-- 운영 DB 사본에서 추출한 기준 스키마 (2026-12-15). 신규 DB 생성용이며 기존 DB에는 영향 없음(IF NOT EXISTS).
-- 데이터는 포함하지 않습니다. 원본: data/test/insights.db

CREATE TABLE IF NOT EXISTS insights (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            video_id TEXT NOT NULL,
            video_url TEXT NOT NULL,
            transcript TEXT,
            analysis_result TEXT NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        , title TEXT, user_id INTEGER REFERENCES users(id), published_at TIMESTAMP, category TEXT, channel_title TEXT, wiki_extracted INTEGER DEFAULT 0, wiki_extraction_version INTEGER DEFAULT 0, wiki_extraction_error TEXT, wiki_extracted_at TIMESTAMP, model_name TEXT);

CREATE TABLE IF NOT EXISTS daily_prices (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            stock_id INTEGER NOT NULL,
            date TEXT NOT NULL,
            open_price REAL,
            high_price REAL,
            low_price REAL,
            close_price REAL,
            volume INTEGER,
            market_cap INTEGER,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (stock_id) REFERENCES stocks(id),
            UNIQUE(stock_id, date)
        );

CREATE TABLE IF NOT EXISTS hidden_videos (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            video_id TEXT NOT NULL UNIQUE,
            hidden_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        , user_id INTEGER REFERENCES users(id));

CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            channel_id TEXT NOT NULL UNIQUE,
            name TEXT,
            profile_image TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );

CREATE TABLE IF NOT EXISTS newspapers (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER REFERENCES users(id), title TEXT NOT NULL, target_period TEXT NOT NULL, content TEXT NOT NULL, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP);

CREATE TABLE IF NOT EXISTS oauth_states (
            state TEXT PRIMARY KEY,
            code_verifier TEXT NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        , credentials_json TEXT);

CREATE TABLE IF NOT EXISTS sessions (session_id TEXT PRIMARY KEY, credentials_json TEXT NOT NULL, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP);

CREATE TABLE IF NOT EXISTS read_insights (
            user_id INTEGER NOT NULL,
            insight_id INTEGER NOT NULL,
            read_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (user_id, insight_id),
            FOREIGN KEY (user_id) REFERENCES users(id),
            FOREIGN KEY (insight_id) REFERENCES insights(id) ON DELETE CASCADE
        );

CREATE TABLE IF NOT EXISTS rag_chat_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            query TEXT NOT NULL,
            response TEXT NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, session_id INTEGER REFERENCES rag_sessions(id),
            FOREIGN KEY (user_id) REFERENCES users(id)
        );

CREATE TABLE IF NOT EXISTS consensus_data (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            stock_id INTEGER NOT NULL,
            year TEXT NOT NULL,
            item_name TEXT NOT NULL,
            value REAL,
            is_estimate INTEGER DEFAULT 1,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (stock_id) REFERENCES stocks(id),
            UNIQUE(stock_id, year, item_name)
        );

CREATE TABLE IF NOT EXISTS stock_groups (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER REFERENCES users(id),
            name TEXT NOT NULL,
            group_type TEXT NOT NULL,  -- 'DAILY' or 'CONSENSUS'
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );

CREATE TABLE IF NOT EXISTS "stocks" (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            symbol TEXT NOT NULL,
            name TEXT NOT NULL,
            market TEXT DEFAULT 'KRX',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            user_id INTEGER REFERENCES users(id),
            stock_type TEXT DEFAULT 'DAILY'
        , group_id INTEGER REFERENCES stock_groups(id));

CREATE TABLE IF NOT EXISTS wiki_entities (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            entity_type TEXT NOT NULL,
            description TEXT,
            user_id INTEGER NOT NULL REFERENCES users(id),
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(name, entity_type, user_id)
        );

CREATE TABLE IF NOT EXISTS wiki_entity_aliases (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            entity_id INTEGER NOT NULL REFERENCES wiki_entities(id) ON DELETE CASCADE,
            alias TEXT NOT NULL,
            UNIQUE(entity_id, alias)
        );

CREATE TABLE IF NOT EXISTS wiki_entity_relations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source_entity_id INTEGER NOT NULL REFERENCES wiki_entities(id) ON DELETE CASCADE,
            target_entity_id INTEGER NOT NULL REFERENCES wiki_entities(id) ON DELETE CASCADE,
            relation_type TEXT NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(source_entity_id, target_entity_id, relation_type)
        );

CREATE TABLE IF NOT EXISTS wiki_insight_entities (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            insight_id INTEGER NOT NULL REFERENCES insights(id) ON DELETE CASCADE,
            entity_id INTEGER NOT NULL REFERENCES wiki_entities(id) ON DELETE CASCADE,
            relevance TEXT DEFAULT 'MENTION',
            UNIQUE(insight_id, entity_id)
        );

CREATE TABLE IF NOT EXISTS wiki_claims (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            insight_id INTEGER NOT NULL REFERENCES insights(id) ON DELETE CASCADE,
            channel_title TEXT,
            claim_text TEXT NOT NULL,
            claim_type TEXT DEFAULT 'OPINION',
            sentiment TEXT DEFAULT 'NEUTRAL',
            source_date TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );

CREATE TABLE IF NOT EXISTS wiki_claim_entities (
            claim_id INTEGER NOT NULL REFERENCES wiki_claims(id) ON DELETE CASCADE,
            entity_id INTEGER NOT NULL REFERENCES wiki_entities(id) ON DELETE CASCADE,
            PRIMARY KEY (claim_id, entity_id)
        );

CREATE TABLE IF NOT EXISTS wiki_pages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            entity_id INTEGER NOT NULL REFERENCES wiki_entities(id) ON DELETE CASCADE,
            user_id INTEGER NOT NULL REFERENCES users(id),
            content TEXT NOT NULL,
            source_insight_ids TEXT,
            version INTEGER DEFAULT 1,
            is_stale INTEGER NOT NULL DEFAULT 1,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(entity_id, user_id)
        );

CREATE TABLE IF NOT EXISTS wiki_stock_entities (
            stock_id INTEGER NOT NULL REFERENCES stocks(id) ON DELETE CASCADE,
            entity_id INTEGER NOT NULL REFERENCES wiki_entities(id) ON DELETE CASCADE,
            PRIMARY KEY (stock_id, entity_id)
        );

CREATE VIRTUAL TABLE IF NOT EXISTS insights_fts USING fts5(
            title, analysis_result, transcript,
            content='insights',
            content_rowid='id',
            tokenize='unicode61'
        );

CREATE VIRTUAL TABLE IF NOT EXISTS claims_fts USING fts5(
            claim_text,
            content='wiki_claims',
            content_rowid='id',
            tokenize='unicode61'
        );

CREATE VIRTUAL TABLE IF NOT EXISTS entities_fts USING fts5(
            name, description,
            content='wiki_entities',
            content_rowid='id',
            tokenize='unicode61'
        );

CREATE TABLE IF NOT EXISTS search_quality_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            query TEXT NOT NULL,
            query_type TEXT,
            search_strategies TEXT,
            search_queries TEXT,
            retrieved_docs TEXT,
            reranked_docs TEXT,
            retrieval_steps INTEGER,
            final_sources TEXT,
            final_answer TEXT,
            confidence TEXT,
            processing_time_ms INTEGER,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );

CREATE TABLE IF NOT EXISTS rag_sessions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL REFERENCES users(id),
                title TEXT NOT NULL DEFAULT '새 대화',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );

CREATE INDEX IF NOT EXISTS idx_video_id ON insights(video_id);

CREATE INDEX IF NOT EXISTS idx_stock_date ON daily_prices(stock_id, date);

CREATE INDEX IF NOT EXISTS idx_rag_chat_user ON rag_chat_history(user_id);

CREATE INDEX IF NOT EXISTS idx_consensus_stock ON consensus_data(stock_id);

CREATE UNIQUE INDEX IF NOT EXISTS idx_stock_user_symbol_type ON stocks(symbol, user_id, stock_type);

CREATE INDEX IF NOT EXISTS idx_alias_text ON wiki_entity_aliases(alias);

CREATE INDEX IF NOT EXISTS idx_wie_insight ON wiki_insight_entities(insight_id);

CREATE INDEX IF NOT EXISTS idx_wie_entity ON wiki_insight_entities(entity_id);

CREATE INDEX IF NOT EXISTS idx_claims_date ON wiki_claims(source_date);

CREATE INDEX IF NOT EXISTS idx_claims_channel ON wiki_claims(channel_title);

CREATE INDEX IF NOT EXISTS idx_pages_entity ON wiki_pages(entity_id);
