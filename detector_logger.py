# Poll a SenSmart 6000 event log and export an Excel-readable CSV.

import argparse
import csv
import json
import logging
from logging.handlers import RotatingFileHandler
import math
import os
from pathlib import Path
import sqlite3
import tempfile
import time
from urllib.request import (
    HTTPBasicAuthHandler,
    # HTTPDigestAuthHandler,
    HTTPPasswordMgrWithDefaultRealm,
    ProxyHandler,
    Request,
    build_opener,
)
import xml.etree.ElementTree as ET


FIELDS = ("d", "t", "c", "e")
MAX_RESPONSE_BYTES = 256 * 1024


def fetch_events(opener, url):
    request = Request(url, headers={"Cache-Control": "no-cache"})
    with opener.open(request, timeout=5) as response:
        body = response.read(MAX_RESPONSE_BYTES + 1)
    #if len(body) > MAX_RESPONSE_BYTES:
    #    raise ValueError("Response exceeds the expected size limit.")

    root = ET.fromstring(body)
    slots = sorted(root, key=lambda slot: slot.tag)
    #expected = [f"event{index:02d}" for index in range(len(slots))]
    #if root.tag != "eventlog" or len(slots) > 100:
    #    raise ValueError("Expected an eventlog with at most 100 entries.")
    #if [slot.tag for slot in slots] != expected:
    #    raise ValueError("Unexpected event slot names or missing slots.")

    events = []
    #empty_slot_seen = False
    for slot in slots:
        #if sorted(child.tag for child in slot) != sorted(FIELDS):
        #    raise ValueError(f"Unexpected fields in {slot.tag}.")
        event = tuple((slot.findtext(field) or "").strip() for field in FIELDS)
        #if not any(event):
        #    empty_slot_seen = True
        #    continue
        #if empty_slot_seen or not all(event):
        #    raise ValueError(f"Unexpected empty fields or slots at {slot.tag}.")
        events.append(event)
    return events


def open_database(path):
    db = sqlite3.connect(path)
    db.executescript("""
        CREATE TABLE IF NOT EXISTS events (
            id INTEGER PRIMARY KEY,
            event_date TEXT NOT NULL,
            event_time TEXT NOT NULL,
            channel TEXT NOT NULL,
            description TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS source (
            singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
            url TEXT NOT NULL,
            snapshot TEXT NOT NULL
        );
    """)
    return db


def record_events(db, url, current):
    # Read the previous snapshot and commit its replacement with the new rows.
    with db:
        db.execute("BEGIN IMMEDIATE")
        saved = db.execute("SELECT url, snapshot FROM source").fetchone()
        if saved and saved[0] != url:
            raise ValueError("This folder already tracks another URL. Use a new --output-dir.")
        previous = [tuple(row) for row in json.loads(saved[1])] if saved else []
        if not current or previous == current:
            return 0, False

        overlap = 0
        for size in range(min(len(previous), len(current)), 0, -1):
            if current[-size:] == previous[:size]:
                overlap = size
                break
        #possible_gap = bool(previous) and overlap == 0
        new_events = current[:len(current) - overlap]
        db.executemany(
            "INSERT INTO events (event_date, event_time, channel, description)"
            " VALUES (?, ?, ?, ?)",
            [tuple(event) for event in reversed(new_events)],
        )
        db.execute(
            "INSERT OR REPLACE INTO source VALUES (1, ?, ?)",
            (url, json.dumps(current)),
        )
    return len(new_events)#, possible_gap


def excel_cell(value):
    # Keep device-provided text from being interpreted as a spreadsheet formula.
    if value != "-" and value.startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


def export_csv(db, path):
    temporary_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8-sig", newline="", dir=path.parent,
            prefix="events-", suffix=".tmp", delete=False,
        ) as temporary:
            temporary_path = Path(temporary.name)
            writer = csv.writer(temporary)
            writer.writerow(("Date", "Time", "Channel", "Event"))
            rows = db.execute(
                "SELECT event_date, event_time, channel, description"
                " FROM events ORDER BY id"
            )
            writer.writerows([excel_cell(value) for value in row] for row in rows)
        os.replace(temporary_path, path)
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url")
    parser.add_argument("--interval", type=float, default=10, help="Poll interval in seconds")
    parser.add_argument("--output-dir", type=Path, default=Path(__file__).resolve().parent)
    parser.add_argument("--once", action="store_true", help="Run one poll and exit")
    args = parser.parse_args()
    if not math.isfinite(args.interval) or args.interval <= 0:
        parser.error("--interval must be a finite number greater than zero")

    handlers = [ProxyHandler({})]
    username = "admin"
    password = "transmitter2"
    credentials = HTTPPasswordMgrWithDefaultRealm()
    credentials.add_password(None, args.url, username, password)
    handlers.extend([
        #HTTPDigestAuthHandler(credentials),
        HTTPBasicAuthHandler(credentials),
    ])
    opener = build_opener(*handlers)

    args.output_dir.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        handlers=[
            logging.StreamHandler(),
            RotatingFileHandler(args.output_dir / "detector_logger.log", maxBytes=1_000_000, backupCount=3, encoding="utf-8"),
        ],
    )
    db = open_database(args.output_dir / "detector_events.sqlite3")
    csv_path = args.output_dir / "detector_events.csv"
    export_pending = True
    export_failed = False
    logging.info("Polling %s. Output folder: %s", args.url, args.output_dir.resolve())
    try:
        while True:
            poll_ok = False
            try:
                current = fetch_events(opener, args.url)
                added = record_events(db, args.url, current) #added, possible_gap = record_events(db, args.url, current)
                poll_ok = True
                export_pending = export_pending or added > 0
                #if possible_gap:
                #    logging.warning(
                #        "Possible gap or detector log reset. No overlap found; "
                #        "saved the visible window. Some events may be missing or repeated."
                #    )
                if added or args.once:
                    logging.info("Read %d event(s), saved %d new row(s).", len(current), added)
            except (OSError, ValueError, ET.ParseError, sqlite3.Error) as error:
                logging.warning("Poll failed: %s", error)

            if export_pending or not csv_path.exists():
                try:
                    export_csv(db, csv_path)
                    if export_failed:
                        logging.info("CSV export resumed.")
                    export_pending = False
                    export_failed = False
                except (OSError, sqlite3.Error) as error:
                    if not export_failed:
                        logging.warning("CSV export will retry. Close Excel if open. %s", error)
                    export_pending = True
                    export_failed = True

            if args.once:
                return 0 if poll_ok and not export_failed else 1
            time.sleep(args.interval)
    except KeyboardInterrupt:
        logging.info("Stopped.")
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
