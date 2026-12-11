from logging.config import fileConfig

from alembic import context
from sqlalchemy import engine_from_config, pool
from sqlalchemy.engine import make_url

import app.persistence.models  # noqa: F401  (registers the PoC tables on Base.metadata)
from app.core.config import settings
from app.core.db import Base

# this is the Alembic Config object, which provides
# access to the values within the .ini file in use.
config = context.config

# Source the database URL from application settings rather than alembic.ini.
# Tests pass their own URL through config.attributes["database_url"].
database_url = config.attributes.get("database_url") or settings.database_url

# PoC safety guard (branch poc/kg-draft-crud): experimental migrations may only
# ever run against the isolated PoC databases, never the main "its" database.
POC_DATABASES = {"its_poc", "its_poc_test"}
_target_db = make_url(database_url).database
if _target_db not in POC_DATABASES:
    raise RuntimeError(
        f"Refusing to run PoC migrations against database '{_target_db}'. "
        f"Allowed: {sorted(POC_DATABASES)}. Is .env.poc present with POC_DATABASE_URL?"
    )

# "%" is escaped because Alembic's config parser treats it as interpolation syntax.
config.set_main_option(
    "sqlalchemy.url",
    database_url.replace("%", "%%"),
)

# Interpret the config file for Python logging.
# This line sets up loggers basically.
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

# add your model's MetaData object here
# for 'autogenerate' support
# from myapp import mymodel
# target_metadata = mymodel.Base.metadata
target_metadata = Base.metadata

# other values from the config, defined by the needs of env.py,
# can be acquired:
# my_important_option = config.get_main_option("my_important_option")
# ... etc.


def run_migrations_offline() -> None:
    """Run migrations in 'offline' mode.

    This configures the context with just a URL
    and not an Engine, though an Engine is acceptable
    here as well.  By skipping the Engine creation
    we don't even need a DBAPI to be available.

    Calls to context.execute() here emit the given string to the
    script output.

    """
    url = config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Run migrations in 'online' mode.

    In this scenario we need to create an Engine
    and associate a connection with the context.

    """
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )

    with connectable.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata)

        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
