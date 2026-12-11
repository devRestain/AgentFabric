"""Registered SPEC Outline method v1 (execution pending)."""

from productforge import registry, schemas
from productforge.work_method import PendingMethod

CAPABILITIES = {"spec_outline_write": registry.Capability("1.0.0", "Write the admitted outline.",
                                                          schemas.NODE_SCHEMAS["outline"])}
METHOD = PendingMethod("spec_outline")
