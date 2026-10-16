"""Persist and load frozen universes. A name can be used once: rebuilding "m2-dev" later would
produce a different list (the asset master changes daily), so it is refused rather than
silently replaced. Callers own the transaction."""

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import Universe
from app.universe.builder import UniverseBuild


class UniverseExistsError(Exception):
    pass


class UniverseNotFoundError(LookupError):
    pass


def persist(s: Session, build: UniverseBuild) -> Universe:
    if s.scalar(select(Universe.id).where(Universe.name == build.name)) is not None:
        raise UniverseExistsError(
            f"universe {build.name!r} already exists and is frozen; choose a new name"
        )
    row = Universe(
        name=build.name,
        kind=build.kind,
        label=build.label,
        generated_at=build.generated_at,
        as_of_session=build.as_of,
        rules=build.rules,
        members={"members": [m.as_dict() for m in build.selection.members]},
        symbol_count=len(build.selection.members),
        symbols_hash=build.symbols_hash,
        content_hash=build.content_hash,
        funnel=build.selection.funnel,
        excluded=build.selection.excluded,
        inputs=build.inputs,
        warning=build.warning,
    )
    s.add(row)
    s.flush()
    return row


def load(s: Session, name: str) -> Universe:
    row = s.scalar(select(Universe).where(Universe.name == name))
    if row is None:
        raise UniverseNotFoundError(f"no universe named {name!r}")
    return row


def list_universes(s: Session) -> list[Universe]:
    return list(s.scalars(select(Universe).order_by(Universe.id.desc())))
