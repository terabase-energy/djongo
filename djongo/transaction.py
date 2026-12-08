from pymongo import ReadPreference, WriteConcern
from pymongo.read_concern import ReadConcern


class Transaction:
    """One wrapper-owned transaction, with exactly one session cleanup."""

    def __init__(self, mongo_client):
        self.session = mongo_client.start_session()
        self._ended = False
        try:
            self.transaction = self.session.start_transaction(
                read_concern=ReadConcern('snapshot'),
                read_preference=ReadPreference.PRIMARY,
                write_concern=WriteConcern(w='majority'))
        except BaseException:
            self._ended = True
            self.session.end_session()
            raise

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, traceback):
        if self._ended:
            return
        self._ended = True
        try:
            self.transaction.__exit__(exc_type, exc_val, traceback)
        finally:
            self.session.end_session()
