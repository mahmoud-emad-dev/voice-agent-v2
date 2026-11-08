"""Register the configured sites and their tenants, so state rows have owners to point to.

The site profiles stay configuration (sites.toml, shipped with the release); the database
holds only their identity and ownership. Startup adds what is missing and refuses a site
that the database records under another tenant: moving a site between tenants would hand
its visitors' state to someone else, which only an explicit operation may do.
"""

from collections.abc import Mapping

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncEngine

from vagent.adapters.outbound.postgres.schema import sites as site_rows
from vagent.adapters.outbound.postgres.schema import tenants
from vagent.domain.sites import Site


async def register_sites(engine: AsyncEngine, sites: Mapping[str, Site]) -> None:
    async with engine.begin() as db:
        owners = sorted({site.tenant_id for site in sites.values()})
        await db.execute(
            insert(tenants).on_conflict_do_nothing(), [{"id": tenant} for tenant in owners]
        )
        await db.execute(
            insert(site_rows).on_conflict_do_nothing(),
            [{"id": site.site_id, "tenant_id": site.tenant_id} for site in sites.values()],
        )
        stored = await db.execute(
            select(site_rows.c.id, site_rows.c.tenant_id).where(site_rows.c.id.in_(list(sites)))
        )
        for site_id, tenant_id in stored:
            if tenant_id != sites[site_id].tenant_id:
                raise ValueError(
                    f"site {site_id} belongs to tenant {tenant_id} in the database,"
                    f" to {sites[site_id].tenant_id} in the site configuration"
                )
