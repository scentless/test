"""
세션 서비스 (수정 버전)

측정 세션의 생명주기를 관리하고 데이터베이스에 메트릭을 저장합니다.
"""
import logging
import asyncio
from typing import Dict, Any, Optional, List
from datetime import datetime
from uuid import UUID
from sqlalchemy.orm import Session
from sqlalchemy import func
from threading import Lock

logger = logging.getLogger(__name__)


class SessionService:
    """
    세션 서비스

    측정 세션을 시작/중지하고 메트릭을 데이터베이스에 저장합니다.

    수정사항:
    - active_orchestrators를 클래스 변수로 변경하여 모든 인스턴스가 공유
    - 동시성 제어를 위한 락 추가
    """

    # 클래스 변수: 모든 인스턴스가 공유하는 orchestrator 저장소
    _active_orchestrators: Dict[UUID, "MeasurementOrchestrator"] = {}
    _orchestrators_lock = Lock()  # Thread-safe를 위한 락

    def __init__(self, db: Session):
        """
        Args:
            db: SQLAlchemy 데이터베이스 세션
        """
        self.db = db
        # 클래스 변수에 대한 편의 접근용 프로퍼티 (선택사항)
        # self.active_orchestrators는 이제 클래스 변수를 참조

    @property
    def active_orchestrators(self) -> Dict[UUID, "MeasurementOrchestrator"]:
        """모든 인스턴스가 공유하는 active orchestrators 반환"""
        return SessionService._active_orchestrators

    async def start_session(
        self,
        package_name: str,
        test_name: Optional[str] = None,
        notes: Optional[str] = None,
        interval_seconds: float = 1.0
    ) -> "MeasurementSession":
        """
        새로운 측정 세션을 시작합니다.

        Args:
            package_name: 측정할 앱의 패키지명
            test_name: 테스트 이름 (선택)
            notes: 메모 (선택)
            interval_seconds: 측정 간격 (초)

        Returns:
            MeasurementSession: 생성된 세션

        Raises:
            MeasurementError: 세션 시작 실패 시
        """
        try:
            # 기기 정보 조회
            from src.services.device.device_service import get_device_info
            from src.api.middleware.error_handler import MeasurementError
            from src.models.measurement_session import (
                MeasurementSession, SessionStatus, MeasurementMethod
            )
            from src.services.measurement.measurement_orchestrator import MeasurementOrchestrator

            device_info = get_device_info()
            if not device_info["connected"]:
                raise MeasurementError("Android 기기가 연결되어 있지 않습니다")

            # 세션 생성
            session = MeasurementSession(
                package_name=package_name,
                test_name=test_name,
                notes=notes,
                device_model=device_info["model"],
                android_version=device_info["android_version"],
                adb_serial=device_info["serial"],
                started_at=datetime.utcnow(),
                measurement_method=MeasurementMethod.UNKNOWN,
                status=SessionStatus.RUNNING
            )

            self.db.add(session)
            self.db.commit()
            self.db.refresh(session)

            # 측정 오케스트레이터 시작
            orchestrator = MeasurementOrchestrator(
                package_name=package_name,
                interval_seconds=interval_seconds,
                on_metric_collected=lambda metrics: self._save_metric(session.id, metrics)
            )

            await orchestrator.start()

            # Thread-safe하게 orchestrator 저장
            with SessionService._orchestrators_lock:
                SessionService._active_orchestrators[session.id] = orchestrator

            logger.info(f"세션 시작: {session.id} ({package_name}) - Orchestrator 저장됨")
            logger.debug(f"활성 orchestrator 수: {len(SessionService._active_orchestrators)}")

            return session

        except Exception as e:
            logger.error(f"세션 시작 실패: {str(e)}")
            self.db.rollback()
            raise MeasurementError(f"세션 시작 실패: {str(e)}")

    async def stop_session(self, session_id: UUID) -> "MeasurementSession":
        """
        측정 세션을 중지합니다.

        Args:
            session_id: 세션 ID

        Returns:
            MeasurementSession: 업데이트된 세션

        Raises:
            SessionNotFoundError: 세션을 찾을 수 없는 경우
        """
        from src.api.middleware.error_handler import SessionNotFoundError
        from src.models.measurement_session import MeasurementSession, SessionStatus

        # 세션 조회
        session = self.db.query(MeasurementSession).filter(
            MeasurementSession.id == session_id
        ).first()

        if not session:
            raise SessionNotFoundError(f"세션을 찾을 수 없습니다: {session_id}")

        # Thread-safe하게 orchestrator 조회 및 삭제
        with SessionService._orchestrators_lock:
            orchestrator = SessionService._active_orchestrators.get(session_id)

            if orchestrator:
                logger.info(f"Orchestrator 발견: {session_id} - stop() 호출 예정")
                # 측정 방법 먼저 가져오기 (stop 전에)
                measurement_method = orchestrator.get_measurement_method()
            else:
                logger.warning(f"Orchestrator 없음: {session_id} - 이미 중지되었거나 서버가 재시작됨")
                measurement_method = None

        # 락 밖에서 orchestrator.stop() 호출 (비동기 작업이므로)
        if orchestrator:
            try:
                await orchestrator.stop()
                logger.info(f"Orchestrator 중지 완료: {session_id}")
            except Exception as e:
                logger.error(f"Orchestrator 중지 실패: {session_id}, 오류: {str(e)}")

            # 중지 후 딕셔너리에서 제거
            with SessionService._orchestrators_lock:
                if session_id in SessionService._active_orchestrators:
                    del SessionService._active_orchestrators[session_id]
                    logger.debug(f"남은 활성 orchestrator 수: {len(SessionService._active_orchestrators)}")

            # 측정 방법 업데이트
            if measurement_method:
                session.measurement_method = measurement_method

        # 세션 상태 업데이트
        session.ended_at = datetime.utcnow()
        session.status = SessionStatus.COMPLETED

        self.db.commit()
        self.db.refresh(session)

        logger.info(f"세션 중지: {session_id}")
        return session

    def _save_metric(self, session_id: UUID, metrics: Dict[str, Any]) -> None:
        """
        메트릭을 데이터베이스에 저장하고 WebSocket으로 브로드캐스트합니다.

        Args:
            session_id: 세션 ID
            metrics: 메트릭 데이터
        """
        try:
            from src.models.performance_metric import PerformanceMetric

            # 데이터베이스에 저장
            metric = PerformanceMetric(
                session_id=session_id,
                timestamp=metrics["timestamp"],
                fps=metrics.get("fps"),
                cpu_percent=metrics.get("cpu_percent"),
                memory_mb=metrics.get("memory_mb"),
                temperature_c=metrics.get("temperature_c")
            )

            self.db.add(metric)
            self.db.commit()

            logger.debug(f"메트릭 저장 완료: session={session_id}")

            # WebSocket으로 브로드캐스트
            from src.api.websocket.metrics_handler import metrics_manager
            asyncio.create_task(metrics_manager.broadcast_metric(session_id, metrics))

        except Exception as e:
            logger.error(f"메트릭 저장 실패: {str(e)}")
            self.db.rollback()

    def get_session(self, session_id: UUID) -> "MeasurementSession":
        """
        세션을 조회합니다.

        Args:
            session_id: 세션 ID

        Returns:
            MeasurementSession: 세션

        Raises:
            SessionNotFoundError: 세션을 찾을 수 없는 경우
        """
        from src.api.middleware.error_handler import SessionNotFoundError
        from src.models.measurement_session import MeasurementSession

        session = self.db.query(MeasurementSession).filter(
            MeasurementSession.id == session_id
        ).first()

        if not session:
            raise SessionNotFoundError(f"세션을 찾을 수 없습니다: {session_id}")

        return session

    def get_session_stats(self, session_id: UUID) -> Dict[str, Any]:
        """
        세션의 통계를 계산합니다.

        Args:
            session_id: 세션 ID

        Returns:
            Dict[str, Any]: 통계 딕셔너리

        Raises:
            SessionNotFoundError: 세션을 찾을 수 없는 경우
        """
        from src.models.performance_metric import PerformanceMetric

        session = self.get_session(session_id)

        # 메트릭 통계 계산
        stats_query = self.db.query(
            func.avg(PerformanceMetric.fps).label("avg_fps"),
            func.min(PerformanceMetric.fps).label("min_fps"),
            func.max(PerformanceMetric.fps).label("max_fps"),
            func.avg(PerformanceMetric.cpu_percent).label("avg_cpu"),
            func.min(PerformanceMetric.cpu_percent).label("min_cpu"),
            func.max(PerformanceMetric.cpu_percent).label("max_cpu"),
            func.avg(PerformanceMetric.memory_mb).label("avg_memory"),
            func.min(PerformanceMetric.memory_mb).label("min_memory"),
            func.max(PerformanceMetric.memory_mb).label("max_memory"),
            func.avg(PerformanceMetric.temperature_c).label("avg_temperature"),
            func.min(PerformanceMetric.temperature_c).label("min_temperature"),
            func.max(PerformanceMetric.temperature_c).label("max_temperature"),
            func.count(PerformanceMetric.id).label("total_samples")
        ).filter(PerformanceMetric.session_id == session_id)

        stats_result = stats_query.first()

        return {
            "session_id": str(session_id),
            "package_name": session.package_name,
            "test_name": session.test_name,
            "started_at": session.started_at.isoformat(),
            "ended_at": session.ended_at.isoformat() if session.ended_at else None,
            "status": session.status.value,
            "total_samples": stats_result.total_samples if stats_result else 0,
            "fps": {
                "avg": float(stats_result.avg_fps) if stats_result.avg_fps else None,
                "min": float(stats_result.min_fps) if stats_result.min_fps else None,
                "max": float(stats_result.max_fps) if stats_result.max_fps else None
            },
            "cpu": {
                "avg": float(stats_result.avg_cpu) if stats_result.avg_cpu else None,
                "min": float(stats_result.min_cpu) if stats_result.min_cpu else None,
                "max": float(stats_result.max_cpu) if stats_result.max_cpu else None
            },
            "memory": {
                "avg": float(stats_result.avg_memory) if stats_result.avg_memory else None,
                "min": float(stats_result.min_memory) if stats_result.min_memory else None,
                "max": float(stats_result.max_memory) if stats_result.avg_memory else None
            },
            "temperature": {
                "avg": float(stats_result.avg_temperature) if stats_result.avg_temperature else None,
                "min": float(stats_result.min_temperature) if stats_result.min_temperature else None,
                "max": float(stats_result.max_temperature) if stats_result.max_temperature else None
            }
        }

    def list_sessions(
        self,
        limit: int = 100,
        offset: int = 0,
        package_name: Optional[str] = None
    ) -> List["MeasurementSession"]:
        """
        세션 목록을 조회합니다 (페이지네이션 및 필터링 지원).

        Args:
            limit: 조회할 최대 세션 수
            offset: 건너뛸 세션 수
            package_name: 패키지명 필터 (선택)

        Returns:
            List[MeasurementSession]: 세션 목록
        """
        from src.models.measurement_session import MeasurementSession

        query = self.db.query(MeasurementSession)

        # 패키지명 필터
        if package_name:
            query = query.filter(MeasurementSession.package_name.like(f"%{package_name}%"))

        sessions = query.order_by(
            MeasurementSession.started_at.desc()
        ).offset(offset).limit(limit).all()

        return sessions

    def update_notes(self, session_id: UUID, notes: str) -> "MeasurementSession":
        """
        세션의 메모를 업데이트합니다.

        Args:
            session_id: 세션 ID
            notes: 새로운 메모 내용

        Returns:
            MeasurementSession: 업데이트된 세션

        Raises:
            SessionNotFoundError: 세션을 찾을 수 없는 경우
        """
        session = self.get_session(session_id)
        session.notes = notes
        self.db.commit()
        self.db.refresh(session)

        logger.info(f"세션 메모 업데이트: {session_id}")
        return session

    def delete_session(self, session_id: UUID) -> None:
        """
        세션을 삭제합니다.

        Args:
            session_id: 세션 ID

        Raises:
            SessionNotFoundError: 세션을 찾을 수 없는 경우
        """
        session = self.get_session(session_id)

        # 실행 중인 orchestrator가 있다면 먼저 중지
        with SessionService._orchestrators_lock:
            if session_id in SessionService._active_orchestrators:
                logger.warning(f"실행 중인 세션 삭제: {session_id} - orchestrator 중지 필요")

        # CASCADE 설정으로 메트릭도 자동 삭제됨
        self.db.delete(session)
        self.db.commit()

        logger.info(f"세션 삭제: {session_id}")

    @classmethod
    def get_active_sessions_count(cls) -> int:
        """현재 활성 orchestrator 수 반환 (디버깅용)"""
        with cls._orchestrators_lock:
            return len(cls._active_orchestrators)

    @classmethod
    def cleanup_orphaned_orchestrators(cls) -> None:
        """고아 orchestrator 정리 (서버 시작 시 호출 권장)"""
        with cls._orchestrators_lock:
            count = len(cls._active_orchestrators)
            cls._active_orchestrators.clear()
            logger.info(f"고아 orchestrator 정리: {count}개 제거됨")
