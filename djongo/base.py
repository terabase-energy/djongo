"""
MongoDB database backend for Django
"""

# THIS FILE WAS CHANGED ON - 05 Sep 2022

import os
from logging import getLogger
from logging.config import dictConfig

from django.core.exceptions import ImproperlyConfigured
from django.db.backends.base.base import BaseDatabaseWrapper
from django.db.backends.base.client import BaseDatabaseClient
from django.db.utils import DatabaseError as DjangoDatabaseError, ProgrammingError
from pymongo.common import (
    validate_max_staleness,
    validate_read_preference_mode,
    validate_read_preference_tags,
)
from pymongo.errors import ConfigurationError
from pymongo.read_preferences import make_read_preference, read_pref_mode_from_name
from pymongo.uri_parser import split_options

from . import database as Database
from .creation import DatabaseCreation
from .cursor import Cursor
from .features import DatabaseFeatures
from .introspection import DatabaseIntrospection
from .operations import DatabaseOperations
from .schema import DatabaseSchemaEditor
from .transaction import Transaction

logger = getLogger(__name__)


class CachedCollections(set):

    def __init__(self, database):
        self.db = database
        super().__init__()

    def __contains__(self, item):
        ans = super().__contains__(item)
        if ans:
            return ans
        self.update(self.db.list_collection_names())
        return super().__contains__(item)


class DjongoClient:

    def __init__(self, database, enforce_schema=True, session=None):
        self.enforce_schema = enforce_schema
        self.cached_collections = CachedCollections(database)
        self.session = session


