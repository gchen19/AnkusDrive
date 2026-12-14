"""Compatibility alias: sheet-metal math moved to ``ankusdrive_analysis.sheetmetal`` (#573).

``ankusdrive.sheetmetal`` and ``ankusdrive_analysis.sheetmetal`` are the same module
object. New code imports ``ankusdrive_analysis.sheetmetal`` directly.
"""
import sys

from . import analysis as _analysis  # noqa: F401  (finds ankusdrive_analysis; see there)
from ankusdrive_analysis import sheetmetal as _real

sys.modules[__name__] = _real
