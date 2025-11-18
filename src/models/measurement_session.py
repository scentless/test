"""측정 세션 관련 모델"""
from enum import Enum


class MeasurementMethod(Enum):
    """FPS 측정 방법"""
    SURFACE_FLINGER = "surfaceflinger"
    GFXINFO = "gfxinfo"
    SCREEN_CAPTURE = "screen_capture"
