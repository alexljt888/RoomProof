"""Run unittest suites without external networking; optional disposable local PG.

This is a test guard, not a sandbox for untrusted code. Python audit hooks cover
real socket operations even when tests replace mocks. libpq connects in native
code, so psycopg's connection entry points are separately restricted below.
"""
import argparse
import os
from pathlib import Path
import sys
import unittest
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]


def database_target(url):
    if not url:
        return None
    try:
        parsed = urlsplit(url)
        if (parsed.scheme != 'postgresql+psycopg'
                or parsed.hostname != '127.0.0.1' or not parsed.port
                or parsed.query or parsed.fragment or parsed.path.count('/') != 1
                or not parsed.path[1:]):
            raise ValueError()
        return ('127.0.0.1', parsed.port, parsed.path[1:])
    except ValueError:
        raise ValueError('Test DB URL must name an explicit loopback TCP port and disposable database, without query parameters') from None


def install_network_guard(target):
    def allowed(address):
        return (target is not None and isinstance(address, tuple)
                and address[:2] == target[:2])

    def audit(event, args):
        if event == 'socket.getaddrinfo':
            if not allowed((args[0], args[1])):
                raise RuntimeError('Offline tests forbid DNS/network access')
        elif event in ('socket.gethostbyname', 'socket.gethostbyaddr', 'socket.getnameinfo'):
            raise RuntimeError('Offline tests forbid DNS/network access')
        elif event in ('socket.connect', 'socket.sendto', 'socket.sendmsg'):
            if not allowed(args[-1]):
                raise RuntimeError('Offline tests forbid socket access outside the test database')
        elif event in ('subprocess.Popen', 'os.system', 'os.posix_spawn', 'os.exec'):
            # Existing ML provenance reads only the local commit, never a remote.
            if (event == 'subprocess.Popen' and args[0] == 'git'
                    and args[1] == ['git', 'rev-parse', 'HEAD']):
                return
            raise RuntimeError('Offline tests forbid child processes that could bypass network guards')
    sys.addaudithook(audit)


def guard_postgresql(target):
    import psycopg
    from psycopg.conninfo import conninfo_to_dict

    original = psycopg.Connection.connect

    def connect(conninfo='', **kwargs):
        # SQLAlchemy adds only search_path options for each isolated test schema.
        connection_keys = ('host', 'hostaddr', 'port', 'dbname', 'service')
        params = conninfo_to_dict(conninfo, **{
            key: value for key, value in kwargs.items() if key in connection_keys
        })
        if (target is None or params.get('host') != target[0]
                or str(params.get('port')) != str(target[1])
                or params.get('dbname') != target[2]
                or params.get('hostaddr') not in (None, '', target[0])
                or params.get('service')):
            raise RuntimeError('Offline tests forbid non-test PostgreSQL connections')
        return original(conninfo, **kwargs)

    psycopg.connect = connect
    psycopg.Connection.connect = staticmethod(connect)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('suite', choices=('backend', 'ml'))
    args = parser.parse_args()
    url = os.environ.get('ROOMPROOF_TEST_DATABASE_URL', '')
    if args.suite == 'ml' and url:
        parser.error('ML tests must not receive a database URL')
    try:
        target = database_target(url)
    except ValueError as exc:
        parser.error(str(exc))
    # Do not inherit application/provider secrets, profiles, proxies or PG options.
    keep = {k: os.environ[k] for k in ('PATH', 'SYSTEMROOT', 'TMPDIR', 'TMP', 'TEMP') if k in os.environ}
    os.environ.clear()
    os.environ.update(keep, AWS_EC2_METADATA_DISABLED='true',
                      AWS_CONFIG_FILE=os.devnull, AWS_SHARED_CREDENTIALS_FILE=os.devnull)
    if url:
        os.environ['ROOMPROOF_TEST_DATABASE_URL'] = url
    install_network_guard(target)
    if args.suite == 'backend':
        guard_postgresql(target)
    os.chdir(ROOT)
    sys.path[:0] = [str(ROOT), str(ROOT / args.suite / 'tests')]
    suite = unittest.defaultTestLoader.discover(str(ROOT / args.suite / 'tests'))
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    if target and result.skipped:
        print('ERROR: PostgreSQL-enabled run must not skip tests', file=sys.stderr)
        return 1
    return 0 if result.testsRun and result.wasSuccessful() else 1


if __name__ == '__main__':
    sys.exit(main())
