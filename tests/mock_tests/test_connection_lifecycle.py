from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta, timezone, tzinfo
import subprocess
import sys
import threading
from unittest import TestCase, mock

from bson.tz_util import FixedOffset
from django.core.exceptions import ImproperlyConfigured
from django.db import connections, transaction
from django.db.transaction import TransactionManagementError
from django.db.utils import ProgrammingError
from pymongo import ReadPreference

from djongo import database
from djongo.transaction import Transaction
from tests.mock_tests.lifecycle_support import RegistryIsolation, configure


class LifecycleTests(RegistryIsolation, TestCase):
    @mock.patch('djongo.database.MongoClient')
    def test_idle_close_reconnect_and_wrapper_isolation(self, factory):
        first = self.borrow()
        second = self.borrow('other', enforce_schema=True)
        client = first.client_connection
        self.assertIs(second.client_connection, client)
        self.assertIsNot(first.djongo_connection, second.djongo_connection)
        self.assertIsNot(first.djongo_connection.cached_collections,
                         second.djongo_connection.cached_collections)
        first.close()
        self.assertIsNone(first.djongo_connection)
        second.cursor()
        second.close()
        first.ensure_connection()
        self.assertIs(first.client_connection, client)
        self.assertIsNone(first.djongo_connection.session)
        factory.assert_called_once()
        client.close.assert_not_called()
        first.close()
        database.close_clients()
        database.close_clients()
        client.close.assert_called_once()

    def test_read_preferences_database_selection_and_copy(self):
        first = self.borrow(readPreference='primary')
        second = self.borrow('replica', name='events', readPreference='secondaryPreferred',
                             readPreferenceTags='region:west', maxStalenessSeconds='120')
        self.assertIs(first.client_connection, second.client_connection)
        self.assertEqual(first.connection.name, 'lifecycle')
        self.assertEqual(second.connection.name, 'events')
        self.assertEqual(first.connection.read_preference, ReadPreference.PRIMARY)
        self.assertEqual(second.connection.read_preference.mode, 3)
        self.assertEqual(second.connection.read_preference.tag_sets, [{'region': 'west'}])
        self.assertEqual(second.connection.read_preference.max_staleness, 120)
        self.assertIs(second.djongo_connection.cached_collections.db, second.connection)
        self.assertEqual(second.cursor().db_conn.read_preference, second.connection.read_preference)
        self.assertEqual(second.client_connection['events'].read_preference, ReadPreference.PRIMARY)

    def test_read_preference_string_options_match_pymongo(self):
        for tags in ('dc:ny,rack:1', ['dc:ny', '']):
            with self.subTest(tags=tags):
                connection = self.borrow(readPreference='secondaryPreferred',
                                         readPreferenceTags=tags, maxStalenessSeconds='120')
                client = database.MongoClient(connect=False, readPreference='secondaryPreferred',
                                              readPreferenceTags=tags, maxStalenessSeconds='120')
                self.addCleanup(client.close)
                self.assertEqual(connection.connection.read_preference, client.read_preference)

    @mock.patch('djongo.database.MongoClient')
    def test_invalid_read_preferences_identify_option_and_alias(self, factory):
        for option, value in [('readPreference', 'invalid'),
                              ('readPreference', ('secondary', 'nearest')),
                              ('readPreferenceTags', [{'dc': 'ny'}]),
                              ('maxStalenessSeconds', 'invalid')]:
            with self.subTest(option=option):
                options = {'readPreference': 'secondaryPreferred', option: value}
                with self.assertRaisesRegex(ImproperlyConfigured, option + ".*'replica'") as raised:
                    self.borrow('replica', **options)
                if option == 'readPreference':
                    self.assertIn(repr(value), str(raised.exception))
        factory.assert_not_called()

    def test_split_uri_read_preferences_match_pymongo(self):
        cases = [
            {'host': 'mongodb://localhost/?appName=lifecycle;readPreference=secondary', 'maxStalenessSeconds': 120},
            {'readpreference': 'secondary', 'readPreferenceTags': 'dc:ny'},
            {'readPreference': 'secondary', 'readpreferencetags': 'dc:ny'},
            {'host': 'mongodb://localhost/?readPreference=secondary', 'readPreferenceTags': 'dc:ny'},
            {'host': 'mongodb://localhost/?readPreference=secondary', 'maxStalenessSeconds': 120},
            {'host': 'mongodb://localhost/?readPreferenceTags=dc:ny', 'readPreference': 'secondary'},
            {'host': ['mongodb://localhost/?readPreference=secondary'], 'maxStalenessSeconds': '120'},
            {'host': 'mongodb://localhost/?readPreference=secondary', 'readPreference': 'nearest'},
        ]
        for options in cases:
            with self.subTest(options=options):
                connection = self.borrow(**options)
                client = database.MongoClient(connect=False, **options)
                self.addCleanup(client.close)
                self.assertEqual(connection.connection.read_preference, client.read_preference)

    def test_invalid_read_preference_combination_keeps_reason(self):
        with self.assertRaisesRegex(ImproperlyConfigured, "alias 'replica': Read preference primary cannot be combined with tags"):
            self.borrow('replica', readPreference='primary', readPreferenceTags='dc:ny')

    @mock.patch('djongo.database.MongoClient')
    def test_unsupported_wrapper_option_identifies_alias(self, factory):
        with self.assertRaisesRegex(ImproperlyConfigured, "event_listeners.*alias 'replica'"):
            self.borrow('replica', event_listeners=[object()])
        factory.assert_not_called()

    def test_uri_read_preference_remains_part_of_identity(self):
        primary = self.borrow(host='mongodb://localhost/?readPreference=primary')
        replica = self.borrow('replica', host='mongodb://localhost/?readPreference=secondaryPreferred')
        self.assertIsNot(primary.client_connection, replica.client_connection)
        self.assertEqual(replica.connection.read_preference.mode, 3)

    @mock.patch('djongo.database.MongoClient')
    def test_effective_identity_and_sensitive_errors(self, factory):
        original = database.connect('a', host='one', username='user', password='secret',
                                    authMechanismProperties={'a': 1, 'b': [2, 3]})
        same = database.connect('b', password='secret', username='user', host='one',
                                authMechanismProperties={'b': [2, 3], 'a': 1})
        self.assertIs(original, same)
        for option, value in [('host', 'two'), ('password', 'different'),
                              ('authSource', 'admin'), ('tls', True),
                              ('tz_aware', True), ('maxPoolSize', 4)]:
            with self.subTest(option=option):
                before = factory.call_count
                options = {'host': 'one', 'username': 'user', 'password': 'secret',
                           'authMechanismProperties': {'a': 1, 'b': [2, 3]}}
                options[option] = value
                database.connect('a', **options)
                self.assertEqual(factory.call_count, before + 1)
        for value in (1, 1.0, True, [1, 2], [2, 1], (1, 2)):
            database.connect('a', maxPoolSize=value)
        self.assertNotEqual(database._freeze(1), database._freeze(True))
        before = factory.call_count
        with self.assertRaisesRegex(ImproperlyConfigured, "^Unsupported CLIENT option: event_listeners for database alias None$"):
            database.connect('a', event_listeners=[object()])
        self.assertEqual(factory.call_count, before)

    def test_timezone_copies_are_stable_and_distinct(self):
        zones = [timezone.utc, timezone(timedelta(hours=2), 'east'),
                 timezone(timedelta(hours=2), 'other'), FixedOffset(0, 'UTC'),
                 FixedOffset(120, 'east'), FixedOffset(180, 'east')]
        clients = []
        for zone in zones:
            connection = self.borrow(tz_aware=True, tzinfo=zone)
            clients.append(connection.client_connection)
            for _ in range(3):
                copied = connection.copy()
                self.wrappers.append(copied)
                copied.ensure_connection()
                self.assertIs(copied.client_connection, connection.client_connection)
        self.assertEqual(len({id(client) for client in clients}), len(zones))

    @mock.patch('djongo.database.MongoClient')
    def test_custom_timezone_rejected_before_construction(self, factory):
        class Custom(tzinfo):
            __hash__ = None
        for value in (Custom(), object()):
            with self.assertRaisesRegex(ImproperlyConfigured, "^Unsupported CLIENT option: tzinfo for database alias None$"):
                database.connect('a', tzinfo=value)
        factory.assert_not_called()

    def test_constructor_failure_can_retry(self):
        with mock.patch('djongo.database.MongoClient', side_effect=[RuntimeError(), mock.Mock()]):
            with self.assertRaises(RuntimeError):
                database.connect('a')
            self.assertEqual(database.clients, {})
            self.assertIsNotNone(database.connect('a'))

    def test_thread_race_closes_losers(self):
        barrier = threading.Barrier(8)
        candidates = []
        def construct(**kwargs):
            candidate = mock.Mock()
            candidates.append(candidate)
            barrier.wait(timeout=5)
            return candidate
        with mock.patch('djongo.database.MongoClient', side_effect=construct):
            with ThreadPoolExecutor(max_workers=8) as pool:
                results = list(pool.map(lambda _: database.connect('a'), range(8)))
        self.assertTrue(all(client is results[0] for client in results))
        self.assertEqual(sum(client.close.call_count for client in candidates), 7)
        self.assertEqual(len(database.clients), 1)

    def test_shutdown_attempts_all_closes_and_can_reconnect(self):
        clients = [mock.Mock(), mock.Mock()]
        clients[0].close.side_effect = RuntimeError('close failed')
        clients[1].close.side_effect = RuntimeError('another close failed')
        with mock.patch('djongo.database.MongoClient', side_effect=clients):
            database.connect('a', host='a')
            database.connect('a', host='b')
        with self.assertLogs('djongo.database', level='ERROR') as logs:
            with self.assertRaisesRegex(RuntimeError, '^close failed$'):
                database.close_clients()
        self.assertEqual(len(logs.records), 2)
        for client in clients:
            client.close.assert_called_once()
        self.assertEqual(database.clients, {})
        database.close_clients()

    @mock.patch('djongo.database.MongoClient')
    def test_clone_detaches_without_closing_pool(self, factory):
        source = self.borrow()
        other = self.borrow('other')
        with mock.patch('djongo.creation.subprocess.run') as run, mock.patch('djongo.creation.shutil.rmtree'), mock.patch.object(source.creation, '_destroy_test_db'):
            source.creation._clone_test_db('copy', 0)
        self.assertEqual(run.call_count, 2)
        self.assertIsNone(source.connection)
        other.cursor()
        factory.return_value.close.assert_not_called()

    def test_subprocess_probes(self):
        for scenario in ('requests', 'gevent-early', 'gevent-late', 'fork', 'fork-atomic', 'atexit'):
            with self.subTest(scenario=scenario):
                result = subprocess.run([sys.executable, '-m', 'tests.mock_tests.lifecycle_probe', scenario],
                                        capture_output=True, text=True, timeout=30)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


