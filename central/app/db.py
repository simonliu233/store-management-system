"""PostgreSQL roles and request-local scope."""
import os
from contextlib import contextmanager

from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

REVISION = "0007_store_system"
ROLES = frozenset({"ft_auth", "ft_reader", "ft_ingest", "ft_members", "ft_change", "ft_attendance",
                   "ft_summary_worker", "ft_register"})
SETTINGS = ("store_id", "staff_id", "chain_id", "device_id", "session_hash", "grant_id",
            "change_id", "member_id", "check_id")


def run(db, statement, **params):
    return db.execute(text(statement), params)


def first(db, statement, **params):
    return run(db, statement, **params).mappings().first()


def now(db):
    return run(db, "SELECT transaction_timestamp()").scalar_one()


def use_role(db, role, **scope):
    if role not in ROLES or scope.keys() - set(SETTINGS):
        raise ValueError("Unknown database role or scope")
    # Role and setting names are closed server-side constants. Values are bound.
    run(db, f"SET LOCAL ROLE {role}")
    values = ", ".join(f"set_config('facetech.{key}', :{key}, true)" for key in SETTINGS)
    run(db, "SELECT " + values, **{key: str(scope.get(key) or "") for key in SETTINGS})


def set_member(db, member_id, check_id=None):
    run(db, """SELECT set_config('facetech.member_id', :member, true),
                      set_config('facetech.check_id', :check, true)""",
        member=str(member_id), check=str(check_id or ""))


def engine_from_env():
    url = os.environ["FT_DATABASE_URL"]
    if not url.startswith("postgresql+psycopg://"):
        raise ValueError("The central service requires a PostgreSQL psycopg URL.")
    return create_engine(url, pool_pre_ping=True, pool_size=5, max_overflow=10,
                         pool_timeout=5, hide_parameters=True)


@contextmanager
def transaction(app, role="ft_auth", *, consistent=False, **scope):
    engine = app.state.engine
    if consistent:
        engine = engine.execution_options(isolation_level="REPEATABLE READ")
    with Session(engine) as db, db.begin():
        use_role(db, role, **scope)
        yield db


def check_runtime(engine):
    with engine.begin() as db:
        role_ok = run(db, """SELECT session_user = 'ft_api' AND NOT
            (rolsuper OR rolbypassrls OR rolcreaterole OR rolcreatedb OR rolinherit)
            FROM pg_roles WHERE rolname = session_user""").scalar_one()
        if not role_ok:
            raise RuntimeError("The API must connect as the restricted ft_api login.")
        run(db, "SET LOCAL ROLE ft_auth")
        if run(db, "SELECT version_num FROM alembic_version").scalar_one() != REVISION:
            raise RuntimeError("The central database migration is out of date.")
