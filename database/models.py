import json
import psycopg2
from psycopg2.extras import RealDictCursor
from datetime import datetime, timedelta
from dotenv import load_dotenv
import os

load_dotenv()

# =========================
# CẤU HÌNH DATABASE
# =========================
DB_CONFIG = {
    "host": os.getenv("DB_HOST"),
    "user": os.getenv("DB_USER"),
    "password": os.getenv("DB_PASS"),
    "database": os.getenv("DB_DATABASE"),
    "port": os.getenv("DB_PORT", "5432")
}


# =========================
# KẾT NỐI DATABASE
# =========================
def get_conn():
    conn = psycopg2.connect(**DB_CONFIG)
    return conn


# =========================
# KHỞI TẠO CÁC BẢNG
# =========================
def init_db():
    conn = get_conn()
    cur = conn.cursor()

    # === Users ===
    cur.execute("""
        CREATE TABLE IF NOT EXISTS users (
            id SERIAL PRIMARY KEY,
            username VARCHAR(255) UNIQUE
        )
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS user_creators (
            username VARCHAR(255) PRIMARY KEY,
            created_by VARCHAR(255),
            created_role VARCHAR(50),
            created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)

    # === Admins ===
    cur.execute("""
        CREATE TABLE IF NOT EXISTS admins (
            id SERIAL PRIMARY KEY,
            username VARCHAR(255) UNIQUE
        )
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS super_admins (
            id SERIAL PRIMARY KEY,
            username VARCHAR(255) UNIQUE
        )
    """)

    # === Sessions ===
    cur.execute("""
        CREATE TABLE IF NOT EXISTS sessions (
            id SERIAL PRIMARY KEY,
            user_id INTEGER NOT NULL,
            chat_id BIGINT NOT NULL,
            chiet_khau DOUBLE PRECISION DEFAULT 0,
            chiet_khau_vao DOUBLE PRECISION DEFAULT 0,
            chiet_khau_ra DOUBLE PRECISION DEFAULT 0,
            ti_gia INTEGER DEFAULT 0,
            tong_vao DOUBLE PRECISION DEFAULT 0,
            tong_ra DOUBLE PRECISION DEFAULT 0,
            doanh_thu DOUBLE PRECISION DEFAULT 0,
            close_at TIMESTAMP NULL DEFAULT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(user_id) REFERENCES users(id)
        )
    """)
    
    # Create trigger for updated_at (PostgreSQL doesn't support ON UPDATE CURRENT_TIMESTAMP)
    cur.execute("""
        CREATE OR REPLACE FUNCTION update_updated_at_column()
        RETURNS TRIGGER AS $$
        BEGIN
            NEW.updated_at = CURRENT_TIMESTAMP;
            RETURN NEW;
        END;
        $$ language 'plpgsql';
    """)
    
    cur.execute("""
        DROP TRIGGER IF EXISTS update_sessions_updated_at ON sessions;
        CREATE TRIGGER update_sessions_updated_at
        BEFORE UPDATE ON sessions
        FOR EACH ROW
        EXECUTE FUNCTION update_updated_at_column();
    """)
    
    # Migration: Alter columns if they are still INTEGER (for existing tables)
    try:
        cur.execute("ALTER TABLE sessions ALTER COLUMN chiet_khau TYPE DOUBLE PRECISION")
        cur.execute("ALTER TABLE sessions ALTER COLUMN tong_vao TYPE DOUBLE PRECISION")
        cur.execute("ALTER TABLE sessions ALTER COLUMN tong_ra TYPE DOUBLE PRECISION")
        cur.execute("ALTER TABLE sessions ALTER COLUMN doanh_thu TYPE DOUBLE PRECISION")
        print("✅ Migrated sessions table columns to DOUBLE PRECISION")
    except Exception as e:
        # Column might already be DOUBLE PRECISION or table doesn't exist yet, ignore
        pass

    # Migration: add new discount columns for in/out flow
    cur.execute("ALTER TABLE sessions ADD COLUMN IF NOT EXISTS chiet_khau_vao DOUBLE PRECISION DEFAULT 0")
    cur.execute("ALTER TABLE sessions ADD COLUMN IF NOT EXISTS chiet_khau_ra DOUBLE PRECISION DEFAULT 0")

    # === Transactions ===
    cur.execute("""
        CREATE TABLE IF NOT EXISTS transactions (
            id SERIAL PRIMARY KEY,
            session_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            type VARCHAR(10) NOT NULL CHECK (type IN ('income', 'expense')),
            currency VARCHAR(10) NOT NULL DEFAULT 'vnd' CHECK (currency IN ('vnd', 'usdt')),
            ti_gia INTEGER DEFAULT 0,
            chiet_khau_vao DOUBLE PRECISION,
            chiet_khau_ra DOUBLE PRECISION,
            amount DOUBLE PRECISION NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(session_id) REFERENCES sessions(id),
            FOREIGN KEY(user_id) REFERENCES users(id)
        )
    """)

    # Migration cho bảng transactions cũ chưa có cột currency
    cur.execute("ALTER TABLE transactions ADD COLUMN IF NOT EXISTS currency VARCHAR(10) NOT NULL DEFAULT 'vnd'")
    cur.execute("ALTER TABLE transactions ADD COLUMN IF NOT EXISTS ti_gia INTEGER DEFAULT 0")
    cur.execute("ALTER TABLE transactions ADD COLUMN IF NOT EXISTS chiet_khau_vao DOUBLE PRECISION")
    cur.execute("ALTER TABLE transactions ADD COLUMN IF NOT EXISTS chiet_khau_ra DOUBLE PRECISION")

    # Index để phiên nhiều giao dịch vẫn nhanh
    cur.execute('CREATE INDEX IF NOT EXISTS idx_transactions_session_created ON "transactions" ("session_id", "created_at")')
    cur.execute('CREATE INDEX IF NOT EXISTS idx_sessions_close_at ON "sessions" ("close_at") WHERE "close_at" IS NOT NULL')

    # === Phiên ghi sổ nhóm (THU CHI đơn giản: +/-/u+/u-, tổng O(1)) ===
    cur.execute("""
        CREATE TABLE IF NOT EXISTS ledger_sessions (
            id SERIAL PRIMARY KEY,
            chat_id BIGINT NOT NULL,
            source_chat_title VARCHAR(255),
            source_group_code VARCHAR(80),
            ckv_percent DOUBLE PRECISION NOT NULL DEFAULT 0,
            opened_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            closed_at TIMESTAMPTZ NULL,
            opened_by_user_id INTEGER NULL REFERENCES users(id)
        )
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS ledger_totals (
            session_id INTEGER PRIMARY KEY REFERENCES ledger_sessions(id) ON DELETE CASCADE,
            total_plus DOUBLE PRECISION NOT NULL DEFAULT 0,
            total_minus DOUBLE PRECISION NOT NULL DEFAULT 0,
            total_u_plus DOUBLE PRECISION NOT NULL DEFAULT 0,
            total_u_minus DOUBLE PRECISION NOT NULL DEFAULT 0,
            entry_count INTEGER NOT NULL DEFAULT 0,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS ledger_entries (
            id SERIAL PRIMARY KEY,
            session_id INTEGER NOT NULL REFERENCES ledger_sessions(id) ON DELETE CASCADE,
            user_id INTEGER NOT NULL REFERENCES users(id),
            entry_type VARCHAR(10) NOT NULL CHECK (entry_type IN ('plus', 'minus', 'u_plus', 'u_minus')),
            amount DOUBLE PRECISION NOT NULL CHECK (amount > 0),
            raw_line TEXT,
            created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)
    cur.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS ux_ledger_one_open_session_per_chat
        ON ledger_sessions (chat_id)
        WHERE closed_at IS NULL
    """)
    cur.execute(
        "CREATE INDEX IF NOT EXISTS idx_ledger_sessions_closed_at ON ledger_sessions (closed_at) "
        "WHERE closed_at IS NOT NULL"
    )
    cur.execute(
        "CREATE INDEX IF NOT EXISTS idx_ledger_entries_session ON ledger_entries (session_id, created_at)"
    )
    cur.execute("ALTER TABLE ledger_sessions ADD COLUMN IF NOT EXISTS source_chat_title VARCHAR(255)")
    cur.execute("ALTER TABLE ledger_sessions ADD COLUMN IF NOT EXISTS source_group_code VARCHAR(80)")
    cur.execute("ALTER TABLE ledger_sessions ADD COLUMN IF NOT EXISTS ckv_percent DOUBLE PRECISION NOT NULL DEFAULT 0")
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS ledger_summary_config (
            source_chat_id BIGINT PRIMARY KEY,
            source_group_code VARCHAR(80),
            source_group_name VARCHAR(255),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    cur.execute("ALTER TABLE ledger_summary_config ADD COLUMN IF NOT EXISTS source_group_code VARCHAR(80)")
    cur.execute("ALTER TABLE ledger_summary_config ADD COLUMN IF NOT EXISTS source_group_name VARCHAR(255)")
    # Migration 2-bot: bỏ singleton nhóm tổng + phân loại nhóm cũ
    cur.execute("ALTER TABLE ledger_summary_config DROP COLUMN IF EXISTS summary_chat_id")
    cur.execute("ALTER TABLE ledger_summary_config DROP COLUMN IF EXISTS group_type")
    cur.execute("DROP TABLE IF EXISTS ledger_summary_global")

    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS ledger_tongket_history (
            id SERIAL PRIMARY KEY,
            day_ymd DATE NOT NULL,
            period_key VARCHAR(255) NOT NULL DEFAULT '',
            period_label VARCHAR(255) NOT NULL DEFAULT '',
            period_from TIMESTAMPTZ NULL,
            period_to TIMESTAMPTZ NULL,
            summary_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            summary_chat_id BIGINT NOT NULL,
            issued_by_user_id INTEGER NULL REFERENCES users(id),
            issued_by_username VARCHAR(255),
            note TEXT NOT NULL DEFAULT '',
            totals_json JSONB NOT NULL DEFAULT '{}'::jsonb,
            per_group_json JSONB NOT NULL DEFAULT '[]'::jsonb,
            sessions_json JSONB NOT NULL DEFAULT '[]'::jsonb
        )
        """
    )
    cur.execute(
        "CREATE INDEX IF NOT EXISTS idx_ledger_tongket_day ON ledger_tongket_history (day_ymd DESC)"
    )
    cur.execute("ALTER TABLE ledger_tongket_history ADD COLUMN IF NOT EXISTS period_key VARCHAR(255) NOT NULL DEFAULT ''")
    cur.execute("ALTER TABLE ledger_tongket_history ADD COLUMN IF NOT EXISTS period_label VARCHAR(255) NOT NULL DEFAULT ''")
    cur.execute("ALTER TABLE ledger_tongket_history ADD COLUMN IF NOT EXISTS period_from TIMESTAMPTZ NULL")
    cur.execute("ALTER TABLE ledger_tongket_history ADD COLUMN IF NOT EXISTS period_to TIMESTAMPTZ NULL")
    cur.execute("UPDATE ledger_tongket_history SET period_key = ('day:' || day_ymd::text) WHERE period_key = ''")
    cur.execute(
        "DROP INDEX IF EXISTS ux_ledger_tongket_one_per_day"
    )
    cur.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS ux_ledger_tongket_period_key ON ledger_tongket_history (period_key)"
    )
    cur.execute(
        "CREATE INDEX IF NOT EXISTS idx_ledger_tongket_at ON ledger_tongket_history (summary_at DESC)"
    )

    conn.commit()
    conn.close()


