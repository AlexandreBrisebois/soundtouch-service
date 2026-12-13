import errno
import logging
import copy
import hashlib
import tempfile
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
CONTROL_WORKER_POOL: ThreadPoolExecutor | None = None

SpeakerSchedules = dict[str, list[Schedule]]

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
_sleep_timers: dict[str, dict[str, Any]] = {}
_sleep_lock = threading.Lock()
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
    for _ in range(24 * 60):
        instants = [stamp for stamp in _local_instants(candidate, candidate.strftime('%H:%M')) if stamp > start]
        if instants:
            return min(instants)
        candidate += timedelta(minutes=1)
    return None


MAX_ENDED_RECORDS = 64
MISSED_END_SECONDS = 60.0


def _scheduled_ends_path() -> Path | None:
    raw = os.getenv("WISP_SCHEDULED_ENDS_FILE", "").strip()
    return Path(raw) if raw else None


def _persist_scheduled_ends() -> None:
    path = _scheduled_ends_path()
    if path is None:
        return
    records: list[dict[str, Any]] = []
    with _end_lock:
        for operation_id, entry in _scheduled_ends.items():
            if entry.get('state') != 'pending':
                continue
            lease = playback.snapshot_schedule_lease(entry['speaker'], operation_id)
            if lease is None and entry['schedule'].get('station_id'):
                continue
            records.append({
                'operation_id': operation_id,
                'speaker': entry['speaker'],
                'schedule': copy.deepcopy(entry['schedule']),
                'end': entry['end'],
                'lease': lease,
                'quarantined': playback.quarantined(operation_id),
            })
    tmp_path: Path | None = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            mode="w", dir=path.parent, prefix=".scheduled_ends.", suffix=".tmp", delete=False
        ) as tmp:
            tmp_path = Path(tmp.name)
            json.dump({"version": 1, "ends": records}, tmp, indent=2)
            tmp.flush()
            os.fsync(tmp.fileno())
        os.replace(tmp_path, path)
    except OSError as exc:
        logger.warning("Could not persist scheduled ends (%s).", type(exc).__name__)
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)


def _restore_scheduled_ends(now: float) -> tuple[int, int]:
    path = _scheduled_ends_path()
    if path is None or not path.exists():
        return 0, 0
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        logger.warning("Could not load persisted scheduled ends (%s).", type(exc).__name__)
        return 0, 1
    entries = raw.get("ends") if isinstance(raw, dict) else None
    if not isinstance(entries, list):
        return 0, 1
    restored = 0
    dropped = 0
    with _end_lock:
        for record in entries:
            if not isinstance(record, dict):
                dropped += 1
                continue
            op_id = record.get("operation_id")
            speaker = record.get("speaker")
            schedule = record.get("schedule")
            end = record.get("end")
            lease = record.get("lease")
            if (not isinstance(op_id, str) or not op_id
                    or not isinstance(speaker, str) or not speaker
                    or not isinstance(schedule, dict)
                    or isinstance(end, bool) or not isinstance(end, (int, float))
                    or not (isinstance(lease, dict)
                            or (lease is None and not schedule.get('station_id')))):
                dropped += 1
                continue
            if end < now - MISSED_END_SECONDS:
                dropped += 1
                continue
            owned = lease is not None and playback.restore_schedule_owner(speaker, op_id, lease)
            if owned or not schedule.get('station_id'):
                if record.get('quarantined') is True:
                    playback.quarantine(op_id)
                _scheduled_ends[op_id] = {
                    'speaker': speaker,
                    'schedule': copy.deepcopy(schedule),
                    'end': float(end),
                    'state': 'pending',
                    'reason': None,
                    'late_seconds': 0.0,
                    '_persisted': (playback.quarantined(op_id), owned),
                }
                restored += 1
            else:
                dropped += 1
    _persist_scheduled_ends()
    return restored, dropped


def _capture_end(speaker: str, schedule: Schedule, outcome: dict[str, Any] | None, start: float) -> None:
    operation_id = outcome.get('operation_id') if outcome else None
    if not operation_id:
        if schedule.get('station_id'):
            return
        operation_id = uuid.uuid4().hex
    end = _occurrence_end(start, schedule)
    if end is not None:
        _store_end(operation_id, speaker, schedule, end)


