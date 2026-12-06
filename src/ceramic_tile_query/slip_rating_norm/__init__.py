"""Slip rating and water absorption normalization subpackage."""

from ceramic_tile_query.slip_rating_norm.contracts import SlipAbsorptionProfile, SlipNormalizationInput
from ceramic_tile_query.slip_rating_norm.service import (
    SlipRatingNormService,
    classify_iso_10545_3_absorption,
    map_ptv_to_din,
    map_ramp_angle_to_din,
)

__all__ = [
    "SlipAbsorptionProfile",
    "SlipNormalizationInput",
    "SlipRatingNormService",
    "classify_iso_10545_3_absorption",
    "map_ptv_to_din",
    "map_ramp_angle_to_din",
]
