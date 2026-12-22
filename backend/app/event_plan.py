"""Work out one day's events: which time each prayer uses, and its drive block.

plan_day is a pure function. It gets the calculated times, the masjid's
published times, and the drive times as arguments, and returns the events.
It never calls a database or a website, so every case is easy to test.

Which time each prayer uses:
1. At the masjid: the masjid's iqamah. If there's none that day, or the
   masjid's times couldn't be confirmed in the last 24 hours, the
   calculated start time. An iqamah is never made up.
2. At home: the main masjid's adhan time, if it's linked and its times are
   usable. Otherwise the calculated time.
3. Friday with Jumuah masjids: Dhuhr becomes Jumuah at the slot the
   Jumuah picker chose. If no slot is picked, Dhuhr follows the weekly grid.
4. Announced times (masjid_times/announced.py) win over MAWAQIT for the
   iqamah and Jumuah on their dates. Home prayers keep the adhan time.
   An announced iqamah outside the prayer's own time isn't used.

Busy times come first. It works in 2 passes:
1. Masjid prayers: at the masjid only if the drive, the "how early"
   minutes, and the prayer block are all free.
2. Every other prayer: at its normal time if that's free. Otherwise in the
   earliest free gap of at least 10 minutes before its time ends, avoiding
   the events pass 1 planned. No gap means a clash (see fit_prayers.py).

Events have no description, except a moved prayer, a clash, a Jumuah that
couldn't be at the user's pick, and an iqamah or Jumuah I entered by hand. Where each time came from is saved in
source_description and shown on the Settings page instead.

Every masjid prayer gets 2 events: a drive block from the leave time to
the arrival time, then the prayer block at the target time. Fajr, Asr, and
Maghrib blocks are 10 minutes, Dhuhr and Isha 15, and Jumuah uses the
masjid's own length (45 minutes when it isn't set).
No drive time means no drive block.

Reminders follow the user's 2 notification settings: drive blocks use
"before leaving", and every prayer at home uses "before home prayers".
Masjid prayer blocks (Jumuah too) never get one. None means no reminder at all.
"""

import logging
import re
import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from app.event_times import trip
from app.fit_prayers import Fit, PrayerWindow, busy_in, fit_prayer, is_empty, masjid_is_free, prayer_windows
from app.jumuah import DEFAULT_JUMUAH_MINUTES, JumuahChoice, JumuahSlot, choose_jumuah
from app.masjid_times.announced import AnnouncedDay, Rule
from app.masjid_times.source import JumuahTime
from app.masjid_times.store import MasjidTimes
from app.models import Masjid
from app.prayer_sync import ASR_NAMES, METHOD_NAMES, PRAYER_LENGTHS, PRAYER_TITLES, PRAYERS, event_end, source_description
from app.prayer_times import DailyPrayerTimes, PrayerTime, calculate_prayer_times
from app.user_settings import Setup

logger = logging.getLogger("app.event_plan")

FRIDAY = 4
# A fixed namespace, so a drive block's ID only depends on its prayer event's ID.
DRIVE_NAMESPACE = uuid.UUID("5b0d6f5e-8c1a-4e8e-9a43-1f6b2f1c7d10")


def drive_event_id(prayer_event_id: uuid.UUID) -> uuid.UUID:
    """The drive block's own stable ID, made from its prayer event's ID.

    Running again gives the same ID, so Google refuses a copy (409) the
    same way it does for prayer events.
    """
    return uuid.uuid5(DRIVE_NAMESPACE, f"drive:{prayer_event_id}")