def purge_closed_sessions_older_than_days(days: int = 3):
    """
    Xóa transactions rồi sessions đã đóng lâu hơn `days` ngày.
    Trả về (số_session_xóa, số_transaction_xóa).
    """
    conn = get_conn()
    cur = conn.cursor()
    cutoff = datetime.now() - timedelta(days=days)
    cur.execute(
        '''
        DELETE FROM "transactions"
        WHERE "session_id" IN (
            SELECT id FROM "sessions"
            WHERE "close_at" IS NOT NULL AND "close_at" < %s
        )
        ''',
        (cutoff,),
    )
    n_tx = cur.rowcount
    cur.execute(
        '''
        DELETE FROM "sessions"
        WHERE "close_at" IS NOT NULL AND "close_at" < %s
        ''',
        (cutoff,),
    )
    n_sess = cur.rowcount
    conn.commit()
    conn.close()
    return n_sess, n_tx


def purge_closed_ledger_sessions_older_than_days(days: int = 7):
    """
    Xóa phiên sổ đã đóng quá `days` ngày (entries + totals CASCADE).
    Trả về số phiên đã xóa.
    """
    conn = get_conn()
    cur = conn.cursor()
    cutoff = datetime.now() - timedelta(days=days)
    cur.execute(
        """
        DELETE FROM ledger_sessions
        WHERE closed_at IS NOT NULL AND closed_at < %s
        """,
        (cutoff,),
    )
    n = cur.rowcount
    conn.commit()
    conn.close()
    return n


_LEDGER_COL = {
    "plus": "total_plus",
    "minus": "total_minus",
    "u_plus": "total_u_plus",
    "u_minus": "total_u_minus",
}


