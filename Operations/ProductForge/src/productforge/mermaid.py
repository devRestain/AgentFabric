"""Install and invoke the isolated Mermaid syntax checker."""
from pathlib import Path
import json
import shutil
import subprocess

from productforge.config import operation_root, repo_root


_PARSER_CRASH = 3  # check.mjs
_NOT_INSTALLED = ("Mermaid 문법 검사기를 실행하지 못했습니다. "
                  "ProductForge Runtime에서 executors install과 check를 실행한 뒤 다시 시도하세요.")


def _source() -> Path:
    return operation_root() / "config" / "mermaid"


def _runtime() -> Path:
    return repo_root() / "Runtimes" / "productforge" / "mermaid"


def install() -> Path:
    target = _runtime()
    target.mkdir(parents=True, exist_ok=True)
    for name in ("package.json", "package-lock.json", "check.mjs"):
        shutil.copyfile(_source() / name, target / name)
    try:
        subprocess.run(["npm", "ci", "--global=false", "--ignore-scripts", "--no-audit", "--no-fund"],
                       cwd=target, stdin=subprocess.DEVNULL, check=True, timeout=120)
    except (OSError, subprocess.SubprocessError) as error:
        raise RuntimeError(f"ProductForge Mermaid install failed: {error}") from error
    return target


def check_syntax(diagrams: list[str]) -> list[dict | None]:
    try:
        result = subprocess.run(["node", str(_runtime() / "check.mjs")], input=json.dumps(diagrams),
                                capture_output=True, text=True, check=True, timeout=5)
        return json.loads(result.stdout)
    except subprocess.TimeoutExpired as error:
        raise RuntimeError("Mermaid 문법 검사가 5초 안에 끝나지 않았습니다. 컴퓨터 부하를 확인한 뒤 다시 시도하세요.") from error
    except subprocess.CalledProcessError as error:
        if error.returncode != _PARSER_CRASH:
            raise RuntimeError(_NOT_INSTALLED) from error
        raise RuntimeError("Mermaid 문법 검사기가 도표를 읽다가 멈췄습니다. 설치 문제나 확인된 문법 오류가 아닙니다: "
                           + error.stderr.strip()) from error
    except (OSError, subprocess.SubprocessError, ValueError) as error:
        raise RuntimeError(_NOT_INSTALLED) from error


def check_installation() -> None:
    for name in ("package.json", "package-lock.json", "check.mjs"):
        copy = _runtime() / name
        if not copy.is_file() or copy.read_bytes() != (_source() / name).read_bytes():
            raise RuntimeError(f"Mermaid: {copy} is missing or stale; run executors install")
    if check_syntax(["flowchart LR\nA --> B"]) != [None]:
        raise RuntimeError("Mermaid: installed checker rejected a valid flowchart; run executors install")