@dataclass(frozen=True)
class PlannedEvent:
    local_date: date
    prayer: str
    starts_at: datetime
    ends_at: datetime
    time_zone: str
    source_description: str
    place: str
    masjid_id: uuid.UUID | None
    summary: str
    description: str
    # "prayer" or "drive"
    kind: str = "prayer"
    color_id: str | None = None
    reminder_minutes: int | None = None
    # "normal", "moved", or "clash". Saved, but not sent to Google.
    fit: str = "normal"
    # Masjid prayer blocks only. None for everything else (see masjid_location).
    location: str | None = None

    def values(self) -> dict:
        return {
            "starts_at": self.starts_at,
            "ends_at": self.ends_at,
            "time_zone": self.time_zone,
            "source_description": self.source_description,
            "place": self.place,
            "masjid_id": self.masjid_id,
            "summary": self.summary,
            "description": self.description,
            "color_id": self.color_id,
            "reminder_minutes": self.reminder_minutes,
            "fit": self.fit,
            "location": self.location,
        }


def _short_clock(moment: datetime) -> str:
    """7:23 pm"""
    hour = moment.hour % 12 or 12
    return f"{hour}:{moment.minute:02} {'am' if moment.hour < 12 else 'pm'}"


def method_text(prayer: PrayerTime) -> str:
    """"ISNA, standard Asr", plus the high latitude rule when one was used."""
    parts = [METHOD_NAMES[prayer.method], ASR_NAMES[prayer.asr_method]]
    if prayer.high_latitude_rule:
        parts.append(prayer.high_latitude_rule.value.replace("_", " ") + " rule")
    return ", ".join(parts)


def date_text(moment: datetime, time_zone: str) -> str:
    """Oct 25, 2026"""
    local = moment.astimezone(ZoneInfo(time_zone))
    return f"{local:%b} {local.day}, {local.year}"


def at_local(local_date: date, clock: time, time_zone: str) -> datetime:
    """A masjid's clock time on a local date. The zone decides the offset for
    that date, so daylight saving is right without adding any hours."""
    return datetime.combine(local_date, clock, tzinfo=ZoneInfo(time_zone))


def _updated(times: MasjidTimes, user_zone: str) -> str:
    changed = times.last_changed_at or times.last_success_at
    return date_text(changed, user_zone)


def duration_text(minutes: int) -> str:
    """"42 minutes", "1 hour", "1 hour 12 minutes"."""
    hours, rest = divmod(minutes, 60)
    parts = []
    if hours:
        parts.append(f"{hours} hour{'s' if hours != 1 else ''}")
    if rest or not hours:
        parts.append(f"{rest} minute{'s' if rest != 1 else ''}")
    return " ".join(parts)


def moved_text(title: str, start: datetime, placed: datetime) -> str:
    """How far after the prayer's start time it was placed. The app only knows
    when the user is busy, never what the event is."""
    minutes = round((placed.astimezone(UTC) - start.astimezone(UTC)).total_seconds() / 60)
    if minutes == 0:
        when = f"at {title}'s start time"
    elif minutes > 0:
        when = f"{duration_text(minutes)} after {title}'s start time"
    else:
        when = f"{duration_text(-minutes)} before {title}'s start time"
    return f"Moved because of an event in your calendar ({when})."


def busy_text(start: datetime, end: datetime, local_date: date, time_zone: str) -> str:
    """"4:30 to 6:15 pm", or "11:30 am to 1:15 pm". A time on another day gets its date, like "Oct 26, 11:00 pm"."""
    zone = ZoneInfo(time_zone)
    start, end = start.astimezone(zone), end.astimezone(zone)
    other_day = start.date() != local_date or end.date() != local_date
    same_half = not other_day and (start.hour < 12) == (end.hour < 12)

    def when(moment: datetime, suffix: bool) -> str:
        clock = _short_clock(moment) if suffix else _short_clock(moment).rsplit(" ", 1)[0]
        return f"{moment:%b} {moment.day}, {clock}" if moment.date() != local_date else clock

    return f"{when(start, not same_half)} to {when(end, True)}"


def clash_text(title: str, busy: list[tuple[datetime, datetime]] = (), local_date: date | None = None, time_zone: str = "") -> str:
    """The clash description. Busy times only, never what the event is, since the app never sees that."""
    text = f"Your event covers all of {title}'s time today, so figure out a way to fit it in."
    if busy and local_date is not None:
        text += " Busy from " + " and ".join(busy_text(s, e, local_date, time_zone) for s, e in busy) + "."
    return text


