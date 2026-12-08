"""Real-client fork probe, isolated from the test runner's threads."""
import os
import traceback

from djongo import database
from tests.mock_tests.lifecycle_support import wrapper


if __name__ == '__main__':
    connection = wrapper(host=os.environ['DJONGO_TEST_MONGODB_URI'], serverSelectionTimeoutMS=3000)
    connection.ensure_connection()
    connection.connection.command('ping')
    inherited = connection.client_connection
    pid = os.fork()
    if pid == 0:
        try:
            child = connection.client_connection
            assert child is not inherited
            connection.connection.command('ping')
            connection.cursor().db_conn.command('ping')
            connection.close()
            database.close_clients()
            os._exit(0)
        except BaseException:
            traceback.print_exc()
            os._exit(1)
    _, status = os.waitpid(pid, 0)
    assert os.waitstatus_to_exitcode(status) == 0
    assert connection.client_connection is inherited
    connection.connection.command('ping')
    connection.close()
    database.close_clients()
