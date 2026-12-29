from __future__ import annotations

import argparse
import hashlib
import re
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
            "SELECT u.id, coalesce(u.note, '-'), u.is_admin, u.status, u.created_at, u.last_seen_at, (SELECT count(*) FROM app.devices d WHERE d.user_id = u.id AND d.revoked_at IS NULL), "
            "u.daily_summary, u.weekly_summary, u.monthly_summary, (SELECT count(*) FROM app.transactions t WHERE t.user_id = u.id) "
            "FROM app.users u ORDER BY u.created_at"
        )
        rows = cur.fetchall()
    print(f"{len(rows)} user(s)")
    for uid, note, is_admin, status, created, seen, phones, daily, weekly, monthly, count in rows:
        seen_text = f"{seen:%Y-%m-%d}" if seen else "never"
        print(f"{uid}  {note:<20} {'admin' if is_admin else status:<15} created {created:%Y-%m-%d}  seen {seen_text}  "
              f"transactions {count}  phones {phones}  daily {daily}  weekly {weekly}  monthly {monthly}")


def cmd_usage(conn, args) -> None:
    with conn.cursor() as cur:
        cur.execute(
            "WITH t AS (SELECT (now() AT TIME ZONE 'Africa/Nairobi')::date AS today) "
            "SELECT count(DISTINCT user_id) FILTER (WHERE day = today), count(DISTINCT user_id) FILTER (WHERE day > today - 7), "
            "count(DISTINCT user_id) FILTER (WHERE day > today - 30) FROM app.usage_daily, t"
        )
        day, week, month = cur.fetchone()
        cur.execute(
            "SELECT day, count(*), sum(questions), sum(unanswered) FROM app.usage_daily "
            "WHERE day > (now() AT TIME ZONE 'Africa/Nairobi')::date - %s::int GROUP BY day ORDER BY day DESC",
            (args.days,),
        )
        rows = cur.fetchall()
    print(f"Active users: {day} today, {week} in 7 days, {month} in 30 days")
    asked, missed = sum(int(r[2]) for r in rows), sum(int(r[3]) for r in rows)
    print(f"Last {args.days} day(s): {asked} questions, {missed} not answered ({missed / asked * 100 if asked else 0:.0f}%)")
    for date, users, questions, unanswered in rows:
        print(f"{date:%Y-%m-%d}  users {users:<5} questions {questions:<6} not answered {unanswered}")


def find_user(conn, value: str) -> str:
    prefix = value.strip().lower()
    if not re.fullmatch(r"[0-9a-f-]{6,36}", prefix):
        sys.exit("admin: give at least 6 characters of the user id shown by the users command")
    with conn.cursor() as cur:
        cur.execute("SELECT id::text FROM app.users WHERE status = 'active' AND id::text LIKE %s", (prefix + "%",))
        rows = cur.fetchall()
        if len(rows) != 1:
            sys.exit(f"admin: {len(rows)} active users match that id; use more characters" if rows else "admin: no active user matches that id")
    return rows[0][0]


def cmd_make_admin(conn, args) -> None:
    uid = find_user(conn, args.user)
    with conn.cursor() as cur:
        cur.execute("UPDATE app.users SET is_admin = %s WHERE id = %s::uuid", (not args.remove, uid))
    conn.commit()
    print(f"{uid} is {'no longer' if args.remove else 'now'} an administrator."
          + ("" if args.remove else " They can send admin on WhatsApp."))


def cmd_reset_pin(conn, args) -> None:
    uid = find_user(conn, args.user)
    with conn.cursor() as cur:
        cur.execute("SELECT app.reset_user_pin(%s::uuid)", (uid,))
    conn.commit()
    print(f"PIN reset for {uid}. The user is told to choose a new PIN in the app; nothing else about the account changed.")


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
    usage = sub.add_parser("usage")
    usage.add_argument("--days", type=int, default=30)
    reset = sub.add_parser("reset-pin")
    reset.add_argument("--user", required=True)
    make_admin = sub.add_parser("make-admin")
    make_admin.add_argument("--user", required=True)
    make_admin.add_argument("--remove", action="store_true")
    args = parser.parse_args()
    if args.command == "join-code" and not (1 <= args.uses <= 1000 and 1 <= args.days <= 365):
        raise RuntimeError("--uses must be 1-1000 and --days 1-365")
    if args.command == "usage" and not 1 <= args.days <= 400:
        raise RuntimeError("--days must be 1-400")
    conn = migrate.connect()
    try:
        commands = {
            "join-code": cmd_join_code,
            "codes": cmd_codes,
            "revoke-codes": cmd_revoke,
            "users": cmd_users,
            "usage": cmd_usage,
            "reset-pin": cmd_reset_pin,
            "make-admin": cmd_make_admin,
        }
        commands[args.command](conn, args)
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        print(f"admin: {exc}", file=sys.stderr)
        sys.exit(1)