@dataclass(frozen=True)
class MasjidContext:
    """Everything plan_day needs to know about one of the user's masjids."""

    masjid: Masjid
    label: str  # "KMA" or the masjid's name
    time_zone: str  # the masjid's own time zone, for its published times
    times: MasjidTimes | None  # None when it isn't linked to a source
    drive_seconds: int | None
    # How long this masjid's Jumuah takes. None means unknown, so 45 is used.
    jumuah_minutes: int | None = None

    @property
    def jumuah_length(self) -> int:
        return self.jumuah_minutes or DEFAULT_JUMUAH_MINUTES


def _masjid_events(
    setup: Setup,
    local_date: date,
    prayer: str,
    title: str,
    where: MasjidContext,
    target: datetime,
    source: str,
    user_zone: str,
    length: timedelta | None = None,
    early: int | None = None,
    fit: str = "normal",
    description: str = "",
) -> list[PlannedEvent]:
    """The drive block (when the drive time is known) and the prayer block."""
    events = []
    early = setup.arrive_early_minutes if early is None else early
    planned = trip(target, early, where.drive_seconds)
    if planned.leave_at is not None and planned.leave_at < planned.arrive_at:
        events.append(
            PlannedEvent(
                local_date=local_date,
                prayer=prayer,
                kind="drive",
                starts_at=planned.leave_at,
                ends_at=planned.arrive_at,
                time_zone=user_zone,
                source_description="OpenRouteService",
                place="masjid",
                masjid_id=where.masjid.id,
                summary=f"Drive to {where.label}",
                description="",
                color_id=setup.drive_color_id,
                reminder_minutes=setup.leave_reminder_minutes,
            )
        )
    events.append(
        PlannedEvent(
            local_date=local_date,
            prayer=prayer,
            starts_at=target,
            ends_at=event_end(target, length or PRAYER_LENGTHS[prayer]),
            time_zone=user_zone,
            source_description=source,
            place="masjid",
            masjid_id=where.masjid.id,
            summary=f"{title} at {where.label}",
            description=description,
            color_id=setup.prayer_color_id,
            fit=fit,
            location=masjid_location(where.masjid),
        )
    )
    return events


# A Canadian postal code, like "K1V 2P1", with the comma or space before it.
POSTAL_CODE = re.compile(r",?\s*\b[A-Za-z]\d[A-Za-z][ -]?\d[A-Za-z]\d\b")


def masjid_location(masjid: Masjid) -> str | None:
    """A masjid prayer's Google Calendar location: its name and public address.

    "Barrhaven Islamic Centre, 3971 Greenbank Road, Ottawa", or just the
    name when no address is saved. A postal code is taken out. A masjid a
    user picked by typing an address gets none: that address is only what
    one user typed, so it isn't a public address and could be close to home.
    """
    if masjid.source == "user":
        return None
    address = POSTAL_CODE.sub("", masjid.address).strip(" ,") if masjid.address else None
    return ", ".join(part for part in (masjid.name, address) if part) or None


def _announced(context: MasjidContext | None, local_date: date) -> AnnouncedDay | None:
    return context.times.announced_day(local_date) if context and context.times else None


def _jumuah_times(context: MasjidContext, local_date: date) -> tuple[tuple[JumuahTime, ...], bool]:
    """This Friday's Jumuah times at one masjid, and whether they're announced ones."""
    announced = _announced(context, local_date)
    if announced and announced.jumuah:
        return announced.jumuah, True
    return (context.times.jumuah_on(local_date) if context.times else ()), False


def jumuah_slots(jumuah: list[MasjidContext], local_date: date) -> list[JumuahSlot]:
    """Every Jumuah slot from the user's Jumuah masjids on this Friday."""
    slots = []
    for context in jumuah:
        for slot in _jumuah_times(context, local_date)[0]:
            slots.append(JumuahSlot(context.masjid.id, slot.order, at_local(local_date, slot.time, context.time_zone)))
    return slots


