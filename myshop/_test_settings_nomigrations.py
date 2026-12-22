"""Temp test settings: build the test DB from models (skip migration files).

Local XAMPP MariaDB 10.4 can't run `ALTER TABLE ... RENAME COLUMN` used by
items.migrations.0073, so `manage.py test` can't create a test DB the usual
way. Run:  python manage.py test --settings=myshop._test_settings_nomigrations
"""

from .settings import *  # noqa: F401,F403


class _DisableMigrations(dict):
    def __contains__(self, item):
        return True

    def __getitem__(self, item):
        return None


MIGRATION_MODULES = _DisableMigrations()
