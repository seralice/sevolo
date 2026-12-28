"""Compatibility import for the bundled protocol adapters."""
import sys
from sevolo.packages import providers as _package

sys.modules[__name__] = _package