def choose(
    setup: Setup, local_date: date, jumuah: list[MasjidContext], busy: list[tuple[datetime, datetime]]
) -> JumuahChoice:
    """The Jumuah for this Friday, using the user's pick and their busy times."""
    return choose_jumuah(
        jumuah_slots(jumuah, local_date),
        setup.jumuah_pick,
        {c.masjid.id: c.drive_seconds for c in jumuah},
        setup.jumuah_arrive_early_minutes,
        {c.masjid.id: c.jumuah_length for c in jumuah},
        busy,
        listed_order=[c.masjid.id for c in jumuah],
    )


def _jumuah(
    setup: Setup,
    local_date: date,
    jumuah: list[MasjidContext],
    user_zone: str,
    busy: list[tuple[datetime, datetime]],
    upcoming_friday: date | None,
) -> list[PlannedEvent] | None:
    """Friday's Jumuah events, or None when there's no Jumuah to put in.

    MAWAQIT only holds this week's Jumuah times, so only the coming Friday
    gets them. A later Friday gets Jumuah only when a masjid announced its
    times for it. Other Fridays follow the weekly grid for Dhuhr.
    """
    announced = any(_jumuah_times(c, local_date)[1] for c in jumuah)
    if local_date != upcoming_friday and not announced:
        return None
    choice = choose(setup, local_date, jumuah, busy)
    if choice.window is None:
        return None
    where = next(c for c in jumuah if c.masjid.id == choice.window.slot.masjid_id)
    by_hand = ""
    if _jumuah_times(where, local_date)[1]:
        label = _announced(where, local_date).jumuah_label
        source = f"{where.label} Jumuah ({label or where.times.announcement.label})"
        by_hand = source if label else ""
    else:
        source = f"{where.label} Jumuah ({where.times.source_label}, updated {_updated(where.times, user_zone)})"
    # Only when the user's pick couldn't be used: it clashes, it isn't on this
    # Friday, or every Jumuah clashes. A Jumuah at the pick has no reason to give.
    pick = setup.jumuah_pick
    at_pick = pick is not None and (choice.window.slot.masjid_id, choice.window.slot.order) == (pick.masjid_id, pick.order)
    description = choice.reason if choice.fit == "clash" or (pick is not None and not at_pick) else ""
    description = " ".join(text for text in (description, by_hand) if text)
    return _masjid_events(
        setup, local_date, "dhuhr", "Jumuah", where, choice.window.slot.starts_at, source, user_zone,
        timedelta(minutes=where.jumuah_length), early=setup.jumuah_arrive_early_minutes, fit=choice.fit,
        description=description,
    )


def _home_time(
    name: str, local_date: date, day: DailyPrayerTimes, main: MasjidContext | None, main_day
) -> tuple[datetime, str]:
    """A prayer's start at home, and where it came from."""
    if main_day is not None:
        target = at_local(local_date, main_day.adhan[name], main.time_zone)
        return target, f"{main.label} adhan time ({main.times.source_label})"
    calculated: PrayerTime = getattr(day, name)
    return calculated.time, source_description(calculated)


