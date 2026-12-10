"""Auto-detect toolchain paths with environment-variable overrides.

Local secrets and hostnames (e.g. OLLAMA_HOST) belong in a gitignored `.env`
file — never hardcode machine-specific addresses in the public repo.
"""

from __future__ import annotations

import os
import platform
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable

_ENV_LOADED = False


def _project_root() -> Path:
    return Path(__file__).resolve().parent.parent


def load_dotenv_files() -> None:
    """Load `.env` from the project root if present (does not override existing env)."""
    global _ENV_LOADED
    if _ENV_LOADED:
        return
    _ENV_LOADED = True
    env_path = _project_root() / ".env"
    if not env_path.exists():
        return
    try:
        from dotenv import load_dotenv

        load_dotenv(env_path, override=False)
    except ImportError:
        # Minimal fallback parser so config works without python-dotenv installed.
        for line in env_path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            key = key.strip()
            value = value.strip().strip("'").strip('"')
            if key and key not in os.environ:
                os.environ[key] = value


load_dotenv_files()


def _first_existing(candidates: Iterable[str | Path | None]) -> Path | None:
    for item in candidates:
        if not item:
            continue
        path = Path(item).expanduser()
        if path.exists():
            return path
    return None


def _which(names: Iterable[str]) -> Path | None:
    for name in names:
        found = shutil.which(name)
        if found:
            return Path(found)
    return None


def _windows_kicad_roots() -> list[Path]:
    roots: list[Path] = []
    for base in (
        os.environ.get("ProgramFiles"),
        os.environ.get("ProgramFiles(x86)"),
        r"C:\Program Files",
        r"C:\Program Files (x86)",
    ):
        if not base:
            continue
        kicad = Path(base) / "KiCad"
        if not kicad.exists():
            continue
        # Prefer newest version directory (e.g. 10.0, 9.0).
        versioned = sorted(
            [p for p in kicad.iterdir() if p.is_dir()],
            key=lambda p: p.name,
            reverse=True,
        )
        roots.extend(versioned)
    return roots


def _macos_kicad_app() -> Path | None:
    return _first_existing(
        [
            "/Applications/KiCad/KiCad.app",
            "/Applications/KiCad.app",
        ]
    )


@dataclass
class ToolchainConfig:
    """Resolved paths for ECAD / SPICE / MCAD / remote Ollama tooling."""

    kicad_cli: Path | None = None
    kicad_python: Path | None = None
    kicad_symbol_dir: Path | None = None
    kicad_footprint_dir: Path | None = None
    ngspice: Path | None = None
    ltspice: Path | None = None
    freerouting_jar: Path | None = None
    ollama_host: str = "http://localhost:11434"
    platform: str = field(default_factory=platform.system)
    warnings: list[str] = field(default_factory=list)

    @property
    def has_kicad(self) -> bool:
        return self.kicad_cli is not None and self.kicad_python is not None

    @property
    def has_ngspice(self) -> bool:
        return self.ngspice is not None

    @property
    def has_ltspice(self) -> bool:
        return self.ltspice is not None

    @property
    def has_freerouting(self) -> bool:
        return self.freerouting_jar is not None

    def as_dict(self) -> dict:
        return {
            "platform": self.platform,
            "kicad_cli": str(self.kicad_cli) if self.kicad_cli else None,
            "kicad_python": str(self.kicad_python) if self.kicad_python else None,
            "kicad_symbol_dir": str(self.kicad_symbol_dir) if self.kicad_symbol_dir else None,
            "kicad_footprint_dir": str(self.kicad_footprint_dir) if self.kicad_footprint_dir else None,
            "ngspice": str(self.ngspice) if self.ngspice else None,
            "ltspice": str(self.ltspice) if self.ltspice else None,
            "freerouting_jar": str(self.freerouting_jar) if self.freerouting_jar else None,
            "ollama_host": self.ollama_host,
            "warnings": list(self.warnings),
        }

    def kicad_env(self) -> dict[str, str]:
        """Environment variables so SKiDL / helpers find KiCad libraries."""
        env: dict[str, str] = {}
        if self.kicad_symbol_dir:
            s = str(self.kicad_symbol_dir)
            for key in (
                "KICAD_SYMBOL_DIR",
                "KICAD6_SYMBOL_DIR",
                "KICAD7_SYMBOL_DIR",
                "KICAD8_SYMBOL_DIR",
                "KICAD9_SYMBOL_DIR",
                "KICAD10_SYMBOL_DIR",
            ):
                env[key] = s
        if self.kicad_footprint_dir:
            f = str(self.kicad_footprint_dir)
            for key in (
                "KICAD_FOOTPRINT_DIR",
                "KICAD6_FOOTPRINT_DIR",
                "KICAD7_FOOTPRINT_DIR",
                "KICAD8_FOOTPRINT_DIR",
                "KICAD9_FOOTPRINT_DIR",
                "KICAD10_FOOTPRINT_DIR",
            ):
                env[key] = f
        return env


