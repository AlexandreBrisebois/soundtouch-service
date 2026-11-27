"""Scheduled radio through Wisp's volume-gated per-speaker MP3 relay."""
import time
from typing import Any
import xml.etree.ElementTree as ET

from app.core import control, direct_radio, favorites, playback, radio_relay, radio_upstream


def _owner(op: playback.Operation, session: radio_relay.Session) -> None:
    if not playback.current(op) or not radio_relay.active(session, op['outcome']['operation_id']):
        raise direct_radio.TestError('radio_session_no_longer_owned')


def _post_stop_owner(op: playback.Operation) -> None:
    if not playback.current(op):
        raise direct_radio.TestError('radio_session_no_longer_owned')
    other = radio_relay.for_device(op['device_id'])
    if other is not None and other['owner'] != op['outcome']['operation_id']:
        raise direct_radio.TestError('radio_session_no_longer_owned')


def _guard(op: playback.Operation, session: radio_relay.Session,
           volume: int | None = None) -> dict[str, Any]:
    _owner(op, session)
    value = direct_radio._guard(op, session['url'], volume)
    _owner(op, session)
    return value


def _volume(op: playback.Operation, session: radio_relay.Session, before: int, target: int) -> None:
    op['volume_done'].clear()
    try:
        if op['mode'] == 'on' and op['preempt_fade_up']:
            return
        if not playback.current(op):
            raise direct_radio.TestError('radio_session_no_longer_owned')
        op['pending_volume'] = target
        def write(_ip: str) -> bool:
            _guard(op, session, before)
            return playback.current(op) and control.set_volume(
                direct_radio._address(op), target, timeout=playback._budget(op, 2))
        try:
            direct_radio._write(op, write)
        except Exception:
            op['pending_volume'] = None
            raise
        deadline = min(op['deadline'], time.monotonic() + 5.0)
        previous = before
        target_seen = False
        while playback.current(op) and time.monotonic() < deadline:
            _owner(op, session)
            try:
                observed = direct_radio._snapshot(op, allow_unstable_volume=True)
            except Exception:
                op['pending_volume'] = None
                raise
            _owner(op, session)
            actual, reported_target = observed['volume'], observed['target_volume']
            if not direct_radio._owned(observed, session['url']):
                op['pending_volume'] = None
                playback.finish(op, 'unknown', 'direct_source_or_volume_changed')
                raise direct_radio.TestError('direct_source_or_volume_changed')
            if not min(previous, target) <= actual <= max(previous, target):
                op['pending_volume'] = None
                playback.finish(op, 'unknown', 'direct_source_or_volume_changed')
                raise direct_radio.TestError('direct_source_or_volume_changed')
            if reported_target == target:
                target_seen = True
            elif target_seen or not (actual == before and reported_target == before):
                op['pending_volume'] = None
                playback.finish(op, 'unknown', 'direct_source_or_volume_changed')
                raise direct_radio.TestError('direct_source_or_volume_changed')
            if actual == target and reported_target == target:
                try:
                    _guard(op, session, target)
                except Exception:
                    op['pending_volume'] = None
                    raise
                op['expected_volume'] = target
                op['pending_volume'] = None
                return
            previous = actual
            op['changed'].wait(min(.25, max(0.0, deadline - time.monotonic())))
            op['changed'].clear()
        if not playback.current(op):
            op['pending_volume'] = None
            raise direct_radio.TestError('radio_session_no_longer_owned')
        playback.finish(op, 'unknown', 'volume_not_confirmed')
        raise direct_radio.TestError('volume_not_confirmed')
    finally:
        op['volume_done'].set()


def _automatic_idle(op: playback.Operation) -> None:
    data = playback._read(op, allow_unselected=op['radio_idle'] is not None)
    if data is not None and data.get('status', '').upper() == 'STANDBY':
        return
    evidence = op['radio_idle']
    if data is None or evidence is None or data.get('source_type') != 'INVALID_SOURCE':
        raise direct_radio.TestError('radio_speaker_no_longer_standby')
    observed = direct_radio._snapshot(op)
    if not (observed['source'] == 'INVALID_SOURCE' and observed['bose_state'] == ''
            and observed['state'] == 'PAUSED_PLAYBACK' and observed['transport_status'] == 'OK'
            and op['radio_idle'] is evidence and observed['volume'] == evidence['volume']):
        raise direct_radio.TestError('radio_owned_idle_changed')


def _preflight_state(op: playback.Operation, *, require_idle: bool) -> bytes:
    if require_idle:
        return direct_radio._idle(op)
    value = direct_radio._playing(op)
    source, state = value.get('source'), direct_radio._text(value, 'playStatus')
    content = value.find('ContentItem')
    return repr((source, state, ET.tostring(content) if content is not None else b'')).encode()


