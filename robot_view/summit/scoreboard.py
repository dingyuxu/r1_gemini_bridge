"""Anonymous, idempotent booth scores. No frames, IAP identities or audio here."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
import re
import threading
from typing import Literal
from uuid import UUID

from fastapi import FastAPI, HTTPException, Response
from pydantic import BaseModel, ConfigDict

BEIJING = timezone(timedelta(hours=8))
Move = Literal['rock', 'scissors', 'paper']
BEATS = {'rock':'scissors', 'scissors':'paper', 'paper':'rock'}


class Round(BaseModel):
    model_config = ConfigDict(extra='forbid')
    id: UUID
    player: UUID
    move: Move
    robot: Move
    source: Literal['camera','manual','speech']
    correction: bool = False


def today():
    return datetime.now(BEIJING).date().isoformat()


def result(move, robot):
    return 'draws' if move == robot else 'wins' if BEATS[move] == robot else 'losses'


def summary(day, rows, scope):
    counts = {'wins':0, 'losses':0, 'draws':0}
    players = set()
    for player, move, robot, _ in rows.values():
        players.add(player)
        counts[result(move, robot)] += 1
    return dict(day=day, players=len(players), rounds=len(rows), scope=scope, **counts)


def apply(rows, entry):
    key = entry.id.hex
    row = [entry.player.hex, entry.move, entry.robot, entry.source]
    previous = rows.get(key)
    if previous:
        if previous[0] != row[0] or previous[2:] != row[2:]:
            raise HTTPException(409, '对局标识已使用')
        # A delayed retry of the first write must not undo a manual correction.
        if not entry.correction or row == previous:
            return False
    elif entry.correction:
        raise HTTPException(409, '只能校正今天已经记录的对局')
    if entry.correction and entry.source != 'camera':
        raise HTTPException(422, '只能校正镜头识别结果')
    rows[key] = row
    return True


class Scoreboard:
    """One document per Beijing day; generation preconditions prevent lost updates.

    The default is shared by clients of this process. For cross-instance durability
    configure a dedicated private GCS bucket, never the Cloud Build source bucket.
    """
    def __init__(self, bucket='', clock=today):
        self.bucket = bucket
        self.clock = clock
        self.lock = threading.Lock()
        self.rows = {}
        self.day = None
        self.http = None

    def _shared(self, day, entry):
        if not re.fullmatch(r'[a-z0-9][a-z0-9._-]{1,61}[a-z0-9]', self.bucket):
            raise ValueError('invalid score bucket')
        if not self.http:
            import google.auth
            from google.auth.transport.requests import AuthorizedSession
            credentials, _ = google.auth.default(scopes=['https://www.googleapis.com/auth/devstorage.read_write'])
            self.http = AuthorizedSession(credentials)
        base = f'storage/v1/b/{self.bucket}/o'
        name = f'booth-rps-{day}.json'
        for _ in range(5):
            response = self.http.get(f'https://storage.googleapis.com/{base}/{name}',
                                     params={'alt':'media'}, timeout=5)
            if response.status_code == 404:
                rows, version = {}, '0'
            else:
                response.raise_for_status()
                rows = response.json()
                version = response.headers['x-goog-generation']
            if entry and apply(rows, entry):
                written = self.http.post(f'https://storage.googleapis.com/upload/{base}',
                    params={'uploadType':'media','name':name,'ifGenerationMatch':version},
                    headers={'Content-Type':'application/json'}, data=json.dumps(rows,separators=(',',':')), timeout=5)
                if written.status_code == 412:
                    continue
                written.raise_for_status()
            return summary(day, rows, 'shared')
        raise RuntimeError('concurrent update')

    def update(self, entry=None):
        with self.lock:
            day = self.clock()
            if self.bucket:
                return self._shared(day, entry)
            if self.day != day:
                self.day, self.rows = day, {}
            if entry:
                apply(self.rows, entry)
            return summary(day, self.rows, 'instance')

    def close(self):
        if self.http:
            self.http.close()


def install(app: FastAPI):
    scores = Scoreboard(os.getenv('SUMMIT_STATS_BUCKET','').strip())

    def update(response, entry=None):
        response.headers['Cache-Control'] = 'no-store'
        try:
            return scores.update(entry)
        except HTTPException:
            raise
        except Exception:
            # Never split shared statistics into per-instance numbers on a write failure.
            raise HTTPException(503, '战绩暂时无法同步，请检查统计存储配置') from None

    @app.get('/api/rps/today')
    def read(response: Response):
        return update(response)

    @app.post('/api/rps/round')
    def record(entry: Round, response: Response):
        return update(response, entry)

    return scores
