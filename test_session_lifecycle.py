"""
세션 생명주기 테스트

기존 코드의 문제점과 수정된 코드의 동작을 검증합니다.
"""
import pytest
from unittest.mock import Mock, AsyncMock, patch
from uuid import uuid4
from datetime import datetime


class TestOrchestratorLifecycle:
    """Orchestrator 생명주기 테스트"""

    def test_problem_demonstration_instance_variable(self):
        """
        문제 재현: 인스턴스 변수 사용 시 orchestrator를 찾을 수 없음
        """
        from typing import Dict
        from uuid import UUID

        # 기존 코드 시뮬레이션
        class OldSessionService:
            def __init__(self, db):
                self.db = db
                self.active_orchestrators: Dict[UUID, object] = {}  # 인스턴스 변수

        # 시나리오 1: Start 요청
        db1 = Mock()
        service1 = OldSessionService(db1)
        session_id = uuid4()
        mock_orchestrator = Mock()

        service1.active_orchestrators[session_id] = mock_orchestrator
        assert session_id in service1.active_orchestrators  # ✓ 찾을 수 있음

        # 시나리오 2: Stop 요청 (새로운 인스턴스)
        db2 = Mock()
        service2 = OldSessionService(db2)

        # ❌ 문제: 다른 인스턴스에서는 orchestrator를 찾을 수 없음
        assert session_id not in service2.active_orchestrators
        assert service2.active_orchestrators.get(session_id) is None

    def test_solution_class_variable(self):
        """
        해결책 검증: 클래스 변수 사용 시 orchestrator를 공유
        """
        from typing import Dict
        from uuid import UUID

        # 수정된 코드 시뮬레이션
        class NewSessionService:
            _active_orchestrators: Dict[UUID, object] = {}  # 클래스 변수

            def __init__(self, db):
                self.db = db

            @property
            def active_orchestrators(self):
                return NewSessionService._active_orchestrators

        # 시나리오 1: Start 요청
        db1 = Mock()
        service1 = NewSessionService(db1)
        session_id = uuid4()
        mock_orchestrator = Mock()

        NewSessionService._active_orchestrators[session_id] = mock_orchestrator
        assert session_id in service1.active_orchestrators  # ✓

        # 시나리오 2: Stop 요청 (새로운 인스턴스)
        db2 = Mock()
        service2 = NewSessionService(db2)

        # ✓ 해결: 클래스 변수를 공유하므로 찾을 수 있음
        assert session_id in service2.active_orchestrators
        assert service2.active_orchestrators.get(session_id) is mock_orchestrator

        # Cleanup
        NewSessionService._active_orchestrators.clear()

    @pytest.mark.asyncio
    async def test_start_stop_session_integration(self):
        """
        실제 SessionService의 start/stop 통합 테스트
        """
        # 클래스 변수 초기화
        from session_service_fixed import SessionService
        SessionService._active_orchestrators.clear()

        # Mock 준비
        mock_db = Mock()
        mock_db.query.return_value.filter.return_value.first.return_value = None
        mock_db.commit = Mock()
        mock_db.refresh = Mock()

        session_id = uuid4()

        # Mock MeasurementSession
        mock_session = Mock()
        mock_session.id = session_id
        mock_session.package_name = "com.test.app"
        mock_db.query.return_value.filter.return_value.first.return_value = mock_session

        # Mock device_info
        with patch('session_service_fixed.get_device_info') as mock_get_device:
            mock_get_device.return_value = {
                "connected": True,
                "model": "Test Device",
                "android_version": "12",
                "serial": "test123"
            }

            # Mock MeasurementOrchestrator
            with patch('session_service_fixed.MeasurementOrchestrator') as MockOrchestrator:
                mock_orchestrator = AsyncMock()
                mock_orchestrator.start = AsyncMock()
                mock_orchestrator.stop = AsyncMock()
                mock_orchestrator.get_measurement_method = Mock(return_value="DUMPSYS")
                MockOrchestrator.return_value = mock_orchestrator

                # 1단계: Start 요청 (첫 번째 인스턴스)
                service1 = SessionService(mock_db)
                mock_db.add = Mock()

                # MeasurementSession Mock 설정
                with patch('session_service_fixed.MeasurementSession') as MockSession:
                    MockSession.return_value = mock_session

                    session = await service1.start_session(
                        package_name="com.test.app",
                        test_name="Test",
                        interval_seconds=1.0
                    )

                # 검증: orchestrator가 시작되고 저장되었는지
                assert session_id in SessionService._active_orchestrators
                mock_orchestrator.start.assert_called_once()

                # 2단계: Stop 요청 (두 번째 인스턴스)
                service2 = SessionService(mock_db)

                # stop_session 호출
                stopped_session = await service2.stop_session(session_id)

                # 검증: orchestrator.stop()이 호출되었는지
                mock_orchestrator.stop.assert_called_once()

                # 검증: orchestrator가 딕셔너리에서 제거되었는지
                assert session_id not in SessionService._active_orchestrators

    def test_multiple_sessions_isolation(self):
        """
        여러 세션이 동시에 실행될 때 격리되는지 테스트
        """
        from session_service_fixed import SessionService
        SessionService._active_orchestrators.clear()

        session1_id = uuid4()
        session2_id = uuid4()
        session3_id = uuid4()

        orchestrator1 = Mock()
        orchestrator2 = Mock()
        orchestrator3 = Mock()

        # 3개 세션 시작
        SessionService._active_orchestrators[session1_id] = orchestrator1
        SessionService._active_orchestrators[session2_id] = orchestrator2
        SessionService._active_orchestrators[session3_id] = orchestrator3

        assert len(SessionService._active_orchestrators) == 3

        # 세션2만 중지
        del SessionService._active_orchestrators[session2_id]

        # 검증: 다른 세션은 영향받지 않음
        assert session1_id in SessionService._active_orchestrators
        assert session2_id not in SessionService._active_orchestrators
        assert session3_id in SessionService._active_orchestrators

        # Cleanup
        SessionService._active_orchestrators.clear()

    def test_thread_safety(self):
        """
        Thread-safe 동작 테스트 (Lock 사용)
        """
        import threading
        from session_service_fixed import SessionService

        SessionService._active_orchestrators.clear()
        session_ids = [uuid4() for _ in range(100)]
        errors = []

        def add_orchestrator(session_id):
            try:
                with SessionService._orchestrators_lock:
                    SessionService._active_orchestrators[session_id] = Mock()
            except Exception as e:
                errors.append(e)

        # 100개 스레드 동시 실행
        threads = [
            threading.Thread(target=add_orchestrator, args=(sid,))
            for sid in session_ids
        ]

        for t in threads:
            t.start()

        for t in threads:
            t.join()

        # 검증: 에러 없이 모두 추가되었는지
        assert len(errors) == 0
        assert len(SessionService._active_orchestrators) == 100

        # Cleanup
        SessionService._active_orchestrators.clear()

    def test_cleanup_orphaned_orchestrators(self):
        """
        고아 orchestrator 정리 테스트
        """
        from session_service_fixed import SessionService

        # 고아 orchestrator 추가
        SessionService._active_orchestrators[uuid4()] = Mock()
        SessionService._active_orchestrators[uuid4()] = Mock()
        SessionService._active_orchestrators[uuid4()] = Mock()

        assert len(SessionService._active_orchestrators) == 3

        # 정리 실행
        SessionService.cleanup_orphaned_orchestrators()

        # 검증: 모두 제거되었는지
        assert len(SessionService._active_orchestrators) == 0

    def test_get_active_sessions_count(self):
        """
        활성 세션 수 조회 테스트
        """
        from session_service_fixed import SessionService
        SessionService._active_orchestrators.clear()

        assert SessionService.get_active_sessions_count() == 0

        SessionService._active_orchestrators[uuid4()] = Mock()
        SessionService._active_orchestrators[uuid4()] = Mock()

        assert SessionService.get_active_sessions_count() == 2

        # Cleanup
        SessionService._active_orchestrators.clear()


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
