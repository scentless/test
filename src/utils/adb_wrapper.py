"""ADB 명령 실행 래퍼"""
import subprocess
from typing import Tuple


class ADBError(Exception):
    """ADB 명령 실행 중 발생한 오류"""
    pass


def execute_adb_command(command: str, timeout: int = 10) -> Tuple[int, str, str]:
    """
    ADB 명령을 실행합니다.

    Args:
        command: 실행할 ADB 명령 (예: 'shell dumpsys ...')
        timeout: 타임아웃 (초)

    Returns:
        Tuple[int, str, str]: (return_code, stdout, stderr)

    Raises:
        ADBError: ADB 명령 실행 중 오류 발생
    """
    try:
        full_command = f"adb {command}"
        result = subprocess.run(
            full_command,
            shell=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=timeout
        )
        return result.returncode, result.stdout, result.stderr
    except subprocess.TimeoutExpired:
        raise ADBError(f"ADB 명령 타임아웃: {command}")
    except Exception as e:
        raise ADBError(f"ADB 명령 실행 오류: {str(e)}")
