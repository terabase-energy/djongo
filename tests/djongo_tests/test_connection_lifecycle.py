"""Opt-in integration tests against an isolated MongoDB replica set.

DJONGO_TEST_MONGODB_URI must name a disposable local replica set. Tests use
only the dedicated ifr561_lifecycle database and drop it on completion.
"""
from concurrent.futures import ThreadPoolExecutor
import json
import os
import subprocess
import sys
import time
from unittest import TestCase, skipUnless

import django
from django.db import DatabaseError, connections, models, transaction
from django.db.transaction import TransactionManagementError
from django.db.utils import ProgrammingError
from pymongo import MongoClient
from pymongo.errors import AutoReconnect, WaitQueueTimeoutError

from djongo import database
from djongo.models.fields import ArrayReferenceField, DjongoManager
from tests.mock_tests.lifecycle_support import RegistryIsolation, configure


URI = os.environ.get('DJONGO_TEST_MONGODB_URI')


@skipUnless(URI, 'DJONGO_TEST_MONGODB_URI is not set to a disposable replica set')
class ReplicaSetLifecycleTests(RegistryIsolation, TestCase):
    def setUp(self):
        super().setUp()
        configure()
        django.setup()
        self.connection = connections['default']
        self.original = self.connection.settings_dict.copy()
        self.connection.settings_dict.update(NAME='ifr561_lifecycle', CLIENT={
            'host': URI, 'maxPoolSize': 1, 'waitQueueTimeoutMS': 100,
            'serverSelectionTimeoutMS': 3000, 'serverMonitoringMode': 'poll',
        })
        self.original_client_options = self.connection.settings_dict['CLIENT'].copy()
        self.connection.ensure_connection()
        self.db = self.connection.connection
        self.db.create_collection('records')
        self.collection = self.db.records
        self.addCleanup(self.restore)

    def restore(self):
        self.connection.close()
        observer = MongoClient(URI)
        try:
            observer.drop_database('ifr561_lifecycle')
        finally:
            observer.close()
        self.connection.settings_dict.clear()
        self.connection.settings_dict.update(self.original)

    def write(self, value):
        self.connection.validate_no_broken_transaction()
        self.collection.insert_one({'_id': value}, session=self.connection.djongo_connection.session)

    def ids(self):
        return sorted(doc['_id'] for doc in self.collection.find())

    def test_real_nested_commit_rollback_and_reuse(self):
        with transaction.atomic():
            self.write(1)
            with transaction.atomic():
                self.write(2)
            self.write(3)
        self.assertEqual(self.ids(), [1, 2, 3])
        with self.assertRaises(ValueError):
            with transaction.atomic():
                self.write(4)
                with transaction.atomic():
                    self.write(5)
                raise ValueError()
        self.assertEqual(self.ids(), [1, 2, 3])
        for savepoint in (True, False):
            with transaction.atomic():
                self.write(6)
                try:
                    with transaction.atomic(savepoint=savepoint):
                        self.write(7)
                        raise ValueError()
                except ValueError:
                    pass
                with self.assertRaises(TransactionManagementError):
                    self.connection.cursor()
            self.assertEqual(self.ids(), [1, 2, 3])
        with transaction.atomic():
            self.write(8)
        self.assertEqual(self.ids(), [1, 2, 3, 8])

    def test_close_inside_atomic_rejects_raw_access_and_recovers_in_atomic(self):
        with transaction.atomic():
            self.write(1)
            self.connection.close()
            with self.assertRaises(ProgrammingError):
                self.connection.client_connection
        self.assertEqual(self.ids(), [])
        with transaction.atomic():
            self.connection.cursor()
            self.collection = self.connection.connection.records
            self.write(2)
        self.assertEqual(self.ids(), [2])

    def test_transactions_use_primary_with_uri_and_keyword_preferences(self):
        self.collection.insert_one({'_id': 1})
        separator = '&' if '?' in URI else '?'
        cases = [
            {'host': URI + separator + 'readPreference=primary', 'readPreference': 'secondaryPreferred'},
            {'host': URI + separator + 'readPreference=secondaryPreferred'},
            {'host': URI, 'readPreference': 'secondaryPreferred'},
        ]
        for index, options in enumerate(cases, start=2):
            with self.subTest(options=options):
                self.connection.close()
                self.connection.settings_dict['CLIENT'] = dict(self.original_client_options, **options)
                self.connection.ensure_connection()
                collection = self.connection.connection.records
                with transaction.atomic():
                    session = self.connection.djongo_connection.session
                    self.assertEqual(collection.find_one({'_id': 1}, session=session)['_id'], 1)
                    collection.insert_one({'_id': index}, session=session)
                self.assertIn(index, self.ids())

    def test_overlap_cursor_close_and_session_isolation(self):
        second = self.borrow('other', name='ifr561_lifecycle', **self.connection.settings_dict['CLIENT'])
        self.assertIs(second.client_connection, self.connection.client_connection)
        first_cursor = self.collection.find(batch_size=1)
        second_cursor = second.connection.records.find(batch_size=1)
        self.collection.insert_many([{'_id': 1}, {'_id': 2}])
        next(second_cursor)
        self.connection.close()
        list(second_cursor)
        second.connection.records.insert_one({'_id': 3})
        first_cursor.close()
        self.assertEqual(second.connection.records.count_documents({}), 3)

    def test_outer_without_savepoint_commits_inner_writes(self):
        with transaction.atomic(savepoint=False):
            with transaction.atomic():
                self.write(1)
            self.assertIsNone(self.connection.djongo_connection.session)
        self.connection.close()
        self.assertEqual(self.ids(), [1])

    def test_sessions_are_independent_when_one_wrapper_closes(self):
        second = self.borrow('other', name='ifr561_lifecycle', **self.connection.settings_dict['CLIENT'])
        self.connection._savepoint('first')
        second._savepoint('second')
        self.assertIsNot(self.connection.djongo_connection.session, second.djongo_connection.session)
        self.write(1)
        second.connection.records.insert_one({'_id': 2}, session=second.djongo_connection.session)
        self.connection.close()
        second.connection.records.insert_one({'_id': 3}, session=second.djongo_connection.session)
        second._savepoint_commit('second')
        self.assertEqual(sorted(doc['_id'] for doc in second.connection.records.find()), [2, 3])

    @skipUnless(hasattr(os, 'fork'), 'os.fork is unavailable')
    def test_parent_and_child_use_independent_real_clients(self):
        result = subprocess.run([sys.executable, '-m', 'tests.djongo_tests.fork_probe'],
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_socket_creation_does_not_grow_after_first_batch(self):
        deltas = []
        for batches in (1, 3):
            result = subprocess.run([sys.executable, '-m', 'tests.mock_tests.socket_probe', str(batches)],
                                    capture_output=True, text=True, timeout=30, check=True)
            delta = json.loads(result.stdout)['totalCreated_delta']
            deltas.append(delta)
        # maxPoolSize=4 plus one poll monitoring connection per replica-set node.
        servers = len(self.connection.client_connection.nodes)
        self.assertLessEqual(deltas[0], 4 + servers)
        self.assertEqual(deltas[0], deltas[1], deltas)

    def test_alias_reads_use_the_selected_secondary(self):
        secondary = self.borrow('secondary', name='ifr561_lifecycle',
                                **dict(self.connection.settings_dict['CLIENT'],
                                       readPreference='secondaryPreferred'))
        self.assertIs(secondary.client_connection, self.connection.client_connection)
        observer = MongoClient(URI)
        self.addCleanup(observer.close)
        topology = observer.admin.command('hello')
        if len(topology.get('hosts', []) + topology.get('passives', [])) < 2:
            self.skipTest('A secondary is required for server-selection verification')
        # A server-side hello through the database handle observes actual routing.
        result = secondary.connection.command('hello',
                         read_preference=secondary.connection.read_preference)
        self.assertTrue(result.get('secondary'), result)
        primary = self.db.command('hello', read_preference=self.db.read_preference)
        self.assertTrue(primary.get('isWritablePrimary'), primary)

    def test_pool_timeout_and_driver_recovery(self):
        client = self.connection.client_connection
        # A failpoint holds the sole application connection at a real server boundary.
        observer = MongoClient(URI)
        self.addCleanup(observer.close)
        observer.admin.command({'configureFailPoint': 'failCommand', 'mode': {'times': 1},
                                'data': {'failCommands': ['find'], 'blockConnection': True,
                                         'blockTimeMS': 800}})
        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(self.collection.find_one, {})
            # Confirm the blocked operation arrived before attempting checkout.
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                active = observer.admin.command('currentOp', **{'$all': True})['inprog']
                if any(op.get('command', {}).get('find') == 'records' for op in active):
                    break
                time.sleep(0.01)
            else:
                self.fail('Blocked find never reached the server')
            with self.assertRaises(WaitQueueTimeoutError):
                self.collection.find_one({})
            pending.result(timeout=3)
        observer.admin.command({'configureFailPoint': 'failCommand', 'mode': {'times': 1},
                                'data': {'failCommands': ['ping'], 'closeConnection': True}})
        with self.assertRaises(AutoReconnect):
            self.db.command('ping')
        self.db.command('ping')
        self.assertIs(self.connection.client_connection, client)

    def test_relation_writes_use_the_owning_session_and_reject_broken_transactions(self):
        class Member(models.Model):
            id = models.IntegerField(primary_key=True)
            class Meta:
                app_label = 'lifecycle'
                managed = False
        class Group(models.Model):
            id = models.IntegerField(primary_key=True)
            members = ArrayReferenceField(Member)
            class Meta:
                app_label = 'lifecycle'
                db_table = 'groups'
                managed = False
        group = Group(id=1)
        group.members_id = set()
        member = Member(id=7)
        self.db.groups.insert_one({'id': 1, 'members_id': []})
        with transaction.atomic():
            group.members.add(member)
        self.assertEqual(self.db.groups.find_one({'id': 1})['members_id'], [7])
        with self.assertRaises(ValueError):
            with transaction.atomic():
                group.members.clear()
                raise ValueError()
        self.assertEqual(self.db.groups.find_one({'id': 1})['members_id'], [7])
        with transaction.atomic():
            try:
                with transaction.atomic():
                    group.members.clear()
                    raise ValueError()
            except ValueError:
                pass
            with self.assertRaises(TransactionManagementError):
                group.members.add(member)
        self.assertEqual(self.db.groups.find_one({'id': 1})['members_id'], [7])

    def test_orm_query_session_and_native_manager_guard(self):
        class Record(models.Model):
            id = models.IntegerField(primary_key=True)
            value = models.IntegerField()
            objects = DjongoManager()
            class Meta:
                app_label = 'lifecycle'
                db_table = 'records'
                managed = False
        with transaction.atomic():
            Record.objects.create(id=1, value=10)
            with transaction.atomic():
                Record.objects.filter(id=1).update(value=20)
            Record.objects.create(id=2, value=30)
        self.assertEqual(list(Record.objects.order_by('id').values_list('value', flat=True)), [20, 30])
        with transaction.atomic():
            try:
                with transaction.atomic():
                    Record.objects.create(id=3, value=40)
                    raise ValueError()
            except ValueError:
                pass
            with self.assertRaises(TransactionManagementError):
                Record.objects.mongo_update_one({'id': 1}, {'$set': {'value': 99}})
        self.assertEqual(Record.objects.get(id=1).value, 20)
        # Django's bulk_create uses atomic(savepoint=False). After it exits,
        # native manager calls must remain usable despite needs_rollback.
        self.collection.create_index('id', unique=True)
        with self.assertRaises(DatabaseError):
            Record.objects.bulk_create([Record(id=1, value=50)])
        self.assertFalse(self.connection.in_atomic_block)
        self.assertTrue(self.connection.needs_rollback)
        Record.objects.mongo_update_one({'id': 1}, {'$set': {'value': 60}})
        self.assertEqual(self.collection.find_one({'id': 1})['value'], 60)
