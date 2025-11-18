# Orchestrator Lifecycle 문제 수정

## 문제 진단 결과

정확히 파악하신 대로, **API 호출마다 SessionService가 새로 생성**되어 발생하는 문제입니다.

### 문제의 근본 원인

```python
# 기존 코드
class SessionService:
    def __init__(self, db: Session):
        self.active_orchestrators = {}  # ❌ 인스턴스 변수
```

- `self.active_orchestrators`는 **인스턴스 변수**
- API 요청마다 새 `SessionService` 인스턴스 생성
- Start에서 저장한 orchestrator를 Stop에서 찾을 수 없음

### 실행 흐름

```
POST /sessions/123/start
  └─> SessionService(db) 생성 [인스턴스 A]
      └─> A.active_orchestrators[123] = orchestrator ✓

POST /sessions/123/stop
  └─> SessionService(db) 생성 [인스턴스 B]  ← 새로운 인스턴스!
      └─> B.active_orchestrators = {}        ← 빈 딕셔너리
      └─> orchestrator.stop() 호출 안됨 ❌
```

---

## 해결 방법

### 핵심: 인스턴스 변수 → 클래스 변수

```python
# 수정된 코드
from threading import Lock

class SessionService:
    # 클래스 변수: 모든 인스턴스가 공유
    _active_orchestrators: Dict[UUID, MeasurementOrchestrator] = {}
    _orchestrators_lock = Lock()

    def __init__(self, db: Session):
        self.db = db

    @property
    def active_orchestrators(self):
        return SessionService._active_orchestrators
```

### 작동 원리

```
POST /sessions/123/start
  └─> SessionService(db) 생성 [인스턴스 A]
      └─> SessionService._active_orchestrators[123] = orch ✓

POST /sessions/123/stop
  └─> SessionService(db) 생성 [인스턴스 B]
      └─> SessionService._active_orchestrators.get(123) ✓ 찾음!
      └─> orchestrator.stop() 호출 ✓
```

---

## 제공된 파일

| 파일 | 설명 |
|------|------|
| `session_service_fixed.py` | 수정된 전체 코드 |
| `SOLUTION.md` | 상세 분석 및 해결 방법 |
| `QUICK_FIX.md` | 빠른 적용 가이드 |
| `test_session_lifecycle.py` | 테스트 코드 |
| `problem_analysis.md` | 문제 분석 |

---

## 빠른 적용

### 최소 변경사항

1. **Import 추가**
   ```python
   from threading import Lock
   ```

2. **클래스 변수로 변경**
   ```python
   class SessionService:
       _active_orchestrators = {}
       _orchestrators_lock = Lock()

       @property
       def active_orchestrators(self):
           return SessionService._active_orchestrators
   ```

3. **Lock 사용**
   ```python
   # start_session
   with SessionService._orchestrators_lock:
       SessionService._active_orchestrators[session.id] = orchestrator

   # stop_session
   with SessionService._orchestrators_lock:
       orchestrator = SessionService._active_orchestrators.get(session_id)
   ```

자세한 내용은 `QUICK_FIX.md`를 참조하세요.

---

## 검증 방법

### 로그 확인

**✓ 수정 후 (정상):**
```
INFO: 세션 시작: 123 (com.test.app) - Orchestrator 저장됨
INFO: Orchestrator 발견: 123 - stop() 호출 예정
INFO: Orchestrator 중지 완료: 123
```

**❌ 수정 전 (문제):**
```
INFO: 세션 시작: 123 (com.test.app)
WARNING: Orchestrator 없음: 123  # 못 찾음!
```

---

## 주요 개선사항

1. ✅ **클래스 변수** - 모든 인스턴스가 orchestrator 공유
2. ✅ **Thread-Safety** - Lock으로 동시성 제어
3. ✅ **향상된 로깅** - 디버깅 용이
4. ✅ **유틸리티 메서드** - `get_active_sessions_count()`, `cleanup_orphaned_orchestrators()`

---

## 주의사항

### 멀티프로세스 환경

현재 솔루션은 **단일 프로세스**에서만 작동합니다.

```bash
# ✓ 작동
uvicorn main:app --workers 1

# ❌ 추가 작업 필요 (Redis 등)
uvicorn main:app --workers 4
```

멀티프로세스 환경은 `SOLUTION.md`의 "추가 고려사항" 참조하세요.

---

## 문의

문제가 있거나 추가 설명이 필요하면 알려주세요!
