"""Places the phone notices, such as the gym and the usual shop.

Where a place is stays on the phone. The phone compares its own location and only reports "arrived"
and "left" here, so there are no coordinates on this server.
  visit: being there for a while is the achievement (the gym). It gets checked off.
  shop:  on arrival he sends what's on the list to buy there, if anything.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app import habits, tasks
from app.models import Habit, Place, Reminder, Settings
from app.timeutil import to_local, utcnow

log = logging.getLogger(__name__)

STAY = timedelta(minutes=20)  # shorter is walking past
LONGEST_STAY = timedelta(hours=12)  # after this, "left" must have got lost
FRESH = timedelta(minutes=10)  # a message about a shop is useless once they're home
SHOP_AGAIN = timedelta(hours=3)
NOTICED = "Looks like you went"
SUPPORTED = "app_places"  # set once this user's app has asked for its places, so it has the feature


async def _waiting(db: AsyncSession, place: Place, status: str = "cancelled") -> None:
    await db.execute(update(Reminder).where(Reminder.place_id == place.id, Reminder.status == "pending").values(status=status))


async def arrived(db: AsyncSession, settings: Settings, place: Place, at: datetime) -> None:
    if place.entered_at and at - place.entered_at < LONGEST_STAY:
        return  # the phone reports this again after a restart
    place.entered_at = at
    if place.kind == "visit":
        db.add(Reminder(kind="visit", due_at=at + STAY, text=place.name, follow_up=False, place_id=place.id))
        return
    if utcnow() - at > FRESH or (place.last_at and at - place.last_at < SHOP_AGAIN):
        return
    todo, _, _ = await tasks.lists(db, settings.timezone)
    if todo:
        place.last_at = at
        db.add(Reminder(kind="place", due_at=at, text=place.name, follow_up=False, place_id=place.id))


async def left(db: AsyncSession, settings: Settings, place: Place, at: datetime) -> None:
    if place.entered_at is None or at < place.entered_at:
        return
    if place.kind == "visit" and STAY <= at - place.entered_at < LONGEST_STAY:
        await visited(db, settings, place)
    await _waiting(db, place)
    place.entered_at = None


def _bare(name: str) -> str:
    """"the gym" is saved the way it fits in a sentence."""
    return re.sub(r"^(the|my) ", "", name.strip(), flags=re.IGNORECASE)


def _is_going_there(title: str, name: str) -> bool:
    """"Go to the gym" is done by being there. "Pack the gym bag" is not."""
    name = re.escape(_bare(name))
    return re.fullmatch(rf"(go(ing)? to |hit |visit )?(the |my )?{name}( session| workout| visit)?[.!]?", title.strip(), re.IGNORECASE) is not None


async def visited(db: AsyncSession, settings: Settings, place: Place) -> bool:
    """Check off a visit, at most once a day. Returns whether something was checked off."""
    tz, when = settings.timezone, place.entered_at
    if when is None:
        return False
    if place.last_at and to_local(place.last_at, tz).date() == to_local(when, tz).date():
        return False
    place.last_at = when
    todo, _, _ = await tasks.lists(db, tz)
    found = [t for t in todo if t.place_id == place.id or _is_going_there(t.title, place.name)]
    if not found:
        title = _bare(place.name)
        task = await tasks.add(db, title[0].upper() + title[1:], place_id=place.id)
        task.automatic = True
        found = [task]
    for task in found:
        await tasks.complete(db, task, note=NOTICED)
    if place.habit_id and found[0].habit_log_id is None and (habit := await db.get(Habit, place.habit_id)):
        entry, _ = await habits.log(db, habit, "noticed by the phone", when)
        found[0].habit_log_id = entry.id
    return True


async def forget(db: AsyncSession, place: Place) -> None:
    await _waiting(db, place)
    await db.delete(place)


async def by_name(db: AsyncSession, name: str) -> Place | None:
    return next((p for p in (await db.execute(select(Place))).scalars() if _bare(p.name).lower() == _bare(name).lower()), None)
