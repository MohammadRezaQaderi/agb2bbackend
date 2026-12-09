"""
Helpers for creating and dropping SQL Server tables that power the KS backend.

Usage:
    python helper/db/db_creator.py
"""
from __future__ import annotations

import argparse
import os
import sys
from typing import Iterable, Sequence

import pyodbc

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from config import DB_DATABASE, DB_DRIVER, DB_PWD, DB_SERVER, DB_TRUST_CERT, DB_UID

TABLE_DEFINITIONS = {
    "users": """
        CREATE TABLE users (
            user_id INT IDENTITY(1, 1) PRIMARY KEY,
            phone NVARCHAR(12) NOT NULL,
            password NVARCHAR(255) NOT NULL,
            role NVARCHAR(100) NULL,
            created_time DATETIME DEFAULT GETDATE(),
            edited_time DATETIME DEFAULT GETDATE(),
            CONSTRAINT uq_users_phone UNIQUE (phone)
        )
    """,
    "ins": """
        CREATE TABLE ins (
            ins_id INT IDENTITY(1, 1) NOT NULL,
            user_id INT PRIMARY KEY,
            name NVARCHAR(100),
            logo VARCHAR(MAX),
            verify INT DEFAULT 0,
            created_time DATETIME DEFAULT GETDATE(),
            edited_time DATETIME DEFAULT GETDATE(),
            CONSTRAINT fk_ins_user FOREIGN KEY (user_id) REFERENCES users(user_id)
        )
    """,
    "sch": """
        CREATE TABLE sch (
            sch_id INT IDENTITY(1, 1) NOT NULL,
            user_id INT PRIMARY KEY,
            name NVARCHAR(100),
            logo VARCHAR(MAX),
            verify INT DEFAULT 0,
            created_time DATETIME DEFAULT GETDATE(),
            edited_time DATETIME DEFAULT GETDATE(),
            CONSTRAINT fk_sch_user FOREIGN KEY (user_id) REFERENCES users(user_id)
        )
    """,
    "ocon": """
        CREATE TABLE ocon (
            ocon_id INT IDENTITY(1, 1) NOT NULL,
            user_id INT PRIMARY KEY,
            first_name NVARCHAR(50),
            last_name NVARCHAR(50),
            logo VARCHAR(MAX),
            sex INT DEFAULT 1,
            verify INT DEFAULT 0,
            created_time DATETIME DEFAULT GETDATE(),
            edited_time DATETIME DEFAULT GETDATE(),
            CONSTRAINT fk_ocon_user FOREIGN KEY (user_id) REFERENCES users(user_id)
        )
    """,
    "con": """
        CREATE TABLE con (
            con_id INT IDENTITY(1, 1) NOT NULL,
            user_id INT PRIMARY KEY,
            first_name NVARCHAR(50),
            last_name NVARCHAR(50),
            sex INT DEFAULT 1,
            owner_user_id INT,
            editor_id INT,
            created_time DATETIME DEFAULT GETDATE(),
            edited_time DATETIME DEFAULT GETDATE(),
            CONSTRAINT fk_con_user FOREIGN KEY (user_id) REFERENCES users(user_id),
            CONSTRAINT fk_con_owner_user FOREIGN KEY (owner_user_id) REFERENCES users(user_id)
        )
    """,
    "stu": """
        CREATE TABLE stu (
            stu_id INT IDENTITY(1, 1) NOT NULL,
            user_id INT PRIMARY KEY,
            first_name NVARCHAR(50),
            last_name NVARCHAR(50),
            sex INT,
            city NVARCHAR(100),
            access NVARCHAR(MAX) DEFAULT '{}',
            comment NVARCHAR(MAX),
            birth_date NVARCHAR(4),
            education_level NVARCHAR(10),
            education_field NVARCHAR(30),
            is_archived BIT NOT NULL DEFAULT 0,
            archived_at DATETIME,
            archived_by INT,
            owner_user_id INT,
            consultant_user_id INT,
            adder_id INT,
            editor_id INT,
            created_time DATETIME DEFAULT GETDATE(),
            edited_time DATETIME DEFAULT GETDATE(),
            CONSTRAINT fk_stu_user FOREIGN KEY (user_id) REFERENCES users(user_id),
            CONSTRAINT fk_stu_owner_user FOREIGN KEY (owner_user_id) REFERENCES users(user_id),
            CONSTRAINT fk_stu_consultant_user FOREIGN KEY (consultant_user_id) REFERENCES users(user_id)
        )
    """,
    "setting": """
        CREATE TABLE setting (
            setting_id INT IDENTITY(1, 1) PRIMARY KEY,
            user_id INT,
            package_name VARCHAR(25) NOT NULL,
            description NVARCHAR(MAX),
            voice NVARCHAR(MAX),
            quiz_id INT,
            editor_id INT,
            created_time DATETIME DEFAULT GETDATE(),
            edited_time DATETIME DEFAULT GETDATE(),
            CONSTRAINT uq_setting_user_package_quiz UNIQUE (user_id, package_name, quiz_id)
        )
    """,
    "capacity": """
        CREATE TABLE capacity (
            capacity_id INT IDENTITY(1, 1) PRIMARY KEY,
            user_id INT,
            created_time DATETIME DEFAULT GETDATE(),
            edited_time DATETIME DEFAULT GETDATE(),
            CONSTRAINT fk_capacity_user FOREIGN KEY (user_id) REFERENCES users(user_id)
        )
    """,
    "capacity_package": """
        CREATE TABLE capacity_package (
            capacity_package_id INT IDENTITY(1, 1) PRIMARY KEY,
            capacity_id INT FOREIGN KEY REFERENCES capacity(capacity_id),
            package_name NVARCHAR(50),
            user_id INT,
            total_allowed INT DEFAULT 0,
            allowed INT DEFAULT 0,
            used INT DEFAULT 0,
            created_time DATETIME DEFAULT GETDATE(),
            edited_time DATETIME DEFAULT GETDATE(),
            CONSTRAINT fk_capacity_package_user FOREIGN KEY (user_id) REFERENCES users(user_id),
            CONSTRAINT ck_capacity_package_counts CHECK (
                ISNULL(total_allowed, 0) >= 0 AND ISNULL(allowed, 0) >= 0 AND ISNULL(used, 0) >= 0
            )
        )
    """,
    "student_package_access": """
        CREATE TABLE student_package_access (
            id INT IDENTITY(1, 1) PRIMARY KEY,
            stu_user_id INT NOT NULL,
            owner_user_id INT NULL,
            consultant_user_id INT NULL,
            package_name NVARCHAR(50) NOT NULL,
            permission BIT NOT NULL DEFAULT 0,
            [limit] BIT NOT NULL DEFAULT 0,
            created_time DATETIME DEFAULT GETDATE(),
            edited_time DATETIME DEFAULT GETDATE(),
            CONSTRAINT uq_student_package_access UNIQUE (stu_user_id, package_name),
            CONSTRAINT fk_student_package_access_stu FOREIGN KEY (stu_user_id) REFERENCES stu(user_id),
            CONSTRAINT fk_student_package_access_owner FOREIGN KEY (owner_user_id) REFERENCES users(user_id),
            CONSTRAINT fk_student_package_access_consultant FOREIGN KEY (consultant_user_id) REFERENCES users(user_id)
        )
    """,
    "quiz_attempt": """
        CREATE TABLE quiz_attempt (
            id INT IDENTITY(1, 1) PRIMARY KEY,
            user_id INT NOT NULL,
            quiz_kind VARCHAR(25) NOT NULL,
            quiz_id INT NOT NULL,
            definition_version VARCHAR(50) NOT NULL DEFAULT 'legacy-v1',
            scoring_version VARCHAR(50) NOT NULL DEFAULT 'legacy-v1',
            state INT NOT NULL DEFAULT 1,
            remain_time INT NULL,
            owner_user_id INT NULL,
            consultant_user_id INT NULL,
            created_time DATETIME DEFAULT GETDATE(),
            edited_time DATETIME DEFAULT GETDATE(),
            CONSTRAINT uq_quiz_attempt_user_kind_quiz UNIQUE (user_id, quiz_kind, quiz_id),
            CONSTRAINT fk_quiz_attempt_user FOREIGN KEY (user_id) REFERENCES users(user_id)
        )
    """,
    "quiz_question_answer": """
        CREATE TABLE quiz_question_answer (
            id INT IDENTITY(1, 1) PRIMARY KEY,
            attempt_id INT NOT NULL,
            user_id INT NOT NULL,
            quiz_kind VARCHAR(25) NOT NULL,
            quiz_id INT NOT NULL,
            question_id INT NOT NULL,
            answer_value NVARCHAR(MAX) NOT NULL,
            created_time DATETIME DEFAULT GETDATE(),
            edited_time DATETIME DEFAULT GETDATE(),
            CONSTRAINT uq_quiz_question_answer_attempt_question UNIQUE (attempt_id, question_id),
            CONSTRAINT fk_quiz_question_answer_attempt FOREIGN KEY (attempt_id) REFERENCES quiz_attempt(id),
            CONSTRAINT fk_quiz_question_answer_user FOREIGN KEY (user_id) REFERENCES users(user_id)
        )
    """,
    "quiz_labels": """
        CREATE TABLE quiz_labels (
            id INT IDENTITY(1, 1) PRIMARY KEY,
            user_id INT NOT NULL,
            quiz_kind VARCHAR(50) NOT NULL,
            labels_json NVARCHAR(MAX) NOT NULL,
            metadata_json NVARCHAR(MAX) NULL,
            definition_version VARCHAR(50) NOT NULL,
            scoring_version VARCHAR(50) NOT NULL,
            created_time DATETIME DEFAULT GETDATE(),
            edited_time DATETIME DEFAULT GETDATE(),
            CONSTRAINT uq_quiz_labels_user_kind UNIQUE (user_id, quiz_kind),
            CONSTRAINT fk_quiz_labels_user FOREIGN KEY (user_id) REFERENCES users(user_id),
            CONSTRAINT ck_quiz_labels_json CHECK (ISJSON(labels_json) = 1),
            CONSTRAINT ck_quiz_labels_metadata_json CHECK (
                metadata_json IS NULL OR ISJSON(metadata_json) = 1
            )
        )
    """,
    "scores": """
        CREATE TABLE scores (
            scores_id INT IDENTITY(1, 1) PRIMARY KEY,
            user_id INT,
            quiz_score NVARCHAR(MAX),
            brain_fields NVARCHAR(MAX),
            brain_categories NVARCHAR(MAX),
            brain_branches NVARCHAR(MAX),
            created_time DATETIME DEFAULT GETDATE(),
            edited_time DATETIME DEFAULT GETDATE(),
            CONSTRAINT uq_scores_user UNIQUE (user_id),
            CONSTRAINT fk_scores_user FOREIGN KEY (user_id) REFERENCES users(user_id)
        )
    """,
    "scl_scores": """
        CREATE TABLE scl_scores (
            scores_id INT IDENTITY(1, 1) PRIMARY KEY,
            user_id INT,
            scl_date NVARCHAR(MAX),
            created_time DATETIME DEFAULT GETDATE(),
            edited_time DATETIME DEFAULT GETDATE(),
            CONSTRAINT uq_scl_scores_user UNIQUE (user_id),
            CONSTRAINT fk_scl_scores_user FOREIGN KEY (user_id) REFERENCES users(user_id)
        )
    """,
    "result_state": """
        CREATE TABLE result_state (
            result_state_id INT IDENTITY(1, 1) NOT NULL,
            user_id INT PRIMARY KEY,
            t_state NVARCHAR(100),
            r_state NVARCHAR(100),
            e_state NVARCHAR(100),
            a_state NVARCHAR(100),
            m_state NVARCHAR(100),
            f_state NVARCHAR(100),
            i_state NVARCHAR(100),
            created_time DATETIME DEFAULT GETDATE(),
            edited_time DATETIME DEFAULT GETDATE(),
            CONSTRAINT fk_result_state_user FOREIGN KEY (user_id) REFERENCES users(user_id)
        )
    """,
    "hedayat_fields": """
        CREATE TABLE hedayat_fields (
            id INT IDENTITY(1, 1) PRIMARY KEY,
            user_id INT,
            suggested NVARCHAR(MAX),
            other NVARCHAR(MAX),
            created_time DATETIME DEFAULT GETDATE(),
            edited_time DATETIME DEFAULT GETDATE(),
            CONSTRAINT fk_hedayat_fields_user FOREIGN KEY (user_id) REFERENCES users(user_id)
        )
    """,
    "notifications": """
        CREATE TABLE notifications (
            id INT IDENTITY(1, 1) NOT NULL PRIMARY KEY,
            roles NVARCHAR(100),
            user_id INT,
            title NVARCHAR(MAX),
            description NVARCHAR(MAX),
            added_by NVARCHAR(MAX),         
            priority NVARCHAR(100),   
            persian_date NVARCHAR(50),
            fullText NVARCHAR(MAX),      
            created_time DATETIME DEFAULT GETDATE(),
            edited_time DATETIME DEFAULT GETDATE()
        )
    """,
    "notification_reads": """
        CREATE TABLE notification_reads (
            id INT IDENTITY(1, 1) NOT NULL PRIMARY KEY,
            notification_id INT NOT NULL,
            user_id INT NOT NULL,
            created_time DATETIME DEFAULT GETDATE(),
            CONSTRAINT fk_notification_reads_notification FOREIGN KEY (notification_id) REFERENCES notifications(id),
            CONSTRAINT fk_notification_reads_user FOREIGN KEY (user_id) REFERENCES users(user_id),
            CONSTRAINT ux_notification_reads_notification_user UNIQUE (notification_id, user_id)
        )
    """,
    "payment": """
        CREATE TABLE payment (
            id INT IDENTITY(1, 1) PRIMARY KEY,
            payment_id INT NOT NULL,
            user_id INT NOT NULL,
            phone NVARCHAR(12) NOT NULL,
            state NVARCHAR(100),
            status NVARCHAR(100),
            price INT,
            discount_price INT,
            track_id NVARCHAR(100),
            discount_id INT DEFAULT NULL,
            result NVARCHAR(100) NULL,
            saleReferenceId NVARCHAR(50) NULL,
            message TEXT,
            token NVARCHAR(MAX),
            product_data NVARCHAR(MAX),
            created_time DATETIME DEFAULT GETDATE(),
            edited_time DATETIME DEFAULT GETDATE()
        )
    """,
    "product": """
        CREATE TABLE product (
            product_id INT IDENTITY(1, 1) PRIMARY KEY,
            name NVARCHAR(100),
            price INT,
            status NVARCHAR(100),
            image VARCHAR(MAX),
            created_time DATETIME DEFAULT GETDATE(),
            edited_time DATETIME DEFAULT GETDATE()
        )
    """,
    "payment_log": """
        CREATE TABLE payment_log (
            id INT IDENTITY(1, 1) PRIMARY KEY,
            payment_id INT NOT NULL,
            user_id INT NOT NULL,
            phone NVARCHAR(12) NOT NULL,
            state NVARCHAR(100),
            status NVARCHAR(100),
            price INT,
            discount_price INT,
            track_id NVARCHAR(100),
            result NVARCHAR(100) NULL,
            discount_id INT DEFAULT NULL,
            saleReferenceId NVARCHAR(50) NULL,
            message TEXT,
            token NVARCHAR(MAX),
            product_data NVARCHAR(MAX),
            created_time DATETIME DEFAULT GETDATE(),
            edited_time DATETIME DEFAULT GETDATE()
        )
    """,
    "discounts": """
        CREATE TABLE discounts (
            id INT IDENTITY(1, 1) PRIMARY KEY,
            code VARCHAR(10),
            status NVARCHAR(100),
            discount_percentage FLOAT,
            used INT DEFAULT 0,
            count INT DEFAULT 100,
            used_apply INT DEFAULT 0,
            count_apply INT DEFAULT 0,
            expire_time DATETIME DEFAULT NULL,
            created_time DATETIME DEFAULT GETDATE(),
            edited_time DATETIME DEFAULT GETDATE()
        )
    """,
    "using_discount": """
        CREATE TABLE using_discount (
            id INT IDENTITY(1, 1) PRIMARY KEY,
            code VARCHAR(10),
            status NVARCHAR(100),
            user_id INT NOT NULL,
            phone NVARCHAR(12) NOT NULL,
            created_time DATETIME DEFAULT GETDATE(),
            edited_time DATETIME DEFAULT GETDATE()
        )
    """,
    "tokens": """
        CREATE TABLE tokens (
            token_id INT IDENTITY(1, 1) PRIMARY KEY,
            token VARCHAR(MAX),
            user_id INT UNIQUE,
            created_time DATETIME DEFAULT GETDATE(),
            edited_time DATETIME DEFAULT GETDATE(),
            CONSTRAINT uq_tokens_user UNIQUE (user_id),
            CONSTRAINT fk_tokens_user FOREIGN KEY (user_id) REFERENCES users(user_id)
        )
    """,
    "comments": """
        CREATE TABLE comments (
            id INT IDENTITY(1, 1) PRIMARY KEY,
            name NVARCHAR(400),      
            comment NVARCHAR(MAX),
            rating FLOAT DEFAULT 5.0,
            persian_date NVARCHAR(MAX),
            user_id INT NOT NULL,
            phone NVARCHAR(12) NOT NULL,
            role NVARCHAR(100) NULL,
            db_name NVARCHAR(400) NOT NULL,
            created_time DATETIME DEFAULT GETDATE(),
            edited_time DATETIME DEFAULT GETDATE()
        )
    """,
    "otp_logs": """
    CREATE TABLE otp_logs (
            id INT IDENTITY(1, 1) NOT NULL PRIMARY KEY,
            phone VARCHAR(12),
            code VARCHAR(10),
            type_otp VARCHAR(10),
            provider_resp NVARCHAR(MAX),
            created_time DATETIME DEFAULT GETDATE(),
            edited_time DATETIME DEFAULT GETDATE()
        )
    """,
    "redis_logs": """
        CREATE TABLE redis_logs (
            id INT IDENTITY(1, 1) PRIMARY KEY,
            user_id INT,
            kind NVARCHAR(20),
            result VARCHAR(MAX),
            status INT DEFAULT 0,
            phone NVARCHAR(12),
            created_time DATETIME DEFAULT GETDATE(),
            edited_time DATETIME DEFAULT GETDATE()
        )
    """,
    "quiz_missing_answers": """
        CREATE TABLE quiz_missing_answers (
            id INT IDENTITY(1, 1) PRIMARY KEY,
            user_id INT,
            question_id INT,
            created_time DATETIME DEFAULT GETDATE(),
            edited_time DATETIME DEFAULT GETDATE()
        )
    """,
    "api_logs": """
        CREATE TABLE api_logs (
            id INT IDENTITY(1, 1) NOT NULL PRIMARY KEY,
            user_id INT,
            phone NVARCHAR(12),
            end_point NVARCHAR(100),
            func_name NVARCHAR(100),
            data NVARCHAR(MAX),         
            error_p NVARCHAR(MAX),         
            created_time DATETIME DEFAULT GETDATE(),
            edited_time DATETIME DEFAULT GETDATE()
        )
    """,
    "admins": """
        CREATE TABLE admins (
            id INT IDENTITY(1, 1) NOT NULL PRIMARY KEY,
            admin_name NVARCHAR(100) NOT NULL,
            token_hash VARCHAR(64) NOT NULL,
            status VARCHAR(20) NOT NULL DEFAULT 'active',
            created_by NVARCHAR(100) NULL,
            created_time DATETIME DEFAULT GETDATE(),
            edited_time DATETIME DEFAULT GETDATE(),
            CONSTRAINT ux_admins_token_hash UNIQUE (token_hash)
        )
    """,
    "admin_logs": """
        CREATE TABLE admin_logs (
            id INT IDENTITY(1, 1) NOT NULL PRIMARY KEY,
            admin_id INT NULL,
            admin_name NVARCHAR(100) NULL,
            action_type VARCHAR(100) NOT NULL,
            target_user_id INT NULL,
            target_phone NVARCHAR(12) NULL,
            request_data NVARCHAR(MAX) NULL,
            response_status VARCHAR(20) NULL,
            response_message NVARCHAR(500) NULL,
            tracking_code VARCHAR(100) NULL,
            created_time DATETIME DEFAULT GETDATE(),
            CONSTRAINT fk_admin_logs_admin FOREIGN KEY (admin_id) REFERENCES admins(id)
        )
    """,
    "capacity_logs": """
        CREATE TABLE capacity_logs (
            id INT IDENTITY(1, 1) NOT NULL PRIMARY KEY,
            user_id INT,
            capacity_id INT,
            capacity_package_id INT,
            package_name NVARCHAR(50),
            allowed INT DEFAULT 0,
            used INT DEFAULT 0,
            change INT DEFAULT 0,
            created_time DATETIME DEFAULT GETDATE(),
            edited_time DATETIME DEFAULT GETDATE()
        )
    """,
}