def ledger_get_open_session_row(chat_id: int):
    conn = get_conn()
    try:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute(
            """
            SELECT s.*, t.total_plus, t.total_minus, t.total_u_plus, t.total_u_minus, t.entry_count, t.updated_at
            FROM ledger_sessions s
            INNER JOIN ledger_totals t ON t.session_id = s.id
            WHERE s.chat_id = %s AND s.closed_at IS NULL
            LIMIT 1
            """,
            (chat_id,),
        )
        row = cur.fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def ledger_open_session(
    chat_id: int,
    opened_by_user_id: int,
    source_chat_title: str | None = None,
    ckv_percent: float = 0.0,
) -> int:
    conn = get_conn()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            INSERT INTO ledger_sessions (chat_id, source_chat_title, source_group_code, ckv_percent, opened_by_user_id)
            VALUES (
                %s,
                %s,
                (SELECT source_group_code FROM ledger_summary_config WHERE source_chat_id = %s),
                %s,
                %s
            )
            RETURNING id
            """,
            (chat_id, source_chat_title, chat_id, ckv_percent, opened_by_user_id),
        )
        sid = cur.fetchone()[0]
        cur.execute(
            """
            INSERT INTO ledger_totals (session_id) VALUES (%s)
            """,
            (sid,),
        )
        conn.commit()
        return sid
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def ledger_close_session(chat_id: int) -> bool:
    conn = get_conn()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            UPDATE ledger_sessions
            SET closed_at = CURRENT_TIMESTAMP
            WHERE chat_id = %s AND closed_at IS NULL
            RETURNING id
            """,
            (chat_id,),
        )
        row = cur.fetchone()
        conn.commit()
        return row is not None
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def ledger_reopen_latest_closed_session(chat_id: int) -> dict | None:
    conn = get_conn()
    cur = conn.cursor(cursor_factory=RealDictCursor)
    try:
        cur.execute(
            "SELECT id FROM ledger_sessions WHERE chat_id = %s AND closed_at IS NULL LIMIT 1",
            (chat_id,),
        )
        if cur.fetchone():
            conn.rollback()
            return None
        cur.execute(
            """
            UPDATE ledger_sessions
            SET closed_at = NULL
            WHERE id = (
                SELECT id FROM ledger_sessions
                WHERE chat_id = %s AND closed_at IS NOT NULL
                ORDER BY closed_at DESC
                LIMIT 1
            )
            RETURNING id, chat_id, source_chat_title, ckv_percent, opened_at, closed_at
            """,
            (chat_id,),
        )
        row = cur.fetchone()
        if not row:
            conn.rollback()
            return None
        conn.commit()
        return dict(row)
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def ledger_set_ckv_for_open_session(chat_id: int, ckv_percent: float) -> bool:
    conn = get_conn()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            UPDATE ledger_sessions
            SET ckv_percent = %s
            WHERE chat_id = %s AND closed_at IS NULL
            """,
            (ckv_percent, chat_id),
        )
        ok = cur.rowcount > 0
        conn.commit()
        return ok
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def ledger_ensure_source_chat_meta(source_chat_id: int, source_group_name: str | None) -> None:
    """
    Ghi nhận tên/mã nhóm nguồn cho báo cáo tổng kết (không còn setnhom / nhóm tổng singleton).
    Mã mặc định: {LEDGER_DEFAULT_GROUP_CODE_PREFIX}{chat_id}
    """
    prefix = (os.getenv("LEDGER_DEFAULT_GROUP_CODE_PREFIX") or "N").strip() or "N"
    code = f"{prefix}{source_chat_id}"
    name = (source_group_name or "").strip()[:255] or f"chat:{source_chat_id}"
    conn = get_conn()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            INSERT INTO ledger_summary_config (source_chat_id, source_group_name, source_group_code, updated_at)
            VALUES (%s, %s, %s, CURRENT_TIMESTAMP)
            ON CONFLICT (source_chat_id) DO UPDATE SET
                source_group_name = CASE
                    WHEN BTRIM(EXCLUDED.source_group_name) <> ''
                    THEN EXCLUDED.source_group_name
                    ELSE ledger_summary_config.source_group_name
                END,
                source_group_code = COALESCE(
                    NULLIF(BTRIM(ledger_summary_config.source_group_code), ''),
                    EXCLUDED.source_group_code
                ),
                updated_at = CURRENT_TIMESTAMP
            """,
            (source_chat_id, name, code),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def ledger_get_source_meta(source_chat_id: int) -> dict | None:
    conn = get_conn()
    try:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute(
            """
            SELECT source_group_code, source_group_name
            FROM ledger_summary_config
            WHERE source_chat_id = %s
            """,
            (source_chat_id,),
        )
        row = cur.fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def ledger_get_group_config(source_chat_id: int) -> dict | None:
    return ledger_get_source_meta(source_chat_id)


def ledger_daily_global_summary(day_ymd: str, exclude_summary_chat_id: int | None):
    """Tổng kết theo ngày (VN): mọi phiên đã đóng. exclude_summary_chat_id: None = không loại trừ chat nào."""
    conn = get_conn()
    try:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute(
            """
            SELECT
                s.chat_id,
                COALESCE(
                    NULLIF(MAX(c.source_group_name), ''),
                    NULLIF(MAX(s.source_chat_title), ''),
                    ('chat:' || s.chat_id::text)
                ) AS source_chat_title,
                COALESCE(NULLIF(MAX(c.source_group_code), ''), NULLIF(MAX(s.source_group_code), ''), ('N' || s.chat_id::text)) AS source_group_code,
                COUNT(*)::int AS sessions_count,
                SUM(t.total_plus)::double precision AS total_plus,
                SUM(t.total_minus)::double precision AS total_minus,
                SUM(t.total_u_plus)::double precision AS total_u_plus,
                SUM(t.total_u_minus)::double precision AS total_u_minus,
                SUM(t.entry_count)::int AS entry_count,
                SUM(t.total_plus * COALESCE(s.ckv_percent, 0) / 100.0)::double precision AS fee_received,
                AVG(COALESCE(s.ckv_percent, 0))::double precision AS avg_ckv_percent
            FROM ledger_sessions s
            INNER JOIN ledger_totals t ON t.session_id = s.id
            LEFT JOIN ledger_summary_config c ON c.source_chat_id = s.chat_id
            WHERE s.closed_at IS NOT NULL
              AND (s.closed_at AT TIME ZONE 'Asia/Ho_Chi_Minh')::date = %s::date
              AND (%s::bigint IS NULL OR s.chat_id IS DISTINCT FROM %s::bigint)
            GROUP BY s.chat_id
            ORDER BY source_chat_title ASC
            """,
            (day_ymd, exclude_summary_chat_id, exclude_summary_chat_id),
        )
        rows = [dict(r) for r in cur.fetchall()]
        if not rows:
            return rows, None
        total = {
            "total_plus": sum(float(r["total_plus"] or 0) for r in rows),
            "total_minus": sum(float(r["total_minus"] or 0) for r in rows),
            "total_u_plus": sum(float(r["total_u_plus"] or 0) for r in rows),
            "total_u_minus": sum(float(r["total_u_minus"] or 0) for r in rows),
            "entry_count": sum(int(r["entry_count"] or 0) for r in rows),
            "fee_received": sum(float(r["fee_received"] or 0) for r in rows),
        }
        return rows, total
    finally:
        conn.close()


