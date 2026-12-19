#!/usr/bin/env bash
# install.sh — bootstrap the doc-image-batch skill environment.
#
# Verifies python3 (>= 3.9), then installs requirements.txt into a local .venv
# inside the repo (or with --system-pip via pip --user), and verifies imports.
#
# Usage:
#   bash scripts/install.sh              # recommended: create/update .venv
#   bash scripts/install.sh --system-pip # install with python3 -m pip --user
#   bash scripts/install.sh --skip-python-deps
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
REQUIREMENTS="$SCRIPT_DIR/requirements.txt"
VENV_DIR="$REPO_DIR/.venv"

MODE="venv"
for arg in "$@"; do
  case "$arg" in
    --system-pip) MODE="system" ;;
    --skip-python-deps) MODE="skip" ;;
    -h|--help)
      sed -n '2,10p' "$0" | sed 's/^# \{0,1\}//'
      exit 0
      ;;
    *)
      echo "[install] unknown option: $arg (try --help)" >&2
      exit 2
      ;;
  esac
done

info() { printf '[install] %s\n' "$*"; }
fail() { printf '[install] ERROR: %s\n' "$*" >&2; exit 1; }

# --------------------------------------------------------------------------- #
# 1. python3
# --------------------------------------------------------------------------- #
command -v python3 >/dev/null 2>&1 || fail "python3 not found. Install Python 3.9+ first."
PY_VERSION="$(python3 -c 'import sys; print("%d.%d.%d" % sys.version_info[:3])')"
if ! python3 -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 9) else 1)'; then
  fail "Python 3.9+ is required (found $PY_VERSION)."
fi
info "python3 $PY_VERSION found"

# --------------------------------------------------------------------------- #
# 2. Python dependencies
# --------------------------------------------------------------------------- #
if [ "$MODE" = "skip" ]; then
  info "skipping Python dependency install (--skip-python-deps)"
  PY="python3"
  [ -x "$VENV_DIR/bin/python" ] && PY="$VENV_DIR/bin/python"
else
  if [ "$MODE" = "venv" ]; then
    if [ ! -x "$VENV_DIR/bin/python" ]; then
      info "creating virtual environment at $VENV_DIR"
      if ! python3 -m venv "$VENV_DIR"; then
        fail "could not create a venv. On Debian/Ubuntu run: sudo apt-get install -y python3-venv"
      fi
    else
      info "reusing virtual environment at $VENV_DIR"
    fi
    PY="$VENV_DIR/bin/python"
    info "upgrading pip inside the venv …"
    "$PY" -m pip install --quiet --upgrade pip || \
      info "pip self-upgrade failed (offline?) — continuing with the bundled pip"
    info "installing requirements.txt (markitdown[pdf,docx,pptx,xlsx], pymupdf, rembg[cpu,cli], Pillow) …"
    if ! "$PY" -m pip install --quiet -r "$REQUIREMENTS"; then
      fail "pip install failed. Check your network connection and re-run: bash scripts/install.sh"
    fi
  else
    PY="python3"
    info "installing requirements.txt with pip --user …"
    if ! python3 -m pip install --user --quiet -r "$REQUIREMENTS"; then
      fail "pip install --user failed. Try the default venv mode: bash scripts/install.sh"
    fi
  fi
fi

# --------------------------------------------------------------------------- #
# 3. Verify imports
# --------------------------------------------------------------------------- #
info "verifying imports …"
"$PY" - <<'PYEOF'
import sys

missing = []
versions = {}

try:
    import markitdown
    versions["markitdown"] = getattr(markitdown, "__version__", "?")
except Exception as exc:
    missing.append(f"markitdown ({exc})")

try:
    try:
        import pymupdf as fitz  # PyMuPDF >= 1.24.3
    except Exception:
        import fitz  # older PyMuPDF
    versions["pymupdf"] = getattr(fitz, "VersionBind", "?") or "ok"
except Exception as exc:
    missing.append(f"pymupdf ({exc})")

try:
    import PIL
    from PIL import Image
    versions["Pillow"] = PIL.__version__
except Exception as exc:
    missing.append(f"Pillow ({exc})")

try:
    import rembg
    versions["rembg"] = getattr(rembg, "__version__", "?")
except Exception as exc:
    missing.append(f"rembg ({exc})")

for name, ver in versions.items():
    print(f"[install] {name:<11} {ver}")

if missing:
    print("[install] ERROR: dependency import failed: " + "; ".join(missing), file=sys.stderr)
    raise SystemExit(1)
PYEOF

echo ""
info "Installed successfully."
if [ "$MODE" = "venv" ]; then
  cat <<EOF

Use the venv Python directly, or activate it first:

  cd "$REPO_DIR"
  source .venv/bin/activate
  python scripts/doc_to_md.py --help
  python scripts/pdf_to_images.py --help
  python scripts/image_batch.py --help

Quick start:
  python scripts/doc_to_md.py docs/ --out out/md --recursive --extract-images
  python scripts/pdf_to_images.py report.pdf --dpi 150 --out out/pages
  python scripts/image_batch.py photos/ --cutout --trim --aspect 1:1 --out out/images
EOF
else
  echo ""
  echo "Make sure your user site bin directory is on PATH, then run:"
  echo "  python3 scripts/doc_to_md.py --help"
fi

info "Note: rembg downloads model weights (~170 MB for u2net) to ~/.u2net on first use."