def _arm_routine_end(speaker: str, schedule: Schedule, now: float, minute: str) -> None:
    """A non-radio OFF time applies even when no ON captured an end for it."""
    on_time, off_time = schedule.get('on_time'), schedule.get('off_time')
    if schedule.get('station_id') or minute != off_time or on_time == off_time:
        return
    today = datetime.fromtimestamp(now)
    started = today - timedelta(days=1) if on_time and minute < on_time else today
    days = schedule.get('days')
    if days and started.strftime('%A').lower() not in days:
        return
    with _end_lock:
        if any(entry['speaker'] == speaker and entry['schedule']['name'] == schedule['name']
               and datetime.fromtimestamp(entry['end']).date() == today.date()
               for entry in _scheduled_ends.values()):
            return
        _store_end(uuid.uuid4().hex, speaker, schedule, now)


def _store_end(operation_id: str, speaker: str, schedule: Schedule, end: float) -> None:
    with _end_lock:
        _scheduled_ends[operation_id] = {
            'speaker': speaker, 'schedule': copy.deepcopy(schedule), 'end': end,
            'state': 'pending', 'reason': None, 'late_seconds': 0.0,
        }
        finished = [op_id for op_id, entry in _scheduled_ends.items()
                    if entry['state'] not in {'pending', 'dispatching'}]
        for op_id in finished[:-MAX_ENDED_RECORDS]:
            _scheduled_ends.pop(op_id, None)


def _log_with_fields(level: int, message: str, **fields: Any) -> None:
    logger.log(level, message, extra={"event_fields": fields})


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
    if schedule.get("fade_curve") == "gentle":
        normalized["fade_curve"] = "gentle"
    if schedule.get("shuffle") is True:
        normalized["shuffle"] = True
    if normalized["paused"] and schedule.get("vacation_paused") is True:
        normalized["vacation_paused"] = True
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
    payload = _build_config_document(config)
    CONFIG_FILE_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            dir=CONFIG_FILE_PATH.parent,
            prefix=".config.",
            suffix=".tmp",
            delete=False,
        ) as tmp:
            tmp_path = Path(tmp.name)
            json.dump(payload, tmp, indent=4)
            tmp.flush()
            os.fsync(tmp.fileno())
        os.replace(tmp_path, CONFIG_FILE_PATH)
        return
    except OSError as exc:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
        if exc.errno != errno.EBUSY:
            raise
    with CONFIG_FILE_PATH.open("w") as f:
        json.dump(payload, f, indent=4)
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
            
            action = mutation["action"]
            speaker = mutation["speaker"]
            schedule_name = mutation["schedule_name"]
            previous_name = mutation.get("previous_name")
            data = mutation.get("data")
            
            with _config_lock:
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

                _write_config(config)

                _log_with_fields(
                    logging.INFO,
                    "Applied config mutation.",
                    action=action,
                    speaker=speaker,
                    schedule=schedule_name,
                )

                global current_config
                current_config = config
        except Exception as e:
            logger.exception("Error processing config mutation: %s", e)
        finally:
            config_queue.task_done()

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
    if schedule.get('fade_curve') == 'gentle':
        op['outcome']['fade_curve'] = 'gentle'
    if schedule.get('shuffle') is True:
        op['outcome']['shuffle'] = True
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
    with _end_lock:
        overdue = _scheduled_ends.get(operation_id or '', {}).get('late_seconds', 0.0) > MISSED_END_SECONDS
    if operation_id is not None and (schedule.get('station_id') or overdue):
        op = playback.begin_schedule_off(speaker_name, operation_id, schedule)
        end_reason = ('shutdown_ownership_unconfirmed'
                      if op is None and playback.schedule_owner(speaker_name, operation_id)
                      else 'schedule_no_longer_owner')
    else:
        op, end_reason = playback.begin_routine_off(speaker_name, operation_id, schedule)
    if op is None:
        end_state = {'shutdown_ownership_unconfirmed': 'unknown',
                     'other_routine_starting': 'pending'}.get(end_reason, 'skipped')
        with _end_lock:
            end = _scheduled_ends.get(operation_id)
            if end is not None:
                end.update(state=end_state, reason=end_reason)
        _persist_scheduled_ends()
        _log_with_fields(
            logging.WARNING if end_state == 'unknown' else logging.INFO,
            "Scheduled OFF skipped before execution.",
            speaker=speaker_name,
            schedule=schedule.get('name'),
            state=end_state,
            reason=end_reason,
        )
        return
    _execute_operation(playback.run_off, op, fade_duration)
    with _end_lock:
        end = _scheduled_ends.get(operation_id)
        if end is not None:
            end.update(state=op['outcome']['state'], reason=op['outcome']['reason'])
    _persist_scheduled_ends()
    _log_with_fields(
        logging.INFO if op['outcome'].get('state') == 'completed' else logging.WARNING,
        "Scheduled OFF finished.",
        speaker=speaker_name,
        schedule=schedule.get('name'),
        state=op['outcome'].get('state'),
        reason=op['outcome'].get('reason'),
        fade_state=op['outcome'].get('fade_state'),
        shutdown_state=op['outcome'].get('shutdown_state'),
    )