def run_on(op: playback.Operation, station_id: str, saved_url: str,
           volume: int, fade_duration: float, force: bool) -> None:
    session = None
    succeeded = False
    preempted = False
    require_idle = not (force and op['outcome'].get('listening_session') is True)
    try:
        op['deadline'] = time.monotonic() + 60
        playback.update_outcome(
            op,
            target_volume=volume,
            fade_in_duration=fade_duration,
            physical_stop_may_be_needed=False,
        )
        base = radio_relay.base_url(favorites.radio_base())
        # The normal automatic preflight already requires Standby. Repeat after
        # upstream preparation, immediately before the source-changing command.
        if not force:
            _automatic_idle(op)
        initial = _preflight_state(op, require_idle=require_idle)
        initial_volume = direct_radio._volume(op)
        direct_radio._ungrouped(op)
        direct_radio._capabilities(op)
        session = radio_relay.prepare(op['device_id'] or '', direct_radio._address(op),
                                      op['outcome']['operation_id'], station_id,
                                      op['outcome']['schedule_name'], saved_url, base)
        _owner(op, session)
        def select(_ip: str) -> bool:
            direct_radio._ungrouped(op)
            if _preflight_state(op, require_idle=require_idle) != initial or direct_radio._volume(op) != initial_volume:
                raise direct_radio.TestError('radio_preflight_changed')
            if not force:
                _automatic_idle(op)
            _owner(op, session)
            direct_radio._soap(direct_radio._address(op), 'SetAVTransportURI', playback._budget(op, 2),
                               CurrentURI=session['url'], CurrentURIMetaData='')
            return True
        direct_radio._write(op, select)
        after = _guard(op, session)
        # No audio bytes have left Wisp, even if SetURI reset actual/target to 10.
        _volume(op, session, after['volume'], 0)
        op['expected_volume'] = 0
        while not session['connected'].is_set():
            _guard(op, session, 0)
            if not playback.wait(op, .1):
                return
        _guard(op, session, 0)
        if not radio_relay.release(session, op['outcome']['operation_id']):
            raise direct_radio.TestError('radio_gate_not_released')
        playback.update_outcome(op, physical_stop_may_be_needed=True)
        while True:
            observed = _guard(op, session, 0)
            if observed['bose_state'] == 'PLAY_STATE':
                break
            if not playback.wait(op, .25):
                return
        playback.confirm_schedule_owner(op)
        curve = str(op['outcome'].get('fade_curve') or 'linear')
        duration = min(playback.MAX_FADE_SECONDS, max(0.0, fade_duration))
        op['deadline'] = time.monotonic() + duration + 120.0
        started = time.monotonic()
        current_volume = 0
        if duration > 0 and volume > 0:
            while current_volume < volume:
                if op['preempt_fade_up'] or not playback.current(op):
                    preempted = True
                    return
                _, due = playback._next_fade_target(
                    0, volume, current_volume, time.monotonic() - started, duration, curve=curve)
                if not playback.wait(op, max(0.0, started + due - time.monotonic())):
                    return
                if op['preempt_fade_up'] or not playback.current(op):
                    preempted = True
                    return
                target, _ = playback._next_fade_target(
                    0, volume, current_volume, time.monotonic() - started, duration, curve=curve)
                _volume(op, session, current_volume, target)
                if op['preempt_fade_up'] or not playback.current(op):
                    preempted = True
                    return
                current_volume = target
        elif volume > 0:
            if op['preempt_fade_up'] or not playback.current(op):
                preempted = True
                return
            _volume(op, session, 0, volume)
        if op['preempt_fade_up'] or not playback.current(op):
            preempted = True
            return
        _guard(op, session, volume)
        playback.finish(op, 'playing', 'radio_relay_speaker_reported_playing')
        succeeded = True
    except Exception as error:
        reason = ('radio_upstream_' + error.reason if isinstance(error, radio_upstream.UpstreamError)
                  else str(error) if isinstance(error, (direct_radio.TestError, radio_relay.RelayError))
                  else 'radio_relay_start_unavailable')
        playback.finish(op, 'unknown', reason)
    finally:
        keep_relay = (
            preempted
            or (op['outcome'].get('automatic_schedule')
                and op['outcome'].get('schedule_playback_verified')
                and op['outcome'].get('reason') == 'volume_not_confirmed')
        )
        if session is not None and not succeeded and not keep_relay and radio_relay.active(session, op['outcome']['operation_id']):
            radio_relay.close(session)


