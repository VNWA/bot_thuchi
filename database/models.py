import psycopg2
from psycopg2.extras import RealDictCursor
from datetime import datetime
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

    # === Admins ===
    cur.execute("""
        CREATE TABLE IF NOT EXISTS admins (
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

    conn.commit()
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
