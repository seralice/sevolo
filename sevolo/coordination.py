"""Compatibility import for sevolo.packages.swarm.coordination."""
import sys
from sevolo.packages.swarm import coordination as _package

sys.modules[__name__] = _package
