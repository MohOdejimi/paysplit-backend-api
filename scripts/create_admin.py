"""Create (or promote) an admin account. There is deliberately no API for this.

Usage: python scripts/create_admin.py admin@example.com "First" "Last"
"""

import getpass
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.api.schemas.auth import check_password_policy  # noqa: E402
from app.core.security import hash_password  # noqa: E402
from app.db.base import utcnow  # noqa: E402
from app.db.models import User, UserRole  # noqa: E402
from app.db.session import SessionLocal  # noqa: E402
from app.services.auth_service import get_user_by_email, normalize_email  # noqa: E402


def main() -> None:
    if len(sys.argv) != 4:
        sys.exit(__doc__)
    email, first_name, last_name = normalize_email(sys.argv[1]), sys.argv[2], sys.argv[3]
    password = getpass.getpass("Admin password: ")
    if password != getpass.getpass("Confirm password: "):
        sys.exit("Passwords do not match")
    try:
        check_password_policy(password)
    except ValueError as exc:
        sys.exit(str(exc))

    with SessionLocal() as db:
        user = get_user_by_email(db, email)
        if user is None:
            user = User(first_name=first_name, last_name=last_name, email=email)
            db.add(user)
        user.password_hash = hash_password(password)
        user.role = UserRole.ADMIN
        user.email_verified_at = user.email_verified_at or utcnow()
        db.commit()
        print(f"Admin ready: {email}")


if __name__ == "__main__":
    main()
