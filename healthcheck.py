"""Read-only worker heartbeat; paused healthy workers still write run records."""
import argparse
import sqlite3
from pathlib import Path
from datetime import datetime,timezone


def check(root, now=None, maximum_age=300):
    now=now or datetime.now(timezone.utc)
    path=(Path(root)/'content.sqlite').resolve()
    if not path.is_file():return False
    try:
        db=sqlite3.connect(path.as_uri()+'?mode=ro',uri=True,timeout=2)
        try:
            running=db.execute('SELECT started_at FROM runtime_runs WHERE status="running" ORDER BY id DESC LIMIT 1').fetchone()
            if running and 0 <= (now-datetime.fromisoformat(running[0])).total_seconds() <= 1800:return True
            row=db.execute('SELECT finished_at FROM runtime_runs WHERE status="ok" ORDER BY id DESC LIMIT 1').fetchone()
            return bool(row and 0 <= (now-datetime.fromisoformat(row[0])).total_seconds() <= maximum_age)
        finally:db.close()
    except (sqlite3.Error,ValueError,TypeError):return False


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--root',type=Path,required=True);a=p.parse_args()
    raise SystemExit(0 if check(a.root) else 1)
