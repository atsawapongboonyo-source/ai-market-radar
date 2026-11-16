"""Opt-in Windows stock cycle; no secrets in this parent or in health output.

Uses the existing DPAPI launcher in two sequential child processes. This is
separate from the installed ETF collector and never changes the ETF task.
"""
import argparse
from contextlib import contextmanager
from datetime import date, datetime, timezone
import json
import os
from pathlib import Path
import subprocess
from urllib.request import Request, build_opener
import uuid

from capital_rotation_calendar import last_completed_session
from rotation_public_protocol import PublicDataError
from rotation_stock_protocol import parse_stock

STOCK_URL = 'https://ai-market-radar-rotation-staging.onrender.com/api/rotation/stocks'
SAFE_ERRORS = {'AUTOMATION_DISABLED', 'CREDENTIAL_CONTEXT_PRESENT', 'STALE_UNIVERSE',
               'INVALID_UNIVERSE', 'COLLECT_FAILED', 'PUBLISH_FAILED',
               'LIVE_VERIFICATION_FAILED', 'INVALID_LOCAL_SUMMARY', 'CYCLE_UNAVAILABLE'}


class CycleError(ValueError):
    pass


def preflight(universe, now):
    """Never refresh an evidence timestamp without retrieving/reviewing its source."""
    try:
        day = last_completed_session(now)
        if not universe['version'] or not universe['funds']:
            raise ValueError()
        for fund in universe['funds'].values():
            known = datetime.fromisoformat(fund['known_at'])
            asof = date.fromisoformat(fund['as_of'])
            if fund['kind'] != 'VERIFIED_HOLDINGS' or not fund['stocks'] or known.tzinfo is None:
                raise ValueError()
            if not 0 <= (now - known).total_seconds() <= 7 * 86400 or not 0 <= (day - asof).days <= 7:
                raise CycleError('STALE_UNIVERSE')
        return str(day)
    except CycleError:
        raise
    except (KeyError, ValueError, TypeError):
        raise CycleError('INVALID_UNIVERSE') from None


@contextmanager
def cycle_lock(path):
    """OS-held lock released on process exit; a leftover file is harmless."""
    with Path(path).open('a+b') as handle:
        if os.name == 'nt':
            import msvcrt
            handle.seek(0, 2)
            if handle.tell() == 0:
                handle.write(b'0'); handle.flush()
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            yield
        finally:
            if os.name == 'nt':
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle, fcntl.LOCK_UN)


def atomic_health(path, result):
    tmp = path.with_name(path.name + '.' + uuid.uuid4().hex + '.tmp')
    try:
        tmp.write_text(json.dumps(result, sort_keys=True), encoding='utf-8')
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def read_live():
    from rotation_publisher import NoRedirect
    request = Request(STOCK_URL, headers={'Cache-Control': 'no-cache'}, method='GET')
    with build_opener(NoRedirect()).open(request, timeout=30) as response:
        body = response.read(131073)
    if len(body) > 131072:
        raise CycleError('LIVE_VERIFICATION_FAILED')
    return json.loads(body)


def child_runner(root, feature, mode):
    # Use system PowerShell rather than PATH lookup. Never pass credentials.
    executable = Path(os.environ['SystemRoot']) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
    command = [str(executable), '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass',
               '-File', str(feature / 'rotation-stock-local.ps1'),
               '-CollectorRoot', str(root), '-FeatureRoot', str(feature), '-Mode', mode]
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=270,
                                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        if result.returncode:
            raise ValueError()
        return json.loads(result.stdout)
    except Exception:
        raise CycleError('COLLECT_FAILED' if mode == 'collect' else 'PUBLISH_FAILED') from None


