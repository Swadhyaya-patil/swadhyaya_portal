"""
Database Management Script
Usage:
  python manage.py init_db          - Create all tables
  python manage.py create_admin     - Create admin user
  python manage.py generate_key     - Generate Fernet encryption key
"""
import sys
from app import create_app, db
from app.models import User, UserRole


def init_db():
    app = create_app('development')
    with app.app_context():
        db.create_all()
        print("✅ All database tables created.")


def create_admin():
    app = create_app('development')
    with app.app_context():
        email = input("Admin email: ").strip()
        username = input("Admin username: ").strip()
        password = input("Admin password (min 8 chars): ").strip()

        if User.query.filter_by(email=email).first():
            print("❌ Email already exists.")
            return

        admin = User(
            email=email,
            username=username,
            role=UserRole.ADMIN,
            is_active=True,
            is_verified=True
        )
        admin.set_password(password)
        db.session.add(admin)
        db.session.commit()
        print(f"✅ Admin user '{username}' created with id={admin.id}")


def generate_key():
    from cryptography.fernet import Fernet
    key = Fernet.generate_key().decode()
    print(f"\nFernet key (add to .env as ENCRYPTION_KEY):\n{key}\n")


if __name__ == '__main__':
    commands = {'init_db': init_db, 'create_admin': create_admin, 'generate_key': generate_key}
    cmd = sys.argv[1] if len(sys.argv) > 1 else None
    if cmd in commands:
        commands[cmd]()
    else:
        print(f"Usage: python manage.py [{' | '.join(commands.keys())}]")