def bank_daily_global_summary(day_ymd: str, exclude_summary_chat_id: int | None):
    """Tổng kết theo ngày cho phiên ngân hàng (sessions)."""
    conn = get_conn()
    try:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute(
            """
            SELECT
                s.chat_id,
                COALESCE(NULLIF(MAX(c.source_group_name), ''), ('chat:' || s.chat_id::text)) AS source_chat_title,
                COALESCE(NULLIF(MAX(c.source_group_code), ''), ('N' || s.chat_id::text)) AS source_group_code,
                COUNT(*)::int AS sessions_count,
                SUM(COALESCE(s.tong_vao, 0))::double precision AS total_plus,
                SUM(COALESCE(s.tong_ra, 0))::double precision AS total_minus,
                0::double precision AS total_u_plus,
                0::double precision AS total_u_minus,
                0::int AS entry_count,
                SUM(COALESCE(s.tong_vao, 0) * COALESCE(s.chiet_khau_vao, 0) / 100.0)::double precision AS fee_received,
                AVG(COALESCE(s.chiet_khau_vao, 0))::double precision AS avg_ckv_percent
            FROM sessions s
            LEFT JOIN ledger_summary_config c ON c.source_chat_id = s.chat_id
            WHERE s.close_at IS NOT NULL
              AND (s.close_at AT TIME ZONE 'Asia/Ho_Chi_Minh')::date = %s::date
              AND (%s::bigint IS NULL OR s.chat_id IS DISTINCT FROM %s::bigint)
            GROUP BY s.chat_id
            ORDER BY source_chat_title ASC
            """,
            (day_ymd, exclude_summary_chat_id, exclude_summary_chat_id),
        )
        rows = [dict(r) for r in cur.fetchall()]
        if not rows:
            return rows, None
        total = {
            "total_plus": sum(float(r["total_plus"] or 0) for r in rows),
            "total_minus": sum(float(r["total_minus"] or 0) for r in rows),
            "total_u_plus": 0.0,
            "total_u_minus": 0.0,
            "entry_count": 0,
            "fee_received": sum(float(r["fee_received"] or 0) for r in rows),
        }
        return rows, total
    finally:
        conn.close()


def ledger_range_global_summary(from_ts: datetime, to_ts: datetime, exclude_summary_chat_id: int | None):
    conn = get_conn()
    try:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute(
            """
            SELECT
                s.chat_id,
                COALESCE(NULLIF(MAX(c.source_group_name), ''), NULLIF(MAX(s.source_chat_title), ''), ('chat:' || s.chat_id::text)) AS source_chat_title,
                COALESCE(NULLIF(MAX(c.source_group_code), ''), NULLIF(MAX(s.source_group_code), ''), ('N' || s.chat_id::text)) AS source_group_code,
                COUNT(*)::int AS sessions_count,
                SUM(t.total_plus)::double precision AS total_plus,
                SUM(t.total_minus)::double precision AS total_minus,
                SUM(t.total_u_plus)::double precision AS total_u_plus,
                SUM(t.total_u_minus)::double precision AS total_u_minus,
                SUM(t.entry_count)::int AS entry_count,
                SUM(t.total_plus * COALESCE(s.ckv_percent, 0) / 100.0)::double precision AS fee_received,
                AVG(COALESCE(s.ckv_percent, 0))::double precision AS avg_ckv_percent
            FROM ledger_sessions s
            INNER JOIN ledger_totals t ON t.session_id = s.id
            LEFT JOIN ledger_summary_config c ON c.source_chat_id = s.chat_id
            WHERE s.closed_at IS NOT NULL
              AND s.closed_at >= %s
              AND s.closed_at < %s
              AND (%s::bigint IS NULL OR s.chat_id IS DISTINCT FROM %s::bigint)
            GROUP BY s.chat_id
            ORDER BY source_chat_title ASC
            """,
            (from_ts, to_ts, exclude_summary_chat_id, exclude_summary_chat_id),
        )
        rows = [dict(r) for r in cur.fetchall()]
        if not rows:
            return rows, None
        total = {
            "total_plus": sum(float(r["total_plus"] or 0) for r in rows),
            "total_minus": sum(float(r["total_minus"] or 0) for r in rows),
            "total_u_plus": sum(float(r["total_u_plus"] or 0) for r in rows),
            "total_u_minus": sum(float(r["total_u_minus"] or 0) for r in rows),
            "entry_count": sum(int(r["entry_count"] or 0) for r in rows),
            "fee_received": sum(float(r["fee_received"] or 0) for r in rows),
        }
        return rows, total
    finally:
        conn.close()


def bank_range_global_summary(from_ts: datetime, to_ts: datetime, exclude_summary_chat_id: int | None):
    conn = get_conn()
    try:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute(
            """
            SELECT
                s.chat_id,
                COALESCE(NULLIF(MAX(c.source_group_name), ''), ('chat:' || s.chat_id::text)) AS source_chat_title,
                COALESCE(NULLIF(MAX(c.source_group_code), ''), ('N' || s.chat_id::text)) AS source_group_code,
                COUNT(*)::int AS sessions_count,
                SUM(COALESCE(s.tong_vao, 0))::double precision AS total_plus,
                SUM(COALESCE(s.tong_ra, 0))::double precision AS total_minus,
                0::double precision AS total_u_plus,
                0::double precision AS total_u_minus,
                0::int AS entry_count,
                SUM(COALESCE(s.tong_vao, 0) * COALESCE(s.chiet_khau_vao, 0) / 100.0)::double precision AS fee_received,
                AVG(COALESCE(s.chiet_khau_vao, 0))::double precision AS avg_ckv_percent
            FROM sessions s
            LEFT JOIN ledger_summary_config c ON c.source_chat_id = s.chat_id
            WHERE s.close_at IS NOT NULL
              AND s.close_at >= %s
              AND s.close_at < %s
              AND (%s::bigint IS NULL OR s.chat_id IS DISTINCT FROM %s::bigint)
            GROUP BY s.chat_id
            ORDER BY source_chat_title ASC
            """,
            (from_ts, to_ts, exclude_summary_chat_id, exclude_summary_chat_id),
        )
        rows = [dict(r) for r in cur.fetchall()]
        if not rows:
            return rows, None
        total = {
            "total_plus": sum(float(r["total_plus"] or 0) for r in rows),
            "total_minus": sum(float(r["total_minus"] or 0) for r in rows),
            "total_u_plus": 0.0,
            "total_u_minus": 0.0,
            "entry_count": 0,
            "fee_received": sum(float(r["fee_received"] or 0) for r in rows),
        }
        return rows, total
    finally:
        conn.close()


def ledger_list_open_sessions_global(exclude_summary_chat_id: int | None) -> list[dict]:
    conn = get_conn()
    try:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute(
            """
            SELECT
                s.id AS session_id,
                s.chat_id,
                COALESCE(NULLIF(s.source_group_code, ''), 'N' || s.chat_id::text) AS source_group_code,
                COALESCE(NULLIF(s.source_chat_title, ''), 'chat:' || s.chat_id::text) AS source_chat_title,
                s.ckv_percent,
                s.opened_at
            FROM ledger_sessions s
            WHERE s.closed_at IS NULL
              AND (%s::bigint IS NULL OR s.chat_id IS DISTINCT FROM %s::bigint)
            ORDER BY s.opened_at ASC
            """,
            (exclude_summary_chat_id, exclude_summary_chat_id),
        )
        return [dict(r) for r in cur.fetchall()]
    finally:
        conn.close()


