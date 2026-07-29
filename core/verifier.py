"""Module alias for :mod:`core.execution.verifier`.

The alias preserves monkeypatch behavior for integrations that still target the
legacy module path.
"""

import sys

from core.execution import verifier as _implementation

sys.modules[__name__] = _implementation