def detect_kicad_cli() -> Path | None:
    env = os.environ.get("KICAD_CLI_PATH")
    if env:
        return _first_existing([env])

    system = platform.system()
    if system == "Darwin":
        app = _macos_kicad_app()
        if app:
            return _first_existing([app / "Contents" / "MacOS" / "kicad-cli"])
        return _which(["kicad-cli"])

    if system == "Windows":
        candidates: list[Path] = []
        for root in _windows_kicad_roots():
            candidates.append(root / "bin" / "kicad-cli.exe")
        found = _first_existing(candidates)
        return found or _which(["kicad-cli.exe", "kicad-cli"])

    return _which(["kicad-cli"])


def detect_kicad_python() -> Path | None:
    env = os.environ.get("KICAD_PYTHON_PATH")
    if env:
        return _first_existing([env])

    system = platform.system()
    if system == "Darwin":
        app = _macos_kicad_app()
        if app:
            return _first_existing(
                [
                    app / "Contents" / "Frameworks" / "Python.framework" / "Versions" / "Current" / "bin" / "python3",
                    app / "Contents" / "MacOS" / "python3",
                ]
            )
        return None

    if system == "Windows":
        candidates: list[Path] = []
        for root in _windows_kicad_roots():
            candidates.append(root / "bin" / "python.exe")
        return _first_existing(candidates) or _which(["python.exe"])

    # Linux: KiCad often ships a dedicated python or uses system python with pcbnew.
    return _first_existing(
        [
            "/usr/bin/python3",
            "/usr/lib/kicad/bin/python3",
            "/usr/lib/kicad-nightly/bin/python3",
        ]
    ) or _which(["python3"])


def detect_ngspice() -> Path | None:
    env = os.environ.get("NGSPICE_PATH")
    if env:
        return _first_existing([env])

    found = _which(["ngspice", "ngspice.exe"])
    if found:
        return found

    system = platform.system()
    if system == "Darwin":
        app = _macos_kicad_app()
        candidates = [
            app / "Contents" / "MacOS" / "ngspice" if app else None,
            "/opt/homebrew/bin/ngspice",
            "/usr/local/bin/ngspice",
        ]
        return _first_existing(candidates)

    if system == "Windows":
        candidates: list[Path | None] = []
        for root in _windows_kicad_roots():
            # Official Windows KiCad ships ngspice as a DLL for in-app sim;
            # standalone CLI may live beside it or in PATH.
            candidates.extend(
                [
                    root / "bin" / "ngspice.exe",
                    root / "bin" / "ngspice",
                ]
            )
        for base in (
            os.environ.get("ProgramFiles"),
            r"C:\Program Files",
            r"C:\Spice64",
            r"C:\ngspice",
        ):
            if base:
                candidates.append(Path(base) / "ngspice" / "bin" / "ngspice.exe")
                candidates.append(Path(base) / "Spice64" / "bin" / "ngspice.exe")
        return _first_existing(candidates)

    return _first_existing(["/usr/bin/ngspice", "/usr/local/bin/ngspice"])


def detect_ltspice() -> Path | None:
    env = os.environ.get("LTSPICE_PATH")
    if env:
        return _first_existing([env])

    system = platform.system()
    if system == "Darwin":
        return _first_existing(
            [
                "/Applications/LTspice.app/Contents/MacOS/LTspice",
                "/Applications/LTspice.app/Contents/MacOS/LTspiceXVII",
            ]
        ) or _which(["LTspice", "ltspice"])

    if system == "Windows":
        local = os.environ.get("LOCALAPPDATA")
        candidates = [
            Path(local) / "Programs" / "ADI" / "LTspice" / "LTspice.exe" if local else None,
            Path(r"C:\Users") / os.environ.get("USERNAME", "") / "AppData" / "Local" / "Programs" / "ADI" / "LTspice" / "LTspice.exe",
            Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "ADI" / "LTspice" / "LTspice.exe",
            Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "LTC" / "LTspiceXVII" / "XVIIx64.exe",
            Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "LTC" / "LTspiceXVII" / "XVIIx64.exe",
        ]
        return _first_existing(candidates) or _which(["LTspice.exe", "XVIIx64.exe"])

    # Linux: LTspice via wine wrapper or native binary if present.
    wine = _which(["wine64", "wine"])
    for asc in (
        Path.home() / ".wine" / "drive_c" / "Program Files" / "ADI" / "LTspice" / "LTspice.exe",
        Path.home() / ".wine" / "drive_c" / "Program Files" / "LTC" / "LTspiceXVII" / "XVIIx64.exe",
    ):
        if asc.exists() and wine:
            return wine  # caller wraps with LTSPICE_WINE_TARGET
    return _which(["LTspice", "ltspice"])


