import argparse
import getpass
import hashlib
import hmac
import os
import secrets
import sqlite3

from . import db
from .config import load_settings

ITERATIONS = 600_000
DUMMY_HASH = f"pbkdf2_sha256${ITERATIONS}${'00' * 16}${'00' * 32}"
ROLES = ("operator", "reviewer")


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, ITERATIONS)
    return f"pbkdf2_sha256${ITERATIONS}${salt.hex()}${digest.hex()}"


def check_password(password: str, stored: str) -> bool:
    try:
        _, iterations, salt, digest = stored.split("$")
        computed = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), int(iterations))
    except ValueError:
        return False
    return hmac.compare_digest(computed.hex(), digest)


def key_hash(api_key: str) -> str:
    return hashlib.sha256(api_key.encode()).hexdigest()


def authenticate(conn: sqlite3.Connection, name: str, password: str) -> sqlite3.Row | None:
    row = conn.execute("SELECT * FROM users WHERE name = ?", (name,)).fetchone()
    ok = check_password(password, row["password_hash"] if row else DUMMY_HASH)
    return row if row and ok else None


def by_api_key(conn: sqlite3.Connection, api_key: str) -> sqlite3.Row | None:
    if not api_key:
        return None
    return conn.execute("SELECT * FROM users WHERE api_key_hash = ?", (key_hash(api_key),)).fetchone()


def add_user(conn: sqlite3.Connection, name: str, password: str, role: str) -> str | None:
    if not name.isidentifier() or len(name) > 40:
        raise ValueError("user name must be letters, digits or underscore, max 40")
    if len(password) < 10:
        raise ValueError("password must be at least 10 characters")
    if role not in ROLES:
        raise ValueError("role must be operator or reviewer")
    api_key = "fl_" + secrets.token_urlsafe(32) if role == "operator" else None
    with db.tx(conn):
        existing = conn.execute("SELECT id, role FROM users WHERE name = ?", (name,)).fetchone()
        conn.execute(
            "INSERT INTO users (name, role, password_hash, api_key_hash, created_at) VALUES (?, ?, ?, ?, ?)"
            " ON CONFLICT (name) DO UPDATE SET role = excluded.role, password_hash = excluded.password_hash,"
            " api_key_hash = excluded.api_key_hash",
            (name, role, hash_password(password), api_key and key_hash(api_key), db.now()),
        )
        if existing:
            db.audit(conn, None, "cli", "user_changed", user=name, role_from=existing["role"], role_to=role)
        else:
            db.audit(conn, None, "cli", "user_added", user=name, role=role)
    return api_key


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m formlens.users")
    parser.add_argument("command", choices=["add"])
    parser.add_argument("name")
    parser.add_argument("--role", choices=ROLES, required=True)
    args = parser.parse_args()
    conn = db.connect(load_settings().db_path)
    db.init(conn)
    password = os.environ.get("FL_PASSWORD") or getpass.getpass("password: ")
    api_key = add_user(conn, args.name, password, args.role)
    print(f"user {args.name} saved as {args.role}")
    if api_key:
        print(f"API key (shown once): {api_key}")


if __name__ == "__main__":
    main()
