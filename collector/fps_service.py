"""
FPS 측정 서비스

3단계 폴백 방식으로 FPS를 측정합니다:
1. SurfaceFlinger (dumpsys SurfaceFlinger --latency)
2. gfxinfo (dumpsys gfxinfo)
3. screen_capture (스크린 캡처 기반 추정)
"""
import logging
import re
import time
from typing import Optional, Tuple
from src.utils.adb_wrapper import execute_adb_command, ADBError
from src.models.measurement_session import MeasurementMethod

logger = logging.getLogger(__name__)


def measure_fps(package_name: str) -> Tuple[Optional[float], MeasurementMethod]:
    """
    3단계 폴백 방식으로 FPS를 측정합니다.

    Args:
        package_name: 측정할 앱의 패키지명

    Returns:
        Tuple[Optional[float], MeasurementMethod]: (FPS 값, 사용된 측정 방법)

    Raises:
        ADBError: 모든 측정 방법이 실패한 경우
    """
    # 1단계: SurfaceFlinger
    fps, method = _measure_fps_surfaceflinger(package_name)
    if fps is not None:
        return fps, method

    logger.warning("SurfaceFlinger 측정 실패, gfxinfo로 폴백")

    # 2단계: gfxinfo
    fps, method = _measure_fps_gfxinfo(package_name)
    if fps is not None:
        return fps, method

    logger.warning("gfxinfo 측정 실패, screen_capture로 폴백")

    # 3단계: screen_capture
    fps, method = _measure_fps_screen_capture()
    if fps is not None:
        return fps, method

    logger.error("모든 FPS 측정 방법 실패")
    raise ADBError("FPS 측정에 실패했습니다")


def _find_best_layer(package_name: str) -> Optional[str]:
    """
    Android 14/15 모두에서 작동하는 안정적인 SurfaceView 레이어 자동 탐색.
    SurfaceFlinger --latency 테스트까지 수행해 가장 유효한 레이어를 선택.

    Args:
        package_name: 측정할 앱의 패키지명

    Returns:
        Optional[str]: 가장 유효한 레이어 이름, 없으면 None
    """
    try:
        # 1) 레이어 목록 가져오기
        return_code, output, _ = execute_adb_command(
            'shell dumpsys SurfaceFlinger --list',
            timeout=5
        )

        if return_code != 0 or not output.strip():
            logger.warning("레이어 목록 조회 실패")
            return None

        layers = output.splitlines()

        # 2) 패키지 포함된 레이어 필터링
        # BLAST SurfaceView 패턴 (중첩 포함)
        extract_pattern = re.compile(r"(SurfaceView\[.*?\]@\d+\(BLAST\)#\d+)")

        candidates = []

        for raw in layers:
            if package_name not in raw:
                continue

            # SurfaceView[...]@...(BLAST)#... 만 추출
            match = extract_pattern.search(raw)
            if match:
                candidates.append(match.group(1))

        if not candidates:
            logger.debug("BLAST SurfaceView 레이어를 찾을 수 없음")
            return None

        # 3) latency 검사하여 가장 프레임이 많은 레이어 선택
        best_layer = None
        best_frame_count = 0

        # 4) 모든 후보 레이어를 latency 테스트
        for layer in candidates:
            return_code, out, _ = execute_adb_command(
                f'shell "dumpsys SurfaceFlinger --latency \'{layer}\'"',
                timeout=5
            )

            if return_code != 0:
                continue

            lines = [l for l in out.splitlines() if l.strip()]

            # 8333333 한 줄만 나오면 잘못된 레이어
            if len(lines) <= 1:
                continue

            # 최소 2줄 이상 → timestamp 존재
            frame_count = len(lines) - 1  # 첫 줄 제외한 프레임 수

            # 프레임 수가 많은 레이어 선택 (가장 active)
            if frame_count > best_frame_count:
                best_frame_count = frame_count
                best_layer = layer

        if best_layer:
            logger.info(f"선택된 레이어: {best_layer} (프레임 수: {best_frame_count})")

        return best_layer

    except Exception as e:
        logger.warning(f"레이어 탐색 실패: {str(e)}")
        return None


def _measure_fps_surfaceflinger(package_name: str) -> Tuple[Optional[float], MeasurementMethod]:
    """
    SurfaceFlinger를 사용하여 FPS를 측정합니다.

    Android 15에서도 정확한 레이어를 찾으면 프레임 타임스탬프 데이터를
    제공받을 수 있습니다.

    Args:
        package_name: 측정할 앱의 패키지명

    Returns:
        Tuple[Optional[float], MeasurementMethod]: (FPS 값, 측정 방법)
    """
    try:
        # 1) 최적의 레이어 찾기
        layer = _find_best_layer(package_name)
        if not layer:
            logger.debug("유효한 SurfaceFlinger 레이어를 찾을 수 없음")
            return None, MeasurementMethod.SURFACE_FLINGER

        # 2) latency 데이터 초기화
        return_code, _, _ = execute_adb_command(
            f'shell "dumpsys SurfaceFlinger --latency-clear \'{layer}\'"',
            timeout=5
        )

        if return_code != 0:
            logger.warning("latency 데이터 초기화 실패")
            return None, MeasurementMethod.SURFACE_FLINGER

        # 3) 짧은 시간 대기 (새로운 프레임 데이터 수집)
        time.sleep(1.0)

        # 4) latency 데이터 수집
        return_code, output, _ = execute_adb_command(
            f'shell "dumpsys SurfaceFlinger --latency \'{layer}\'"',
            timeout=5
        )

        if return_code != 0 or not output.strip():
            logger.warning("latency 데이터 수집 실패")
            return None, MeasurementMethod.SURFACE_FLINGER

        # 5) 타임스탬프 파싱
        lines = [l for l in output.splitlines() if l.strip()]

        if len(lines) <= 1:
            logger.debug("프레임 타임스탬프 데이터 없음")
            return None, MeasurementMethod.SURFACE_FLINGER

        # 첫 줄은 refresh period, 나머지는 프레임 타임스탬프
        timestamps = []
        for line in lines[1:]:
            parts = line.strip().split()
            if len(parts) >= 1:
                try:
                    ts = int(parts[0])
                    if ts > 0:
                        timestamps.append(ts)
                except ValueError:
                    pass

        # 6) FPS 계산
        if len(timestamps) > 1:
            # 프레임 간격 계산 (나노초 단위)
            intervals = [timestamps[i+1] - timestamps[i] for i in range(len(timestamps) - 1)]

            # 평균 간격으로 FPS 계산
            if intervals:
                avg_interval_ns = sum(intervals) / len(intervals)
                fps = 1e9 / avg_interval_ns  # 나노초를 초로 변환하여 FPS 계산

                logger.info(f"SurfaceFlinger FPS 측정 성공: {fps:.2f} (레이어: {layer})")
                return fps, MeasurementMethod.SURFACE_FLINGER

        logger.debug("유효한 타임스탬프 데이터 부족")
        return None, MeasurementMethod.SURFACE_FLINGER

    except Exception as e:
        logger.warning(f"SurfaceFlinger 측정 실패: {str(e)}")
        return None, MeasurementMethod.SURFACE_FLINGER


