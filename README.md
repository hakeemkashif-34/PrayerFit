# PrayerFit

PrayerFit syncs your 5 daily prayers and your masjid's iqamah times to Google Calendar, and plans them around your day.

[![Live site](https://img.shields.io/badge/live-prayerfit.me-2e7d32)](https://prayerfit.me)
[![Tests](https://github.com/hakeemkashif-34/PrayerFit/actions/workflows/tests.yml/badge.svg?branch=main)](https://github.com/hakeemkashif-34/PrayerFit/actions/workflows/tests.yml)
![Python](https://img.shields.io/badge/Python-3.13-3776AB?logo=python&logoColor=white)
![React](https://img.shields.io/badge/React-19-20232A?logo=react&logoColor=61DAFB)
![TypeScript](https://img.shields.io/badge/TypeScript-6-3178C6?logo=typescript&logoColor=white)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-17-4169E1?logo=postgresql&logoColor=white)
![Docker](https://img.shields.io/badge/Docker-Compose-2496ED?logo=docker&logoColor=white)
![Azure](https://img.shields.io/badge/Azure-Linux%20VM-0078D4?logo=microsoftazure&logoColor=white)

## 🌐 Try it

[prayerfit.me](https://prayerfit.me)

Sign in with Google, answer a few setup questions, and a "Prayers" calendar appears in your Google Calendar.

It's live, with 70+ users in Ottawa.

## 🎬 Overview (animated)

A short animated video on what PrayerFit does.

https://github.com/user-attachments/assets/e6288f7e-c73b-43af-aa50-810d5bc6fed8

## 📱 Demo

Setting up PrayerFit and connecting it to Google Calendar.

https://github.com/user-attachments/assets/692cedce-c39d-45ee-bee5-ea631ed26695

## 🧩 The problem

1. Prayer times shift by minutes every day, and by an hour at daylight saving.
2. Each masjid sets its own iqamah and Jumuah times, and changes them.
3. Classes, work, and commutes clash with prayers.

## ✅ How PrayerFit fixes it

1. **Prayers at home**: up-to-date times for your location. They come from your masjid's published adhan times when it has them, and from my own calculation (ISNA, standard Asr) when it doesn't.
2. **Prayers at the masjid**: your masjid's real iqamah times, plus a drive block before each one so you know when to leave.
3. **Planned around your day**: prayers move when your calendar changes.

Also:

1. A separate "Prayers" calendar, so your other events are never touched. Every event is private.
2. The next 14 days are always in your calendar.
3. Jumuah: it uses the slot you picked (1st, 2nd, or 3rd), or the earliest one that fits your Friday.
4. Popup reminders before you leave for the masjid and before home prayers (5 minutes by default, or off).
5. A Settings page to change any answer, and to see where each time came from.
6. A button that deletes your account, the Prayers calendar, and everything stored.

## 🗓️ How it plans around your day

Your calendar events come first, and prayers work around them. The app only sees when you're busy, never what your events are.

The "normal time" is the iqamah for a masjid prayer, and the adhan for a prayer at home.

For each prayer, each day:

```
if it's a masjid prayer:
    if the drive, the "how early" minutes, and the prayer are all free:
        pray at the masjid at iqamah, and stop
    else:
        it can't be at the masjid today, so plan it at home
if the normal time is free:
    pray at the normal time
else if there's a free gap of at least 10 minutes between the prayer's start and end:
    pray in the earliest one
else:
    keep it at the normal time, flagged as a clash
```

1. Each prayer's time ends at: Fajr, sunrise. Dhuhr, Asr. Asr, Maghrib. Maghrib, Isha. Isha, midnight (halfway between Maghrib and the next Fajr).
2. A prayer shrinks to fit a short gap, down to 10 minutes.
3. A moved prayer never goes in the past, and never overlaps another prayer or drive block the app already planned.
4. Jumuah uses your pick if it fits, otherwise the earliest Jumuah that fits, and the 1st Jumuah, flagged, if none do.
5. All-day events, like a trip or "out of office", don't count as busy.

**Example.** You usually pray Isha at KMA. Adhan is 7:23 pm, iqamah is 7:40 pm, and the drive is 10 minutes. Tonight you're driving home from university from 7:00 to 7:50 pm.

1. The masjid trip would start at 7:25 pm, while you're still driving, so Isha can't be at the masjid tonight.
2. The normal time, 7:40 pm, is also busy.
3. The earliest free time after Isha starts is 7:50 pm, so Isha goes in at 7:50 pm, at home, right after the drive.
4. Its description says `Moved because of an event in your calendar (27 minutes after Isha's start time).`

It stays up to date with 3 cycles:

1. **Every 5 minutes**: checks your busy times for today and tomorrow, and moves prayers.
2. **Every 6 hours**: reads each masjid's MAWAQIT page for new times.
3. **Every night at 3:00 am in your time zone**: adds the next day, keeping 14 days ahead.

More detail, with more examples: [Moving prayers around your calendar](docs/TECHNICAL.md#moving-prayers-around-your-calendar).

## 🏗️ How it's built

Over 290 commits, 24 API endpoints, and 25 masjids around Ottawa in my list.

### Architecture

```mermaid
flowchart LR
    browser["Browser"] --> caddy

    subgraph vm["Docker Compose on an Azure Linux VM"]
        caddy["Caddy (HTTPS)"] --> nginx["nginx"]
        nginx --> site["React site"]
        nginx -->|"/api and /auth"| api["FastAPI backend"]
        worker["Worker (background jobs)"]
        api --> db[("Postgres")]
        worker --> db
    end

    subgraph outside["Outside services"]
        google["Google Calendar"]
        mawaqit["MAWAQIT"]
        photon["Photon"]
        ors["OpenRouteService"]
    end

    api --> outside
    worker --> outside
```

### Tech stack

| Area | Tools |
|---|---|
| Frontend | React 19, TypeScript 6, Vite 8, served by nginx |
| Backend | Python 3.13, FastAPI, SQLAlchemy, a background worker in the same codebase |
| Database | PostgreSQL 17, Alembic migrations |
| Auth | Google sign-in on the server with PKCE, Fernet-encrypted tokens, HttpOnly session cookie |
| Infrastructure | Docker Compose, Caddy (Let's Encrypt HTTPS), Azure Linux VM (Ubuntu 24.04, Arm64) in Canada Central |
| Testing and CI | pytest, Playwright, GitHub Actions |

### Key points

1. Prayer times are calculated in my own code, and the tests check them against 2 other libraries (adhanpy and praytimes). [Prayer times](docs/TECHNICAL.md#prayer-times)
2. Masjid times come from each masjid's public MAWAQIT page, with fallbacks: last good times for up to 7 days, then calculated times. Masjid ar-Rahmah isn't on MAWAQIT, so it has its own adapter for its website. [Masjid times](docs/TECHNICAL.md#masjid-times-from-mawaqit)
3. Google sign-in is done on the server with state checks and PKCE. Google tokens are encrypted in the database, and the browser only gets an HttpOnly cookie. [Sign-in](docs/TECHNICAL.md#google-sign-in-and-google-calendar)
4. Least-privilege scopes: only `calendar.app.created` (manage the calendar the app made, nothing else) and `calendar.freebusy` (when you're busy, never what your events are).
5. No duplicate events: the app's own event ID is reused as Google's event ID, so a retry gets a 409 from Google and updates instead of adding a copy.
6. Background jobs are saved with stable IDs like `nightly:<user id>:2026-10-24` before they run, so they never run twice. [Nightly job](docs/TECHNICAL.md#nightly-job)
7. Security: HTTPS, a ufw firewall, SSH keys only, no public database port, and secrets never in the repo. [Hosting](docs/TECHNICAL.md#hosting)

## 🧠 Challenges and what I learned

### 1. Planning prayers around real life

**The problem**: fit each prayer around the user's calendar, every day, for every user.

**Why it was hard**:

1. A prayer has a deadline. Its window ends at the next prayer, or at sunrise or midnight.
2. A masjid prayer also needs the drive to be free, not just the prayer.
3. The app can't see event details. Free/busy only gives start and end times, so it can't tell an all-day event from a long one.
4. It reruns every 5 minutes, so the same input has to give the same answer, or prayers would jump around.

**What I did**: the checks run in a fixed order.

1. Masjid prayers first: at the masjid only if the whole trip, from leaving home to the end of the prayer, is free.
2. Then every other prayer: at its normal time if that's free.
3. Otherwise the earliest free gap of at least 10 minutes in its window, not in the past, and not on top of the app's own events.
4. Otherwise it stays put, flagged as a clash.

Busy blocks of 23 hours or more are treated as all-day events and ignored (23, not 24, because the spring daylight saving day is 23 hours). Events that already started are never moved. If Google doesn't answer, nothing changes until the next check.

### 2. Masjid times that lag behind the masjid

**The problem**: a masjid's MAWAQIT page sometimes shows old times.

**Why it was hard**: it happens most around daylight saving and for Jumuah. In November 2026, KMA announced new iqamah and Jumuah times for the clock change, but its MAWAQIT page still showed the old ones. A wrong time means a missed prayer, and I never want to guess one.

**What I did**: each masjid time comes from the first of these that works.

1. **Announced times**: the masjid's own announcement, typed by hand into a JSON file per masjid (`backend/app/masjid_times/announced/`). Every change goes through a reviewed PR. Each entry covers a date range and overrides MAWAQIT's iqamah or Jumuah inside it. [Announced times](docs/TECHNICAL.md#announced-times)
2. **MAWAQIT**: read every 6 hours. Each read saves the next 30 days.
3. **Last good times**: if MAWAQIT can't be read, the saved times are used for up to 7 days, and Settings shows a notice.
4. **Calculated times**: after that, or for a masjid with no source. A calculated start is never later than the iqamah, so you're early, never late.

An iqamah that's missing is never made up.

### 3. Retries without duplicates, and daylight saving

**The problem**: a timeout, a retry, or a second worker must never add a copy of an event or run a job twice. And daylight saving must never shift a day.

**Why it was hard**: Google can save an event and still time out before it answers. And in Toronto, 2:00 am doesn't exist on the spring-forward day, and one day a year is 23 hours.

**What I did**:

1. Stable IDs for events: each prayer's database ID is also its Google event ID.
2. Stable IDs for jobs: each job is saved before it runs, and claimed in one database update, so only one worker gets it.
3. Local dates: the next day is the next calendar date, never "now plus 24 hours".
4. The nightly job runs at 3:00 am, because 2:00 am doesn't exist on the spring-forward day.
5. Daylight saving weeks have their own tests.

## 🧪 Testing

1. **Backend**: 1,087 pytest tests, 531 of them against a real Postgres.
2. **Website**: 334 Playwright runs: 167 tests, each on a desktop and a phone screen.
3. **Prayer times**: checked against adhanpy and praytimes for every day of a year, plus daylight saving weeks and high latitudes.

Every push runs them in GitHub Actions, and main can't be merged into until they pass. Google, Photon, MAWAQIT, mymasjid.ca, and OpenRouteService are faked in tests, so no real keys are used.

I also test every change by hand on a separate test Google account before merging.

More: [Testing](docs/TECHNICAL.md#testing)

## 🛠️ Run it yourself

See [docs/SETUP.md](docs/SETUP.md) for running it locally, linking masjids, deploying to Azure, and running the tests.

## 👤 Author

Hakeem Kashif, Computer Science student at Carleton University.

1. GitHub: [hakeemkashif-34](https://github.com/hakeemkashif-34)
2. Live site: [prayerfit.me](https://prayerfit.me)
3. LinkedIn: [hakeem-kashif](https://www.linkedin.com/in/hakeem-kashif/)