def ledger_sessions_today_global(exclude_summary_chat_id: int | None) -> list[dict]:
    """Phiên có mở hoặc đóng trong ngày theo giờ VN (rút gọn)."""
    conn = get_conn()
    try:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute(
            """
            SELECT
                s.id AS session_id,
                s.chat_id,
                COALESCE(NULLIF(s.source_group_code, ''), 'N' || s.chat_id::text) AS source_group_code,
                COALESCE(NULLIF(s.source_chat_title, ''), 'chat:' || s.chat_id::text) AS source_chat_title,
                s.closed_at IS NULL AS is_open,
                s.ckv_percent,
                t.total_plus AS doanh_thu_chua_ck,
                (t.total_plus * (100.0 - COALESCE(s.ckv_percent, 0)) / 100.0) AS doanh_thu_sau_ck,
                s.opened_at,
                s.closed_at
            FROM ledger_sessions s
            LEFT JOIN ledger_totals t ON t.session_id = s.id
            WHERE (%s::bigint IS NULL OR s.chat_id IS DISTINCT FROM %s::bigint)
              AND (
                (s.opened_at AT TIME ZONE 'Asia/Ho_Chi_Minh')::date =
                  (CURRENT_TIMESTAMP AT TIME ZONE 'Asia/Ho_Chi_Minh')::date
                OR (
                  s.closed_at IS NOT NULL
                  AND (s.closed_at AT TIME ZONE 'Asia/Ho_Chi_Minh')::date =
                    (CURRENT_TIMESTAMP AT TIME ZONE 'Asia/Ho_Chi_Minh')::date
                )
              )
            ORDER BY s.opened_at DESC
            LIMIT 80
            """,
            (exclude_summary_chat_id, exclude_summary_chat_id),
        )
        return [dict(r) for r in cur.fetchall()]
    finally:
        conn.close()


def bank_sessions_today_global(exclude_summary_chat_id: int | None) -> list[dict]:
    """Phiên ngân hàng (sessions) mở/đóng trong ngày theo giờ VN."""
    conn = get_conn()
    try:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute(
            """
            SELECT
                s.id AS session_id,
                s.chat_id,
                COALESCE(NULLIF(MAX(c.source_group_name), ''), ('chat:' || s.chat_id::text)) AS source_chat_title,
                s.close_at IS NULL AS is_open,
                COALESCE(s.chiet_khau_vao, 0) AS ckv_percent,
                COALESCE(s.tong_vao, 0) AS doanh_thu_chua_ck,
                (COALESCE(s.tong_vao, 0) * (100.0 - COALESCE(s.chiet_khau_vao, 0)) / 100.0) AS doanh_thu_sau_ck,
                s.created_at AS opened_at,
                s.close_at AS closed_at
            FROM sessions s
            LEFT JOIN ledger_summary_config c ON c.source_chat_id = s.chat_id
            WHERE (%s::bigint IS NULL OR s.chat_id IS DISTINCT FROM %s::bigint)
              AND (
                (s.created_at AT TIME ZONE 'Asia/Ho_Chi_Minh')::date =
                  (CURRENT_TIMESTAMP AT TIME ZONE 'Asia/Ho_Chi_Minh')::date
                OR (
                  s.close_at IS NOT NULL
                  AND (s.close_at AT TIME ZONE 'Asia/Ho_Chi_Minh')::date =
                    (CURRENT_TIMESTAMP AT TIME ZONE 'Asia/Ho_Chi_Minh')::date
                )
              )
            GROUP BY s.id
            ORDER BY s.created_at DESC
            LIMIT 120
            """,
            (exclude_summary_chat_id, exclude_summary_chat_id),
        )
        return [dict(r) for r in cur.fetchall()]
    finally:
        conn.close()


def ledger_sessions_closed_on_day_detail(day_ymd: str, exclude_summary_chat_id: int | None) -> list[dict]:
    """Các phiên đã đóng trong ngày (theo closed_at giờ VN), kèm tổng."""
    conn = get_conn()
    try:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute(
            """
            SELECT
                s.id AS session_id,
                s.chat_id,
                COALESCE(NULLIF(s.source_group_code, ''), 'N' || s.chat_id::text) AS source_group_code,
                COALESCE(NULLIF(s.source_chat_title, ''), 'chat:' || s.chat_id::text) AS source_chat_title,
                s.ckv_percent,
                s.opened_at,
                s.closed_at,
                t.total_plus,
                t.total_minus,
                t.total_u_plus,
                t.total_u_minus,
                t.entry_count
            FROM ledger_sessions s
            INNER JOIN ledger_totals t ON t.session_id = s.id
            WHERE s.closed_at IS NOT NULL
              AND (s.closed_at AT TIME ZONE 'Asia/Ho_Chi_Minh')::date = %s::date
              AND (%s::bigint IS NULL OR s.chat_id IS DISTINCT FROM %s::bigint)
            ORDER BY s.closed_at ASC
            """,
            (day_ymd, exclude_summary_chat_id, exclude_summary_chat_id),
        )
        return [dict(r) for r in cur.fetchall()]
    finally:
        conn.close()


def bank_sessions_closed_on_day_detail(day_ymd: str, exclude_summary_chat_id: int | None) -> list[dict]:
    """Chi tiết phiên ngân hàng đã đóng trong ngày (theo close_at giờ VN)."""
    conn = get_conn()
    try:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute(
            """
            SELECT
                s.id AS session_id,
                s.chat_id,
                COALESCE(NULLIF(MAX(c.source_group_code), ''), ('N' || s.chat_id::text)) AS source_group_code,
                COALESCE(NULLIF(MAX(c.source_group_name), ''), ('chat:' || s.chat_id::text)) AS source_chat_title,
                COALESCE(s.chiet_khau_vao, 0) AS ckv_percent,
                s.created_at AS opened_at,
                s.close_at AS closed_at,
                COALESCE(s.tong_vao, 0) AS total_plus,
                COALESCE(s.tong_ra, 0) AS total_minus,
                0::double precision AS total_u_plus,
                0::double precision AS total_u_minus,
                0::int AS entry_count
            FROM sessions s
            LEFT JOIN ledger_summary_config c ON c.source_chat_id = s.chat_id
            WHERE s.close_at IS NOT NULL
              AND (s.close_at AT TIME ZONE 'Asia/Ho_Chi_Minh')::date = %s::date
              AND (%s::bigint IS NULL OR s.chat_id IS DISTINCT FROM %s::bigint)
            GROUP BY s.id
            ORDER BY s.close_at ASC
            """,
            (day_ymd, exclude_summary_chat_id, exclude_summary_chat_id),
        )
        return [dict(r) for r in cur.fetchall()]
    finally:
        conn.close()


def ledger_sessions_closed_in_range_detail(from_ts: datetime, to_ts: datetime, exclude_summary_chat_id: int | None) -> list[dict]:
    conn = get_conn()
    try:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute(
            """
            SELECT
                s.id AS session_id,
                s.chat_id,
                COALESCE(NULLIF(s.source_group_code, ''), 'N' || s.chat_id::text) AS source_group_code,
                COALESCE(NULLIF(s.source_chat_title, ''), 'chat:' || s.chat_id::text) AS source_chat_title,
                s.ckv_percent,
                s.opened_at,
                s.closed_at,
                t.total_plus,
                t.total_minus,
                t.total_u_plus,
                t.total_u_minus,
                t.entry_count
            FROM ledger_sessions s
            INNER JOIN ledger_totals t ON t.session_id = s.id
            WHERE s.closed_at IS NOT NULL
              AND s.closed_at >= %s
              AND s.closed_at < %s
              AND (%s::bigint IS NULL OR s.chat_id IS DISTINCT FROM %s::bigint)
            ORDER BY s.closed_at ASC
            """,
            (from_ts, to_ts, exclude_summary_chat_id, exclude_summary_chat_id),
        )
        return [dict(r) for r in cur.fetchall()]
    finally:
        conn.close()