class TransactionTests(RegistryIsolation, TestCase):
    def setUp(self):
        super().setUp()
        configure()
        self.factory = mock.patch('djongo.database.MongoClient').start()
        self.addCleanup(mock.patch.stopall)
        self.connection = connections['default']
        self.connection.ensure_connection()

    def test_nested_atomic_keeps_one_session_and_next_transaction_works(self):
        with transaction.atomic():
            session = self.connection.djongo_connection.session
            with transaction.atomic():
                self.assertIs(self.connection.djongo_connection.session, session)
            self.assertIs(self.connection.djongo_connection.session, session)
            session.end_session.assert_not_called()
        session.end_session.assert_called_once()
        self.assertIsNone(self.connection.transaction)
        self.factory.return_value.start_session.assert_called_once()
        with self.assertRaises(ValueError):
            with transaction.atomic():
                raise ValueError()
        with transaction.atomic():
            self.assertIsNotNone(self.connection.transaction)
        self.assertIsNone(self.connection.djongo_connection.session)

    def test_inner_failure_marks_outer_broken(self):
        for savepoint in (True, False):
            with self.subTest(savepoint=savepoint):
                with transaction.atomic():
                    try:
                        with transaction.atomic(savepoint=savepoint):
                            raise ValueError()
                    except ValueError:
                        pass
                    with self.assertRaises(TransactionManagementError):
                        self.connection.cursor()
                self.assertIsNone(self.connection.transaction)

    def test_outer_without_savepoint_finishes_inner_transaction(self):
        for fail in (False, True):
            with self.subTest(fail=fail):
                with transaction.atomic(savepoint=False):
                    try:
                        with transaction.atomic():
                            owned = self.connection.transaction
                            if fail:
                                raise ValueError()
                    except ValueError:
                        pass
                    self.assertIsNone(self.connection.transaction)
                    self.assertIsNone(self.connection.djongo_connection.session)
                    self.assertFalse(self.connection.needs_rollback)
                self.assertEqual(owned.transaction.__exit__.call_args.args[0] is not None, fail)
                self.assertEqual(owned.transaction.__exit__.call_args.args[1] is not None, fail)

    def test_close_cleans_session_even_when_abort_fails(self):
        owned = Transaction(self.connection.client_connection)
        self.connection.transaction = owned
        self.connection.djongo_connection.session = owned.session
        owned.transaction.__exit__.side_effect = RuntimeError('abort failed')
        with self.assertRaisesRegex(RuntimeError, 'abort failed'):
            self.connection.close()
        owned.session.end_session.assert_called_once()
        owned.__exit__(None, None, None)
        self.assertIsNone(self.connection.transaction)
        self.assertIsNone(self.connection.djongo_connection)

    def test_closed_atomic_rejects_raw_client_and_next_atomic_recovers(self):
        with transaction.atomic():
            owned = self.connection.transaction
            self.connection.close()
            for _ in range(2):
                with self.assertRaises(ProgrammingError):
                    self.connection.client_connection
            self.assertTrue(self.connection.in_atomic_block)
            self.assertTrue(self.connection.needs_rollback)
        owned.session.end_session.assert_called_once()
        for _ in range(2):
            with transaction.atomic():
                self.connection.cursor()
                self.assertIsNotNone(self.connection.djongo_connection.session)

    def test_commit_failure_ends_session_once_and_next_atomic_can_start(self):
        with self.assertRaisesRegex(RuntimeError, 'commit failed'):
            with transaction.atomic():
                owned = self.connection.transaction
                owned.transaction.__exit__.side_effect = RuntimeError('commit failed')
        owned.session.end_session.assert_called_once()
        owned.__exit__(None, None, None)
        self.assertIsNone(self.connection.transaction)
        self.assertIsNone(self.connection.djongo_connection.session)
        self.factory.return_value.start_session.return_value.start_transaction.return_value.__exit__.side_effect = None
        with transaction.atomic():
            self.assertIsNotNone(self.connection.transaction)

    def test_transaction_start_failure_ends_session(self):
        client = mock.Mock()
        client.start_session.return_value.start_transaction.side_effect = RuntimeError('start failed')
        with self.assertRaises(RuntimeError):
            Transaction(client)
        client.start_session.return_value.end_session.assert_called_once()
