import sys
import unittest


def cases(suite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from cases(item)
        else:
            yield item


if __name__ == '__main__':
    if '--focused' in sys.argv:
        tests = unittest.defaultTestLoader.loadTestsFromNames([
            'tests.mock_tests.test_connection_lifecycle',
            'tests.mock_tests.test_collect_docdb_capacity',
            'tests.mock_tests.test_sqlparsing.TestDatabaseWrapper',
        ])
    else:
        tests = unittest.defaultTestLoader.discover('tests/mock_tests', top_level_dir='.')
    result = unittest.TextTestRunner(verbosity=1).run(unittest.TestSuite(reversed(list(cases(tests)))))
    raise SystemExit(not result.wasSuccessful())
