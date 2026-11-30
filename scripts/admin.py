from __future__ import annotations

import argparse
import hashlib
import secrets
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import migrate


def cmd_join_code(conn, args) -> None:
    code = secrets.token_hex(8).upper()
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO app.join_codes (code_hash, label, max_uses, expires_at) "
            "VALUES (%s, %s, %s, now() + make_interval(days => %s))",
            (hashlib.sha256(code.encode("utf-8")).digest(), (args.label or "")[:60] or None, args.uses, args.days),
        )
    conn.commit()
    print(code)
    print(f"valid for {args.days} day(s), {args.uses} use(s). It is shown once and stored only as a hash.")


def cmd_codes(conn, _args) -> None:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT coalesce(label, '-'), uses, max_uses, expires_at FROM app.join_codes ORDER BY created_at DESC"
        )
        rows = cur.fetchall()
    if not rows:
        print("No invite codes.")
    for label, uses, max_uses, expires_at in rows:
        print(f"{label:<20} {uses}/{max_uses} used  expires {expires_at:%Y-%m-%d %H:%M}")


def cmd_revoke(conn, _args) -> None:
    with conn.cursor() as cur:
        cur.execute("DELETE FROM app.join_codes")
        count = cur.rowcount
    conn.commit()
    print(f"Removed {count} invite code(s).")


def cmd_users(conn, _args) -> None:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT u.id, u.status, u.created_at, u.last_seen_at, u.import_sealed_at IS NOT NULL, "
            "u.weekly_summary, u.monthly_summary, (SELECT count(*) FROM app.transactions t WHERE t.user_id = u.id) "
            "FROM app.users u ORDER BY u.created_at"
        )
        rows = cur.fetchall()
    print(f"{len(rows)} user(s)")
    for uid, status, created, seen, sealed, weekly, monthly, count in rows:
        seen_text = f"{seen:%Y-%m-%d}" if seen else "never"
        print(f"{uid}  {status:<15} created {created:%Y-%m-%d}  seen {seen_text}  "
              f"transactions {count}  uploaded {'yes' if sealed else 'no'}  weekly {weekly}  monthly {monthly}")


def main() -> int:
    migrate.load_dotenv_file(migrate.ROOT / ".env")
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    code = sub.add_parser("join-code")
    code.add_argument("--uses", type=int, default=1)
    code.add_argument("--days", type=int, default=7)
    code.add_argument("--label", default="")
    sub.add_parser("codes")
    sub.add_parser("revoke-codes")
    sub.add_parser("users")
    args = parser.parse_args()
    if args.command == "join-code" and not (1 <= args.uses <= 1000 and 1 <= args.days <= 365):
        raise RuntimeError("--uses must be 1-1000 and --days 1-365")
    conn = migrate.connect()
    try:
        {"join-code": cmd_join_code, "codes": cmd_codes, "revoke-codes": cmd_revoke, "users": cmd_users}[
            args.command
        ](conn, args)
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        print(f"admin: {exc}", file=sys.stderr)
        sys.exit(1)
