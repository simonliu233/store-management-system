from dataclasses import dataclass
from datetime import datetime
from uuid import UUID
from zoneinfo import ZoneInfo

RETAIL_ROLES = frozenset({"employee", "store_manager"})
REVIEWER_BY_AUTHOR = {"employee": "store_manager", "store_manager": "regional_manager"}


@dataclass(frozen=True)
class Store:
    id: UUID
    chain_id: UUID
    region_id: UUID
    code: str
    name: str
    timezone: str
    currency: str

    def day(self, instant):
        return instant.astimezone(ZoneInfo(self.timezone)).date()


@dataclass(frozen=True)
class Staff:
    id: UUID
    username: str
    chain_id: UUID
    role: str
    store_id: UUID | None
    region_id: UUID | None
    member_service: bool
    member_audit: bool
    session_hash: str
    expires_at: datetime

    def sees(self, store):
        return self.chain_id == store.chain_id and (
            self.role == "headquarters" or self.store_id == store.id
            or (self.role == "regional_manager" and self.region_id == store.region_id)
        )

    def scope(self, store=None):
        return {"staff_id": self.id, "chain_id": self.chain_id, "session_hash": self.session_hash,
                "store_id": store.id if store else None}


@dataclass(frozen=True)
class Device:
    id: UUID
    store: Store
    can_count: bool
    can_member: bool
    can_pos: bool

    def scope(self):
        return {"store_id": self.store.id, "chain_id": self.store.chain_id, "device_id": self.id}