def queue_off(speaker_name: str, schedule: Schedule, operation_id: str | None = None,
              fade_duration: float | None = None) -> dict[str, Any] | None:
    with _queue_lock:
        if CONTROL_WORKER_POOL is None and BACKGROUND_WORKER_POOL is None:
            return None
        if operation_id is None and schedule.get('station_id'):
            return {'state': 'skipped', 'reason': 'schedule_no_owned_occurrence', 'terminal': True}
        duration = schedule['fade_out_duration'] if fade_duration is None else fade_duration
        if not submit_control_task(_execute_scheduled_off, speaker_name, schedule, operation_id, duration):
            return None
        return {'state': 'accepted', 'reason': 'end_queued', 'terminal': False}


def _end_refusal(speaker: str, schedule: Schedule, owned: bool, late: float) -> str | None:
    """Radio ends need ownership; other ends apply to any audio when they are on time."""
    if schedule.get('station_id'):
        return None if owned else 'schedule_no_longer_owner'
    if any(item['name'] == schedule['name'] and item.get('paused')
           for item in current_config.get(speaker, [])):
        return 'schedule_paused'
    if late > MISSED_END_SECONDS and not owned:
        return 'end_missed'
    return None


def _reconcile_ends(now: float) -> None:
    """Reserve at most one end worker per due captured occurrence."""
    changed = False
    with _end_lock:
        for operation_id, end in _scheduled_ends.items():
            if end['state'] == 'pending' and _scheduled_ends_path() is not None:
                leased = playback.snapshot_schedule_lease(end['speaker'], operation_id) is not None
                mark = (playback.quarantined(operation_id), leased)
                if (leased or not end['schedule'].get('station_id')) and end.get('_persisted') != mark:
                    end['_persisted'] = mark
                    changed = True
            if end['state'] != 'pending' or now < end['end']:
                continue
            speaker, schedule = end['speaker'], end['schedule']
            owned = playback.schedule_owner(speaker, operation_id)
            latest = playback.last(speaker)
            if (not owned and latest and latest.get('operation_id') == operation_id
                    and not latest.get('terminal')):
                continue
            late = max(0.0, now - end['end'])
            refusal = _end_refusal(speaker, schedule, owned, late)
            if refusal:
                end.update(state='skipped', reason=refusal)
                changed = True
                _log_with_fields(
                    logging.INFO,
                    "Scheduled OFF skipped.",
                    speaker=speaker,
                    schedule=schedule.get('name'),
                    reason=refusal,
                )
                continue
            duration = max(0.0, schedule['fade_out_duration'] - late)
            end['late_seconds'] = late
            end.update(state='dispatching', reason='end_queued')
            changed = True
            _log_with_fields(
                logging.INFO,
                "Dispatching scheduled OFF.",
                speaker=speaker,
                schedule=schedule.get('name'),
                late_seconds=round(late, 2),
                fade_out_duration=duration,
            )
            accepted = queue_off(speaker, schedule, operation_id, duration)
            if accepted is None:
                end.update(state='pending', reason='worker_unavailable')
    if changed:
        _persist_scheduled_ends()


