import hmac
import json
import logging
import re

from aiohttp import web

logger = logging.getLogger("pitstop")


from openpilot.common.params import Params
class SentryMixin:
  params: Params

  def _decode_param(self, value):
    if isinstance(value, bytes):
      try:
        return value.decode("utf-8", errors="replace")
      except Exception:
        return None
    return value

  async def handle_sentry_status(self, request):
    state = None
    try:
      raw = self.params.get("SentryState", return_default=True)
      if isinstance(raw, dict):
        state = raw
      elif isinstance(raw, bytes):
        state = json.loads(raw.decode("utf-8"))
      elif isinstance(raw, str):
        state = json.loads(raw)
    except Exception:
      state = None

    heartbeat = None
    try:
      from openpilot.sunnypilot.sentry.status import read_heartbeat
      heartbeat = read_heartbeat()
    except Exception:
      heartbeat = None

    return web.json_response({"state": state, "heartbeat": heartbeat})

  async def handle_sentry_events(self, request):
    try:
      from openpilot.sunnypilot.sentry.storage import EventIndex
      snapshot = EventIndex().snapshot()
    except Exception:
      snapshot = {"version": 1, "events": [], "pending": 0}

    if not isinstance(snapshot, dict):
      snapshot = {"version": 1, "events": [], "pending": 0}
    events = snapshot.get("events")
    if not isinstance(events, list):
      events = []
      snapshot["events"] = events

    dongle_id = self.params.get("DongleId")
    if isinstance(dongle_id, bytes):
      dongle_id = dongle_id.decode("utf-8", errors="replace")

    for event in events:
      if not isinstance(event, dict):
        continue
      route = event.get("route")
      if isinstance(route, str) and route and isinstance(dongle_id, str) and dongle_id:
        event["url"] = f"https://stable.konik.ai/{dongle_id}/{route}"
      else:
        event["url"] = None

    if "pending" not in snapshot or not isinstance(snapshot.get("pending"), int):
      snapshot["pending"] = sum(1 for e in events if isinstance(e, dict) and not e.get("uploaded"))

    return web.json_response(snapshot)

  async def handle_sentry_events_delete(self, request):
    expected = self.params.get("SentryApiToken")
    if isinstance(expected, bytes):
      expected = expected.decode("utf-8", errors="replace")
    if isinstance(expected, str):
      expected = expected.strip()
    if not expected:
      return web.json_response({"error": "sentry api token not configured"}, status=403)
    if not isinstance(expected, str):
      expected = str(expected)

    token = request.headers.get("X-Sentry-Token", "")
    if not hmac.compare_digest(str(token).encode("utf-8", "replace"), str(expected).encode("utf-8", "replace")):
      return web.json_response({"error": "forbidden"}, status=403)

    try:
      body = await request.json()
    except Exception:
      body = {}
    if not isinstance(body, dict):
      body = {}

    event_id = body.get("eventId") or request.query.get("eventId") or ""
    if not isinstance(event_id, str) or re.fullmatch(r"[0-9a-f]{32}", event_id) is None:
      return web.json_response({"error": "invalid eventId"}, status=400)

    try:
      from openpilot.sunnypilot.sentry.storage import EventIndex
      deleted = bool(EventIndex().delete(event_id))
    except Exception:
      deleted = False

    return web.json_response({"deleted": deleted, "eventId": event_id}, status=200 if deleted else 404)
