# Orchestrator Lifecycle 문제 분석

## 문제 상황

### 현재 구조
```python
class SessionService:
    def __init__(self, db: Session):
        self.db = db
        self.active_orchestrators: Dict[UUID, MeasurementOrchestrator] = {}  # 인스턴스 변수
```

### 시나리오
1. **Start 요청**
   ```
   POST /sessions/{session_id}/start
   → SessionService 인스턴스 A 생성
   → orchestrator 시작
   → A.active_orchestrators[session_id] = orchestrator ✓
   ```

2. **Stop 요청**
   ```
   POST /sessions/{session_id}/stop
   → SessionService 인스턴스 B 생성 (새로운 인스턴스!)
   → B.active_orchestrators = {} (빈 딕셔너리)
   → orchestrator = B.active_orchestrators.get(session_id) → None
   → orchestrator.stop() 호출 안됨 ❌
   ```

## 근본 원인

**상태 저장 위치 불일치**
- `active_orchestrators`가 인스턴스 변수로 선언되어 있음
- API 요청마다 새로운 SessionService 인스턴스가 생성됨
- 인스턴스 간 상태 공유가 안 됨

## 해결 방법

### 방법 1: 클래스 변수 사용 (권장)
```python
class SessionService:
    # 클래스 변수로 변경 - 모든 인스턴스가 공유
    _active_orchestrators: Dict[UUID, MeasurementOrchestrator] = {}

    def __init__(self, db: Session):
        self.db = db

    @property
    def active_orchestrators(self):
        return SessionService._active_orchestrators
```

### 방법 2: 싱글톤 패턴
```python
class SessionService:
    _instance = None
    _active_orchestrators = {}

    def __new__(cls, db: Session):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance
```

### 방법 3: Dependency Injection (FastAPI 권장)
```python
# dependency.py
_session_service_instance = None

def get_session_service(db: Session = Depends(get_db)) -> SessionService:
    global _session_service_instance
    if _session_service_instance is None:
        _session_service_instance = SessionService(db)
    return _session_service_instance
```

## 추가 고려사항

### 멀티프로세스 환경
- Redis나 외부 저장소 사용 필요
- 여러 워커 프로세스 간 상태 공유

### 서버 재시작
- 서버 재시작 시 메모리 상태 손실
- DB에서 RUNNING 상태 세션 복구 로직 필요

### 동시성
- 락(Lock) 메커니즘 추가
- thread-safe 또는 async-safe 보장
