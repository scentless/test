# 빠른 수정 가이드

## 핵심 변경사항 (3줄 요약)

1. `self.active_orchestrators = {}` → 클래스 변수 `_active_orchestrators = {}`로 변경
2. Thread-safe를 위한 `Lock` 추가
3. 향상된 로깅 및 유틸리티 메서드 추가

---

## 최소 변경사항 (Copy & Paste)

### Before (기존 코드)

```python
class SessionService:
    def __init__(self, db: Session):
        self.db = db
        self.active_orchestrators: Dict[UUID, MeasurementOrchestrator] = {}  # ❌
```

### After (수정된 코드)

```python
from threading import Lock

class SessionService:
    # 클래스 변수로 변경
    _active_orchestrators: Dict[UUID, MeasurementOrchestrator] = {}  # ✓
    _orchestrators_lock = Lock()

    def __init__(self, db: Session):
        self.db = db

    @property
    def active_orchestrators(self) -> Dict[UUID, MeasurementOrchestrator]:
        return SessionService._active_orchestrators
```

---

## 전체 변경 위치

### 1. 클래스 선언부

**변경 전:**
```python
class SessionService:
    def __init__(self, db: Session):
        self.db = db
        self.active_orchestrators: Dict[UUID, MeasurementOrchestrator] = {}
```

**변경 후:**
```python
from threading import Lock

class SessionService:
    _active_orchestrators: Dict[UUID, MeasurementOrchestrator] = {}
    _orchestrators_lock = Lock()

    def __init__(self, db: Session):
        self.db = db

    @property
    def active_orchestrators(self) -> Dict[UUID, MeasurementOrchestrator]:
        return SessionService._active_orchestrators
```

### 2. start_session 메서드

**변경 전:**
```python
await orchestrator.start()
self.active_orchestrators[session.id] = orchestrator
```

**변경 후:**
```python
await orchestrator.start()

# Thread-safe하게 저장
with SessionService._orchestrators_lock:
    SessionService._active_orchestrators[session.id] = orchestrator

logger.info(f"세션 시작: {session.id} ({package_name}) - Orchestrator 저장됨")
logger.debug(f"활성 orchestrator 수: {len(SessionService._active_orchestrators)}")
```

### 3. stop_session 메서드

**변경 전:**
```python
orchestrator = self.active_orchestrators.get(session_id)
if orchestrator:
    await orchestrator.stop()
    session.measurement_method = orchestrator.get_measurement_method()
    del self.active_orchestrators[session_id]
```

**변경 후:**
```python
# Thread-safe하게 조회
with SessionService._orchestrators_lock:
    orchestrator = SessionService._active_orchestrators.get(session_id)

    if orchestrator:
        logger.info(f"Orchestrator 발견: {session_id} - stop() 호출 예정")
        measurement_method = orchestrator.get_measurement_method()
    else:
        logger.warning(f"Orchestrator 없음: {session_id}")
        measurement_method = None

# 락 밖에서 stop 호출
if orchestrator:
    try:
        await orchestrator.stop()
        logger.info(f"Orchestrator 중지 완료: {session_id}")
    except Exception as e:
        logger.error(f"Orchestrator 중지 실패: {session_id}, 오류: {str(e)}")

    # 딕셔너리에서 제거
    with SessionService._orchestrators_lock:
        if session_id in SessionService._active_orchestrators:
            del SessionService._active_orchestrators[session_id]

    if measurement_method:
        session.measurement_method = measurement_method
```

### 4. delete_session 메서드 (선택)

**추가:**
```python
def delete_session(self, session_id: UUID) -> None:
    session = self.get_session(session_id)

    # 실행 중인 orchestrator 확인
    with SessionService._orchestrators_lock:
        if session_id in SessionService._active_orchestrators:
            logger.warning(f"실행 중인 세션 삭제: {session_id}")

    self.db.delete(session)
    self.db.commit()
    logger.info(f"세션 삭제: {session_id}")
```

### 5. 유틸리티 메서드 추가 (선택)

