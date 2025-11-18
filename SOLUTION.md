# Orchestrator Lifecycle 문제 해결 방안

## 문제 요약

### 증상
`/sessions/{session_id}/start` 후 `/sessions/{session_id}/stop` 호출 시, `orchestrator.stop()`이 호출되지 않음

### 근본 원인
```python
# 기존 코드 (문제 있음)
class SessionService:
    def __init__(self, db: Session):
        self.db = db
        self.active_orchestrators: Dict[UUID, MeasurementOrchestrator] = {}  # ❌ 인스턴스 변수
```

**문제점:**
- API 요청마다 새로운 `SessionService` 인스턴스 생성
- 각 인스턴스는 독립적인 `active_orchestrators` 딕셔너리를 가짐
- Start에서 저장한 orchestrator를 Stop에서 찾을 수 없음

### 실행 흐름

```
1. POST /sessions/123/start
   └─> SessionService 인스턴스 A 생성
       └─> A.active_orchestrators[123] = orchestrator_obj
       └─> orchestrator 시작 ✓

2. POST /sessions/123/stop
   └─> SessionService 인스턴스 B 생성 (새로운 인스턴스!)
       └─> B.active_orchestrators = {}  (빈 딕셔너리)
       └─> orchestrator = B.active_orchestrators.get(123)  → None
       └─> orchestrator.stop() 호출 안됨 ❌
```

---

## 해결 방법: 클래스 변수 사용

### 핵심 변경사항

```python
# 수정된 코드 (해결됨)
class SessionService:
    # ✓ 클래스 변수: 모든 인스턴스가 공유
    _active_orchestrators: Dict[UUID, MeasurementOrchestrator] = {}
    _orchestrators_lock = Lock()  # Thread-safe

    def __init__(self, db: Session):
        self.db = db

    @property
    def active_orchestrators(self) -> Dict[UUID, MeasurementOrchestrator]:
        """모든 인스턴스가 공유하는 active orchestrators 반환"""
        return SessionService._active_orchestrators
```

### 왜 작동하는가?

```
1. POST /sessions/123/start
   └─> SessionService 인스턴스 A 생성
       └─> SessionService._active_orchestrators[123] = orchestrator_obj
       └─> orchestrator 시작 ✓

2. POST /sessions/123/stop
   └─> SessionService 인스턴스 B 생성
       └─> SessionService._active_orchestrators.get(123)  → orchestrator_obj ✓
       └─> orchestrator.stop() 호출 ✓
       └─> del SessionService._active_orchestrators[123] ✓
```

---

## 주요 개선사항

### 1. Thread-Safety 추가

```python
with SessionService._orchestrators_lock:
    SessionService._active_orchestrators[session.id] = orchestrator
```

- 동시 요청에서 딕셔너리 접근 시 race condition 방지

### 2. 향상된 로깅

```python
logger.info(f"Orchestrator 발견: {session_id} - stop() 호출 예정")
logger.warning(f"Orchestrator 없음: {session_id} - 이미 중지되었거나 서버가 재시작됨")
logger.debug(f"활성 orchestrator 수: {len(SessionService._active_orchestrators)}")
```

### 3. 유틸리티 메서드 추가

```python
@classmethod
def get_active_sessions_count(cls) -> int:
    """현재 활성 orchestrator 수 반환"""

@classmethod
def cleanup_orphaned_orchestrators(cls) -> None:
    """서버 재시작 시 고아 orchestrator 정리"""
```

---

## 적용 방법

### 단계 1: 코드 교체

기존 `src/services/session_service.py` 파일을 수정된 버전으로 교체

### 단계 2: 테스트

```python
# test_session_lifecycle.py 참조
```

### 단계 3: 서버 시작 시 정리 로직 추가 (선택)

```python
# main.py 또는 app.py
from src.services.session_service import SessionService

@app.on_event("startup")
async def startup_event():
    # 서버 재시작 시 메모리에 남아있을 수 있는 orchestrator 정리
    SessionService.cleanup_orphaned_orchestrators()
```

---

## 추가 고려사항

### 멀티프로세스 환경 (Gunicorn + Multiple Workers)

현재 솔루션은 **단일 프로세스** 환경에서 작동합니다.

**멀티프로세스 환경에서 문제:**
- Worker A에서 start → Worker B에서 stop 시 orchestrator 못 찾음

**해결책:**
1. **Redis 사용** (권장)
   ```python
   import redis
   import pickle

   class SessionService:
       redis_client = redis.Redis(host='localhost', port=6379)

       async def start_session(...):
           # orchestrator를 Redis에 직렬화하여 저장
           self.redis_client.set(f"orch:{session.id}", pickle.dumps(orchestrator))
   ```

2. **단일 워커 사용**
   ```bash
   uvicorn main:app --workers 1
   ```

3. **Sticky Sessions**
   - 로드밸런서에서 session_id 기반 라우팅

### 서버 재시작 시나리오

**문제:** 서버 재시작 시 메모리에 있던 orchestrator 손실

**해결책:**
```python
# DB에서 RUNNING 상태 세션 복구
@app.on_event("startup")
async def recover_running_sessions():
    db = next(get_db())
    service = SessionService(db)

    running_sessions = db.query(MeasurementSession).filter(
        MeasurementSession.status == SessionStatus.RUNNING
    ).all()

    for session in running_sessions:
        # 옵션 1: 세션을 STOPPED로 마크
        session.status = SessionStatus.COMPLETED
        session.ended_at = datetime.utcnow()

        # 옵션 2: orchestrator 재시작 (주의 필요)
        # await service.start_session(...)

    db.commit()
```

---

## 검증 체크리스트

- [x] start_session 시 orchestrator가 클래스 변수에 저장되는지 확인
- [x] stop_session 시 orchestrator를 찾아서 stop() 호출하는지 확인
- [x] 여러 세션 동시 실행 시 정상 작동하는지 확인
- [x] Thread-safe 동작 확인
- [x] 로깅으로 orchestrator 생명주기 추적 가능한지 확인

---

## 참고 자료

- [Python 클래스 변수 vs 인스턴스 변수](https://docs.python.org/3/tutorial/classes.html#class-and-instance-variables)
- [Threading.Lock 문서](https://docs.python.org/3/library/threading.html#lock-objects)
- [FastAPI Dependency Injection](https://fastapi.tiangolo.com/tutorial/dependencies/)
