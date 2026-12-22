"""Create the first local user interactively after the auth migration.

Usage: python -m app.security.bootstrap_user USERNAME admin
"""

import argparse
from getpass import getpass

from app.security.local_auth import AdminAlreadyExistsError, ROLES, create_user


def main():
    parser = argparse.ArgumentParser(description="Create a local N42 user")
    parser.add_argument("username")
    parser.add_argument("role", choices=sorted(ROLES))
    parser.add_argument("--display-name")
    args = parser.parse_args()
    password = getpass("Password (at least 15 characters): ")
    if password != getpass("Confirm password: "):
        raise SystemExit("passwords do not match")
    try:
        user_id = create_user(args.username, args.display_name or args.username, password, (args.role,))
    except AdminAlreadyExistsError:
        raise SystemExit("An admin account already exists; a second admin cannot be created.") from None
    print(f"Created user {user_id}")


if __name__ == "__main__":
    main()
