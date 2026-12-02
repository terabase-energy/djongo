"""Run identically against the baseline and implementation checkout."""
import json
import os
import sys

from gevent import monkey

monkey.patch_all()

import gevent
from django.conf import settings
from django.core.signals import request_finished, request_started
from django.db import connections
from pymongo import MongoClient

from djongo import database


URI = os.environ['DJONGO_TEST_MONGODB_URI']
settings.configure(DATABASES={'default': {
    'ENGINE': 'djongo', 'NAME': 'ifr561_sockets', 'CONN_MAX_AGE': 0,
    'CLIENT': {'host': URI, 'maxPoolSize': 4, 'serverMonitoringMode': 'poll',
               'serverSelectionTimeoutMS': 3000},
}}, SECRET_KEY='socket-probe', USE_TZ=True)


def request():
    request_started.send(sender=request)
    connections['default'].ensure_connection()
    connections['default'].connection.command('ping')
    gevent.sleep(0)
    request_finished.send(sender=request)


def main():
    observer = MongoClient(URI, serverMonitoringMode='poll')
    observer.admin.command('ping')
    before = observer.admin.command('serverStatus')['connections']['totalCreated']
    batches = int(sys.argv[1])
    for _ in range(batches):
        jobs = [gevent.spawn(request) for _ in range(4)]
        gevent.joinall(jobs, timeout=15, raise_error=True)
        assert all(job.ready() for job in jobs)
        gevent.sleep(0.05)
    after = observer.admin.command('serverStatus')['connections']['totalCreated']
    print(json.dumps({'batches': batches, 'requests': batches * 4,
                      'totalCreated_delta': after - before}))
    connections.close_all()
    if hasattr(database, 'close_clients'):
        database.close_clients()
    observer.close()


if __name__ == '__main__':
    main()
