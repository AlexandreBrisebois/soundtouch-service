import logging
import copy
import hashlib
import uuid
import math
import os
import json
import time
import threading
import queue
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from app.core.constants import (
    DEFAULT_FADE_IN_DURATION_SECONDS,
    DEFAULT_FADE_OUT_DURATION_SECONDS,
    DEFAULT_PRESET,
    DEFAULT_VOLUME,
    SCHEDULER_LOOP_INTERVAL_SECONDS,
)
from app.core import playback
from app.core.models import ConfigDocument, ConfigMutation, Schedule

CONFIG_FILE_PATH = Path(os.getenv("CONFIG_FILE", "config.json"))
CONFIG_SCHEMA_VERSION = 1
config_queue: queue.Queue[ConfigMutation | None] = queue.Queue()
VALID_DAYS = {"monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"}
TIME_PATTERN = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")
BACKGROUND_WORKER_POOL: ThreadPoolExecutor | None = None

SpeakerSchedules = dict[str, list[Schedule]]

# In-memory config accessed by scheduler and API GETs
current_config: SpeakerSchedules = {}
logger = logging.getLogger(__name__)
_stop_event = threading.Event()
_daemon_lock = threading.Lock()
_config_worker_thread: threading.Thread | None = None
_scheduler_thread: threading.Thread | None = None
_queue_lock = threading.Lock()
_config_lock = threading.RLock()
_processed_occurrences: set[tuple[str, str, str, str]] = set()
_occurrence_lock = threading.Lock()
_scheduled_ends: dict[str, dict[str, Any]] = {}
_end_lock = threading.RLock()
_startup_ownership_lost = False


def _local_instants(day: datetime, value: str) -> list[float]:
    """Resolve a wall minute to distinct real instants, including DST folds."""
    hour, minute = map(int, value.split(':'))
    result = set()
    for is_dst in (0, 1):
        stamp = time.mktime((day.year, day.month, day.day, hour, minute, 0, 0, 0, is_dst))
        observed = time.localtime(stamp)
        if (observed.tm_year, observed.tm_mon, observed.tm_mday, observed.tm_hour, observed.tm_min) == (
                day.year, day.month, day.day, hour, minute):
            result.add(stamp)
    return sorted(result)


def _occurrence_end(start: float, schedule: Schedule) -> float | None:
    """Return the captured end, resolving a spring gap forward to a valid minute."""
    on_time, off_time = schedule.get('on_time'), schedule.get('off_time')
    if not on_time or not off_time or on_time == off_time:
        return None
    local_start = datetime.fromtimestamp(start)
    day = local_start.replace(hour=0, minute=0, second=0, microsecond=0)
    if off_time < on_time:
        day += timedelta(days=1)
    hour, minute = map(int, off_time.split(':'))
    candidate = day.replace(hour=hour, minute=minute)
    # A DST gap can span multiple minutes. Bound the search to one local day.
    for _ in range(24 * 60):
        instants = [stamp for stamp in _local_instants(candidate, candidate.strftime('%H:%M')) if stamp > start]
        if instants:
            return min(instants)
        candidate += timedelta(minutes=1)
    return None


MAX_ENDED_RECORDS = 64


def _capture_end(speaker: str, schedule: Schedule, outcome: dict[str, Any] | None, start: float) -> None:
    if not outcome or not outcome.get('operation_id'):
        return
    end = _occurrence_end(start, schedule)
    if end is None:
        return
    with _end_lock:
        _scheduled_ends[outcome['operation_id']] = {
            'speaker': speaker, 'schedule': copy.deepcopy(schedule), 'end': end,
            'state': 'pending', 'reason': None, 'late_seconds': 0.0,
        }
        finished = [op_id for op_id, entry in _scheduled_ends.items()
                    if entry['state'] not in {'pending', 'dispatching'}]
        for op_id in finished[:-MAX_ENDED_RECORDS]:
            _scheduled_ends.pop(op_id, None)


def _log_with_fields(level: int, message: str, **fields: Any) -> None:
    logger.log(level, message, extra={"event_fields": fields})


def _normalize_status(value: Any) -> str:
    if isinstance(value, str) and value:
        return value
    return "OFFLINE"

def get_default_config() -> SpeakerSchedules:
    return {
        "Target Speaker 1": [
            {
                "name": "Morning Routine",
                "days": ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"],
                "on_time": "06:15",
                "off_time": "07:30",
                "preset": DEFAULT_PRESET,
                "source": None,
                "volume": 10,
                "fade_in_duration": DEFAULT_FADE_IN_DURATION_SECONDS,
                "fade_out_duration": DEFAULT_FADE_OUT_DURATION_SECONDS,
                "paused": False
            }
        ]
    }


def _coerce_int(value: Any, default: int, minimum: int | None = None, maximum: int | None = None) -> int:
    try:
        coerced = int(value)
    except (TypeError, ValueError):
        coerced = default

    if minimum is not None:
        coerced = max(minimum, coerced)
    if maximum is not None:
        coerced = min(maximum, coerced)
    return coerced


def _coerce_non_negative_float(value: Any, default: float) -> float:
    try:
        coerced = float(value)
    except (TypeError, ValueError):
        coerced = default
    return min(playback.MAX_FADE_SECONDS, max(0.0, coerced)) if math.isfinite(coerced) else default


