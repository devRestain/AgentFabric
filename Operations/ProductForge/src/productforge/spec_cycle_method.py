"""Registered SPEC Cycle method v1 (execution pending)."""

from productforge import registry
from productforge.work_method import PendingMethod

# The concrete method will pin the typed child handler's contract here.
CAPABILITIES = {"spec_feature_loop": registry.Capability("1.0.0", "Run the bounded feature loop.", {"type": "object"})}
METHOD = PendingMethod("spec_cycle")