def bank_sessions_closed_in_range_detail(from_ts: datetime, to_ts: datetime, exclude_summary_chat_id: int | None) -> list[dict]:
    conn = get_conn()
    try:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute(
            """
            SELECT
                s.id AS session_id,
                s.chat_id,
                COALESCE(NULLIF(MAX(c.source_group_code), ''), ('N' || s.chat_id::text)) AS source_group_code,
                COALESCE(NULLIF(MAX(c.source_group_name), ''), ('chat:' || s.chat_id::text)) AS source_chat_title,
                COALESCE(s.chiet_khau_vao, 0) AS ckv_percent,
                s.created_at AS opened_at,
                s.close_at AS closed_at,
                COALESCE(s.tong_vao, 0) AS total_plus,
                COALESCE(s.tong_ra, 0) AS total_minus,
                0::double precision AS total_u_plus,
                0::double precision AS total_u_minus,
                0::int AS entry_count
            FROM sessions s
            LEFT JOIN ledger_summary_config c ON c.source_chat_id = s.chat_id
            WHERE s.close_at IS NOT NULL
              AND s.close_at >= %s
              AND s.close_at < %s
              AND (%s::bigint IS NULL OR s.chat_id IS DISTINCT FROM %s::bigint)
            GROUP BY s.id
            ORDER BY s.close_at ASC
            """,
            (from_ts, to_ts, exclude_summary_chat_id, exclude_summary_chat_id),
        )
        return [dict(r) for r in cur.fetchall()]
    finally:
        conn.close()