DEFAULT_TABLES: Sequence[str] = (
    'users', 'ins', 'sch', 'ocon', 'con', 'stu', 'setting', 'capacity', 'capacity_package',
    'student_package_access', 'capacity_logs',
    'quiz_attempt', 'quiz_question_answer', 'quiz_labels', 'scores', 'scl_scores', 'result_state', 'hedayat_fields', 'notifications',
    'notification_reads', 'payment',
    'payment_log', 'product', 'discounts', 'using_discount', 'tokens', 'comments', 'otp_logs', 'redis_logs', 'quiz_missing_answers',
    'api_logs', 'admins', 'admin_logs'
)


def _table_exists(cursor: pyodbc.Cursor, table: str) -> bool:
    """Return True if the table already exists in the database."""
    return cursor.tables(table=table, tableType="TABLE").fetchone() is not None


def create_tables(conn: pyodbc.Connection, cursor: pyodbc.Cursor, tables: Iterable[str]) -> None:
    """Create the requested tables if they are missing."""
    for table in tables:
        ddl = TABLE_DEFINITIONS.get(table)
        if ddl is None:
            print(f"[WARN] No definition for '{table}', skipping.")
            continue
        if _table_exists(cursor, table):
            print(f"[SKIP] '{table}' already exists.")
            continue
        cursor.execute(ddl)
        conn.commit()
        print(f"[OK] '{table}' table created.")


