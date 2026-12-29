"""Manage accounts from the command line.

    python -m app.users demo                       create or reset two demo accounts
    python -m app.users add USERNAME --name NAME --role officer|supervisor
    python -m app.users disable USERNAME
    python -m app.users list

"add" on an existing username replaces its name, role and password.
"""
import argparse
import getpass
import secrets
import sys

from sqlalchemy import select

from .auth import ROLES, disable_user, save_user
from .db import Session, User


def main(argv=None):
    p = argparse.ArgumentParser(prog="python -m app.users", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("demo")
    sub.add_parser("list")
    sub.add_parser("disable").add_argument("username")
    add = sub.add_parser("add")
    add.add_argument("username")
    add.add_argument("--name", required=True)
    add.add_argument("--role", required=True, choices=ROLES)
    a = p.parse_args(argv)
    with Session() as db:
        try:
            if a.cmd == "demo":
                for role in ROLES:
                    password = "-".join(secrets.token_hex(2) for _ in range(4))
                    save_user(db, role, f"Demo {role.capitalize()}", role, password)
                    print(f"username: {role:12} password: {password}")
                print("These passwords are shown only once. Run this again to replace them.")
            elif a.cmd == "add":
                password = getpass.getpass("Password (at least 12 characters): ")
                if password != getpass.getpass("Repeat the password: "):
                    raise ValueError("The passwords do not match")
                save_user(db, a.username, a.name, a.role, password)
                print("Saved")
            elif a.cmd == "disable":
                disable_user(db, a.username)
                print("Disabled")
            else:
                for u in db.scalars(select(User).order_by(User.username)):
                    print(f"{u.username:20}{u.role:12}{'active' if u.active else 'disabled':10}{u.name}")
            db.commit()
        except ValueError as e:
            sys.exit(str(e))


if __name__ == "__main__":
    main()
