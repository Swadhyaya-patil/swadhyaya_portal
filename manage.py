"""
Database Management Script
Usage:
  python manage.py init_db          - Create all tables
  python manage.py upgrade_db       - Add columns that are missing from an existing database
  python manage.py create_admin     - Create admin user
  python manage.py generate_key     - Generate Fernet encryption key
  python manage.py generate_api_key - Generate a key for the recommendation API
"""
import sys
from app import create_app, db
from app.models import User, UserRole


def init_db():
    app = create_app('development')
    with app.app_context():
        db.create_all()
        print("✅ All database tables created.")


def upgrade_db():
    """create_all() never alters existing tables, so add newer columns here. Safe to re-run."""
    columns = [
        ('users', 'trading_capital', 'NUMERIC(14, 2)'),
        ('users', 'max_trade_pct', 'NUMERIC(5, 2)'),
        ('recommendations', 'external_id', 'VARCHAR(100)'),
    ]
    app = create_app('development')
    with app.app_context():
        for table, column, ddl_type in columns:
            if column in {c['name'] for c in db.inspect(db.engine).get_columns(table)}:
                print(f"{table}.{column} already exists")
                continue
            with db.engine.begin() as conn:
                conn.execute(db.text(f'ALTER TABLE {table} ADD COLUMN {column} {ddl_type} NULL'))
            print(f"✅ Added {table}.{column}")
        index = 'uq_rec_external_id'
        if index not in {i['name'] for i in db.inspect(db.engine).get_indexes('recommendations')}:
            with db.engine.begin() as conn:
                conn.execute(db.text(f'CREATE UNIQUE INDEX {index} ON recommendations (external_id)'))
            print(f"✅ Added index {index}")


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


def generate_api_key():
    import hashlib
    import secrets
    key = secrets.token_urlsafe(32)
    print(f"\nAPI key (keep on the sending machine, shown only once):\n{key}")
    print(f"\nAdd to .env on the server:\nRECOMMENDATION_API_KEY_HASH={hashlib.sha256(key.encode()).hexdigest()}\n")


if __name__ == '__main__':
    commands = {'init_db': init_db, 'upgrade_db': upgrade_db, 'create_admin': create_admin,
                'generate_key': generate_key, 'generate_api_key': generate_api_key}
    cmd = sys.argv[1] if len(sys.argv) > 1 else None
    if cmd in commands:
        commands[cmd]()
    else:
        print(f"Usage: python manage.py [{' | '.join(commands.keys())}]")