def detect_kicad_share_subdir(subdir: str) -> Path | None:
    env_map = {
        "symbols": "KICAD_SYMBOL_DIR",
        "footprints": "KICAD_FOOTPRINT_DIR",
    }
    env_key = env_map.get(subdir)
    if env_key and os.environ.get(env_key):
        found = _first_existing([os.environ[env_key]])
        if found:
            return found

    system = platform.system()
    if system == "Darwin":
        app = _macos_kicad_app()
        if app:
            return _first_existing(
                [
                    app / "Contents" / "SharedSupport" / subdir,
                    app.parent / "share" / "kicad" / subdir,
                ]
            )
    if system == "Windows":
        for root in _windows_kicad_roots():
            cand = root / "share" / "kicad" / subdir
            if cand.exists():
                return cand
    return _first_existing(
        [
            Path(f"/usr/share/kicad/{subdir}"),
            Path(f"/usr/local/share/kicad/{subdir}"),
        ]
    )


def detect_freerouting_jar() -> Path | None:
    env = os.environ.get("FREEROUTING_JAR")
    if env:
        return _first_existing([env])
    candidates = [
        Path.cwd() / "freerouting.jar",
        Path.cwd() / "tools" / "freerouting.jar",
        Path.home() / "freerouting" / "freerouting.jar",
        Path("/opt/freerouting/freerouting.jar"),
        Path("/usr/share/java/freerouting.jar"),
    ]
    local_app = os.environ.get("LOCALAPPDATA")
    if local_app:
        candidates.append(Path(local_app) / "freerouting" / "freerouting.jar")
    return _first_existing(candidates)


DEFAULT_OLLAMA_HOST = "http://localhost:11434"


def _normalize_ollama_base(host: str) -> str:
    host = host.strip().rstrip("/")
    if not host:
        return host
    if not host.startswith(("http://", "https://")):
        # Bare hostname/IP → default Ollama port
        if "://" not in host and host.count(":") == 0:
            host = f"http://{host}:11434"
        elif "://" not in host and host.count(":") == 1 and host.rsplit(":", 1)[-1].isdigit():
            # host:port without scheme
            host = f"http://{host}"
        else:
            host = f"http://{host}"
    return host.rstrip("/")


def detect_ollama_host() -> str:
    """Resolve Ollama API base from env / `.env` (OLLAMA_HOST), else localhost."""
    load_dotenv_files()
    env = os.environ.get("OLLAMA_HOST", "").strip()
    if env:
        return _normalize_ollama_base(env)
    return DEFAULT_OLLAMA_HOST


def load_config() -> ToolchainConfig:
    load_dotenv_files()
    cfg = ToolchainConfig(
        kicad_cli=detect_kicad_cli(),
        kicad_python=detect_kicad_python(),
        kicad_symbol_dir=detect_kicad_share_subdir("symbols"),
        kicad_footprint_dir=detect_kicad_share_subdir("footprints"),
        ngspice=detect_ngspice(),
        ltspice=detect_ltspice(),
        freerouting_jar=detect_freerouting_jar(),
        ollama_host=detect_ollama_host(),
    )

    if not cfg.kicad_cli or not cfg.kicad_python:
        cfg.warnings.append(
            "KiCad not fully detected (need kicad-cli + bundled Python). "
            "Install KiCad 10+ or set KICAD_CLI_PATH / KICAD_PYTHON_PATH."
        )
    if not cfg.kicad_cli:
        cfg.warnings.append("kicad-cli not found; set KICAD_CLI_PATH")
    if not cfg.kicad_python:
        cfg.warnings.append("KiCad bundled python not found; set KICAD_PYTHON_PATH")
    if not cfg.ngspice:
        cfg.warnings.append(
            "ngspice CLI not found; set NGSPICE_PATH. "
            "Windows KiCad ships ngspice.dll only — install standalone ngspice "
            "or rely on LTspice for batch sims."
        )
    if not cfg.ltspice:
        cfg.warnings.append("LTspice not found; set LTSPICE_PATH (ngspice-only mode)")
    if not (cfg.ngspice or cfg.ltspice):
        cfg.warnings.append("No SPICE simulator found (need ngspice and/or LTspice).")
    if not cfg.freerouting_jar:
        cfg.warnings.append("freerouting.jar not found; set FREEROUTING_JAR (manual route only)")
    if not os.environ.get("OLLAMA_HOST", "").strip():
        cfg.warnings.append(
            "OLLAMA_HOST unset; using localhost. Copy .env.example to .env and set OLLAMA_HOST."
        )
    return cfg


# Module-level singleton for convenience; reload with load_config() after env changes.
CONFIG = load_config()