def run_off(op: playback.Operation, session: radio_relay.Session, fade_duration: float,
            *, power_off: bool = False) -> None:
    op['mode'] = 'relay_stop'
    scheduled = bool(power_off or op['outcome'].get('scheduled_shutdown'))
    playback.update_outcome(
        op,
        fade_state='pending',
        shutdown_state='pending' if scheduled else 'skipped',
    )
    try:
        observed = _guard(op, session)
        volume = observed['volume']
        curve = str(op['outcome'].get('fade_curve') or 'linear')
        duration = min(playback.MAX_FADE_SECONDS, max(0.0, fade_duration))
        op['deadline'] = time.monotonic() + duration + 120.0
        started = time.monotonic()
        current_volume = volume
        if duration > 0 and volume > 0:
            playback.update_outcome(op, fade_state='starting')
            while current_volume > 0:
                _, due = playback._next_fade_target(
                    volume, 0, current_volume, time.monotonic() - started, duration, curve=curve)
                if not playback.wait(op, max(0.0, started + due - time.monotonic())):
                    playback.update_outcome(
                        op,
                        fade_state='canceled',
                        **({'shutdown_state': 'canceled'} if scheduled else {}),
                    )
                    return
                target, _ = playback._next_fade_target(
                    volume, 0, current_volume, time.monotonic() - started, duration, curve=curve)
                _volume(op, session, current_volume, target)
                current_volume = target
            playback.update_outcome(op, fade_state='completed')
        else:
            playback.update_outcome(op, fade_state='skipped')
            if volume > 0:
                _volume(op, session, volume, 0)
        def stop(_ip: str) -> bool:
            _guard(op, session, 0)
            direct_radio._soap(direct_radio._address(op), 'Stop', playback._budget(op, 2))
            return True
        direct_radio._write(op, stop)

        stop_deadline = min(op['deadline'], time.monotonic() + 5.0)
        after: dict[str, Any] | None = None
        already_standby = inactive = stopped = False
        while playback.current(op) and time.monotonic() < stop_deadline:
            _post_stop_owner(op)
            after = direct_radio._snapshot(op)
            _post_stop_owner(op)
            already_standby = after['source'] == 'STANDBY' and after['volume'] == 0
            inactive = (after['source'] == 'INVALID_SOURCE'
                        and after['bose_state'] in ('', 'UNKNOWN')
                        and after['state'] in ('PAUSED_PLAYBACK', 'STOPPED', 'NO_MEDIA_PRESENT')
                        and after['volume'] == 0 and after['transport_status'] == 'OK')
            stopped = (after['uri'] == session['url'] and after['source'] == 'UPNP'
                       and after['state'] == 'STOPPED' and after['bose_state'] == 'STOP_STATE'
                       and after['volume'] == 0 and after['transport_status'] == 'OK')
            if already_standby or inactive or stopped:
                break
            if (after['source'] not in {'UPNP', 'INVALID_SOURCE', 'STANDBY'}
                    or (after['source'] == 'UPNP' and after['uri'] != session['url'])
                    or after['volume'] != 0 or after['transport_status'] != 'OK'):
                raise direct_radio.TestError('radio_stop_readback_unknown')
            remaining = stop_deadline - time.monotonic()
            if remaining <= 0 or not playback.wait(op, min(0.25, remaining)):
                break
        if not playback.current(op):
            if scheduled:
                playback.update_outcome(op, shutdown_state='canceled')
            return
        if not (already_standby or inactive or stopped):
            raise direct_radio.TestError('radio_stop_readback_unknown')

        if already_standby:
            ip = playback._address(op)
            if ip is None:
                return
            data = playback.status.get_now_playing(ip, timeout=playback._budget(op))
            observed_at = data.get('observed_at')
            if (data.get('device_id') == op['device_id']
                    and data.get('status', '').upper() == 'STANDBY'
                    and data.get('source_type') == 'STANDBY'
                    and isinstance(observed_at, (int, float)) and not isinstance(observed_at, bool)):
                playback.update_outcome(
                    op,
                    relay_active=False, physical_stop_may_be_needed=False,
                    shutdown_state='completed' if scheduled else 'skipped')
                radio_relay.close(session, 'completed')
                playback.finish(op, 'completed', 'speaker_reported_standby', observed_at)
                return
            raise direct_radio.TestError('standby_not_verified')

        if power_off:
            playback.update_outcome(op, shutdown_state='starting')
            became_standby = False
            # Keep the exact relay lease until POWER is reserved. Only the
            # identity-checked post-Stop tuple established above permits it.
            def power(ip: str) -> bool:
                nonlocal became_standby
                _post_stop_owner(op)
                fresh = direct_radio._snapshot(op)
                if fresh['source'] == 'STANDBY' and fresh['volume'] == 0:
                    became_standby = True
                    return True
                same_inactive = (inactive and fresh['source'] == 'INVALID_SOURCE'
                                 and fresh['bose_state'] in ('', 'UNKNOWN')
                                 and fresh['state'] in ('PAUSED_PLAYBACK', 'STOPPED', 'NO_MEDIA_PRESENT'))
                same_stopped = (stopped and fresh['uri'] == session['url']
                                and fresh['source'] == 'UPNP'
                                and fresh['state'] == 'STOPPED'
                                and fresh['bose_state'] == 'STOP_STATE')
                if (fresh['volume'] != 0 or fresh['transport_status'] != 'OK'
                        or not (same_inactive or same_stopped)):
                    raise direct_radio.TestError('radio_shutdown_ownership_changed')
                _post_stop_owner(op)
                return control.power_action(ip, timeout=playback._budget(op, 3))
            direct_radio._write(op, power)
            op['deadline'] = min(op['deadline'], time.monotonic() + 5.0)
            while playback.current(op) and time.monotonic() < op['deadline']:
                ip = playback._address(op)
                if ip is None:
                    return
                data = playback.status.get_now_playing(ip, timeout=playback._budget(op))
                observed_at = data.get('observed_at')
                if (data.get('device_id') == op['device_id']
                        and data.get('status', '').upper() == 'STANDBY'
                        and data.get('source_type') == 'STANDBY'
                        and isinstance(observed_at, (int, float)) and not isinstance(observed_at, bool)):
                    playback.update_outcome(
                        op,
                        relay_active=False, physical_stop_may_be_needed=False,
                        shutdown_state='completed')
                    radio_relay.close(session, 'completed')
                    playback.finish(op, 'completed', 'speaker_reported_standby', observed_at)
                    return
                if became_standby:
                    break
                remaining = op['deadline'] - time.monotonic()
                if remaining <= 0 or not playback.wait(op, min(0.25, remaining)):
                    break
            if not playback.current(op):
                playback.update_outcome(op, shutdown_state='canceled')
                return
            playback.update_outcome(op, shutdown_state='unknown')
            raise direct_radio.TestError('standby_not_verified')
        playback.update_outcome(op, relay_active=False, physical_stop_may_be_needed=False)
        radio_relay.close(session, 'completed')
        playback.finish(op, 'completed', 'radio_stop_acknowledged_source_inactive' if inactive
                        else 'radio_stopped_verified')
        playback.record_radio_idle(op, after or {})
    except Exception as error:
        updates: dict[str, Any] = {}
        if op['outcome'].get('fade_state') == 'starting':
            updates['fade_state'] = 'unknown'
        if scheduled and op['outcome'].get('shutdown_state') in {'pending', 'starting'}:
            updates['shutdown_state'] = 'unknown'
        if updates:
            playback.update_outcome(op, **updates)
        reason = str(error) if isinstance(error, direct_radio.TestError) else 'radio_relay_stop_unavailable'
        playback.finish(op, 'unknown', reason)
    finally:
        if radio_relay.active(session, op['outcome']['operation_id']):
            radio_relay.close(session)