def _normalize_time(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    candidate = value.strip()
    if TIME_PATTERN.fullmatch(candidate):
        return candidate
    return None


def _normalize_schedule(schedule: Any, speaker_name: str, index: int) -> Schedule | None:
    if not isinstance(schedule, dict):
        _log_with_fields(
            logging.WARNING,
            "Skipping invalid schedule: expected an object.",
            speaker=speaker_name,
            index=index + 1,
        )
        return None

    name = schedule.get("name")
    if not isinstance(name, str) or not name.strip():
        _log_with_fields(
            logging.WARNING,
            "Skipping schedule: missing valid name.",
            speaker=speaker_name,
            index=index + 1,
        )
        return None

    on_time = _normalize_time(schedule.get("on_time"))
    off_time = _normalize_time(schedule.get("off_time"))
    if on_time is None and off_time is None:
        _log_with_fields(
            logging.WARNING,
            "Skipping schedule: no valid on/off time.",
            speaker=speaker_name,
            schedule=name,
        )
        return None

    days = schedule.get("days")
    normalized_days = None
    if days is not None:
        if not isinstance(days, list):
            _log_with_fields(
                logging.WARNING,
                "Skipping schedule: days must be a list.",
                speaker=speaker_name,
                schedule=name,
            )
            return None
        normalized_days = []
        for day in days:
            if not isinstance(day, str):
                continue
            normalized_day = day.strip().lower()
            if normalized_day in VALID_DAYS and normalized_day not in normalized_days:
                normalized_days.append(normalized_day)
        if not normalized_days:
            _log_with_fields(
                logging.WARNING,
                "Skipping schedule: no valid day names.",
                speaker=speaker_name,
                schedule=name,
            )
            return None

    source = schedule.get("source")
    if isinstance(source, str) and source.strip().upper() == "AUX":
        normalized_source = "AUX"
        preset = None
    else:
        normalized_source = None
        preset = _coerce_int(schedule.get("preset", 1), 1, minimum=1, maximum=6)

    normalized: Schedule = {
        "name": name.strip(),
        "days": normalized_days,
        "on_time": on_time,
        "off_time": off_time,
        "preset": preset,
        "source": normalized_source,
        "volume": _coerce_int(schedule.get("volume", DEFAULT_VOLUME), DEFAULT_VOLUME, minimum=0, maximum=100),
        "fade_in_duration": _coerce_non_negative_float(
            schedule.get("fade_in_duration", DEFAULT_FADE_IN_DURATION_SECONDS),
            DEFAULT_FADE_IN_DURATION_SECONDS,
        ),
        "fade_out_duration": _coerce_non_negative_float(
            schedule.get("fade_out_duration", DEFAULT_FADE_OUT_DURATION_SECONDS),
            DEFAULT_FADE_OUT_DURATION_SECONDS,
        ),
        "paused": bool(schedule.get("paused", False)),
    }
    if isinstance(schedule.get('speaker_id'), str) and schedule['speaker_id'].strip():
        normalized['speaker_id'] = schedule['speaker_id'].strip()
    if isinstance(schedule.get('station_id'), str) and schedule['station_id']:
        normalized['station_id'] = schedule['station_id']
        normalized['preset'] = None
        normalized['source'] = None
    if isinstance(schedule.get('favorite_id'), str) and schedule['favorite_id']:
        normalized['favorite_id'] = schedule['favorite_id']
    if isinstance(schedule.get('review_reason'), str) and schedule['review_reason']:
        normalized['review_reason'] = schedule['review_reason']
        if isinstance(schedule.get('review_token'), str):
            normalized['review_token'] = schedule['review_token']
        normalized['paused'] = True
    explicit_collection = 'collection' in schedule or schedule.get('source_kind') == 'collection'
    if explicit_collection:
        from app.core import collections
        normalized['source_kind'] = 'collection'
        normalized['preset'], normalized['source'] = None, None
        normalized['collection'] = copy.deepcopy(schedule.get('collection', {}))
        try:
            normalized['collection'] = collections.validate_binding(schedule.get('collection'))
            binding_id = normalized['collection']['speaker_id']
            if normalized.get('speaker_id') not in (None, binding_id):
                raise ValueError('Collection speaker binding is inconsistent.')
            if schedule.get('source_kind') not in (None, '', 'collection') or schedule.get('station_id') or schedule.get('favorite_id') or schedule.get('source') not in (None, '') or schedule.get('preset') not in (None, ''):
                raise ValueError('Collection conflicts with another music source.')
            normalized['speaker_id'] = binding_id
        except (ValueError, TypeError, KeyError) as exc:
            normalized['source_error'] = str(exc) or 'Collection unavailable. Replace music.'
    elif schedule.get('source_kind') not in (None, '', 'station', 'favorite', 'preset', 'aux') or any(key.startswith('collection') for key in schedule):
        normalized['source_kind'] = str(schedule.get('source_kind') or 'unsupported')
        normalized['source_error'] = 'Unsupported music source. Replace music.'
        normalized['preset'], normalized['source'] = None, None
    return normalized


def sanitize_config(config: Any) -> SpeakerSchedules | None:
    if config is None:
        return None
    if not isinstance(config, dict):
        _log_with_fields(logging.WARNING, "Config root must be an object.")
        return {}

    sanitized = {}
    for speaker_name, schedules in config.items():
        if not isinstance(speaker_name, str) or not speaker_name.strip():
            _log_with_fields(logging.WARNING, "Skipping config entry with invalid speaker name.")
            continue
        if not isinstance(schedules, list):
            _log_with_fields(
                logging.WARNING,
                "Skipping speaker config: schedules must be a list.",
                speaker=speaker_name,
            )
            continue

        normalized_schedules = []
        for index, schedule in enumerate(schedules):
            normalized = _normalize_schedule(schedule, speaker_name, index)
            if normalized is not None:
                normalized_schedules.append(normalized)

        if normalized_schedules:
            sanitized[speaker_name] = normalized_schedules

    return sanitized


def _build_config_document(config: SpeakerSchedules) -> ConfigDocument:
    return {
        "version": CONFIG_SCHEMA_VERSION,
        "schedules": config,
    }


def _extract_schedules(raw_data: Any) -> SpeakerSchedules | None:
    if not isinstance(raw_data, dict):
        return sanitize_config(raw_data)

    if "schedules" not in raw_data:
        # Legacy format where the root object is the schedules map.
        return sanitize_config(raw_data)

    file_version = raw_data.get("version")
    if file_version != CONFIG_SCHEMA_VERSION:
        logger.info(
            "Loading config schema version '%s' with compatibility mode (current=%s).",
            file_version,
            CONFIG_SCHEMA_VERSION,
        )
    return sanitize_config(raw_data.get("schedules"))


def _write_config(config: SpeakerSchedules) -> None:
    with CONFIG_FILE_PATH.open("w") as f:
        json.dump(_build_config_document(config), f, indent=4)
        f.flush()
        os.fsync(f.fileno())

def load_config() -> SpeakerSchedules | None:
    if not CONFIG_FILE_PATH.exists():
        default_config = get_default_config()
        try:
            _write_config(default_config)
        except Exception as e:
            logger.error("Error creating config file %s: %s", CONFIG_FILE_PATH, e)
        return default_config
        
    try:
        with CONFIG_FILE_PATH.open("r") as f:
            raw_data = json.load(f)
            config = _extract_schedules(raw_data)
            if config is None:
                return None

            # Auto-migrate legacy config format to versioned document.
            if isinstance(raw_data, dict) and "schedules" not in raw_data:
                _write_config(config)
                logger.info("Migrated legacy config to schema version %s.", CONFIG_SCHEMA_VERSION)
            return config
    except Exception as e:
        logger.error("Error reading config file %s: %s", CONFIG_FILE_PATH, e)
        return None

def schedule_revision(schedule: Schedule) -> str:
    """Compare the same normalized durable state before and after queueing a move."""
    normalized = _normalize_schedule(schedule, '', 0)
    if normalized is None:
        raise ValueError('The original routine is invalid. Refresh and review it.')
    return hashlib.sha256(json.dumps(normalized, sort_keys=True,
                                     separators=(',', ':')).encode()).hexdigest()


def config_io_worker() -> None:
    """Background thread to process configuration changes sequentially."""
    logger.info("Started background config writer thread.")
    while not _stop_event.is_set():
        mutation = config_queue.get()
        try:
            if mutation is None:
                break
            
            # Action: 'add_update', 'delete'
            action = mutation["action"]
            speaker = mutation["speaker"]
            schedule_name = mutation["schedule_name"]
            previous_name = mutation.get("previous_name")
            data = mutation.get("data")
            
            with _config_lock:
                # Read latest from disk
                config = load_config()
                if config is None:
                    _log_with_fields(logging.WARNING, "Skipping config mutation: config could not be loaded.")
                    continue

                if speaker not in config:
                    config[speaker] = []

                schedules = config[speaker]

                if action == 'move_collection':
                    origin_speaker = mutation.get('previous_speaker')
                    originals = [item for item in config.get(origin_speaker or '', [])
                                 if item['name'] == previous_name]
                    if (not origin_speaker or origin_speaker == speaker or data is None
                            or len(originals) != 1 or 'collection' not in originals[0]
                            or schedule_revision(originals[0]) != mutation.get('expected_origin_revision')
                            or any(item['name'] == schedule_name for item in schedules)):
                        _log_with_fields(logging.WARNING, 'Collection move rejected: original changed or target name conflicts.',
                                         speaker=speaker, schedule=schedule_name)
                        continue
                    original = originals[0]
                    data = copy.deepcopy(data)
                    if original.get('review_reason') and not (mutation.get('review_confirmed')
                            and mutation.get('expected_review_token') == original.get('review_token')):
                        data['paused'], data['review_reason'] = True, original['review_reason']
                        if original.get('review_token'):
                            data['review_token'] = original['review_token']
                    remaining = [item for item in config[origin_speaker] if item['name'] != previous_name]
                    if remaining:
                        config[origin_speaker] = remaining
                    else:
                        del config[origin_speaker]
                    config[speaker] = [*schedules, data]

                elif action == 'add_update':
                    if data is None:
                        _log_with_fields(
                            logging.WARNING,
                            "Skipping add_update mutation: missing schedule data.",
                            speaker=speaker,
                            schedule=schedule_name,
                        )
                        continue
                    # A queued edit created before an explicit source mutation cannot clear its pause.
                    prior = next((item for item in schedules if item['name'] == (previous_name or schedule_name)), None)
                    if mutation.get('expected_origin_revision') and (prior is None or schedule_revision(prior) != mutation['expected_origin_revision']):
                        _log_with_fields(logging.WARNING, 'Collection edit rejected: original changed or moved.',
                                         speaker=speaker, schedule=schedule_name)
                        continue
                    if prior and prior.get('review_reason') and not (mutation.get('review_confirmed') and mutation.get('expected_review_token') == prior.get('review_token')):
                        data = copy.deepcopy(data)
                        data['review_reason'], data['paused'] = prior['review_reason'], True
                        if prior.get('review_token'):
                            data['review_token'] = prior['review_token']
                    # Remove existing with same name if it exists, then append
                    names_to_replace = {schedule_name}
                    if previous_name:
                        names_to_replace.add(previous_name)
                    schedules = [s for s in schedules if s.get("name") not in names_to_replace]
                    schedules.append(data)
                    config[speaker] = schedules

                elif action == 'delete':
                    schedules = [s for s in schedules if s.get("name") != schedule_name]
                    if not schedules:
                        del config[speaker]
                    else:
                        config[speaker] = schedules

                # -----------------------------------------------------------------
                # IMPORTANT DOCKER CAVEAT:
                # We must NOT use `os.replace` if config.json is bind-mounted
                # natively as a single file (e.g. `- ./config.json:/workspace/config.json`).
                # `os.replace` changes the inode, which breaks the Docker volume
                # link to the host system.
                #
                # To maintain the data link to the Synology Host, we write directly to the
                # opened file object, which truncates and overwrites the existing inode inline.
                # -----------------------------------------------------------------
                _write_config(config)

                _log_with_fields(
                    logging.INFO,
                    "Applied config mutation.",
                    action=action,
                    speaker=speaker,
                    schedule=schedule_name,
                )

                # Update in-memory config
                global current_config
                current_config = config
        except Exception as e:
            logger.exception("Error processing config mutation: %s", e)
        finally:
            config_queue.task_done()

def auto_on_job(speaker_name: str, preset: int | None, volume: int,
                source: str | None = None,
                fade_in_duration: float = DEFAULT_FADE_IN_DURATION_SECONDS,
                force: bool = False) -> None:
    op = playback.begin(speaker_name)
    playback.run_on(op, _coerce_int(preset, DEFAULT_PRESET, 1, 6),
                    _coerce_int(volume, DEFAULT_VOLUME, 0, 100), source,
                    _coerce_non_negative_float(fade_in_duration, DEFAULT_FADE_IN_DURATION_SECONDS),
                    force)


def auto_off_job(speaker_name: str,
                 fade_out_duration: float = DEFAULT_FADE_OUT_DURATION_SECONDS) -> None:
    op = playback.begin(speaker_name, preserve_radio=True)
    playback.run_off(op, fade_out_duration)


def _execute_operation(func: Any, op: playback.Operation, *args: Any) -> None:
    try:
        func(op, *args)
    except Exception as exc:
        playback.finish(op, 'failed', 'internal_error')
        logger.error('Playback operation failed (%s).', type(exc).__name__)


def queue_on(speaker_name: str, schedule: Schedule, force: bool = False) -> dict[str, Any] | None:
    with _queue_lock:
        return _queue_on_locked(speaker_name, schedule, force)


def _queue_on_locked(speaker_name: str, schedule: Schedule, force: bool) -> dict[str, Any] | None:
    if schedule.get('source_error'):
        return {'state': 'skipped', 'reason': schedule['source_error'], 'terminal': True,
                'schedule_name': schedule['name']}
    previous = playback.last(speaker_name)
    if (not force and previous and previous.get('operation_id')
            and playback.schedule_owner(speaker_name, previous['operation_id'])):
        return {'state': 'skipped', 'reason': 'speaker_owned', 'terminal': True,
                'schedule_name': schedule['name']}
    collection_key = None
    if 'collection' in schedule:
        collection_key = hashlib.sha256(json.dumps({
            'collection': schedule['collection'], 'speaker_id': schedule.get('speaker_id'),
            'volume': schedule['volume'], 'force': force,
            'fade_in_duration': schedule['fade_in_duration'], 'name': schedule['name'],
        }, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
        if previous and not previous['terminal']:
            if previous.get('collection_request_key') == collection_key:
                return previous
            if force or previous.get('schedule_name') == schedule['name']:
                raise StationRequestConflict('Another playback request is still pending. Wait and check its outcome before playing this collection.')
    if not force and playback.has_radio(speaker_name, schedule.get('speaker_id')):
        return {'state': 'skipped', 'reason': 'speaker_owned', 'terminal': True,
                'schedule_name': schedule['name']}
    if previous and not previous['terminal'] and previous['schedule_name'] == schedule['name']:
        return previous
    if BACKGROUND_WORKER_POOL is None:
        return None
    op = playback.begin(speaker_name, schedule['name'], schedule.get('speaker_id'),
                        allow_radio_idle=bool(schedule.get('station_id') and not force))
    op['outcome']['automatic_schedule'] = not force
    extra: list[Any] = [None, schedule['station_id'], True] if schedule.get('station_id') else ([schedule['favorite_id']] if schedule.get('favorite_id') else [])
    if 'collection' in schedule:
        op['outcome'].update(collection_session=bool(force), speaker_id=schedule.get('speaker_id'),
                             collection_request_key=collection_key)
        extra = [None, None, False, schedule['collection']]
    accepted = dict(op['outcome'])
    if not submit_background_task(_execute_operation, playback.run_on, op, schedule.get('preset'),
                                  schedule['volume'], schedule.get('source'),
                                  schedule['fade_in_duration'], force, *extra):
        playback.finish(op, 'failed', 'worker_unavailable')
        return None
    return accepted


def _execute_scheduled_off(speaker_name: str, schedule: Schedule, operation_id: str,
                           fade_duration: float) -> None:
    op = playback.begin_schedule_off(speaker_name, operation_id, schedule)
    if op is None:
        retained = playback.schedule_owner(speaker_name, operation_id)
        with _end_lock:
            end = _scheduled_ends.get(operation_id)
            if end is not None:
                end.update(state='unknown' if retained else 'skipped',
                           reason='shutdown_ownership_unconfirmed' if retained else 'schedule_no_longer_owner')
        return
    _execute_operation(playback.run_off, op, fade_duration)
    with _end_lock:
        end = _scheduled_ends.get(operation_id)
        if end is not None:
            end.update(state=op['outcome']['state'], reason=op['outcome']['reason'])


def queue_off(speaker_name: str, schedule: Schedule, operation_id: str | None = None,
              fade_duration: float | None = None) -> dict[str, Any] | None:
    with _queue_lock:
        if BACKGROUND_WORKER_POOL is None:
            return None
        if operation_id is None:
            return {'state': 'skipped', 'reason': 'schedule_no_owned_occurrence', 'terminal': True}
        duration = schedule['fade_out_duration'] if fade_duration is None else fade_duration
        if not submit_background_task(_execute_scheduled_off, speaker_name, schedule, operation_id, duration):
            return None
        return {'state': 'accepted', 'reason': 'end_queued', 'terminal': False}


def _reconcile_ends(now: float) -> None:
    """Reserve at most one end worker per still-owned captured occurrence."""
    with _end_lock:
        for operation_id, end in _scheduled_ends.items():
            if end['state'] != 'pending' or now < end['end']:
                continue
            speaker, schedule = end['speaker'], end['schedule']
            if not playback.schedule_owner(speaker, operation_id):
                latest = playback.last(speaker)
                # A starting operation may still acquire its lease; do not adopt another.
                if latest and latest.get('operation_id') == operation_id and not latest.get('terminal'):
                    continue
                end.update(state='skipped', reason='schedule_no_longer_owner')
                continue
            late = max(0.0, now - end['end'])
            duration = max(0.0, schedule['fade_out_duration'] - late)
            end['late_seconds'] = late
            # Mark before submit: a worker may complete before submit returns.
            end.update(state='dispatching', reason='end_queued')
            accepted = queue_off(speaker, schedule, operation_id, duration)
            if accepted is None:
                end.update(state='pending', reason='worker_unavailable')


def cancel_operation(speaker_name: str, reason: str = 'manual_override') -> None:
    playback.cancel(speaker_name, reason)


def manual_control(speaker_name: str, callback: Any) -> bool:
    return playback.manual(speaker_name, callback)


def get_last_outcome(speaker_name: str) -> dict[str, Any] | None:
    return playback.last(speaker_name)


def get_schedule_runtime(speaker_name: str) -> list[dict[str, Any]]:
    # Use the same server-local TZ as the existing scheduler. mktime with tm_isdst=-1
    # determines the actual UTC offset; reject normalized spring-forward gap times.
    now = time.time()
    result = []
    for schedule in get_current_config().get(speaker_name, []):
        candidates: list[tuple[float, str]] = []
        if not schedule['paused']:
            today = datetime.fromtimestamp(now).date()
            for offset in range(8):
                day = today + timedelta(days=offset)
                if schedule['days'] and day.strftime('%A').lower() not in schedule['days']:
                    continue
                for kind, value in (('on', schedule['on_time']), ('off', schedule['off_time'])):
                    if not value:
                        continue
                    event_day = day
                    if (kind == 'off' and schedule['on_time'] and value < schedule['on_time']):
                        event_day += timedelta(days=1)
                    hour, minute = map(int, value.split(':'))
                    key = (event_day.isoformat(), speaker_name, schedule['name'], kind + ':' + value)
                    with _occurrence_lock:
                        if key in _processed_occurrences:
                            continue
                    for is_dst in (0, 1):
                        stamp = time.mktime((event_day.year, event_day.month, event_day.day, hour, minute, 0, 0, 0, is_dst))
                        local = time.localtime(stamp)
                        if (stamp > now and (local.tm_year, local.tm_mon, local.tm_mday,
                                             local.tm_hour, local.tm_min)
                                == (event_day.year, event_day.month, event_day.day, hour, minute)):
                            candidates.append((stamp, kind))
        next_candidate = min(candidates) if candidates else None
        next_run = datetime.fromtimestamp(next_candidate[0]).astimezone().isoformat() if next_candidate else None
        last = get_last_outcome(speaker_name)
        with _end_lock:
            matching = [entry.copy() for entry in _scheduled_ends.values()
                        if entry['speaker'] == speaker_name and entry['schedule']['name'] == schedule['name']]
        captured = max(matching, key=lambda entry: entry['end']) if matching else None
        off_stamp = captured['end'] if captured else (next_candidate[0] if next_candidate and next_candidate[1] == 'off' else None)
        duration = captured['schedule']['fade_out_duration'] if captured else schedule['fade_out_duration']
        outcome = last if last and last['schedule_name'] == schedule['name'] else None
        off_only = not schedule['on_time'] and bool(schedule['off_time'])
        end_state = captured['state'] if captured else ('skipped' if off_only else None)
        result.append({'schedule_name': schedule['name'], 'paused': schedule['paused'],
                       'next_run': next_run, 'timezone': os.getenv('TZ') or time.tzname[0],
                       'next_event': next_candidate[1] if next_candidate else None,
                       'fade_out_start': datetime.fromtimestamp(off_stamp).astimezone().isoformat() if off_stamp is not None else None,
                       'intended_shutdown': datetime.fromtimestamp(off_stamp + duration).astimezone().isoformat() if off_stamp is not None else None,
                       'end_state': end_state, 'end_reason': captured['reason'] if captured else ('schedule_no_owned_occurrence' if off_only else None),
                       'end_late_seconds': captured['late_seconds'] if captured else None,
                       'ownership_released': bool(captured and end_state == 'skipped'),
                       'startup_ownership_lost': _startup_ownership_lost,
                       'fade_state': outcome.get('fade_state') if outcome else None,
                       'shutdown_state': outcome.get('shutdown_state') if outcome else None,
                       'last_outcome': outcome})
    return result


def _log_future_exception(future: Any) -> None:
    """Log any exception raised by a background task Future."""
    if future.cancelled():
        return
    exc = future.exception()
    if exc is not None:
        logger.error("Background task failed (%s).", type(exc).__name__)


def submit_background_task(func: Any, *args: Any, **kwargs: Any) -> bool:
    """Submit a background task onto the bounded worker pool."""
    if BACKGROUND_WORKER_POOL is None:
        logger.warning("Background worker pool is not running; task dropped.")
        return False
    try:
        future = BACKGROUND_WORKER_POOL.submit(func, *args, **kwargs)
    except (RuntimeError, AttributeError):
        return False
    future.add_done_callback(_log_future_exception)
    return True


def _next_loop_wait(now: float) -> float:
    wait_seconds = float(SCHEDULER_LOOP_INTERVAL_SECONDS)
    with _end_lock:
        for entry in _scheduled_ends.values():
            if entry['state'] == 'pending':
                remaining = entry['end'] - now
                if 0.0 < remaining < wait_seconds:
                    wait_seconds = max(0.1, remaining)
    return wait_seconds


def run_scheduler_loop() -> None:
    global current_config
    current_config = load_config() or {}
    logger.info("Scheduler initialized. Dynamic configuration loaded from '%s'.", CONFIG_FILE_PATH)
    for speaker, schedules in current_config.items():
        if isinstance(schedules, list):
            logger.info("Loaded %s schedule(s) for '%s': %s", len(schedules), speaker, [s.get('name') for s in schedules])
    # Do not replay a partially observed startup minute.
    initial = time.localtime()
    last_processed_minute = (time.strftime('%Y-%m-%d', initial), time.strftime('%H:%M', initial))
    processed_day = None
    
    while not _stop_event.is_set():
        wait_seconds = float(SCHEDULER_LOOP_INTERVAL_SECONDS)
        try:
            now = time.localtime()
            now_stamp = time.mktime(now)
            current_time_str = time.strftime("%H:%M", now)
            current_day = time.strftime("%A", now).lower()

            day_key = time.strftime('%Y-%m-%d', now)
            if processed_day != day_key:
                with _occurrence_lock:
                    _processed_occurrences.clear()
                processed_day = day_key
            wall_minute = (day_key, current_time_str)
            if wall_minute != last_processed_minute:
                last_processed_minute = wall_minute

                # Fast in-memory check instead of disk read
                config = current_config
                for speaker_name, schedules in config.items():
                    if not isinstance(schedules, list):
                        continue

                    for schedule in schedules:
                        if not isinstance(schedule, dict):
                            continue
                        if schedule.get("paused", False):
                            continue

                        days = schedule.get("days")
                        if days and current_day not in days:
                            continue

                        on_time = schedule.get("on_time")
                        off_time = schedule.get("off_time")

                        on_key = (day_key, speaker_name, schedule['name'], 'on:' + current_time_str)
                        if current_time_str == on_time and on_time != off_time and on_key not in _processed_occurrences:
                            with _occurrence_lock:
                                _processed_occurrences.add(on_key)
                            preset = schedule.get("preset", DEFAULT_PRESET)
                            volume = schedule.get("volume", DEFAULT_VOLUME)
                            source = schedule.get("source")
                            fade_in_duration = schedule.get("fade_in_duration", DEFAULT_FADE_IN_DURATION_SECONDS)
                            source_log = f"Source: {source}" if source else f"Preset: {preset}"
                            logger.info("[%s] '%s' for '%s' ON event triggered (%s, target volume=%s, fade=%ss).", current_time_str, schedule.get('name'), speaker_name, source_log, volume, fade_in_duration)
                            outcome = queue_on(speaker_name, schedule)
                            _capture_end(speaker_name, schedule, outcome, now_stamp)
            _reconcile_ends(now_stamp)
            wait_seconds = _next_loop_wait(now_stamp)
        except Exception:
            logger.exception("Scheduler loop iteration failed.")

        _stop_event.wait(wait_seconds)

def start_daemon() -> None:
    global _config_worker_thread, _scheduler_thread, BACKGROUND_WORKER_POOL, _startup_ownership_lost

    with _daemon_lock:
        if _config_worker_thread and _config_worker_thread.is_alive() and _scheduler_thread and _scheduler_thread.is_alive():
            return

        if BACKGROUND_WORKER_POOL is None:
            BACKGROUND_WORKER_POOL = ThreadPoolExecutor(max_workers=8, thread_name_prefix="jobs-bg")

        _stop_event.clear()
        _startup_ownership_lost = True

        if _config_worker_thread is None or not _config_worker_thread.is_alive():
            _config_worker_thread = threading.Thread(target=config_io_worker, daemon=True)
            _config_worker_thread.start()

        if _scheduler_thread is None or not _scheduler_thread.is_alive():
            _scheduler_thread = threading.Thread(target=run_scheduler_loop, daemon=True)
            _scheduler_thread.start()


def shutdown_daemon(timeout: float = 3.0) -> None:
    global _config_worker_thread, _scheduler_thread, BACKGROUND_WORKER_POOL

    with _daemon_lock:
        _stop_event.set()
        playback.reset()
        with _end_lock:
            _scheduled_ends.clear()
        config_queue.put(None)

        if _config_worker_thread is not None:
            _config_worker_thread.join(timeout=timeout)
            _config_worker_thread = None

        if _scheduler_thread is not None:
            _scheduler_thread.join(timeout=timeout)
            _scheduler_thread = None

    if BACKGROUND_WORKER_POOL is not None:
        BACKGROUND_WORKER_POOL.shutdown(wait=False, cancel_futures=True)
        BACKGROUND_WORKER_POOL = None

def _source_schedule_matches(config: SpeakerSchedules, speaker_id: str,
                             source_account: str | None = None,
                             slot: int | None = None) -> list[tuple[str, Schedule, bool]]:
    from app.core import discovery, favorites, library
    matches = []
    cached: dict[str, set[str]] = {}
    for device in discovery.get_all_cached_devices():
        if device.get('name') and device.get('device_id'):
            cached.setdefault(device['name'], set()).add(device['device_id'])
    for speaker_name, schedules in config.items():
        candidates = []
        for item in schedules:
            binding = item.get('collection')
            pinned = item.get('speaker_id') or (binding.get('speaker_id') if isinstance(binding, dict) else None)
            identities = {pinned} if pinned else cached.get(speaker_name, set())
            if speaker_id in identities:
                candidates.append((item, not pinned and len(identities) != 1))
        if not candidates:
            continue
        slots = None
        for item, unknown in candidates:
            if slot is not None:
                affected = 'collection' not in item and not item.get('station_id') and item.get('source') != 'AUX' and item.get('preset', 1) == slot
            elif source_account is not None:
                binding = item.get('collection')
                if binding is not None:
                    content = binding.get('content') if isinstance(binding, dict) else None
                    affected = isinstance(content, dict) and content.get('sourceAccount') == source_account
                elif item.get('favorite_id'):
                    try:
                        favorite = favorites.get(item['favorite_id'])
                        content = favorite.get('content')
                        if not isinstance(content, dict):
                            raise ValueError('Favorite content identity unavailable.')
                        affected = content.get('sourceAccount') == source_account
                    except (ValueError, KeyError, TypeError):
                        # An unresolved binding cannot suppress other known impacts.
                        affected, unknown = True, True
                elif item.get('station_id') or item.get('source') == 'AUX':
                    affected = False
                else:
                    if slots is None:
                        try:
                            found = favorites.device(speaker_name, speaker_id)
                            slots = library.read_presets(found['ip'])
                        except (ValueError, KeyError, TypeError):
                            slots = {}
                    content = slots.get(item.get('preset') or 1)
                    if content is None and len(slots) != 6:
                        affected, unknown = True, True
                    else:
                        affected = bool(content and content.get('sourceAccount') == source_account)
            else:
                affected = True
            if affected:
                matches.append((speaker_name, item, unknown))
    return matches


def source_schedule_impacts(speaker_id: str, source_account: str | None = None,
                            slot: int | None = None) -> list[dict[str, Any]]:
    with _config_lock:
        return [{'speaker': speaker, 'name': item['name'], 'paused': item['paused'],
                 'review_reason': item.get('review_reason'), 'impact_unknown': unknown}
                for speaker, item, unknown in _source_schedule_matches(get_current_config(), speaker_id,
                                                              source_account, slot)]


def pause_source_schedules(speaker_id: str, source_account: str | None = None,
                           slot: int | None = None,
                           reason: str = 'library_removed') -> list[dict[str, Any]]:
    """Durably pause before a destructive source/button mutation may proceed."""
    global current_config
    with _config_lock:
        config = load_config()
        if config is None:
            raise ValueError('Schedule state could not be read. No source change is safe.')
        affected = _source_schedule_matches(config, speaker_id, source_account, slot)
        if not affected:
            return []
        for _, item, unknown in affected:
            item['paused'], item['review_reason'] = True, reason + (':source_identity_unavailable' if unknown else '')
            item['review_token'] = uuid.uuid4().hex
        _write_config(config)
        current_config = config
        return [{'speaker': speaker, 'name': item['name'], 'paused': True,
                 'review_reason': item['review_reason'], 'impact_unknown': unknown}
                for speaker, item, unknown in affected]


def get_current_config() -> SpeakerSchedules:
    global current_config
    if not current_config:
        current_config = load_config() or {}
    return current_config



class StationRequestConflict(ValueError):
    """A pending station operation has different user-selected semantics."""


class StationWorkerUnavailable(RuntimeError):
    """The Stop request was not accepted, so existing ownership is unchanged."""


def _pending_station_request(previous: dict[str, Any] | None, station_id: str,
                             speaker_id: str, volume: int, intent: str, *,
                             stoppable: bool | None = None) -> dict[str, Any] | None:
    if not previous or previous['terminal'] or previous.get('radio_request_intent') is None:
        return None
    if (previous.get('station_id') == station_id
            and previous.get('speaker_id') == speaker_id
            and previous.get('target_volume') == volume
            and previous.get('radio_request_intent') == intent
            and (stoppable is None or bool(previous.get('listening_session')) == stoppable)):
        return previous
    raise StationRequestConflict(
        'Another radio request is still starting or stopping on this speaker. '
        'Wait for its result before choosing a different station, volume, speaker, or playback mode.')


def queue_station(speaker_name: str, speaker_id: str, station_id: str,
                  volume: int = 5, *, listening: bool = False,
                  stoppable: bool = False) -> dict[str, Any] | None:
    """Manual station play shares cancellation/serialization with routines."""
    with _queue_lock:
        name = 'Station ' + station_id
        previous = playback.last(speaker_name)
        intent = 'listening' if listening else 'quiet_test'
        pending = _pending_station_request(previous, station_id, speaker_id, volume, intent,
                                           stoppable=bool(listening or stoppable))
        if pending is not None:
            return pending
        if BACKGROUND_WORKER_POOL is None:
            return None
        op = playback.begin(speaker_name, name, speaker_id)
        op['outcome'].update(station_id=station_id, speaker_id=speaker_id,
                             listening_session=bool(listening or stoppable), target_volume=volume,
                             radio_request_intent=intent)
        if not submit_background_task(_execute_operation, playback.run_on, op, None, volume, None, 2, True, None, station_id):
            playback.finish(op, 'failed', 'worker_unavailable')
            return None
        return dict(op['outcome'])


def _run_reserved_station_stop(ready: threading.Event,
                               holder: dict[str, playback.Operation]) -> None:
    ready.wait()
    op = holder.get('operation')
    if op is not None:
        _execute_operation(playback.run_station_stop, op)


def _run_reserved_relay_recovery(ready: threading.Event,
                                 holder: dict[str, Any]) -> None:
    ready.wait()
    reserved = holder.get('recovery')
    if reserved is not None:
        from app.core import relay_playback
        op, generation = reserved
        _execute_operation(relay_playback.run_recovery, op, generation)


def queue_relay_recovery(owner: str, ended: dict[str, Any]) -> bool:
    """Reserve capacity before exposing a nonterminal recovery outcome."""
    with _queue_lock:
        if BACKGROUND_WORKER_POOL is None:
            playback.relay_recovery_unavailable(owner)
            return False
        ready = threading.Event()
        holder: dict[str, Any] = {}
        if not submit_background_task(_run_reserved_relay_recovery, ready, holder):
            playback.relay_recovery_unavailable(owner)
            return False
        try:
            reserved = playback.begin_relay_recovery(owner, ended)
            if reserved is None:
                return False
            holder['recovery'] = reserved
            return True
        finally:
            ready.set()


def queue_station_stop(speaker_name: str, speaker_id: str, station_id: str,
                       operation_id: str) -> dict[str, Any] | None:
    with _queue_lock:
        if BACKGROUND_WORKER_POOL is None:
            raise StationWorkerUnavailable
        ready = threading.Event()
        holder: dict[str, playback.Operation] = {}
        if not submit_background_task(_run_reserved_station_stop, ready, holder):
            raise StationWorkerUnavailable
        try:
            op = playback.begin_station_stop(speaker_name, speaker_id, station_id, operation_id)
            if op is None:
                return None
            holder['operation'] = op
            return dict(op['outcome'])
        finally:
            ready.set()


def queue_collection_stop(speaker_name: str, speaker_id: str,
                          operation_id: str) -> dict[str, Any] | None:
    with _queue_lock:
        if BACKGROUND_WORKER_POOL is None:
            raise StationWorkerUnavailable
        ready = threading.Event()
        holder: dict[str, playback.Operation] = {}
        if not submit_background_task(_run_reserved_station_stop, ready, holder):
            raise StationWorkerUnavailable
        try:
            op = playback.begin_collection_stop(speaker_name, speaker_id, operation_id)
            if op is None:
                return None
            holder['operation'] = op
            return dict(op['outcome'])
        finally:
            ready.set()


def queue_direct_radio_test(speaker_name: str, speaker_id: str,
                            station_id: str, saved_url: str) -> dict[str, Any] | None:
    """Explicit diagnostics only. No automatic routine calls this path."""
    from app.core import direct_radio
    with _queue_lock:
        name = 'Direct radio test ' + station_id
        previous = playback.last(speaker_name)
        pending = _pending_station_request(previous, station_id, speaker_id, 5, 'direct_test')
        if pending is not None:
            return pending
        if BACKGROUND_WORKER_POOL is None:
            return None
        op = playback.begin(speaker_name, name, speaker_id)
        op['outcome'].update(station_id=station_id, speaker_id=speaker_id,
                             listening_session=False, target_volume=5,
                             radio_request_intent='direct_test')
        if not submit_background_task(_execute_operation, direct_radio.run, op, saved_url):
            playback.finish(op, 'failed', 'worker_unavailable')
            return None
        return dict(op['outcome'])