class DatabaseWrapper(BaseDatabaseWrapper):
    """
    DatabaseWrapper for MongoDB using SQL replacements.
    """

    # This dictionary will map Django model field types to appropriate data
    # types to be used in the database.
    data_types = {
        'AutoField': 'int',
        'BigAutoField': 'long',
        'BinaryField': 'binData',
        'BooleanField': 'bool',
        'CharField': 'string',
        'CommaSeparatedIntegerField': 'string',
        'DateField': 'date',
        'DateTimeField': 'date',
        'DecimalField': 'decimal',
        'DurationField': 'long',
        'FileField': 'string',
        'FilePathField': 'string',
        'FloatField': 'double',
        'IntegerField': 'int',
        'BigIntegerField': 'long',
        'IPAddressField': 'string',
        'GenericIPAddressField': 'string',
        'NullBooleanField': 'bool',
        'OneToOneField': 'int',
        'PositiveIntegerField': 'long',
        'PositiveSmallIntegerField': 'int',
        'SlugField': 'string',
        'SmallIntegerField': 'int',
        'TextField': 'string',
        'TimeField': 'date',
        'UUIDField': 'string',
        'GenericObjectIdField': 'objectId',
        'ObjectIdField': 'objectId',
        'EmbeddedField': 'object',
        'ArrayField': 'array'
    }

    data_types_suffix = {
        'AutoField': 'AUTOINCREMENT',
        'BigAutoField': 'AUTOINCREMENT',
        'ObjectIdField': 'AUTOINCREMENT'
    }

    operators = {
        'exact': '= %s',
        'iexact': 'iLIKE %s',
        'contains': 'LIKE %s',
        'icontains': 'iLIKE %s',
        'regex': 'REGEXP BINARY %s',
        'iregex': 'REGEXP %s',
        'gt': '> %s',
        'gte': '>= %s',
        'lt': '< %s',
        'lte': '<= %s',
        'startswith': 'LIKE %s',
        'endswith': 'LIKE %s',
        'istartswith': 'iLIKE %s',
        'iendswith': 'iLIKE %s',
    }

    vendor = 'djongo'
    SchemaEditorClass = DatabaseSchemaEditor
    Database = Database

    client_class = BaseDatabaseClient
    creation_class = DatabaseCreation
    features_class = DatabaseFeatures
    introspection_class = DatabaseIntrospection
    ops_class = DatabaseOperations

    def __init__(self, *args, **kwargs):
        self.client_connection = None
        self.djongo_connection = None
        self.transaction = None
        self._client_pid = os.getpid()
        super().__init__(*args, **kwargs)

    def is_usable(self):
        if self.connection is not None:
            return True
        return False

    def get_connection_params(self):
        """
        Default method to acquire database connection parameters.

        Sets connection parameters to match settings.py, and sets
        default values to blank fields.
        """
        valid_settings = {
            'NAME': 'name',
            'ENFORCE_SCHEMA': 'enforce_schema',
        }
        connection_params = {
            'name': 'djongo_test',
            'enforce_schema': False
        }
        for setting_name, kwarg in valid_settings.items():
            try:
                setting = self.settings_dict[setting_name]
            except KeyError:
                continue

            if setting or setting is False:
                connection_params[kwarg] = setting
        try:
            connection_params.update(self.settings_dict['CLIENT'])
        except KeyError:
            pass

        return connection_params

    def get_new_connection(self, connection_params):
        """
        Receives a dictionary connection_params to setup
        a connection to the database.

        Dictionary correct setup is made through the
        get_connection_params method.
        """

        preference_keys = {key.lower(): key for key in (
            'readPreference', 'readPreferenceTags', 'maxStalenessSeconds'
        )}
        connection_params = {
            preference_keys.get(key.lower(), key): value
            for key, value in connection_params.items()
        }
        name = connection_params.pop('name')
        es = connection_params.pop('enforce_schema')
        preference = None
        # URI and keyword options must be merged by PyMongo, including keyword
        # precedence. URI preferences remain part of the shared client identity.
        host = connection_params.get('host', '')
        hosts = [host] if isinstance(host, str) else (host or [])
        uri_queries = (
            uri.partition('?')[2] for uri in hosts
            if isinstance(uri, str) and uri.startswith(('mongodb://', 'mongodb+srv://'))
        )
        uri_preference = any(
            key.lower() in preference_keys
            for query in uri_queries if query
            for key in split_options(query, validate=False)
        )
        if not uri_preference:
            mode = connection_params.pop('readPreference', None)
            tags = connection_params.pop('readPreferenceTags', None)
            staleness = connection_params.pop('maxStalenessSeconds', -1)
            if mode is not None or tags is not None or staleness != -1:
                mode = 'primary' if mode is None else mode
                try:
                    parsed_mode = read_pref_mode_from_name(validate_read_preference_mode('readPreference', mode))
                except (ValueError, TypeError, ConfigurationError):
                    raise ImproperlyConfigured(
                        "Invalid CLIENT option readPreference (value %r) for database alias %r" % (mode, self.alias)
                    ) from None
                try:
                    if tags is not None:
                        tags = validate_read_preference_tags('readPreferenceTags', tags)
                except (ValueError, TypeError, ConfigurationError):
                    raise ImproperlyConfigured(
                        "Invalid CLIENT option readPreferenceTags for database alias %r" % self.alias
                    ) from None
                try:
                    staleness = validate_max_staleness('maxStalenessSeconds', staleness)
                except (ValueError, TypeError, ConfigurationError):
                    raise ImproperlyConfigured(
                        "Invalid CLIENT option maxStalenessSeconds for database alias %r" % self.alias
                    ) from None
                try:
                    preference = make_read_preference(parsed_mode, tags, staleness)
                except (ValueError, TypeError, ConfigurationError) as exc:
                    raise ImproperlyConfigured(
                        "Invalid CLIENT read-preference combination for database alias %r: %s" % (self.alias, exc)
                    ) from None
        if self.djongo_connection is not None:
            self._close()
        self.client_connection = Database.connect(db=name, alias=self.alias, **connection_params)
        self._client_pid = os.getpid()
        options = {} if preference is None else {'read_preference': preference}
        database = self.client_connection.get_database(name, **options)
        self.djongo_connection = DjongoClient(database, es)
        return database

    @property
    def client_connection(self):
        inherited = self._reset_after_fork()
        if self._client_connection is None and self.closed_in_transaction and self.in_atomic_block:
            raise ProgrammingError('The connection was closed inside an atomic block.')
        if inherited or self.closed_in_transaction:
            self.ensure_connection()
        return self._client_connection

    @client_connection.setter
    def client_connection(self, value):
        self._client_connection = value

    def _reset_after_fork(self):
        if getattr(self, '_client_pid', os.getpid()) != os.getpid():
            # Inherited sessions/handles must never be closed or used in a child.
            self._client_pid = os.getpid()
            self._client_connection = None
            self.connection = None
            self.djongo_connection = None
            self.transaction = None
            self.run_on_commit = []
            if self._in_atomic_block:
                self.needs_rollback = True
                self.closed_in_transaction = True
            return True
        return False

    @property
    def in_atomic_block(self):
        # Django reads this before entering/exiting Atomic, not just on queries.
        self._reset_after_fork()
        return self._in_atomic_block and not (
            self.closed_in_transaction and not self.atomic_blocks and not self.savepoint_ids
        )

    @in_atomic_block.setter
    def in_atomic_block(self, value):
        self._in_atomic_block = value

    def ensure_connection(self):
        self._reset_after_fork()
        return super().ensure_connection()

    def _set_autocommit(self, autocommit):
        """
        Default method must be overridden, eventhough not used.

        TODO: For future reference, setting two phase commits and rollbacks
        might require populating this method.
        """
        self.autocommit = False

    def set_autocommit(
        self, autocommit, force_begin_transaction_with_broken_autocommit=False
    ):
        result = super().set_autocommit(autocommit, force_begin_transaction_with_broken_autocommit=False)
        self.autocommit = False
        return result

    def init_connection_state(self):
        try:
            dictConfig(self.settings_dict['LOGGING'])
        except KeyError:
            pass

    def create_cursor(self, name=None):
        """
        Returns an active connection cursor to the database.
        """
        if self.in_atomic_block:
            self.validate_no_broken_transaction()
        return Cursor(self.client_connection, self.connection, self.djongo_connection)

    def _finish_transaction(self, exc_type=None):
        transaction = self.transaction
        self.transaction = None
        try:
            if transaction is not None:
                error = exc_type() if exc_type is not None else None
                transaction.__exit__(exc_type, error, None)
        finally:
            if self.djongo_connection is not None:
                self.djongo_connection.session = None

    def _close(self):
        self._reset_after_fork()
        try:
            self._finish_transaction(DjangoDatabaseError)
        finally:
            self.client_connection = None
            self.djongo_connection = None

    def _rollback(self):
        self._finish_transaction(DjangoDatabaseError)

    def _commit(self):
        self._finish_transaction()

    def _savepoint(self, sid):
        if self.transaction is None:
            self.transaction = Transaction(self.client_connection)
            self.djongo_connection.session = self.transaction.session

    def _savepoint_commit(self, sid):
        if not any(self.savepoint_ids):
            self._finish_transaction()

    def _savepoint_rollback(self, sid):
        self._finish_transaction(DjangoDatabaseError)
        if any(self.savepoint_ids):
            raise DjangoDatabaseError('MongoDB does not support partial rollback')
