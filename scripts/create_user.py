"""
create_user.py - create a real account (or reset its password) from the command line.

Use it on the server to make the municipal official accounts, since the demo
accounts are switched off online.

    python scripts/create_user.py officer1 --role official --name "Ward 12 Engineer"
    python scripts/create_user.py ravi --role citizen

The password is asked for twice and is never shown or stored in plain text.
Set RDD_DB_PATH first if the database is not the default road_damage.db.
"""
import argparse
import getpass
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import auth  # noqa: E402

MIN_LEN = {"official": auth.MIN_ADMIN_PASSWORD, "citizen": 8}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("username")
    ap.add_argument("--role", choices=auth.ROLES, default="official")
    ap.add_argument("--name", default="", help="full name shown in the dashboard")
    args = ap.parse_args()

    username = args.username.strip().lower()
    pw = getpass.getpass("Password: ")
    if len(pw) < MIN_LEN[args.role]:
        sys.exit(f"Password must be at least {MIN_LEN[args.role]} characters for an {args.role} account.")
    if getpass.getpass("Repeat password: ") != pw:
        sys.exit("Passwords do not match.")
    with auth.db.get_conn() as conn:
        conn.executescript(auth.SCHEMA)
    existed = auth.get_user(username) is not None
    auth.set_user(username, pw, args.name or username, args.role)
    print(f"{'Updated' if existed else 'Created'} {args.role} account '{username}'.")


if __name__ == "__main__":
    main()
