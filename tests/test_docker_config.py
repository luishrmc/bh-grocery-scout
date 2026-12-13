"""Offline static validation tests for S1D-1 Docker packaging artifacts."""

from pathlib import Path
import re

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_dockerignore_excludes_non_runtime_artifacts() -> None:
    dockerignore_path = REPO_ROOT / ".dockerignore"
    assert dockerignore_path.is_file(), ".dockerignore must exist at repo root"

    lines = {
        line.strip()
        for line in dockerignore_path.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    }
    expected_patterns = {
        ".git/",
        ".venv/",
        "tests/",
        "utils/",
        ".agents/",
        "out/",
        "__pycache__/",
        "*.db",
    }
    missing = expected_patterns - lines
    assert not missing, f".dockerignore missing required patterns: {sorted(missing)}"


def test_dockerfile_slim_uvicorn_8001_and_healthcheck() -> None:
    dockerfile_path = REPO_ROOT / "Dockerfile"
    assert dockerfile_path.is_file(), "Dockerfile must exist at repo root"

    content = dockerfile_path.read_text(encoding="utf-8")
    assert re.search(r"^FROM\s+python:3\.12-slim\s*$", content, re.MULTILINE)
    assert "PYTHONDONTWRITEBYTECODE=1" in content
    assert "PYTHONUNBUFFERED=1" in content
    assert "pip install --no-cache-dir -r requirements.txt" in content
    assert "COPY backend/ ./backend/" in content
    assert "COPY frontend/ ./frontend/" in content
    assert not re.search(r"^\s*COPY\s+\.\s+\.", content, re.MULTILINE)
    assert re.search(r"^EXPOSE\s+8001\s*$", content, re.MULTILINE)
    assert "HEALTHCHECK" in content
    assert "http://127.0.0.1:8001/api/health" in content
    assert 'CMD ["uvicorn", "backend.main:app", "--host", "0.0.0.0", "--port", "8001"]' in content


def test_docker_compose_port_volume_tz_and_user_invariants() -> None:
    compose_path = REPO_ROOT / "docker-compose.yml"
    assert compose_path.is_file(), "docker-compose.yml must exist at repo root"

    content = compose_path.read_text(encoding="utf-8")
    assert '"127.0.0.1:8001:8001"' in content or "127.0.0.1:8001:8001" in content
    assert ":8000" not in content
    assert "${HOME}/.local/share/bh-grocery-scout:/data" in content
    assert "/etc/localtime:/etc/localtime:ro" in content
    assert "/etc/timezone:/etc/timezone:ro" in content
    assert "DB_PATH=/data/grocery.db" in content
    assert "TZ=America/Sao_Paulo" in content
    assert 'user: "${UID:-1000}:${GID:-1000}"' in content
    assert "restart: unless-stopped" in content


def test_requirements_includes_tzdata_for_slim_zoneinfo() -> None:
    req_path = REPO_ROOT / "requirements.txt"
    assert req_path.is_file(), "requirements.txt must exist at repo root"

    lines = [
        line.strip()
        for line in req_path.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    assert any(re.match(r"^tzdata(?:[><=!~].*)?$", line) for line in lines), (
        "requirements.txt must include tzdata for ZoneInfo('America/Sao_Paulo') in python:3.12-slim"
    )


def test_readme_documents_docker_and_volume_prep() -> None:
    readme_path = REPO_ROOT / "README.md"
    assert readme_path.is_file(), "README.md must exist at repo root"

    content = readme_path.read_text(encoding="utf-8")
    assert "127.0.0.1:8001" in content
    assert "~/.local/share/bh-grocery-scout" in content
    assert "mkdir -p" in content
    assert "docker compose" in content
