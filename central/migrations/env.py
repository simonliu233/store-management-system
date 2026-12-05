import os

from alembic import context
from sqlalchemy import create_engine

if context.is_offline_mode():
    raise RuntimeError("Bootstrap requires a live PostgreSQL connection.")

engine = create_engine(os.environ["FT_MIGRATION_URL"], hide_parameters=True)
with engine.begin() as connection:
    context.configure(connection=connection, transactional_ddl=True)
    context.run_migrations()