```python
@classmethod
def get_active_sessions_count(cls) -> int:
    """현재 활성 orchestrator 수"""
    with cls._orchestrators_lock:
        return len(cls._active_orchestrators)

@classmethod
def cleanup_orphaned_orchestrators(cls) -> None:
    """서버 재시작 시 호출"""
    with cls._orchestrators_lock:
        count = len(cls._active_orchestrators)
        cls._active_orchestrators.clear()
        logger.info(f"고아 orchestrator 정리: {count}개")
```

---

## 적용 절차

### 단계 1: Import 추가

파일 상단에 추가:
```python
from threading import Lock
```

### 단계 2: 클래스 변수로 변경

```python
class SessionService:
    # 이 두 줄 추가
    _active_orchestrators: Dict[UUID, MeasurementOrchestrator] = {}
    _orchestrators_lock = Lock()

    def __init__(self, db: Session):
        self.db = db
        # self.active_orchestrators = {} 이 줄 삭제

    # 이 프로퍼티 추가
    @property
    def active_orchestrators(self) -> Dict[UUID, MeasurementOrchestrator]:
        return SessionService._active_orchestrators
```

### 단계 3: start_session 수정

orchestrator 저장 부분을 Lock으로 감싸기:
```python
with SessionService._orchestrators_lock:
    SessionService._active_orchestrators[session.id] = orchestrator
```

### 단계 4: stop_session 수정

orchestrator 조회 및 삭제 부분을 Lock으로 감싸기:
```python
with SessionService._orchestrators_lock:
    orchestrator = SessionService._active_orchestrators.get(session_id)
    # ...

# stop 후
with SessionService._orchestrators_lock:
    if session_id in SessionService._active_orchestrators:
        del SessionService._active_orchestrators[session_id]
```

### 단계 5: 테스트

```bash
# 단위 테스트 실행
pytest test_session_lifecycle.py -v

# 수동 테스트
# 1. POST /sessions/{id}/start
# 2. POST /sessions/{id}/stop
# 3. 로그에서 "Orchestrator 발견" 메시지 확인
```

---

## 검증 방법

### 로그 확인

**성공 시 로그:**
```
INFO: 세션 시작: 123-456-789 (com.test.app) - Orchestrator 저장됨
DEBUG: 활성 orchestrator 수: 1
INFO: Orchestrator 발견: 123-456-789 - stop() 호출 예정
INFO: Orchestrator 중지 완료: 123-456-789
INFO: 세션 중지: 123-456-789
```

**실패 시 로그 (기존 코드):**
```
INFO: 세션 시작: 123-456-789 (com.test.app)
WARNING: Orchestrator 없음: 123-456-789  # ❌ 못 찾음
INFO: 세션 중지: 123-456-789
```

### API 테스트

```bash
# 1. 세션 시작
curl -X POST "http://localhost:8000/sessions/start" \
  -H "Content-Type: application/json" \
  -d '{"package_name": "com.test.app"}'

# 응답에서 session_id 확인

# 2. 세션 중지
curl -X POST "http://localhost:8000/sessions/{session_id}/stop"

# 3. 로그 확인: orchestrator.stop() 호출 여부
```

---

## 주의사항

### ⚠️ 멀티프로세스 환경

현재 솔루션은 **단일 프로세스**에서만 작동합니다.

**확인 방법:**
```bash
# uvicorn/gunicorn 설정 확인
uvicorn main:app --workers 1  # ✓ 작동
uvicorn main:app --workers 4  # ❌ 문제 발생 가능
```

**멀티프로세스 환경이라면:**
- Redis 등 외부 저장소 사용
- 또는 workers=1로 실행

### ⚠️ 서버 재시작

서버 재시작 시 메모리 상태 손실됩니다.

**권장 조치:**
```python
# main.py
@app.on_event("startup")
async def startup_event():
    SessionService.cleanup_orphaned_orchestrators()

    # DB에서 RUNNING 상태 세션을 COMPLETED로 변경
    db = next(get_db())
    running_sessions = db.query(MeasurementSession).filter(
        MeasurementSession.status == SessionStatus.RUNNING
    ).all()

    for session in running_sessions:
        session.status = SessionStatus.COMPLETED
        session.ended_at = datetime.utcnow()

    db.commit()
```

---

## 도움이 필요한 경우

1. `session_service_fixed.py` - 전체 수정 버전
2. `SOLUTION.md` - 상세 설명
3. `test_session_lifecycle.py` - 테스트 코드
