"""Issue one scoped workforce invitation from the deployment console."""
import argparse
import os
import secrets
from uuid import UUID

from sqlalchemy import create_engine

from central.app.auth import digest
from central.app.db import run
from central.app.models import RETAIL_ROLES
from central.app.registration import POSITIONS


def issue_invite(db, position, chain_id, *, store_id=None, region_id=None, member_service=False, hours=24):
    code = secrets.token_urlsafe(32)
    run(db, """INSERT INTO staff_invitations
        (code_hash, position, chain_id, store_id, region_id, member_service, expires_at)
        VALUES (:code, :position, :chain, :store, :region, :member_service, now() + :hours * interval '1 hour')""",
        code=digest(code), position=position, chain=chain_id, store=store_id, region=region_id,
        member_service=member_service, hours=hours)
    return code


def assigned_scope(db, settings):
    if settings.role == "headquarters":
        item = run(db, "SELECT id FROM chains WHERE id = :chain", chain=settings.chain).scalar()
        if not item:
            raise SystemExit("Unknown chain.")
        return {"chain_id": item}
    table, code, argument = ("stores", settings.store, "store_id") if settings.role in RETAIL_ROLES else (
        "regions", settings.region, "region_id")
    rows = run(db, f"""SELECT id, chain_id FROM {table} WHERE code = :code
        AND (CAST(:chain AS uuid) IS NULL OR chain_id = :chain)""",
        code=code.upper(), chain=settings.chain).all()
    if len(rows) != 1:
        raise SystemExit("Store or region code is missing or ambiguous. Supply a chain ID if needed.")
    return {"chain_id": rows[0].chain_id, argument: rows[0].id}


def main():
    parser = argparse.ArgumentParser(description="Create one operation account invitation.")
    parser.add_argument("--role", choices=POSITIONS, required=True)
    parser.add_argument("--chain", type=UUID)
    parser.add_argument("--store", help="Store code for an employee or store manager")
    parser.add_argument("--region", help="Region code for a regional manager")
    parser.add_argument("--member-service", action="store_true", help="Enable store membership service")
    parser.add_argument("--hours", type=int, choices=range(1, 73), metavar="1-72", default=24)
    settings = parser.parse_args()
    if settings.role in RETAIL_ROLES:
        if not settings.store or settings.region:
            parser.error("Retail positions require --store.")
    elif settings.store or settings.member_service:
        parser.error("Store and membership service permissions require a retail position.")
    elif settings.role == "regional_manager" and not settings.region:
        parser.error("A regional manager requires --region.")
    elif settings.role == "headquarters" and (not settings.chain or settings.region):
        parser.error("Headquarters requires --chain and no --region.")

    engine = create_engine(os.environ["FT_MIGRATION_URL"], hide_parameters=True)
    try:
        with engine.begin() as db:
            code = issue_invite(db, settings.role, **assigned_scope(db, settings),
                                member_service=settings.member_service, hours=settings.hours)
    finally:
        engine.dispose()
    print(code)


if __name__ == "__main__":
    main()