def create_purchase_schema(conn: pyodbc.Connection, cursor: pyodbc.Cursor) -> None:
    """Install the same constrained purchase schema used by live migrations."""
    from pathlib import Path

    if _table_exists(cursor, "purchase_order"):
        required = ("purchase_order_item", "payment_attempt", "payment_verification", "capacity_allocation")
        missing = [name for name in required if not _table_exists(cursor, name)]
        if missing:
            raise RuntimeError(f"Partial purchase schema detected; refusing to alter it: {', '.join(missing)}")
        print("[SKIP] Purchase schema already exists.")
        return
    cursor.execute(
        """
        IF NOT EXISTS (
            SELECT 1 FROM sys.indexes
            WHERE object_id = OBJECT_ID(N'dbo.capacity') AND name = N'ux_capacity_user_id'
        )
            CREATE UNIQUE INDEX [ux_capacity_user_id]
            ON [dbo].[capacity] ([user_id]) WHERE [user_id] IS NOT NULL
        """
    )
    conn.commit()
    sql_path = Path(__file__).with_name("migrations") / "2026_12_02_purchase_orders.sql"
    cursor.execute(sql_path.read_text(encoding="utf-8"))
    conn.commit()
    print("[OK] Purchase schema, indexes, constraints and immutable-order triggers created.")


