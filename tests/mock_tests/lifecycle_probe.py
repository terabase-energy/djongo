"""Fresh interpreters isolate monkey patching and inherited synchronization."""
import atexit
import os
import sys
import threading
import traceback
from unittest import mock

from gevent import monkey

# These imports deliberately exercise both sides of gevent patching, in fresh
# interpreters. Keep them at module scope so the import order is explicit.
scenario = sys.argv[1]
if scenario == 'gevent-late':
    from djongo import database
if scenario in ('requests', 'gevent-early', 'gevent-late'):
    monkey.patch_all()

import gevent
import pymongo
from django.core.signals import request_finished, request_started
from django.db import connections, transaction
from django.db.utils import ProgrammingError

if scenario == 'atexit':
    with mock.patch.object(atexit, 'register') as register:
        from djongo import database
    register.assert_not_called()
else:
    from djongo import database
from tests.mock_tests.lifecycle_support import configure, wrapper


def main():
    if scenario == 'atexit':
        return
    if scenario in ('requests', 'gevent-early', 'gevent-late'):
        configure()
        if scenario.startswith('gevent'):
            candidates = []
            def construct(**kwargs):
                candidate = mock.MagicMock()
                candidates.append(candidate)
                gevent.sleep(0.02)
                return candidate
            with mock.patch.object(database, 'MongoClient', side_effect=construct):
                tasks = [gevent.spawn(database.connect, 'a') for _ in range(8)]
                gevent.joinall(tasks, timeout=5, raise_error=True)
                assert all(task.ready() for task in tasks)
                assert all(task.value is tasks[0].value for task in tasks)
                assert sum(c.close.call_count for c in candidates) == 7
            database.close_clients()
            return
        for age in (0, None):
            for task_cleanup in (False, True):
                wrappers = []
                def request():
                    request_started.send(sender=main)
                    connection = connections['default']
                    wrappers.append(connection)
                    connection.settings_dict['CONN_MAX_AGE'] = age
                    connection.ensure_connection()
                    gevent.sleep(0)
                    if task_cleanup:
                        connection.close()
                    else:
                        request_finished.send(sender=main)
                with mock.patch.object(database, 'MongoClient') as constructor:
                    for _ in range(3):
                        tasks = [gevent.spawn(request) for _ in range(4)]
                        gevent.joinall(tasks, timeout=5, raise_error=True)
                        assert all(task.ready() for task in tasks)
                        gevent.sleep(0.01)
                    assert len({id(w) for w in wrappers}) == 12
                    assert constructor.call_count == 1, constructor.call_count
                    constructor.return_value.close.assert_not_called()
                    database.close_clients()
                    constructor.return_value.close.assert_called_once()
        return
    if scenario == 'fork':
        if not hasattr(os, 'fork'):
            print('SKIP: fork unavailable')
            return
        for connected in (False, True):
            for raw in (False, True):
                with mock.patch.object(database, 'MongoClient', side_effect=lambda **kwargs: mock.MagicMock()) as constructor:
                    connection = wrapper()
                    if connected:
                        connection.ensure_connection()
                        connection._savepoint('parent')
                    inherited_session = (connection.djongo_connection.session
                                         if connected else None)
                    inherited = connection._client_connection
                    held = threading.Event()
                    release = threading.Event()
                    def hold():
                        with database._lock:
                            held.set()
                            release.wait(10)
                    thread = threading.Thread(target=hold)
                    thread.start()
                    assert held.wait(5)
                    pid = os.fork()
                    if pid == 0:
                        try:
                            if raw:
                                assert connection.client_connection is not inherited
                            else:
                                connection.cursor()
                            assert connection.client_connection is not inherited
                            assert len(database.clients) == 1
                            if inherited is not None:
                                inherited.close.assert_not_called()
                                inherited_session.end_session.assert_not_called()
                            os._exit(0)
                        except BaseException:
                            traceback.print_exc()
                            os._exit(1)
                    release.set()
                    thread.join(5)
                    _, status = os.waitpid(pid, 0)
                    assert os.waitstatus_to_exitcode(status) == 0
                    if connected:
                        assert connection.client_connection is inherited
                        connection.cursor()
                    connection.close()
                    database.close_clients()
        return
    if scenario == 'fork-atomic':
        if not hasattr(os, 'fork'):
            print('SKIP: fork unavailable')
            return
        configure()
        for raw in (False, True, None):
            with mock.patch.object(database, 'MongoClient', side_effect=lambda **kwargs: mock.MagicMock()) as constructor:
                connection = connections['default']
                with transaction.atomic():
                    with transaction.atomic():
                        inherited = connection.client_connection
                        owned = connection.transaction
                        pid = os.fork()
                        if pid == 0:
                            try:
                                for _ in range(0 if raw is None else 2):
                                    try:
                                        if raw:
                                            connection.client_connection
                                        else:
                                            connection.cursor()
                                    except ProgrammingError:
                                        pass
                                    else:
                                        raise AssertionError('Child reused an inherited atomic block')
                                if raw is not None:
                                    assert len(connection.atomic_blocks) == 2
                                    assert connection.in_atomic_block
                                    assert connection.closed_in_transaction
                                    assert connection.needs_rollback
                                constructor.assert_called_once()
                                inherited.close.assert_not_called()
                                owned.session.end_session.assert_not_called()
                            except BaseException:
                                traceback.print_exc()
                                os._exit(1)
                    if pid == 0 and raw is not None:
                        try:
                            connection.cursor()
                        except ProgrammingError:
                            pass
                        else:
                            os._exit(1)
                if pid == 0:
                    try:
                        owned.session.end_session.assert_not_called()
                        with transaction.atomic():
                            connection.cursor()
                            assert connection.transaction is not None
                        assert not connection.in_atomic_block
                        assert not connection.closed_in_transaction
                        assert connection.djongo_connection.session is None
                        assert constructor.call_count == 2
                        assert connection.client_connection is not inherited
                        owned.session.end_session.assert_not_called()
                        with transaction.atomic():
                            assert connection.transaction is not None
                        os._exit(0)
                    except BaseException:
                        traceback.print_exc()
                        os._exit(1)
                _, status = os.waitpid(pid, 0)
                assert os.waitstatus_to_exitcode(status) == 0
                assert connection.client_connection is inherited
                owned.session.end_session.assert_called_once()
                connection.close()
                database.close_clients()
        return
    raise ValueError(scenario)


if __name__ == '__main__':
    main()
