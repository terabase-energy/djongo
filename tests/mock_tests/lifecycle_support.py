from django.conf import settings
from django.db import connections

from djongo import database
from djongo.base import DatabaseWrapper


def configure():
    if not settings.configured:
        settings.configure(DATABASES={'default': {'ENGINE': 'djongo', 'NAME': 'lifecycle'}},
                           SECRET_KEY='lifecycle-tests', USE_TZ=True)


def wrapper(alias='default', name='lifecycle', **options):
    configure()
    config = connections['default'].settings_dict.copy()
    config.update(NAME=name, CLIENT=options, CONN_MAX_AGE=None)
    return DatabaseWrapper(config, alias)


class RegistryIsolation:
    def setUp(self):
        super().setUp()
        self.wrappers = []
        if settings.configured:
            connections.close_all()
        database.close_clients()
        self.addCleanup(self._cleanup_registry)

    def borrow(self, *args, **kwargs):
        connection = wrapper(*args, **kwargs)
        self.wrappers.append(connection)
        connection.ensure_connection()
        return connection

    def _cleanup_registry(self):
        try:
            for connection in self.wrappers:
                connection.close()
            if settings.configured:
                connections.close_all()
        finally:
            database.close_clients()