def announced_iqamah(
    rule: Rule, name: str, local_date: date, day: DailyPrayerTimes, main: MasjidContext, main_day
) -> tuple[datetime, str]:
    """An announced iqamah, and where it came from.

    An offset counts from the masjid's adhan on MAWAQIT when its times are
    usable, otherwise from the calculated adhan. Sunset is the Maghrib adhan,
    since Maghrib starts at sunset. The minutes are added in real time
    (UTC), so a clock change can't stretch or shrink them.
    """
    label = rule.label or main.times.announcement.label
    if rule.clock is not None:
        return at_local(local_date, rule.clock, main.time_zone), f"{main.label} iqamah ({label})"
    base_prayer = name if rule.base == "adhan" else "maghrib"
    base_name = "adhan" if rule.base == "adhan" else "sunset"
    if main_day is not None:
        base = at_local(local_date, main_day.adhan[base_prayer], main.time_zone)
        where = f"{main.label}'s {base_name} time from {main.times.source_label}"
    else:
        calculated: PrayerTime = getattr(day, base_prayer)
        base = calculated.time
        where = f"the calculated {base_name} time ({method_text(calculated)})"
    zone = base.tzinfo
    target = (base.astimezone(UTC) + timedelta(minutes=rule.minutes)).astimezone(zone)
    minutes = f"{rule.minutes} minute{'s' if rule.minutes != 1 else ''}"
    return target, f"{main.label} iqamah ({label}: {minutes} after {where})"


def _in_its_time(name: str, target: datetime, day: DailyPrayerTimes) -> bool:
    """Not before the calculated adhan, and a Fajr is done by sunrise.

    An announced clock time can stay in use for months while the adhan
    moves. KMA's 2:45 pm Asr is before the adhan from January 30, 2027.
    """
    if target < getattr(day, name).time:
        return False
    return name != "fajr" or event_end(target, PRAYER_LENGTHS[name]) <= day.sunrise.time


def _masjid_time(
    name: str, local_date: date, day: DailyPrayerTimes, main: MasjidContext, main_day, user_zone: str
) -> tuple[datetime, str, str]:
    """A masjid prayer's target (the iqamah, or the calculated start), where it came from, and its description."""
    announced = _announced(main, local_date)
    if announced and name in announced.iqamah:
        rule = announced.iqamah[name]
        target, source = announced_iqamah(rule, name, local_date, day, main, main_day)
        if _in_its_time(name, target, day):
            return target, source, f"{main.label} iqamah ({rule.label})" if rule.label else ""
    calculated: PrayerTime = getattr(day, name)
    iqamah = main_day.iqamah.get(name) if main_day else None
    if iqamah is not None:
        source = f"{main.label} iqamah ({main.times.source_label}, updated {_updated(main.times, user_zone)})"
        return at_local(local_date, iqamah, main.time_zone), source, ""
    return calculated.time, f"Calculated start time ({method_text(calculated)}). {main.label}'s iqamah time isn't available.", ""


def _windows(
    local_date: date,
    day: DailyPrayerTimes,
    next_day: DailyPrayerTimes | None,
    main: MasjidContext | None,
    main_day,
) -> dict[str, PrayerWindow]:
    """Each prayer's window, from the same start times home prayers use."""
    starts = {name: _home_time(name, local_date, day, main, main_day)[0] for name in PRAYERS}
    next_date = local_date + timedelta(days=1)
    if next_day is None:
        next_day = calculate_prayer_times(day.latitude, day.longitude, next_date, day.timezone, day.method, day.asr_method)
    next_main = main.times.usable_day(next_date) if main and main.times else None
    next_fajr = _home_time("fajr", next_date, next_day, main, next_main)[0]
    # MAWAQIT's sunrise isn't saved, so Fajr ends at the calculated sunrise
    # (rounded down, the safe side).
    windows = prayer_windows(starts, day.sunrise.time, next_fajr)
    if main_day is None:
        return windows
    # A masjid's times can give an empty window, like a Fajr adhan after the
    # calculated sunrise. Nothing could fit, so every busy prayer would clash.
    # The calculated window is used for that prayer instead.
    calculated = {name: getattr(day, name).time for name in PRAYERS}
    fallback = prayer_windows(calculated, day.sunrise.time, next_day.fajr.time)
    for name, window in windows.items():
        if is_empty(window):
            logger.warning("Masjid %s gives an empty %s window on %s, so the calculated one is used", main.masjid.id, name, local_date)
            windows[name] = fallback[name]
    return windows