def cancel_operation(speaker_name: str, reason: str = 'manual_override') -> None:
    cancel_sleep_timer(speaker_name)
    playback.cancel(speaker_name, reason)


def manual_control(speaker_name: str, callback: Any) -> bool:
    return playback.manual(speaker_name, callback)


def get_last_outcome(speaker_name: str) -> dict[str, Any] | None:
    return playback.last(speaker_name)


def _server_timezone() -> str:
    """Return an IANA timezone name when available, falling back to tzname."""
    tz = os.getenv('TZ')
    if tz:
        return tz
    try:
        resolved = os.path.realpath('/etc/localtime')
        if 'zoneinfo/' in resolved:
            return resolved.split('zoneinfo/', 1)[1]
    except OSError:
        pass
    return time.tzname[0]


def get_schedule_runtime(speaker_name: str) -> list[dict[str, Any]]:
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
        radio = bool(schedule.get('station_id'))
        off_only = radio and not schedule['on_time'] and bool(schedule['off_time'])
        end_state = captured['state'] if captured else ('skipped' if off_only else None)
        result.append({'schedule_name': schedule['name'], 'paused': schedule['paused'],
                       'next_run': next_run, 'timezone': _server_timezone(),
                       'next_event': next_candidate[1] if next_candidate else None,
                       'fade_out_start': datetime.fromtimestamp(off_stamp).astimezone().isoformat() if off_stamp is not None else None,
                       'intended_shutdown': datetime.fromtimestamp(off_stamp + duration).astimezone().isoformat() if off_stamp is not None else None,
                       'end_state': end_state, 'end_reason': captured['reason'] if captured else ('schedule_no_owned_occurrence' if off_only else None),
                       'end_late_seconds': captured['late_seconds'] if captured else None,
                       'ownership_released': bool(radio and captured and end_state == 'skipped'),
                       'startup_ownership_lost': radio and _startup_ownership_lost,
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


def submit_control_task(func: Any, *args: Any, **kwargs: Any) -> bool:
    """Submit a priority stop/off/recovery task onto the dedicated control pool."""
    if CONTROL_WORKER_POOL is None:
        return submit_background_task(func, *args, **kwargs)
    try:
        future = CONTROL_WORKER_POOL.submit(func, *args, **kwargs)
    except (RuntimeError, AttributeError):
        return False
    future.add_done_callback(_log_future_exception)
    return True


def _execute_sleep_off(speaker_name: str, fade_out_seconds: int) -> None:
    from app.core import discovery, status
    device = discovery.resolve_device(speaker_name)
    if not device:
        return
    ip = device["ip"]
    current = status.get_now_playing(ip)
    if current.get("status", "").upper() == "STANDBY":
        return
    op = playback.begin(speaker_name, "Sleep Timer", device.get("device_id") or None, preserve_radio=True)
    op["outcome"]["fade_curve"] = "gentle"
    _execute_operation(playback.run_off, op, float(max(0, min(120, fade_out_seconds))))
    _log_with_fields(logging.INFO, "Sleep timer finished.", speaker=speaker_name,
                     state=op["outcome"].get("state"), reason=op["outcome"].get("reason"))


def _fire_sleep_timer(speaker_name: str, timer_id: str, fade_out_seconds: int) -> None:
    with _sleep_lock:
        entry = _sleep_timers.get(speaker_name)
        if not entry or entry.get("timer_id") != timer_id:
            return
        _sleep_timers.pop(speaker_name, None)
    submit_control_task(_execute_sleep_off, speaker_name, fade_out_seconds)


def schedule_sleep_timer(speaker_name: str, minutes: int, fade_out_seconds: int = 120) -> dict[str, Any]:
    """Schedule a one-shot gentle fade-out bedtime sleep timer for a speaker."""
    if isinstance(minutes, bool) or not isinstance(minutes, int) or not 1 <= minutes <= 480:
        raise ValueError("Sleep timer duration must be between 1 and 480 minutes.")
    if isinstance(fade_out_seconds, bool) or not isinstance(fade_out_seconds, int) or not 0 <= fade_out_seconds <= 600:
        raise ValueError("Fade-out duration must be between 0 and 600 seconds.")
    timer_id = uuid.uuid4().hex
    ends_at = time.time() + minutes * 60
    timer = threading.Timer(minutes * 60, _fire_sleep_timer, args=(speaker_name, timer_id, fade_out_seconds))
    timer.daemon = True
    with _sleep_lock:
        previous = _sleep_timers.pop(speaker_name, None)
        if previous is not None:
            previous["timer"].cancel()
        _sleep_timers[speaker_name] = {
            "timer_id": timer_id,
            "timer": timer,
            "minutes": minutes,
            "fade_out_seconds": fade_out_seconds,
            "ends_at": ends_at,
        }
    timer.start()
    _log_with_fields(logging.INFO, "Sleep timer scheduled.", speaker=speaker_name, minutes=minutes)
    return {
        "speaker": speaker_name,
        "active": True,
        "minutes": minutes,
        "fade_out_seconds": fade_out_seconds,
        "ends_at": ends_at,
    }


def cancel_sleep_timer(speaker_name: str) -> bool:
    """Cancel an active sleep timer for a speaker."""
    with _sleep_lock:
        entry = _sleep_timers.pop(speaker_name, None)
    if entry is None:
        return False
    entry["timer"].cancel()
    _log_with_fields(logging.INFO, "Sleep timer cancelled.", speaker=speaker_name)
    return True


def get_sleep_timer(speaker_name: str) -> dict[str, Any]:
    """Return the active sleep timer state for a speaker."""
    now = time.time()
    with _sleep_lock:
        entry = _sleep_timers.get(speaker_name)
        if not entry:
            return {"speaker": speaker_name, "active": False}
        remaining_seconds = max(0, int(round(entry["ends_at"] - now)))
        return {
            "speaker": speaker_name,
            "active": True,
            "minutes": entry["minutes"],
            "fade_out_seconds": entry["fade_out_seconds"],
            "ends_at": entry["ends_at"],
            "remaining_seconds": remaining_seconds,
        }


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

                config = current_config
                for speaker_name, schedules in config.items():
                    if not isinstance(schedules, list):
                        continue

                    for schedule in schedules:
                        if not isinstance(schedule, dict):
                            continue
                        if schedule.get("paused", False):
                            continue

                        _arm_routine_end(speaker_name, schedule, now_stamp, current_time_str)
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
    global _config_worker_thread, _scheduler_thread, BACKGROUND_WORKER_POOL, CONTROL_WORKER_POOL, _startup_ownership_lost

    with _daemon_lock:
        if _config_worker_thread and _config_worker_thread.is_alive() and _scheduler_thread and _scheduler_thread.is_alive():
            return

        if BACKGROUND_WORKER_POOL is None:
            BACKGROUND_WORKER_POOL = ThreadPoolExecutor(max_workers=8, thread_name_prefix="jobs-bg")
        if CONTROL_WORKER_POOL is None:
            CONTROL_WORKER_POOL = ThreadPoolExecutor(max_workers=8, thread_name_prefix="jobs-ctrl")

        _stop_event.clear()
        _, dropped = _restore_scheduled_ends(time.time())
        _startup_ownership_lost = _scheduled_ends_path() is None or dropped > 0

        if _config_worker_thread is None or not _config_worker_thread.is_alive():
            _config_worker_thread = threading.Thread(target=config_io_worker, daemon=True)
            _config_worker_thread.start()

        if _scheduler_thread is None or not _scheduler_thread.is_alive():
            _scheduler_thread = threading.Thread(target=run_scheduler_loop, daemon=True)
            _scheduler_thread.start()


def shutdown_daemon(timeout: float = 3.0) -> None:
    global _config_worker_thread, _scheduler_thread, BACKGROUND_WORKER_POOL, CONTROL_WORKER_POOL

    with _daemon_lock:
        _stop_event.set()
        _persist_scheduled_ends()
        playback.reset()
        with _sleep_lock:
            for entry in _sleep_timers.values():
                entry["timer"].cancel()
            _sleep_timers.clear()
        with _end_lock:
            _scheduled_ends.clear()
        config_queue.put(None)

        if _config_worker_thread is not None:
            _config_worker_thread.join(timeout=timeout)
            _config_worker_thread = None

        if _scheduler_thread is not None:
            _scheduler_thread.join(timeout=timeout)
            _scheduler_thread = None

    if CONTROL_WORKER_POOL is not None:
        CONTROL_WORKER_POOL.shutdown(wait=False, cancel_futures=True)
        CONTROL_WORKER_POOL = None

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
    with _config_lock:
        if not current_config:
            current_config = load_config() or {}
        return current_config


def pause_all_schedules() -> dict[str, int]:
    """Pause every active schedule across all speakers (vacation mode)."""
    global current_config
    with _config_lock:
        config = copy.deepcopy(get_current_config())
        paused_count = 0
        total_paused = 0
        for schedules in config.values():
            for item in schedules:
                if not item.get("paused", False):
                    item["paused"] = True
                    item["vacation_paused"] = True
                    paused_count += 1
                if item.get("paused", False):
                    total_paused += 1
        _write_config(config)
        current_config = config
    _log_with_fields(logging.INFO, "Paused all schedules.", paused_count=paused_count, total_paused=total_paused)
    return {"paused_count": paused_count, "total_paused": total_paused}


def resume_all_schedules() -> dict[str, int]:
    """Resume vacation-paused (or all non-review-locked paused) schedules."""
    global current_config
    with _config_lock:
        config = copy.deepcopy(get_current_config())
        has_vacation = any(
            item.get("vacation_paused") is True
            for schedules in config.values()
            for item in schedules
        )
        resumed_count = 0
        skipped_review = 0
        for schedules in config.values():
            for item in schedules:
                if not item.get("paused", False):
                    item.pop("vacation_paused", None)
                    continue
                if item.get("review_reason"):
                    item.pop("vacation_paused", None)
                    skipped_review += 1
                    continue
                if has_vacation and item.get("vacation_paused") is not True:
                    continue
                item["paused"] = False
                item.pop("vacation_paused", None)
                resumed_count += 1
        _write_config(config)
        current_config = config
    _log_with_fields(logging.INFO, "Resumed schedules.", resumed_count=resumed_count, skipped_review=skipped_review)
    return {"resumed_count": resumed_count, "skipped_review": skipped_review}


def replace_all_schedules(sanitized: SpeakerSchedules) -> int:
    """Atomically replace the durable schedule configuration from a validated backup."""
    global current_config
    with _config_lock:
        copied = copy.deepcopy(sanitized)
        _write_config(copied)
        current_config = copied
    count = sum(len(items) for items in copied.values())
    _log_with_fields(logging.INFO, "Restored schedules from backup.", schedules_restored=count)
    return count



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
        if CONTROL_WORKER_POOL is None and BACKGROUND_WORKER_POOL is None:
            playback.relay_recovery_unavailable(owner)
            return False
        ready = threading.Event()
        holder: dict[str, Any] = {}
        if not submit_control_task(_run_reserved_relay_recovery, ready, holder):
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
        if CONTROL_WORKER_POOL is None and BACKGROUND_WORKER_POOL is None:
            raise StationWorkerUnavailable
        ready = threading.Event()
        holder: dict[str, playback.Operation] = {}
        if not submit_control_task(_run_reserved_station_stop, ready, holder):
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
        if CONTROL_WORKER_POOL is None and BACKGROUND_WORKER_POOL is None:
            raise StationWorkerUnavailable
        ready = threading.Event()
        holder: dict[str, playback.Operation] = {}
        if not submit_control_task(_run_reserved_station_stop, ready, holder):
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