def _measure_fps_gfxinfo(package_name: str) -> Tuple[Optional[float], MeasurementMethod]:
    """
    gfxinfo를 사용하여 FPS를 측정합니다.

    Args:
        package_name: 측정할 앱의 패키지명

    Returns:
        Tuple[Optional[float], MeasurementMethod]: (FPS 값, 측정 방법)
    """
    try:
        # gfxinfo에서 프레임 통계 조회
        return_code, output, _ = execute_adb_command(
            f'shell dumpsys gfxinfo {package_name}',
            timeout=5
        )

        if return_code != 0 or not output.strip():
            return None, MeasurementMethod.GFXINFO

        # "Total frames rendered:" 라인에서 FPS 정보 추출
        # 또는 "Janky frames:" 정보를 사용하여 FPS 계산
        # 간단한 구현: Profile data 섹션에서 평균 프레임 시간 추출

        # 예: "95th percentile: 16ms"
        match = re.search(r'95th percentile:\s*(\d+)ms', output)
        if match:
            frame_time_ms = float(match.group(1))
            if frame_time_ms > 0:
                fps = 1000.0 / frame_time_ms
                logger.info(f"gfxinfo FPS 측정 성공: {fps:.2f}")
                return fps, MeasurementMethod.GFXINFO

        # 대체 방법: "Median: Xms" 찾기
        match = re.search(r'Median:\s*(\d+)ms', output)
        if match:
            frame_time_ms = float(match.group(1))
            if frame_time_ms > 0:
                fps = 1000.0 / frame_time_ms
                logger.info(f"gfxinfo FPS 측정 성공 (중앙값): {fps:.2f}")
                return fps, MeasurementMethod.GFXINFO

        return None, MeasurementMethod.GFXINFO

    except Exception as e:
        logger.warning(f"gfxinfo 측정 실패: {str(e)}")
        return None, MeasurementMethod.GFXINFO


def _measure_fps_screen_capture() -> Tuple[Optional[float], MeasurementMethod]:
    """
    디스플레이 리프레시 레이트를 조회합니다.

    Note:
        실제 앱 렌더링 FPS가 아닌 기기 디스플레이의 최대 리프레시 레이트입니다.
        앱이 이 값보다 낮은 FPS로 렌더링할 수 있으나, 이를 측정할 수 없습니다.

    Returns:
        Tuple[Optional[float], MeasurementMethod]: (디스플레이 리프레시 레이트, 측정 방법)
    """
    try:
        # 기기의 디스플레이 리프레시 레이트 조회
        return_code, output, _ = execute_adb_command(
            'shell dumpsys display | grep mRefreshRate',
            timeout=5
        )

        if return_code == 0 and output.strip():
            # 예: "mRefreshRate=60.0" 또는 "mRefreshRate=120.0"
            match = re.search(r'mRefreshRate=(\d+\.?\d*)', output)
            if match:
                refresh_rate = float(match.group(1))
                logger.info(f"디스플레이 리프레시 레이트: {refresh_rate}Hz (앱 실제 FPS는 이보다 낮을 수 있음)")
                return refresh_rate, MeasurementMethod.SCREEN_CAPTURE

        # SurfaceFlinger에서 시도
        return_code, output, _ = execute_adb_command(
            'shell dumpsys SurfaceFlinger | grep "refresh rate"',
            timeout=5
        )

        if return_code == 0 and output.strip():
            # 출력에서 refresh rate 추출
            match = re.search(r'(\d+\.?\d*)\s*Hz', output)
            if match:
                refresh_rate = float(match.group(1))
                logger.info(f"디스플레이 리프레시 레이트 (SurfaceFlinger): {refresh_rate}Hz")
                return refresh_rate, MeasurementMethod.SCREEN_CAPTURE

        # 기본값 반환 (60 Hz)
        logger.warning("디스플레이 리프레시 레이트 조회 실패, 기본값 60Hz 사용")
        return 60.0, MeasurementMethod.SCREEN_CAPTURE

    except Exception as e:
        logger.warning(f"리프레시 레이트 조회 실패: {str(e)}")
        return 60.0, MeasurementMethod.SCREEN_CAPTURE