def _home_event(
    setup: Setup, local_date: date, name: str, fit: Fit, source: str, summary: str, description: str, user_zone: str
) -> PlannedEvent:
    return PlannedEvent(
        local_date=local_date,
        prayer=name,
        starts_at=fit.starts_at,
        ends_at=event_end(fit.starts_at, fit.length),
        time_zone=user_zone,
        source_description=source,
        place="home",
        masjid_id=None,
        summary=summary,
        description=description,
        color_id=setup.prayer_color_id,
        reminder_minutes=setup.home_reminder_minutes,
        fit=fit.kind,
    )


def plan_day(
    setup: Setup,
    local_date: date,
    day: DailyPrayerTimes,
    main: MasjidContext | None,
    jumuah: list[MasjidContext],
    busy: list[tuple[datetime, datetime]] | None = None,
    upcoming_friday: date | None = None,
    next_day: DailyPrayerTimes | None = None,
    now: datetime | None = None,
) -> list[PlannedEvent]:
    """Every event for one day: 5 prayer blocks, plus a drive block before each masjid prayer.

    busy: the user's busy times. Empty means nothing moves.
    next_day: tomorrow's calculated times, for when Isha ends.
    now: a moved prayer never starts before it.
    """
    user_zone = day.timezone
    busy = busy or []
    main_day = main.times.usable_day(local_date) if main and main.times else None
    windows = _windows(local_date, day, next_day, main, main_day) if busy else None

    friday: list[PlannedEvent] = []
    if local_date.weekday() == FRIDAY and jumuah:
        friday = _jumuah(setup, local_date, jumuah, user_zone, busy, upcoming_friday) or []
    names = [n for n in PRAYERS if not (n == "dhuhr" and friday)]  # Jumuah took Dhuhr's place

    # Pass 1: masjid prayers whose whole trip is free.
    at_masjid: dict[str, list[PlannedEvent]] = {}
    # The normal time (the iqamah, or the start), and where it came from.
    not_at_masjid: dict[str, tuple[datetime, str]] = {}
    for name in names:
        if setup.place_for(local_date.weekday(), name) != "masjid":
            continue
        target, source, description = _masjid_time(name, local_date, day, main, main_day, user_zone)
        length = PRAYER_LENGTHS[name]
        if masjid_is_free(target, setup.arrive_early_minutes, main.drive_seconds, length, busy):
            at_masjid[name] = _masjid_events(
                setup, local_date, name, PRAYER_TITLES[name], main, target, source, user_zone, description=description
            )
        else:
            not_at_masjid[name] = (target, source)

    # Pass 2: every other prayer. A moved one avoids the app's own events too.
    taken = [(e.starts_at, e.ends_at) for e in friday + [e for events in at_masjid.values() for e in events]]
    placed: dict[str, PlannedEvent] = {}
    for name in names:
        if name in at_masjid:
            continue
        length = PRAYER_LENGTHS[name]
        if name in not_at_masjid:
            normal, source = not_at_masjid[name]
        else:
            normal, source = _home_time(name, local_date, day, main, main_day)
        fit = fit_prayer(windows[name], normal, length, busy, taken, now) if windows else Fit("normal", normal, length)
        title = PRAYER_TITLES[name]
        if fit.kind == "normal" and name not in not_at_masjid:
            # Just the prayer's name. Only masjid prayers say where.
            event = _home_event(setup, local_date, name, fit, source, title, "", user_zone)
        elif fit.kind == "clash":
            description = clash_text(title, busy_in(windows[name], busy), local_date, user_zone)
            event = _home_event(setup, local_date, name, fit, source, f"{title} (clash)", description, user_zone)
        else:
            # Moved in time, or a masjid prayer prayed at home instead.
            moved = Fit("moved", fit.starts_at, fit.length)
            description = moved_text(title, windows[name].starts_at, fit.starts_at)
            event = _home_event(setup, local_date, name, moved, source, title, description, user_zone)
        taken.append((event.starts_at, event.ends_at))
        placed[name] = event

    planned = list(friday)
    for name in names:
        planned.extend(at_masjid.get(name) or [placed[name]])
    return planned