def run_recovery(op: playback.Operation, generation: str) -> None:
    """Replace one exact stalled relay lease without treating stale Playing as liveness."""
    grant = playback.recovery_grant(op, generation, claim=True)
    if grant is None:
        return
    session = None
    succeeded = False
    wrote = False

    def current_grant() -> dict[str, Any]:
        value = playback.recovery_grant(op, generation)
        if value is None:
            raise direct_radio.TestError('radio_recovery_no_longer_owned')
        return value

    def require_station() -> None:
        current_grant()
        try:
            saved = favorites.station(grant['station_id'])
        except (ValueError, KeyError, TypeError):
            raise direct_radio.TestError('radio_recovery_station_changed') from None
        if saved.get('url') != grant['saved_url']:
            raise direct_radio.TestError('radio_recovery_station_changed')
        current_grant()

    def require_owned(url: str, volume: int, *, play_state: bool = False) -> dict[str, Any]:
        current_grant()
        observed = direct_radio._snapshot(op)
        if (not direct_radio._owned(observed, url, volume)
                or (play_state and observed['bose_state'] != 'PLAY_STATE')):
            raise direct_radio.TestError('radio_recovery_evidence_changed')
        current_grant()
        return observed

    def set_volume(url: str, before: int, target: int) -> None:
        nonlocal wrote
        def write(_ip: str) -> bool:
            nonlocal wrote
            require_owned(url, before)
            current_grant()
            wrote = True
            return control.set_volume(direct_radio._address(op), target,
                                      timeout=playback._budget(op, 2))
        direct_radio._write(op, write)
        deadline = min(op['deadline'], time.monotonic() + 5.0)
        previous = before
        target_seen = False
        while playback.current(op) and time.monotonic() < deadline:
            current_grant()
            observed = direct_radio._snapshot(op, allow_unstable_volume=True)
            if not direct_radio._owned(observed, url):
                raise direct_radio.TestError('radio_recovery_evidence_changed')
            actual, reported_target = observed['volume'], observed['target_volume']
            if not min(previous, target) <= actual <= max(previous, target):
                raise direct_radio.TestError('radio_recovery_evidence_changed')
            if reported_target == target:
                target_seen = True
            elif target_seen or not (actual == before and reported_target == before):
                raise direct_radio.TestError('radio_recovery_evidence_changed')
            if actual == target and reported_target == target:
                require_owned(url, target)
                return
            previous = actual
            op['changed'].wait(min(.25, max(0.0, deadline - time.monotonic())))
            op['changed'].clear()
        current_grant()
        raise direct_radio.TestError('volume_not_confirmed')

    try:
        op['deadline'] = grant['expires_at']
        require_station()
        address = direct_radio._address(op)
        require_owned(grant['prior_url'], grant['target_volume'], play_state=True)
        current_grant()
        session = radio_relay.prepare(
            grant['device_id'], address, grant['operation_id'], grant['station_id'],
            grant['schedule_name'], grant['saved_url'], radio_relay.base_url(favorites.radio_base()))
        current_grant()
        # Recovery has a silent stalled source, so it can establish zero before
        # URI selection. The firmware may reset volume during SetURI; that is
        # checked and lowered again while the new relay remains gated.
        set_volume(grant['prior_url'], grant['target_volume'], 0)

        def select(_ip: str) -> bool:
            nonlocal wrote
            require_station()
            require_owned(grant['prior_url'], 0)
            current_grant()
            wrote = True
            direct_radio._soap(direct_radio._address(op), 'SetAVTransportURI',
                               playback._budget(op, 2), CurrentURI=session['url'],
                               CurrentURIMetaData='')
            return True
        direct_radio._write(op, select)
        after = direct_radio._snapshot(op)
        if not direct_radio._owned(after, session['url']):
            raise direct_radio.TestError('radio_recovery_replacement_unconfirmed')
        current_grant()
        if after['volume'] != 0:
            set_volume(session['url'], after['volume'], 0)
        else:
            require_owned(session['url'], 0)
        while not session['connected'].is_set():
            require_station()
            require_owned(session['url'], 0)
            if not playback.wait(op, .1):
                return
        require_station()
        require_owned(session['url'], 0)
        if not playback.release_recovery_gate(op, generation, session):
            raise direct_radio.TestError('radio_recovery_gate_not_released')
        while True:
            observed = require_owned(session['url'], 0)
            if observed['bose_state'] == 'PLAY_STATE':
                break
            if not playback.wait(op, .25):
                return
        duration = min(playback.MAX_FADE_SECONDS, max(0, grant['fade_duration']))
        op['deadline'] = min(grant['expires_at'], time.monotonic() + duration + 5)
        started = time.monotonic()
        current_volume = 0
        for target in range(1, grant['target_volume'] + 1) if duration else [grant['target_volume']]:
            due = started + duration * target / max(grant['target_volume'], 1)
            if not playback.wait(op, max(0, due - time.monotonic())):
                return
            set_volume(session['url'], current_volume, target)
            current_volume = target
        require_owned(session['url'], grant['target_volume'], play_state=True)
        playback.complete_recovery(op, generation)
        succeeded = True
    except Exception as error:
        reason = (str(error) if isinstance(error, (direct_radio.TestError, radio_relay.RelayError))
                  else 'radio_recovery_unavailable')
        prewrite = not wrote and reason in {
            'radio_recovery_station_changed', 'radio_recovery_evidence_changed',
            'direct_identity_or_ownership_unavailable', 'direct_observation_unavailable',
            'direct_grouped_or_zone_unknown', 'direct_volume_identity_or_mute_unknown',
            'direct_volume_unavailable', 'direct_volume_unstable',
        }
        playback.end_recovery(op, generation, reason,
                              recovery_state='declined' if prewrite else 'failed')
    finally:
        if session is not None and not succeeded and radio_relay.active(session, grant['operation_id']):
            radio_relay.close(session)