def run_cycle(root, feature, now=None, *, runner=child_runner, live_reader=read_live):
    now = now or datetime.now(timezone.utc)
    feature = Path(feature); root = Path(root)
    result = {'status': 'BLOCKED', 'checked_utc': now.isoformat()}
    # Do not create a wrong installation directory or obscure missing runtime.
    if not feature.is_dir():
        return {**result, 'error_code': 'CYCLE_UNAVAILABLE'}
    try:
        with cycle_lock(feature / 'stock-cycle.lock'):
            try:
                if any(os.environ.get(k) for k in ('ALPACA_DATA_KEY_ID', 'ALPACA_DATA_SECRET_KEY')):
                    raise CycleError('CREDENTIAL_CONTEXT_PRESENT')
                config = json.loads((feature / 'stock-automation.json').read_text())
                if config.get('enabled') is not True:
                    raise CycleError('AUTOMATION_DISABLED')
                universe = json.loads((feature / 'runtime/data/rotation-stock-universe-v1.json').read_text())
                session = preflight(universe, now)
                if config.get('universe_version') != universe['version']:
                    raise CycleError('INVALID_UNIVERSE')
                result.update(session=session, universe_version=universe['version'])
                summary_path = feature / 'public-summary.json'
                try:
                    local = parse_stock(summary_path.read_bytes(), now, universe)
                    if (now - datetime.fromisoformat(local['generated_utc'])).total_seconds() >= 24 * 3600:
                        raise ValueError()
                except (OSError, ValueError, PublicDataError):
                    collected = runner(root, feature, 'collect')
                    if collected.get('status') != 'COLLECTED' or collected.get('session') != session:
                        raise CycleError('COLLECT_FAILED')
                    try:
                        local = parse_stock(summary_path.read_bytes(), now, universe)
                    except Exception:
                        raise CycleError('INVALID_LOCAL_SUMMARY') from None
                try:
                    live = live_reader()
                except Exception:
                    live = None
                expected = {'status': 'RESEARCH_ONLY', **local}
                published = False
                if live != expected:
                    response = runner(root, feature, 'publish')
                    if response.get('http') != 200 or response.get('response', {}).get('status') not in ('ACCEPTED', 'UNCHANGED'):
                        raise CycleError('PUBLISH_FAILED')
                    published = True
                    try:
                        if live_reader() != expected:
                            raise ValueError()
                    except Exception:
                        raise CycleError('LIVE_VERIFICATION_FAILED') from None
                result.update(status='UP_TO_DATE', published=published, stock_rows=len(local['stocks']),
                              audit_sha256=local['audit_sha256'])
            except Exception as exc:
                code = str(exc) if isinstance(exc, CycleError) and str(exc) in SAFE_ERRORS else 'CYCLE_UNAVAILABLE'
                result.update(status='BLOCKED', error_code=code)
            atomic_health(feature / 'stock-health.json', result)
    except OSError:
        # Another writer may be updating health; never overwrite its result.
        return {**result, 'status': 'SKIPPED', 'error_code': 'LOCK_OR_HEALTH_UNAVAILABLE'}
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--root', required=True)
    parser.add_argument('--feature-root', required=True)
    parser.add_argument('--enable', action='store_true', help='Arm only after fresh local/live E2E matches')
    args = parser.parse_args()
    if args.enable:
        try:
            if any(os.environ.get(k) for k in ('ALPACA_DATA_KEY_ID', 'ALPACA_DATA_SECRET_KEY')):
                raise CycleError('CREDENTIAL_CONTEXT_PRESENT')
            feature = Path(args.feature_root)
            now = datetime.now(timezone.utc)
            universe = json.loads((feature / 'runtime/data/rotation-stock-universe-v1.json').read_text())
            preflight(universe, now)
            local = parse_stock((feature / 'public-summary.json').read_bytes(), now, universe)
            if read_live() != {'status': 'RESEARCH_ONLY', **local}:
                raise CycleError('LIVE_VERIFICATION_FAILED')
            with cycle_lock(feature / 'stock-cycle.lock'):
                atomic_health(feature / 'stock-automation.json', {
                    'enabled': True, 'universe_version': universe['version'], 'verified_utc': now.isoformat()})
            print('{"status":"ENABLED"}')
            return 0
        except Exception:
            print('{"status":"BLOCKED","error_code":"ENABLE_REQUIRES_FRESH_LIVE_MATCH"}')
            return 2
    result = run_cycle(args.root, args.feature_root)
    print(json.dumps(result))
    return 0 if result['status'] in ('UP_TO_DATE', 'SKIPPED') else 2


if __name__ == '__main__':
    raise SystemExit(main())