def ledger_insert_tongket_history(
    day_ymd: str,
    period_key: str,
    period_label: str,
    period_from: datetime | None,
    period_to: datetime | None,
    summary_chat_id: int,
    issued_by_user_id: int | None,
    issued_by_username: str | None,
    note: str,
    totals: dict,
    per_group: list,
    sessions: list,
) -> int:
    conn = get_conn()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            INSERT INTO ledger_tongket_history (
                day_ymd, period_key, period_label, period_from, period_to,
                summary_chat_id, issued_by_user_id, issued_by_username,
                note, totals_json, per_group_json, sessions_json
            )
            VALUES (
                %s::date, %s, %s, %s, %s, %s, %s, %s, %s,
                %s::jsonb, %s::jsonb, %s::jsonb
            )
            ON CONFLICT (period_key)
            DO UPDATE SET
                summary_at = CURRENT_TIMESTAMP,
                day_ymd = EXCLUDED.day_ymd,
                period_label = EXCLUDED.period_label,
                period_from = EXCLUDED.period_from,
                period_to = EXCLUDED.period_to,
                summary_chat_id = EXCLUDED.summary_chat_id,
                issued_by_user_id = EXCLUDED.issued_by_user_id,
                issued_by_username = EXCLUDED.issued_by_username,
                note = EXCLUDED.note,
                totals_json = EXCLUDED.totals_json,
                per_group_json = EXCLUDED.per_group_json,
                sessions_json = EXCLUDED.sessions_json
            RETURNING id
            """,
            (
                day_ymd,
                period_key,
                period_label,
                period_from,
                period_to,
                summary_chat_id,
                issued_by_user_id,
                issued_by_username,
                note,
                json.dumps(totals, ensure_ascii=False, default=str),
                json.dumps(per_group, ensure_ascii=False, default=str),
                json.dumps(sessions, ensure_ascii=False, default=str),
            ),
        )
        hid = cur.fetchone()[0]
        conn.commit()
        return int(hid)
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def ledger_update_tongket_history_note(history_id: int, note: str) -> bool:
    conn = get_conn()
    cur = conn.cursor()
    try:
        cur.execute(
            "UPDATE ledger_tongket_history SET note = %s WHERE id = %s RETURNING id",
            (note, int(history_id)),
        )
        row = cur.fetchone()
        conn.commit()
        return row is not None
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def ledger_tongket_history_list(limit: int = 12) -> list[dict]:
    conn = get_conn()
    try:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute(
            """
            SELECT id, day_ymd, summary_at, summary_chat_id,
                   period_key, period_label, period_from, period_to,
                   issued_by_user_id, issued_by_username, note, totals_json
            FROM ledger_tongket_history
            ORDER BY summary_at DESC
            LIMIT %s
            """,
            (max(1, min(limit, 50)),),
        )
        return [dict(r) for r in cur.fetchall()]
    finally:
        conn.close()


def ledger_tongket_history_page(limit: int = 8, offset: int = 0) -> list[dict]:
    conn = get_conn()
    try:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute(
            """
            SELECT id, day_ymd, summary_at, summary_chat_id,
                   period_key, period_label, period_from, period_to,
                   issued_by_user_id, issued_by_username, note, totals_json
            FROM ledger_tongket_history
            ORDER BY summary_at DESC
            LIMIT %s OFFSET %s
            """,
            (max(1, min(limit, 50)), max(0, int(offset))),
        )
        return [dict(r) for r in cur.fetchall()]
    finally:
        conn.close()


def ledger_delete_tongket_history_by_id(history_id: int) -> bool:
    conn = get_conn()
    cur = conn.cursor()
    try:
        cur.execute("DELETE FROM ledger_tongket_history WHERE id = %s RETURNING id", (history_id,))
        row = cur.fetchone()
        conn.commit()
        return row is not None
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def ledger_delete_session_by_id(session_id: int) -> bool:
    conn = get_conn()
    cur = conn.cursor()
    try:
        cur.execute("DELETE FROM ledger_sessions WHERE id = %s RETURNING id", (session_id,))
        row = cur.fetchone()
        conn.commit()
        return row is not None
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def ledger_apply_entries_atomic(chat_id: int, user_id: int, items: list[tuple[str, str, float]]):
    """
    Một transaction: mỗi phần tử (entry_type, raw_line, amount).
    entry_type ∈ plus, minus, u_plus, u_minus; amount > 0.
    Trả về (session_id, totals_dict) hoặc (None, None) nếu không có phiên mở.
    """
    if not items:
        return None, None
    for typ, _raw, amt in items:
        if typ not in _LEDGER_COL or amt <= 0:
            raise ValueError("invalid entry")

    conn = get_conn()
    cur = conn.cursor(cursor_factory=RealDictCursor)
    try:
        cur.execute(
            "SELECT id FROM ledger_sessions WHERE chat_id = %s AND closed_at IS NULL FOR UPDATE",
            (chat_id,),
        )
        row = cur.fetchone()
        if not row:
            conn.rollback()
            return None, None
        sid = row["id"]

        for typ, raw_line, amt in items:
            cur.execute(
                """
                INSERT INTO ledger_entries (session_id, user_id, entry_type, amount, raw_line)
                VALUES (%s, %s, %s, %s, %s)
                """,
                (sid, user_id, typ, amt, raw_line),
            )
            col = _LEDGER_COL[typ]
            cur.execute(
                f"""
                UPDATE ledger_totals
                SET "{col}" = "{col}" + %s,
                    entry_count = entry_count + 1,
                    updated_at = CURRENT_TIMESTAMP
                WHERE session_id = %s
                """,
                (amt, sid),
            )

        cur.execute(
            """
            SELECT total_plus, total_minus, total_u_plus, total_u_minus, entry_count
            FROM ledger_totals WHERE session_id = %s
            """,
            (sid,),
        )
        totals = dict(cur.fetchone())
        conn.commit()
        return sid, totals
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def fetch_usernames_by_ids(user_ids):
    """Một query cho nhiều user_id → {id: username}."""
    ids = []
    for i in user_ids:
        if i is None:
            continue
        try:
            ids.append(int(i))
        except (TypeError, ValueError):
            continue
    ids = list(set(ids))
    if not ids:
        return {}
    conn = get_conn()
    try:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute('SELECT id, username FROM "users" WHERE id = ANY(%s)', (ids,))
        rows = cur.fetchall()
        return {int(r["id"]): (r.get("username") or "Unknown") for r in rows}
    finally:
        conn.close()


def compute_session_totals(session_id):
    """
    Tính tổng phiên trên PostgreSQL (một round-trip, không đọc toàn bộ bảng vào Python).
    Cập nhật tong_vao, tong_ra, doanh_thu; trả về dict giống logic Session.calc cũ hoặc None nếu không có phiên.
    """
    conn = get_conn()
    try:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute(
            """
            WITH s AS (
                SELECT id, chiet_khau_vao, chiet_khau_ra, chiet_khau, ti_gia
                FROM "sessions"
                WHERE id = %s
            )
            SELECT
                s.id,
                s.chiet_khau_vao,
                s.chiet_khau_ra,
                s.chiet_khau,
                s.ti_gia,
                COALESCE(a.tong_vao, 0)::double precision AS tong_vao,
                COALESCE(a.tong_ra, 0)::double precision AS tong_ra,
                COALESCE(a.usdt_vao, 0)::double precision AS usdt_vao,
                COALESCE(a.usdt_ra, 0)::double precision AS usdt_ra,
                COALESCE(a.real_tong_vao, 0)::double precision AS real_tong_vao,
                COALESCE(a.tong_ra_sau_ckr, 0)::double precision AS tong_ra_sau_ckr,
                COALESCE(a.tong_vao_usdt_vnd, 0)::double precision AS tong_vao_usdt_vnd,
                COALESCE(a.tong_ra_usdt_vnd, 0)::double precision AS tong_ra_usdt_vnd
            FROM s
            LEFT JOIN (
                SELECT
                    t.session_id,
                    SUM(CASE WHEN t.type = 'income' AND t.currency = 'vnd' THEN t.amount ELSE 0 END) AS tong_vao,
                    SUM(CASE WHEN t.type = 'expense' AND t.currency = 'vnd' THEN t.amount ELSE 0 END) AS tong_ra,
                    SUM(CASE WHEN t.type = 'income' AND t.currency = 'usdt' THEN t.amount ELSE 0 END) AS usdt_vao,
                    SUM(CASE WHEN t.type = 'expense' AND t.currency = 'usdt' THEN t.amount ELSE 0 END) AS usdt_ra,
                    SUM(
                        CASE WHEN t.type = 'income' AND t.currency = 'vnd' THEN
                            t.amount * (100.0 - COALESCE(t.chiet_khau_vao, s.chiet_khau_vao, s.chiet_khau, 0)) / 100.0
                        ELSE 0 END
                    ) AS real_tong_vao,
                    SUM(
                        CASE WHEN t.type = 'expense' AND t.currency = 'vnd' THEN
                            t.amount * (100.0 + COALESCE(t.chiet_khau_ra, s.chiet_khau_ra, 0)) / 100.0
                        ELSE 0 END
                    ) AS tong_ra_sau_ckr,
                    SUM(
                        CASE WHEN t.type = 'income' AND t.currency = 'vnd' THEN
                            (t.amount * (100.0 - COALESCE(t.chiet_khau_vao, s.chiet_khau_vao, s.chiet_khau, 0)) / 100.0)
                            / GREATEST(
                                COALESCE(NULLIF(t.ti_gia, 0), NULLIF(s.ti_gia, 0), 1)::double precision,
                                1
                            )
                        ELSE 0 END
                    ) AS tong_vao_usdt_vnd,
                    SUM(
                        CASE WHEN t.type = 'expense' AND t.currency = 'vnd' THEN
                            (t.amount * (100.0 + COALESCE(t.chiet_khau_ra, s.chiet_khau_ra, 0)) / 100.0)
                            / GREATEST(
                                COALESCE(NULLIF(t.ti_gia, 0), NULLIF(s.ti_gia, 0), 1)::double precision,
                                1
                            )
                        ELSE 0 END
                    ) AS tong_ra_usdt_vnd
                FROM "transactions" t
                INNER JOIN s ON s.id = t.session_id
                GROUP BY t.session_id
            ) a ON a.session_id = s.id
            """,
            (session_id,),
        )
        row = cur.fetchone()
        if not row:
            return None

        tong_vao = float(row["tong_vao"])
        tong_ra = float(row["tong_ra"])
        usdt_vao = float(row["usdt_vao"])
        usdt_ra = float(row["usdt_ra"])
        real_tong_vao = float(row["real_tong_vao"])
        tong_ra_sau_ckr = float(row["tong_ra_sau_ckr"])
        tong_vao_usdt_vnd = float(row["tong_vao_usdt_vnd"])
        tong_ra_usdt_vnd = float(row["tong_ra_usdt_vnd"])

        doanh_thu_usdt = tong_vao_usdt_vnd - tong_ra_usdt_vnd
        u_da_thanh_toan = usdt_ra
        # Còn lại (U): chỉ u+ / u- trực tiếp — không gộp chênh VND (dù tổng vào > ra hay phần chênh âm).
        con_lai_u = usdt_vao - usdt_ra
        doanh_thu_vnd_chua_ti_gia = real_tong_vao - tong_ra_sau_ckr

        ti_raw = row["ti_gia"]
        session_ti_gia = float(ti_raw) if ti_raw not in (None, 0) else 1.0
        if session_ti_gia == 0:
            session_ti_gia = 1.0
        doanh_thu_vnd = doanh_thu_usdt * session_ti_gia

        ckv_src = row.get("chiet_khau_vao")
        if ckv_src is None:
            ckv_src = row.get("chiet_khau")
        ckv = float(ckv_src or 0)
        ckr = float(row.get("chiet_khau_ra") or 0)

        cur.execute(
            """
            UPDATE "sessions"
            SET "tong_vao" = %s, "tong_ra" = %s, "doanh_thu" = %s
            WHERE id = %s
            """,
            (tong_vao, tong_ra, doanh_thu_usdt, session_id),
        )
        conn.commit()

        return {
            "tong_vao": tong_vao,
            "tong_ra": tong_ra,
            "usdt_vao": usdt_vao,
            "usdt_ra": usdt_ra,
            "tong_vao_usdt_vnd": tong_vao_usdt_vnd,
            "tong_ra_usdt_vnd": tong_ra_usdt_vnd,
            "tong_vao_usdt": tong_vao_usdt_vnd,
            "tong_ra_usdt": tong_ra_usdt_vnd,
            "doanh_thu_usdt": doanh_thu_usdt,
            "doanh_thu_vnd": doanh_thu_vnd,
            "doanh_thu_vnd_chua_ti_gia": doanh_thu_vnd_chua_ti_gia,
            "real_tong_vao": real_tong_vao,
            "u_da_thanh_toan": u_da_thanh_toan,
            "con_lai_u": con_lai_u,
            "chiet_khau_vao": ckv,
            "chiet_khau_ra": ckr,
            "ti_gia": session_ti_gia,
        }
    finally:
        conn.close()


def load_transactions_for_display(session_id, max_lines=None):
    """
    Tải giao dịch để hiển thị. Nếu max_lines > 0 và tổng số dòng > max_lines, chỉ đọc N dòng mới nhất.
    Tránh COUNT khi phiên có ≤ max_lines giao dịch (chỉ 1 query).
    Trả về (list[dict], hidden_count).
    """
    conn = get_conn()
    try:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        if max_lines is None or max_lines <= 0:
            cur.execute(
                """
                SELECT * FROM "transactions"
                WHERE "session_id" = %s
                ORDER BY "created_at" ASC, "id" ASC
                """,
                (session_id,),
            )
            return [dict(r) for r in cur.fetchall()], 0

        cur.execute(
            """
            SELECT * FROM "transactions"
            WHERE "session_id" = %s
            ORDER BY "created_at" DESC, "id" DESC
            LIMIT %s
            """,
            (session_id, max_lines),
        )
        chunk = [dict(r) for r in cur.fetchall()]
        if len(chunk) < max_lines:
            chunk.reverse()
            return chunk, 0

        cur.execute(
            'SELECT COUNT(*)::int AS c FROM "transactions" WHERE "session_id" = %s',
            (session_id,),
        )
        total = cur.fetchone()["c"]
        chunk.reverse()
        hidden = max(0, total - max_lines)
        return chunk, hidden
    finally:
        conn.close()


# =========================
# MINI ORM GIỐNG LARAVEL DB
# =========================
class DB:
    def __init__(self, table):
        self.table = table
        self._where = []
        self._params = []
        self._order = ""
        self._limit = ""

    @staticmethod
    def table(name):
        """Khởi tạo DB với tên bảng"""
        return DB(name)

    @staticmethod
    def raw(value):
        """Trả về giá trị SQL không escape"""
        return {"__raw__": value}

    def where(self, column, operator=None, value=None):
        if value is None:
            value = operator
            operator = "="

        if value is None:
            self._where.append(f'"{column}" IS NULL')
        elif isinstance(value, dict) and "__raw__" in value:
            self._where.append(f'"{column}" {operator} {value["__raw__"]}')
        else:
            self._where.append(f'"{column}" {operator} %s')
            self._params.append(value)
        return self

    def where_null(self, column):
        self._where.append(f'"{column}" IS NULL')
        return self

    def where_not_null(self, column):
        self._where.append(f'"{column}" IS NOT NULL')
        return self

    def order_by(self, column, direction="ASC"):
        self._order = f' ORDER BY "{column}" {direction.upper()}'
        return self

    def limit(self, n):
        self._limit = f" LIMIT {n}"
        return self

    def first(self):
        sql = f'SELECT * FROM "{self.table}"'
        if self._where:
            sql += " WHERE " + " AND ".join(self._where)
        sql += self._order
        sql += " LIMIT 1"

        conn = get_conn()
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute(sql, self._params)
        row = cur.fetchone()
        conn.close()
        self._reset()
        return dict(row) if row else None

    def get(self):
        sql = f'SELECT * FROM "{self.table}"'
        if self._where:
            sql += " WHERE " + " AND ".join(self._where)
        sql += self._order
        sql += self._limit

        conn = get_conn()
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute(sql, self._params)
        rows = cur.fetchall()
        conn.close()
        self._reset()
        return [dict(row) for row in rows]

    def all(self):
        conn = get_conn()
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute(f'SELECT * FROM "{self.table}"')
        rows = cur.fetchall()
        conn.close()
        return [dict(row) for row in rows]

    def find(self, id):
        return self.where("id", id).first()

    def exists(self):
        sql = f'SELECT 1 FROM "{self.table}"'
        if self._where:
            sql += " WHERE " + " AND ".join(self._where)
        sql += " LIMIT 1"

        conn = get_conn()
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute(sql, self._params)
        exists = cur.fetchone() is not None
        conn.close()
        self._reset()
        return exists

    def count(self):
        sql = f'SELECT COUNT(*) as total FROM "{self.table}"'
        if self._where:
            sql += " WHERE " + " AND ".join(self._where)

        conn = get_conn()
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute(sql, self._params)
        count = cur.fetchone()["total"]
        conn.close()
        self._reset()
        return count

    def insert(self, data):
        keys = ", ".join([f'"{k}"' for k in data.keys()])
        placeholders = ", ".join(["%s"] * len(data))
        values = tuple(data.values())
        sql = f'INSERT INTO "{self.table}" ({keys}) VALUES ({placeholders}) RETURNING id'

        conn = get_conn()
        cur = conn.cursor()
        cur.execute(sql, values)
        last_id = cur.fetchone()[0]
        conn.commit()
        conn.close()
        return last_id

    def update(self, data):
        data["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        set_clause = []
        values = []
        for k, v in data.items():
            if isinstance(v, dict) and "__raw__" in v:
                set_clause.append(f'"{k}" = {v["__raw__"]}')
            else:
                set_clause.append(f'"{k}" = %s')
                values.append(v)

        sql = f'UPDATE "{self.table}" SET {", ".join(set_clause)}'
        if self._where:
            sql += " WHERE " + " AND ".join(self._where)

        params = values + self._params
        conn = get_conn()
        cur = conn.cursor()
        cur.execute(sql, params)
        conn.commit()
        affected = cur.rowcount
        conn.close()
        self._reset()
        return affected

    def delete(self):
        sql = f'DELETE FROM "{self.table}"'
        if self._where:
            sql += " WHERE " + " AND ".join(self._where)

        conn = get_conn()
        cur = conn.cursor()
        cur.execute(sql, self._params)
        conn.commit()
        affected = cur.rowcount
        conn.close()
        self._reset()
        return affected

    def first_or_create(self, where_data, create_data=None):
        for k, v in where_data.items():
            self = self.where(k, v)
        record = self.first()
        if record:
            return record
        create_data = create_data or where_data
        new_id = DB.table(self.table).insert(create_data)
        return DB.table(self.table).find(new_id)

    def _reset(self):
        self._where = []
        self._params = []
        self._order = ""
        self._limit = ""
