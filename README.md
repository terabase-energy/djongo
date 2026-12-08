<h1>djongo</h1>

[![Build Status](https://travis-ci.com/nesdis/djongo.svg?branch=master)](https://travis-ci.com/nesdis/djongo)
[![License: AGPL v3](https://img.shields.io/badge/License-AGPL%20v3-blue.svg)](https://www.gnu.org/licenses/agpl-3.0)
<a href="https://badge.fury.io/py/djongo"><img src="https://badge.fury.io/py/djongo.svg" alt="PyPI version" height="18"></a>

 ## The only connector that lets you use Django with MongoDB *without* changing the Django ORM

Use MongoDB as a backend database for your Django project, without changing the Django ORM.
Use the Django Admin GUI to add and modify documents in MongoDB. 

## Usage:
<ol>
<li> Install djongo:

``` 
pip install djongo
```
</li>
<li> Into settings.py file of your project, add: 

```python
DATABASES = {
    'default': {
        'ENGINE': 'djongo',
        'NAME': 'your-db-name',
        'CLIENT': {
           'host': 'your-db-host',
        }
    }
}
```
</li>   
   <li> Run <code>manage.py makemigrations &ltapp_name&gt </code> followed by <code>manage.py migrate</code> (ONLY the first time to create collections in mongoDB) </li>
   <li> YOUR ARE SET! HAVE FUN! </li>
</ol>

## Requirements:

  1. Python 3.6 or higher.
  2. MongoDB 3.4 or higher.
  3. If your models use nested queries or sub querysets like:
  
      ```python
      inner_qs = Blog.objects.filter(name__contains='Ch').values('name')
      entries = Entry.objects.filter(blog__name__in=inner_qs)
      ```
     MongoDB 3.6 or higher is required.

## How it works

djongo is a SQL to mongodb query compiler. It translates a SQL query string into a mongoDB query document.
As a result, all Django features, models etc. work as is.
  
  Django contrib modules: 
<pre><code>  
'django.contrib.admin',
'django.contrib.auth',    
'django.contrib.sessions',

</code></pre>
 and others... fully supported.

## Features

  * Use Django Admin GUI to access MongoDB.  
  * Embedded Model.
  * Embedded Array.
  * Embedded Form Fields.
  
  Read the [full documentation](https://www.djongomapper.com/)
  
## Contribute
 
If you think djongo is useful, **please share it** with the world! 

You can contribute to the source code or the documentation by creating a simple pull request! 
You may want to refer to the design documentation to get
an idea on how [Django MongoDB connector](https://www.djongomapper.com/djongo/django-mongodb-connector-design-document/)
is implemented.

Add a star, show some love :) 

## Questions and Discussion

 * [Djongo groups](https://groups.google.com/d/forum/djongo) is where you can watch for new release announcements, suggest improvements, and discuss topics pertaining to Django and MongoDB.
 * Issues, where things are not working as expected, please raise a git-hub issue ticket. 
 * For questions and clarifications regarding usage, please put it up on stackoverflow instead. 
   

## Mongo client ownership and alias routing

Djongo retains one process-owned `MongoClient` for each effective set of client
options. Django wrapper cleanup detaches the wrapper and ends its own session;
it does not close the shared pool. Database names, schema enforcement and
keyword-only read preferences do not create separate pools. If a MongoDB URI
contains any read-preference option, PyMongo merges the URI and keyword
preferences together; both then remain part of the client identity and aliases
with different keyword preferences can create separate pools.

Use the wrapper's database handle to preserve alias routing:

```python
from django.db import connections

wrapper = connections['docdb_ro']
wrapper.ensure_connection()
db = wrapper.connection
rows = list(db['records'].find({}))
```

**Alias pitfall:** `wrapper.client_connection[database_name]` uses the shared
client's default routing, usually primary, even for a `secondaryPreferred`
alias. Helpers such as Construct backend's `get_mongo_db(alias)` must return
`wrapper.connection` in the same release as the Djongo upgrade. Each database
handle retains its own read preference, tags and staleness setting.

Raw clients are borrowed. Never call `close()` on them or use them as context
managers. Reacquire handles through the wrapper after forking; retaining raw
PyMongo handles across a fork is unsupported. Sessions, cursors, collection
caches and transaction state remain local to their wrapper or operation.
If a fork occurs inside an atomic block, child queries raise `ProgrammingError`
until all inherited atomic blocks have exited. The next query then acquires a
fresh client, including when that query is inside a new atomic block. Children
that make no query can also unwind inherited blocks without error. The parent
transaction and session remain untouched. Accessing a raw client after closing
the wrapper inside an atomic block raises until that block has exited.

After draining all work, worker shutdown hooks (Gunicorn `worker_exit`, Celery
`worker_process_shutdown`) and isolated tests can explicitly release pools:

```python
from django.db import connections
from djongo.database import close_clients

connections.close_all()
close_clients()
```

Repeated shutdown is harmless. All registered clients are attempted even if a
close fails, then the first error is raised. Never reset pools during live
requests or register this network cleanup with `atexit` under gevent. After
reset, existing raw handles are invalid; close wrappers before resetting.

Multi-process deployments must configure native `maxPoolSize`,
`waitQueueTimeoutMS`, `maxIdleTimeMS` and `serverSelectionTimeoutMS` explicitly
in `DATABASES[alias]['CLIENT']`. Djongo keeps PyMongo's defaults. Budget each
server for the sum of every live client process's pool limit plus monitoring
sockets, independent consumers and headroom. Count old/new, terminating and
recycling workers during deployment overlap, Celery result-backend clients,
management jobs and external consumers. See the reviewed
[connection budget](docs/plans/IFR-561/spec.md#connection-budget); its worked
example is conditional, not a default pool size.

Client options accept scalar strings, bytes, integers, floats, booleans, `None`,
classes, and recursively nested dictionaries/lists/tuples of these values.
Exact `datetime.timezone` and `bson.tz_util.FixedOffset` instances are supported
with identity preserved across Django settings copies. Other timezone types
and opaque objects (listeners, `TypeRegistry`, `ServerApi`, encryption options,
`read_preference` objects and `DriverInfo` namedtuples) raise
`ImproperlyConfigured` naming the option key and database alias. Use the string
`readPreference` option instead of a `read_preference` object. Register command
listeners globally using `pymongo.monitoring.register()` instead.

MongoDB has no savepoints: nested Django `atomic()` blocks join the outer
transaction. An inner rollback makes the whole transaction unusable until the
outer block exits. Catching an inner exception does not permit partial commits;
audit nested exception handling, including `get_or_create` races, when upgrading.
The next transaction on the wrapper starts fresh after rollback. Transactions
always use primary routing, regardless of the alias's read preference.

### Lifecycle verification

Run `tox -e lifecycle` with a compatible Python (tested on 3.14). Run the
historical SQL mock suite with `tox -e sql-regressions`; known baseline
failures are recorded in the
[verification report](docs/plans/IFR-561/verification.md).

Real database tests require a disposable local replica set with test commands
(`--setParameter enableTestCommands=1`) enabled for the pool/recovery failpoint
checks. A secondary enables the routing assertion. They use and drop only
`ifr561_lifecycle`; socket probes use `ifr561_sockets`.

```sh
DJONGO_TEST_MONGODB_URI='mongodb://localhost:27071/?replicaSet=rs0' \
  python -m unittest tests.djongo_tests.test_connection_lifecycle -v
DJONGO_TEST_MONGODB_URI='mongodb://localhost:27071/?replicaSet=rs0' \
  python -m tests.mock_tests.socket_probe 3
```
