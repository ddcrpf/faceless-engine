"""SUPERSEDED BY ALEMBIC -- kept for reference, refuses to run.

This regenerated migrations/001_init.sql from engine/schema.py wholesale. That
worked while the schema only ever grew from scratch, but it cannot express a
change to an existing table, and a rewritten "001" tells you nothing about what
actually shipped.

Schema changes now go through Alembic:

    make migration m="add channel budgets"   # autogenerate, then read it
    make migrate                             # apply

migrations/001_init.sql stays as the historical record of what prod was created
from. Do not regenerate it.
"""

from __future__ import annotations

import sys

sys.exit(__doc__)