def drop_tables(conn: pyodbc.Connection, cursor: pyodbc.Cursor, tables: Iterable[str]) -> None:
    """Drop the requested tables if they exist."""
    for table in tables:
        if table not in TABLE_DEFINITIONS:
            print(f"[WARN] No definition for '{table}', skipping.")
            continue
        if not _table_exists(cursor, table):
            print(f"[SKIP] '{table}' does not exist.")
            continue
        try:
            cursor.execute(f"DROP TABLE [{table}]")
            conn.commit()
            print(f"[OK] '{table}' dropped.")
        except pyodbc.Error as exc:
            conn.rollback()
            print(f"[ERR] Could not drop '{table}': {exc}")


def build_connection() -> pyodbc.Connection:
    """Create a SQL Server connection based on environment variables."""
    return pyodbc.connect(
        driver=DB_DRIVER,
        host=DB_SERVER,
        database=DB_DATABASE,
        UID=DB_UID,
        PWD=DB_PWD,
        TrustServerCertificate=DB_TRUST_CERT,
    )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Create missing AGB2B database tables.")
    parser.add_argument(
        "--tables",
        nargs="+",
        default=list(DEFAULT_TABLES),
        help="Tables to create. Defaults to the full current schema.",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    conn = build_connection()
    cursor = conn.cursor()
    try:
        create_tables(conn, cursor, args.tables)
        if {"users", "capacity", "capacity_package"} <= set(args.tables):
            create_purchase_schema(conn, cursor)
    finally:
        cursor.close()
        conn.close()


if __name__ == "__main__":
    main()
