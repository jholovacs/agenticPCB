#!/usr/bin/env bash
# Install / verify third-party CAD tooling (best-effort, OS-aware).
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
TOOLS_DIR="${ROOT}/tools"
mkdir -p "${TOOLS_DIR}"

have() { command -v "$1" >/dev/null 2>&1; }

echo "== cad-orchestrator tool installer =="
echo "OS: $(uname -s 2>/dev/null || echo unknown)"

install_winget() {
  local id="$1"
  local name="$2"
  if ! have winget; then
    echo "winget not found; skip ${name}"
    return 0
  fi
  echo "--- ${name} (${id}) ---"
  winget install --id "${id}" --accept-package-agreements --accept-source-agreements || \
    echo "winget install ${id} returned non-zero (may already be installed)"
}

# --- KiCad ---
if have kicad-cli || [[ -x "/c/Program Files/KiCad/10.0/bin/kicad-cli.exe" ]] || \
   [[ -x "/Applications/KiCad/KiCad.app/Contents/MacOS/kicad-cli" ]]; then
  echo "KiCad: already present"
else
  case "$(uname -s 2>/dev/null || true)" in
    MINGW*|MSYS*|CYGWIN*|Windows_NT)
      install_winget "KiCad.KiCad" "KiCad"
      ;;
    Darwin)
      if have brew; then brew install --cask kicad; else echo "Install KiCad from https://www.kicad.org/"; fi
      ;;
    Linux)
      echo "Install KiCad via your distro (e.g. apt install kicad) — https://www.kicad.org/"
      ;;
  esac
fi

# --- LTspice ---
if [[ -x "/c/Users/${USER}/AppData/Local/Programs/ADI/LTspice/LTspice.exe" ]] || \
   [[ -x "/Applications/LTspice.app/Contents/MacOS/LTspice" ]] || have LTspice; then
  echo "LTspice: already present"
else
  case "$(uname -s 2>/dev/null || true)" in
    MINGW*|MSYS*|CYGWIN*|Windows_NT)
      install_winget "AnalogDevices.LTspice" "LTspice"
      ;;
    Darwin)
      echo "Install LTspice from Analog Devices (macOS app)"
      ;;
    *)
      echo "LTspice: install manually or via wine on Linux"
      ;;
  esac
fi

# --- ngspice ---
if have ngspice; then
  echo "ngspice: $(command -v ngspice)"
else
  case "$(uname -s 2>/dev/null || true)" in
    Darwin)
      if have brew; then brew install ngspice; else echo "brew install ngspice"; fi
      ;;
    Linux)
      echo "Install ngspice via package manager (apt/dnf/pacman install ngspice)"
      ;;
    *)
      echo "ngspice CLI: optional on Windows (KiCad ships DLL only)."
      echo "  Set NGSPICE_PATH if you install a standalone build, or rely on LTspice."
      ;;
  esac
fi

# --- Freerouting JAR ---
JAR="${TOOLS_DIR}/freerouting.jar"
if [[ -f "${JAR}" ]]; then
  echo "Freerouting: ${JAR}"
else
  echo "--- Freerouting ---"
  # Stable-ish GitHub release asset; override FREEROUTING_URL if needed.
  URL="${FREEROUTING_URL:-https://github.com/freerouting/freerouting/releases/download/v2.0.1/freerouting-2.0.1.jar}"
  echo "Downloading ${URL}"
  if curl -fL --connect-timeout 20 -o "${JAR}.partial" "${URL}"; then
    mv "${JAR}.partial" "${JAR}"
    echo "Freerouting: ${JAR}"
    echo "Add to .env:  FREEROUTING_JAR=${JAR}"
  else
    rm -f "${JAR}.partial"
    echo "Freerouting download failed — set FREEROUTING_JAR manually if you need auto-route."
  fi
fi

# --- Java (for Freerouting) ---
if have java; then
  echo "Java: $(java -version 2>&1 | head -1)"
else
  case "$(uname -s 2>/dev/null || true)" in
    MINGW*|MSYS*|CYGWIN*|Windows_NT)
      install_winget "Microsoft.OpenJDK.21" "OpenJDK 21"
      ;;
    Darwin)
      if have brew; then brew install openjdk; else echo "Install a JRE for Freerouting"; fi
      ;;
    *)
      echo "Install a JRE/JDK if you want Freerouting"
      ;;
  esac
fi

echo
echo "Done. Run:  make status"
echo "Hint: ensure .env has OLLAMA_HOST and any path overrides."
