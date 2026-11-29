"""App-wide values (the catalog version), and the startup job that encrypts rows written before
encryption."""
from __future__ import annotations

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from atlas.infra.db import models as m


class MetaRepo:
    def __init__(self, s: AsyncSession) -> None:
        self.s = s

    async def get(self, key: str) -> str | None:
        """An app-wide value by key, or None."""
        row = await self.s.get(m.AppMeta, key)
        return row.value if row else None

    async def put(self, key: str, value: str) -> None:
        """Set an app-wide value."""
        row = await self.s.get(m.AppMeta, key)
        if row is None:
            self.s.add(m.AppMeta(key=key, value=value))
        else:
            row.value = value

    async def catalog_version(self) -> int:
        """The tool catalog's version number."""
        row = await self.s.get(m.AppMeta, "catalog_version")
        return int(row.value) if row else 0

    async def bump_catalog(self) -> int:
        """Increase the tool catalog's version number; the new number."""
        row = await self.s.get(m.AppMeta, "catalog_version")
        if row is None:
            row = m.AppMeta(key="catalog_version", value="0")
            self.s.add(row)
        row.value = str(int(row.value) + 1)
        return int(row.value)


async def seal_existing(s: AsyncSession) -> None:
    """Encrypt rows written before these columns were encrypted. Migrations don't have the key, so this runs at startup;
    once done it finds nothing."""
    for model, columns, plain in (
            (m.RunRow, ("request", "snapshot"), "runs.snapshot NOT LIKE 'enc1:%' OR runs.request NOT LIKE 'enc1:%'"),
            (m.Memory, ("value",), "memories.value NOT LIKE 'enc1:%'"),
            (m.AuditRow, ("reasons",), "audit_log.reasons NOT LIKE 'enc1:%'")):
        for row in (await s.execute(select(model).where(text(plain)))).scalars():
            for column in columns:
                flag_modified(row, column)
