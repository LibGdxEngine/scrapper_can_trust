"""The owner's view of a client's leads: list them, set their status, delete them.

The terminal (`run.py leads`) and the web app call these functions and nothing
else for lead records, so the rules are in one place:

- every function takes the client, and a lead is looked up by (client, key):
  another client's lead is "not found", the same as one that never existed;
- a deleted lead is a tombstone (`Store.tombstone_item`: data blanked, key and
  status `deleted` kept so no later run collects it again). It is not listed,
  it cannot get a status, and deleting it again is "not found";
- the statuses an owner may set are `OWNER_STATUSES`. `new` is the status a
  lead has until someone sets one, and `approved_dry_run` is set by code when
  a dry-run send was approved (a goal's `Deliver.parent_status`); the owner
  does not set either. Setting a status never needs a run: it changes the
  record, and the goals that select leads by status read it from there.

Errors are LookupError (no such lead) and ValueError (a status the owner may
not set); both carry a sentence for the owner.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from marketing.core.store import Item, Store
from marketing.goals.definitions import find_leads

# The record kind of a lead is the one the find_leads goal writes: read from
# its spec, not repeated, so a rename there cannot leave this module on a kind
# nothing writes.
LEAD_KIND = find_leads.SPEC.item.kind
OWNER_STATUSES = ("contacted", "replied", "do_not_contact")


@dataclass(frozen=True)
class LeadRow:
    """One lead as a surface shows it."""
    key: str
    company: str
    status: str
    website: str
    region: str
    contacts: tuple[str, ...]   # "<type>: <value>", one per contact
    source_url: str
    run_id: int
    created_at: float


def _row(item: Item) -> LeadRow:
    data: dict[str, Any] = item.data
    contacts = tuple(f"{c.get('type', '?')}: {c.get('value', '')}"
                     for c in data.get("contacts") or [] if isinstance(c, dict))
    return LeadRow(key=item.item_key, company=str(data.get("company", "")), status=item.status,
                   website=str(data.get("website", "")), region=str(data.get("region", "")),
                   contacts=contacts, source_url=item.source_url or str(data.get("source_url", "")),
                   run_id=item.run_id, created_at=item.created_at)


def _find(store: Store, client: str, key: str) -> Item:
    item = store.get_item_by_key(kind=LEAD_KIND, item_key=key, client=client)
    if item is None or item.deleted:
        raise LookupError(f"There is no lead {key!r} for this client.")
    return item


def list_leads(store: Store, client: str, *, statuses: Sequence[str] | None = None) -> list[LeadRow]:
    """The client's leads, oldest first, deleted ones left out. `statuses` keeps only those statuses."""
    items = store.list_items(client=client, kind=LEAD_KIND)
    return [_row(item) for item in items
            if not item.deleted and (statuses is None or item.status in statuses)]


def get_lead(store: Store, client: str, key: str) -> LeadRow:
    """One lead; LookupError when the client has no such lead (or deleted it)."""
    return _row(_find(store, client, key))


def set_lead_status(store: Store, client: str, key: str, status: str) -> LeadRow:
    """Set the status of a lead to one of OWNER_STATUSES.

    ValueError for any other status (checked first, so a bad status says so
    even for a lead that does not exist); LookupError for a lead the client
    does not have, a deleted one included.
    """
    if status not in OWNER_STATUSES:
        raise ValueError(f"{status!r} is not a status you can set. Use one of: {', '.join(OWNER_STATUSES)}.")
    item = _find(store, client, key)
    return _row(store.set_item_status(item.id, status))


def delete_lead(store: Store, client: str, key: str) -> None:
    """Delete a lead: a tombstone that keeps its key, so it is never collected again."""
    store.tombstone_item(_find(store, client, key).id)
